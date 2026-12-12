"""Deterministic change risk scoring. Factors are explicit so a reviewer can disagree with one of them."""
from __future__ import annotations

from intelligence.graph.model import EdgeType, NodeType, Snapshot
from intelligence.graph.store import GraphStore
from intelligence.impact import ImpactResult
from qa_core.schemas.planning import ChangeSet, RiskAssessment, RiskFactor

LEVELS = [(0.25, "LOW"), (0.5, "MEDIUM"), (0.75, "HIGH"), (1.01, "CRITICAL")]


def assess_risk(store: GraphStore, snap: Snapshot, changeset: ChangeSet, impact: ImpactResult) -> RiskAssessment:
    factors: list[RiskFactor] = []
    reasons: list[str] = []
    eps = [e.node.id for e in impact.endpoints]
    covered = {e.dst for e in store.edges(snap.id, type=EdgeType.COVERS)}
    untested_eps = [e for e in eps if e not in covered]
    tables_written = sorted({e.dst for s in changeset.seeds for e in store.edges(snap.id, src=s, type=EdgeType.WRITES)})
    tenant = any("tenant" in b for b in impact.boundaries) or "tenant_boundary" in changeset.change_kinds
    sensitive = "sensitive_data" in changeset.change_kinds or any(i.node.attrs.get("sensitive_fields") for i in impact.impacted)
    major_deps = [d.name for d in changeset.dependency_changes if d.major]
    churn = [int(store.node(snap.id, f"file:{f.path}").attrs.get("churn", 0)) for f in changeset.files if store.node(snap.id, f"file:{f.path}")]
    size = changeset.stats.get("additions", 0) + changeset.stats.get("deletions", 0)

    def add(name: str, weight: float, value: float, evidence: list[str], reason: str | None = None) -> None:
        factors.append(RiskFactor(name=name, weight=weight, value=round(min(1.0, max(0.0, value)), 3), evidence=evidence[:10]))
        if reason and value > 0:
            reasons.append(reason)

    add("blast_radius_endpoints", 0.18, len(eps) / 8, eps, f"{len(eps)} endpoints reachable from the change")
    add("tenant_boundary", 0.17, 1.0 if tenant else 0.0, [b for b in impact.boundaries if "tenant" in b], "tenant boundary in the change region")
    add("sensitive_data", 0.08, 1.0 if sensitive else 0.0, [i.node.id for i in impact.impacted if i.node.attrs.get("sensitive_fields")][:5],
        "sensitive fields handled by impacted code")
    add("writes", 0.08, min(1.0, len(tables_written) / 3), tables_written, f"writes to {len(tables_written)} table(s)")
    add("schema_migration", 0.12, 1.0 if changeset.migrations or "schema" in changeset.change_kinds else 0.0, changeset.migrations, "schema migration included")
    add("dependency_major", 0.07, 1.0 if major_deps else (0.4 if changeset.dependency_changes else 0.0), major_deps or [d.name for d in changeset.dependency_changes],
        "major dependency bump" if major_deps else ("dependency change" if changeset.dependency_changes else None))
    add("contract_change", 0.08, 1.0 if any(c.kind != "added" for c in changeset.contract_changes) else (0.3 if changeset.contract_changes else 0.0),
        [c.endpoint_id for c in changeset.contract_changes], "API contract changed for existing consumers" if changeset.contract_changes else None)
    add("untested_impact", 0.1, len(untested_eps) / max(1, len(eps)) if eps else (0.5 if not impact.tests and changeset.symbols else 0.0), untested_eps,
        f"{len(untested_eps)} impacted endpoint(s) have no test" if untested_eps else ("no test reaches the change" if not impact.tests and changeset.symbols else None))
    add("graph_uncertainty", 0.06, (1 - snap.scores.dependency_resolution) * 2 + (0.5 if any(snap.tiers.get(f.path) == 2 for f in changeset.files) else 0),
        [], "dependency resolution below 0.5 or Tier 2 code in change" if snap.scores.dependency_resolution < 0.5 else None)
    add("churn", 0.03, (max(churn) if churn else 0) / 10, [], None)
    add("size", 0.03, size / 400, [], f"{size} changed lines" if size > 200 else None)
    score = round(sum(f.weight * f.value for f in factors), 3)
    if tenant and untested_eps:
        score = max(score, 0.75)
        reasons.append("tenant boundary impacted with untested endpoints -> at least HIGH")
    if "auth" in changeset.change_kinds and not impact.tests:
        score = max(score, 0.5)
    level = next(lbl for th, lbl in LEVELS if score < th)
    blast = {"endpoints": len(eps), "tests": len(impact.tests), "tables": len(impact.tables), "symbols": len([i for i in impact.impacted if i.node.type == NodeType.SYMBOL]),
             "untested_endpoints": len(untested_eps)}
    return RiskAssessment(score=min(1.0, score), level=level, factors=factors, reasons=reasons, blast_radius=blast)
