"""Shared primitives for every artifact contract. Schema version is carried on each root model."""
from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "0.1.0"


def now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class QAModel(BaseModel):
    """Base for all contracts: strict, immutable-by-default, versioned."""

    model_config = ConfigDict(extra="forbid", frozen=False, populate_by_name=True)
    schema_version: str = Field(default=SCHEMA_VERSION)


class Provenance(StrEnum):
    STATIC = "static"
    COVERAGE = "coverage"
    RUNTIME = "runtime"
    LLM_GROUNDED = "llm:grounded"
    HUMAN = "human"
    PLUGIN = "plugin"


class Trace(QAModel):
    """Grounding of an artifact in graph nodes and evidence. Auditor rejects artifacts without it."""

    node_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class ConfidenceScores(QAModel):
    """Separate confidences; never collapsed into one number (plan §3.3)."""

    knowledge_completeness: float = Field(ge=0, le=1, default=0.0)
    dependency_resolution: float = Field(ge=0, le=1, default=0.0)
    impact_detection: float = Field(ge=0, le=1, default=0.0)
    test_mapping: float = Field(ge=0, le=1, default=0.0)
    recommendation: float = Field(ge=0, le=1, default=0.0)
    snapshot_fresh: bool = False


class SafetyClass(StrEnum):
    BENIGN = "benign"
    DISRUPTIVE = "disruptive"
    DESTRUCTIVE = "destructive"


class EnvClass(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PROD = "prod"


class Maturity(StrEnum):
    PLAN = "plan"
    ARTIFACT = "artifact"
    VERIFIED = "verified_execution"
    PRODUCTION = "production"


class Priority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"


class Attrs(QAModel):
    model_config = ConfigDict(extra="allow")
    data: dict[str, Any] = Field(default_factory=dict)
