"""Scenario benchmark harness: replay dev/validation/heldout scenarios and score them against goldens.

Each scenario copies its fixture into a temporary git repository (one base commit), applies the scenario's edits to
the working tree (or points the feature workflow at a document), runs the planning workflow without side effects,
and compares the quality package with the golden block. Thresholds come from docs/plan.md §16 (Alpha by default).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from intelligence.service import IntelligenceService
from qa_core.orchestration.change_workflow import run_change_workflow, run_feature_workflow
from qa_core.schemas.planning import QualityPackage

REPO = Path(__file__).resolve().parents[1]
THRESHOLDS = {
    "alpha": {"critical_impact_recall": 0.90, "impact_precision": 0.70, "mandatory_recall": 0.95, "unsupported_not_applicable": 0,
              "grounding": 0.99, "requirement_coverage": 0.90, "undecided_capabilities": 0},
    "beta": {"critical_impact_recall": 0.95, "impact_precision": 0.80, "mandatory_recall": 0.98, "unsupported_not_applicable": 0,
             "grounding": 0.99, "requirement_coverage": 0.95, "undecided_capabilities": 0},
}


class ScenarioError(RuntimeError):
    pass


@dataclass
class ScenarioResult:
    id: str
    workflow: str
    ok: bool = True
    error: str = ""
    latency_s: float = 0.0
    risk: str = ""
    impact_recall: float | None = None
    critical_recall: float | None = None
    impact_precision: float | None = None
    missed_impact: list[str] = field(default_factory=list)
    extra_endpoints: list[str] = field(default_factory=list)
    applicability_hits: int = 0
    applicability_total: int = 0
    applicability_misses: list[str] = field(default_factory=list)
    mandatory_recall: float | None = None
    mandatory_missed: list[str] = field(default_factory=list)
    unsupported_not_applicable: list[str] = field(default_factory=list)
    undecided: int = 0
    grounding: float = 1.0
    requirement_coverage: float | None = None
    cases: int = 0
    plan_items: int = 0
    regression_selected: int = 0
    regression_total: int = 0
    audit: str = ""
    llm_calls: int = 0


def load_scenarios(folder: Path, only: list[str] | None = None) -> list[dict[str, Any]]:
    out = []
    for f in sorted(folder.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text())
        if not isinstance(doc, dict) or "id" not in doc or "golden" not in doc:
            continue
        if only and not any(doc["id"].startswith(o) for o in only):
            continue
        doc["_dir"] = folder
        out.append(doc)
    return out


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def prepare_fixture(scn: dict[str, Any], dest: Path) -> Path:
    """Copy the fixture into `dest`, create the base commit, apply edits to the working tree."""
    src = REPO / scn["fixture"]
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".pytest_cache", "*.sqlite"))
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "-c", "user.email=bench@qa", "-c", "user.name=bench", "add", "-A")
    _git(dest, "-c", "user.email=bench@qa", "-c", "user.name=bench", "commit", "-q", "-m", "base")
    return dest


def apply_edits(scn: dict[str, Any], dest: Path) -> None:
    """`find`/`replace` edits an existing file (the match must be unique); `content` creates or overwrites a file."""
    for e in scn.get("change", {}).get("edits") or []:
        path = dest / e["path"]
        if e.get("content") is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(e["content"])
            continue
        text = path.read_text()
        n = text.count(e["find"])
        if n != 1:
            raise ScenarioError(f"{scn['id']}: edit on {e['path']} matches {n} times (must be exactly 1): {e['find'][:60]!r}")
        path.write_text(text.replace(e["find"], e["replace"]))


def _expected(v: Any) -> set[str]:
    if isinstance(v, str):
        return {v}
    if isinstance(v, dict) and "in" in v:
        return set(v["in"])
    raise ScenarioError(f"bad applicability expectation {v!r}")


def score(scn: dict[str, Any], pkg: QualityPackage, r: ScenarioResult) -> ScenarioResult:
    g = scn["golden"]
    impacted = set(pkg.impact_summary.get("impacted", [])) | set(pkg.changeset.seeds)
    for req in pkg.requirements:
        impacted |= set(req.mapped_nodes)
    golden = list(g.get("impact_nodes") or [])
    crit = list(g.get("critical_impact_nodes") or [])
    if golden:
        hit = [n for n in golden if n in impacted]
        r.impact_recall = len(hit) / len(golden)
        r.missed_impact = [n for n in golden if n not in impacted]
    if crit:
        r.critical_recall = len([n for n in crit if n in impacted]) / len(crit)
    if g.get("complete_impact"):
        golden_eps = {n for n in golden if n.startswith("endpoint:")}
        reported_eps = set(pkg.impact_summary.get("endpoints", []))
        if reported_eps:
            r.impact_precision = len(reported_eps & golden_eps) / len(reported_eps)
            r.extra_endpoints = sorted(reported_eps - golden_eps)
        else:
            r.impact_precision = 1.0 if not golden_eps else 0.0
    decided = {d.capability_id: d for d in pkg.applicability.decisions}
    for cap, exp in (g.get("applicability") or {}).items():
        r.applicability_total += 1
        d = decided.get(cap)
        got = d.classification.value if d else "MISSING"
        if got in _expected(exp):
            r.applicability_hits += 1
        else:
            r.applicability_misses.append(f"{cap}: expected {sorted(_expected(exp))}, got {got}")
    mandatory = list(g.get("mandatory_capabilities") or [])
    if mandatory:
        ok = [c for c in mandatory if decided.get(c) and decided[c].classification.value == "MANDATORY"]
        r.mandatory_recall = len(ok) / len(mandatory)
        r.mandatory_missed = [f"{c}={decided[c].classification.value if decided.get(c) else 'MISSING'}" for c in mandatory if c not in ok]
    expect_mandatory = set(mandatory) | {c for c, e in (g.get("applicability") or {}).items() if _expected(e) == {"MANDATORY"}}
    r.unsupported_not_applicable = [c for c in expect_mandatory if decided.get(c) and decided[c].classification.value == "NOT_APPLICABLE"]
    from qa_core.registry import load_registry

    r.undecided = len({c.id for c in load_registry().capabilities} - set(decided))
    r.grounding = pkg.audit.grounding_rate
    if pkg.requirements:
        covered = [q for q in pkg.requirements if pkg.coverage_matrix.get("by_requirement", {}).get(q.id) or q.mapped_nodes]
        r.requirement_coverage = len(covered) / len(pkg.requirements)
    r.cases = len(pkg.test_cases)
    r.plan_items = sum(len(p.items) for p in pkg.domain_plans)
    r.regression_selected, r.regression_total = len(pkg.regression.selected), pkg.regression.total_tests
    r.audit = pkg.audit.verdict
    r.risk = pkg.risk.level.value if hasattr(pkg.risk.level, "value") else str(pkg.risk.level)
    r.llm_calls = pkg.budget.calls
    return r


def run_scenario(scn: dict[str, Any], workspace: Path, profile: str = "standard", gateway=None, keep: Path | None = None,
                 fixture_dir: Path | None = None) -> tuple[ScenarioResult, QualityPackage | None]:
    """Replay one scenario. With `fixture_dir` the edited fixture persists there (needed when the sandbox must mount it)."""
    r = ScenarioResult(id=scn["id"], workflow=scn["workflow"])
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="qa-bench-") as tmp:
        try:
            root = prepare_fixture(scn, (fixture_dir or Path(tmp)) / "fx")
            svc = IntelligenceService(workspace / scn["id"])
            cohorts = REPO / "examples" / "cohorts" / "cohorts.example.yaml"
            if cohorts.exists():
                shutil.copy(cohorts, svc.workspace / "cohorts.yaml")
            svc.onboard(root, product_id="fx")
            apply_edits(scn, root)
            if scn["workflow"] == "feature":
                doc = scn["_dir"].parent / scn["change"]["path"]
                pkg = run_feature_workflow(svc, "fx", doc, profile=profile, gateway=gateway, title=scn["description"])
            else:
                pkg = run_change_workflow(svc, "fx", "HEAD", None, profile=profile, gateway=gateway, title=scn["description"],
                                          workflow=scn["workflow"], target_versions=scn.get("target_versions"))
            r.latency_s = round(time.time() - t0, 2)
            score(scn, pkg, r)
            if keep:
                from qa_core.orchestration.package import write_package

                write_package(pkg, keep / scn["id"])
            return r, pkg
        except Exception as e:  # noqa: BLE001 - a scenario failure is a benchmark result, not a crash
            r.ok, r.error, r.latency_s = False, f"{type(e).__name__}: {e}", round(time.time() - t0, 2)
            return r, None


def _mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def aggregate(results: list[ScenarioResult], profile: str, maturity: str = "alpha") -> dict[str, Any]:
    ran = [r for r in results if r.ok]
    crit = [r for r in ran if r.critical_recall is not None]
    agg = {
        "profile": profile, "scenarios": len(results), "ran": len(ran), "failed": [r.id for r in results if not r.ok],
        "critical_impact_recall": _mean([r.critical_recall for r in crit]),
        "impact_recall": _mean([r.impact_recall for r in ran]),
        "impact_precision": _mean([r.impact_precision for r in ran]),
        "mandatory_recall": _mean([r.mandatory_recall for r in ran]),
        "applicability_accuracy": round(sum(r.applicability_hits for r in ran) / max(1, sum(r.applicability_total for r in ran)), 4),
        "unsupported_not_applicable": sum(len(r.unsupported_not_applicable) for r in ran),
        "undecided_capabilities": sum(r.undecided for r in ran),
        "grounding": _mean([r.grounding for r in ran]),
        "requirement_coverage": _mean([r.requirement_coverage for r in ran]),
        "latency_s": {"mean": _mean([r.latency_s for r in ran]), "max": max((r.latency_s for r in ran), default=0)},
        "llm_calls": sum(r.llm_calls for r in ran),
    }
    th = THRESHOLDS[maturity]
    checks = {}
    for k, want in th.items():
        got = agg.get(k)
        if got is None:
            checks[k] = "n/a"
        elif k in ("unsupported_not_applicable", "undecided_capabilities"):
            checks[k] = "PASS" if got <= want else f"FAIL ({got} > {want})"
        else:
            checks[k] = "PASS" if got >= want else f"FAIL ({got} < {want})"
    checks["all_ran"] = "PASS" if len(ran) == len(results) else f"FAIL ({len(results) - len(ran)} errored)"
    agg["thresholds"] = {"maturity": maturity, **checks}
    agg["passed"] = all(v in ("PASS", "n/a") for v in checks.values())
    return agg


def render_report(agg: dict[str, Any], results: list[ScenarioResult]) -> str:
    L = [f"# Scenario benchmark ({agg['profile']} profile)", "", f"Scenarios: {agg['ran']}/{agg['scenarios']} ran · passed: {agg['passed']}", "",
         "| Metric | Value | Threshold |", "|---|---|---|"]
    for k, v in agg["thresholds"].items():
        if k == "maturity":
            continue
        L.append(f"| {k} | {agg.get(k, '')} | {v} |")
    L += ["", "| Scenario | ok | crit recall | precision | mandatory | appl | unsupported N/A | cases | items | regression | audit | s |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        L.append(f"| {r.id} | {'✓' if r.ok else '✗'} | {r.critical_recall if r.critical_recall is not None else '-'} | "
                 f"{r.impact_precision if r.impact_precision is not None else '-'} | {r.mandatory_recall if r.mandatory_recall is not None else '-'} | "
                 f"{r.applicability_hits}/{r.applicability_total} | {len(r.unsupported_not_applicable)} | {r.cases} | {r.plan_items} | "
                 f"{r.regression_selected}/{r.regression_total} | {r.audit} | {r.latency_s} |")
    L.append("")
    for r in results:
        notes = []
        if r.error:
            notes.append(f"error: {r.error}")
        if r.missed_impact:
            notes.append("missed impact: " + ", ".join(r.missed_impact))
        if r.extra_endpoints:
            notes.append("extra endpoints: " + ", ".join(r.extra_endpoints))
        if r.applicability_misses:
            notes.append("applicability: " + "; ".join(r.applicability_misses))
        if r.mandatory_missed:
            notes.append("mandatory missed: " + ", ".join(r.mandatory_missed))
        if r.unsupported_not_applicable:
            notes.append("UNSUPPORTED NOT_APPLICABLE: " + ", ".join(r.unsupported_not_applicable))
        if notes:
            L.append(f"- **{r.id}** " + " · ".join(notes))
    return "\n".join(L) + "\n"


def run_benchmark(folder: Path, workspace: Path, profile: str = "standard", gateway=None, only: list[str] | None = None, maturity: str = "alpha",
                  keep: Path | None = None, progress=None) -> tuple[dict[str, Any], list[ScenarioResult]]:
    results = []
    for scn in load_scenarios(folder, only):
        r, _ = run_scenario(scn, workspace, profile, gateway, keep)
        results.append(r)
        if progress:
            progress(r)
    return aggregate(results, profile, maturity), results


def write_results(agg: dict[str, Any], results: list[ScenarioResult], out: Path) -> tuple[Path, Path]:
    out.parent.mkdir(parents=True, exist_ok=True)
    js = out.with_suffix(".json")
    js.write_text(json.dumps({"aggregate": agg, "results": [asdict(r) for r in results]}, indent=2))
    md = out.with_suffix(".md")
    md.write_text(render_report(agg, results))
    return md, js
