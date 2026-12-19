"""Planning-phase contracts (plan Phase 2): change sets, risk, cohorts, requirements, test design, regression
decisions, audit verdicts and the quality package that bundles them."""
from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field

from .applicability import ApplicabilityMatrix
from .common import QAModel, Trace, new_id, now
from .policy import GateResult


class ChangedFile(QAModel):
    path: str
    status: str  # added | modified | deleted | renamed
    additions: int = 0
    deletions: int = 0
    lang: str | None = None
    tier: int | None = None
    hunks: list[tuple[int, int]] = Field(default_factory=list)  # (start, end) line ranges in the head file
    text_changed: list[str] = Field(default_factory=list)       # added/removed line text (bounded), for name-level attribution


class ChangedSymbol(QAModel):
    node_id: str
    node_type: str
    name: str
    path: str
    kind: str  # added | modified | deleted
    lines_changed: int = 0


class DependencyChange(QAModel):
    manifest: str
    name: str
    old: str | None = None
    new: str | None = None
    kind: str  # added | removed | bumped
    major: bool = False


class ContractChange(QAModel):
    endpoint_id: str
    kind: str  # added | removed | response_model_changed | fields_changed | auth_changed
    detail: str = ""
    consumers: list[str] = Field(default_factory=list)


class ChangeSet(QAModel):
    id: str = Field(default_factory=lambda: new_id("chg"))
    product_id: str
    source: str  # range | pr | worktree | feature | patch
    title: str = ""
    description: str = ""
    base_sha: str | None = None
    head_sha: str | None = None
    base_snapshot_id: str | None = None
    head_snapshot_id: str
    files: list[ChangedFile] = Field(default_factory=list)
    symbols: list[ChangedSymbol] = Field(default_factory=list)
    change_kinds: list[str] = Field(default_factory=list)
    dependency_changes: list[DependencyChange] = Field(default_factory=list)
    contract_changes: list[ContractChange] = Field(default_factory=list)
    flags_added: list[str] = Field(default_factory=list)
    flags_removed: list[str] = Field(default_factory=list)
    tables_touched: list[str] = Field(default_factory=list)
    migrations: list[str] = Field(default_factory=list)
    seeds: list[str] = Field(default_factory=list)   # node ids that drive impact analysis
    target_versions: list[str] = Field(default_factory=list)  # patch workflow: release families
    stats: dict[str, int] = Field(default_factory=dict)


class RiskFactor(QAModel):
    name: str
    weight: float
    value: float
    evidence: list[str] = Field(default_factory=list)


class RiskAssessment(QAModel):
    score: float = Field(ge=0, le=1)
    level: str  # LOW | MEDIUM | HIGH | CRITICAL
    factors: list[RiskFactor]
    reasons: list[str] = Field(default_factory=list)
    blast_radius: dict[str, int] = Field(default_factory=dict)


class CustomerCohort(QAModel):
    id: str
    name: str = ""
    user_scale: str = "medium"        # small | medium | large | xl
    data_scale: str = "medium"
    transaction_scale: str = "medium"
    customization: list[str] = Field(default_factory=list)
    integrations: list[str] = Field(default_factory=list)
    flags: dict[str, bool] = Field(default_factory=dict)
    modules: list[str] = Field(default_factory=list)   # product modules/paths this cohort uses
    deployment: str = "shared"        # shared | dedicated
    region: str = "us"
    version: str = "current"
    security: list[str] = Field(default_factory=list)  # sso | mfa | custom_roles | ip_allowlist
    operational: dict[str, Any] = Field(default_factory=dict)
    compliance: list[str] = Field(default_factory=list)
    criticality: str = "medium"       # low | medium | high | critical
    share_of_customers: float = 0.0
    source: str = "provided"          # provided | telemetry | assumed


class CohortImpact(QAModel):
    cohort_id: str
    risk: float
    why: list[str] = Field(default_factory=list)
    representative_configs: list[dict[str, Any]] = Field(default_factory=list)


