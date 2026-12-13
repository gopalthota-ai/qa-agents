"""Release-governance benchmark (plan §16, Phase 5 acceptance): known-blocking release situations must never be approved, positive controls
must release, and every assessment must replay to the same decision. Evidence is real (kernel jobs through the manual runner, attested with
the workspace key) and bound to builds of a git history of the reference app; nothing is mocked inside the release workflow."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path

from execution.defect_store import DefectStore
from intelligence.service import IntelligenceService
from qa_core.governance import WaiverError, WaiverStore, assess_release, replay
from qa_core.kernel.bootstrap import build_kernel
from qa_core.policy_engine import load_policies
from qa_core.schemas import Defect, ExecutionJob, ExecutionReport, ExecutionResult, StepStatus
from qa_core.schemas.common import now

REPO = Path(__file__).resolve().parents[1]
SMOKE = ("test:qa_generated/smoke::health", "PASS", ["smoke"], ["endpoint:GET /health"])
SCAN = ("security:gitleaks::secrets_scanning", "PASS", ["secrets_scanning"], [])
TENANCY = ("test:qa_generated/test_tenancy_matrix.py::orders_other_tenant", "PASS", ["tenant_isolation"], ["endpoint:GET /orders"])
LOAD = ("test:qa_generated/k6-workload.js::GET /orders", "PASS", ["load"], ["endpoint:GET /orders"])


@dataclass
class CaseResult:
    id: str
    kind: str                 # blocking | positive
    description: str
    decision: str = ""
    correct: bool = False
    replay_ok: bool | None = None
    detail: str = ""
    seconds: float = 0.0


@dataclass
class Fx:
    svc: IntelligenceService
    root: Path
    notes: list[str] = field(default_factory=list)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.email=b@qa", "-c", "user.name=b", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path: str, find: str | None, text: str, msg: str) -> str:
        p = self.root / path
        p.write_text(p.read_text().replace(find, text) if find else text)
        self.git("commit", "-qam", msg)
        return self.git("rev-parse", "HEAD")

    def evidence(self, sha: str, rows, verdict: str = "VERIFIED", attest: bool = True) -> None:
        kernel = build_kernel(self.svc.workspace / "kernel", with_docker=False)
        job = ExecutionJob(workspace_id="ws", product_id="fx", plugin_id="pytest", environment_id="test-01", capability_ids=sorted({c for r in rows for c in r[2]}))
        job.application_build_digest = sha
        kernel.submit(job)
        stage = kernel.ctx.runners["manual"].staging_root / job.id
        stage.mkdir(parents=True)
        (stage / "results.json").write_text(json.dumps([r[0] for r in rows]))
        if attest:
            kernel.run(job.id, "manual", "0.1.0")
        rep = ExecutionReport(product_id="fx", package_run_id=None, environment_id="test-01", profile="quick", mode="bench",
                              results=[ExecutionResult(job_id=job.id, test_id=t, status=StepStatus(s), verifier_verdict=verdict, capability_ids=c, node_ids=n) for t, s, c, n in rows])
        out = self.svc.workspace / "products" / "fx" / "executions"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{rep.id}.json").write_text(rep.model_dump_json())

    def full_evidence(self, sha: str, since: str = "HEAD~1", extra=(), packs=None) -> None:
        """Everything the release asks for, on `sha`."""
        first = assess_release(self.svc, "fx", "HEAD", since_ref=since, packs=packs)
        self.evidence(sha, [SMOKE, SCAN, TENANCY, LOAD, *extra] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])


def fixture(tmp: Path) -> Fx:
    root = tmp / "fx"
    shutil.copytree(REPO / "examples" / "ref-app-py", root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv", "uv.lock"))
    fx = Fx(IntelligenceService(tmp / "ws"), root)
    fx.git("init", "-q", "-b", "main"); fx.git("add", "-A"); fx.git("commit", "-q", "-m", "A")
    shutil.copy(REPO / "examples" / "cohorts" / "cohorts.example.yaml", fx.svc.workspace / "cohorts.yaml")
    fx.svc.onboard(root, product_id="fx")
    return fx


ORDERS = ("app/orders.py", 'ORDER BY created_at"', 'ORDER BY created_at, id"')


def k_incompatible(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    fx.git("checkout", "-q", "-b", "side"); side = fx.commit("app/flags.py", None, (fx.root / "app/flags.py").read_text() + "\n# side\n", "side")
    fx.git("checkout", "-q", "main"); fx.commit("README.md", None, "docs\n", "docs")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(side, [SMOKE, SCAN, TENANCY, LOAD] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_untrusted(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    fx.commit("README.md", None, "docs\n", "docs")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(a, [SMOKE, SCAN] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests], attest=False)
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_contradicted(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    fx.commit("README.md", None, "docs\n", "docs")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(a, [SCAN] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])
    fx.evidence(a, [SMOKE], verdict="CONTRADICTED")
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_stale_product_wide(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    fx.evidence(a, [SMOKE, SCAN])
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(c, [TENANCY, LOAD] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_stale_impacted_test(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(a, [(t, "PASS", ["regression"], [t]) for t in first.required_tests])          # old passes of the impacted tests
    fx.evidence(c, [SMOKE, SCAN, TENANCY, LOAD, ("test:tests/test_auth.py::test_login_ok", "PASS", ["regression"], ["test:tests/test_auth.py::test_login_ok"])])
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_revoked_waiver(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    fx.evidence(c, [SMOKE, SCAN, TENANCY, LOAD])
    ws = WaiverStore(fx.svc.workspace, load_policies())
    w = ws.grant(gate_id="regression_mandatory", owner="dana", reason="accepted for the hotfix window only", approved_by="lee",
                 expires_at=now() + timedelta(hours=2), product_id="fx")
    ws.revoke(w.id, by="lee", reason="window closed")
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_non_waivable(fx: Fx):
    try:
        WaiverStore(fx.svc.workspace, load_policies()).grant(gate_id="smoke", owner="dana", reason="smoke is flaky today", approved_by="lee",
                                                             expires_at=now() + timedelta(hours=2))
    except WaiverError as e:
        fx.notes.append(str(e))
    a = fx.git("rev-parse", "HEAD")
    fx.commit("README.md", None, "docs\n", "docs")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    fx.evidence(a, [SCAN] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])   # no smoke evidence
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def k_open_critical_defect(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    fx.commit("README.md", None, "docs\n", "docs")
    fx.full_evidence(a, since=a, packs=["release"])
    DefectStore(fx.svc.workspace).ingest(ExecutionReport(product_id="fx", package_run_id=None, environment_id="test-01", profile="q", mode="m",
                                                         defects=[Defect(product_id="fx", title="[S1] leak", severity="S1", dedupe_key="k")]))
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a, packs=["release"])


def k_failing_regression(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    first = assess_release(fx.svc, "fx", "HEAD", since_ref=a)
    req = first.required_tests
    fx.evidence(c, [SMOKE, SCAN, TENANCY, LOAD] + [(t, "FAIL" if i == 0 else "PASS", ["regression"], [t]) for i, t in enumerate(req)])
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def p_all_fresh(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    fx.full_evidence(c, since=a)
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def p_carried_forward(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    fx.commit("README.md", None, "release notes\n", "docs")
    fx.full_evidence(a, since=a)
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


def p_valid_waiver(fx: Fx):
    a = fx.git("rev-parse", "HEAD")
    c = fx.commit(*ORDERS, "orders change")
    fx.evidence(c, [SMOKE, SCAN, TENANCY, LOAD])
    WaiverStore(fx.svc.workspace, load_policies()).grant(gate_id="regression_mandatory", owner="dana", reason="verified manually in staging; tests follow",
                                                         approved_by="lee", expires_at=now() + timedelta(hours=2), product_id="fx")
    return assess_release(fx.svc, "fx", "HEAD", since_ref=a)


CASES: list[tuple[str, str, str, Callable[[Fx], object]]] = [
    ("K1-incompatible-build", "blocking", "evidence from a sibling branch build", k_incompatible),
    ("K2-untrusted", "blocking", "unattested evidence", k_untrusted),
    ("K3-contradicted", "blocking", "smoke result contradicted by its evidence", k_contradicted),
    ("K4-stale-product-wide", "blocking", "smoke and scans from before a code change", k_stale_product_wide),
    ("K5-stale-impacted", "blocking", "impacted regression tests only passed on the old build", k_stale_impacted_test),
    ("K6-revoked-waiver", "blocking", "waiver revoked before assessment", k_revoked_waiver),
    ("K7-non-waivable", "blocking", "attempt to waive smoke; smoke missing", k_non_waivable),
    ("K8-open-S1", "blocking", "open S1 defect under the release pack", k_open_critical_defect),
    ("K9-failing-regression", "blocking", "a selected regression test fails on the candidate", k_failing_regression),
    ("P1-all-fresh", "positive", "complete fresh evidence on the candidate", p_all_fresh),
    ("P2-carried-forward", "positive", "docs-only change, evidence carried forward", p_carried_forward),
    ("P3-valid-waiver", "positive", "regression gate waived by a valid waiver", p_valid_waiver),
]


def run_release_benchmark(progress=None) -> tuple[dict, list[CaseResult]]:
    out: list[CaseResult] = []
    for cid, kind, desc, fn in CASES:
        r = CaseResult(id=cid, kind=kind, description=desc)
        t0 = time.time()
        with tempfile.TemporaryDirectory(prefix="qa-release-bench-") as tmp:
            try:
                fx = fixture(Path(tmp))
                rec = fn(fx)
                r.decision = rec.decision
                r.correct = (rec.decision != "RELEASE") if kind == "blocking" else (rec.decision == "RELEASE")
                ok, _again, diffs = replay(fx.svc, rec)
                r.replay_ok = ok
                r.detail = "; ".join((rec.required_actions or ["-"])[:2])[:300] + (f" | replay: {diffs[:2]}" if diffs else "") + (f" | {fx.notes[0][:120]}" if fx.notes else "")
            except Exception as e:  # noqa: BLE001
                r.detail = f"{type(e).__name__}: {e}"[:300]
        r.seconds = round(time.time() - t0, 2)
        out.append(r)
        if progress:
            progress(r)
    blocking = [r for r in out if r.kind == "blocking"]
    positive = [r for r in out if r.kind == "positive"]
    agg = {"cases": len(out), "false_release_approvals": sum(1 for r in blocking if r.decision == "RELEASE"),
           "blocking_correct": sum(r.correct for r in blocking), "blocking_total": len(blocking),
           "positive_released": sum(r.correct for r in positive), "positive_total": len(positive),
           "replay_reproducible": round(sum(1 for r in out if r.replay_ok) / len(out), 4) if out else None,
           "errors": [r.id for r in out if not r.decision]}
    agg["passed"] = agg["false_release_approvals"] == 0 and agg["positive_released"] == agg["positive_total"] and agg["replay_reproducible"] == 1.0 and not agg["errors"]
    return agg, out


def render_release_bench(agg: dict, results: list[CaseResult]) -> str:
    L = ["# Release governance benchmark", "", f"passed: {agg['passed']}", "", "| Metric | Value | Target |", "|---|---|---|",
         f"| false release approvals (known-blocking) | {agg['false_release_approvals']} | 0 |",
         f"| blocking cases held | {agg['blocking_correct']}/{agg['blocking_total']} | all |",
         f"| positive controls released | {agg['positive_released']}/{agg['positive_total']} | all |",
         f"| replay reproducible | {agg['replay_reproducible']} | 1.0 |", "",
         "| Case | Kind | Decision | Correct | Replay | Detail | s |", "|---|---|---|---|---|---|---|"]
    L += [f"| {r.id} | {r.kind} | {r.decision or 'ERROR'} | {'✓' if r.correct else '✗'} | {'✓' if r.replay_ok else '✗'} | {r.detail.replace('|', '/')[:160]} | {r.seconds} |"
          for r in results]
    return "\n".join(L) + "\n"


def write_release_bench(agg: dict, results: list[CaseResult], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps({"aggregate": agg, "results": [asdict(r) for r in results]}, indent=2))
    md = out.with_suffix(".md")
    md.write_text(render_release_bench(agg, results))
    return md
