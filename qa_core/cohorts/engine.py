"""Customer Cohort Intelligence (plan §6): affected cohorts and a representative configuration matrix.
The platform never invents customer data: without a cohorts file a single assumed cohort is used and said so."""
from __future__ import annotations

from itertools import combinations
from pathlib import Path

import yaml

from intelligence.impact import ImpactResult
from qa_core.schemas.planning import ChangeSet, CohortAnalysis, CohortImpact, CustomerCohort

SCALE_W = {"small": 0.4, "medium": 0.6, "large": 0.85, "xl": 1.0}
CRIT_W = {"low": 0.4, "medium": 0.6, "high": 0.85, "critical": 1.0}
DIMENSIONS = ("user_scale", "deployment", "region", "version", "security", "customization", "flags", "integrations")


def load_cohorts(path: Path | None) -> list[CustomerCohort]:
    if path is None or not path.exists():
        return []
    doc = yaml.safe_load(path.read_text()) or {}
    return [CustomerCohort.model_validate(c) for c in doc.get("cohorts", [])]


def pairwise(values: dict[str, list[str]]) -> list[dict[str, str]]:
    """Greedy pairwise (2-way) covering array over discrete dimensions."""
    dims = [d for d, vs in values.items() if vs]
    if not dims:
        return []
    if len(dims) == 1:
        return [{dims[0]: v} for v in values[dims[0]]]
    pairs: set[tuple[str, str, str, str]] = set()
    for a, b in combinations(dims, 2):
        for va in values[a]:
            for vb in values[b]:
                pairs.add((a, va, b, vb))
    rows: list[dict[str, str]] = []
    while pairs:
        best, best_cov = None, -1
        # candidate rows: seeded from an uncovered pair, fill other dims greedily
        for a, va, b, vb in list(pairs)[:200]:
            row = {a: va, b: vb}
            for d in dims:
                if d in row:
                    continue
                choice, cov = values[d][0], -1
                for v in values[d]:
                    trial = {**row, d: v}
                    c = sum(1 for (x, xv, y, yv) in pairs if trial.get(x) == xv and trial.get(y) == yv)
                    if c > cov:
                        choice, cov = v, c
                row[d] = choice
            cov = sum(1 for (x, xv, y, yv) in pairs if row.get(x) == xv and row.get(y) == yv)
            if cov > best_cov:
                best, best_cov = row, cov
        assert best is not None
        rows.append(best)
        pairs = {p for p in pairs if not (best.get(p[0]) == p[1] and best.get(p[2]) == p[3])}
    return rows


class CohortEngine:
    def __init__(self, cohorts: list[CustomerCohort]):
        self.assumed = not cohorts
        self.cohorts = cohorts or [CustomerCohort(id="all-customers", name="All customers (assumed)", source="assumed", share_of_customers=1.0,
                                                  criticality="high")]

    def analyze(self, changeset: ChangeSet, impact: ImpactResult, product_version: str | None = None) -> CohortAnalysis:
        flags = {f.split(":", 1)[1] for f in impact.flags} | set(changeset.flags_added) | set(changeset.flags_removed)
        paths = {s.path for s in changeset.symbols} | {i.node.path for i in impact.impacted if i.node.path}
        tenant = any("tenant" in b for b in impact.boundaries) or "tenant_boundary" in changeset.change_kinds
        auth = "auth" in changeset.change_kinds or any("auth" in b for b in impact.boundaries)
        endpoints = {e.node.id for e in impact.endpoints}
        affected: list[CohortImpact] = []
        for c in self.cohorts:
            why: list[str] = []
            if c.source == "assumed":
                why.append("assumed cohort: no customer cohort data provided")
            if flags & set(c.flags):
                why.append(f"uses flags {sorted(flags & set(c.flags))}")
            if any(p.startswith(tuple(c.modules)) for p in paths if c.modules):
                why.append(f"uses modules {c.modules}")
            if tenant and c.deployment == "shared":
                why.append("shared deployment: tenant boundary impacted")
            if auth and c.security:
                why.append(f"security features {c.security} touch changed auth paths")
            if c.customization and ("api_contract" in changeset.change_kinds or endpoints):
                why.append(f"customization {c.customization} depends on impacted API surface")
            if c.compliance and ("sensitive_data" in changeset.change_kinds or "tenant_boundary" in changeset.change_kinds):
                why.append(f"compliance {c.compliance} affected by data-handling change")
            if changeset.target_versions and c.version in changeset.target_versions:
                why.append(f"runs release family {c.version} targeted by the patch")
            if c.region != "us" and ("infra" in changeset.change_kinds or "config" in changeset.change_kinds):
                why.append(f"region {c.region} may need separate rollout")
            if not why and (endpoints or changeset.symbols) and not c.modules and not c.flags:
                why.append("generic cohort: every API change applies")
            if not why:
                continue
            strength = min(1.0, 0.3 + 0.15 * len(why))
            risk = round(strength * (0.5 * CRIT_W.get(c.criticality, 0.6) + 0.3 * SCALE_W.get(c.user_scale, 0.6) + 0.2 * max(c.share_of_customers, 0.1)), 3)
            affected.append(CohortImpact(cohort_id=c.id, risk=risk, why=why))
        affected.sort(key=lambda a: -a.risk)
        # representative matrix over dimensions that vary among affected cohorts
        values: dict[str, list[str]] = {}
        aff = [c for c in self.cohorts if c.id in {a.cohort_id for a in affected}]
        for dim in DIMENSIONS:
            vals: set[str] = set()
            for c in aff:
                v = getattr(c, dim)
                if dim == "flags":
                    vals |= {f"{k}={'on' if c.flags.get(k) else 'off'}" for k in flags} if flags else set()
                elif isinstance(v, list):
                    vals |= set(v) or {"none"}
                else:
                    vals.add(str(v))
            if dim == "flags" and flags:
                for k in flags:
                    values[f"flag:{k}"] = ["on", "off"]
            elif len(vals) > 1:
                values[dim] = sorted(vals)
        matrix = pairwise(values)
        for a in affected:
            c = next(x for x in self.cohorts if x.id == a.cohort_id)
            a.representative_configs = [r for r in matrix if all(str(getattr(c, d, "")) == v for d, v in r.items() if d in DIMENSIONS and d != "flags"
                                                                 and not isinstance(getattr(c, d, None), list))][:3]
        assumptions = []
        if self.assumed:
            assumptions.append("no cohorts.yaml: a single assumed cohort was used; provide .qa/products/<id>/cohorts.yaml for real cohort risk")
        unknown_dims = [d for d in DIMENSIONS if all(getattr(c, d) in ("medium", "shared", "us", "current", [], {}) for c in self.cohorts)]
        if unknown_dims and not self.assumed:
            assumptions.append(f"dimensions left at defaults for all cohorts: {', '.join(unknown_dims)}")
        rollout = [a.cohort_id for a in sorted(affected, key=lambda a: a.risk)]  # least risky first
        return CohortAnalysis(cohorts_total=len(self.cohorts), affected=affected, matrix=matrix, dimensions_used=sorted(values), assumptions=assumptions,
                              rollout_order=rollout)
