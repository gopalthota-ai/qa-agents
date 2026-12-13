"""Defect ledger and lifecycle (plan §8, §14 Phase 5). Drafts from execution reports are deduplicated by their dedupe key: a later run that
hits the same failure adds an occurrence instead of a new defect. Transitions are explicit and validated:

    draft -> approved | rejected          (triage: a person confirms it is a product defect)
    approved -> filed                     (tracker issue created, only after approval)
    filed | approved -> fix_proposed      (a fixing commit is named)
    fix_proposed -> verified | reopened   (fix verification: the failing checks re-run on the fix and pass, with verified evidence)
    reopened -> fix_proposed
    verified -> closed

Open = everything not rejected, verified or closed; release gates count open defects by severity."""
from __future__ import annotations

import json
from pathlib import Path

from qa_core.schemas import Defect, ExecutionReport
from qa_core.schemas.common import now

TRANSITIONS: dict[str, set[str]] = {
    "draft": {"approved", "rejected"},
    "approved": {"filed", "fix_proposed", "rejected"},
    "filed": {"fix_proposed", "closed"},
    "fix_proposed": {"verified", "reopened"},
    "reopened": {"fix_proposed"},
    "verified": {"closed"},
    "rejected": set(),
    "closed": set(),
}
OPEN = {"draft", "approved", "filed", "fix_proposed", "reopened"}


class DefectError(ValueError):
    pass


class DefectStore:
    def __init__(self, workspace: Path, audit=None):
        self.path = workspace / "defects.json"
        self.audit = audit

    def _load(self) -> dict[str, Defect]:
        if not self.path.exists():
            return {}
        return {k: Defect.model_validate(v) for k, v in json.loads(self.path.read_text()).items()}

    def _save(self, data: dict[str, Defect]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: json.loads(v.model_dump_json()) for k, v in data.items()}, indent=1))
        tmp.replace(self.path)

    def get(self, defect_id: str) -> Defect:
        d = self._load().get(defect_id)
        if d is None:
            raise DefectError(f"unknown defect {defect_id}")
        return d

    def list(self, product_id: str | None = None, status: set[str] | None = None) -> list[Defect]:
        return sorted((d for d in self._load().values() if (product_id is None or d.product_id == product_id) and (status is None or d.status in status)),
                      key=lambda d: (d.severity, d.created_at))

    def open_severities(self, product_id: str) -> list[str]:
        return [d.severity for d in self.list(product_id, OPEN)]

    def ingest(self, report: ExecutionReport) -> tuple[list[str], list[str]]:
        """New drafts and occurrences of known open defects from one execution report."""
        data = self._load()
        by_key = {(d.product_id, d.dedupe_key): d for d in data.values() if d.status in OPEN}
        new, seen = [], []
        for d in report.defects:
            known = by_key.get((d.product_id, d.dedupe_key))
            if known is not None:
                if not any(o.get("report_id") == report.id for o in known.occurrences):
                    known.occurrences.append({"report_id": report.id, "job_ids": d.job_ids, "evidence_ids": d.evidence_ids[:10], "head_sha": d.head_sha,
                                              "at": now().isoformat()})
                seen.append(known.id)
                continue
            if d.id in data:
                continue
            d.history.append({"from": None, "to": "draft", "by": "qa-agents", "at": now().isoformat(), "note": f"from execution report {report.id}"})
            data[d.id] = d
            by_key[(d.product_id, d.dedupe_key)] = d
            new.append(d.id)
        self._save(data)
        if self.audit and (new or seen):
            self.audit.record("qa-agents", "defects.ingest", report.id, new=new, occurrences=seen)
        return new, seen

    def transition(self, defect_id: str, to: str, by: str, note: str = "", **fields) -> Defect:
        data = self._load()
        d = data.get(defect_id)
        if d is None:
            raise DefectError(f"unknown defect {defect_id}")
        if to not in TRANSITIONS.get(d.status, set()):
            raise DefectError(f"{defect_id}: {d.status} -> {to} is not allowed (allowed: {sorted(TRANSITIONS.get(d.status, set())) or 'none'})")
        if not by.strip():
            raise DefectError("a transition needs the name of who made it")
        d.history.append({"from": d.status, "to": to, "by": by, "at": now().isoformat(), "note": note})
        d.status = to
        for k, v in fields.items():
            setattr(d, k, v)
        self._save(data)
        if self.audit:
            self.audit.record(by, f"defect.{to}", defect_id, note=note, **{k: str(v)[:200] for k, v in fields.items()})
        return d
