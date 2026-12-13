"""Continuous workflow (plan §14 Phase 5): the scheduled loop that keeps the platform honest between changes.

1. Refresh the product graph (incremental) and report freshness.
2. Flakiness from history: a test that both passed and failed on the same build is flaky; each gets a QUARANTINE proposal with an owner
   (last author of the test file) and an expiry. Quarantine is a proposal: it never removes a test from a gate on its own.
3. Selection calibration (optional, `full_suite`): run the most recent change's regression selection and the full suite on the same build;
   failures the selection did not include are selection misses (escaped from selection).
4. Escaped defects: open defects whose failing tests were outside the selection of the run that should have caught them.
5. Selection tuning: when the measured false-negative rate exceeds the target, the product's excluded-test sample rate is raised
   (product config `regression.sample_rate`, read by the change workflow), recorded in the audit log."""
from __future__ import annotations

import subprocess
from collections import defaultdict
from pathlib import Path

from pydantic import Field

from execution.defect_store import OPEN, DefectStore
from intelligence.service import IntelligenceService
from qa_core.governance.freshness import load_results
from qa_core.kernel import build_kernel
from qa_core.schemas import StepStatus
from qa_core.schemas.common import QAModel, new_id, now

FN_TARGET = 0.05
MAX_SAMPLE_RATE = 0.30


class ContinuousReport(QAModel):
    id: str = Field(default_factory=lambda: new_id("cont"))
    product_id: str
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    snapshot: dict = Field(default_factory=dict)
    flaky: list[dict] = Field(default_factory=list)
    calibration: dict = Field(default_factory=dict)
    escaped_defects: list[dict] = Field(default_factory=list)
    tuning: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _owner(root: Path, test_id: str) -> str | None:
    path = test_id.split(":", 1)[-1].split("::", 1)[0]
    if not (root / path).exists():
        return None
    r = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%ae", "--", path], capture_output=True, text=True, check=False)
    return r.stdout.strip() or None


def flakiness(stored, root: Path, min_runs: int = 2) -> list[dict]:
    by_test: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    runs: dict[str, int] = defaultdict(int)
    for sr in stored:
        if not sr.trusted or sr.result.status not in (StepStatus.PASS, StepStatus.FAIL) or not sr.built_sha:
            continue
        by_test[sr.result.test_id][sr.built_sha].add(sr.result.status.value)
        runs[sr.result.test_id] += 1
    out = []
    for tid, builds in by_test.items():
        flips = [b for b, st in builds.items() if {"PASS", "FAIL"} <= st]
        if flips and runs[tid] >= min_runs:
            score = round(len(flips) / len(builds), 3)
            out.append({"test_id": tid, "runs": runs[tid], "builds": len(builds), "builds_with_both_outcomes": len(flips), "score": score,
                        "proposal": {"decision": "QUARANTINE", "owner": _owner(root, tid) or "unassigned", "expires_in_days": 14,
                                     "reason": f"passed and failed on the same build {len(flips)} time(s); investigate before it hides a real failure"}})
    return sorted(out, key=lambda x: -x["score"])


