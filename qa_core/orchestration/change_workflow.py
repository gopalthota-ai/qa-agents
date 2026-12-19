"""Change-driven and feature-driven planning workflows (plan Phase 2) as a LangGraph pipeline.

Deterministic nodes always run; LLM roles enrich when the profile, budget and gateway allow. Publishing is the only
side effect and happens only when the caller passes publish=True (the approval interrupt of the CLI/API).
"""
from __future__ import annotations

import itertools
import json
import re
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from agents import auditor as auditor_mod
from agents import roles, templates
from agents.base import AgentContext, digest
from intelligence.changes import ChangeExtractor
from intelligence.graph.model import NodeType
from intelligence.impact import ImpactResult, impact
from intelligence.retrieval import Retriever
from intelligence.service import IntelligenceService
from qa_core import requirements as req_mod
from qa_core.applicability import ApplicabilityEngine, derive_facts, load_applicability_policy
from qa_core.cohorts import CohortEngine, load_cohorts
from qa_core.kernel.evidence import EvidenceStore
from qa_core.policy_engine import evaluate, load_policies
from qa_core.profiles import ExecutionProfile, get_profile
from qa_core.registry import load_registry
from qa_core.regression import plan_regression
from qa_core.risk import assess_risk
from qa_core.schemas import Classification
from qa_core.schemas.planning import AuditVerdict, Budget, ChangeSet, QualityPackage, Requirement, TestCase

REQ_SENTENCE = re.compile(r"[^.\n]*\b(shall|must|should|needs? to|required|will|only|never|always|within \d|at least|at most)\b[^.\n]*[.\n]", re.IGNORECASE)


class _S(TypedDict, total=False):
    svc: IntelligenceService
    product_id: str
    workflow: str
    profile: ExecutionProfile
    gateway: Any
    snap: Any
    base_snap: Any
    changeset: ChangeSet
    diff_text: str
    impact: ImpactResult
    impact_hist: ImpactResult
    risk: Any
    cohorts: Any
    matrix: Any
    facts: Any
    ctx: AgentContext
    digest: str
    strategy: Any
    requirements: list[Requirement]
    cases: list[TestCase]
    plans: list
    regression: Any
    audit: AuditVerdict
    gates: list
    package: QualityPackage
    registry: Any
    ai_review: Any
    target_versions: list[str]
    requirement_review: dict
    completeness: Any
    business_model: Any
    traceability: list
    trace_findings: list[str]


def _n_impact(s: _S) -> dict:
    cs, svc, snap = s["changeset"], s["svc"], s["snap"]
    imp = impact(svc.store, snap.id, cs.seeds)
    hist = impact(svc.store, snap.id, cs.seeds, include_co_change=True)
    return {"impact": imp, "impact_hist": hist}


def _n_risk(s: _S) -> dict:
    return {"risk": assess_risk(s["svc"].store, s["snap"], s["changeset"], s["impact"])}


def _n_cohorts(s: _S) -> dict:
    path = s["svc"].workspace / "products" / s["product_id"] / "cohorts.yaml"
    eng = CohortEngine(load_cohorts(path))
    return {"cohorts": eng.analyze(s["changeset"], s["impact"])}


def _n_context(s: _S) -> dict:
    svc, snap, prof = s["svc"], s["snap"], s["profile"]
    product = svc.profile(s["product_id"])
    known = {n.id for n in svc.store.nodes(snap.id)}
    budget = Budget(profile=prof.name, token_budget=prof.token_budget, wallclock_budget_s=prof.wallclock_s)
    ctx = AgentContext(gateway=s.get("gateway"), profile=prof, product=product, store=svc.store, snap=snap, budget=budget, known_nodes=known,
                       workspace=s["product_id"])
    return {"ctx": ctx, "digest": digest(svc.store, snap, s["changeset"], s["impact"]), "registry": load_registry()}


def _n_applicability(s: _S) -> dict:
    svc, snap, cs = s["svc"], s["snap"], s["changeset"]
    product = s["ctx"].product
    declared = {}
    for c in product.corrections:
        if c.key in ("declared",) and isinstance(c.value, dict):
            declared.update(c.value)
    policy = load_applicability_policy()
    facts = derive_facts(svc.store, snap, cs, s["impact"], s["impact_hist"], s["cohorts"], s["risk"], declared, policy.high_risk_level)
    engine = ApplicabilityEngine(s["registry"], policy)
    ai_review = roles.change_impact(s["ctx"], s["digest"], s.get("diff_text", ""), [c.id for c in s["registry"].capabilities])
    escalations = [e.model_dump() for e in ai_review.escalations] if ai_review else []
    matrix = engine.evaluate(cs.id, facts, snap.scores, workflow=s["workflow"], ai_escalations=escalations, known_nodes=s["ctx"].known_nodes)
    return {"facts": facts, "matrix": matrix, "ai_review": ai_review}


