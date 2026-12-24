"""The rules: which workflow a person belongs in, whether a text may go out now, and how to recover a missed one."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import phonenumbers

from .crm import ACTIVE, CRMError, upcoming
from .flows import Flows, Step
from .store import Store

log = logging.getLogger("kit")
TAKEOVER_TAG = "human-takeover"
UNCLEAR_AFTER = timedelta(minutes=10)
LATE_AFTER = timedelta(minutes=10)


@dataclass
class Coach:
    coach: str = "Demo coach"
    timezone: str = "America/New_York"
    booking_link: str = "https://example.com/book"
    calendar: str = "Intro call"
    pipeline: str = "Coaching sales"
    stages: list[str] = field(default_factory=lambda: ["Applied", "Booked", "Showed", "Won", "Lost"])
    reps: list[dict] = field(default_factory=list)
    sender_number: str = ""
    region: str = "US"


class BadApplication(ValueError):
    pass


def clean_email(value: str) -> str:
    value = (value or "").strip().lower()
    if value and not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[a-z0-9-]{2,}", value):
        raise BadApplication("The email address is not valid")
    return value


def clean_phone(value: str, region: str) -> str:
    if not (value or "").strip():
        return ""
    try:
        number = phonenumbers.parse(value, region)
    except phonenumbers.NumberParseException:
        raise BadApplication("The phone number is not valid") from None
    if not phonenumbers.is_possible_number(number):
        raise BadApplication("The phone number is not valid")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


class Kit:
    def __init__(self, crm: Any, store: Store, flows: Flows, coach: Coach):
        self.crm, self.store, self.flows, self.coach = crm, store, flows, coach
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def now(self) -> datetime:
        return self.store.clock()

    def say(self, at: datetime) -> str:
        local = at.astimezone(ZoneInfo(self.coach.timezone))
        return f"{local:%A, %B} {local.day} at {local.hour % 12 or 12}:{local:%M} {local:%p}"

    # -------------------------------------------------------- application

    async def apply(self, form: dict) -> dict:
        """Application form -> one contact, one open opportunity, one rep. Sending the form twice changes nothing."""
        email, phone = clean_email(form.get("email", "")), clean_phone(form.get("phone", ""), self.coach.region)
        if not email and not phone:
            raise BadApplication("An email address or phone number is needed")
        first, _, last = (form.get("name") or "").strip().partition(" ")
        first, last = form.get("first_name") or first, form.get("last_name") or last
        async with self._locks["intake"]:
            by_email = await self._find(email=email) if email else None
            by_phone = await self._find(phone=phone) if phone else None
            contact = by_email or by_phone
            if by_email and by_phone and by_email["id"] != by_phone["id"]:
                contact = min((by_email, by_phone), key=lambda c: c["created"] or "9")
                other = by_phone if contact is by_email else by_email
                await self.crm.add_tags(contact["id"], ["possible-duplicate"])
                await self.crm.add_note(contact["id"], f"This application's email and phone belong to two contacts. The other one is {other['id']}. Please merge them by hand.")
                self.store.log(contact["id"], "duplicate", "Email and phone matched two different contacts. Tagged for a person to merge.")
            existing = contact is not None
            if existing:
                fill = {k: v for k, v in {"first_name": first, "last_name": last, "email": email, "phone": phone}.items()
                        if v and not contact[k] and not (k in ("email", "phone") and by_email and by_phone)}
                if fill:
                    await self.crm.update_contact(contact["id"], fill)
                self.store.log(contact["id"], "merged", "Same person applied again. Merged into the existing contact.")
            else:
                reps = self.coach.reps
                rep = reps[self.store.next_in_turn("rep") % len(reps)]["id"] if reps else ""
                contact = await self.crm.create_contact({"first_name": first, "last_name": last, "email": email, "phone": phone, "assigned_to": rep})
                self.store.log(contact["id"], "applied", f"New contact{', assigned to ' + rep if rep else ''}")
            for value in filter(None, (email, phone)):
                self.store.run("INSERT OR IGNORE INTO identities(value,contact_id) VALUES(?,?)", value, contact["id"])
            if not await self.crm.open_opportunity(contact["id"]):
                await self.crm.create_opportunity(contact["id"], f"{first} {last}".strip() or email or phone, self.coach.pipeline, self.coach.stages[0], contact["assigned_to"])
        placed = await self.route(contact["id"], cause="application")
        return {"contact_id": contact["id"], "existing": existing, "assigned_to": contact["assigned_to"], "workflow": placed}

    async def _find(self, email: str = "", phone: str = "") -> dict | None:
        """GHL's search can lag a new contact by a few seconds, so our own record is checked first."""
        known = self.store.one("SELECT contact_id FROM identities WHERE value=?", email or phone)
        if known:
            try:
                return await self.crm.contact(known["contact_id"])
            except CRMError as exc:
                if exc.status != 404:
                    raise
                self.store.run("DELETE FROM identities WHERE contact_id=?", known["contact_id"])  # merged or deleted in GHL
        return await self.crm.find(email=email) if email else await self.crm.find(phone=phone)

    # ------------------------------------------------------------ routing

    async def route(self, contact_id: str, cause: str) -> str | None:
        """Put the person in the one workflow that matches the calendar right now, and take them out of the others."""
        async with self._locks[contact_id]:
            person, contact = self.store.person(contact_id), await self.crm.contact(contact_id)
            appts, now = await self.crm.appointments(contact_id), self.now()
            old = self.store.one("SELECT * FROM enrollments WHERE contact_id=?", contact_id)
            nxt, start, appt_id = upcoming(appts, now), None, None
            past = max(appts, key=lambda a: a["updated"], default=None)  # the last thing that happened, not the latest date
            if person["opted_out"] or contact["dnd"] or person["takeover"] or TAKEOVER_TAG in contact["tags"]:
                workflow, episode = None, ""
            elif nxt:
                workflow, start, appt_id = "confirmed", nxt["start"], nxt["id"]
                episode = f"{nxt['id']}@{nxt['start'].astimezone(ZoneInfo('UTC')).isoformat()}"
            elif past and past["status"] in ("cancelled", "noshow", "no_show"):
                workflow, episode = ("cancelled" if past["status"] == "cancelled" else "no_show"), past["id"]
            elif past and past["status"] in ("showed", "completed"):
                workflow, episode = None, ""
            elif past and past["status"] in ACTIVE:  # it just happened and nobody has marked it yet
                return old["workflow"] if old else None
            elif cause == "application" or (old and old["workflow"] == "not_booked"):
                workflow = "not_booked"
                episode = old["episode"] if old and old["workflow"] == "not_booked" else "application-" + uuid.uuid4().hex[:8]
            else:
                workflow, episode = None, ""
            if old and (old["workflow"], old["episode"]) == (workflow, episode) and old["ghl_synced"]:
                return workflow
            if not old and workflow is None:
                return None
            fresh = not old or (old["workflow"], old["episode"]) != (workflow, episode)
            # Our record changes first. From here on the guard refuses texts from the old workflow, even if GHL fails below.
            with self.store.tx() as db:
                if workflow and fresh:
                    db.execute("INSERT OR REPLACE INTO enrollments VALUES(?,?,?,?,?,?,0)",
                               (contact_id, workflow, episode, self.store.now(), appt_id, start.isoformat() if start else None))
                elif not workflow:
                    db.execute("UPDATE enrollments SET workflow=NULL, episode='', ghl_synced=0 WHERE contact_id=?", (contact_id,))
            if fresh:
                self.store.log(contact_id, "moved", f"{self._name(old['workflow'] if old else None)} to {self._name(workflow)}" +
                               (f", {self.say(start)}" if start else "") + f" ({cause})")
            try:
                for key, w in self.flows.workflows.items():
                    if key != workflow or (old and old["workflow"] == workflow and fresh):
                        await self.crm.leave(contact_id, w.name)
                if workflow and (fresh or not old["ghl_synced"]):
                    await self.crm.enter(contact_id, self.flows.workflows[workflow].name, start)
                self.store.run("UPDATE enrollments SET ghl_synced=1 WHERE contact_id=?", contact_id)
            except CRMError as exc:
                self.store.log(contact_id, "sync_failed", f"GoHighLevel didn't move the contact, so the guard is holding the texts: {exc}")
            return workflow

    def _name(self, key: str | None) -> str:
        return self.flows.workflows[key].name if key else "no workflow"

    async def on_webhook(self, p: dict) -> None:
        kind = p.get("type")
        contact_id = (p.get("appointment") or {}).get("contactId") or p.get("contactId") or (p.get("id") if str(kind).startswith("Contact") else None)
        if not contact_id:
            return
        if kind == "ContactDndUpdate":
            on = bool(p.get("dnd")) or ((p.get("dndSettings") or {}).get("SMS") or {}).get("status") in ("active", "permanent")
            self.store.person(contact_id)
            self.store.run("UPDATE people SET opted_out=? WHERE contact_id=?", int(on), contact_id)
            self.store.log(contact_id, "opt_out" if on else "opt_in", "Do Not Disturb turned " + ("on" if on else "off"))
        elif kind == "ContactTagUpdate" or (kind == "OutboundMessage" and p.get("userId")):
            on = kind == "OutboundMessage" or TAKEOVER_TAG in (p.get("tags") or [])
            was = self.store.person(contact_id)["takeover"]
            if on == bool(was):
                return
            self.store.run("UPDATE people SET takeover=? WHERE contact_id=?", int(on), contact_id)
            self.store.log(contact_id, "takeover" if on else "handback", "A person has this conversation" if on else "Automation may continue")
            if on and kind == "OutboundMessage":
                await self.crm.add_tags(contact_id, [TAKEOVER_TAG])
        elif kind not in ("AppointmentCreate", "AppointmentUpdate", "AppointmentDelete"):
            return
        await self.route(contact_id, cause={"AppointmentCreate": "booked", "AppointmentUpdate": "appointment changed", "AppointmentDelete": "appointment deleted"}.get(kind, "contact changed"))

    # -------------------------------------------------------------- guard

    async def _why_not(self, contact_id: str, step: Step, enr: dict | None) -> tuple[str, str] | None:
        """(verdict, reason) when a text must not go out now. Reads GHL live, so a lost webhook doesn't matter."""
        if not enr or enr["workflow"] != step.workflow:
            return "no", f"The person is now in {self._name(enr['workflow'] if enr else None)}"
        contact, person = await self.crm.contact(contact_id), self.store.person(contact_id)
        if contact["dnd"] or person["opted_out"]:
            return "no", "The person opted out"
        if person["takeover"] or TAKEOVER_TAG in contact["tags"]:
            return "no", "A person has this conversation"
        appts, now = await self.crm.appointments(contact_id), self.now()
        booked = upcoming(appts, now)
        if self.flows.workflows[step.workflow].needs == "no_upcoming_appointment":
            if booked:
                return "no", f"Already booked for {self.say(booked['start'])}"
        else:
            appt = next((a for a in appts if a["id"] == enr["appointment_id"]), None)
            planned = datetime.fromisoformat(enr["appointment_start"])
            if not appt or appt["status"] not in ACTIVE:
                return "no", "The appointment was cancelled"
            if appt["start"] != planned:
                return "no", f"The appointment moved to {self.say(appt['start'])}"
            if now >= planned:
                return "no", "The appointment has already started"
        if self.flows.opens_at(now, self.coach.timezone) > now:
            return "wait", "Outside texting hours"
        return None

    def render(self, step: Step, contact: dict, enr: dict) -> str:
        start = enr.get("appointment_start")
        return step.text.format(first_name=contact["first_name"] or "there", booking_link=self.coach.booking_link,
                                appointment_time=self.say(datetime.fromisoformat(start)) if start else "")

    async def guard(self, contact_id: str, step_key: str, appointment_start: str | None = None) -> dict:
        """Called by the GHL workflow right before each text. Only `send: yes` may send, and it is given once per text."""
        step = self.flows.steps.get(step_key)
        if step is None:
            return {"send": "no", "reason": f"Unknown step '{step_key}'"}
        async with self._locks[contact_id]:
            enr = self.store.one("SELECT * FROM enrollments WHERE contact_id=?", contact_id)
            if appointment_start and enr and enr["appointment_start"]:
                asked = datetime.fromisoformat(appointment_start)
                if asked.tzinfo is None:
                    asked = asked.replace(tzinfo=ZoneInfo(self.coach.timezone))
                if asked != datetime.fromisoformat(enr["appointment_start"]):
                    return self._refuse(contact_id, step_key, "no", "This reminder is for the old appointment time")
            try:
                blocked = await self._why_not(contact_id, step, enr)
                if blocked:
                    if blocked[0] == "no" and enr and enr["workflow"] == step.workflow:  # decided, so it isn't "missed" later
                        self.store.run("INSERT OR IGNORE INTO ledger(claim,contact_id,step,episode,status,claimed_at,done_at,note) VALUES(?,?,?,?,'dropped',?,?,?)",
                                       uuid.uuid4().hex, contact_id, step_key, enr["episode"], self.store.now(), self.store.now(), blocked[1])
                    return self._refuse(contact_id, step_key, *blocked)
                text = self.render(step, await self.crm.contact(contact_id), enr)
            except CRMError as exc:  # can't check, so don't send. The sweep picks it up later.
                return self._refuse(contact_id, step_key, "no", f"GoHighLevel could not be checked: {exc}")
            claim = uuid.uuid4().hex
            won = self.store.run("INSERT OR IGNORE INTO ledger(claim,contact_id,step,episode,status,text,claimed_at) VALUES(?,?,?,?,'claimed',?,?)",
                                 claim, contact_id, step_key, enr["episode"], text, self.store.now())
            if not won:
                return self._refuse(contact_id, step_key, "no", "This text was already sent")
            return {"send": "yes", "claim": claim, "text": text, "reason": "All checks passed"}

    def _refuse(self, contact_id: str, step: str, verdict: str, reason: str) -> dict:
        self.store.log(contact_id, "held" if verdict == "wait" else "blocked", f"{step}: {reason}")
        return {"send": verdict, "reason": reason, "claim": "", "text": ""}

    def confirm(self, claim: str) -> bool:
        """Called by the GHL workflow right after the text."""
        done = self.store.run("UPDATE ledger SET status='sent', done_at=? WHERE claim=? AND status='claimed'", self.store.now(), claim)
        if done:
            row = self.store.one("SELECT * FROM ledger WHERE claim=?", claim)
            self.store.log(row["contact_id"], "sent", f"{row['step']}: {row['text']}")
        return bool(done)

    # ----------------------------------------------------------- recovery

    def missed(self) -> list[dict]:
        """Texts that should have gone out but have no confirmed send: the webhook failed, or the send was unclear."""
        now, out = self.now(), []
        for enr in self.store.rows("SELECT * FROM enrollments WHERE workflow IS NOT NULL"):
            entered = datetime.fromisoformat(enr["entered_at"])
            start = datetime.fromisoformat(enr["appointment_start"]) if enr["appointment_start"] else None
            for step in self.flows.workflows[enr["workflow"]].steps:
                due = step.due(entered, start)
                if due is None:
                    continue
                due = self.flows.opens_at(due, self.coach.timezone)
                row = self.store.one("SELECT * FROM ledger WHERE contact_id=? AND step=? AND episode=?", enr["contact_id"], step.key, enr["episode"])
                if row is None and due + LATE_AFTER <= now:
                    out.append({"contact_id": enr["contact_id"], "step": step.key, "due": due.isoformat(), "problem": "GoHighLevel never asked for this text"})
                elif row and row["status"] == "claimed" and datetime.fromisoformat(row["claimed_at"]) + UNCLEAR_AFTER <= now:
                    out.append({"contact_id": enr["contact_id"], "step": step.key, "due": due.isoformat(), "claim": row["claim"],
                                "problem": "Allowed, but the send was never confirmed"})
        return out

    async def recover(self, contact_id: str, step_key: str) -> dict:
        """Bring one missed text back. Checks GHL first, so it can't go out twice, and drops it if it no longer makes sense."""
        item = next((m for m in self.missed() if (m["contact_id"], m["step"]) == (contact_id, step_key)), None)
        if item is None:
            return {"result": "nothing", "reason": "There is nothing to recover for this text"}
        async with self._locks[contact_id]:
            enr, step = self.store.one("SELECT * FROM enrollments WHERE contact_id=?", contact_id), self.flows.steps[step_key]
            row = self.store.one("SELECT * FROM ledger WHERE contact_id=? AND step=? AND episode=?", contact_id, step_key, enr["episode"])
            if row and row["status"] != "claimed":
                return {"result": "nothing", "reason": "Someone already recovered this text"}
            text = row["text"] if row else self.render(step, await self.crm.contact(contact_id), enr)
            since = datetime.fromisoformat(row["claimed_at"] if row else item["due"]) - timedelta(minutes=2)
            if any(self._same(text, sent) for sent in await self.crm.sent_since(contact_id, since)):
                self._settle(contact_id, step_key, enr["episode"], text, "sent", "Found in the conversation, so it was not sent again")
                return {"result": "already_sent", "reason": "The text is in the conversation, so it was not sent again"}
            blocked = await self._why_not(contact_id, step, enr)
            if blocked and blocked[0] == "wait":
                return {"result": "wait", "reason": blocked[1]}
            if blocked:
                self._settle(contact_id, step_key, enr["episode"], text, "dropped", blocked[1])
                return {"result": "dropped", "reason": blocked[1]}
            # Take the claim again before sending. If the send fails unclearly, it is listed again and re-checked, not repeated blindly.
            self._settle(contact_id, step_key, enr["episode"], text, "claimed", "Recovery")
            try:
                await self.crm.send_sms(contact_id, text)
            except CRMError as exc:
                return {"result": "unclear", "reason": f"{exc}. Checked again in 10 minutes."}
            self._settle(contact_id, step_key, enr["episode"], text, "sent", "Recovered")
            return {"result": "sent", "reason": "Sent now"}

    @staticmethod
    def _same(a: str, b: str) -> bool:
        plain = lambda s: re.sub(r"\W+", "", s).lower()
        return plain(a) == plain(b)

    def _settle(self, contact_id: str, step: str, episode: str, text: str, status: str, note: str) -> None:
        self.store.run("INSERT INTO ledger(claim,contact_id,step,episode,status,text,claimed_at,done_at,note) VALUES(?,?,?,?,?,?,?,?,?) "
                       "ON CONFLICT(contact_id,step,episode) DO UPDATE SET status=excluded.status, claimed_at=excluded.claimed_at, done_at=excluded.done_at, note=excluded.note",
                       uuid.uuid4().hex, contact_id, step, episode, status, text, self.store.now(), None if status == "claimed" else self.store.now(), note)
        if status != "claimed":
            self.store.log(contact_id, "recovered" if status == "sent" else status, f"{step}: {note}")

    async def resync(self) -> int:
        """Retry moves GHL refused earlier, and catch bookings whose webhook never arrived."""
        rows = self.store.rows("SELECT contact_id FROM enrollments WHERE workflow IS NOT NULL OR ghl_synced=0")
        moved = 0
        for r in rows:
            before = self.store.one("SELECT workflow, episode, ghl_synced FROM enrollments WHERE contact_id=?", r["contact_id"])
            try:
                await self.route(r["contact_id"], cause="regular check")
            except CRMError as exc:
                log.warning("resync %s: %s", r["contact_id"], exc)
                continue
            moved += before != self.store.one("SELECT workflow, episode, ghl_synced FROM enrollments WHERE contact_id=?", r["contact_id"])
        return moved


def form_key(form: dict) -> str:
    return "form:" + hashlib.sha256(repr(sorted((k, str(v)) for k, v in form.items())).encode()).hexdigest()
