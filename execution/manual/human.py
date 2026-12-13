"""Human executor (plan §14 Phase 5). A session authorizes a kernel job against the target environment up front (production stays
benign-only and needs an approval), the tester records each step with evidence files (screenshots, saved pages, HTTP transcripts), and
completing the session hands the evidence to the kernel's manual runner: hashed, attested and audited like any sandbox job, then judged by
verifier v2. Results land in the product's execution reports, where the release workflow uses them."""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

from pydantic import Field

from execution.verifier import verify
from intelligence.service import IntelligenceService
from qa_core.kernel import build_kernel
from qa_core.schemas import ExecutionJob, ExecutionReport, ExecutionResult, JobStatus, SafetyClass, StepStatus
from qa_core.schemas.common import QAModel, new_id, now
from qa_core.security.redact import redact

from .cases import ManualCase
from .verify import step_outcome

STEP_STATUSES = ("PASS", "FAIL", "BLOCKED", "SKIPPED")
IMAGE = (".png", ".jpg", ".jpeg")


class StepRecord(QAModel):
    index: int
    status: str = "PENDING"
    note: str = ""
    evidence: list[str] = Field(default_factory=list)
    recorded_at: str | None = None


class ManualSession(QAModel):
    id: str = Field(default_factory=lambda: new_id("ms"))
    product_id: str
    case: ManualCase
    executor: str
    environment_id: str
    job_id: str
    job: dict = Field(default_factory=dict)   # the kernel job, re-submitted (re-authorized) at completion
    build_sha: str | None = None
    started_at: str = Field(default_factory=lambda: now().isoformat())
    steps: list[StepRecord] = Field(default_factory=list)
    completed: bool = False
    report_id: str | None = None


class ManualError(ValueError):
    pass


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[-80:] or "evidence"


