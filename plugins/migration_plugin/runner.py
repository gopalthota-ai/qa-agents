"""qa_migrate: a tiny, dependency-free migration runner shipped into the sandbox for repositories that keep plain migrations
(`NNNN_name.sql` files and/or Python modules with `upgrade(conn)` / `downgrade(conn)`) in a migrations directory and read the
database location from an environment variable (SQLite path or sqlite:/// URL). Tracks applied ids in `_qa_migrations`.

  qa_migrate.py up   [--exclude id,id]    apply pending migrations in order (optionally leaving some unapplied)
  qa_migrate.py down --only id,id         revert the given migrations in reverse order (Python modules only; SQL files have no down)
  qa_migrate.py checksum                  print row counts and a content hash per table (data preserved by a round trip must match)
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path


def _db_path() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    if url.startswith("sqlite://"):
        return url[len("sqlite://"):]
    if not url or "://" in url:
        print(f"unsupported DATABASE_URL for qa_migrate: {url!r} (SQLite only)", file=sys.stderr)
        sys.exit(90)
    return url


def _migrations(folder: Path) -> list[Path]:
    return sorted([p for p in folder.iterdir() if p.suffix in (".sql", ".py") and p.name[0].isdigit()], key=lambda p: p.name)


def _module(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _applied(conn: sqlite3.Connection) -> set[str]:
    conn.execute("CREATE TABLE IF NOT EXISTS _qa_migrations (id TEXT PRIMARY KEY, applied_at REAL)")
    return {r[0] for r in conn.execute("SELECT id FROM _qa_migrations")}


def up(conn: sqlite3.Connection, folder: Path, exclude: set[str]) -> list[str]:
    done = _applied(conn)
    applied = []
    for p in _migrations(folder):
        mid = p.stem
        if mid in done or mid in exclude:
            continue
        if p.suffix == ".sql":
            conn.executescript(p.read_text())
        else:
            _module(p).upgrade(conn)
        conn.execute("INSERT INTO _qa_migrations (id, applied_at) VALUES (?, strftime('%s','now'))", (mid,))
        conn.commit()
        applied.append(mid)
    return applied


def down(conn: sqlite3.Connection, folder: Path, only: list[str]) -> list[str]:
    done = _applied(conn)
    reverted = []
    for p in reversed(_migrations(folder)):
        if p.stem not in only or p.stem not in done:
            continue
        if p.suffix == ".sql":
            raise SystemExit(f"{p.name}: SQL migration has no downgrade")
        mod = _module(p)
        if not hasattr(mod, "downgrade"):
            raise SystemExit(f"{p.name}: no downgrade() defined")
        mod.downgrade(conn)
        conn.execute("DELETE FROM _qa_migrations WHERE id = ?", (p.stem,))
        conn.commit()
        reverted.append(p.stem)
    return reverted


def checksum(conn: sqlite3.Connection) -> dict:
    out = {}
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != '_qa_migrations' ORDER BY name"):
        cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{t}")')]
        rows = conn.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall()
        h = hashlib.sha256(json.dumps([list(map(str, r)) for r in rows]).encode()).hexdigest()[:16]
        out[t] = {"rows": len(rows), "columns": cols, "hash": h}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["up", "down", "checksum"])
    ap.add_argument("--dir", default=os.environ.get("QA_MIGRATIONS_DIR", "migrations"))
    ap.add_argument("--exclude", default="")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    folder = Path(a.dir)
    conn = sqlite3.connect(_db_path())
    conn.execute("PRAGMA foreign_keys = ON")
    if a.cmd == "up":
        print(json.dumps({"applied": up(conn, folder, {x for x in a.exclude.split(",") if x})}))
    elif a.cmd == "down":
        print(json.dumps({"reverted": down(conn, folder, [x for x in a.only.split(",") if x])}))
    else:
        print(json.dumps(checksum(conn), sort_keys=True))


if __name__ == "__main__":
    main()
