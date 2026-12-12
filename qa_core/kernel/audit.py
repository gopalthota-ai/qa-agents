"""Append-only, hash-chained audit log (SQLite). Every side effect in the kernel writes here."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class AuditLog:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS audit_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
            "actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL, details TEXT NOT NULL, "
            "prev_hash TEXT NOT NULL, hash TEXT NOT NULL)")
        self._conn.commit()

    def record(self, actor: str, action: str, subject: str, **details: Any) -> str:
        with self._lock:
            row = self._conn.execute("SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row[0] if row else "0" * 64
            ts = datetime.now(UTC).isoformat()
            payload = json.dumps(details, sort_keys=True, default=str)
            h = hashlib.sha256(f"{prev}|{ts}|{actor}|{action}|{subject}|{payload}".encode()).hexdigest()
            self._conn.execute("INSERT INTO audit_events (ts, actor, action, subject, details, prev_hash, hash) "
                               "VALUES (?,?,?,?,?,?,?)", (ts, actor, action, subject, payload, prev, h))
            self._conn.commit()
            return h

    def verify_chain(self) -> bool:
        prev = "0" * 64
        for ts, actor, action, subject, details, prev_hash, h in self._conn.execute(
                "SELECT ts, actor, action, subject, details, prev_hash, hash FROM audit_events ORDER BY seq"):
            if prev_hash != prev:
                return False
            if hashlib.sha256(f"{prev}|{ts}|{actor}|{action}|{subject}|{details}".encode()).hexdigest() != h:
                return False
            prev = h
        return True

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT seq, ts, actor, action, subject, details FROM audit_events "
                                  "ORDER BY seq DESC LIMIT ?", (n,)).fetchall()
        return [{"seq": s, "ts": t, "actor": a, "action": ac, "subject": su, "details": json.loads(d)}
                for s, t, a, ac, su, d in reversed(rows)]
