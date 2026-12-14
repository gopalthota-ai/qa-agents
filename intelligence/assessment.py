"""Product assessment workflow (plan Phase 1): profile, coverage gaps, risk heat map, blind spots.

Deterministic LangGraph pipeline; no LLM call is required. The report is Markdown plus a JSON model so later
phases (and the web UI) can render it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from pydantic import Field

from qa_core.schemas.common import QAModel, now

from .graph.model import EdgeType, NodeType, Snapshot
from .graph.store import GraphStore
from .impact import fan_in
from .profile import ProductProfile, refresh_profile


class CoverageGap(QAModel):
    node_id: str
    kind: str                 # endpoint | symbol
    reason: str
    fan_in: int = 0
    tenant_scoped: bool = False
    risk: float = 0.0


class RiskItem(QAModel):
    node_id: str
    path: str | None = None
    risk: float
    factors: dict[str, float] = Field(default_factory=dict)
    covered_by_tests: int = 0


class ProductAssessment(QAModel):
    product_id: str
    snapshot_id: str
    sha: str
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    profile: ProductProfile
    scores: dict[str, Any]
    coverage_gaps: list[CoverageGap]
    risk_heat_map: list[RiskItem]
    blind_spots: list[dict[str, Any]]
    untested_endpoints: int
    endpoints: int
    recommendations: list[str]


class _State(TypedDict, total=False):
    store: GraphStore
    snapshot: Snapshot
    repo_root: Path
    workspace: Path
    profile: ProductProfile
    gaps: list[CoverageGap]
    risks: list[RiskItem]
    recs: list[str]
    assessment: ProductAssessment


def _n_profile(state: _State) -> dict:
    return {"profile": refresh_profile(state["workspace"], state["store"], state["snapshot"], state["repo_root"])}


def _covering_tests(store: GraphStore, snapshot_id: str) -> dict[str, int]:
    """node id -> number of tests reaching it (static COVERS + CALLS reachability from tests, depth 4)."""
    out_adj, _ = store.adjacency(snapshot_id, {EdgeType.COVERS, EdgeType.CALLS, EdgeType.ROUTES_TO, EdgeType.CONSUMES})
    counts: dict[str, int] = {}
    for t in store.nodes(snapshot_id, type=NodeType.TEST):
        seen: set[str] = set()
        frontier = [(t.id, 0)]
        while frontier:
            x, d = frontier.pop()
            if x in seen or d > 4:
                continue
            seen.add(x)
            frontier.extend((e.dst, d + 1) for e in out_adj.get(x, []))
        for x in seen - {t.id}:
            counts[x] = counts.get(x, 0) + 1
    return counts


def _n_gaps(state: _State) -> dict:
    store, snap = state["store"], state["snapshot"]
    covered = _covering_tests(store, snap.id)
    fi = fan_in(store, snap.id)
    gaps: list[CoverageGap] = []
    for ep in store.nodes(snap.id, type=NodeType.ENDPOINT):
        if covered.get(ep.id, 0) == 0:
            scoped = bool(ep.attrs.get("tenant_scoped"))
            gaps.append(CoverageGap(node_id=ep.id, kind="endpoint", reason="no test reaches this endpoint", fan_in=fi.get(ep.id, 0),
                                    tenant_scoped=scoped, risk=0.7 + (0.2 if scoped else 0) + (0.1 if ep.attrs.get("method") != "GET" else 0)))
    for s in store.nodes(snap.id, type=NodeType.SYMBOL):
        if s.attrs.get("kind") not in ("function", "method") or s.attrs.get("is_fixture") or (s.path or "").startswith("tests"):
            continue
        if covered.get(s.id, 0) == 0 and (fi.get(s.id, 0) >= 1 or s.attrs.get("tenant_scoped")):
            gaps.append(CoverageGap(node_id=s.id, kind="symbol", reason="called in product code but reached by no test", fan_in=fi.get(s.id, 0),
                                    tenant_scoped=bool(s.attrs.get("tenant_scoped")),
                                    risk=min(1.0, 0.3 + 0.1 * fi.get(s.id, 0) + (0.3 if s.attrs.get("tenant_scoped") else 0))))
    gaps.sort(key=lambda g: -g.risk)
    return {"gaps": gaps}


def _n_risk(state: _State) -> dict:
    store, snap = state["store"], state["snapshot"]
    covered = _covering_tests(store, snap.id)
    fi = fan_in(store, snap.id)
    churn = {n.path: int(n.attrs.get("churn", 0)) for n in store.nodes(snap.id, type=NodeType.FILE)}
    max_churn = max(churn.values(), default=1) or 1
    risks: list[RiskItem] = []
    for s in store.nodes(snap.id, type=NodeType.SYMBOL):
        if (s.path or "").startswith("tests") or s.attrs.get("is_fixture"):
            continue
        f_fan = min(1.0, fi.get(s.id, 0) / 6)
        f_churn = churn.get(s.path or "", 0) / max_churn
        f_tenant = 1.0 if s.attrs.get("tenant_scoped") else 0.0
        f_sensitive = 1.0 if s.attrs.get("sensitive_fields") else 0.0
        f_write = 1.0 if any(e.type == EdgeType.WRITES for e in store.edges(snap.id, src=s.id)) else 0.0
        f_cov = 1.0 if covered.get(s.id, 0) == 0 else 0.3
        f_cx = min(1.0, int(s.attrs.get("complexity", 1)) / 10)
        risk = 0.25 * f_fan + 0.15 * f_churn + 0.2 * f_tenant + 0.1 * f_sensitive + 0.1 * f_write + 0.15 * f_cov + 0.05 * f_cx
        risks.append(RiskItem(node_id=s.id, path=s.path, risk=round(risk, 3), covered_by_tests=covered.get(s.id, 0),
                              factors={"fan_in": round(f_fan, 2), "churn": round(f_churn, 2), "tenant": f_tenant, "sensitive": f_sensitive,
                                       "writes": f_write, "untested": f_cov, "complexity": round(f_cx, 2)}))
    risks.sort(key=lambda r: -r.risk)
    return {"risks": risks[:40]}


def _n_recommend(state: _State) -> dict:
    snap, gaps, risks, prof = state["snapshot"], state["gaps"], state["risks"], state["profile"]
    recs: list[str] = []
    eps = [g for g in gaps if g.kind == "endpoint"]
    if eps:
        scoped = [g for g in eps if g.tenant_scoped]
        if scoped:
            recs.append(f"{len(eps)} endpoints have no API test; {len(scoped)} of them hold per-customer data: add tenant-isolation tests for those first.")
        else:
            recs.append(f"{len(eps)} endpoints have no API test: start with the riskiest ones listed below.")
    if snap.scores.dependency_resolution < 0.8:
        recs.append(f"{int(snap.scores.dependency_resolution * 100)}% of code references could be followed statically, so impact analysis stays "
                    "conservative (it tests more rather than less). Importing coverage or runtime traces sharpens it.")
    if any(b.kind == "no_coverage" for b in snap.blind_spots):
        recs.append("Import a coverage run (`qa product coverage --import <coverage.json>`) to turn static test mapping into measured mapping.")
    if any(b.kind == "tier2_language" for b in snap.blind_spots):
        recs.append("Part of the code is Tier 2 (no reference resolution). Functional and regression testing are mandatory for changes there.")
    if prof.tenancy == "multi-tenant" and not prof.baseline_suites:
        recs.append("Multi-tenant product without baseline suites: set `baseline_suites` so tenant isolation always runs in regression.")
    if risks and risks[0].covered_by_tests == 0:
        recs.append(f"The riskiest code, {_readable(risks[0].node_id)}, is reached by no test.")
    if not prof.critical_paths:
        recs.append("Mark business-critical code as `critical_paths` so its tests are never cut when the test budget is tight.")
    return {"recs": recs}


def _n_report(state: _State) -> dict:
    snap = state["snapshot"]
    eps = state["store"].nodes(snap.id, type=NodeType.ENDPOINT)
    untested = len([g for g in state["gaps"] if g.kind == "endpoint"])
    a = ProductAssessment(product_id=snap.product_id, snapshot_id=snap.id, sha=snap.sha, profile=state["profile"],
                          scores=json.loads(snap.scores.model_dump_json()), coverage_gaps=state["gaps"], risk_heat_map=state["risks"],
                          blind_spots=[json.loads(b.model_dump_json()) for b in snap.blind_spots], untested_endpoints=untested,
                          endpoints=len(eps), recommendations=state["recs"])
    return {"assessment": a}


def build_graph():
    g = StateGraph(_State)
    g.add_node("profile", _n_profile)
    g.add_node("gaps", _n_gaps)
    g.add_node("risk", _n_risk)
    g.add_node("recommend", _n_recommend)
    g.add_node("report", _n_report)
    g.set_entry_point("profile")
    g.add_edge("profile", "gaps")
    g.add_edge("gaps", "risk")
    g.add_edge("risk", "recommend")
    g.add_edge("recommend", "report")
    g.add_edge("report", END)
    return g.compile()


def assess(store: GraphStore, snap: Snapshot, repo_root: Path, workspace: Path) -> ProductAssessment:
    out = build_graph().invoke({"store": store, "snapshot": snap, "repo_root": repo_root, "workspace": workspace})
    return out["assessment"]


def _readable(node_id: str) -> str:
    """`symbol:backend.app.api.admin.require_admin` -> `require_admin (backend.app.api.admin)`."""
    kind, _, rest = node_id.partition(":")
    if kind == "endpoint":
        return rest
    if ":" in rest:   # TypeScript: path:name
        path, _, name = rest.rpartition(":")
        return f"{name} ({path})"
    mod, _, name = rest.rpartition(".")
    return f"{name} ({mod})" if mod else rest


def render_markdown(a: ProductAssessment) -> str:
    p = a.profile
    s = a.scores
    lines = [f"# Product assessment — {p.name}", "",
             f"Snapshot `{a.snapshot_id}` at `{a.sha[:12]}` on `{p.branch}`, generated {a.generated_at[:19]}Z.", "",
             "## Profile", "",
             f"- Languages: {', '.join(f'{k} ({v})' for k, v in sorted(p.languages.items(), key=lambda kv: -kv[1]))}",
             f"- Analysis tiers: {', '.join(f'tier {k}: {v} files' for k, v in sorted(p.tiers.items()))}",
             f"- Frameworks: {', '.join(p.frameworks) or 'none detected'}; test frameworks: {', '.join(p.test_frameworks) or 'none'}",
             f"- Endpoints: {p.endpoints} ({p.tenant_scoped_endpoints} tenant-scoped); tables: {p.tables}; tests: {p.tests}; migrations: {p.migrations}",
             f"- Tenancy: **{p.tenancy}**; feature flags: {', '.join(p.flags) or 'none'}",
             f"- Sensitive fields: {', '.join(p.sensitive_fields) or 'none detected'}",
             f"- Baseline suites: {', '.join(p.baseline_suites) or '(not set)'}; critical paths: {len(p.critical_paths)}", ""]
    if p.assumptions:
        lines += ["Assumptions:", *[f"- {x}" for x in p.assumptions], ""]
    lines += ["## Confidence", "", "| score | value |", "|---|---|",
              *[f"| {k} | {v} |" for k, v in s.items() if k != "schema_version"], ""]
    lines += ["## Coverage gaps", "", f"{a.untested_endpoints} of {a.endpoints} endpoints are reached by no test.", "",
              "| node | kind | tenant-scoped | fan-in | risk |", "|---|---|---|---|---|",
              *[f"| `{g.node_id}` | {g.kind} | {'yes' if g.tenant_scoped else ''} | {g.fan_in} | {g.risk:.2f} |" for g in a.coverage_gaps[:25]], ""]
    lines += ["## Risk heat map (top 15)", "", "| symbol | risk | tests | factors |", "|---|---|---|---|",
              *[f"| `{r.node_id}` | {r.risk:.2f} | {r.covered_by_tests} | " + ", ".join(f"{k}={v}" for k, v in r.factors.items() if v) + " |"
                for r in a.risk_heat_map[:15]], ""]
    lines += ["## Known blind spots", "", *[f"- **{b['kind']}**{' (' + str(b['count']) + ')' if b.get('count', 1) > 1 else ''}: {b['detail']}"
                                           for b in a.blind_spots], ""]
    lines += ["## Recommendations", "", *[f"{i + 1}. {r}" for i, r in enumerate(a.recommendations)], ""]
    return "\n".join(lines)
