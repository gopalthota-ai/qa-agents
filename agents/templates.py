"""Deterministic (T1) generators. They always run; LLM roles may enrich their output but never replace the trace."""
from __future__ import annotations

from intelligence.graph.model import EdgeType, NodeType, Snapshot
from intelligence.graph.store import GraphStore
from intelligence.impact import ImpactResult
from qa_core.schemas import ApplicabilityMatrix, Classification, Trace
from qa_core.schemas.planning import (
    ChangeSet,
    CohortAnalysis,
    DomainPlan,
    PlanItem,
    RiskAssessment,
    Strategy,
    TestCase,
)

DOMAIN_NAMES = {"A": "functional", "B": "performance", "C": "chaos_resilience", "D": "security_privacy", "E": "data", "F": "release_upgrade_patch",
                "G": "ux_compatibility", "H": "ai_agentic", "I": "production_operations"}


def _active(matrix: ApplicabilityMatrix, min_cls: Classification = Classification.RECOMMENDED) -> dict[str, Classification]:
    order = {Classification.MANDATORY: 3, Classification.RECOMMENDED: 2, Classification.CONDITIONAL: 1}
    return {d.capability_id: d.classification for d in matrix.decisions if order.get(d.classification, 0) >= order.get(min_cls, 0)}


def strategy_template(changeset: ChangeSet, impact: ImpactResult, risk: RiskAssessment, matrix: ApplicabilityMatrix, cohorts: CohortAnalysis,
                      snap: Snapshot, workflow: str) -> Strategy:
    mand = sorted(d.capability_id for d in matrix.decisions if d.classification == Classification.MANDATORY)
    rec = sorted(d.capability_id for d in matrix.decisions if d.classification == Classification.RECOMMENDED)
    unknown = sorted(d.capability_id for d in matrix.decisions if d.classification == Classification.UNKNOWN)
    eps = [e.node.id for e in impact.endpoints]
    s = Strategy(
        summary=f"{workflow.capitalize()} '{changeset.title or changeset.id}' is {risk.level} risk (score {risk.score}). "
                f"{len(changeset.symbols)} changed symbols reach {len(eps)} endpoints, {len(impact.tables)} tables and {len(impact.tests)} existing tests. "
                f"{len(mand)} capabilities are mandatory, {len(rec)} recommended, {len(unknown)} undetermined.",
        objectives=[f"Prove no regression in the {len(eps)} impacted endpoints", *(["Prove tenant isolation for every impacted scoped endpoint"] if any("tenant" in b for b in impact.boundaries) else []),
                    *(["Validate forward and rollback of schema migrations"] if changeset.migrations else []),
                    *(["Protect API consumers from the contract change"] if changeset.contract_changes else []),
                    "Produce attested evidence for every mandatory gate"],
        in_scope=eps[:20] + [t.node.id for t in impact.tables][:10],
        out_of_scope=[f"capabilities verified NOT_APPLICABLE: {len([d for d in matrix.decisions if d.classification == Classification.NOT_APPLICABLE])}"],
        domain_focus={}, entry_criteria=["snapshot fresh and indexed", "build digest available for evidence binding", "test environment authorized"],
        exit_criteria=["all MANDATORY capabilities have verified evidence or an approved waiver", "no CONTRADICTED verifier verdicts",
                       "regression selection executed including sampled excluded tests"],
        environments=["local-dev (unit, api)", "test-01 (integration, tenant isolation, migration)", "staging-01 (performance, chaos planning only)"],
        risks=list(risk.reasons), assumptions=list(cohorts.assumptions),
        trace=Trace(node_ids=sorted({*changeset.seeds[:20], *eps[:20]})), generated_by="template")
    for d in matrix.decisions:
        if d.classification in (Classification.MANDATORY, Classification.RECOMMENDED):
            dom = d.capability_id
            s.domain_focus.setdefault(dom, d.risk_justification[:120])
    s.domain_focus = dict(list(s.domain_focus.items())[:25])
    return s


