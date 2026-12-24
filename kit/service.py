"""HTTP service that GoHighLevel's workflows call, plus the dashboard.

    uvicorn kit.service:create_app --factory --port 8020
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import live_settings, load_coach
from .core import BadApplication, Kit, form_key
from .crm import CRMError, GHL
from .flows import Flows
from .security import GHLVerifier, basic_password, same
from .simulator import SimGHL, at, play_all
from .store import Store

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("kit")


async def demo_kit() -> Kit:
    """A frozen moment for the dashboard: one text missed because a webhook broke, one held back, one sent."""
    g = SimGHL()
    a = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    b = await g.apply("Omar Reyes", "omar@example.com", "(212) 555-0162")
    c = await g.apply("Ruth Okafor", "ruth@example.com", "(212) 555-0119")
    await g.book(b, at(14, 11))
    await g.until(at(12, 14, 59))
    g.webhooks_ok = False
    await g.book(c, at(15, 10))
    g.webhooks_ok = True
    g.timers = [t for t in g.timers if t.contact_id != a or t.step != "nb_1"]  # the request for Lena's first text never arrived
    await g.until(at(12, 15, 20))
    return g.kit


def create_app(kit: Kit | None = None, verifier: GHLVerifier | None = None, worker: bool = True) -> FastAPI:
    load_dotenv()
    live = live_settings()
    secret, password = os.getenv("KIT_SECRET", "").strip(), os.getenv("DASHBOARD_PASSWORD", "").strip()
    verify, state = verifier or GHLVerifier(), {"kit": kit}
    demo = kit is None and live is None

    async def regular_check() -> None:
        while True:
            await asyncio.sleep(120)
            try:
                await state["kit"].resync()
            except Exception:
                log.exception("regular check")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["kit"] is None and live:
            coach = load_coach()
            store = Store(Path(os.getenv("DATA_DIR", "data")) / "kit.db", lambda: datetime.now(timezone.utc))
            state["kit"] = Kit(GHL(live["token"], live["location_id"], coach.timezone, live["version"]), store, Flows.load(), coach)
        elif state["kit"] is None:
            state["kit"] = await demo_kit()
        task = asyncio.create_task(regular_check()) if worker and live else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="GHL workflow reliability kit", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def read(request: Request) -> tuple[bytes, dict]:
        raw = await request.body()
        if len(raw) > 1_000_000:
            raise HTTPException(413, "Too large")
        try:
            data = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "Not JSON") from None
        if not isinstance(data, dict):
            raise HTTPException(400, "Expected an object")
        return raw, data

    async def from_workflow(request: Request) -> dict:
        if (secret or not demo) and not same(request.headers.get("x-kit-secret"), secret):
            raise HTTPException(401, "Missing or wrong X-Kit-Secret")
        data = (await read(request))[1]
        return data.get("customData") if isinstance(data.get("customData"), dict) else data

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        if (path == "/" or path.startswith("/api/")) and password and not same(basic_password(request.headers.get("authorization")), password):
            return JSONResponse({"error": "Password needed"}, 401, {"WWW-Authenticate": 'Basic realm="kit"'})
        if path.startswith("/api/") and request.method != "GET" and request.headers.get("x-requested-with") != "kit":
            return JSONResponse({"error": "Blocked"}, 403)
        res = await call_next(request)
        res.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"})
        return res

    # ------------------------------------------------- called by GoHighLevel

    @app.post("/apply")
    async def apply(request: Request):
        """Application form. The same form sent twice gives the same answer without doing the work again."""
        form = await from_workflow(request)
        form = {k: str(form.get(k) or "")[:300] for k in ("name", "first_name", "last_name", "email", "phone", "application_id")}
        key = f"application:{form['application_id']}" if form["application_id"] else form_key(form)
        k: Kit = state["kit"]
        if form["application_id"] and (done := k.store.recall(key)):
            return done
        try:
            result = await k.apply(form)
        except BadApplication as exc:
            raise HTTPException(422, str(exc)) from None
        except CRMError as exc:  # 503 makes the form tool retry
            raise HTTPException(503, str(exc)) from None
        k.store.remember(key, result)
        return result

    @app.post("/guard")
    async def guard(request: Request):
        d = await from_workflow(request)
        try:
            return await state["kit"].guard(str(d.get("contact_id") or ""), str(d.get("step") or ""), str(d["appointment_start"]) if d.get("appointment_start") else None)
        except ValueError:
            return {"send": "no", "reason": "appointment_start is not a date", "claim": "", "text": ""}

    @app.post("/guard/sent")
    async def sent(request: Request):
        return {"ok": state["kit"].confirm(str((await from_workflow(request)).get("claim") or ""))}

    @app.post("/webhooks/ghl")
    async def ghl(request: Request):
        raw, data = await read(request)
        signature = request.headers.get("x-ghl-signature")
        if signature:
            if not await verify.ok(raw, signature, request.headers.get("x-ghl-signature-kid")):
                raise HTTPException(401, "Bad signature")
        elif (secret or not demo) and not same(request.headers.get("x-kit-secret"), secret):
            raise HTTPException(401, "Missing signature")
        if live and data.get("locationId") != live["location_id"]:
            raise HTTPException(403, "Wrong location")
        k: Kit = state["kit"]
        key = "webhook:" + str(data.get("webhookId") or hashlib.sha256(raw).hexdigest())
        if data.get("webhookId") and k.store.recall(key) is not None:
            return {"ok": True, "duplicate": True}
        try:
            await k.on_webhook(data)
        except CRMError as exc:  # not remembered, so GHL's own retry gets a fresh try
            raise HTTPException(503, str(exc)) from None
        k.store.remember(key, {})
        return {"ok": True, "duplicate": False}

    @app.get("/healthz")
    async def health():
        return {"ok": True, "mode": "demo" if demo else "live", "missed_texts": len(state["kit"].missed())}

    # ----------------------------------------------------------- dashboard

    @app.get("/api/overview")
    async def overview():
        k: Kit = state["kit"]
        people = k.store.rows("SELECT * FROM enrollments ORDER BY entered_at DESC LIMIT 200")
        names, texts = {}, {}
        for row in people:
            try:
                c = await k.crm.contact(row["contact_id"])
                if row["workflow"]:
                    texts |= {(row["contact_id"], s.key): k.render(s, c, row) for s in k.flows.workflows[row["workflow"]].steps}
                names[row["contact_id"]] = f"{c['first_name']} {c['last_name']}".strip() or c["phone"]
            except CRMError:
                names[row["contact_id"]] = row["contact_id"]
        return {"demo": demo, "coach": k.coach.coach, "timezone": k.coach.timezone, "names": names, "workflows": {w.key: w.name for w in k.flows.workflows.values()},
                "people": people, "missed": [{**m, "text": texts.get((m["contact_id"], m["step"]), m["step"])} for m in k.missed()], "log": k.store.rows("SELECT * FROM log ORDER BY id DESC LIMIT 100")}

    @app.post("/api/recover")
    async def recover(request: Request):
        d = (await read(request))[1]
        try:
            return await state["kit"].recover(str(d.get("contact_id")), str(d.get("step")))
        except CRMError as exc:
            return {"result": "unclear", "reason": str(exc)}

    @app.get("/api/incidents")
    async def incidents():
        return {"incidents": await play_all(), "timezone": "America/New_York"}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "dashboard.html")

    return app