def _n_strategy(s: _S) -> dict:
    tmpl = templates.strategy_template(s["changeset"], s["impact"], s["risk"], s["matrix"], s["cohorts"], s["snap"], s["workflow"])
    if s.get("ai_review"):
        tmpl.risks = list(dict.fromkeys([*tmpl.risks, *s["ai_review"].risk_hypotheses]))[:12]
    summary = "\n".join(f"{d.capability_id}: {d.classification.value} ({d.source.value})" for d in s["matrix"].decisions
                        if d.classification in (Classification.MANDATORY, Classification.RECOMMENDED))
    return {"strategy": roles.quality_architect(s["ctx"], s["digest"], tmpl, summary)}


def _n_functional(s: _S) -> dict:
    cases = templates.functional_cases_template(s["svc"].store, s["snap"], s["changeset"], s["impact"], s["matrix"], s["cohorts"])
    reqs = s.get("requirements", [])
    if reqs:
        # requirement-driven: keep generic endpoint cases only for code the requirements map to, then design cases per requirement
        scope = {n for r in reqs for n in r.mapped_nodes}
        cases = [c for c in cases if set(c.trace.node_ids) & scope]
        for i, c in enumerate(cases, 1):
            c.id = f"TC-{i:03d}"
        for r in reqs:
            cases += req_mod.design_cases(r, len(cases) + 1)
        if s.get("completeness") is not None:
            from qa_core.completeness import derived_cases
            cases += derived_cases(s["completeness"], reqs, len(cases) + 1)
        if s.get("business_model") is not None:
            from qa_core.business_model import model_cases
            cases += model_cases(s["business_model"], reqs, len(cases) + 1)
    cases += roles.functional_quality(s["ctx"], s["digest"], cases, reqs, len(cases))
    # generic cases inherit a requirement only when they share its code AND are about the same thing (semantic check)
    for c in cases:
        if not c.trace.requirement_ids and c.trace.node_ids:
            c.trace.requirement_ids = [r.id for r in reqs if set(r.mapped_nodes) & set(c.trace.node_ids)
                                       and req_mod.relevance(r.text, f"{c.title} {c.capability_id}")[0] == "RELEVANT"]
    return {"cases": cases}


def _n_trace(s: _S) -> dict:
    reqs = s.get("requirements", [])
    if not reqs:
        return {"traceability": [], "trace_findings": []}
    reg = s["regression"]
    tests = [d.test_id for d in reg.decisions if d.decision.value in ("RUN", "REVIEW", "UPDATE", "EXPAND") and not d.test_id.startswith("proposed:")]
    rejects = roles.trace_review(s["ctx"], reqs, s["cases"], tests)
    _docs, idf = req_mod._concept_index(s["svc"].store, s["snap"])
    traces, findings = req_mod.trace(reqs, s["cases"], tests, rejects, idf)
    return {"traceability": traces, "trace_findings": findings}


def _n_plans(s: _S) -> dict:
    prof = s["profile"]
    min_cls = Classification.MANDATORY if prof.name == "quick" else (Classification.CONDITIONAL if prof.name in ("deep", "audit") else Classification.RECOMMENDED)
    domain_of = {c.id: c.domain.value for c in s["registry"].capabilities}
    plans = templates.domain_plans_template(s["svc"].store, s["snap"], s["changeset"], s["impact"], s["matrix"], s["cohorts"], s["workflow"], min_cls, domain_of)
    if prof.allows("T3"):
        for p in plans:
            if p.domain in ("performance", "chaos_resilience", "security_privacy", "release_upgrade_patch"):
                roles.enrich_domain_plan(s["ctx"], s["digest"], p)
    # every MANDATORY capability gets at least one traced item (coverage backlog), so nothing mandatory is silent
    covered = {c.capability_id for c in s["cases"]} | {it.capability_id for p in plans for it in p.items}
    by_id = {c.id: c for c in s["registry"].capabilities}
    targets = [e.node.id for e in s["impact"].endpoints][:5] or s["changeset"].seeds[:5]
    for d in s["matrix"].decisions:
        if d.classification != Classification.MANDATORY or d.capability_id in covered or d.capability_id in ("regression", "unit", "smoke", "sanity"):
            continue
        cap = by_id[d.capability_id]
        dom = templates.DOMAIN_NAMES[cap.domain.value[0]]
        plan = next((p for p in plans if p.domain == dom), None)
        if plan is None:
            plan = templates.DomainPlan(domain=dom, summary=f"Mandatory {dom.replace('_', ' ')} capabilities without a specific template yet.", generated_by="template")
            plans.append(plan)
        plan.capability_ids = sorted(set(plan.capability_ids) | {cap.id})
        plan.items.append(templates.PlanItem(id=f"{dom[:3].upper()}-B{len(plan.items) + 1:02d}", capability_id=cap.id, title=f"{cap.name} for the impacted surface",
                                             detail=f"{cap.description} Evidence: {d.risk_justification[:120]}", targets=targets, prerequisites=["define concrete checks before execution"]))
        plan.trace.node_ids = sorted(set(plan.trace.node_ids) | set(targets))
    return {"plans": plans}


