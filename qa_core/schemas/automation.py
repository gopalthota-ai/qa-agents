"""Automation, execution lifecycle and defect contracts (plan §8, §13, §18)."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from .common import QAModel, new_id, now
from .execution import ExecutionResult
from .policy import GateResult, ReleaseAssessment


class FailureClass(StrEnum):
    PRODUCT_DEFECT = "PRODUCT_DEFECT"
    TEST_DEFECT = "TEST_DEFECT"
    ENVIRONMENT_FAILURE = "ENVIRONMENT_FAILURE"
    DATA_ISSUE = "DATA_ISSUE"
    INFRASTRUCTURE_FAILURE = "INFRASTRUCTURE_FAILURE"
    FLAKY = "FLAKY"
    UNKNOWN = "UNKNOWN"
    SUSPECTED_PRODUCT_DEFECT = "SUSPECTED_PRODUCT_DEFECT"   # evidence points at the product, but the cause is not established: triage
    CONTRACT_MISMATCH = "CONTRACT_MISMATCH"                 # the API answers differently from its own description (undocumented status, schema drift)
    SPECIFICATION_GAP = "SPECIFICATION_GAP"                 # the requirement does not say what should happen, so pass/fail cannot be decided
    INCONCLUSIVE = "INCONCLUSIVE"                           # the evidence needed to decide is missing; never treated as pass or as a test mistake


class FailureClassification(QAModel):
    test_id: str
    job_id: str
    failure_class: FailureClass
    confidence: float = Field(ge=0, le=1)
    signals: list[str] = Field(default_factory=list)   # which deterministic rules fired
    source: str = "rules"                               # rules | model | human
    message: str = ""
    evidence: list[str] = Field(default_factory=list)  # the facts that were checked to reach this class, in plain words
    confirmed: bool = False                             # the cause is established by evidence (repairs run only on confirmed test mistakes)
    test_source: str | None = None                      # the failed test's source as the classifier saw it (its function, else the file's start)


class TestEditKind(StrEnum):
    ADD = "add"
    UPDATE = "update"
    DELETE = "delete"
    QUARANTINE = "quarantine"
    REBASELINE = "rebaseline"


class TestEditStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"


class TestEdit(QAModel):
    """Any change to a repository's tests. Nothing is written to the repository until approved."""

    id: str = Field(default_factory=lambda: new_id("edit"))
    product_id: str
    path: str
    kind: TestEditKind
    before: str | None = None
    after: str | None = None
    reason: str
    plugin_id: str
    capability_ids: list[str] = Field(default_factory=list)
    case_ids: list[str] = Field(default_factory=list)
    generated_by: str = "template"  # template | llm | repair | human
    requires_approval: bool = True
    status: TestEditStatus = TestEditStatus.PROPOSED
    proposed_at: datetime = Field(default_factory=now)
    decided_by: str | None = None
    decided_at: datetime | None = None
    applied_at: datetime | None = None
    checks: list[str] = Field(default_factory=list)  # diff-checker findings (empty = clean)


class RepairAttempt(QAModel):
    test_id: str
    iteration: int
    proposed_by: str  # llm | human
    accepted: bool
    blocked_reasons: list[str] = Field(default_factory=list)
    edit_id: str | None = None
    outcome: str = ""  # PASS | FAIL | NOT_RUN


class VerifierVerdict(QAModel):
    test_id: str
    job_id: str
    verdict: str  # VERIFIED | UNVERIFIED | CONTRADICTED
    checks: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class Defect(QAModel):
    id: str = Field(default_factory=lambda: new_id("def"))
    product_id: str
    title: str
    severity: str  # S1 | S2 | S3 | S4
    classification: FailureClass = FailureClass.PRODUCT_DEFECT
    test_ids: list[str] = Field(default_factory=list)
    capability_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    job_ids: list[str] = Field(default_factory=list)
    message: str = ""
    rca_hypotheses: list[str] = Field(default_factory=list)
    changed_symbols: list[str] = Field(default_factory=list)
    suspected_owners: list[str] = Field(default_factory=list)
    dedupe_key: str
    status: str = "draft"  # draft | approved | rejected | filed | fix_proposed | verified | reopened | closed
    tracker_ref: str | None = None
    created_at: datetime = Field(default_factory=now)
    head_sha: str | None = None                       # build the defect was observed on
    repro: dict[str, Any] = Field(default_factory=dict)  # {plugin, files, tests, selection}: enough to re-run on a fix
    occurrences: list[dict[str, Any]] = Field(default_factory=list)  # later runs that hit the same dedupe key
    history: list[dict[str, Any]] = Field(default_factory=list)      # lifecycle transitions {from, to, by, at, note}
    fix_ref: str | None = None
    fix_verification: dict[str, Any] = Field(default_factory=dict)


