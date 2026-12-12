"""Deterministic quality gates (plan §15)."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from .common import QAModel, new_id, now


class GateState(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NOT_RUN = "NOT_RUN"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    WAIVED = "WAIVED"


class Waiver(QAModel):
    id: str = Field(default_factory=lambda: new_id("wv"))
    gate_id: str
    owner: str
    reason: str
    approved_by: str
    expires_at: datetime
    created_at: datetime = Field(default_factory=now)

    def is_valid(self, at: datetime | None = None) -> bool:
        return (at or now()) < self.expires_at


class GateRequirement(QAModel):
    """What evidence satisfies the gate. Evaluated purely over the evidence store."""

    capability_ids: list[str] = Field(default_factory=list)
    min_verified_results: int = 1
    require_all_pass: bool = True
    max_evidence_age_hours: int | None = None
    require_attested: bool = True


class GatePolicy(QAModel):
    id: str
    description: str = ""
    applies_when: str = "always"  # expression over applicability decisions; "always" | "capability:<id>:MANDATORY" ...
    requires: GateRequirement = Field(default_factory=GateRequirement)
    waivable: bool = True
    blocking: bool = True


class PolicySet(QAModel):
    policy_version: str
    gates: list[GatePolicy]


class GateResult(QAModel):
    gate_id: str
    state: GateState
    reasons: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    waiver_id: str | None = None
    evaluated_at: datetime = Field(default_factory=now)
    policy_version: str = ""


class ReleaseAssessment(QAModel):
    run_id: str
    candidate_build_digest: str | None
    gates: list[GateResult]
    decision: str  # RELEASE | HOLD | BLOCKED, derived, never LLM-authored
    required_actions: list[str] = Field(default_factory=list)
    policy_version: str = ""