def run_continuous(svc: IntelligenceService, product_id: str, *, full_suite: bool = False, environment_id: str = "test-01", gateway=None,
                   progress=None, apply_tuning: bool = True) -> ContinuousReport:
    log = progress or (lambda _m: None)
    rep = ContinuousReport(product_id=product_id)
    root = svc.repo_root(product_id)
    log("refreshing the product graph")
    snap = svc.refresh(product_id)
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    rep.snapshot = {"id": snap.id, "sha": snap.sha, "head": head, "fresh": snap.sha == head, "files": snap.stats.get("files")}
    kernel = build_kernel(svc.workspace / "kernel", with_docker=False)
    trusted = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    stored = load_results(svc.workspace, product_id, kernel.ctx.evidence, trusted)
    rep.flaky = flakiness(stored, root)
    log(f"{len(stored)} stored result(s); {len(rep.flaky)} flaky test(s)")
    selected: set[str] = set()
    if full_suite:
        from .automation_workflow import AutomationOptions, run_automation, write_report
        from .change_workflow import run_change_workflow

        base = "HEAD~1" if subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD~1"], capture_output=True, check=False).returncode == 0 else "HEAD"
        pkg = run_change_workflow(svc, product_id, base, "HEAD", profile="quick", gateway=gateway, title="continuous calibration")
        selected = {t if t.startswith("test:") else f"test:{t}" for t in pkg.regression.selected}
        log(f"full suite on {head[:10]} against a selection of {len(selected)}")
        er = run_automation(svc, pkg, AutomationOptions(environment_id=environment_id, plugins=["pytest", "vitest"], include_regression=True, repair=False,
                                                       full_suite=True, profile="quick"), gateway=gateway, progress=log)
        write_report(er, svc.workspace / "products" / product_id / "continuous")
        failing = {r.test_id for r in er.results if r.status == StepStatus.FAIL and r.test_id.startswith("test:") and "qa_generated" not in r.test_id}
        missed = sorted(failing - selected)
        fn = round(len(missed) / len(failing), 4) if failing else 0.0
        rep.calibration = {"build": head, "selected": len(selected), "executed": len([r for r in er.results if r.test_id.startswith("test:")]),
                           "failing": len(failing), "missed_by_selection": missed[:50], "false_negative_rate": fn, "report_id": er.id,
                           "sample_rate": float((svc.product_config(product_id).get("regression") or {}).get("sample_rate", 0.05))}
        if fn > FN_TARGET:
            cur = rep.calibration["sample_rate"]
            new = round(min(MAX_SAMPLE_RATE, max(cur * 2, cur + 0.05)), 3)
            rep.tuning.append(f"selection false-negative rate {fn:.0%} > target {FN_TARGET:.0%}: excluded-test sample rate {cur:.0%} -> {new:.0%}")
            if apply_tuning and new != cur:
                svc.set_product_config(product_id, "regression", {**(svc.product_config(product_id).get("regression") or {}), "sample_rate": new})
                kernel.ctx.audit.record("continuous-workflow", "selection.tune", product_id, sample_rate_from=cur, sample_rate_to=new, fn_rate=fn)
        else:
            rep.tuning.append(f"selection false-negative rate {fn:.0%} within target {FN_TARGET:.0%}: no change")
    for d in DefectStore(svc.workspace).list(product_id, OPEN):
        outside = [t for t in d.test_ids if selected and t.startswith("test:") and t not in selected and "qa_generated" not in t]
        if outside:
            rep.escaped_defects.append({"defect_id": d.id, "severity": d.severity, "title": d.title, "tests_outside_selection": outside[:5]})
    if not full_suite:
        rep.notes.append("selection calibration skipped (run with --full-suite on a schedule to measure selection misses)")
    kernel.ctx.audit.record("continuous-workflow", "continuous.run", rep.id, product=product_id, flaky=len(rep.flaky), tuning=rep.tuning)
    return rep


def render_continuous(rep: ContinuousReport) -> str:
    L = [f"# Continuous quality `{rep.id}`", "", f"product `{rep.product_id}` · {rep.generated_at[:19]}Z", "",
         f"- graph snapshot {rep.snapshot.get('id')} at {str(rep.snapshot.get('sha'))[:10]} ({'fresh' if rep.snapshot.get('fresh') else 'behind HEAD'})"]
    if rep.calibration:
        c = rep.calibration
        L.append(f"- selection calibration on {c['build'][:10]}: {c['failing']} failing in the full suite, {len(c['missed_by_selection'])} outside the selection "
                 f"(FN {c['false_negative_rate']:.0%}, sample rate {c['sample_rate']:.0%})")
    L += [f"- tuning: {t}" for t in rep.tuning]
    L += ["", "## Flaky tests (quarantine proposals)", "", "| test | runs | builds with both outcomes | score | owner | expires |", "|---|---|---|---|---|---|"]
    L += [f"| `{f['test_id']}` | {f['runs']} | {f['builds_with_both_outcomes']} | {f['score']} | {f['proposal']['owner']} | {f['proposal']['expires_in_days']}d |"
          for f in rep.flaky] or ["| none | | | | | |"]
    if rep.escaped_defects:
        L += ["", "## Escaped from selection", *[f"- {e['defect_id']} [{e['severity']}] {e['title']}: {', '.join(e['tests_outside_selection'])}" for e in rep.escaped_defects]]
    L += ["", *[f"- {n}" for n in rep.notes]]
    return "\n".join(L)
