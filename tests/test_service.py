import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from kit.audit import audit
from kit.checklist import build
from kit.config import load_coach
from kit.core import Coach
from kit.crm import CRMError, GHL
from kit.flows import Flows
from kit.security import GHLVerifier
from kit.service import create_app
from kit.simulator import SimGHL, at

KEY = Ed25519PrivateKey.generate()
PEM = KEY.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
FORM = {"name": "Lena Park", "email": "lena@example.com", "phone": "2125550147"}
AUTH = {"x-kit-secret": "s3cret"}


@pytest.fixture
def g():
    return SimGHL()


@pytest.fixture
def client(g, monkeypatch):
    monkeypatch.setenv("KIT_SECRET", "s3cret")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "pw")
    monkeypatch.delenv("GHL_TOKEN", raising=False)
    with TestClient(create_app(g.kit, GHLVerifier(PEM), worker=False)) as c:
        yield c


def test_the_whole_guard_round_trip(client, g):
    cid = client.post("/apply", json=FORM, headers=AUTH).json()["contact_id"]
    g.t = at(12, 15, 1)
    ask = {"contact_id": cid, "step": "nb_1"}
    first = client.post("/guard", json={"customData": ask}, headers=AUTH).json()  # GHL nests custom data
    assert first["send"] == "yes" and first["text"].startswith("Hi Lena")
    assert client.post("/guard", json=ask, headers=AUTH).json()["send"] == "no"
    assert client.post("/guard/sent", json={"claim": first["claim"]}, headers=AUTH).json()["ok"]
    assert client.get("/healthz").json()["missed_texts"] == 0


def test_every_door_is_locked(client):
    for path in ("/apply", "/guard", "/guard/sent", "/webhooks/ghl"):
        assert client.post(path, json={}).status_code == 401, path
        assert client.post(path, json={}, headers={"x-kit-secret": "nope"}).status_code == 401, path
    assert client.get("/api/overview").status_code == 401
    assert client.post("/api/recover", json={}, auth=("a", "pw")).status_code == 403
    assert client.get("/api/overview", auth=("a", "pw")).status_code == 200


def test_signed_webhook_and_its_repeat(client, g):
    cid = client.post("/apply", json=FORM, headers=AUTH).json()["contact_id"]
    raw = json.dumps({"type": "ContactDndUpdate", "id": cid, "dnd": True, "webhookId": "w1"}).encode()
    sig = {"x-ghl-signature": base64.b64encode(KEY.sign(raw)).decode()}
    assert client.post("/webhooks/ghl", content=raw, headers=sig).json() == {"ok": True, "duplicate": False}
    assert client.post("/webhooks/ghl", content=raw, headers=sig).json()["duplicate"]
    assert client.post("/webhooks/ghl", content=raw + b" ", headers=sig).status_code == 401
    g.t = at(12, 15, 1)
    assert client.post("/guard", json={"contact_id": cid, "step": "nb_1"}, headers=AUTH).json()["send"] == "no"


def test_webhook_during_an_outage_can_be_retried(client, g):
    cid = client.post("/apply", json=FORM, headers=AUTH).json()["contact_id"]
    real = g.contact

    async def down(_):
        raise CRMError("down", 503)
    g.contact = down
    hook = {"type": "AppointmentCreate", "appointment": {"contactId": cid}, "webhookId": "w2"}
    assert client.post("/webhooks/ghl", json=hook, headers=AUTH).status_code == 503
    g.contact = real
    assert client.post("/webhooks/ghl", json=hook, headers=AUTH).json() == {"ok": True, "duplicate": False}


def test_bad_applications_get_a_clear_answer(client):
    for form in ({"name": "X"}, {"email": "not-an-email"}, {"phone": "12"}):
        assert client.post("/apply", json=form, headers=AUTH).status_code == 422


def test_live_mode_needs_its_secrets(monkeypatch):
    monkeypatch.setenv("GHL_TOKEN", "t")
    monkeypatch.setenv("KIT_SECRET", "")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    with pytest.raises(SystemExit, match="KIT_SECRET"):
        create_app()


async def test_ghl_requests():
    seen = []

    def handler(r):
        seen.append((r.method, r.url.path, json.loads(r.content) if r.content else None))
        if r.url.path == "/workflows/":
            return httpx.Response(200, json={"workflows": [{"id": "wf2", "name": "RK 2 - Confirmed"}]})
        return httpx.Response(200, json={})
    ghl = GHL("t", "loc", "America/New_York", transport=httpx.MockTransport(handler))
    await ghl.enter("c1", "RK 2 - Confirmed", at(14, 11))
    await ghl.leave("c1", "RK 2 - Confirmed")
    assert ("POST", "/contacts/c1/workflow/wf2", {"eventStartTime": "2027-01-14T11:00:00-05:00"}) in seen
    assert ("DELETE", "/contacts/c1/workflow/wf2", None) in seen
    with pytest.raises(CRMError, match="no workflow called"):
        await ghl.enter("c1", "Missing", None)


async def test_audit_finds_what_is_wrong(tmp_path):
    flows, coach = Flows.load(), Coach(reps=[{"id": "u1", "name": "Ana"}])
    wfs = [{"id": str(i), "name": w.name, "status": "published"} for i, w in enumerate(flows.workflows.values())]
    wfs[0]["status"] = "draft"
    data = {"/locations/loc": {"location": {"timezone": "America/Chicago"}}, "/calendars/": {"calendars": [{"name": "Intro call", "isActive": True}]},
            "/workflows/": {"workflows": wfs}, "/locations/loc/customFields": {"customFields": [{"fieldKey": "contact.rk_claim"}, {"fieldKey": "contact.rk_text"}]},
            "/locations/loc/tags": {"tags": [{"name": "human-takeover"}]},
            "/opportunities/pipelines": {"pipelines": [{"name": "Coaching sales", "stages": [{"name": s} for s in coach.stages]}]}}
    ghl = GHL("t", "loc", coach.timezone, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=data[r.url.path]) if r.url.path in data else httpx.Response(403, json={"message": "no scope"})))
    results = await audit(ghl, coach, flows)
    wrong = [r["what"] for r in results if not r["ok"]]
    assert wrong == ["Timezone is America/New_York", "\"RK 1 - Not booked\" exists once and is published", "Could be read (/users/)"]
    build(coach, flows, str(tmp_path / "c.pdf"), results)
    assert (tmp_path / "c.pdf").read_bytes().startswith(b"%PDF")


def test_coach_file_typos_are_caught(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("coach: A\ntimezon: UTC\n")
    with pytest.raises(SystemExit, match="timezon"):
        load_coach(f)
