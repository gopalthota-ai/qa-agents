"""Execution coordinator: authorize → run in sandbox → collect evidence → manifest → attest → audit (plan §7)."""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from qa_core.schemas import (
    EvidenceKind,
    ExecutionJob,
    ExecutionManifest,
    JobStatus,
    now,
)

from .audit import AuditLog
from .environments import EnvironmentRegistry
from .evidence import EvidenceStore, RunnerIdentity, attest
from .runner import Runner, RunResult


@dataclass
class KernelContext:
    workspace_root: Path
    audit: AuditLog
    environments: EnvironmentRegistry
    evidence: EvidenceStore
    runner_identity: RunnerIdentity
    registry_version: str
    policy_version_hash: str
    runners: dict[str, Runner] = field(default_factory=dict)


EVIDENCE_BY_SUFFIX = {".json": EvidenceKind.RESULT, ".xml": EvidenceKind.REPORT, ".txt": EvidenceKind.LOG, ".log": EvidenceKind.LOG,
                      ".png": EvidenceKind.SCREENSHOT, ".jpg": EvidenceKind.SCREENSHOT, ".zip": EvidenceKind.TRACE, ".webm": EvidenceKind.TRACE,
                      ".html": EvidenceKind.REPORT, ".csv": EvidenceKind.RESULT}
MAX_EVIDENCE_BYTES = 50 * 1024 * 1024


class Coordinator:
    def __init__(self, ctx: KernelContext):
        self.ctx = ctx
        self._jobs: dict[str, ExecutionJob] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------------------------------
    def submit(self, job: ExecutionJob) -> ExecutionJob:
        decision = self.ctx.environments.authorize(job)
        if not decision.allowed:
            job.status, job.status_reason = JobStatus.REJECTED, "; ".join(decision.reasons)
        else:
            job.status = JobStatus.AUTHORIZED
            job.quota.egress_hosts = decision.effective_egress
            if decision.reasons:
                job.status_reason = "; ".join(decision.reasons)
        with self._lock:
            self._jobs[job.id] = job
            self._cancel[job.id] = threading.Event()
        self.ctx.audit.record("kernel", "job.submit", job.id, status=job.status, plugin=job.plugin_id,
                              env=job.environment_id, reason=job.status_reason)
        return job

    def cancel(self, job_id: str) -> None:
        ev = self._cancel.get(job_id)
        if ev:
            ev.set()
            self.ctx.audit.record("kernel", "job.cancel", job_id)

    def status(self, job_id: str) -> ExecutionJob:
        return self._jobs[job_id]

    def run(self, job_id: str, runner_name: str, plugin_version: str = "0.0.0") -> ExecutionJob:
        job = self._jobs[job_id]
        if job.status != JobStatus.AUTHORIZED:
            raise PermissionError(f"job {job.id} is {job.status}: {job.status_reason}")
        runner = self.ctx.runners[runner_name]
        cancel = self._cancel[job.id]
        # Under the workspace (not the system temp dir): Docker Desktop only shares user paths, and keeping
        # it here makes the work area auditable. World-writable so the non-root sandbox user can write results.
        workdir = self.ctx.workspace_root / "work" / job.id
        workdir.mkdir(parents=True, exist_ok=True)
        workdir.chmod(0o777)
        for rel, text in job.inputs.items():
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise ValueError(f"job input path escapes the work area: {rel}")
            dest = workdir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            dest.chmod(0o666)
        for d in workdir.rglob("*"):
            if d.is_dir():
                d.chmod(0o777)
        job.status, job.started_at = JobStatus.RUNNING, now()
        self.ctx.audit.record("kernel", "job.start", job.id, runner=runner_name, workdir=str(workdir))
        try:
            try:
                res = runner.run(job, workdir, job.quota.egress_hosts, cancel)
            except RuntimeError as e:  # runner preflight failures are recorded, never swallowed
                res = RunResult(exit_code=-1, stdout=b"", stderr=str(e).encode(), labels={"runner_error": "preflight"})
            if res.cancelled:
                job.status, job.status_reason = JobStatus.CANCELLED, "cancelled"
            elif res.timed_out:
                job.status, job.status_reason = JobStatus.TIMED_OUT, f"exceeded {job.quota.timeout_s}s"
            elif res.exit_code == 0:
                job.status = JobStatus.SUCCEEDED
            else:
                job.status, job.status_reason = JobStatus.FAILED, f"exit {res.exit_code}"
            hashes: list[str] = []
            for kind, data, name in ((EvidenceKind.LOG, res.stdout, "stdout"), (EvidenceKind.LOG, res.stderr, "stderr")):
                if data:
                    hashes.append(self.ctx.evidence.put(job.id, kind, data, job.plugin_id,
                                                        {"stream": name, **res.labels}).sha256)
            for p in sorted(workdir.glob("*")):
                if not p.is_file() or p.name.startswith("."):
                    continue
                kind = EVIDENCE_BY_SUFFIX.get(p.suffix.lower())
                if kind is None or p.stat().st_size > MAX_EVIDENCE_BYTES:
                    continue
                hashes.append(self.ctx.evidence.put(job.id, kind, p.read_bytes(), job.plugin_id, {"file": p.name, **res.labels}).sha256)
            for p in sorted((workdir / "artifacts").rglob("*")) if (workdir / "artifacts").is_dir() else []:
                kind = EVIDENCE_BY_SUFFIX.get(p.suffix.lower())
                if p.is_file() and kind is not None and p.stat().st_size <= MAX_EVIDENCE_BYTES:
                    hashes.append(self.ctx.evidence.put(job.id, kind, p.read_bytes(), job.plugin_id,
                                                        {"file": str(p.relative_to(workdir)), **res.labels}).sha256)
        finally:
            job.completed_at = now()
            try:
                runner.cleanup(job)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        manifest = ExecutionManifest(
            run_id=job.id, job_id=job.id, workspace_id=job.workspace_id, product_id=job.product_id,
            repository_commits=job.repository_commits, application_build_digest=job.application_build_digest,
            test_version_sha=job.test_version_sha, environment_id=job.environment_id,
            environment_snapshot_hash=self._env_snapshot_hash(job.environment_id),
            test_data_version=job.test_data_version, policy_version_hash=self.ctx.policy_version_hash,
            registry_version=self.ctx.registry_version, plugin_id=job.plugin_id, plugin_version=plugin_version,
            plugin_digest=None, runner_identity=self.ctx.runner_identity.identity,
            started_at=job.started_at, completed_at=job.completed_at, evidence_hashes=hashes)
        manifest = attest(manifest, self.ctx.runner_identity)
        self.ctx.evidence.save_manifest(manifest)
        self.ctx.audit.record("kernel", "job.complete", job.id, status=job.status, reason=job.status_reason,
                              evidence=len(hashes), attested=bool(manifest.attestation))
        return job

    def _env_snapshot_hash(self, env_id: str) -> str:
        env = self.ctx.environments.get(env_id)
        return hashlib.sha256(json.dumps(env.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
