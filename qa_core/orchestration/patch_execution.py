"""Patch-driven workflow, executable: apply a fix to every target release branch in its own git worktree, then run the change workflow
(impact against that branch's own snapshot) and the regression suite per version in the kernel. A conflict is a result, not a crash:
`patch:<target>::apply` FAIL names the conflicting files and that version is reported as RESOLVE_CONFLICT. Everything that executes runs
in the sandbox; the git operations are host-side analysis steps recorded in the audit log."""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import Field

from intelligence.service import IntelligenceService
from qa_core.kernel.bootstrap import build_kernel
from qa_core.schemas import ExecutionResult, StepStatus
from qa_core.schemas.common import QAModel, new_id, now

from .automation_workflow import AutomationOptions, run_automation, write_report
from .change_workflow import run_change_workflow
from .package import write_package

APPLY_RESULT_JOB = "host:git"


@dataclass
class PatchOptions:
    targets: list[str]                       # release branches / refs the fix must land on
    base_ref: str = "origin/main"            # the fix is base_ref..head_ref (commits) or base_ref..working tree (diff)
    head_ref: str | None = None
    environment_id: str = "local-dev"
    profile: str = "patch"
    mode: str = "skeleton"
    plugins: list[str] = field(default_factory=lambda: ["pytest", "vitest"])
    execute: bool = True
    keep: bool = False                       # keep worktrees and temporary product registrations for inspection
    title: str = ""


class PatchVersionReport(QAModel):
    target: str
    target_sha: str
    product_id: str                          # temporary product registration for the worktree
    method: str                              # cherry-pick | apply
    applied: bool
    conflicts: list[str] = Field(default_factory=list)
    applied_sha: str | None = None
    package_run_id: str | None = None
    execution_report_id: str | None = None
    impacted: int = 0
    regression_selected: int = 0
    results: dict[str, int] = Field(default_factory=dict)
    gates: dict[str, str] = Field(default_factory=dict)
    release_decision: str | None = None
    recommendation: str = "PLANNED"          # SHIP | HOLD | RESOLVE_CONFLICT | PLANNED | ERROR
    notes: list[str] = Field(default_factory=list)


class PatchReport(QAModel):
    id: str = Field(default_factory=lambda: new_id("patch"))
    product_id: str
    base_ref: str
    head_ref: str | None
    commits: list[str] = Field(default_factory=list)
    generated_at: str = Field(default_factory=lambda: now().isoformat())
    versions: list[PatchVersionReport] = Field(default_factory=list)
    results: list[ExecutionResult] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _run(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=qa@qa-agents.local", "-c", "user.name=qa-agents", *args],
                          capture_output=True, text=True, input=stdin, timeout=300, check=False)