def functional_cases_template(store: GraphStore, snap: Snapshot, changeset: ChangeSet, impact: ImpactResult, matrix: ApplicabilityMatrix,
                              cohorts: CohortAnalysis) -> list[TestCase]:
    active = _active(matrix, Classification.CONDITIONAL)
    cases: list[TestCase] = []
    n = 0
    coh = [a.cohort_id for a in cohorts.affected][:3]

    def add(title, cap, typ, prio, steps, expected, nodes, pre=None, target="pytest", data=None):
        nonlocal n
        n += 1
        cases.append(TestCase(id=f"TC-{n:03d}", title=title, capability_id=cap, type=typ, priority=prio, preconditions=pre or [], steps=steps,
                              expected=expected, data=data or {}, trace=Trace(node_ids=nodes), automation_target=target, cohorts=coh))

    for e in impact.endpoints:
        ep = e.node
        name = ep.name
        handler = ep.attrs.get("handler")
        nodes = [ep.id] + ([handler] if handler else [])
        if "api" in active or "regression" in active:
            add(f"{name}: happy path returns success and expected schema", "api", "positive", "P0",
                ["Authenticate as a valid user" if ep.attrs.get("authenticated") else "No authentication", f"Call {name} with valid payload"],
                ["2xx status", f"response matches {ep.attrs.get('response_model') or 'documented schema'}"], nodes)
        if "negative" in active:
            add(f"{name}: invalid payload is rejected", "negative", "negative", "P1", [f"Call {name} with missing/invalid fields"],
                ["4xx status with validation detail", "no state change"], nodes)
        if ep.attrs.get("authenticated") and ("authorization" in active or "authentication" in active):
            add(f"{name}: unauthenticated and wrong-role access denied", "authorization", "authz", "P0",
                [f"Call {name} without token", f"Call {name} with a token lacking the required role"], ["401 without token", "403 with insufficient role"], nodes)
        if ep.attrs.get("tenant_scoped") and "tenant_isolation" in active:
            add(f"{name}: tenant A cannot read or affect tenant B data", "tenant_isolation", "tenant_isolation", "P0",
                ["Create data as tenant A", f"Call {name} as tenant B referencing tenant A identifiers", "Repeat with X-Tenant-Id header spoofing"],
                ["404/403 for tenant B", "no tenant A rows in any response, export or cache"], nodes + ["boundary:tenant"], target="pytest")
        if "{" in name and "boundary" in active:
            add(f"{name}: unknown and malformed path identifiers", "boundary", "boundary", "P1", [f"Call {name} with non-existent id, empty id, overlong id"],
                ["404 for unknown", "422/404 for malformed", "no 5xx"], nodes)
    for flag in impact.flags:
        if "feature_flag_states" in active or "feature_interaction" in active:
            guarded = [e.src for e in store.edges(snap.id, dst=flag, type=EdgeType.GUARDED_BY)]
            add(f"{flag}: behaviour with flag ON and OFF (and per-tenant override)", "feature_flag_states", "flag_state", "P0",
                ["Run the guarded flow with the flag OFF", "Run with the flag ON", "Run with a tenant override differing from the default"],
                ["both paths succeed", "no invoice/order left inconsistent when switching"], [flag, *guarded[:3]])
    for mig in changeset.migrations:
        add(f"{mig.split(':', 1)[1]}: forward migration on large fixture then rollback", "data_migration", "migration", "P0",
            ["Load fixture with N rows incl. edge values", "Apply migration", "Run smoke on impacted endpoints", "Roll back", "Compare row checksums"],
            ["migration completes within budget", "rollback restores data", "no endpoint 5xx"], [mig, *[f"table:{t}" for t in changeset.tables_touched[:3]]])
    for c in changeset.contract_changes:
        if c.kind != "added":
            add(f"{c.endpoint_id}: consumers tolerate contract change ({c.kind})", "contract", "contract", "P0",
                [f"Replay consumer calls from {', '.join(c.consumers[:3]) or 'known clients'}", "Compare response schema before/after"],
                ["no consumer breaks", "deprecated fields still served or versioned"], [c.endpoint_id, *c.consumers[:3]])
    for d in changeset.dependency_changes:
        if d.major:
            add(f"{d.name}: major bump compatibility ({d.old} -> {d.new})", "dependency_compatibility", "compatibility", "P0",
                ["Install new version", "Run full unit + API suites", "Scan changelog for breaking changes"], ["all suites pass", "no deprecated API usage"], [f"package:{d.name}"])
    if not cases and changeset.symbols:
        for s in changeset.symbols[:5]:
            add(f"{s.name}: unit behaviour preserved after change", "unit", "positive", "P1", [f"Exercise {s.node_id} with representative inputs"],
                ["outputs unchanged for unchanged inputs", "new behaviour matches the change description"], [s.node_id])
    return cases


