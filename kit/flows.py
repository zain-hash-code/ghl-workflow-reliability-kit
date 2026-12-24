"""Loads config/flows.yaml and refuses a set of workflows that could send the wrong thing.

    python -m kit.flows        # check the file
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

DEFAULT = Path(__file__).resolve().parent.parent / "config" / "flows.yaml"
UNITS = {"m": "minutes", "h": "hours", "d": "days"}
NEEDS = {"no_upcoming_appointment", "this_appointment_at_this_time"}
VARIABLES = {"first_name", "booking_link", "appointment_time"}
REQUIRED = ("not_booked", "confirmed", "cancelled", "no_show")


class FlowError(ValueError):
    pass


def duration(text: str) -> timedelta:
    m = re.fullmatch(r"(\d+)([mhd])", str(text))
    if not m:
        raise FlowError(f"'{text}' is not a duration like 15m, 24h or 2d")
    return timedelta(**{UNITS[m[2]]: int(m[1])})


@dataclass(frozen=True)
class Step:
    key: str
    workflow: str
    text: str
    after: timedelta | None
    before: timedelta | None

    def due(self, entered: datetime, start: datetime | None) -> datetime | None:
        """When it should go out. None when it can't any more, like a 24 h reminder for a call booked 3 h ahead."""
        if self.before is None:
            return entered + self.after
        due = start - self.before
        return due if due >= entered else None


@dataclass(frozen=True)
class Workflow:
    key: str
    name: str
    enters: str
    needs: str
    steps: tuple[Step, ...]


class Flows:
    def __init__(self, raw: dict):
        problems: list[str] = []
        self.workflows: dict[str, Workflow] = {}
        self.steps: dict[str, Step] = {}
        for key, w in (raw.get("workflows") or {}).items():
            steps = []
            for s in w.get("steps") or []:
                try:
                    if ("after" in s) == ("before" in s):
                        raise FlowError("needs exactly one of 'after' or 'before'")
                    step = Step(s["key"], key, s["text"], duration(s["after"]) if "after" in s else None, duration(s["before"]) if "before" in s else None)
                except (FlowError, KeyError) as exc:
                    problems.append(f"{key}/{s.get('key', '?')}: {exc}")
                    continue
                if step.key in self.steps:
                    problems.append(f"{key}/{step.key}: the key is used twice, so one of the texts would never be sent")
                if step.before and w.get("needs") != "this_appointment_at_this_time":
                    problems.append(f"{key}/{step.key}: 'before' only makes sense in a workflow tied to an appointment")
                unknown = set(re.findall(r"{(\w+)}", step.text)) - VARIABLES
                if unknown:
                    problems.append(f"{key}/{step.key}: unknown variable {', '.join(sorted(unknown))}")
                if "appointment_time" in step.text and w.get("needs") != "this_appointment_at_this_time":
                    problems.append(f"{key}/{step.key}: there is no appointment time in this workflow")
                self.steps[step.key] = step
                steps.append(step)
            if w.get("needs") not in NEEDS:
                problems.append(f"{key}: 'needs' must be one of {', '.join(sorted(NEEDS))}")
            if not steps:
                problems.append(f"{key}: has no steps")
            self.workflows[key] = Workflow(key, w.get("name", key), w.get("enters", ""), w.get("needs", ""), tuple(steps))
        problems += [f"workflow '{k}' is missing" for k in REQUIRED if k not in self.workflows]
        if len({w.name for w in self.workflows.values()}) != len(self.workflows):
            problems.append("two workflows have the same name")
        q = raw.get("quiet_hours") or {}
        try:
            self.open, self.close = time.fromisoformat(q["from"]), time.fromisoformat(q["until"])
        except (KeyError, ValueError):
            problems.append("quiet_hours needs 'from' and 'until' like \"08:00\"")
        if problems:
            raise FlowError("\n".join("- " + p for p in problems))

    @classmethod
    def load(cls, path: Path = DEFAULT) -> "Flows":
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")))

    def opens_at(self, now: datetime, tz: str) -> datetime:
        """`now` if texts are allowed, otherwise the next opening time."""
        local = now.astimezone(ZoneInfo(tz))
        opening = datetime.combine(local.date(), self.open, local.tzinfo)
        if local < opening:
            return opening
        return local if local.time() < self.close else opening + timedelta(days=1)


if __name__ == "__main__":
    try:
        flows = Flows.load(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT)
    except FlowError as exc:
        sys.exit(f"The workflows have problems:\n{exc}")
    print(f"OK: {len(flows.workflows)} workflows, {len(flows.steps)} texts")
