"""Integration: real Docker sandbox. Skipped when Docker is unavailable."""
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from qa_core.kernel import DockerRunner
from qa_core.schemas import ExecutionJob, JobStatus, ResourceQuota

docker_ok = shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0
pytestmark = pytest.mark.skipif(not docker_ok, reason="docker daemon not available")


@pytest.fixture
def shared_workspace():
    # Docker Desktop shares /Users but not pytest's /var/folders temp dir; keep the work area under the repo.
    root = Path(__file__).resolve().parent / ".tmp-docker-ws" / uuid.uuid4().hex
    root.mkdir(parents=True)
    yield root
    shutil.rmtree(root.parent, ignore_errors=True)


def test_unshared_workdir_fails_fast_with_reason(kernel):
    kernel.ctx.runners["docker"] = DockerRunner()
    job = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="probe", environment_id="test-01",
                       image="alpine:3.20", command=["true"], quota=ResourceQuota(timeout_s=60))
    kernel.submit(job)
    kernel.run(job.id, "docker", "0.0.1")
    if job.status == JobStatus.SUCCEEDED:
        pytest.skip("temp dir is shared with Docker on this machine")
    assert job.status == JobStatus.FAILED
    stderr = next(kernel.ctx.evidence.read(e).decode() for e in kernel.ctx.evidence.for_job(job.id)
                  if e.labels.get("stream") == "stderr")
    assert "not shared with Docker" in stderr


def test_sandbox_blocks_network_runs_non_root_readonly_and_collects_results(kernel, shared_workspace):
    kernel.ctx.workspace_root = shared_workspace
    kernel.ctx.runners["docker"] = DockerRunner()
    job = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="probe", capability_ids=["smoke"],
                       environment_id="test-01", image="alpine:3.20",
                       command=["sh", "-c", ("echo '{\"status\":\"PASS\"}' > /work/result.json; "
                                 "(wget -q -T 2 http://example.com -O /dev/null && echo NET_OK) || echo NET_BLOCKED; "
                                 "(touch /etc/x 2>/dev/null && echo RW) || echo RO; id -u")],
                       quota=ResourceQuota(timeout_s=90, memory_mb=128))
    kernel.submit(job)
    kernel.run(job.id, "docker", "0.0.1")
    assert job.status == JobStatus.SUCCEEDED, job.status_reason
    evs = kernel.ctx.evidence.for_job(job.id)
    stdout = next(kernel.ctx.evidence.read(e).decode() for e in evs if e.labels.get("stream") == "stdout")
    assert "NET_BLOCKED" in stdout and "RO" in stdout and "65534" in stdout
    assert any(e.labels.get("file") == "result.json" for e in evs)
    assert kernel.ctx.evidence.manifest(job.id).attestation
    assert not (kernel.ctx.workspace_root / "work" / job.id).exists()
