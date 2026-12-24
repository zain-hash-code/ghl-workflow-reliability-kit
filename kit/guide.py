"""Writes docs/BUILD-IN-GHL.md: how to build the four workflows by hand, from config/flows.yaml.

    python -m kit.guide
"""

from __future__ import annotations

from pathlib import Path

from .checklist import timing
from .flows import Flows

HEAD = """# Build the four workflows in GoHighLevel

Generated from `config/flows.yaml` by `python -m kit.guide`. Edit the YAML, not this page.

GoHighLevel has no import for workflow files, so they are built once by hand and then shared as a **snapshot**
(Agency view, Account Snapshots, Create New Snapshot). After that, every new coach gets them by loading the snapshot.

## Before you start
1. Run the service at an https address and set `KIT_SECRET`.
2. Add two contact text fields with the keys `rk_claim` and `rk_text`, and the tag `human-takeover`.
3. The **Custom Webhook** action is a premium workflow action, so make sure it is switched on for the account.

## The pattern used for every text
Build it once, then copy it.

1. **Custom Webhook**: POST `https://YOUR-SERVICE/guard` with header `X-Kit-Secret`, and this body:
   ```json
   {"contact_id": "{{contact.id}}", "step": "THE STEP KEY", "appointment_start": "{{appointment.start_time}}"}
   ```
   Leave out `appointment_start` in the three workflows without an appointment. Turn on **Save response**.
2. **If / Else** on the saved response:
   - `send` is `yes`: go to step 3
   - `send` is `wait`: **Wait** 1 hour, then **Go To** step 1
   - None: end this branch. The reason is in the kit's log. If the request failed, it lands here too, and the kit lists the text as missed.
3. **Update Contact Field**: `rk_text` = response `text`, `rk_claim` = response `claim`
4. **Send SMS**: `{{contact.rk_text}}`
5. **Custom Webhook**: POST `https://YOUR-SERVICE/guard/sent` with body `{"claim": "{{contact.rk_claim}}"}`

Field names in the pickers can differ a little between accounts. Send one test contact through and check the workflow's execution log.

## Settings for all four
- **No trigger.** The kit adds and removes contacts, so two triggers can't disagree.
- **Allow re-entry**: on. A moved appointment leaves and enters again, which is what moves the reminders.
"""


def render(flows: Flows) -> str:
    out = [HEAD]
    for w in flows.workflows.values():
        out.append(f"\n## {w.name}\n{w.enters}.\n\n| Wait | Step key | Text the kit returns |\n|---|---|---|")
        out += [f"| {timing(s)} | `{s.key}` | {s.text} |" for s in w.steps]
        if any(s.before for s in w.steps):
            out.append("\nFor \"before the call\" steps, use **Wait until event start time**. If that moment has already passed, choose to skip the step.")
    q = f"{flows.open:%H:%M} to {flows.close:%H:%M}"
    out.append(f"\n## Texting hours\nThe guard answers `wait` outside {q} in the coach's timezone.\n")
    return "\n".join(out)


if __name__ == "__main__":
    Path("docs/BUILD-IN-GHL.md").write_text(render(Flows.load()), encoding="utf-8")
    print("Wrote docs/BUILD-IN-GHL.md")
