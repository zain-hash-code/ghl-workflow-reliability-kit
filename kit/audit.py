"""Check a coach's GoHighLevel account against what the kit needs. Read-only.

    python -m kit.audit --coach config/coach.example.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from dotenv import load_dotenv

from .config import live_settings, load_coach
from .core import TAKEOVER_TAG, Coach
from .crm import CRMError, GHL
from .flows import Flows

FIELDS = ("rk_claim", "rk_text")
BY_HAND = (
    ("Phone number", "The sender number is bought, assigned to this account, and its A2P 10DLC registration is approved"),
    ("Phone number", "A test text from the sender number reaches a real phone"),
    ("Workflows", "In every RK workflow, \"Allow re-entry\" is on and \"Stop on response\" is set the way the coach wants"),
    ("Workflows", "Every SMS step sits behind the guard step and its \"send is yes\" branch"),
    ("Workflows", "Older follow-up and reminder workflows, and the calendar's own SMS notifications, are switched off"),
    ("Calendar", "Availability, meeting length, buffers and minimum notice match what the coach wants"),
    ("Permissions", "Reps can edit contacts and conversations, but not workflows"),
    ("Permissions", "The Private Integration Token has only the scopes listed in kit/crm.py"),
    ("Webhooks", "Appointment, contact DND, contact tag and outbound message webhooks point to the kit"),
    ("Final test", "Apply, book two minutes later, and wait: no \"pick a time\" text arrives"),
    ("Final test", "Move the appointment: the workflow history shows the reminders at the new time"),
    ("Final test", "Text STOP from the test phone: nothing else is sent"),
)


async def audit(ghl: GHL, coach: Coach, flows: Flows) -> list[dict]:
    out: list[dict] = []

    def add(area: str, what: str, ok: bool, fix: str = "") -> None:
        out.append({"area": area, "what": what, "ok": ok, "fix": "" if ok else fix})

    async def get(area: str, path: str, key: str, params: dict | None = None) -> list | dict | None:
        try:
            return (await ghl.call("GET", path, params=params or {})).get(key) or []
        except CRMError as exc:
            add(area, f"Could be read ({path})", False, f"{exc}. Check the token's scopes.")
            return None

    loc = {"locationId": ghl.location_id}
    location = await get("Account", f"/locations/{ghl.location_id}", "location")
    if location is not None:
        tz = location.get("timezone") if location else None
        add("Account", f"Timezone is {coach.timezone}", tz == coach.timezone, f"It is {tz or 'not set'}. Reminders would go out at the wrong hour.")
    cals = await get("Calendar", "/calendars/", "calendars", loc)
    if cals is not None:
        cal = next((c for c in cals if c.get("name") == coach.calendar), None)
        add("Calendar", f"Calendar \"{coach.calendar}\" exists and is active", bool(cal and cal.get("isActive", True)), "Create it, or fix the name in the coach file.")
    found = await get("Workflows", "/workflows/", "workflows", loc)
    if found is not None:
        for w in flows.workflows.values():
            same = [f for f in found if f.get("name") == w.name]
            add("Workflows", f"\"{w.name}\" exists once and is published", len(same) == 1 and same[0].get("status") == "published",
                "It is missing." if not same else "There is more than one with this name." if len(same) > 1 else "It is still a draft.")
    custom = await get("Contact fields", f"/locations/{ghl.location_id}/customFields", "customFields", {"model": "contact"})
    if custom is not None:
        keys = {str(f.get("fieldKey", "")).removeprefix("contact.") for f in custom}
        for f in FIELDS:
            add("Contact fields", f"Field {f} exists", f in keys, f"Add a text field with the key {f}.")
    tags = await get("Contact fields", f"/locations/{ghl.location_id}/tags", "tags")
    if tags is not None:
        add("Contact fields", f"Tag {TAKEOVER_TAG} exists", TAKEOVER_TAG in {t.get("name") for t in tags}, "Add the tag, so reps can pause automation themselves.")
    pipes = await get("Pipeline", "/opportunities/pipelines", "pipelines", loc)
    if pipes is not None:
        pipe = next((p for p in pipes if p.get("name") == coach.pipeline), None)
        missing = [s for s in coach.stages if s not in {x["name"] for x in (pipe or {}).get("stages", [])}]
        add("Pipeline", f"Pipeline \"{coach.pipeline}\" has all stages", bool(pipe) and not missing, "The pipeline is missing." if not pipe else "Missing: " + ", ".join(missing))
    users = await get("Permissions", "/users/", "users", loc)
    if users is not None:
        ids = {u["id"] for u in users}
        for rep in coach.reps:
            add("Permissions", f"Rep {rep['name']} is a user in this account", rep["id"] in ids, "Invite them, or fix the id in the coach file.")
    return out


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Check a GoHighLevel account")
    ap.add_argument("--coach")
    ap.add_argument("--pdf", help="also write the setup checklist with these results")
    a = ap.parse_args()
    live, coach = live_settings(), load_coach(a.coach)
    if not live:
        sys.exit("Set GHL_TOKEN and GHL_LOCATION_ID in .env first. For a blank checklist: python -m kit.checklist")
    results = asyncio.run(audit(GHL(live["token"], live["location_id"], coach.timezone, live["version"]), coach, Flows.load()))
    for r in results:
        print(f"{'ok  ' if r['ok'] else 'FIX '} {r['area']}: {r['what']}{'  ->  ' + r['fix'] if r['fix'] else ''}")
    if a.pdf:
        from .checklist import build
        build(coach, Flows.load(), a.pdf, results)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
