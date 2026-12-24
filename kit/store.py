"""SQLite: who is in which workflow, the send ledger, seen webhooks, and a log a person can read."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS enrollments (
  contact_id TEXT PRIMARY KEY, workflow TEXT, episode TEXT, entered_at TEXT, appointment_id TEXT, appointment_start TEXT,
  ghl_synced INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS ledger (
  claim TEXT PRIMARY KEY, contact_id TEXT, step TEXT, episode TEXT, status TEXT, text TEXT, claimed_at TEXT, done_at TEXT, note TEXT,
  UNIQUE(contact_id, step, episode));
CREATE TABLE IF NOT EXISTS people (contact_id TEXT PRIMARY KEY, takeover INTEGER DEFAULT 0, opted_out INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS identities (value TEXT PRIMARY KEY, contact_id TEXT);
CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, at TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id TEXT, event TEXT, detail TEXT, at TEXT);
"""


class Store:
    def __init__(self, path: Path | str, clock):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.clock, self._lock = clock, threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def now(self) -> str:
        return self.clock().astimezone(timezone.utc).isoformat(timespec="seconds")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def rows(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args: Any) -> dict | None:
        return next(iter(self.rows(sql, *args)), None)

    def run(self, sql: str, *args: Any) -> int:
        with self.tx() as db:
            return db.execute(sql, args).rowcount

    def log(self, contact_id: str | None, event: str, detail: str) -> None:
        self.run("INSERT INTO log(contact_id,event,detail,at) VALUES(?,?,?,?)", contact_id, event, detail, self.now())

    def person(self, contact_id: str) -> dict:
        self.run("INSERT OR IGNORE INTO people(contact_id) VALUES(?)", contact_id)
        return self.one("SELECT * FROM people WHERE contact_id=?", contact_id)

    def next_in_turn(self, name: str) -> int:
        with self.tx() as db:
            db.execute("INSERT INTO counters(name,value) VALUES(?,1) ON CONFLICT(name) DO UPDATE SET value=value+1", (name,))
            return db.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()["value"] - 1

    def remember(self, key: str, result: dict) -> None:
        self.run("INSERT OR REPLACE INTO seen(key,at,result) VALUES(?,?,?)", key, self.now(), json.dumps(result))

    def recall(self, key: str) -> dict | None:
        row = self.one("SELECT result FROM seen WHERE key=?", key)
        return json.loads(row["result"]) if row else None
