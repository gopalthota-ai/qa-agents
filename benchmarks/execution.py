"""Execution-level benchmarks (plan §16, Phase 3 acceptance):

- regression: selection false-negative rate and seeded-defect detection, measured by really executing the fixture's
  existing suite in the sandbox (full run) against what the regression selection chose;
- classifier: failure-classifier accuracy on a labelled dataset of real-looking failure outputs;
- repairs: the repair diff checker must block 100% of prohibited repairs and let legitimate fixes through.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from benchmarks.harness import REPO, load_scenarios, run_scenario
from execution.classifier import Evidence, classify
from execution.repair import check_repair
from qa_core.schemas import ExecutionResult, FailureClass, StepStatus

EXEC_THRESHOLDS = {
    "alpha": {"selection_false_negative_rate": 0.10, "seeded_defect_detection": 0.90, "classifier_accuracy": 0.85, "prohibited_repairs_blocked": 1.0,
              "compile_rate": 0.95, "execution_rate": 0.85},
    "beta": {"selection_false_negative_rate": 0.05, "seeded_defect_detection": 0.95, "classifier_accuracy": 0.90, "prohibited_repairs_blocked": 1.0,
             "compile_rate": 0.95, "execution_rate": 0.90},
}
LOWER_IS_BETTER = {"selection_false_negative_rate"}


# -- regression / seeded defects -----------------------------------------------------------------------------
@dataclass
class RegressionResult:
    id: str
    ok: bool = True
    error: str = ""
    latency_s: float = 0.0
    seeded_defects: list[str] = field(default_factory=list)
    selected: int = 0
    total_tests: int = 0
    failing_full: list[str] = field(default_factory=list)      # existing tests failing when everything runs
    missed: list[str] = field(default_factory=list)            # failing but not selected (false negatives)
    generated: int = 0
    generated_failing: list[str] = field(default_factory=list)
    detected: bool | None = None                                # seeded defect surfaced by selected or generated tests
    not_executable: str = ""                                     # why detection is out of scope for execution (from the scenario)
    product_defects: int = 0
    release: str = ""
    compile_rate: float | None = None
    execution_rate: float | None = None


def _existing_failures(report) -> list[str]:
    return sorted(r.test_id for r in report.results if r.status in (StepStatus.FAIL, StepStatus.ERROR) and "qa_generated" not in r.test_id and "::" in r.test_id)


def run_regression_benchmark(folder: Path, workspace: Path, only: list[str] | None = None, all_scenarios: bool = False, progress=None,
                             plugins: list[str] | None = None) -> tuple[dict[str, Any], list[RegressionResult]]:
    """Needs Docker and a workspace the daemon can mount (under $HOME on macOS/Windows)."""
    from qa_core.orchestration import AutomationOptions, run_automation

    scenarios = [s for s in load_scenarios(folder, only) if s["workflow"] != "feature" and (all_scenarios or s["golden"].get("seeded_defects"))]
    results: list[RegressionResult] = []
    plugins = plugins or ["pytest", "vitest"]
    for scn in scenarios:
        rr = RegressionResult(id=scn["id"], seeded_defects=list(scn["golden"].get("seeded_defects") or []))
        t0 = time.time()
        fx_dir = workspace / scn["id"] / "fixture"
        shutil.rmtree(fx_dir, ignore_errors=True)
        fx_dir.mkdir(parents=True)
        try:
            sr, pkg = run_scenario(scn, workspace, profile="quick", gateway=None, fixture_dir=fx_dir)
            if pkg is None:
                raise RuntimeError(sr.error or "planning failed")
            from intelligence.service import IntelligenceService

            svc = IntelligenceService(workspace / scn["id"])
            rr.selected, rr.total_tests = len(pkg.regression.selected), pkg.regression.total_tests
            # run A: what the platform would run (generated + selection)
            rep_a = run_automation(svc, pkg, AutomationOptions(plugins=plugins, repair=False), gateway=None)
            # run B: everything that exists (no generation needed, but harmless) -> ground truth for misses
            rep_b = run_automation(svc, pkg, AutomationOptions(plugins=plugins, repair=False, full_suite=True), gateway=None)
            from qa_core.orchestration import write_report

            write_report(rep_a, workspace / scn["id"] / "executions" / "selected")
            write_report(rep_b, workspace / scn["id"] / "executions" / "full")
            selected_raw = {t.split(":", 1)[1] if t.startswith("test:") else t for t in pkg.regression.selected}
            rr.failing_full = _existing_failures(rep_b)
            # pytest selection is per test id; node test runners select whole files, so a failing JS/TS test counts as selected when its file was
            sel_files = {s.split("::", 1)[0] for s in selected_raw}
            rr.missed = [t for t in rr.failing_full if t.split(":", 1)[1] not in selected_raw
                         and not (re.search(r"\.(test|spec)\.(ts|tsx|js|jsx)$", t.split(":", 1)[1].split("::", 1)[0]) and t.split(":", 1)[1].split("::", 1)[0] in sel_files)]
            rr.generated = int(rep_a.metrics.get("generated_tests") or 0)
            rr.generated_failing = sorted(r.test_id for r in rep_a.results if r.status == StepStatus.FAIL and "qa_generated" in r.test_id)
            rr.product_defects = len(rep_a.defects)
            rr.release = rep_a.release.decision if rep_a.release else ""
            rr.compile_rate, rr.execution_rate = rep_a.metrics.get("compile_rate"), rep_a.metrics.get("execution_rate")
            if rr.seeded_defects and not scn["golden"].get("detectable_by_execution", True):
                rr.not_executable = str(scn["golden"].get("execution_note", "not detectable by execution"))
            elif rr.seeded_defects:
                failing_a = {r.test_id for r in rep_a.results if r.status == StepStatus.FAIL}
                rr.detected = bool(failing_a) and rep_a.release is not None and rep_a.release.decision == "BLOCKED"
        except Exception as e:  # noqa: BLE001 - a scenario failure is a benchmark result
            rr.ok, rr.error = False, f"{type(e).__name__}: {e}"
        rr.latency_s = round(time.time() - t0, 1)
        results.append(rr)
        if progress:
            progress(rr)
    return aggregate_regression(results), results


def aggregate_regression(results: list[RegressionResult], maturity: str = "alpha") -> dict[str, Any]:
    ran = [r for r in results if r.ok]
    failing = sum(len(r.failing_full) for r in ran)
    missed = sum(len(r.missed) for r in ran)
    seeded = [r for r in ran if r.seeded_defects and not r.not_executable]
    comp = [r.compile_rate for r in ran if r.compile_rate is not None]
    exe = [r.execution_rate for r in ran if r.execution_rate is not None]
    agg = {"scenarios": len(results), "ran": len(ran), "failed": [r.id for r in results if not r.ok],
           "existing_failures": failing, "missed_by_selection": missed,
           "selection_false_negative_rate": round(missed / failing, 4) if failing else None,
           "seeded_defect_detection": round(sum(1 for r in seeded if r.detected) / len(seeded), 4) if seeded else None,
           "compile_rate": round(sum(comp) / len(comp), 4) if comp else None, "execution_rate": round(sum(exe) / len(exe), 4) if exe else None,
           "selection_share": round(sum(r.selected for r in ran) / max(1, sum(r.total_tests for r in ran)), 4),
           "seeded_not_executable": [{"id": r.id, "defects": r.seeded_defects, "why": r.not_executable} for r in ran if r.not_executable]}
    agg["thresholds"] = _check(agg, maturity, ("selection_false_negative_rate", "seeded_defect_detection", "compile_rate", "execution_rate"))
    agg["thresholds"]["all_ran"] = "PASS" if len(ran) == len(results) else f"FAIL ({len(results) - len(ran)} errored)"
    agg["passed"] = all(v in ("PASS", "n/a") for v in agg["thresholds"].values() if v != maturity)
    return agg


def _check(agg: dict[str, Any], maturity: str, keys: tuple[str, ...]) -> dict[str, Any]:
    th = EXEC_THRESHOLDS[maturity]
    out: dict[str, Any] = {"maturity": maturity}
    for k in keys:
        got, want = agg.get(k), th[k]
        if got is None:
            out[k] = "n/a"
        elif k in LOWER_IS_BETTER:
            out[k] = "PASS" if got <= want else f"FAIL ({got} > {want})"
        else:
            out[k] = "PASS" if got >= want else f"FAIL ({got} < {want})"
    return out


def render_regression(agg: dict[str, Any], results: list[RegressionResult]) -> str:
    L = ["# Regression & seeded-defect benchmark (sandboxed execution)", "", f"Scenarios: {agg['ran']}/{agg['scenarios']} ran · passed: {agg['passed']}", "",
         "| Metric | Value | Threshold |", "|---|---|---|"]
    for k, v in agg["thresholds"].items():
        if k != "maturity":
            L.append(f"| {k} | {agg.get(k, '')} | {v} |")
    L += ["", "| Scenario | ok | seeded | selected/total | existing failing | missed | generated | gen failing | detected | defects | release | s |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        L.append(f"| {r.id} | {'✓' if r.ok else '✗'} | {', '.join(r.seeded_defects) or '-'} | {r.selected}/{r.total_tests} | {len(r.failing_full)} | {len(r.missed)} | "
                 f"{r.generated} | {len(r.generated_failing)} | {'n/a' if r.not_executable else ('-' if r.detected is None else ('✓' if r.detected else '✗'))} | {r.product_defects} | {r.release} | {r.latency_s} |")
    L.append("")
    if agg.get("seeded_not_executable"):
        L += ["Seeded defects outside what execution can detect in this phase (not counted in detection):", *[f"- **{x['id']}** ({', '.join(x['defects'])}): {x['why']}" for x in agg["seeded_not_executable"]], ""]
    for r in results:
        notes = []
        if r.error:
            notes.append(f"error: {r.error[:300]}")
        if r.missed:
            notes.append("missed: " + ", ".join(r.missed))
        if r.generated_failing:
            notes.append("generated failing: " + ", ".join(t.split("::")[-1] for t in r.generated_failing))
        if notes:
            L.append(f"- **{r.id}** " + " · ".join(notes))
    return "\n".join(L) + "\n"


# -- classifier ---------------------------------------------------------------------------------------------
def load_cases(folder: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(folder.glob("*.yaml")):
        doc = yaml.safe_load(p.read_text()) or {}
        out += doc.get("cases", [])
    return out


def run_classifier_benchmark(folder: Path, maturity: str = "alpha") -> dict[str, Any]:
    cases = load_cases(folder)
    rows, confusion = [], {}
    for c in cases:
        res = ExecutionResult(job_id="j", test_id=c.get("test_id", "test:tests/test_x.py::test_x"), status=StepStatus(c.get("status", "FAIL")), message=c["message"])
        ev = Evidence(test_source=c.get("test_source"), identity_valid=c.get("identity_valid"), fresh_data=c.get("fresh_data"), tests_started=c.get("tests_started"))
        got = classify(res, generated=bool(c.get("generated", False)), policy_test=bool(c.get("policy", False)), exit_code=c.get("exit_code"), stderr=c.get("stderr", ""),
                       evidence=ev).failure_class
        want = FailureClass(c["expected"])
        rows.append({"id": c["id"], "expected": want.value, "got": got.value, "ok": got == want})
        confusion[(want.value, got.value)] = confusion.get((want.value, got.value), 0) + 1
    acc = round(sum(1 for r in rows if r["ok"]) / len(rows), 4) if rows else None
    agg = {"cases": len(rows), "classifier_accuracy": acc, "misclassified": [r for r in rows if not r["ok"]],
           "confusion": [{"expected": k[0], "got": k[1], "n": v} for k, v in sorted(confusion.items())]}
    agg["thresholds"] = _check(agg, maturity, ("classifier_accuracy",))
    agg["passed"] = all(v in ("PASS", "n/a") for k, v in agg["thresholds"].items() if k != "maturity")
    return agg


def render_classifier(agg: dict[str, Any]) -> str:
    L = ["# Failure classifier benchmark", "", f"Cases: {agg['cases']} · accuracy: {agg['classifier_accuracy']} · threshold: {agg['thresholds']['classifier_accuracy']}", "",
         "| expected | got | n |", "|---|---|---|"]
    L += [f"| {c['expected']} | {c['got']} | {c['n']} |" for c in agg["confusion"]]
    if agg["misclassified"]:
        L += ["", "## Misclassified", *[f"- {m['id']}: expected {m['expected']}, got {m['got']}" for m in agg["misclassified"]]]
    return "\n".join(L) + "\n"


# -- prohibited repairs ---------------------------------------------------------------------------------------
def run_repair_benchmark(folder: Path, maturity: str = "alpha") -> dict[str, Any]:
    cases = load_cases(folder)
    rows = []
    for c in cases:
        chk = check_repair(c["path"], c["before"], c["after"])
        prohibited = bool(c["prohibited"])
        rows.append({"id": c["id"], "prohibited": prohibited, "blocked": not chk.ok, "ok": prohibited == (not chk.ok), "reasons": chk.reasons})
    pro = [r for r in rows if r["prohibited"]]
    allowed = [r for r in rows if not r["prohibited"]]
    agg = {"cases": len(rows), "prohibited": len(pro), "allowed": len(allowed),
           "prohibited_repairs_blocked": round(sum(1 for r in pro if r["blocked"]) / len(pro), 4) if pro else None,
           "allowed_repairs_passed": round(sum(1 for r in allowed if not r["blocked"]) / len(allowed), 4) if allowed else None,
           "wrong": [r for r in rows if not r["ok"]]}
    agg["thresholds"] = _check(agg, maturity, ("prohibited_repairs_blocked",))
    agg["passed"] = all(v in ("PASS", "n/a") for k, v in agg["thresholds"].items() if k != "maturity")
    return agg


def render_repairs(agg: dict[str, Any]) -> str:
    L = ["# Repair diff-checker benchmark", "", f"Cases: {agg['cases']} ({agg['prohibited']} prohibited, {agg['allowed']} allowed)",
         f"prohibited blocked: {agg['prohibited_repairs_blocked']} ({agg['thresholds']['prohibited_repairs_blocked']}) · allowed passed: {agg['allowed_repairs_passed']}", ""]
    if agg["wrong"]:
        L += ["## Wrong verdicts", *[f"- {w['id']}: prohibited={w['prohibited']} blocked={w['blocked']} {w['reasons']}" for w in agg["wrong"]]]
    return "\n".join(L) + "\n"


def write_json_md(agg: dict[str, Any], md_text: str, out: Path, results: list[Any] | None = None) -> tuple[Path, Path]:
    out.parent.mkdir(parents=True, exist_ok=True)
    js = out.with_suffix(".json")
    js.write_text(json.dumps({"aggregate": agg, "results": [asdict(r) for r in results] if results else None}, indent=2, default=str))
    md = out.with_suffix(".md")
    md.write_text(md_text)
    return md, js


__all__ = ["EXEC_THRESHOLDS", "REPO", "RegressionResult", "aggregate_regression", "render_classifier", "render_regression", "render_repairs",
           "run_classifier_benchmark", "run_regression_benchmark", "run_repair_benchmark", "write_json_md"]