class CohortAnalysis(QAModel):
    cohorts_total: int
    affected: list[CohortImpact]
    matrix: list[dict[str, Any]] = Field(default_factory=list)
    dimensions_used: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    rollout_order: list[str] = Field(default_factory=list)


class Requirement(QAModel):
    id: str
    text: str
    source: str = ""
    kind: str = "functional"  # functional | non_functional | constraint
    acceptance: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    testable: bool = True
    mapped_nodes: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)          # authorization, tenant_isolation, performance, limit, failure...
    questions: list[str] = Field(default_factory=list)     # what a tester would ask the author before testing


class TraceLink(QAModel):
    target: str                                            # a test case id, an existing test id or a code node id
    kind: Literal["case", "test", "code"]
    verdict: Literal["RELEVANT", "WEAK", "UNRELATED"]
    reason: str = ""
    judged_by: Literal["rules", "model"] = "rules"


class RequirementTrace(QAModel):
    """Semantic audit of one requirement: only RELEVANT case links count as coverage."""
    requirement_id: str
    status: Literal["COVERED", "PARTIAL", "NOT_COVERED", "UNTESTABLE"]
    links: list[TraceLink] = Field(default_factory=list)
    note: str = ""


class PrdReason(QAModel):
    """Why one requirement calls for a kind of testing: its own words, what could go wrong, and what that would cost."""
    requirement_id: str
    quote: str = ""          # the requirement's words that call for this kind of testing
    signal: str = ""         # the word or fact that was recognised in them


class PrdApproach(QAModel):
    """One kind of testing in a PRD test strategy, with the requirements that call for it and why."""
    kind: str
    proves: str
    how: str
    priority: str = "P2"
    requirement_ids: list[str] = Field(default_factory=list)
    automated: bool = True
    risk: str = ""           # what could go wrong without this kind of testing
    impact: str = ""         # what it would cost if it reached users
    reasons: list[PrdReason] = Field(default_factory=list)
    priority_why: str = ""


class PrdSkipped(QAModel):
    """A kind of testing the strategy leaves out, and why: so the reader can tell an omission from an oversight."""
    kind: str
    reason: str
    revisit_when: str = ""


class PrdRisk(QAModel):
    risk: str
    requirement_ids: list[str] = Field(default_factory=list)
    mitigation: str = ""


class SpecialistItem(QAModel):
    """One row of a specialist's model: a threat, a workload flow, a failure mode, an integrity rule."""
    title: str
    detail: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    reference: str = ""      # e.g. "STRIDE: Spoofing · OWASP API2:2023 Broken Authentication"
    test: str = ""           # the test that covers it


class SpecialistTest(QAModel):
    name: str
    why: str
    how: str
    priority: str = "P2"
    stage: str = "before release"   # PRD review | development | CI on every change | before release | after release


class Calculation(QAModel):
    """One step of a specialist's arithmetic (capacity, backlog, recovery), with where its inputs came from."""
    metric: str
    value: str
    basis: str = ""          # "from EM-7", "assumption: peak is 10× average", "derived: backlog ÷ net drain rate"


class SpecialistPlan(QAModel):
    """A specialist test architect's view of the PRD (performance, security, reliability, data integrity, UX, AI quality)."""
    role: str
    area: str
    verdict: Literal["NEEDED", "BASELINE", "NOT_NEEDED"] = "NEEDED"
    verdict_why: str = ""
    summary: str = ""
    findings: list[str] = Field(default_factory=list)          # what the PRD says about this area, quoted with requirement ids
    model_title: str = ""                                       # "Threat model", "Workload model", "Failure modes"...
    model: list[SpecialistItem] = Field(default_factory=list)
    tests: list[SpecialistTest] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)              # questions the architect raises with the product owner
    environment: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    calculations: list[Calculation] = Field(default_factory=list)


class Transition(QAModel):
    source: str
    target: str
    trigger: str
    requirement_id: str = ""


class StateModel(QAModel):
    """An entity's states and the transitions the PRD states between them."""
    entity: str
    states: list[str] = Field(default_factory=list)
    transitions: list[Transition] = Field(default_factory=list)
    terminal: list[str] = Field(default_factory=list)


