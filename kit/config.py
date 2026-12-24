from __future__ import annotations

import os
from dataclasses import fields
from pathlib import Path

import yaml

from .core import Coach


def load_coach(path: str | Path | None = None) -> Coach:
    path = Path(path or os.getenv("COACH_FILE") or "config/coach.example.yaml")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    unknown = set(raw) - {f.name for f in fields(Coach)}
    if unknown:
        raise SystemExit(f"{path}: unknown settings {', '.join(sorted(unknown))}")
    return Coach(**raw)


def live_settings() -> dict | None:
    """None means demo mode. With a token, everything needed for a safe live setup must be there."""
    get = lambda k: os.getenv(k, "").strip()
    if not get("GHL_TOKEN"):
        return None
    missing = [k for k in ("GHL_LOCATION_ID", "KIT_SECRET", "DASHBOARD_PASSWORD") if not get(k)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} as well when GHL_TOKEN is set")
    return {"token": get("GHL_TOKEN"), "location_id": get("GHL_LOCATION_ID"), "version": get("GHL_API_VERSION") or "v4"}
