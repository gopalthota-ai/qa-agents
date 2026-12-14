"""Quality Applicability & Risk Engine (plan §5): conservative by construction.

Rules produce MANDATORY/RECOMMENDED/CONDITIONAL from positive evidence; NOT_APPLICABLE needs positive evidence of
absence; everything else is UNKNOWN with what would resolve it. AI may only escalate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from intelligence.graph.model import EdgeType, NodeType, Snapshot
from intelligence.graph.store import GraphStore
from intelligence.impact import ImpactResult
from qa_core.paths import DATA
from qa_core.schemas import (
    ApplicabilityDecision,
    ApplicabilityMatrix,
    Classification,
    ConfidenceScores,
    DecisionSource,
    Priority,
    QualityCapability,
    Registry,
    Trace,
)
from qa_core.schemas.applicability import STRENGTH
from qa_core.schemas.planning import ChangeSet, CohortAnalysis, RiskAssessment

DEFAULT_POLICY = DATA / "policies" / "applicability.yaml"
JOB_RE = re.compile(r"(worker|job|task|cron|queue|celery|scheduler|consumer|webhook)", re.IGNORECASE)
QUEUE_PKGS = {"celery", "kafka", "kafka-python", "confluent-kafka", "pika", "boto3", "redis", "rq", "dramatiq", "bullmq", "amqplib", "kafkajs"}
EVENT_WORDS = re.compile(r"(event|publish|emit|subscribe|consume|webhook)", re.IGNORECASE)
QUEUE_TABLE_RE = re.compile(r"(queue|outbox|inbox|jobs|tasks|deliveries|messages)", re.IGNORECASE)
LLM_PKGS = {"openai", "anthropic", "langchain", "langchain-core", "langgraph", "transformers", "llama-cpp-python", "ollama", "vllm", "litellm",
            "@anthropic-ai/sdk", "ai", "@ai-sdk/openai"}
CACHE_PKGS = {"redis", "memcache", "pymemcache", "aiocache", "cachetools", "ioredis"}
DB_PKGS = {"sqlalchemy", "psycopg", "psycopg2", "asyncpg", "pymongo", "prisma", "pg", "mysql", "mysql2", "sqlite3", "knex", "typeorm", "sequelize"}


class ApplicabilityPolicy(BaseModel):
    pinned_mandatory: list[str] = Field(default_factory=list)
    general_on_code_change: list[str] = Field(default_factory=list)
    not_applicable_requires: dict = Field(default_factory=lambda: {"min_dependency_resolution": 0.8, "snapshot_fresh": True, "no_tier2_in_region": True})
    unobservable_node_types: list[str] = Field(default_factory=list)
    high_risk_baseline: list[str] = Field(default_factory=list)
    high_risk_level: str = "HIGH"
    domain_strength_requires: dict[str, list[str]] = Field(default_factory=dict)
    no_signal_fallback: dict[str, str] = Field(default_factory=dict)
    scope_change_kinds: list[str] = Field(default_factory=lambda: ["infra", "config", "dependency", "build", "schema", "background_job"])


def load_applicability_policy(path: Path | None = None) -> ApplicabilityPolicy:
    return ApplicabilityPolicy.model_validate(yaml.safe_load((path or DEFAULT_POLICY).read_text()) or {})


@dataclass
class RegionFacts:
    """Graph facts about the change region, expressed in the registry's signal vocabulary, with evidence refs."""

    node_types: dict[str, list[str]] = field(default_factory=dict)      # vocab -> node ids
    edge_types: dict[str, list[str]] = field(default_factory=dict)
    change_kinds: set[str] = field(default_factory=set)
    cohort_attributes: dict[str, list[str]] = field(default_factory=dict)
    tier2_paths: list[str] = field(default_factory=list)
    dependency_resolution: float = 0.0
    snapshot_fresh: bool = False
    partial: bool = False
    high_risk: bool = False
    co_change_only: dict[str, list[str]] = field(default_factory=dict)  # vocab items that appear only via co-change expansion
    declared: dict[str, list[str]] = field(default_factory=dict)        # profile-declared facts (slos, runbooks...)
    strong: set[str] = field(default_factory=set)                       # evidence refs that come from the changed symbols themselves

    def present(self, vocab: str) -> list[str]:
        return self.node_types.get(vocab) or self.edge_types.get(vocab) or self.cohort_attributes.get(vocab) or self.declared.get(vocab) or []


