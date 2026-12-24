"""A small GoHighLevel: contacts, calendar, workflow timers and a text outbox on a virtual clock.

It plays each incident twice. "Before" is the common setup: one follow-up workflow per trigger, no exits, no guard.
"With the kit" runs the same events through the real rules in core.py. No real accounts, no real texts.

    python -m kit.simulator      # prints the results, writes docs/incident-report.json
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import Coach, Kit
from .crm import CRMError
from .flows import Flows
from .store import Store

TZ = ZoneInfo("America/New_York")
T0 = datetime(2027, 1, 12, 14, 45, tzinfo=TZ)  # Tuesday 2:45 PM
DEMO = Coach(coach="Northline Coaching", reps=[{"id": "ana", "name": "Ana"}, {"id": "ben", "name": "Ben"}])


@dataclass
class Timer:
    at: datetime
    contact_id: str
    workflow: str
    step: str
    start: datetime | None


class SimGHL:
    def __init__(self, start: datetime = T0, with_kit: bool = True):
        self.t = start
        self.with_kit = with_kit
        self.contacts: dict[str, dict] = {}
        self.appts: dict[str, dict] = {}
        self.outbox: list[dict] = []
        self.notes: list[dict] = []
        self.opps: list[dict] = []
        self.timers: list[Timer] = []
        self.events: list[dict] = []
        self.flows = Flows.load()
        self.names = {w.name: k for k, w in self.flows.workflows.items()}
        self.kit = Kit(self, Store(":memory:", lambda: self.t), self.flows, DEMO)
        self.webhooks_ok = True      # appointment webhooks reach the kit
        self.guard_ok = True         # the guard step's web request gets through
        self.removal_ok = True       # GHL accepts "remove from workflow"
        self.confirm_ok = True       # the "sent" step's web request gets through
        self.guard_twice = False     # GHL retries the guard step
        self.n = 0

    def _id(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    def note(self, text: str, kind: str = "event") -> None:
        self.events.append({"at": self.t.isoformat(), "kind": kind, "text": text})

    # ----------------------------------------------- the API the kit uses

    async def contact(self, cid: str) -> dict:
        if cid not in self.contacts:
            raise CRMError("Contact not found", 404)
        return copy.deepcopy(self.contacts[cid])

    async def find(self, email: str = "", phone: str = "") -> dict | None:
        return next((copy.deepcopy(c) for c in self.contacts.values() if (email and c["email"] == email) or (phone and c["phone"] == phone)), None)

    async def create_contact(self, data: dict) -> dict:
        cid = self._id("contact")
        self.contacts[cid] = {"id": cid, "first_name": data["first_name"], "last_name": data["last_name"], "email": data["email"], "phone": data["phone"],
                              "tags": [], "assigned_to": data.get("assigned_to", ""), "created": self.t.isoformat(), "dnd": False}
        return copy.deepcopy(self.contacts[cid])

    async def update_contact(self, cid: str, data: dict) -> None:
        self.contacts[cid].update(data)

    async def add_tags(self, cid: str, tags: list[str]) -> None:
        self.contacts[cid]["tags"] += [t for t in tags if t not in self.contacts[cid]["tags"]]

    async def add_note(self, cid: str, body: str) -> None:
        self.notes.append({"contact_id": cid, "body": body})

    async def appointments(self, cid: str) -> list[dict]:
        return [dict(a) for a in self.appts.values() if a["contact_id"] == cid]

    async def sent_since(self, cid: str, since: datetime) -> list[str]:
        return [m["text"] for m in self.outbox if m["contact_id"] == cid and datetime.fromisoformat(m["at"]) >= since]

    async def send_sms(self, cid: str, text: str) -> str:
        self.outbox.append({"at": self.t.isoformat(), "contact_id": cid, "to": self.contacts[cid]["phone"], "text": text})
        return self._id("msg")

    async def enter(self, cid: str, workflow: str, start: datetime | None) -> None:
        w = self.flows.workflows[self.names[workflow]]
        for s in w.steps:
            due = s.due(self.t, start)
            if due:
                self.timers.append(Timer(due, cid, w.key, s.key, start))

    async def leave(self, cid: str, workflow: str) -> None:
        if not self.removal_ok:
            raise CRMError("GoHighLevel 500 (simulated)", 500)
        self.timers = [t for t in self.timers if (t.contact_id, t.workflow) != (cid, self.names[workflow])]

    async def open_opportunity(self, cid: str) -> dict | None:
        return next((o for o in self.opps if o["contact_id"] == cid), None)

    async def create_opportunity(self, cid: str, name: str, pipeline: str, stage: str, assigned_to: str) -> str:
        self.opps.append({"id": self._id("opp"), "contact_id": cid, "stage": stage, "assigned_to": assigned_to})
        return self.opps[-1]["id"]

    # -------------------------------------------------- what people do

    async def apply(self, name: str, email: str, phone: str) -> str:
        self.note(f"{name} applies with {email}, {phone}")
        if self.with_kit:
            return (await self.kit.apply({"name": name, "email": email, "phone": phone}))["contact_id"]
        first, _, last = name.partition(" ")
        rep = DEMO.reps[len(self.contacts) % 2]["id"]
        c = await self.create_contact({"first_name": first, "last_name": last, "email": email, "phone": phone, "assigned_to": rep})
        await self.create_opportunity(c["id"], name, "", "Applied", rep)
        await self.enter(c["id"], self.flows.workflows["not_booked"].name, None)
        return c["id"]

    async def _tell(self, kind: str, appt: dict) -> None:
        if self.with_kit and self.webhooks_ok:
            await self.kit.on_webhook({"type": kind, "appointment": {"contactId": appt["contact_id"]}})

    async def book(self, cid: str, start: datetime) -> str:
        a = {"id": self._id("appt"), "contact_id": cid, "start": start, "status": "confirmed", "updated": self.t}
        self.appts[a["id"]] = a
        self.note(f"Books {self.kit.say(start)}")
        if not self.with_kit:
            await self.enter(cid, self.flows.workflows["confirmed"].name, start)
        await self._tell("AppointmentCreate", a)
        return a["id"]

    async def move(self, aid: str, start: datetime) -> None:
        self.appts[aid].update(start=start, updated=self.t)
        self.note(f"Moves it to {self.kit.say(start)}")
        await self._tell("AppointmentUpdate", self.appts[aid])  # before: the old reminders simply stay

    async def status(self, aid: str, status: str) -> None:
        self.appts[aid].update(status=status, updated=self.t)
        self.note({"cancelled": "Cancels the appointment", "noshow": "Doesn't show up"}[status])
        if not self.with_kit and status == "noshow":
            await self.enter(self.appts[aid]["contact_id"], self.flows.workflows["no_show"].name, None)
        if not self.with_kit and status == "cancelled":
            await self.enter(self.appts[aid]["contact_id"], self.flows.workflows["cancelled"].name, None)
        await self._tell("AppointmentUpdate", self.appts[aid])

    async def human_reply(self, cid: str, text: str) -> None:
        self.note(f"Ana types in GoHighLevel: {text}")
        if self.with_kit:
            await self.kit.on_webhook({"type": "OutboundMessage", "contactId": cid, "userId": "ana", "body": text})

    async def stop(self, cid: str) -> None:
        self.note("Texts STOP")
        self.contacts[cid]["dnd"] = True
        if self.with_kit:
            await self.kit.on_webhook({"type": "ContactDndUpdate", "id": cid, "dnd": True})

    # --------------------------------------------------------- the clock

    async def until(self, moment: datetime) -> None:
        while True:
            due = sorted((t for t in self.timers if t.at <= moment), key=lambda t: t.at)
            if not due:
                break
            timer = due[0]
            self.timers.remove(timer)
            self.t = max(self.t, timer.at)
            await self._fire(timer)
        self.t = moment

    async def forward(self, **kw) -> None:
        await self.until(self.t + timedelta(**kw))

    async def _fire(self, t: Timer) -> None:
        step = self.flows.steps[t.step]
        if not self.with_kit:
            if self.contacts[t.contact_id]["dnd"]:
                return
            enr = {"appointment_start": t.start.isoformat() if t.start else None}
            await self.send_sms(t.contact_id, self.kit.render(step, self.contacts[t.contact_id], enr))
            return
        if not self.guard_ok:
            self.note(f"The guard request for {t.step} fails. No answer, so no text.", "blocked")
            return
        answers = [await self.kit.guard(t.contact_id, t.step, t.start.isoformat() if t.start else None) for _ in range(2 if self.guard_twice else 1)]
        for a in answers:
            if a["send"] == "wait":
                self.timers.append(Timer(self.flows.opens_at(self.t, DEMO.timezone), t.contact_id, t.workflow, t.step, t.start))
            elif a["send"] == "yes":
                await self.send_sms(t.contact_id, a["text"])
                if self.confirm_ok:
                    self.kit.confirm(a["claim"])
            else:
                self.note(f"Text held back: {a['reason']}", "blocked")


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=TZ)


# Each incident returns (what to check, ok) pairs.

async def booked_258(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    await g.until(at(12, 14, 58))
    await g.book(c, at(14, 11))
    await g.until(at(12, 16))
    texts = [m["text"] for m in g.outbox]
    return [("No \"you haven't picked a time\" text after she booked", not any("haven't picked" in t for t in texts)),
            ("She still gets the booking confirmation", sum("You're booked" in t for t in texts) == 1)]


async def duplicate(g: SimGHL):
    await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    await g.forward(minutes=4)
    await g.apply("lena park", "Lena@Example.com ", "+1 212 555 0147")
    await g.until(at(12, 16))
    return [("One contact", len(g.contacts) == 1), ("One opportunity", len(g.opps) == 1),
            ("One rep", len({c["assigned_to"] for c in g.contacts.values()}) == 1), ("One follow-up text", len(g.outbox) == 1)]


async def removal_fails(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    await g.until(at(12, 14, 58))
    g.webhooks_ok = g.removal_ok = False
    if g.with_kit:
        g.note("The booking webhook is lost, and the old text stays in GoHighLevel's queue", "blocked")
    await g.book(c, at(14, 11))
    await g.until(at(12, 16))
    out = [("The queued text was stopped by the check right before sending", not any("haven't picked" in m["text"] for m in g.outbox))]
    if g.with_kit:
        g.webhooks_ok = g.removal_ok = True
        await g.kit.resync()
        await g.forward(minutes=1)
    return out + [("The regular check then finds the booking and confirms it", sum("You're booked" in m["text"] for m in g.outbox) == 1)]


async def reschedule(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    a = await g.book(c, at(14, 11))
    await g.until(at(13, 9))
    await g.move(a, at(15, 16))
    await g.until(at(15, 17))
    reminders = [(datetime.fromisoformat(m["at"]), m["text"]) for m in g.outbox if "Reminder" in m["text"] or "hour" in m["text"]]
    return [("Every reminder shows the new time", bool(reminders) and all("Friday, January 15 at 4:00 PM" in t for _, t in reminders)),
            ("They go out 24 hours and 1 hour before the new time", [r[0] for r in reminders] == [at(14, 16), at(15, 15)])]


async def cancel_and_no_show(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    a = await g.book(c, at(14, 11))
    await g.until(at(12, 15, 30))
    await g.status(a, "cancelled")
    await g.until(at(12, 17))
    b = await g.book(c, at(13, 15))
    await g.until(at(13, 15, 20))
    await g.status(b, "noshow")
    await g.until(at(14, 12))
    texts = [m["text"] for m in g.outbox]
    return [("One \"cancelled\" text and one \"we missed you\" text", sum("is cancelled" in t for t in texts) == 1 and sum("missed you" in t for t in texts) == 1),
            ("No reminders for the cancelled call", not any("January 14 at 11" in t and ("Reminder" in t or "hour" in t) for t in texts)),
            ("No follow-up from the old cancellation after she booked again", not any("happy to find you a new time" in t for t in texts))]


async def retry_twice(g: SimGHL):
    g.guard_twice = True
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    g.note("GoHighLevel retries the step, so every text is requested twice", "blocked")
    if not g.with_kit:  # a retried step simply runs again
        g.timers += [copy.copy(t) for t in g.timers]
    await g.until(at(12, 16))
    return [("The text goes out once", len(g.outbox) == 1)]


async def broken_webhook(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    d = await g.apply("Omar Reyes", "omar@example.com", "(212) 555-0162")
    g.guard_ok = False
    if not g.with_kit:  # the failing step ends the workflow run
        g.note("The workflow's web request fails and the run stops", "blocked")
        g.timers = [t for t in g.timers if t.at > at(12, 15, 5)]
    await g.until(at(12, 15, 20))
    g.guard_ok = True
    await g.book(d, at(14, 11))
    if not g.with_kit:
        await g.until(at(12, 16))
        return [("Lena's missed text was found and sent once", sum(m["contact_id"] == c and "haven't picked" in m["text"] for m in g.outbox) == 1)]
    listed = g.kit.missed()
    g.note(f"Recovery list: {len(listed)} missed text", "event")
    first, again = await g.kit.recover(c, "nb_1"), await g.kit.recover(c, "nb_1")
    omar = await g.kit.recover(d, "nb_1")
    await g.until(at(12, 16))
    mine = [m for m in g.outbox if m["contact_id"] == c]
    return [("Lena's missed text was found and sent once", first["result"] == "sent" and len(mine) == 1),
            ("Pressing Recover again sends nothing", again["result"] == "nothing"),
            ("Omar booked in the meantime, so his old text was not sent", omar["result"] == "nothing" and not any(m["contact_id"] == d and "haven't picked" in m["text"] for m in g.outbox))]


async def unclear_send(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    g.confirm_ok = False
    await g.until(at(12, 15, 30))
    if not g.with_kit:
        g.note("Nobody knows if the text went out, so someone sends it again by hand", "blocked")
        await g.send_sms(c, g.outbox[0]["text"])
        return [("The text went out once", len(g.outbox) == 1)]
    g.note("The text went out, but the confirmation request was lost", "blocked")
    listed, result = g.kit.missed(), await g.kit.recover(c, "nb_1")
    return [("The text is listed as unclear", len(listed) == 1 and "never confirmed" in listed[0]["problem"]),
            ("Recovery finds it in the conversation and does not send it again", result["result"] == "already_sent" and len(g.outbox) == 1)]


async def takeover_and_stop(g: SimGHL):
    c = await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")
    d = await g.apply("Omar Reyes", "omar@example.com", "(212) 555-0162")
    await g.until(at(12, 14, 55))
    await g.human_reply(c, "Hi Lena, Ana here. Shall we talk now?")
    await g.stop(d)
    await g.until(at(16, 12))
    return [("No automatic texts to Lena after Ana stepped in", not any(m["contact_id"] == c for m in g.outbox)),
            ("No texts to Omar after STOP", not any(m["contact_id"] == d for m in g.outbox))]


INCIDENTS = [
    ("booked258", "Booked at 2:58, nagged at 3:00", "The complaint from the job post.", booked_258),
    ("queued", "Booked while a text is queued, and the webhook is lost", "The hard version: GoHighLevel never says she booked.", removal_fails),
    ("reschedule", "The call moves to another day", "Reminders have to move with it.", reschedule),
    ("duplicate", "The same person applies twice", "Different capitals, different phone format.", duplicate),
    ("cancel", "Cancelled, rebooked, then a no-show", "Three workflows in two days.", cancel_and_no_show),
    ("retry", "GoHighLevel retries a step", "The same text is requested twice.", retry_twice),
    ("broken", "A webhook breaks at 3:00", "Texts are missed, then recovered.", broken_webhook),
    ("unclear", "Did that text go out?", "The confirmation is lost after sending.", unclear_send),
    ("human", "A person takes over, another says STOP", "Automation has to go quiet at once.", takeover_and_stop),
]


async def play(key: str) -> dict:
    _, title, story, script = next(i for i in INCIDENTS if i[0] == key)
    sides = {}
    for side, with_kit in (("before", False), ("after", True)):
        g = SimGHL(with_kit=with_kit)
        checks = await script(g)
        sides[side] = {"checks": [{"what": w, "ok": bool(ok)} for w, ok in checks], "events": g.events,
                       "texts": [{**m, "name": g.contacts[m["contact_id"]]["first_name"]} for m in g.outbox], "contacts": len(g.contacts)}
    return {"key": key, "title": title, "story": story, "passed": all(c["ok"] for c in sides["after"]["checks"]),
            "before_broken": not all(c["ok"] for c in sides["before"]["checks"]), **sides}


async def play_all() -> list[dict]:
    return [await play(i[0]) for i in INCIDENTS]


def main() -> None:
    results = asyncio.run(play_all())
    for r in results:
        print(f"\n{r['title']}")
        for i, c in enumerate(r["after"]["checks"]):
            b = r["before"]["checks"][i]["ok"] if i < len(r["before"]["checks"]) else None
            print(f"   before {'ok  ' if b else 'FAIL' if b is not None else 'n/a '}   with the kit {'ok  ' if c['ok'] else 'FAIL'}   {c['what']}")
    out = Path("docs/incident-report.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps([{"title": r["title"], "before": r["before"]["checks"], "with_the_kit": r["after"]["checks"]} for r in results], indent=2) + "\n", encoding="utf-8")
    sys.exit(0 if all(r["passed"] for r in results) else 1)


if __name__ == "__main__":
    main()
