"""Execution Kernel contracts: environments, jobs, evidence, manifests (plan §7, §9)."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from .common import EnvClass, QAModel, SafetyClass, new_id, now


class Environment(QAModel):
    id: str
    env_class: EnvClass
    base_url: str | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_safety_classes: list[SafetyClass] = Field(default_factory=lambda: [SafetyClass.BENIGN])
    identity_fingerprint: str | None = None  # e.g. expected cert fingerprint or build-digest endpoint value
    owners: list[str] = Field(default_factory=list)
    description: str = ""


class Approval(QAModel):
    id: str = Field(default_factory=lambda: new_id("apr"))
    approver: str
    scope: str  # e.g. "job:<id>" or "env:<id>:disruptive"
    reason: str = ""
    granted_at: datetime = Field(default_factory=now)
    expires_at: datetime

    def is_valid(self, at: datetime | None = None) -> bool:
        return (at or now()) < self.expires_at


class JobStatus(StrEnum):
    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    REJECTED = "REJECTED"


class ResourceQuota(QAModel):
    cpus: float = 1.0
    memory_mb: int = 1024
    disk_mb: int = 1024
    timeout_s: int = 600
    egress_hosts: list[str] = Field(default_factory=list)  # default-deny; kernel intersects with env.allowed_hosts


class ExecutionJob(QAModel):
    id: str = Field(default_factory=lambda: new_id("job"))
    workspace_id: str
    product_id: str
    plugin_id: str
    capability_ids: list[str] = Field(default_factory=list)
    safety_class: SafetyClass = SafetyClass.BENIGN
    environment_id: str
    command: list[str] = Field(default_factory=list)
    image: str | None = None  # container image; None = trusted in-process no-op (first-party only)
    quota: ResourceQuota = Field(default_factory=ResourceQuota)
    inputs: dict[str, str] = Field(default_factory=dict)       # relative path -> text, materialised in the work area before the run
    source_dir: str | None = None                              # host path mounted read-only at /src (generated code never writes there)
    env: dict[str, str] = Field(default_factory=dict)          # non-secret environment variables for the sandbox
    approval_id: str | None = None
    repository_commits: dict[str, str] = Field(default_factory=dict)  # repo -> sha
    application_build_digest: str | None = None
    test_version_sha: str | None = None
    test_data_version: str | None = None
    status: JobStatus = JobStatus.PENDING
    status_reason: str = ""
    created_at: datetime = Field(default_factory=now)
    started_at: datetime | None = None
    completed_at: datetime | None = None


class EvidenceKind(StrEnum):
    LOG = "log"
    REPORT = "report"
    SCREENSHOT = "screenshot"
    TRACE = "trace"
    RESULT = "result"
    VERIFIER_VERDICT = "verifier_verdict"
    MANIFEST = "manifest"


class EvidenceStatus(StrEnum):
    FRESH = "FRESH"
    STALE = "STALE"
    INCOMPATIBLE = "INCOMPATIBLE"
    UNTRUSTED = "UNTRUSTED"


class Evidence(QAModel):
    id: str = Field(default_factory=lambda: new_id("ev"))
    job_id: str
    kind: EvidenceKind
    uri: str
    sha256: str
    size_bytes: int
    source: str  # plugin id / verifier / human
    created_at: datetime = Field(default_factory=now)
    status: EvidenceStatus = EvidenceStatus.FRESH
    labels: dict[str, str] = Field(default_factory=dict)


class ExecutionManifest(QAModel):
    """Immutable binding of evidence to the exact build, environment, policy and runner (plan §9)."""

    run_id: str
    job_id: str
    workspace_id: str
    product_id: str
    repository_commits: dict[str, str]
    application_build_digest: str | None
    test_version_sha: str | None
    environment_id: str
    environment_snapshot_hash: str
    test_data_version: str | None
    policy_version_hash: str
    registry_version: str
    plugin_id: str
    plugin_version: str
    plugin_digest: str | None
    runner_identity: str
    started_at: datetime
    completed_at: datetime
    evidence_hashes: list[str]
    attestation: str | None = None  # base64 Ed25519 signature over canonical manifest bytes (without this field)


class StepStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"
    ABORTED = "ABORTED"


class ExecutionResult(QAModel):
    job_id: str
    test_id: str
    status: StepStatus
    duration_ms: int = 0
    message: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    verifier_verdict: str | None = None  # VERIFIED | UNVERIFIED | CONTRADICTED