def _add(d: dict[str, list[str]], k: str, v: str) -> None:
    d.setdefault(k, [])
    if v not in d[k]:
        d[k].append(v)


def derive_facts(store: GraphStore, snap: Snapshot, changeset: ChangeSet, impact: ImpactResult, impact_with_history: ImpactResult | None,
                 cohorts: CohortAnalysis | None, risk: RiskAssessment | None, profile_declared: dict | None = None,
                 high_risk_level: str = "HIGH") -> RegionFacts:
    f = RegionFacts()
    f.change_kinds = set(changeset.change_kinds)
    f.dependency_resolution = snap.scores.dependency_resolution
    f.snapshot_fresh = snap.scores.snapshot_fresh
    f.partial = snap.partial
    region_nodes = [i.node for i in impact.impacted] + [store.node(snap.id, s) for s in changeset.seeds]
    region_nodes = [n for n in region_nodes if n is not None]
    seeds = set(changeset.seeds) | {s.node_id for s in changeset.symbols}
    f.strong |= seeds
    for sid in seeds:
        for e in store.edges(snap.id, src=sid):
            f.strong.add(e.dst); f.strong.add(f"{e.src}->{e.dst}")
            for c in store.node(snap.id, e.dst).attrs.get("sensitive_columns", []) if store.node(snap.id, e.dst) else []:
                f.strong.add(f"{e.dst}#{c}")
        n0 = store.node(snap.id, sid)
        if n0:
            for c in n0.attrs.get("sensitive_fields") or []:
                f.strong.add(f"{sid}#{c}")
            if n0.type == NodeType.ENDPOINT:
                for e in store.edges(snap.id, src=sid, type=EdgeType.ROUTES_TO):
                    f.strong.add(e.dst)
            for e in store.edges(snap.id, dst=sid, type=EdgeType.ROUTES_TO):
                f.strong.add(e.src)  # the endpoint served by a changed handler
    for c in changeset.contract_changes:
        f.strong.add(c.endpoint_id)
        if c.kind == "added":
            f.change_kinds.add("added_endpoint")
    for d in changeset.dependency_changes:
        f.strong.add(f"package:{d.name}")
    f.strong |= set(impact.boundaries) | set(impact.flags)
    f.strong |= {f"change_kind:{k}" for k in f.change_kinds}
    pkgs = {n.name for n in store.nodes(snap.id, type=NodeType.PACKAGE)}
    for n in region_nodes:
        if n.path and snap.tiers.get(n.path) == 2 and n.path not in f.tier2_paths:
            f.tier2_paths.append(n.path)
        if n.type == NodeType.ENDPOINT:
            _add(f.node_types, "Endpoint", n.id)
            if n.attrs.get("authenticated"):
                _add(f.node_types, "Role", n.id); _add(f.node_types, "Permission", n.id)
        elif n.type == NodeType.TABLE:
            _add(f.node_types, "Table", n.id); _add(f.node_types, "Database", n.id)
            for c in n.attrs.get("sensitive_columns") or []:
                _add(f.node_types, "SensitiveField", f"{n.id}#{c}")
        elif n.type == NodeType.MIGRATION:
            _add(f.node_types, "Migration", n.id)
        elif n.type == NodeType.FLAG:
            _add(f.node_types, "FeatureFlag", n.id)
        elif n.type == NodeType.COMPONENT:
            _add(f.node_types, "Component", n.id); _add(f.node_types, "UIRoute", n.id)
        elif n.type == NodeType.PACKAGE:
            _add(f.node_types, "Package", n.id); _add(f.node_types, "Dependency", n.id)
        elif n.type == NodeType.DEPENDENCY:
            _add(f.node_types, "Dependency", n.id); _add(f.node_types, "ExternalService", n.id); _add(f.node_types, "Integration", n.id)
            if n.attrs.get("kind") == "llm":
                _add(f.node_types, "LLMCall", n.id); _add(f.node_types, "AIFeature", n.id)
        elif n.type == NodeType.CONFIG:
            _add(f.node_types, "Config", n.id)
            if n.attrs.get("infra"):
                _add(f.node_types, "Deployment", n.id)
        elif n.type == NodeType.BOUNDARY:
            if "tenant" in n.id:
                _add(f.node_types, "TenantBoundary", n.id)
            if "auth" in n.id:
                _add(f.node_types, "Role", n.id); _add(f.node_types, "Permission", n.id)
        elif n.type in (NodeType.SYMBOL, NodeType.FILE, NodeType.MODULE):
            mod = str(n.attrs.get("module", n.path or ""))
            if JOB_RE.search(mod) or JOB_RE.search(n.name):
                _add(f.node_types, "Job", n.id)
                if EVENT_WORDS.search(n.name) or "queue" in mod.lower():
                    _add(f.node_types, "Queue", n.id); _add(f.node_types, "Event", n.id)
            for c in n.attrs.get("sensitive_fields") or []:
                _add(f.node_types, "SensitiveField", f"{n.id}#{c}")
            if (n.path or "").endswith((".tsx", ".jsx", ".vue", ".svelte")):
                _add(f.node_types, "Component", n.id)
            if n.attrs.get("kind") == "function" and any(d.endswith(("middleware", "on_event", "lifespan")) for d in n.attrs.get("decorators", [])):
                _add(f.node_types, "Service", n.id)
            if "cache" in mod.lower() or "cache" in n.name.lower():
                _add(f.node_types, "Cache", n.id)
    if "auth" in f.change_kinds:
        _add(f.node_types, "Role", "change:auth"); _add(f.node_types, "Permission", "change:auth")
        f.strong.add("change:auth")
    if "observability" in f.change_kinds:
        f.strong.add("change_kind:observability")
    for n in region_nodes:
        if n.type == NodeType.TABLE and (QUEUE_TABLE_RE.search(n.name) or EVENT_WORDS.search(n.name)):
            _add(f.node_types, "Queue", n.id); _add(f.node_types, "Event", n.id)
    for b in impact.boundaries:
        if "tenant" in b:
            _add(f.node_types, "TenantBoundary", b)
        if "auth" in b:
            _add(f.node_types, "Role", b); _add(f.node_types, "Permission", b)
    for fl in impact.flags:
        _add(f.node_types, "FeatureFlag", fl)
    # edges in region
    region_ids = {n.id for n in region_nodes}
    for e in store.edges(snap.id):
        if e.src in region_ids and e.type in (EdgeType.WRITES, EdgeType.CALLS, EdgeType.DEPENDS_ON, EdgeType.SCOPED_BY, EdgeType.GUARDED_BY, EdgeType.CONSUMES):
            _add(f.edge_types, e.type.value, f"{e.src}->{e.dst}")
            if e.type == EdgeType.CONSUMES:
                _add(f.node_types, "Contract", e.dst)
    for c in changeset.contract_changes:
        _add(f.node_types, "Contract", c.endpoint_id)
    for d in changeset.dependency_changes:
        _add(f.node_types, "Dependency", f"package:{d.name}"); _add(f.node_types, "Package", f"package:{d.name}")
    # service-level facts from packages used by the region
    region_pkgs = {e.dst.split(":", 1)[1] for e in store.edges(snap.id, type=EdgeType.DEPENDS_ON) if e.src in region_ids} | \
        {d.name for d in changeset.dependency_changes}
    if region_pkgs & QUEUE_PKGS:
        for p in sorted(region_pkgs & QUEUE_PKGS):
            _add(f.node_types, "Queue", f"package:{p}"); _add(f.node_types, "Event", f"package:{p}")
    if region_pkgs & LLM_PKGS or any(p in LLM_PKGS for p in pkgs if p in region_pkgs):
        for p in sorted(region_pkgs & LLM_PKGS):
            _add(f.node_types, "LLMCall", f"package:{p}")
    if region_pkgs & CACHE_PKGS or "cache" in f.change_kinds:
        for p in sorted(region_pkgs & CACHE_PKGS) or ["change:cache"]:
            _add(f.node_types, "Cache", p if p.startswith("change") else f"package:{p}")
    if "infra" in f.change_kinds:
        for cf in changeset.files:
            if cf.lang in ("yaml", "hcl", "dockerfile", "json", "toml"):
                _add(f.node_types, "Deployment", f"file:{cf.path}")
    if "background_job" in f.change_kinds and "Job" not in f.node_types:
        for s in changeset.symbols:
            if JOB_RE.search(s.path):
                _add(f.node_types, "Job", s.node_id)
    if "Job" in f.node_types or "Service" in f.node_types or "infra" in f.change_kinds:
        for v in f.node_types.get("Job", []) + f.node_types.get("Deployment", []):
            _add(f.node_types, "Service", v)
    # workflows: several impacted endpoints sharing a table
    eps = f.node_types.get("Endpoint", [])
    if len(eps) >= 2:
        tables_by_ep: dict[str, set[str]] = {}
        for ep in eps:
            h = store.edges(snap.id, src=ep, type=EdgeType.ROUTES_TO)
            for e in h:
                tables_by_ep[ep] = {x.dst for x in store.edges(snap.id, src=e.dst) if x.type in (EdgeType.READS, EdgeType.WRITES)}
        shared = [ep for ep, ts in tables_by_ep.items() if any(ts & ots for oep, ots in tables_by_ep.items() if oep != ep)]
        for ep in shared:
            _add(f.node_types, "Workflow", ep)
    # cohorts
    if cohorts:
        for ci in cohorts.affected:
            for w in ci.why:
                if "customization" in w:
                    _add(f.cohort_attributes, "customization", ci.cohort_id)
                if "compliance" in w or "region" in w:
                    _add(f.cohort_attributes, "compliance", ci.cohort_id)
                if "region" in w:
                    _add(f.node_types, "Region", ci.cohort_id)
    # declared facts (profile)
    for k, v in (profile_declared or {}).items():
        if v:
            f.declared[k] = [str(x) for x in (v if isinstance(v, list) else [v])]
    # history-only facts
    if impact_with_history is not None:
        base_ids = {i.node.id for i in impact.impacted}
        for i in impact_with_history.impacted:
            if i.node.id in base_ids:
                continue
            vocab = {NodeType.ENDPOINT: "Endpoint", NodeType.TABLE: "Table", NodeType.FLAG: "FeatureFlag", NodeType.MIGRATION: "Migration",
                     NodeType.COMPONENT: "Component"}.get(i.node.type)
            if vocab and vocab not in f.node_types:
                _add(f.co_change_only, vocab, i.node.id)
    order = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    f.high_risk = bool(risk and order.index(risk.level) >= order.index(high_risk_level)) and bool(f.change_kinds & {"code", "schema", "config", "dependency", "infra"})
    return f