def _items(prefix: str, specs: list[tuple]) -> list[PlanItem]:
    out = []
    for i, (cap, title, detail, targets, extra) in enumerate(specs, 1):
        out.append(PlanItem(id=f"{prefix}-{i:02d}", capability_id=cap, title=title, detail=detail, targets=targets, **extra))
    return out


def domain_plans_template(store: GraphStore, snap: Snapshot, changeset: ChangeSet, impact: ImpactResult, matrix: ApplicabilityMatrix,
                          cohorts: CohortAnalysis, workflow: str, min_cls: Classification, domain_of: dict[str, str] | None = None) -> list[DomainPlan]:
    active = _active(matrix, min_cls)
    domain_of = domain_of or {}
    ai_caps = [c for c in active if domain_of.get(c, "").startswith("H")]
    eps = [e.node for e in impact.endpoints]
    tables = [t.node.id for t in impact.tables]
    tenant = any("tenant" in b for b in impact.boundaries)
    plans: list[DomainPlan] = []
    scale = max((a.risk for a in cohorts.affected), default=0.5)

    def plan(domain: str, specs: list[tuple], summary: str, caps: list[str]) -> None:
        caps_on = [c for c in caps if c in active]
        if not caps_on:
            return
        items = _items(domain[:3].upper(), [s for s in specs if s[0] in active])
        if not items:
            return
        plans.append(DomainPlan(domain=domain, summary=summary, capability_ids=caps_on, items=items,
                                trace=Trace(node_ids=sorted({t for it in items for t in it.targets})), generated_by="template"))

    # B performance
    specs = []
    for ep in eps:
        specs.append(("load", f"Load test {ep.name} at cohort-derived rate", "p95/p99 vs SLO; SLO must be declared or gate is BLOCKED", [ep.id],
                      {"tool": "k6", "workload": {"vus": int(20 + 200 * scale), "duration": "5m", "ramp": "1m", "cohort_weighting": [a.cohort_id for a in cohorts.affected[:3]]}}))
    if "cache" in changeset.change_kinds:
        specs.append(("cache_performance", "Cache hit ratio, TTL expiry and invalidation latency", "measure hit/miss and stale-read window after invalidation",
                      [s.node_id for s in changeset.symbols if "cache" in s.path.lower()][:5], {"tool": "k6"}))
    if "background_job" in changeset.change_kinds:
        specs.append(("queue_performance", "Backlog drain rate and retry storm", "enqueue burst, measure drain time and retry amplification",
                      [s.node_id for s in changeset.symbols][:5], {}))
    for t in tables[:3]:
        specs.append(("database_performance", f"Query plan and index use on {t}", "EXPLAIN impacted queries at 10x data volume", [t], {}))
    plan("performance", specs, "Validate latency, throughput and resource behaviour of the impacted surface under cohort-realistic workloads.",
         ["load", "cache_performance", "queue_performance", "database_performance", "stress", "soak", "perf_regression"])
    # C chaos
    specs = []
    for t in tables[:2]:
        specs.append(("chaos_experiment", "Database latency +500ms and connection loss while calling impacted endpoints", "steady state: error rate < 1%, p99 < SLO",
                      [t, *[e.id for e in eps[:3]]], {"tool": "toxiproxy", "safety_class": "disruptive", "hypothesis": "requests degrade gracefully and recover within 30s",
                                                      "abort_conditions": ["error rate > 5% for 30s", "any cross-tenant response", "health probe down > 20s"]}))
    if "cache" in changeset.change_kinds:
        specs.append(("dependency_failure", "Cache unavailable: fallback to source of truth", "kill cache dependency; verify correctness not just availability",
                      [s.node_id for s in changeset.symbols][:3], {"tool": "toxiproxy", "safety_class": "disruptive", "hypothesis": "sessions still validate from the database",
                                                                   "abort_conditions": ["auth failures > 2%"]}))
    if "background_job" in changeset.change_kinds:
        specs.append(("retry_timeout", "Downstream webhook target returns 5xx/timeouts", "verify bounded retries with backoff and idempotent redelivery",
                      [s.node_id for s in changeset.symbols][:3], {"safety_class": "disruptive", "hypothesis": "retries are bounded and jittered",
                                                                   "abort_conditions": ["retry rate grows unbounded for 60s"]}))
    plan("chaos_resilience", specs, "Experiments planned for non-production only; production chaos execution is disabled in MVP/V1.",
         ["chaos_experiment", "dependency_failure", "retry_timeout", "recovery", "circuit_breaker"])
    # D security
    specs = [("sast", "Static analysis of changed files", "semgrep with product ruleset; zero critical", [f"file:{f.path}" for f in changeset.files][:10], {"tool": "semgrep"}),
             ("secrets_scanning", "Secret scan of the diff", "gitleaks on the change range", [], {"tool": "gitleaks"})]
    if changeset.dependency_changes:
        specs.append(("sca", "Dependency vulnerability scan", "trivy/osv on new lockfile", [f"package:{d.name}" for d in changeset.dependency_changes], {"tool": "trivy"}))
    if tenant:
        specs.append(("tenant_isolation", "Cross-tenant access matrix on impacted scoped endpoints", "every scoped endpoint x {own, other, spoofed header, stale token}",
                      [e.id for e in eps if e.attrs.get("tenant_scoped")], {}))
    if any(e.attrs.get("authenticated") for e in eps):
        specs.append(("authorization", "Role x endpoint authorization matrix", "all roles against all impacted endpoints; deny by default",
                      [e.id for e in eps if e.attrs.get("authenticated")], {}))
    if "sensitive_data" in changeset.change_kinds:
        specs.append(("privacy", "PII exposure in responses, logs and exports", "scan impacted outputs for sensitive fields", [s.node_id for s in changeset.symbols][:5], {}))
    if "auth" in changeset.change_kinds:
        specs.append(("authentication", "Session lifecycle: issue, refresh, revoke, expiry, replay", "revoked tokens must fail immediately even when cached",
                      [s.node_id for s in changeset.symbols][:5], {}))
    plan("security_privacy", specs, "Shift-left scans plus behavioural security tests derived from the impacted boundaries.",
         ["sast", "secrets_scanning", "sca", "tenant_isolation", "authorization", "privacy", "authentication", "dast", "api_security"])
    # E data
    specs = []
    for mig in changeset.migrations:
        specs.append(("data_migration", f"Forward/backward migration {mig.split(':', 1)[1]}", "large fixture, timing, row checksums", [mig], {}))
        specs.append(("rollback", "Rollback restores schema and data", "downgrade then smoke", [mig], {}))
    for t in [t for t in tables if any(e.type == EdgeType.WRITES and e.dst == t for s in changeset.seeds for e in store.edges(snap.id, src=s))][:3]:
        specs.append(("data_integrity", f"Integrity of writes to {t}", "constraints, FK, uniqueness, transaction rollback on failure", [t], {}))
        specs.append(("transaction", f"Partial-failure atomicity around {t}", "inject failure mid-transaction; no partial rows", [t], {}))
    if tenant and tables:
        specs.append(("multi_tenant_data", "Tenant partitioning of impacted tables", "every query on impacted tables carries tenant filter", tables[:5], {}))
    plan("data", specs, "Data correctness for impacted tables and migrations.", ["data_migration", "rollback", "data_integrity", "transaction", "multi_tenant_data", "backup_restore"])
    # F release/patch
    specs = []
    if workflow == "patch":
        for v in changeset.target_versions or ["current"]:
            specs.append(("patch", f"Patch regression on release family {v}", "branch snapshot impact + baseline suites", changeset.seeds[:5], {}))
        specs.append(("backport", "Backport conflict and semantic drift check", "diff of patched symbols across families", changeset.seeds[:5], {}))
        specs.append(("cumulative_patch", "Cumulative patch ordering", "apply with prior patches of the family", [], {}))
    if changeset.dependency_changes:
        specs.append(("dependency_compatibility", "Dependency compatibility matrix", "supported runtime x dependency versions", [f"package:{d.name}" for d in changeset.dependency_changes], {}))
    if changeset.migrations:
        specs.append(("upgrade", "Upgrade path from previous release with data", "N-1 -> N with production-like data", changeset.migrations, {}))
    if impact.flags:
        specs.append(("dark_launch", "Dark launch behind flags", "enable for canary tenant first", impact.flags, {}))
    plan("release_upgrade_patch", specs, "Release safety: upgrade, rollback, patch and dark-launch checks.",
         ["patch", "backport", "cumulative_patch", "dependency_compatibility", "upgrade", "dark_launch", "rollback"])
    # G UX/compat
    specs = []
    ui = [i.node.id for i in impact.impacted if i.node.type == NodeType.COMPONENT or (i.node.path or "").endswith((".tsx", ".jsx"))]
    if ui or "ui" in changeset.change_kinds:
        specs.append(("visual_regression", "Visual regression of impacted screens", "Playwright screenshots vs baseline", ui[:10], {"tool": "playwright"}))
        specs.append(("accessibility", "Accessibility of impacted screens", "axe-core on impacted routes", ui[:10], {"tool": "playwright"}))
    if changeset.contract_changes:
        specs.append(("backward_compatibility", "Client compatibility with contract change", "old clients against new API", [c.endpoint_id for c in changeset.contract_changes], {}))
    plan("ux_compatibility", specs, "UI and compatibility checks for impacted screens and clients.",
         ["visual_regression", "accessibility", "backward_compatibility", "cross_browser", "responsive", "localization"])
    # H AI quality
    if ai_caps:
        plan("ai_agentic", [(c, f"{c.replace('_', ' ')} evaluation", "promptfoo/deepeval suite on impacted LLM calls", [], {"tool": "promptfoo"}) for c in ai_caps],
             "AI-quality evaluation of impacted LLM-backed features.", ai_caps)
    # I production
    specs = [("observability", f"Logs, metrics, traces for {ep.name}", "request id propagated; error metric increments; alert exists", [ep.id], {}) for ep in eps[:5]]
    specs += [("synthetic_monitoring", f"Read-only synthetic probe for {ep.name}", "benign GET against production after release; no writes", [ep.id], {"safety_class": "benign"})
              for ep in eps if ep.attrs.get("method") == "GET"][:5]
    specs.append(("canary", "Canary comparison on error rate and latency", "canary vs baseline for 30 minutes", [e.id for e in eps[:5]], {}))
    plan("production_operations", specs, "Production verification is benign and read-only in MVP/V1.",
         ["observability", "synthetic_monitoring", "canary", "production_verification", "alert_validation"])
    return plans