class DecisionRow(QAModel):
    condition: str
    outcome: str
    requirement_id: str = ""
    defined: bool = True          # False: the PRD does not say what happens for this condition


class DecisionTable(QAModel):
    """A business rule that varies along one dimension (plan, role, state), one row per value."""
    rule: str
    dimension: str
    requirement_ids: list[str] = Field(default_factory=list)
    rows: list[DecisionRow] = Field(default_factory=list)


class Invariant(QAModel):
    """Something that must hold after every scenario ("never", "exactly once", "cannot exceed", "only … can")."""
    text: str
    kind: str
    requirement_id: str = ""


class BusinessModel(QAModel):
    states: list[StateModel] = Field(default_factory=list)
    decision_tables: list[DecisionTable] = Field(default_factory=list)
    invariants: list[Invariant] = Field(default_factory=list)


class CompletenessItem(QAModel):
    """Something the PRD does not say but a reviewer would raise. `kind` keeps inference honest:
    DERIVED       follows logically from an explicit requirement (tested as part of it)
    RECOMMENDED   good practice for this kind of product; the product owner decides
    QUESTION      the PRD must answer it before the behaviour can be tested
    OBLIGATION    an external rule (law, standard, provider policy) that may apply: needs human or legal confirmation
    ASSUMPTION    what the test plan assumes until someone says otherwise
    CONTRADICTION two requirements cannot both hold"""
    id: str
    kind: Literal["DERIVED", "RECOMMENDED", "QUESTION", "OBLIGATION", "ASSUMPTION", "CONTRADICTION"]
    category: str                       # deduplication, consent, concurrency, recovery, billing, scheduling, cancellation, isolation, privacy...
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    text: str                           # the missing requirement, recommendation, obligation or question, in plain words
    why: str = ""                       # what goes wrong if it stays unspecified
    requirement_ids: list[str] = Field(default_factory=list)   # the explicit requirements that raised it
    source: str = ""                    # the rule that raised it, e.g. "core:bulk-dedup" or "email:EMAIL-SUPPRESSION-001"
    scenarios: list[str] = Field(default_factory=list)          # test scenarios once it is decided
    oracles: list[str] = Field(default_factory=list)            # how a test can tell it holds
    references: list[str] = Field(default_factory=list)         # standards, laws, RFCs, provider policies


class CompletenessReview(QAModel):
    """What the PRD forgot: derived requirements, recommendations, open questions, obligations, assumptions and contradictions."""
    domains: list[str] = Field(default_factory=list)            # domain packs that apply, e.g. ["core", "email"]
    items: list[CompletenessItem] = Field(default_factory=list)
    summary: str = ""


class PrdStrategy(QAModel):
    """Test strategy for a requirements document, written around the requirements (see qa_core/prd_strategy.py)."""
    summary: str = ""
    risk_level: str = "LOW"
    risk_areas: list[str] = Field(default_factory=list)
    objectives: list[str] = Field(default_factory=list)
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    approach: list[PrdApproach] = Field(default_factory=list)
    risks: list[PrdRisk] = Field(default_factory=list)
    matrix: dict[str, list[str]] = Field(default_factory=dict)
    test_data: list[str] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    automated: list[str] = Field(default_factory=list)
    manual: list[str] = Field(default_factory=list)
    case_counts: dict[str, int] = Field(default_factory=dict)
    not_included: list[PrdSkipped] = Field(default_factory=list)
    specialists: list[SpecialistPlan] = Field(default_factory=list)


class TestCase(QAModel):
    id: str
    title: str
    capability_id: str
    type: str = "positive"  # positive | negative | boundary | authz | tenant_isolation | contract | flag_state | migration | ...
    priority: str = "P1"
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    expected: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    trace: Trace = Field(default_factory=Trace)
    automation_candidate: bool = True
    automation_target: str | None = None  # pytest | playwright | vitest | k6 | manual
    cohorts: list[str] = Field(default_factory=list)
    generated_by: str = "template"  # template | llm


