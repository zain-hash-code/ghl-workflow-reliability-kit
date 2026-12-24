# GoHighLevel workflow reliability kit

Fixes the "booked at 2:58, got a *why haven't you booked* text at 3:00" problem. Every workflow asks this kit right before each text whether it should still go out. The kit checks the live calendar, answers yes only once, and lists any text that went missing.

> Own demo project by Zain Ul Abideen, built with Claude. Not client work.

## Demo
▶️ **Loom through the real workflow history (3 min):** _add link after recording_
📦 **GoHighLevel snapshot:** _add share link after building it, see [docs/BUILD-IN-GHL.md](docs/BUILD-IN-GHL.md)_

🎬 **Demo video:** [docs/demo.mp4](docs/demo.mp4) · **Case study:** [CASE_STUDY.md](CASE_STUDY.md) · **Setup checklist:** [docs/setup-checklist.pdf](docs/setup-checklist.pdf)

![The common setup keeps sending wrong texts, the kit does not](docs/reschedule.png)
*The same events on both sides. She moves her call from Thursday to Friday.*

## What it does
| Problem | What the kit does |
|---|---|
| Follow-up text after booking | Moves the contact to the right workflow, and checks the calendar again right before sending |
| The booking webhook is lost | The check before sending catches it, and a check every 2 minutes repairs the workflow |
| Reminders for the old time after a reschedule | Reminders belong to one appointment at one time. A new time gets new reminders |
| The same person applies twice | Email and phone are normalised, the contact is reused, and there is one opportunity and one rep |
| GoHighLevel retries a step | Each text has one claim. The second request gets a no |
| A webhook breaks | Texts that never went out appear in a list. **Recover** reads the conversation first, so nothing goes out twice |
| A rep takes over, or the lead says STOP | Automation goes quiet at once |

If the kit is down or GoHighLevel can't be checked, nothing is sent and the text is listed as missed. A late text is better than a wrong one.

## Results
`python -m kit.simulator` replays nine incidents on a **simulated GoHighLevel**, once with a common setup (separate workflows, no exits, no guard) and once with the kit's real rules.

| Incident | Common setup | With the kit |
|---|---|---|
| Booked at 2:58, nagged at 3:00 | failed | passed |
| Booked while a text is queued, webhook lost | failed | passed |
| The call moves to another day | failed | passed |
| The same person applies twice | failed | passed |
| Cancelled, rebooked, then a no-show | failed | passed |
| GoHighLevel retries a step | failed | passed |
| A webhook breaks at 3:00 | failed | passed |
| Did that text go out? | failed | passed |
| A person takes over, another says STOP | failed | passed |

The kit passes all 21 checks. Details are in [docs/incident-report.json](docs/incident-report.json).

**Not tested yet:** a live GoHighLevel account. The API requests follow the current documentation and are tested against a fake network.

## How it works
```
Application form → /apply → one contact, one opportunity, one rep → workflow 1
Appointment or contact webhook → /webhooks/ghl → the one workflow that fits the calendar now
Workflow, before each text → /guard → yes + the text | wait | no + the reason
Workflow, after each text → /guard/sent
```
The four workflows (not booked, confirmed, cancelled, no-show) are written once in [`config/flows.yaml`](config/flows.yaml). The guard, simulator, build guide, audit and checklist all read that file, and it is checked for mistakes that would send a wrong text.

```
kit/core.py         routing, the guard, duplicate rules, recovery
kit/simulator.py    a small GoHighLevel on a virtual clock, and the nine incidents
kit/audit.py        read-only check of a coach's account
kit/checklist.py    the setup checklist as a PDF
kit/guide.py        writes docs/BUILD-IN-GHL.md
```
Python 3.11+ · FastAPI · SQLite · GoHighLevel API v2 · ReportLab

## Run it (no accounts needed)
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest                                      # 34 tests
uvicorn kit.service:create_app --factory --port 8020  # open http://localhost:8020
```

## Set it up for a coach
1. Copy `config/coach.example.yaml`, fill it in, and set `COACH_FILE`, `GHL_TOKEN`, `GHL_LOCATION_ID`, `KIT_SECRET` and `DASHBOARD_PASSWORD` in `.env`.
2. Build the four workflows with [docs/BUILD-IN-GHL.md](docs/BUILD-IN-GHL.md), or load your snapshot.
3. `python -m kit.audit --pdf checklist.pdf` checks the timezone, calendar, workflows, fields, tag, pipeline and reps, and ticks them off in the PDF.
4. Do the hand checks on the list. The last three are live tests with your own phone.

Run it with https: `docker compose up -d --build` behind a reverse proxy.

## Limits
- GoHighLevel can't import workflow files, so the workflows are built once by hand and then shared as a snapshot.
- The Custom Webhook action is a premium action in GoHighLevel and has its own fee.
- When an application's email and phone belong to two different contacts, the kit tags them for a person. It doesn't merge people by itself.
- One coach account per running copy.
