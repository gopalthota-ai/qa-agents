"""Applicability decisions (plan §5). Conservative by construction."""
from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from .common import ConfidenceScores, QAModel, Trace


class Classification(StrEnum):
    MANDATORY = "MANDATORY"
    RECOMMENDED = "RECOMMENDED"
    CONDITIONAL = "CONDITIONAL"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


# Ordering used for escalation checks: higher index = stronger requirement.
STRENGTH = {
    Classification.NOT_APPLICABLE: 0,
    Classification.UNKNOWN: 1,
    Classification.CONDITIONAL: 2,
    Classification.RECOMMENDED: 3,
    Classification.MANDATORY: 4,
}


class DecisionSource(StrEnum):
    RULE = "rule"
    ORG_POLICY = "org_policy"
    FALLBACK = "fallback"
    AI_ESCALATION = "ai_escalation"
    HUMAN = "human"


class ApplicabilityDecision(QAModel):
    capability_id: str
    classification: Classification
    source: DecisionSource
    rule_ids: list[str] = Field(default_factory=list)
    evidence: Trace = Field(default_factory=Trace)
    risk_justification: str = ""
    affected_components: list[str] = Field(default_factory=list)
    affected_cohorts: list[str] = Field(default_factory=list)
    required_scenarios: list[str] = Field(default_factory=list)
    recommended_plugins: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    gate_applicable: bool = True
    confidence: ConfidenceScores = Field(default_factory=ConfidenceScores)
    unresolved_assumptions: list[str] = Field(default_factory=list)
    what_would_resolve: list[str] = Field(default_factory=list)
    escalate_for_review: bool = False
    ai_note: str | None = None


class ApplicabilityMatrix(QAModel):
    run_id: str
    decisions: list[ApplicabilityDecision]

    def get(self, capability_id: str) -> ApplicabilityDecision | None:
        return next((d for d in self.decisions if d.capability_id == capability_id), None)