class ApplicabilityEngine:
    def __init__(self, registry: Registry, policy: ApplicabilityPolicy | None = None):
        self.registry = registry
        self.policy = policy or load_applicability_policy()

    def evaluate(self, run_id: str, facts: RegionFacts, scores: ConfidenceScores, workflow: str = "change",
                 ai_escalations: list[dict] | None = None, known_nodes: set[str] | None = None) -> ApplicabilityMatrix:
        decisions = [self._decide(cap, facts, scores, workflow) for cap in self.registry.capabilities]
        by_id = {d.capability_id: d for d in decisions}
        for esc in ai_escalations or []:
            d = by_id.get(esc.get("capability_id", ""))
            if d is None:
                continue
            try:
                proposed = Classification(esc.get("classification", ""))
            except ValueError:
                continue
            refs = [r for r in esc.get("evidence", []) if known_nodes is None or r in known_nodes]
            if STRENGTH[proposed] > STRENGTH[d.classification] and refs:
                d.classification, d.source = proposed, DecisionSource.AI_ESCALATION
                d.evidence.node_ids = sorted(set(d.evidence.node_ids) | set(refs))
                d.ai_note = f"escalated by Change & Impact agent: {esc.get('reason', '')[:300]}"
                d.risk_justification = (d.risk_justification + " | " if d.risk_justification else "") + f"AI: {esc.get('reason', '')[:200]}"
            else:
                d.ai_note = f"AI proposed {proposed.value} (not applied: {'no grounded evidence' if not refs else 'AI may only escalate'}): {esc.get('reason', '')[:200]}"
        return ApplicabilityMatrix(run_id=run_id, decisions=decisions)

    # -- single capability -----------------------------------------------------------------------
    def _decide(self, cap: QualityCapability, f: RegionFacts, scores: ConfidenceScores, workflow: str) -> ApplicabilityDecision:
        d = ApplicabilityDecision(capability_id=cap.id, classification=Classification.UNKNOWN, source=DecisionSource.FALLBACK,
                                  confidence=scores, gate_applicable=cap.gate_template is not None)
        if cap.id in self.policy.pinned_mandatory:
            d.classification, d.source = Classification.MANDATORY, DecisionSource.ORG_POLICY
            d.rule_ids = ["org:pinned_mandatory"]
            d.risk_justification = "pinned MANDATORY by organization policy"
            return d
        matched: list[str] = []
        evidence: list[str] = []
        strong_hit = False
        vocab_all: set[str] = set()
        dom = cap.domain.value
        needs_kinds = set(self.policy.domain_strength_requires.get(dom, []))
        for i, sig in enumerate(cap.applicability_signals):
            strong_before = strong_hit
            hit = False
            specific_absent = False
            present_types = []
            for v in sig.node_types:
                vocab_all.add(v)
                refs = f.present(v)
                if refs:
                    present_types.append(v)
                    hit = True; evidence += refs[:8]; d.affected_components += [r for r in refs[:8] if r not in d.affected_components]
                    strong_refs = [r for r in refs if r in f.strong or r in f.declared.get(v, []) or str(r).startswith("change:")]
                    if strong_refs and not (needs_kinds and v in ("Endpoint", "Table", "Database") and not (needs_kinds & f.change_kinds)):
                        strong_hit = True
                else:
                    specific_absent = True
            # an Endpoint-only match on a signal that names more specific types (Contract, Workflow, Job...) is weak
            if present_types == ["Endpoint"] and specific_absent and len(sig.node_types) > 1:
                strong_hit = strong_hit and cap.id in ("api",)
            # a signal naming node types AND edge types means "such an edge touching such a node" (SCOPED_BY a TenantBoundary),
            # not "any edge of that type" (SCOPED_BY the auth boundary is not tenancy)
            qualifying = {str(r) for v in sig.node_types for r in (f.present(v) or [])}
            for v in sig.edge_types:
                vocab_all.add(v)
                refs = f.edge_types.get(v) or []
                if sig.node_types:
                    refs = [r for r in refs if set(str(r).split("->", 1)) & qualifying]
                if refs:
                    hit = True; evidence += refs[:5]
                    if any(r in f.strong for r in refs):
                        strong_hit = True
            for v in sig.change_kinds:
                vocab_all.add(f"change:{v}")
                if v in f.change_kinds:
                    hit = True; evidence.append(f"change_kind:{v}"); strong_hit = True
            for v in sig.cohort_attributes:
                vocab_all.add(f"cohort:{v}")
                if refs := f.cohort_attributes.get(v):
                    hit = True; evidence += refs[:5]; d.affected_cohorts += refs[:5]
            if sig.strength == "weak":
                strong_hit = strong_before
            if hit:
                matched.append(f"signal:{cap.id}:{i}")
        # patch/release workflow pins its own domain
        if workflow == "patch" and cap.id in ("patch", "backport", "cumulative_patch", "upgrade", "rollback", "api_consumer_impact"):
            matched.append(f"workflow:{workflow}")
            evidence.append(f"workflow:{workflow}")
        if matched:
            d.classification = {Priority.P0: Classification.MANDATORY, Priority.P1: Classification.RECOMMENDED, Priority.P2: Classification.CONDITIONAL}[cap.priority_default]
            if not strong_hit and cap.id not in ("tenant_isolation", "multi_tenant_data"):
                d.classification = {Classification.MANDATORY: Classification.RECOMMENDED, Classification.RECOMMENDED: Classification.CONDITIONAL,
                                    Classification.CONDITIONAL: Classification.CONDITIONAL}[d.classification]
                matched.append("strength:weak_transitive_evidence")
            d.source = DecisionSource.RULE
            d.rule_ids = matched
            d.evidence = Trace(node_ids=sorted({e for e in evidence if ":" in e and not e.startswith(("change_kind", "workflow", "signal"))}), notes="; ".join(sorted(set(evidence))[:12]))
            d.risk_justification = f"{cap.name}: positive signal(s) in change region ({', '.join(sorted({e.split(':')[0] for e in evidence}))})"
            if d.classification == Classification.CONDITIONAL:
                d.prerequisites = [f"confirm {cap.name.lower()} is relevant for: {', '.join(d.affected_components[:3]) or 'this change'}"]
        elif not cap.applicability_signals:
            self._no_signal(cap, d, f)
        else:
            observable = {v for v in vocab_all if not v.startswith(("change:", "cohort:")) and v not in self.policy.unobservable_node_types}
            if vocab_all and not observable and not any(v.startswith(("change:", "cohort:")) for v in vocab_all):
                d.classification = Classification.UNKNOWN
                d.rule_ids = ["fallback:unobservable_signals"]
                d.what_would_resolve = [f"declare {', '.join(sorted(vocab_all)).lower()} in the product profile (profile.declared)"]
                d.unresolved_assumptions = [f"analyzers cannot observe {', '.join(sorted(vocab_all))}"]
            else:
                missing = self._absence_blockers(f)
                history_hit = [v for v in vocab_all if v in f.co_change_only]
                if history_hit:
                    d.classification = Classification.RECOMMENDED
                    d.source = DecisionSource.FALLBACK
                    d.escalate_for_review = True
                    d.rule_ids = ["fallback:conflicting_evidence"]
                    d.evidence = Trace(node_ids=sorted({x for v in history_hit for x in f.co_change_only[v]}))
                    d.risk_justification = f"static analysis finds no {cap.name.lower()} signal, but co-change history reaches {', '.join(history_hit)}; human review"
                elif not missing:
                    d.classification = Classification.NOT_APPLICABLE
                    d.source = DecisionSource.RULE
                    d.rule_ids = ["rule:verified_absence"]
                    d.evidence = Trace(notes=f"none of {sorted(vocab_all)} in change region; resolution={f.dependency_resolution:.2f}; fresh={f.snapshot_fresh}; tier2_in_region=0")
                    d.risk_justification = f"verified absence: no {', '.join(sorted(vocab_all))} reachable from the change"
                else:
                    d.classification = Classification.UNKNOWN
                    d.rule_ids = ["fallback:incomplete_graph"]
                    d.what_would_resolve = missing
                    d.unresolved_assumptions = [f"absence of {', '.join(sorted(vocab_all))} could not be verified"]
        if f.high_risk and cap.id in self.policy.high_risk_baseline and STRENGTH[d.classification] < STRENGTH[Classification.MANDATORY]:
            d.classification, d.source = Classification.MANDATORY, DecisionSource.FALLBACK
            d.rule_ids = [*d.rule_ids, "fallback:high_risk_baseline"]
            d.risk_justification = (d.risk_justification + " | " if d.risk_justification else "") + "high-risk change: conservative baseline"
        if f.tier2_paths and cap.id in ("regression", "integration", "api") and STRENGTH[d.classification] < STRENGTH[Classification.MANDATORY]:
            d.classification, d.source = Classification.MANDATORY, DecisionSource.FALLBACK
            d.rule_ids = [*d.rule_ids, "fallback:tier2_region"]
            d.unresolved_assumptions.append(f"Tier 2 files in region: {', '.join(f.tier2_paths[:3])}")
        d.recommended_plugins = list(cap.supported_plugins)
        return d

    def _no_signal(self, cap: QualityCapability, d: ApplicabilityDecision, f: RegionFacts) -> None:
        """Capabilities without registry signals: the change scope (fully observable) decides."""
        kinds = f.change_kinds
        mode = self.policy.no_signal_fallback.get(cap.domain.value, "general")
        if cap.id in self.policy.general_on_code_change:
            mode = "general"
        if "code" not in kinds and kinds <= {"docs"}:
            d.classification, d.rule_ids = Classification.NOT_APPLICABLE, ["fallback:docs_only"]
            d.risk_justification = "documentation-only change"
            d.evidence = Trace(notes="change_kinds=" + ",".join(sorted(kinds)))
            return
        scope_hit = sorted(kinds & set(self.policy.scope_change_kinds))
        notes = "change_kinds=" + ",".join(sorted(kinds))
        if mode == "general":
            if "code" in kinds or "test" in kinds:
                d.classification = Classification.RECOMMENDED if cap.priority_default == Priority.P0 else Classification.CONDITIONAL
                d.source, d.rule_ids = DecisionSource.FALLBACK, ["org:general_on_code_change"]
                d.risk_justification = "general capability; applies to any code change (no graph signal needed)"
            else:
                d.classification, d.rule_ids = Classification.NOT_APPLICABLE, ["fallback:no_code_change"]
                d.risk_justification = "no code changed"
            d.evidence = Trace(notes=notes)
            return
        if mode == "conditional_on_code":
            if kinds & {"auth", "sensitive_data", "tenant_boundary", "api_contract", "dependency"}:
                d.classification, d.source, d.rule_ids = Classification.CONDITIONAL, DecisionSource.FALLBACK, ["fallback:security_scope"]
                d.risk_justification = f"{cap.name}: change touches {', '.join(sorted(kinds & {'auth', 'sensitive_data', 'tenant_boundary', 'api_contract', 'dependency'}))}"
                d.prerequisites = [f"security review decides whether {cap.name.lower()} is needed for this change"]
            else:
                d.classification, d.rule_ids = Classification.NOT_APPLICABLE, ["fallback:security_scope_absent"]
                d.risk_justification = "no auth, sensitive-data, tenancy, contract or dependency change"
            d.evidence = Trace(notes=notes)
            return
        if mode == "scope_tables":
            hit = f.present("Table")
        elif mode == "scope_ui":
            hit = f.present("Component") or (["change:ui"] if "ui" in kinds else [])
        else:
            hit = scope_hit or f.present("Deployment") or f.present("Job")
        if hit:
            d.classification, d.source, d.rule_ids = Classification.CONDITIONAL, DecisionSource.FALLBACK, [f"fallback:{mode}"]
            d.risk_justification = f"{cap.name}: change scope includes {', '.join(str(h) for h in hit[:4])}"
            d.prerequisites = [f"confirm {cap.name.lower()} is in scope for this release"]
            d.evidence = Trace(node_ids=[h for h in hit if ":" in str(h) and not str(h).startswith("change")][:5], notes=notes)
        else:
            d.classification, d.rule_ids = Classification.NOT_APPLICABLE, [f"fallback:{mode}_absent"]
            d.risk_justification = f"{cap.name} is {mode.replace('scope_', '').replace('scope', 'release/infrastructure')}-scoped; this change is code-only " \
                                   f"({', '.join(sorted(kinds))})"
            d.evidence = Trace(notes=notes)

    def _absence_blockers(self, f: RegionFacts) -> list[str]:
        req = self.policy.not_applicable_requires
        out = []
        if f.dependency_resolution < float(req.get("min_dependency_resolution", 0.8)):
            out.append(f"raise dependency resolution above {req.get('min_dependency_resolution', 0.8)} (now {f.dependency_resolution:.2f}): import coverage or runtime traces")
        if req.get("snapshot_fresh", True) and not f.snapshot_fresh:
            out.append("re-index: snapshot is stale")
        if req.get("no_tier2_in_region", True) and f.tier2_paths:
            out.append(f"Tier 2 files in region ({len(f.tier2_paths)}): add a Tier 1 analyzer or confirm manually")
        if f.partial:
            out.append("index is partial: wait for indexing to finish")
        return out