def _n_regression(s: _S) -> dict:
    # per-product selection tuning (set by the continuous workflow when sampled/full runs show selection misses)
    tuning = (s["svc"].product_config(s["product_id"]).get("regression") or {}) if s.get("product_id") else {}
    plan = plan_regression(s["svc"].store, s["snap"], s.get("base_snap"), s["changeset"], s["impact"], s["ctx"].product, s["cohorts"],
                           sample_rate=float(tuning.get("sample_rate", 0.05)))
    return {"regression": plan}


def _n_audit(s: _S) -> dict:
    v = auditor_mod.audit(s["ctx"], s["matrix"], s["strategy"], s["cases"], s["plans"], s.get("requirements", []), s["risk"], s["digest"])
    from qa_core.schemas.planning import AuditFinding

    for t in s.get("traceability", []):
        if t.status == "NOT_COVERED":
            v.findings.append(AuditFinding(severity="major", artifact="traceability", message=f"requirement {t.requirement_id} has no relevant test ({t.note})"))
        elif t.status == "PARTIAL":
            v.findings.append(AuditFinding(severity="minor", artifact="traceability", message=f"requirement {t.requirement_id} is only weakly covered"))
    for f in s.get("trace_findings", [])[:30]:
        v.findings.append(AuditFinding(severity="minor", artifact="traceability", message=f))
    v.findings = [f for f in v.findings if not (f.artifact == "requirements" and "has no test case" in f.message and s.get("traceability"))]
    if v.verdict == "PASS" and any(f.severity in ("major", "blocker") for f in v.findings):
        v.verdict = "REVISE"
        v.reason = "deterministic checks and semantic traceability"
    return {"audit": v}


def _n_gates(s: _S) -> dict:
    ps = load_policies()
    store = EvidenceStore(s["svc"].workspace / "evidence")
    gates = evaluate(ps, matrix=s["matrix"], results=[], store=store, trusted_keys={}, candidate_build=None)
    return {"gates": gates}


def _n_package(s: _S) -> dict:
    cs, imp = s["changeset"], s["impact"]
    cov: dict[str, Any] = {"by_capability": {}, "by_requirement": {}, "by_endpoint": {}}
    for c in s["cases"]:
        cov["by_capability"].setdefault(c.capability_id, []).append(c.id)
        for r in c.trace.requirement_ids:
            cov["by_requirement"].setdefault(r, []).append(c.id)
        for n in c.trace.node_ids:
            if n.startswith("endpoint:"):
                cov["by_endpoint"].setdefault(n, []).append(c.id)
    for r in s.get("requirements", []):
        cov["by_requirement"].setdefault(r.id, [])
    for e in imp.endpoints:
        cov["by_endpoint"].setdefault(e.node.id, [])
    prd = None
    if s.get("requirements"):
        from qa_core import prd_strategy
        existing = [d.test_id for d in s["regression"].decisions if d.decision.value in ("RUN", "REVIEW", "UPDATE", "EXPAND") and not d.test_id.startswith("proposed:")]
        prd = prd_strategy.build(cs.title, s["requirements"], s["cases"], s.get("traceability", []), list((s.get("requirement_review") or {}).get("questions", [])),
                                 s["matrix"].decisions, existing, no_code=s["svc"].is_requirements_only(s["product_id"]),
                                 slos=s["svc"].product_config(s["product_id"]).get("slos"), completeness=s.get("completeness"))
    pkg = QualityPackage(product_id=s["product_id"], workflow=s["workflow"], profile=s["profile"].name, changeset=cs,
                         impact_summary={"endpoints": [e.node.id for e in imp.endpoints], "tests": [t.node.id for t in imp.tests], "tables": [t.node.id for t in imp.tables],
                                         "boundaries": imp.boundaries, "flags": imp.flags, "symbols": len([i for i in imp.impacted if i.node.type == NodeType.SYMBOL]),
                                         "truncated": imp.truncated, "ranked_by_ai": s["ai_review"].ranked_nodes if s.get("ai_review") else [],
                                         "impacted": sorted(imp.ids() | set(cs.seeds) | {s.node_id for s in cs.symbols if s.kind == "deleted"}
                                                            | {f"package:{d.name}" for d in cs.dependency_changes})[:2000]},
                         risk=s["risk"], cohorts=s["cohorts"], applicability=s["matrix"], strategy=s["strategy"], requirements=s.get("requirements", []),
                         requirement_review=s.get("requirement_review", {}), traceability=s.get("traceability", []), prd_strategy=prd,
                         test_cases=s["cases"], coverage_matrix=cov, domain_plans=s["plans"], regression=s["regression"], gate_preview=s["gates"], audit=s["audit"],
                         blind_spots=[json.loads(b.model_dump_json()) for b in s["snap"].blind_spots],
                         assumptions=[*s["cohorts"].assumptions, *s["strategy"].assumptions, *[f"skipped: {x}" for x in s["ctx"].budget.skipped]],
                         budget=s["ctx"].budget, confidence=json.loads(s["snap"].scores.model_dump_json()))
    return {"package": pkg}


