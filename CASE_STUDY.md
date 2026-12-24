# Case study: GoHighLevel workflow reliability kit

> Own demo project by Zain Ul Abideen, built with Claude. Not client work.

GoHighLevel workflows ask one question before each text: should this still go out? That stops wrong, repeated and forgotten messages.

▶️ [Demo video (47 s)](docs/demo.mp4)

## Problem
A lead books at 2:58 and gets "why haven't you booked?" at 3:00. The text was already queued, and removing a contact from a workflow depends on a webhook that can be late or lost. The same gap causes reminders for the old time, double texts after a retry, and duplicate contacts.

## What I built
1. Four workflows (not booked, confirmed, cancelled, no-show), defined in one checked file
2. A guard that reads the live calendar right before each text and says yes only once
3. Routing that keeps each person in exactly one workflow
4. Duplicate handling for applications: one contact, one opportunity, one rep
5. A list of missed texts with a recover button that can't send twice
6. An account audit, a build guide and a per-coach checklist PDF

## Results
Nine incidents replayed on a simulated GoHighLevel, 24 Dec 2026.

| Measure | Common setup | With the kit |
|---|---|---|
| Incidents handled correctly | 0 of 9 | 9 of 9 |
| Checks passed with the kit | | 21 of 21 |
| Automated tests | | 34 |

![Before and after a reschedule](docs/reschedule.png)

## Upwork fields
- **Title** (40/40): GoHighLevel workflows that don't misfire
- **Role:** Sole developer, own demo project (not client work)
- **Description** (510/600): Fixes "booked at 2:58, got a 'why haven't you booked' text at 3:00". Four GoHighLevel workflows (not booked, confirmed, cancelled, no-show) check with a small service right before each text. It reads the live calendar, answers yes only once, and lists anything missed so it can be recovered without a double send. I replayed nine incidents on a simulated account: the common setup failed all nine and the kit passed all nine. Comes with an account audit, a build guide and a setup checklist PDF for each coach.
- **Skills:** GoHighLevel, Marketing Automation, API Integration, Python, CRM Automation
