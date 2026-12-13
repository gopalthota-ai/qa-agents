"""SQLite-backed store. Raw SQL on purpose: the analyzers learn table access from it."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

SCHEMA = (Path(__file__).resolve().parent.parent / "migrations" / "0001_init.sql").read_text()


class Database:
    def __init__(self, url: str = ":memory:") -> None:
        self.conn = sqlite3.connect(url, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if not self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tenants'").fetchone():
            self.conn.executescript(SCHEMA)  # a pre-migrated DATABASE_URL keeps its schema; a fresh one gets the baseline

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: tuple = ()) -> int:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur.lastrowid or 0


_db: Database | None = None


def get_db() -> Database:
    global _db
    if _db is None:
        _db = Database(os.environ.get("DATABASE_URL", ":memory:"))
    return _db


def reset_db() -> Database:
    """Fresh state for tests. In memory: a new database. File-backed (DATABASE_URL set, e.g. a pre-migrated copy): keep the schema, delete rows."""
    global _db
    url = os.environ.get("DATABASE_URL", ":memory:")
    _db = Database(url)
    if url != ":memory:":
        for (t,) in _db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '\\_%' ESCAPE '\\'").fetchall():
            _db.conn.execute(f'DELETE FROM "{t}"')
        _db.conn.commit()
    return _db
