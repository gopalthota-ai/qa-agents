"""Fix verification (plan §8): a defect is VERIFIED only when the checks that found it run again on the fixing commit, in the sandbox, and
pass with VERIFIED evidence bound to that commit's manifest, and the regression selection for the fix passes too. Otherwise it is REOPENED.
The fix is checked out in a temporary worktree; the product's own working tree is never touched."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import Field

from execution.defect_store import DefectError, DefectStore
from execution.verifier import verify
from intelligence.service import IntelligenceService
from plugins._sdk import Bundle, docker_available, get_plugin
from qa_core.kernel import build_kernel
from qa_core.schemas import ExecutionResult, StepStatus
from qa_core.schemas.common import QAModel, now
from qa_core.security.redact import redact

from .automation_workflow import (
    SUT_PLUGINS,
    AutomationOptions,
    _execute,
    build_plan,
    ensure_service,
    run_automation,
    write_report,
)
from .change_workflow import run_change_workflow


class FixVerification(QAModel):
    defect_id: str
    fix_ref: str
    fix_sha: str
    outcome: str = "ERROR"                     # VERIFIED | REOPENED | ERROR
    reproduction: list[dict[str, Any]] = Field(default_factory=list)   # {test_id, status, verdict, message}
    regression: dict[str, Any] = Field(default_factory=dict)
    job_ids: list[str] = Field(default_factory=list)
    report_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    verified_at: str = Field(default_factory=lambda: now().isoformat())


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False, timeout=300)


def verify_fix(svc: IntelligenceService, defect_id: str, fix_ref: str, *, by: str, environment_id: str = "test-01", gateway=None,
               progress=None, keep: bool = False) -> FixVerification:
    log = progress or (lambda _m: None)
    store = DefectStore(svc.workspace)
    d = store.get(defect_id)
    root = svc.repo_root(d.product_id)
    fix_sha = _git(root, "rev-parse", "--verify", f"{fix_ref}^{{commit}}").stdout.strip()
    if not fix_sha:
        raise DefectError(f"unknown fix ref {fix_ref!r}")
    if not d.repro.get("plugin"):
        raise DefectError(f"{defect_id} has no reproduction recipe (it was not drafted by an execution run)")
    if d.status in ("approved", "filed", "reopened"):
        d = store.transition(defect_id, "fix_proposed", by=by, note=f"fix {fix_ref} ({fix_sha[:10]})", fix_ref=fix_sha)
    elif d.status != "fix_proposed":
        raise DefectError(f"{defect_id} is {d.status}; approve it before verifying a fix")
    fv = FixVerification(defect_id=defect_id, fix_ref=fix_ref, fix_sha=fix_sha)
    if not docker_available():
        fv.notes.append("docker unavailable: nothing executed; the defect stays fix_proposed")
        return fv
    wt = svc.workspace / "fixes" / f"{defect_id}-{fix_sha[:8]}"
    tmp_pid = f"{d.product_id}@fix-{fix_sha[:8]}"
    if wt.exists():
        _git(root, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    w = _git(root, "worktree", "add", "--detach", str(wt), fix_sha)
    if w.returncode != 0:
        raise DefectError(f"worktree failed: {w.stderr.strip()[:300]}")
    out_dir = svc.workspace / "products" / d.product_id / "fixes" / defect_id
    try:
        svc.register(tmp_pid, wt)
        for k, v in svc.product_config(d.product_id).items():
            svc.set_product_config(tmp_pid, k, v)
        svc.onboard(wt, product_id=tmp_pid)
        base = d.head_sha if d.head_sha and _git(root, "merge-base", "--is-ancestor", d.head_sha, fix_sha).returncode == 0 else f"{fix_sha}~1"
        log(f"change {base[:10]}..{fix_sha[:10]}")
        pkg = run_change_workflow(svc, tmp_pid, base, fix_sha, profile="quick", gateway=gateway, title=f"fix for {defect_id}")
        snap = svc.store.snapshot(pkg.changeset.head_snapshot_id) if pkg.changeset.head_snapshot_id else svc.latest(tmp_pid)
        kernel = build_kernel(svc.workspace / "kernel")
        env = kernel.ctx.environments.get(environment_id)
        plan = build_plan(svc, pkg, snap, wt, audit=kernel.ctx.audit)
        plan["head_sha"] = fix_sha
        pid = d.repro["plugin"]
        plugin = get_plugin(pid)
        det = plugin.discover(wt)
        if d.repro.get("files") and pid in ("pytest", "vitest", "playwright"):
            bundle = Bundle(files=dict(d.repro["files"]), tests=dict(d.repro.get("tests") or {}), selection=list(d.repro.get("selection") or []))
        else:
            bundle = plugin.generate({**plan, "selection": list(d.repro.get("selection") or [])}, det.conventions, "skeleton")
            if d.repro.get("selection"):
                bundle.selection = list(d.repro["selection"])
        plan_p = {**plan, "selection": bundle.selection}
        if pid in SUT_PLUGINS:
            why = ensure_service(plan, wt, audit=kernel.ctx.audit)
            if why:
                raise RuntimeError(why)
            plan_p["service"] = plan["service"]
        prep = plugin.prepare(env, plan_p)
        if not prep.ok:
            raise RuntimeError("prepare failed: " + "; ".join(prep.messages)[:400])
        opts = AutomationOptions(environment_id=environment_id, approve_disruptive_by=by if plugin.meta.permissions.safety_class.value != "benign" else None)
        log(f"re-running the reproduction ({pid}) on {fix_sha[:10]}")
        results, job = _execute(kernel, plugin, bundle, env, pkg, wt, plan_p, log, approvals={}, opts=opts)
        fv.job_ids.append(job.id)
        evs = kernel.ctx.evidence.for_job(job.id)
        wanted = set(d.test_ids)
        checked: list[ExecutionResult] = []
        for r in results:
            if r.test_id in wanted:
                r.verifier_verdict = verify(r, evs, kernel.ctx.evidence.read, None).verdict
                r.capability_ids, r.node_ids = list(d.capability_ids), [r.test_id] if r.test_id.startswith("test:") else []
                checked.append(r)
        fv.reproduction = [{"test_id": r.test_id, "status": r.status.value, "verdict": r.verifier_verdict, "message": redact(r.message)[:300]} for r in checked]
        missing = sorted(wanted - {r.test_id for r in checked})
        if missing:
            fv.notes.append(f"{len(missing)} failing check(s) did not run on the fix: {missing[:3]}")
        repro_ok = bool(checked) and not missing and all(r.status == StepStatus.PASS and r.verifier_verdict == "VERIFIED" for r in checked)
        # the fix's own regression selection
        log("regression selection for the fix")
        er = run_automation(svc, pkg, AutomationOptions(environment_id=environment_id, plugins=["pytest", "vitest"], include_regression=True, repair=False,
                                                       profile="quick"), gateway=gateway, progress=log)
        regress = [r for r in er.results if r.test_id.startswith("test:") and "qa_generated" not in r.test_id]
        failed = [r.test_id for r in regress if r.status in (StepStatus.FAIL, StepStatus.ERROR)]
        fv.regression = {"executed": len(regress), "failed": failed[:20], "report_id": er.id}
        # both reports are evidence bound to the fix commit: the release workflow can use them
        from qa_core.schemas import ExecutionReport

        repro_rep = ExecutionReport(product_id=d.product_id, package_run_id=pkg.run_id, environment_id=environment_id, profile="quick", mode="skeleton", results=checked,
                                    notes=[f"fix verification of {defect_id} on {fix_sha[:10]}"])
        er.product_id = d.product_id
        for rep in (repro_rep, er):
            write_report(rep, out_dir)
            fv.report_ids.append(rep.id)
        ok = repro_ok and not failed and bool(regress or not er.results)
        fv.outcome = "VERIFIED" if ok else "REOPENED"
        why = ("reproduction passes with verified evidence and regression is green" if ok else
               "; ".join(x for x in [None if repro_ok else "reproduction still fails or is unverified", f"{len(failed)} regression failure(s)" if failed else None] if x))
        store.transition(defect_id, "verified" if ok else "reopened", by=by, note=f"{fix_sha[:10]}: {why}", fix_verification=fv.model_dump(mode="json"))
    except Exception as e:  # noqa: BLE001 - an infrastructure failure leaves the defect fix_proposed, never verified
        fv.outcome = "ERROR"
        fv.notes.append(f"{type(e).__name__}: {str(e)[:400]}")
    finally:
        if not keep:
            _git(root, "worktree", "remove", "--force", str(wt))
            shutil.rmtree(wt, ignore_errors=True)
            _git(root, "worktree", "prune")
            svc.unregister(tmp_pid)
    return fv