def _slug(ref: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", ref).strip("-") or "ref"


def _conflicts(wt: Path, stderr: str = "") -> list[str]:
    unmerged = [p for p in _run(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() if p.strip()]
    if unmerged:
        return sorted(set(unmerged))
    return sorted({m.group(1) for m in re.finditer(r"(?:patch failed|CONFLICT.*?in|error: )\s*([\w./-]+\.[A-Za-z0-9]+)", stderr)})


def apply_fix(root: Path, wt: Path, *, base_ref: str, head_ref: str | None, commits: list[str], title: str) -> tuple[bool, str, list[str], str | None, str]:
    """Land the fix in the worktree: cherry-pick the commits, or 3-way apply the working-tree diff. Returns (applied, method, conflicts, sha, log)."""
    if commits:
        r = _run(wt, "cherry-pick", "-x", "--allow-empty", *commits)
        if r.returncode != 0:
            conflicts = _conflicts(wt, r.stderr + r.stdout)
            _run(wt, "cherry-pick", "--abort")
            return False, "cherry-pick", conflicts, None, (r.stderr + r.stdout)[-2000:]
        return True, "cherry-pick", [], _run(wt, "rev-parse", "HEAD").stdout.strip(), r.stdout[-2000:]
    diff = _run(root, "diff", "--binary", base_ref).stdout
    if not diff.strip():
        return False, "apply", [], None, "empty diff: nothing to apply"
    r = _run(wt, "apply", "--3way", "--index", "-", stdin=diff)
    if r.returncode != 0:
        conflicts = _conflicts(wt, r.stderr + r.stdout)
        return False, "apply", conflicts, None, (r.stderr + r.stdout)[-2000:]
    c = _run(wt, "commit", "-q", "-m", f"patch: {title or 'working tree fix'}")
    if c.returncode != 0:
        return False, "apply", [], None, (c.stderr + c.stdout)[-2000:]
    return True, "apply", [], _run(wt, "rev-parse", "HEAD").stdout.strip(), r.stdout[-2000:]


def run_patch(svc: IntelligenceService, product_id: str, opts: PatchOptions, gateway=None, progress=None) -> PatchReport:
    svc.require_code(product_id, "A patch workflow")
    log = progress or (lambda _m: None)
    root = svc.repo_root(product_id)
    kernel = build_kernel(svc.workspace / "kernel", with_docker=False)
    audit = kernel.ctx.audit
    rep = PatchReport(product_id=product_id, base_ref=opts.base_ref, head_ref=opts.head_ref)
    if opts.head_ref:
        rep.commits = [c for c in _run(root, "rev-list", "--reverse", f"{opts.base_ref}..{opts.head_ref}").stdout.splitlines() if c.strip()]
        if not rep.commits:
            rep.notes.append(f"no commits in {opts.base_ref}..{opts.head_ref}")
    wt_root = svc.workspace / "patches" / rep.id
    wt_root.mkdir(parents=True, exist_ok=True)
    for target in opts.targets:
        sha = _run(root, "rev-parse", "--verify", f"{target}^{{commit}}").stdout.strip()
        slug = _slug(target)
        tmp_pid = f"{product_id}@{slug}"
        v = PatchVersionReport(target=target, target_sha=sha or "?", product_id=tmp_pid, method="cherry-pick" if rep.commits else "apply", applied=False)
        rep.versions.append(v)
        if not sha:
            v.recommendation, v.notes = "ERROR", [f"unknown ref {target!r}"]
            rep.results.append(ExecutionResult(job_id=APPLY_RESULT_JOB, test_id=f"patch:{target}::apply", status=StepStatus.ERROR, message=v.notes[0]))
            continue
        wt = wt_root / slug
        log(f"{target}: worktree at {sha[:10]}")
        w = _run(root, "worktree", "add", "--detach", str(wt), sha)
        if w.returncode != 0:
            v.recommendation, v.notes = "ERROR", [f"worktree failed: {w.stderr.strip()[:300]}"]
            rep.results.append(ExecutionResult(job_id=APPLY_RESULT_JOB, test_id=f"patch:{target}::apply", status=StepStatus.ERROR, message=v.notes[0]))
            continue
        try:
            applied, method, conflicts, applied_sha, out = apply_fix(root, wt, base_ref=opts.base_ref, head_ref=opts.head_ref, commits=rep.commits, title=opts.title)
            v.method, v.applied, v.conflicts, v.applied_sha = method, applied, conflicts, applied_sha
            audit.record("patch-workflow", f"patch.{method}", f"{product_id}:{target}", applied=applied, conflicts=conflicts, commits=rep.commits[:20])
            if not applied:
                v.recommendation = "RESOLVE_CONFLICT" if conflicts else "ERROR"
                msg = (f"{method} conflicts on {target} in: " + ", ".join(conflicts)) if conflicts else f"{method} failed on {target}: {out.strip()[-400:]}"
                v.notes.append(msg)
                rep.results.append(ExecutionResult(job_id=APPLY_RESULT_JOB, test_id=f"patch:{target}::apply", status=StepStatus.FAIL, message=msg))
                log(f"{target}: {msg}")
                continue
            rep.results.append(ExecutionResult(job_id=APPLY_RESULT_JOB, test_id=f"patch:{target}::apply", status=StepStatus.PASS,
                                               message=f"{method} applied cleanly on {target} ({len(rep.commits) or 1} change(s)) -> {applied_sha[:10]}"))
            # the branch's own snapshot: impact, applicability and regression decisions are per version, never inherited from main
            log(f"{target}: indexing patched tree")
            svc.register(tmp_pid, wt, branch=target)
            for key, val in svc.product_config(product_id).items():
                svc.set_product_config(tmp_pid, key, val)
            svc.onboard(wt, product_id=tmp_pid)
            pkg = run_change_workflow(svc, tmp_pid, sha, None, profile=opts.profile if opts.profile != "patch" else "quick", gateway=gateway,
                                      title=opts.title or f"patch onto {target}", workflow="patch", target_versions=[target])
            v.package_run_id = pkg.run_id
            v.impacted = len(pkg.impact_summary.get("impacted", []))
            v.regression_selected = len(pkg.regression.selected)
            write_package(pkg, svc.workspace / "products" / product_id / "patches" / rep.id / slug)
            aopts = AutomationOptions(environment_id=opts.environment_id, profile="quick", mode=opts.mode, plugins=list(opts.plugins), include_regression=True,
                                      repair=False, execute=opts.execute)
            log(f"{target}: regression ({v.regression_selected} selected) and generated tests")
            er = run_automation(svc, pkg, aopts, gateway=gateway, progress=lambda m, t=target: log(f"{t}: {m}"))
            write_report(er, svc.workspace / "products" / product_id / "patches" / rep.id / slug)
            v.execution_report_id = er.id
            v.results = {"results": len(er.results), "passed": er.metrics.get("passed", 0), "failed": er.metrics.get("failed", 0), "errors": er.metrics.get("errors", 0),
                         "executed": er.metrics.get("executed_total", 0)}
            v.gates = {g.gate_id: g.state.value for g in er.gates}
            v.release_decision = er.release.decision if er.release else None
            for r in er.results:
                rep.results.append(r.model_copy(update={"test_id": f"patch:{target}::{r.test_id}"}))
            if not opts.execute or not v.results["executed"]:
                v.recommendation = "PLANNED"
                v.notes.append("nothing executed (execution disabled or docker unavailable): gates are NOT_RUN")
            elif v.release_decision == "RELEASE" and not v.results["failed"] and not v.results["errors"]:
                v.recommendation = "SHIP"
            else:
                v.recommendation = "HOLD"
                v.notes.append(f"release decision {v.release_decision}; {v.results['failed']} failed, {v.results['errors']} errors")
        except Exception as e:  # noqa: BLE001 - one version failing must not hide the others
            v.recommendation = "ERROR"
            v.notes.append(f"{type(e).__name__}: {str(e)[:400]}")
            rep.results.append(ExecutionResult(job_id=APPLY_RESULT_JOB, test_id=f"patch:{target}::workflow", status=StepStatus.ERROR, message=v.notes[-1]))
        finally:
            if not opts.keep:
                _run(root, "worktree", "remove", "--force", str(wt))
                shutil.rmtree(wt, ignore_errors=True)
                svc.unregister(tmp_pid)
    if not opts.keep:
        _run(root, "worktree", "prune")
        shutil.rmtree(wt_root, ignore_errors=True)
    if rep.commits:
        rep.notes.append(f"{len(rep.commits)} commit(s) cherry-picked per target: " + ", ".join(c[:10] for c in rep.commits[:8]))
    else:
        rep.notes.append(f"working-tree diff against {opts.base_ref} applied (3-way) per target")
    return rep


def render_patch_report(rep: PatchReport) -> str:
    L = [f"# Patch report `{rep.id}`", "", f"product `{rep.product_id}` · fix `{rep.base_ref}..{rep.head_ref or 'working tree'}` · {rep.generated_at[:19]}Z", ""]
    L += ["| target | applied | impacted | regression selected | executed | passed | failed | release | recommendation |", "|---|---|---|---|---|---|---|---|---|"]
    for v in rep.versions:
        L.append(f"| `{v.target}` @ {v.target_sha[:8]} | {'yes (' + v.method + ')' if v.applied else 'NO: ' + ', '.join(v.conflicts[:4]) if v.conflicts else 'no'} | {v.impacted} | "
                 f"{v.regression_selected} | {v.results.get('executed', 0)} | {v.results.get('passed', 0)} | {v.results.get('failed', 0)} | {v.release_decision or '-'} | **{v.recommendation}** |")
    L.append("")
    for v in rep.versions:
        if v.notes or v.gates:
            L.append(f"## `{v.target}`")
            L += [f"- {n}" for n in v.notes]
            if v.gates:
                L.append("- gates: " + ", ".join(f"{k}={s}" for k, s in sorted(v.gates.items())))
            L.append("")
    if rep.notes:
        L += ["## Notes", *[f"- {n}" for n in rep.notes], ""]
    return "\n".join(L)


def write_patch_report(rep: PatchReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md, js = out_dir / f"{rep.id}.md", out_dir / f"{rep.id}.json"
    md.write_text(render_patch_report(rep))
    js.write_text(rep.model_dump_json(indent=1))
    return md, js


__all__: list[Any] = ["PatchOptions", "PatchReport", "PatchVersionReport", "apply_fix", "render_patch_report", "run_patch", "write_patch_report"]