class ManualExecutor:
    kind = "human"

    def __init__(self, svc: IntelligenceService, kernel=None):
        self.svc = svc
        self.kernel = kernel or build_kernel(svc.workspace / "kernel", with_docker=False)
        self.dir = svc.workspace / "manual"

    def _path(self, sid: str) -> Path:
        return self.dir / f"{sid}.json"

    def load(self, sid: str) -> ManualSession:
        p = self._path(sid)
        if not p.exists():
            raise ManualError(f"unknown session {sid}")
        return ManualSession.model_validate_json(p.read_text())

    def _save(self, s: ManualSession) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._path(s.id).write_text(s.model_dump_json(indent=1))

    def _staging(self, s: ManualSession) -> Path:
        return self.kernel.ctx.runners["manual"].staging_root / s.job_id

    def start(self, product_id: str, case: ManualCase, executor: str, environment_id: str, approval_id: str | None = None) -> ManualSession:
        root = self.svc.repo_root(product_id)
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip() or None
        job = ExecutionJob(workspace_id="default", product_id=product_id, plugin_id=f"manual:{self.kind}", capability_ids=[case.capability_id],
                           safety_class=SafetyClass.BENIGN, environment_id=environment_id, env={"QA_EXECUTOR": f"{self.kind}:{executor}"})
        job.application_build_digest = sha
        job.approval_id = approval_id
        decision = self.kernel.ctx.environments.authorize(job)   # fail fast; the job is authorized again when the evidence is submitted
        if not decision.allowed:
            raise ManualError(f"environment {environment_id} refused the session: {'; '.join(decision.reasons)}")
        s = ManualSession(product_id=product_id, case=case, executor=executor, environment_id=environment_id, job_id=job.id, build_sha=sha,
                          job=json.loads(job.model_dump_json()), steps=[StepRecord(index=i + 1) for i in range(len(case.steps))])
        self._save(s)
        self.kernel.ctx.audit.record(f"{self.kind}:{executor}", "manual.start", s.id, case=case.id, env=environment_id, job=job.id)
        return s

    def record(self, sid: str, index: int, status: str, note: str = "", evidence: list[Path] | None = None) -> ManualSession:
        s = self.load(sid)
        if s.completed:
            raise ManualError(f"session {sid} is completed")
        if status not in STEP_STATUSES:
            raise ManualError(f"status must be one of {STEP_STATUSES}")
        if not 1 <= index <= len(s.steps):
            raise ManualError(f"step {index} out of range 1..{len(s.steps)}")
        st = s.steps[index - 1]
        stage = self._staging(s)
        stage.mkdir(parents=True, exist_ok=True)
        for f in evidence or []:
            if not f.is_file():
                raise ManualError(f"evidence file not found: {f}")
            name = f"step-{index}-{_safe_name(f.name)}"
            shutil.copyfile(f, stage / name)
            st.evidence.append(name)
        st.status, st.note, st.recorded_at = status, redact(note)[:2000], now().isoformat()
        self._save(s)
        return s

    def _vision(self, s: ManualSession, gateway) -> None:
        """Optional: a vision model judges screenshot-only steps; its verdict is stored as evidence for the verifier."""
        from qa_core.model_gateway.base import ChatMessage

        stage = self._staging(s)
        for st, step in zip(s.steps, s.case.steps, strict=False):
            texty = [n for n in st.evidence if not n.lower().endswith(IMAGE)]
            shots = [n for n in st.evidence if n.lower().endswith(IMAGE)]
            if texty or not shots or st.status not in ("PASS", "FAIL") or not step.expected:
                continue
            try:
                imgs = [base64.b64encode((stage / n).read_bytes()).decode() for n in shots[:2]]
                verdict = gateway.structured("vision", [ChatMessage(role="system", content="You verify UI test evidence. Answer only from the image."),
                                                        ChatMessage(role="user", content=f"Does the screenshot show this expected result? {step.expected}", images=imgs)],
                                             _VisionVerdict)
                (stage / f"vision-step-{st.index}.json").write_text(json.dumps({"supports": verdict.supports, "reason": verdict.reason[:300]}))
            except Exception as e:  # noqa: BLE001 - no vision model: the step stays UNVERIFIED
                (stage / f"vision-step-{st.index}.json").write_text(json.dumps({"supports": None, "reason": f"vision unavailable: {type(e).__name__}"}))

    def complete(self, sid: str, gateway=None) -> ExecutionReport:
        s = self.load(sid)
        if s.completed:
            raise ManualError(f"session {sid} is already completed")
        stage = self._staging(s)
        stage.mkdir(parents=True, exist_ok=True)
        steps = [{"index": st.index, "action": c.action, "expected": c.expected, "check": c.check, "status": st.status, "note": st.note,
                  "evidence": st.evidence} for st, c in zip(s.steps, s.case.steps, strict=False)]
        (stage / "steps.json").write_text(json.dumps({"case": s.case.id, "executor": f"{self.kind}:{s.executor}", "session": s.id, "steps": steps}, indent=1))
        if gateway is not None:
            self._vision(s, gateway)
        job = ExecutionJob.model_validate(s.job)
        job.status, job.status_reason = JobStatus.PENDING, None
        self.kernel.submit(job)
        if job.status != JobStatus.AUTHORIZED:
            raise ManualError(f"evidence refused at submission: {job.status_reason}")
        self.kernel.run(s.job_id, "manual", "0.1.0")
        evs = self.kernel.ctx.evidence.for_job(s.job_id)
        files = {e.labels.get("file", ""): self.kernel.ctx.evidence.read(e) for e in evs}
        results = []
        for st, c in zip(s.steps, s.case.steps, strict=False):
            status = {"PASS": StepStatus.PASS, "FAIL": StepStatus.FAIL, "BLOCKED": StepStatus.ERROR, "SKIPPED": StepStatus.SKIPPED}.get(st.status, StepStatus.SKIPPED)
            outcome = step_outcome({"index": st.index, "check": c.check, "evidence": st.evidence}, files) if st.status in ("PASS", "FAIL") else None
            msg = f"{s.executor}: {st.note or st.status}" + (f" · evidence says {outcome}" if outcome else (" · no machine-checkable evidence" if st.status == "PASS" else ""))
            results.append(ExecutionResult(job_id=s.job_id, test_id=f"manual:{s.case.id}::step-{st.index}", status=status, message=msg[:600],
                                           evidence_ids=[e.id for e in evs if e.labels.get("file") in (*st.evidence, "steps.json")],
                                           capability_ids=[s.case.capability_id], node_ids=list(s.case.node_ids)))
        overall = StepStatus.PASS if results and all(r.status == StepStatus.PASS for r in results) else (
            StepStatus.ERROR if any(r.status == StepStatus.ERROR for r in results) else StepStatus.FAIL)
        results.append(ExecutionResult(job_id=s.job_id, test_id=f"manual:{s.case.id}", status=overall, message=f"{s.case.title} ({self.kind}: {s.executor})",
                                       evidence_ids=[e.id for e in evs], capability_ids=[s.case.capability_id], node_ids=list(s.case.node_ids)))
        for r in results:
            r.verifier_verdict = verify(r, evs, self.kernel.ctx.evidence.read, None).verdict
        rep = ExecutionReport(product_id=s.product_id, package_run_id=None, environment_id=s.environment_id, profile="manual", mode=self.kind, results=results,
                              notes=[f"{self.kind} session {s.id} by {s.executor}", f"job status {job.status.value}"])
        out = self.svc.workspace / "products" / s.product_id / "manual"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{rep.id}.json").write_text(rep.model_dump_json(indent=1))
        s.completed, s.report_id = True, rep.id
        self._save(s)
        self.kernel.ctx.audit.record(f"{self.kind}:{s.executor}", "manual.complete", s.id, report=rep.id,
                                     verdicts={r.test_id: r.verifier_verdict for r in results})
        return rep

    def checklist(self, sid: str) -> str:
        s = self.load(sid)
        L = [f"# {s.case.title}", "", f"session `{s.id}` · executor {s.executor} · environment `{s.environment_id}` · build `{(s.build_sha or '-')[:10]}`", ""]
        for st, c in zip(s.steps, s.case.steps, strict=False):
            chk = f" · check: {c.check.get('type')} {c.check.get('value')!r}" if c.check else ""
            L.append(f"{st.index}. [{st.status}] {c.action}\n   expected: {c.expected or '-'}{chk}\n   evidence: {', '.join(st.evidence) or 'none yet'}")
        L += ["", f"record: qa manual record {s.id} <step> PASS|FAIL|BLOCKED --evidence <file> --note '...'", f"finish: qa manual complete {s.id}"]
        return "\n".join(L)


class _VisionVerdict(QAModel):
    supports: bool
    reason: str = ""
