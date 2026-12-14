"""Quality Capability Registry contracts (plan §4)."""
from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field

from .common import Maturity, Priority, QAModel, SafetyClass


class Domain(StrEnum):
    FUNCTIONAL = "A_functional"
    PERFORMANCE = "B_performance"
    CHAOS = "C_chaos_resilience"
    SECURITY = "D_security_privacy"
    DATA = "E_data"
    RELEASE = "F_release_upgrade_patch"
    UX = "G_ux_compatibility"
    AI = "H_ai_agentic"
    PRODUCTION = "I_production_operations"


class ApplicabilitySignal(QAModel):
    """A graph fact that makes a capability relevant. Evaluated by the Applicability Engine."""

    node_types: list[str] = Field(default_factory=list)
    edge_types: list[str] = Field(default_factory=list)
    change_kinds: list[str] = Field(default_factory=list)
    cohort_attributes: list[str] = Field(default_factory=list)
    description: str = ""
    # weak: a match makes the capability relevant but never MANDATORY on its own (P0 -> RECOMMENDED)
    strength: Literal["strong", "weak"] = "strong"


class QualityCapability(QAModel):
    id: str = Field(pattern=r"^[a-z0-9_.-]+$")
    domain: Domain
    name: str
    description: str
    priority_default: Priority = Priority.P1
    safety_class: SafetyClass = SafetyClass.BENIGN
    maturity_supported: Maturity = Maturity.PLAN
    applicability_signals: list[ApplicabilitySignal] = Field(default_factory=list)
    scenario_generators: list[str] = Field(default_factory=list)
    supported_plugins: list[str] = Field(default_factory=list)
    evidence_types: list[str] = Field(default_factory=list)
    gate_template: str | None = None
    cross_listed: list[Domain] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class Registry(QAModel):
    registry_version: str
    capabilities: list[QualityCapability]

    def by_id(self) -> dict[str, QualityCapability]:
        return {c.id: c for c in self.capabilities}

    def by_domain(self, domain: Domain) -> list[QualityCapability]:
        return [c for c in self.capabilities if c.domain == domain]