class BundleRecord(QAModel):
    plugin_id: str
    mode: str
    files: list[str]
    case_ids: list[str] = Field(default_factory=list)
    capability_ids: list[str] = Field(default_factory=list)
    validation_ok: bool
    validation_messages: list[str] = Field(default_factory=list)
    dry_run_ok: bool | None = None
    dry_run_messages: list[str] = Field(default_factory=list)
    job_id: str | None = None
    job_status: str | None = None
    manifest_attested: bool = False
    skipped_reason: str | None = None


class ScenarioCoverage(QAModel):
    """One designed scenario (test case) of a requirement, and how far it got: designed → automated → executed → verified → outcome."""
    case_id: str
    title: str = ""
    automated: bool = False
    executed: bool = False
    verified: bool = False
    outcome: str = "NOT_RUN"      # PASSED | FAILED | BLOCKED | NOT_RUN | NOT_AUTOMATED | UNVERIFIED
    test_ids: list[str] = Field(default_factory=list)
    cause: str = ""               # failure cause in plain words when FAILED or BLOCKED


class RequirementCoverage(QAModel):
    """Executed coverage of one requirement: PASSED only when every designed scenario ran, was verified and passed."""
    requirement_id: str
    text: str = ""
    status: str = "NOT_RUN"       # PASSED | FAILED | BLOCKED | PARTIAL | NOT_RUN | NOT_DESIGNED | UNTESTABLE
    reason: str = ""
    designed: int = 0
    automated: int = 0
    executed: int = 0
    verified: int = 0
    passed: int = 0
    scenarios: list[ScenarioCoverage] = Field(default_factory=list)


class CoverageAudit(QAModel):
    """Independent review of what a run actually verified against what was planned, and what remains open."""
    requirements: int = 0
    requirements_designed: int = 0
    requirements_exercised: int = 0      # every designed scenario executed
    requirements_verified: int = 0       # PASSED: every scenario executed, verified and passing
    requirements_failed: int = 0
    critical_kinds: int = 0              # P1 kinds of testing in the PRD strategy
    critical_kinds_verified: int = 0
    generated_tests: int = 0
    executed_tests: int = 0
    verified_passing: int = 0
    mutation_score: float | None = None                    # killed ÷ mutants run, when mutation testing ran
    gaps: list[str] = Field(default_factory=list)          # outstanding critical gaps, most important first
    not_in_this_run: list[str] = Field(default_factory=list)  # planned testing this kind of run does not execute
    recommendation: str = ""


class ExecutionReport(QAModel):
    id: str = Field(default_factory=lambda: new_id("exec"))
    product_id: str
    package_run_id: str | None
    environment_id: str
    profile: str
    mode: str
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    bundles: list[BundleRecord] = Field(default_factory=list)
    results: list[ExecutionResult] = Field(default_factory=list)
    classifications: list[FailureClassification] = Field(default_factory=list)
    repairs: list[RepairAttempt] = Field(default_factory=list)
    verifier: list[VerifierVerdict] = Field(default_factory=list)
    defects: list[Defect] = Field(default_factory=list)
    test_edits: list[str] = Field(default_factory=list)  # TestEdit ids proposed
    gates: list[GateResult] = Field(default_factory=list)
    release: ReleaseAssessment | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    requirement_coverage: list[RequirementCoverage] = Field(default_factory=list)
    coverage_audit: CoverageAudit | None = None
    mutation: dict[str, Any] | None = None     # mutation testing: score overall and per requirement, and each mutant's outcome