def build_graph():
    g = StateGraph(_S)
    for name, fn in (("impact", _n_impact), ("risk", _n_risk), ("cohorts", _n_cohorts), ("context", _n_context), ("applicability", _n_applicability),
                     ("strategy", _n_strategy), ("functional", _n_functional), ("plans", _n_plans), ("regression", _n_regression), ("trace", _n_trace), ("audit", _n_audit),
                     ("gates", _n_gates), ("package", _n_package)):
        g.add_node(name, fn)
    order = ["impact", "risk", "cohorts", "context", "applicability", "strategy", "functional", "plans", "regression", "trace", "audit", "gates", "package"]
    g.set_entry_point(order[0])
    for a, b in itertools.pairwise(order):
        g.add_edge(a, b)
    g.add_edge(order[-1], END)
    return g.compile()


def run_change_workflow(svc: IntelligenceService, product_id: str, base_ref: str, head_ref: str | None = None, profile: str = "standard",
                        gateway=None, title: str = "", description: str = "", workflow: str = "change", target_versions: list[str] | None = None,
                        diff_text: str | None = None) -> QualityPackage:
    svc.require_code(product_id, "Analysing a code change")
    root = svc.repo_root(product_id)
    ex = ChangeExtractor(svc.store, root, product_id)
    cs = ex.from_range(base_ref, head_ref, title=title, description=description)
    if target_versions:
        cs.target_versions = target_versions
    if workflow == "patch":
        cs.change_kinds = sorted(set(cs.change_kinds) | {"patch"} | ({"backport"} if len(target_versions or []) > 1 else set()))
    snap = svc.store.snapshot(cs.head_snapshot_id)
    base = svc.store.snapshot(cs.base_snapshot_id) if cs.base_snapshot_id else None
    if diff_text is None:
        import subprocess

        diff_text = subprocess.run(["git", "-C", str(root), "diff", "--no-color", f"{base_ref}..{head_ref}" if head_ref else base_ref],
                                   capture_output=True, text=True, timeout=120, check=False).stdout
    state = build_graph().invoke({"svc": svc, "product_id": product_id, "workflow": workflow, "profile": get_profile(profile), "gateway": gateway,
                                  "snap": snap, "base_snap": base, "changeset": cs, "diff_text": diff_text, "requirements": []})
    return state["package"]


def extract_requirements_heuristic(text: str, source: str) -> list[Requirement]:
    reqs: list[Requirement] = []
    seen: set[str] = set()
    for m in REQ_SENTENCE.finditer(text):
        sent = " ".join(m.group(0).split()).strip(" .\n")
        if len(sent) < 25 or sent.lower() in seen or sent.startswith(("#", "|")):
            continue
        seen.add(sent.lower())
        kind = "non_functional" if re.search(r"(latency|p9\d|throughput|within \d|per second|availability|uptime|rps|ms\b|seconds?)", sent, re.IGNORECASE) else "functional"
        amb = []
        if re.search(r"\b(fast|quickly|soon|appropriate|reasonable|etc|some|many|various|as needed)\b", sent, re.IGNORECASE):
            amb.append("vague quantifier")
        if kind == "non_functional" and not re.search(r"\d", sent):
            amb.append("no numeric target")
        reqs.append(Requirement(id=f"R-{len(reqs) + 1:02d}", text=sent[:300], source=source, kind=kind, ambiguities=amb, testable=not amb or kind == "functional"))
        if len(reqs) >= 40:
            break
    return reqs