class Strategy(QAModel):
    summary: str
    objectives: list[str] = Field(default_factory=list)
    in_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    domain_focus: dict[str, str] = Field(default_factory=dict)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    trace: Trace = Field(default_factory=Trace)
    generated_by: str = "template"


class PlanItem(QAModel):
    id: str
    capability_id: str
    title: str
    detail: str = ""
    targets: list[str] = Field(default_factory=list)   # node ids
    tool: str | None = None
    safety_class: str = "benign"
    prerequisites: list[str] = Field(default_factory=list)
    hypothesis: str | None = None     # chaos
    abort_conditions: list[str] = Field(default_factory=list)
    workload: dict[str, Any] | None = None  # perf
    cohorts: list[str] = Field(default_factory=list)


class DomainPlan(QAModel):
    domain: str
    summary: str = ""
    capability_ids: list[str] = Field(default_factory=list)
    items: list[PlanItem] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    maturity: str = "plan"
    trace: Trace = Field(default_factory=Trace)
    generated_by: str = "template"


class RegressionDecisionType(StrEnum):
    KEEP = "KEEP"
    RUN = "RUN"
    UPDATE = "UPDATE"
    ADD = "ADD"
    REVIEW = "REVIEW"
    QUARANTINE = "QUARANTINE"
    DEPRECATE = "DEPRECATE"
    EXPAND = "EXPAND"
    REBASELINE = "REBASELINE"


class RegressionDecision(QAModel):
    test_id: str
    decision: RegressionDecisionType
    reasons: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    risk: float = 0.0
    versions: list[str] = Field(default_factory=list)
    cohorts: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    owner: str | None = None
    expires_at: str | None = None


class RegressionPlan(QAModel):
    decisions: list[RegressionDecision]
    selected: list[str]
    baseline: list[str] = Field(default_factory=list)
    impacted: list[str] = Field(default_factory=list)
    history: list[str] = Field(default_factory=list)
    sampled: list[str] = Field(default_factory=list)
    expanded: list[str] = Field(default_factory=list)
    excluded_count: int = 0
    sample_rate: float = 0.05
    total_tests: int = 0


class AuditFinding(QAModel):
    severity: str  # info | minor | major | blocker
    artifact: str
    message: str
    node_ids: list[str] = Field(default_factory=list)


class AuditVerdict(QAModel):
    invoked: bool
    verdict: str = "NOT_RUN"  # PASS | REVISE | REJECT | NOT_RUN
    reason: str = ""
    findings: list[AuditFinding] = Field(default_factory=list)
    grounding_rate: float = 1.0
    injection_suspected: bool = False
    llm_reviewed: bool = False


class Budget(QAModel):
    profile: str
    token_budget: int
    tokens_used: int = 0
    calls: int = 0
    cached_calls: int = 0
    wallclock_s: float = 0.0
    wallclock_budget_s: int = 0
    exceeded: bool = False
    skipped: list[str] = Field(default_factory=list)


class QualityPackage(QAModel):
    run_id: str = Field(default_factory=lambda: new_id("run"))
    product_id: str
    workflow: str  # change | feature | patch
    profile: str
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    changeset: ChangeSet
    impact_summary: dict[str, Any] = Field(default_factory=dict)
    risk: RiskAssessment
    cohorts: CohortAnalysis
    applicability: ApplicabilityMatrix
    strategy: Strategy
    requirements: list[Requirement] = Field(default_factory=list)
    requirement_review: dict[str, Any] = Field(default_factory=dict)   # document-level questions and gaps
    traceability: list[RequirementTrace] = Field(default_factory=list)
    prd_strategy: PrdStrategy | None = None
    completeness: CompletenessReview | None = None
    business_model: BusinessModel | None = None
    test_cases: list[TestCase] = Field(default_factory=list)
    coverage_matrix: dict[str, Any] = Field(default_factory=dict)
    domain_plans: list[DomainPlan] = Field(default_factory=list)
    regression: RegressionPlan
    gate_preview: list[GateResult] = Field(default_factory=list)
    audit: AuditVerdict
    blind_spots: list[dict[str, Any]] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    budget: Budget
    confidence: dict[str, Any] = Field(default_factory=dict)
