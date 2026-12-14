"""Regression Intelligence, planning level (plan §11): decisions per existing test plus a selection with a sampled
share of excluded tests so missed regressions can be measured later."""
from __future__ import annotations

import random

from intelligence.graph.model import EdgeType, NodeType, Snapshot
from intelligence.graph.store import GraphStore
from intelligence.impact import ImpactResult
from intelligence.profile import ProductProfile
from qa_core.schemas.planning import (
    ChangeSet,
    CohortAnalysis,
    RegressionDecision,
    RegressionDecisionType,
    RegressionPlan,
)

D = RegressionDecisionType


def plan_regression(store: GraphStore, snap: Snapshot, base: Snapshot | None, changeset: ChangeSet, impact: ImpactResult, profile: ProductProfile,
                    cohorts: CohortAnalysis | None = None, sample_rate: float = 0.05, seed: int = 7) -> RegressionPlan:
    tests = store.nodes(snap.id, type=NodeType.TEST)
    impacted_tests = {t.node.id for t in impact.tests}
    changed_test_ids = {s.node_id for s in changeset.symbols if s.node_type == "test"}
    deleted = {s.node_id for s in changeset.symbols if s.kind == "deleted"}
    contract_eps = {c.endpoint_id for c in changeset.contract_changes if c.kind != "added"}
    covered_targets = {e.dst for e in store.edges(snap.id, type=EdgeType.COVERS)}
    affected_cohorts = [a.cohort_id for a in (cohorts.affected if cohorts else [])]
    low_confidence = snap.scores.dependency_resolution < 0.8 or any(snap.tiers.get(f.path) == 2 for f in changeset.files)
    impacted_paths = {s.path for s in changeset.symbols} | {i.node.path for i in impact.impacted if i.node.path}
    history_paths: set[str] = set()
    for f in changeset.files:
        for e in store.edges(snap.id, src=f"file:{f.path}", type=EdgeType.CO_CHANGES) + store.edges(snap.id, dst=f"file:{f.path}", type=EdgeType.CO_CHANGES):
            other = (e.dst if e.src == f"file:{f.path}" else e.src).split(":", 1)[1]
            if other not in impacted_paths and (other.startswith("test") or "/test" in other):
                history_paths.add(other)
    tenant_changed = "tenant_boundary" in changeset.change_kinds or any("tenant" in b for b in impact.boundaries)
    scoped_eps = {n.id for n in store.nodes(snap.id, type=NodeType.ENDPOINT) if n.attrs.get("tenant_scoped")}
    decisions: list[RegressionDecision] = []
    baseline, impacted_sel, history_sel, expanded, keep = [], [], [], [], []
    for t in tests:
        covers = {e.dst for e in store.edges(snap.id, src=t.id, type=EdgeType.COVERS)}
        reasons, ev = [], []
        decision = D.KEEP
        if any(t.path and t.path.startswith(b.rstrip("/")) for b in profile.baseline_suites):
            decision, reasons = D.RUN, ["baseline suite (profile.baseline_suites)"]; baseline.append(t.id)
        if t.id in impacted_tests:
            decision = D.RUN
            reasons.append("reaches changed code (graph impact)")
            ev += [i.node.id for i in impact.tests if i.node.id == t.id][:1]
            impacted_sel.append(t.id)
        if decision == D.KEEP and tenant_changed and covers & scoped_eps:
            decision = D.RUN
            reasons.append("tenant boundary changed: all tests of tenant-scoped endpoints run")
            expanded.append(t.id)
        if covers & contract_eps:
            decision = D.REVIEW
            reasons.append(f"covers endpoint(s) whose contract changed: {sorted(covers & contract_eps)}")
        if base and any(e.dst in deleted for e in store.edges(base.id, src=t.id, type=EdgeType.COVERS)):
            decision = D.UPDATE
            reasons.append("references a symbol deleted or renamed by the change")
        if t.id in changed_test_ids:
            decision = D.REVIEW if decision == D.KEEP else decision
            reasons.append("test added or modified by the change")
        if decision == D.KEEP and low_confidence and t.path and any(t.path.split("/")[-1].replace("test_", "").split(".")[0] in p for p in impacted_paths):
            decision = D.EXPAND
            reasons.append("low graph confidence: run whole module suite of impacted area")
            expanded.append(t.id)
        if decision == D.KEEP and t.path in history_paths:
            decision = D.RUN
            reasons.append("historically co-changes with the modified files")
            history_sel.append(t.id)
        if decision == D.KEEP:
            keep.append(t.id)
            reasons.append("not reachable from the change")
        decisions.append(RegressionDecision(test_id=t.id, decision=decision, reasons=reasons, evidence=sorted(set(ev)),
                                            risk=0.8 if decision in (D.REVIEW, D.UPDATE) else (0.5 if decision == D.RUN else 0.1),
                                            cohorts=affected_cohorts if decision != D.KEEP else [],
                                            requires_approval=decision in (D.UPDATE, D.DEPRECATE, D.REBASELINE, D.QUARANTINE)))
    # ADD proposals: impacted endpoints with no tests; changed symbols reached by no test
    for e in impact.endpoints:
        if e.node.id not in covered_targets:
            decisions.append(RegressionDecision(test_id=f"proposed:{e.node.id}", decision=D.ADD, reasons=["impacted endpoint has no covering test"],
                                                evidence=[e.node.id], risk=0.7, cohorts=affected_cohorts))
    test_files = {f.path for f in changeset.files if (fn := store.node(snap.id, f"file:{f.path}")) and fn.attrs.get("test_file")}
    for s in changeset.symbols:
        if s.path in test_files:
            continue   # test helpers and fakes are not product code: never propose tests for them
        node = store.node(snap.id, s.node_id)
        if node is not None and node.attrs.get("kind") in ("variable", "type", "interface"):
            continue   # constants and type declarations are exercised through the code that uses them, which gets its own decisions
        if s.kind != "deleted" and s.node_type == "symbol" and s.node_id not in covered_targets and not any(i.node.id == s.node_id for i in impact.tests):
            reach = any(s.node_id in {x.node.id for x in impact.impacted} for _ in [0])
            if not reach and not any(e.src.startswith("test:") for e in store.edges(snap.id, dst=s.node_id)):
                decisions.append(RegressionDecision(test_id=f"proposed:{s.node_id}", decision=D.ADD, reasons=["changed symbol is reached by no test"],
                                                    evidence=[s.node_id], risk=0.6))
    # sampled excluded tests
    # seeded by the change's content (not its run id): the same change always samples the same tests, so a release assessment or a
    # replay is repeatable, while different changes still sample different tests
    content = "|".join([changeset.base_sha or "", changeset.head_sha or "", *sorted(f.path for f in changeset.files), *sorted(s.node_id for s in changeset.symbols)])
    rng = random.Random(f"{seed}:{content}")
    sample = sorted(rng.sample(keep, k=max(1, round(len(keep) * sample_rate)))) if keep else []
    for d in decisions:
        if d.test_id in sample:
            d.decision = D.RUN
            d.reasons = [f"random sample of excluded tests ({int(sample_rate * 100)}%) to measure selection misses"]
    selected = sorted({d.test_id for d in decisions if d.decision in (D.RUN, D.REVIEW, D.UPDATE, D.EXPAND) and not d.test_id.startswith("proposed:")})
    return RegressionPlan(decisions=decisions, selected=selected, baseline=baseline, impacted=impacted_sel, history=history_sel, sampled=sample,
                          expanded=expanded, excluded_count=len(keep) - len(sample), sample_rate=sample_rate, total_tests=len(tests))
