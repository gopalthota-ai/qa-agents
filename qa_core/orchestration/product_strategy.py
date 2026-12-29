"""Product-wide test strategy: which kinds of testing this product needs, in priority order, and why.

The same Applicability Engine that judges a change judges the whole product: every endpoint, component and non-test symbol is
in scope, and no change risk is supplied, so nothing is escalated by the high-risk fallback, only by evidence. The Quality
Architect role (when a model is reachable) turns the decisions into a short strategy; without a model a deterministic summary
is written. Output is stored per snapshot under products/<id>/strategy/.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Literal

from pydantic import Field

from agents import roles
from agents.base import AgentContext
from intelligence.changes import ChangeExtractor
from intelligence.graph.model import EdgeType, NodeType
from intelligence.impact import impact
from intelligence.service import IntelligenceService
from qa_core.applicability import ApplicabilityEngine, derive_facts, load_applicability_policy
from qa_core.applicability.engine import LLM_PKGS
from qa_core.cohorts import CohortEngine, load_cohorts
from qa_core.profiles import get_profile
from qa_core.registry import load_registry
from qa_core.schemas import Classification
from qa_core.schemas.common import QAModel, now
from qa_core.schemas.planning import Budget

Priority = Literal["must", "should", "when_relevant", "unknown", "not_needed"]
PRIORITY: dict[Classification, Priority] = {
    Classification.MANDATORY: "must", Classification.RECOMMENDED: "should", Classification.CONDITIONAL: "when_relevant",
    Classification.UNKNOWN: "unknown", Classification.NOT_APPLICABLE: "not_needed",
}
MAX_SEEDS = 5000
MAX_FOCUS = 10
MODEL_QUALITY_CAPS = ("model_regression", "rag_evaluation", "non_determinism", "ai_fairness", "ai_latency", "token_cost", "model_failover")


class StrategyArea(QAModel):
    capability_id: str
    name: str
    domain: str
    priority: Priority
    why: str
    evidence: list[str] = Field(default_factory=list)


class FocusItem(QAModel):
    title: str
    why: str
    capability_ids: list[str] = Field(default_factory=list)


class ProductStrategy(QAModel):
    product_id: str
    snapshot_id: str
    sha: str
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    generated_by: Literal["rules", "rules+llm"] = "rules"
    summary: str
    focus: list[FocusItem] = Field(default_factory=list)
    facts: dict = Field(default_factory=dict)
    areas: list[StrategyArea] = Field(default_factory=list)


TOUCHES = {"endpoint": "API endpoints", "symbol": "code", "component": "UI components", "dependency": "outside services", "boundary": "login and access control",
           "table": "database tables", "flag": "feature flags", "migration": "database migrations", "contract": "API contracts"}
_SIGNAL = re.compile(r"^[^:]+: positive signal\(s\) in change region \(([^)]*)\)")


def plain_reason(text: str) -> str:
    """Engine justifications are written for engineers; say the same thing for a product team."""
    m = _SIGNAL.match(text or "")
    if m:
        parts = [w.strip() for w in m.group(1).split(",")]
        things = [TOUCHES.get(w, w) for w in parts if w not in ("change_kind", "change")]
        return f"the product has {' and '.join(things)}" if things else "applies to every product with code"
    return (text or "").replace("pinned MANDATORY by organization policy", "always required by your policy") \
        .replace("general capability; applies to any code change (no graph signal needed)", "applies to any product")


# what the product depends on, named by role (generic: well-known packages only; unknown ones are listed as packages)
KNOWN_PACKAGES = {
    "openai": "AI model calls", "anthropic": "AI model calls", "langchain": "AI model calls", "litellm": "AI model calls",
    "stripe": "payments", "razorpay": "payments", "braintree": "payments", "paypalrestsdk": "payments",
    "@supabase/supabase-js": "login (Supabase)", "supabase": "login (Supabase)", "jwt": "login tokens", "authlib": "login", "next-auth": "login",
    "apscheduler": "scheduled jobs", "celery": "background jobs", "rq": "background jobs", "dramatiq": "background jobs", "bullmq": "background jobs",
    "httpx": "outbound HTTP calls", "requests": "outbound HTTP calls", "aiohttp": "outbound HTTP calls", "axios": "outbound HTTP calls",
    "redis": "cache", "boto3": "cloud storage/services", "sqlalchemy": "SQL database", "prisma": "SQL database", "pymongo": "document database",
}


def _facts(svc: IntelligenceService, snap, product) -> dict:
    store = svc.store
    tests = store.nodes(snap.id, type=NodeType.TEST)
    endpoints = store.nodes(snap.id, type=NodeType.ENDPOINT)
    http_covered = {e.dst for e in store.edges(snap.id, type=EdgeType.COVERS) if e.dst.startswith("endpoint:")}
    deps = store.nodes(snap.id, type=NodeType.DEPENDENCY)
    pkgs = sorted({n.name for n in store.nodes(snap.id, type=NodeType.PACKAGE)})
    uses: dict[str, list[str]] = {}
    for name in pkgs:
        if (role := KNOWN_PACKAGES.get(name.lower())):
            uses.setdefault(role, []).append(name)
    return {
        "frameworks": product.frameworks if product else [],
        "tenancy": product.tenancy if product else "unknown",
        "endpoints": len(endpoints),
        "endpoints_with_api_tests": len({e.id for e in endpoints} & http_covered),
        "tests": len(tests),
        "tests_by_framework": dict(Counter(t.attrs.get("framework", "pytest" if (t.path or "").endswith(".py") else "other") for t in tests)),
        "tables": len(store.nodes(snap.id, type=NodeType.TABLE)),
        "migrations": len(store.nodes(snap.id, type=NodeType.MIGRATION)),
        "ui_components": len(store.nodes(snap.id, type=NodeType.COMPONENT)),
        "uses": {k: sorted(v) for k, v in sorted(uses.items())},
        "outbound_call_sites": len(deps),
        "feature_flags": len(store.nodes(snap.id, type=NodeType.FLAG)),
    }


def _facts_text(f: dict) -> str:
    return "\n".join(f"- {k}: {json.dumps(v)}" for k, v in f.items())


def _rules_summary(f: dict, areas: list[StrategyArea]) -> tuple[str, list[FocusItem]]:
    must = {a.capability_id for a in areas if a.priority == "must"}
    gap = f["endpoints"] - f["endpoints_with_api_tests"]
    uses = f.get("uses", {})
    frontend_tests = sum(v for k, v in f["tests_by_framework"].items() if k != "pytest")
    text = (f"{f['endpoints']} API endpoints, {f['tests']} automated tests, {f['ui_components']} UI components"
            + (f", {f['migrations']} database migrations" if f["migrations"] else "")
            + (f"; uses {', '.join(f'{k} ({', '.join(v)})' for k, v in uses.items())}" if uses else "") + ". "
            + (f"{gap} of the endpoints have no test that calls the API. " if gap else "")
            + f"{len(must)} kinds of testing are required by the rules; the priorities below put the biggest gaps first.")
    focus: list[FocusItem] = []

    def add(title: str, why: str, caps: list[str]) -> None:
        caps = [c for c in caps if c in must]
        if caps:
            focus.append(FocusItem(title=title, why=why, capability_ids=caps))

    if gap:
        add("API tests for every endpoint", f"{gap} of {f['endpoints']} endpoints have no test that calls them.", ["api", "contract", "negative"])
    add("Login and access control", "Endpoints sit behind login and roles; check every role against every endpoint.",
        ["authentication", "authorization", "api_security"])
    if "payments" in uses:
        add("Payments", f"The product takes payments ({', '.join(uses['payments'])}); test checkout, webhooks and plan limits.",
            ["integration", "idempotency", "data_integrity", "transaction"])
    if "AI model calls" in uses:
        focus.append(FocusItem(title="AI output quality", why="The product calls AI models; check safety, tone and made-up content.",
                               capability_ids=[c for c in ("hallucination", "groundedness", "guardrails", "prompt_injection") if any(a.capability_id == c and a.priority != "not_needed" for a in areas)]))
        focus.append(FocusItem(title="Model quality", why="Score the model on a labelled evaluation set and re-score on every model, prompt or setting "
                                                         "change; check consistency, bias, latency, cost and fallback when the model is down.",
                               capability_ids=[c for c in MODEL_QUALITY_CAPS if any(a.capability_id == c and a.priority != "not_needed" for a in areas)]))
    if {"outbound HTTP calls", "scheduled jobs", "background jobs"} & set(uses):
        add("Outside services and background jobs", "Calls to outside services and scheduled jobs must survive timeouts, errors and retries.",
            ["dependency_failure", "retry_timeout", "idempotency"])
    if f["migrations"]:
        add("Database migrations", f"{f['migrations']} migrations: test upgrading an existing database.", ["data_migration", "data_integrity"])
    if f["ui_components"] and not frontend_tests:
        add("End-to-end user journeys", f"{f['ui_components']} UI components and no frontend tests.", ["e2e", "accessibility"])
    add("Security scans", "Run secret, dependency and code scans on every change.", ["sast", "secrets_scanning", "dast"])
    return text, [x for x in focus if x.capability_ids][:MAX_FOCUS]


def build_product_strategy(svc: IntelligenceService, product_id: str, gateway=None) -> ProductStrategy:
    snap = svc.latest(product_id)
    store = svc.store
    product = svc.profile(product_id)
    seeds = [n.id for t in (NodeType.ENDPOINT, NodeType.COMPONENT) for n in store.nodes(snap.id, type=t)]
    seeds += [n.id for n in store.nodes(snap.id, type=NodeType.SYMBOL) if not (n.attrs.get("test_file") or "/tests/" in f"/{n.path or ''}"
                                                                               or (n.path or "").split("/")[-1].startswith("test_"))]
    seeds = seeds[:MAX_SEEDS]
    cs = ChangeExtractor(store, svc.repo_root(product_id), product_id).from_nodes(seeds, snap, source="product", title=f"{product_id}: whole product",
                                                                                kinds=["code"])
    imp = impact(store, snap.id, cs.seeds)
    cohorts = CohortEngine(load_cohorts(svc.workspace / "products" / product_id / "cohorts.yaml")).analyze(cs, imp)
    declared: dict = {}
    for c in (product.corrections if product else []):
        if c.key == "declared" and isinstance(c.value, dict):
            declared.update(c.value)
    # product-level facts the per-change graph region cannot show: what the product's own packages do
    pkg_names = {n.name.lower() for n in store.nodes(snap.id, type=NodeType.PACKAGE)}
    roles_used = {KNOWN_PACKAGES[n] for n in pkg_names if n in KNOWN_PACKAGES}
    if "AI model calls" in roles_used or pkg_names & LLM_PKGS:
        declared.setdefault("LLMCall", sorted(f"package:{n}" for n in pkg_names & (LLM_PKGS | {k for k, v in KNOWN_PACKAGES.items() if v == "AI model calls"})))
    if {"scheduled jobs", "background jobs"} & roles_used:
        declared.setdefault("Job", sorted(f"package:{n}" for n in pkg_names if KNOWN_PACKAGES.get(n) in ("scheduled jobs", "background jobs")))
    policy = load_applicability_policy()
    facts = derive_facts(store, snap, cs, imp, imp, cohorts, None, declared, policy.high_risk_level)   # no change risk: evidence only
    registry = load_registry()
    matrix = ApplicabilityEngine(registry, policy).evaluate(cs.id, facts, snap.scores, workflow="product")
    caps = {c.id: c for c in registry.capabilities}
    areas = []
    for d in matrix.decisions:
        cap = caps.get(d.capability_id)
        priority, why = PRIORITY[d.classification], plain_reason(d.risk_justification or "")
        if product and product.tenancy == "single-tenant" and d.capability_id in ("tenant_isolation", "multi_tenant_data") and priority == "must":
            priority, why = "when_relevant", "single-tenant product: only if customers ever share one deployment"
        areas.append(StrategyArea(capability_id=d.capability_id, name=cap.name if cap else d.capability_id, domain=cap.domain.value if cap else "",
                                  priority=priority, why=why, evidence=(d.affected_components or d.evidence.node_ids)[:5]))
    order = list(PRIORITY.values())
    areas.sort(key=lambda a: (order.index(a.priority), a.domain, a.capability_id))
    f = _facts(svc, snap, product)
    summary, focus = _rules_summary(f, areas)
    generated_by: Literal["rules", "rules+llm"] = "rules"
    prof = get_profile("standard")
    ctx = AgentContext(gateway=gateway, profile=prof, product=product, store=store, snap=snap,
                       budget=Budget(profile=prof.name, token_budget=prof.token_budget, wallclock_budget_s=prof.wallclock_s),
                       known_nodes={n.id for n in store.nodes(snap.id)}, workspace=product_id)
    decisions_text = "\n".join(f"- {a.capability_id} ({a.name}): {a.priority}: {a.why[:140]}" for a in areas if a.priority in ("must", "should"))
    draft_text = "\n".join(f"{i}. {x.title}: {x.why} ({', '.join(x.capability_ids)})" for i, x in enumerate(focus, 1))
    out = roles.product_strategy(ctx, _facts_text(f), decisions_text, [a.capability_id for a in areas if a.priority != "not_needed"], draft_text)
    if out and out.summary:
        summary = out.summary
        focus = merge_focus(focus, out.focus)
        generated_by = "rules+llm"
    return ProductStrategy(product_id=product_id, snapshot_id=snap.id, sha=snap.sha, generated_by=generated_by, summary=summary, focus=focus,
                           facts=f, areas=areas)


def _key(title: str) -> str:
    return re.sub(r"[^a-z]+", " ", title.lower()).strip()


def merge_focus(rules: list[FocusItem], model: list) -> list[FocusItem]:
    """The rules decide which priorities exist and their order (they are ranked by real gaps); the model may only explain them
    better and append up to two more. A model item matches a rule item by title words."""
    out: list[FocusItem] = []
    used: set[int] = set()
    for r in rules:
        rk = set(_key(r.title).split())
        best = None
        for i, m in enumerate(model):
            mk = set(_key(m.title).split())
            if i not in used and rk and len(rk & mk) / len(rk) >= 0.5:
                best = i
                break
        if best is None:
            out.append(r)
            continue
        used.add(best)
        m = model[best]
        out.append(FocusItem(title=r.title, why=(m.why or r.why)[:400], capability_ids=list(dict.fromkeys([*r.capability_ids, *m.capability_ids]))[:10]))
    extras = [m for i, m in enumerate(model) if i not in used and m.capability_ids][:2]
    out += [FocusItem(title=m.title[:120], why=m.why[:400], capability_ids=m.capability_ids[:10]) for m in extras]
    return out


def strategy_dir(svc: IntelligenceService, product_id: str):
    return svc.workspace / "products" / product_id / "strategy"


def save_strategy(svc: IntelligenceService, st: ProductStrategy):
    d = strategy_dir(svc, st.product_id)
    d.mkdir(parents=True, exist_ok=True)
    body = st.model_dump_json(indent=1)
    (d / f"{st.snapshot_id}.json").write_text(body)
    (d / "latest.json").write_text(body)
    return d / "latest.json"


def load_strategy(svc: IntelligenceService, product_id: str) -> ProductStrategy | None:
    p = strategy_dir(svc, product_id) / "latest.json"
    return ProductStrategy.model_validate_json(p.read_text()) if p.exists() else None


def render_strategy_markdown(st: ProductStrategy) -> str:
    labels = {"must": "Must have", "should": "Should have", "when_relevant": "When relevant", "unknown": "Can't tell yet", "not_needed": "Not needed"}
    out = [f"# Test strategy: {st.product_id}", "", f"Code `{st.sha[:10]}` · generated {st.generated_at[:16]} by {st.generated_by}", "", st.summary, "",
           "## Priorities", ""]
    out += [f"{i}. **{f.title}**: {f.why} ({', '.join(f.capability_ids)})" for i, f in enumerate(st.focus, 1)]
    for key, label in labels.items():
        rows = [a for a in st.areas if a.priority == key]
        if rows and key != "not_needed":
            out += ["", f"## {label} ({len(rows)})", "", "| kind of testing | why |", "|---|---|", *[f"| {a.name} | {a.why[:160]} |" for a in rows]]
    out += ["", f"Not needed: {sum(1 for a in st.areas if a.priority == 'not_needed')} kinds of testing (no evidence they apply)."]
    return "\n".join(out) + "\n"
