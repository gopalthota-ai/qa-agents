"""Waivers (plan §14 Phase 5): an accepted risk on one gate, with an owner, a reason, a different approver and an expiry. Rules are
enforced here, not by convention: no expiry or an expiry in the past is refused, so is one beyond the policy maximum, one approved by its
own owner, and any waiver of a gate the policy marks non-waivable. The store is append-only (grant/revoke events) and every decision is
written to the audit log."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from qa_core.schemas import PolicySet, Waiver
from qa_core.schemas.common import now

DEFAULT_MAX_DAYS = 30


class WaiverError(ValueError):
    pass


def parse_duration(text: str) -> timedelta:
    m = re.fullmatch(r"\s*(\d+)\s*([mhdw])\s*", text or "")
    if not m:
        raise WaiverError(f"duration {text!r} not understood; use e.g. 90m, 12h, 7d, 2w")
    n, unit = int(m.group(1)), m.group(2)
    return {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n)}[unit]


class WaiverStore:
    def __init__(self, workspace: Path, policies: PolicySet, audit=None, max_days: int = DEFAULT_MAX_DAYS):
        self.path = workspace / "waivers.jsonl"
        self.policies, self.audit, self.max_days = policies, audit, max_days

    def _events(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def _append(self, ev: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(ev, default=str) + "\n")

    def grant(self, *, gate_id: str, owner: str, reason: str, approved_by: str, expires_at: datetime | None, product_id: str | None = None,
              candidate: str | None = None) -> Waiver:
        def refuse(why: str) -> WaiverError:
            if self.audit:
                self.audit.record(approved_by or "?", "waiver.refused", gate_id, owner=owner, reason=why, product=product_id)
            return WaiverError(why)

        gate = next((g for g in self.policies.gates if g.id == gate_id), None)
        if gate is None:
            raise refuse(f"unknown gate {gate_id!r}; known: {sorted(g.id for g in self.policies.gates)}")
        if not gate.waivable:
            raise refuse(f"gate {gate_id} is not waivable under policy {self.policies.policy_version}")
        if expires_at is None:
            raise refuse("a waiver needs an expiry")
        if expires_at.tzinfo is None:
            raise refuse("expiry must carry a timezone")
        if expires_at <= now():
            raise refuse(f"expiry {expires_at.isoformat()} is in the past")
        if expires_at - now() > timedelta(days=self.max_days):
            raise refuse(f"expiry beyond the {self.max_days}-day maximum")
        if not owner.strip() or not approved_by.strip():
            raise refuse("owner and approver are required")
        if owner.strip().lower() == approved_by.strip().lower():
            raise refuse("the approver must be someone other than the owner")
        if len(reason.strip()) < 10:
            raise refuse("the reason must say what risk is accepted and why (10+ characters)")
        w = Waiver(gate_id=gate_id, owner=owner, reason=reason.strip(), approved_by=approved_by, expires_at=expires_at, product_id=product_id, candidate=candidate)
        self._append({"event": "grant", "waiver": json.loads(w.model_dump_json())})
        if self.audit:
            self.audit.record(approved_by, "waiver.grant", w.id, gate=gate_id, owner=owner, expires_at=expires_at.isoformat(), product=product_id,
                              candidate=candidate)
        return w

    def revoke(self, waiver_id: str, by: str, reason: str = "") -> None:
        if waiver_id not in {w.id for w in self.all()}:
            raise WaiverError(f"unknown waiver {waiver_id}")
        self._append({"event": "revoke", "id": waiver_id, "by": by, "reason": reason, "at": now().isoformat()})
        if self.audit:
            self.audit.record(by, "waiver.revoke", waiver_id, reason=reason)

    def all(self) -> list[Waiver]:
        revoked = {e["id"] for e in self._events() if e["event"] == "revoke"}
        return [w for w in (Waiver.model_validate(e["waiver"]) for e in self._events() if e["event"] == "grant") if w.id not in revoked]

    def active(self, product_id: str | None = None, at: datetime | None = None) -> list[Waiver]:
        return [w for w in self.all() if w.is_valid(at) and (w.product_id in (None, product_id))]