def read_document(path: Path) -> str:
    """Markdown, text, PDF or Word (.docx): see qa_core/doc_text.py."""
    from qa_core.doc_text import read_document as _read
    return _read(path)


def run_feature_workflow(svc: IntelligenceService, product_id: str, doc: Path, profile: str = "standard", gateway=None, title: str | None = None) -> QualityPackage:
    text = read_document(doc)
    snap = svc.latest(product_id)
    prof = get_profile(profile)
    product = svc.profile(product_id)
    budget = Budget(profile=prof.name, token_budget=prof.token_budget, wallclock_budget_s=prof.wallclock_s)
    ctx = AgentContext(gateway=gateway, profile=prof, product=product, store=svc.store, snap=snap, budget=budget,
                       known_nodes={n.id for n in svc.store.nodes(snap.id)}, workspace=product_id)
    reqs = req_mod.extract(text, str(doc))
    out = roles.requirement_quality(ctx, text, str(doc))
    if not reqs and out and out.requirements:   # unstructured prose: the model's extraction is the starting point
        reqs = [Requirement(id=r.id if r.id.startswith("R-") else f"R-{i:02d}", text=r.text, source=str(doc), kind=r.kind, acceptance=r.acceptance,
                            ambiguities=r.ambiguities, testable=r.testable) for i, r in enumerate(out.requirements, 1)]
    elif out and out.requirements:               # structured document: the model may enrich, never re-split
        for r in reqs:
            best = max(out.requirements, key=lambda m: len(req_mod.concepts(m.text) & req_mod.concepts(r.text)), default=None)
            if best and len(req_mod.concepts(best.text) & req_mod.concepts(r.text)) >= 3:
                r.acceptance = list(dict.fromkeys([*r.acceptance, *best.acceptance]))
                r.ambiguities = list(dict.fromkeys([*r.ambiguities, *best.ambiguities]))
    if not reqs:
        reqs = [Requirement(id="R-01", text=(title or doc.stem)[:200], source=str(doc), ambiguities=["document yields no testable statements"], testable=False)]
    retr = Retriever(svc.store, snap.id)
    for r in reqs:
        r.mapped_nodes = req_mod.map_to_code(r, svc.store, snap, retr)
        req_mod.review(r, text)
    review = {"questions": [*req_mod.document_questions(reqs, text), *((out.gaps if out else []) or [])][:20]}
    seeds: set[str] = {n for r in reqs for n in r.mapped_nodes if not n.startswith("test:")}
    kinds = set()
    low = text.lower()
    for word, kind in (("sso", "auth"), ("login", "auth"), ("authenticat", "auth"), ("tenant", "tenant_boundary"), ("pii", "sensitive_data"), ("gdpr", "sensitive_data"),
                       ("migration", "schema"), ("flag", "feature_flag"), ("cache", "cache"), ("queue", "background_job"), ("webhook", "background_job"), ("ui", "ui"), ("screen", "ui")):
        if word in low:
            kinds.add(kind)
    tag_kinds = {"authorization": "auth", "authentication": "auth", "tenant_isolation": "tenant_boundary", "compatibility": "api_contract", "schedule": "background_job"}
    kinds |= {tag_kinds[t] for r in reqs for t in r.tags if t in tag_kinds}
    cs = ChangeExtractor(svc.store, svc.repo_root(product_id), product_id).from_nodes(sorted(seeds), snap, source="feature", title=title or doc.stem,
                                                                                      description=text[:2000], kinds=sorted(kinds | {"code"}))
    # what the PRD forgot: derived requirements (tested as part of the requirement), questions, obligations and recommendations
    from qa_core.completeness import review_completeness
    completeness = review_completeness(reqs, text)
    from qa_core.business_model import build_model, model_questions
    business = build_model(reqs)
    completeness.items += model_questions(business)
    state = build_graph().invoke({"svc": svc, "product_id": product_id, "workflow": "feature", "profile": prof, "gateway": gateway, "snap": snap,
                                  "base_snap": None, "changeset": cs, "diff_text": "", "requirements": reqs,
                                  "requirement_review": review, "completeness": completeness,
                                  "business_model": business})
    pkg: QualityPackage = state["package"]
    pkg.completeness = completeness
    pkg.business_model = business
    pkg.budget.tokens_used += budget.tokens_used
    pkg.budget.calls += budget.calls
    return pkg
