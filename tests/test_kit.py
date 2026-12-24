import asyncio
from datetime import timedelta

import pytest

from kit.core import BadApplication, clean_phone
from kit.crm import CRMError
from kit.simulator import INCIDENTS, SimGHL, at, play


@pytest.fixture
def g():
    return SimGHL()


async def lena(g):
    return await g.apply("Lena Park", "lena@example.com", "(212) 555-0147")


@pytest.mark.parametrize("key", [i[0] for i in INCIDENTS])
async def test_incident(key):
    r = await play(key)
    assert [c["what"] for c in r["after"]["checks"] if not c["ok"]] == []
    assert r["before_broken"], "the common setup should show the problem"


async def test_only_one_of_many_simultaneous_requests_may_send(g):
    c = await lena(g)
    g.t = at(12, 15, 1)
    answers = await asyncio.gather(*(g.kit.guard(c, "nb_1") for _ in range(20)))
    assert [a["send"] for a in answers].count("yes") == 1


async def test_simultaneous_duplicate_applications_make_one_contact(g):
    form = {"name": "Lena Park", "email": "lena@example.com", "phone": "2125550147"}
    results = await asyncio.gather(*(g.kit.apply(form) for _ in range(5)))
    assert len({r["contact_id"] for r in results}) == len(g.contacts) == len(g.opps) == 1


async def test_a_person_can_go_through_the_same_workflow_again_later(g):
    c = await lena(g)
    a = await g.book(c, at(13, 11))
    await g.until(at(13, 9))
    await g.status(a, "cancelled")
    await g.forward(hours=1)
    b = await g.book(c, at(20, 11))
    await g.until(at(19, 9))
    await g.status(b, "cancelled")
    await g.forward(hours=1)
    assert sum("is cancelled" in m["text"] for m in g.outbox) == 2


async def test_moving_away_and_back_does_not_repeat_reminders(g):
    c = await lena(g)
    a = await g.book(c, at(14, 11))
    await g.until(at(13, 12))  # the 24 h reminder for Thursday 11:00 went out
    await g.move(a, at(15, 11))
    await g.move(a, at(14, 11))
    await g.until(at(14, 12))
    assert sum(m["text"].startswith("Reminder") for m in g.outbox) == 1


async def test_reminder_that_is_too_late_is_skipped(g):
    c = await lena(g)
    await g.book(c, at(12, 17, 30))
    await g.until(at(12, 18))
    assert not any(m["text"].startswith("Reminder") for m in g.outbox)
    assert sum("See you in an hour" in m["text"] for m in g.outbox) == 1 and g.kit.missed() == []


async def test_nothing_is_sent_when_ghl_cannot_be_checked_and_it_can_be_recovered(g):
    c = await lena(g)
    real = g.appointments

    async def down(cid):
        raise CRMError("GoHighLevel 503", 503)
    g.appointments = down
    await g.until(at(12, 15, 20))
    assert g.outbox == []
    g.appointments = real
    assert (await g.kit.recover(c, "nb_1"))["result"] == "sent" and len(g.outbox) == 1


async def test_failed_recovery_send_is_checked_again_not_repeated(g):
    c = await lena(g)
    g.guard_ok = False
    await g.until(at(12, 15, 20))
    real = g.send_sms

    async def sends_but_times_out(cid, text):
        await real(cid, text)
        raise CRMError("timeout")
    g.send_sms = sends_but_times_out
    assert (await g.kit.recover(c, "nb_1"))["result"] == "unclear"
    assert (await g.kit.recover(c, "nb_1"))["result"] == "nothing"  # not for the next 10 minutes
    g.t += timedelta(minutes=11)
    assert (await g.kit.recover(c, "nb_1"))["result"] == "already_sent" and len(g.outbox) == 1


async def test_refused_texts_are_not_listed_as_missed(g):
    c = await lena(g)
    g.webhooks_ok = False
    await g.book(c, at(14, 11))
    await g.until(at(12, 15, 30))
    assert g.kit.missed() == []


async def test_texts_wait_for_the_morning(g):
    g.t = at(12, 20, 55)
    await lena(g)
    await g.until(at(13, 7, 59))
    assert g.outbox == [] and g.kit.missed() == []
    await g.until(at(13, 8, 1))
    assert len(g.outbox) == 1


async def test_reps_take_turns_and_keep_their_contacts(g):
    ids = [await g.apply(f"P{i}", f"p{i}@example.com", "") for i in range(4)]
    assert [g.contacts[i]["assigned_to"] for i in ids] == ["ana", "ben", "ana", "ben"]
    again = await g.kit.apply({"name": "P0", "email": "P0@example.com"})
    assert again["assigned_to"] == "ana"


async def test_email_and_phone_of_two_people_are_flagged_not_merged(g):
    a = await g.apply("Lena Park", "lena@example.com", "")
    await g.forward(minutes=1)
    b = await g.apply("Max Park", "", "2125550147")
    r = await g.kit.apply({"name": "Lena Park", "email": "lena@example.com", "phone": "2125550147"})
    assert r["contact_id"] == a and "possible-duplicate" in g.contacts[a]["tags"] and b in g.notes[0]["body"]
    assert g.contacts[a]["phone"] == ""  # the other person's number isn't copied over


async def test_handback_lets_automation_continue(g):
    c = await lena(g)
    await g.human_reply(c, "Hi")
    g.contacts[c]["tags"].clear()
    await g.kit.on_webhook({"type": "ContactTagUpdate", "id": c, "tags": []})
    await g.book(c, at(14, 11))
    await g.forward(minutes=1)
    assert any("You're booked" in m["text"] for m in g.outbox)


def test_phone_formats():
    assert {clean_phone(p, "US") for p in ("(212) 555-0147", "212.555.0147", "+1 212 555 0147", "12125550147")} == {"+12125550147"}
    assert clean_phone("", "US") == ""
    with pytest.raises(BadApplication):
        clean_phone("12", "US")
