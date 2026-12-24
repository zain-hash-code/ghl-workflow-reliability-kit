"""GoHighLevel API client, limited to what the kit needs. The simulator implements the same methods."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

ACTIVE = {"new", "confirmed", "booked", "active"}


class CRMError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def upcoming(appointments: list[dict], now: datetime) -> dict | None:
    live = [a for a in appointments if a["status"] in ACTIVE and a["start"] > now]
    return min(live, key=lambda a: a["start"]) if live else None


class GHL:
    """Scopes: contacts (read, write), calendars.readonly, calendars/events.readonly, conversations.readonly,
    conversations/message (read, write), opportunities (read, write), workflows.readonly, locations/customFields.readonly."""

    def __init__(self, token: str, location_id: str, tz: str, version: str = "v4", transport: httpx.AsyncBaseTransport | None = None):
        self.location_id, self.tz = location_id, ZoneInfo(tz)
        self.http = httpx.AsyncClient(base_url="https://services.leadconnectorhq.com", timeout=20, transport=transport,
                                      headers={"Authorization": f"Bearer {token}", "Version": version, "Accept": "application/json"})
        self._workflow_ids: dict[str, str] = {}

    async def call(self, method: str, path: str, **kw: Any) -> dict:
        """Reads are retried. Writes only when GHL certainly didn't act: rate limited, or never reached."""
        for attempt in range(4):
            try:
                res = await self.http.request(method, path, **kw)
            except httpx.TransportError as exc:
                if attempt == 3 or (method != "GET" and not isinstance(exc, httpx.ConnectError)):
                    raise CRMError(f"GoHighLevel did not answer: {exc}") from exc
            else:
                if attempt == 3 or not (res.status_code == 429 or (res.status_code >= 500 and method == "GET")):
                    break
            await asyncio.sleep(min(8, 0.5 * 2 ** attempt))
        if res.status_code >= 400:
            raise CRMError(f"GoHighLevel {res.status_code}: {res.text[:200]}", res.status_code)
        return res.json() if res.content else {}

    @staticmethod
    def _contact(c: dict) -> dict:
        dnd = c.get("dndSettings") or {}
        return {"id": c["id"], "first_name": c.get("firstName") or "", "last_name": c.get("lastName") or "", "email": (c.get("email") or "").lower(),
                "phone": c.get("phone") or "", "tags": c.get("tags") or [], "assigned_to": c.get("assignedTo") or "", "created": c.get("dateAdded") or "",
                "dnd": bool(c.get("dnd")) or (dnd.get("SMS") or {}).get("status") in ("active", "permanent")}

    async def contact(self, contact_id: str) -> dict:
        return self._contact((await self.call("GET", f"/contacts/{contact_id}"))["contact"])

    async def find(self, email: str = "", phone: str = "") -> dict | None:
        params = {"locationId": self.location_id, **({"email": email} if email else {"number": phone})}
        found = (await self.call("GET", "/contacts/search/duplicate", params=params)).get("contact")
        return await self.contact(found["id"]) if found else None

    async def create_contact(self, data: dict) -> dict:
        body = {"locationId": self.location_id, "firstName": data["first_name"], "lastName": data["last_name"], "source": "Application form",
                **{k: data[k] for k in ("email", "phone") if data.get(k)}, **({"assignedTo": data["assigned_to"]} if data.get("assigned_to") else {})}
        return self._contact((await self.call("POST", "/contacts/", json=body))["contact"])

    async def update_contact(self, contact_id: str, data: dict) -> None:
        names = {"first_name": "firstName", "last_name": "lastName", "email": "email", "phone": "phone", "assigned_to": "assignedTo"}
        await self.call("PUT", f"/contacts/{contact_id}", json={names[k]: v for k, v in data.items()})

    async def add_tags(self, contact_id: str, tags: list[str]) -> None:
        await self.call("POST", f"/contacts/{contact_id}/tags", json={"tags": tags})

    async def add_note(self, contact_id: str, body: str) -> None:
        await self.call("POST", f"/contacts/{contact_id}/notes", json={"body": body})

    async def appointments(self, contact_id: str) -> list[dict]:
        out = []
        for a in (await self.call("GET", f"/contacts/{contact_id}/appointments")).get("events") or []:
            if not a.get("deleted"):
                out.append({"id": a["id"], "start": self.when(a["startTime"]), "updated": self.when(a.get("dateUpdated") or a.get("dateAdded") or a["startTime"]),
                            "status": (a.get("appointmentStatus") or a.get("appoinmentStatus") or "confirmed").lower()})
        return out

    def when(self, value: str) -> datetime:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return at if at.tzinfo else at.replace(tzinfo=self.tz)

    async def sent_since(self, contact_id: str, since: datetime) -> list[str]:
        """Outbound texts after a moment, to find out whether an unclear send really went out."""
        convs = (await self.call("GET", "/conversations/search", params={"locationId": self.location_id, "contactId": contact_id})).get("conversations") or []
        out = []
        for conv in convs:
            data = await self.call("GET", f"/conversations/{conv['id']}/messages", params={"limit": 50})
            out += [m.get("body") or "" for m in (data.get("messages") or {}).get("messages") or []
                    if m.get("direction") == "outbound" and m.get("dateAdded") and self.when(m["dateAdded"]) >= since]
        return out

    async def send_sms(self, contact_id: str, text: str) -> str:
        return (await self.call("POST", "/conversations/messages", json={"type": "SMS", "contactId": contact_id, "message": text}))["messageId"]

    async def _workflow_id(self, name: str) -> str:
        if name not in self._workflow_ids:
            found = (await self.call("GET", "/workflows/", params={"locationId": self.location_id})).get("workflows") or []
            self._workflow_ids = {w["name"]: w["id"] for w in found}
        if name not in self._workflow_ids:
            raise CRMError(f"There is no workflow called '{name}' in this account. Run python -m kit.audit")
        return self._workflow_ids[name]

    async def enter(self, contact_id: str, workflow: str, start: datetime | None) -> None:
        body = {"eventStartTime": start.isoformat()} if start else {}
        await self.call("POST", f"/contacts/{contact_id}/workflow/{await self._workflow_id(workflow)}", json=body)

    async def leave(self, contact_id: str, workflow: str) -> None:
        try:
            await self.call("DELETE", f"/contacts/{contact_id}/workflow/{await self._workflow_id(workflow)}")
        except CRMError as exc:
            if exc.status not in (400, 404, 422):  # not in the workflow: nothing to leave
                raise

    async def open_opportunity(self, contact_id: str) -> dict | None:
        found = await self.call("GET", "/opportunities/search", params={"location_id": self.location_id, "contact_id": contact_id, "status": "open"})
        return next(iter(found.get("opportunities") or []), None)

    async def create_opportunity(self, contact_id: str, name: str, pipeline: str, stage: str, assigned_to: str) -> str:
        pipes = (await self.call("GET", "/opportunities/pipelines", params={"locationId": self.location_id})).get("pipelines") or []
        pipe = next((p for p in pipes if p["name"] == pipeline), None)
        st = next((s for s in (pipe or {}).get("stages", []) if s["name"] == stage), None)
        if not st:
            raise CRMError(f"Pipeline '{pipeline}' with stage '{stage}' was not found. Run python -m kit.audit")
        body = {"locationId": self.location_id, "contactId": contact_id, "name": name, "status": "open", "pipelineId": pipe["id"], "pipelineStageId": st["id"],
                **({"assignedTo": assigned_to} if assigned_to else {})}
        return (await self.call("POST", "/opportunities/", json=body))["opportunity"]["id"]
