"""Long-running operations (change analysis, automation, fix verification, patches, release assessment) run as background jobs; the API
returns a job id at once. One process, a bounded thread pool, job records on disk per workspace so status survives a restart (a job that
was running when the process died is reported as interrupted)."""
from __future__ import annotations

import json
import threading
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from qa_core.schemas.common import new_id, now


class JobManager:
    def __init__(self, max_workers: int = 2):
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="qa-api-job")
        self.lock = threading.Lock()

    @staticmethod
    def _path(ws: Path, job_id: str) -> Path:
        return ws / "api-jobs" / f"{job_id}.json"

    def _write(self, ws: Path, rec: dict) -> None:
        p = self._path(ws, rec["id"])
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, default=str, indent=1))
        tmp.replace(p)

    def submit(self, ws: Path, kind: str, fn: Callable[[Callable[[str], None]], Any], params: dict | None = None) -> dict:
        rec = {"id": new_id("apijob"), "kind": kind, "status": "queued", "params": params or {}, "created_at": now().isoformat(), "log": [], "result": None,
               "error": None}
        self._write(ws, rec)

        def log(msg: str) -> None:
            with self.lock:
                rec["log"] = (rec["log"] + [f"{now().isoformat()[11:19]} {msg}"])[-200:]
                self._write(ws, rec)

        def run() -> None:
            rec["status"], rec["started_at"] = "running", now().isoformat()
            self._write(ws, rec)
            try:
                rec["result"] = fn(log)
                rec["status"] = "succeeded"
            except Exception as e:  # noqa: BLE001 - surfaced to the client as the job's error
                rec["status"], rec["error"] = "failed", f"{type(e).__name__}: {e}"
                rec["trace"] = traceback.format_exc()[-4000:]
            rec["finished_at"] = now().isoformat()
            self._write(ws, rec)

        self.pool.submit(run)
        return rec

    def get(self, ws: Path, job_id: str) -> dict | None:
        p = self._path(ws, job_id)
        if not p.exists():
            return None
        rec = json.loads(p.read_text())
        return rec

    def list(self, ws: Path, limit: int = 50) -> list[dict]:
        d = ws / "api-jobs"
        recs = [json.loads(p.read_text()) for p in d.glob("apijob_*.json")] if d.exists() else []
        return sorted(recs, key=lambda r: r["created_at"], reverse=True)[:limit]

    def mark_interrupted(self, ws: Path) -> None:
        for r in self.list(ws, 10_000):
            if r["status"] in ("queued", "running"):
                r["status"], r["error"] = "interrupted", "the API process stopped while this job was running"
                self._write(ws, r)
