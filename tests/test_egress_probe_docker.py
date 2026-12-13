"""Kernel egress allowlisting and benign production verification in Docker. A "production" deployment and an unrelated host run on an
upstream network; the job reaches the outside only through the egress proxy, which forwards to allowlisted hosts and refuses the rest.
Probes against a PROD-class environment are read-only and check the build the environment reports. Skipped without a Docker daemon."""
from __future__ import annotations

import shutil
import subprocess
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from plugins._sdk.images import docker_available
from plugins.probe_plugin import ProbePlugin
from qa_core.kernel import DockerRunner
from qa_core.schemas import (
    Approval,
    EnvClass,
    Environment,
    ExecutionJob,
    JobStatus,
    ResourceQuota,
    SafetyClass,
    StepStatus,
)
from qa_core.schemas.common import now

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
ROOT = Path(__file__).resolve().parents[1]
BUILD = "3f2a9c1d0e5b7a8c9d0e1f2a3b4c5d6e7f8a9b0c"
SERVER = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
BUILD = sys.argv[1]
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"/health": b'{"status":"ok"}', "/version": json.dumps({"build": BUILD[:12]}).encode()}.get(self.path, b"hello from " + self.headers.get("Host", "").encode())
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
HTTPServer(("0.0.0.0", 8080), H).serve_forever()
'''


@pytest.fixture
def upstream():
    net = f"qa-test-upstream-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "network", "create", net], check=True, capture_output=True)
    names = []
    for alias in ("prod.acme.test", "other.acme.test"):
        name = f"{net}-{alias.split('.')[0]}"
        subprocess.run(["docker", "run", "-d", "--name", name, "--network", net, "--network-alias", alias, "python:3.12-slim", "python3", "-c", SERVER, BUILD],
                       check=True, capture_output=True)
        names.append(name)
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    base.mkdir(parents=True)
    yield net, base
    for n in names:
        subprocess.run(["docker", "rm", "-f", n], check=False, capture_output=True)
    subprocess.run(["docker", "network", "rm", net], check=False, capture_output=True)
    shutil.rmtree(base, ignore_errors=True)


def _kernel(kernel, net, base, envs):
    kernel.ctx.workspace_root = base
    kernel.ctx.runners["docker"] = DockerRunner(egress_network=net)
    for e in envs:
        kernel.ctx.environments.register(e)
    return kernel


def _approved(k, job):
    """Production is benign-only and every job there needs an unexpired approval scoped to the environment."""
    ap = Approval(approver="ops-oncall", scope=f"env:{job.environment_id}:benign", reason="post-deploy verification", expires_at=now() + timedelta(minutes=15))
    k.ctx.environments.add_approval(ap)
    job.approval_id = ap.id
    return job


PROD = Environment(id="prod-eu", env_class=EnvClass.PROD, base_url="http://prod.acme.test:8080", allowed_hosts=["prod.acme.test"],
                   allowed_safety_classes=[SafetyClass.BENIGN])


def test_egress_proxy_allows_only_allowlisted_hosts(kernel, upstream):
    net, base = upstream
    k = _kernel(kernel, net, base, [PROD])
    script = ("import urllib.request as u, socket\n"
              "def get(x):\n"
              "    try: return u.urlopen(x, timeout=10).read().decode()[:40]\n"
              "    except Exception as e: return type(e).__name__ + ':' + str(getattr(e, 'code', ''))\n"
              "print('ALLOWED', get('http://prod.acme.test:8080/health'))\n"
              "print('DENIED', get('http://other.acme.test:8080/'))\n"
              "try:\n    socket.create_connection(('other.acme.test', 8080), timeout=5); print('DIRECT open')\n"
              "except Exception as e: print('DIRECT blocked', type(e).__name__)\n")
    job = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="probe", environment_id="prod-eu", image="python:3.12-slim",
                       command=["python3", "-c", script], quota=ResourceQuota(timeout_s=120, memory_mb=128, egress_hosts=["prod.acme.test", "other.acme.test"]))
    k.submit(_approved(k, job))
    assert job.quota.egress_hosts == ["prod.acme.test"], "the kernel drops hosts the environment does not allow"
    k.run(job.id, "docker", "0.0.1")
    assert job.status == JobStatus.SUCCEEDED, job.status_reason
    evs = k.ctx.evidence.for_job(job.id)
    out = next(k.ctx.evidence.read(e).decode() for e in evs if e.labels.get("stream") == "stdout")
    assert 'ALLOWED {"status":"ok"}' in out and "DENIED HTTPError:403" in out and "DIRECT blocked" in out, out
    log = next(k.ctx.evidence.read(e).decode() for e in evs if e.labels.get("file") == "egress.log")
    assert '"decision": "allow"' in log and '"decision": "deny"' in log and "other.acme.test" in log
    assert all(e.labels.get("egress_enforcement") == "allowlist-proxy" for e in evs if "egress_enforcement" in e.labels)


def test_production_probes_are_read_only_and_check_identity(kernel, upstream):
    net, base = upstream
    k = _kernel(kernel, net, base, [PROD])
    plugin = ProbePlugin()
    plan = {"endpoints": [], "head_sha": BUILD,
            "production_config": {"probes": [{"path": "/health", "expect_text": "ok", "max_ms": 5000}], "identity": {"path": "/version", "field": "build"}}}
    bundle = plugin.generate(plan, {}, "skeleton")
    plugin.prepare(PROD, plan)
    job = plugin.build_job(bundle, PROD, "ws", "p", plan=plan)
    job.application_build_digest = BUILD
    k.submit(_approved(k, job))
    k.run(job.id, "docker", plugin.meta.version)
    res = {r.test_id: r for r in plugin.normalize(job, k.ctx.evidence.for_job(job.id), k.ctx.evidence.read)}
    assert res["probe:GET /health"].status == StepStatus.PASS, res["probe:GET /health"].message
    assert res["probe:GET /version"].status == StepStatus.PASS, res["probe:GET /version"].message
    # a different build under assessment: the environment is not running it -> identity probe fails
    plan2 = {**plan, "head_sha": "deadbeefcafe0000"}
    job2 = plugin.build_job(bundle, PROD, "ws", "p", plan=plan2)
    k.submit(_approved(k, job2))
    k.run(job2.id, "docker", plugin.meta.version)
    res2 = {r.test_id: r for r in plugin.normalize(job2, k.ctx.evidence.for_job(job2.id), k.ctx.evidence.read)}
    assert res2["probe:GET /version"].status == StepStatus.FAIL and "reports build" in res2["probe:GET /version"].message
    # write probes are refused before anything runs, and the environment refuses disruptive jobs outright
    with pytest.raises(ValueError, match="read-only"):
        plugin.generate({"production_config": {"probes": [{"method": "POST", "path": "/orders"}]}}, {}, "skeleton")
    bad = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="chaos", environment_id="prod-eu", image="alpine:3.20", command=["true"],
                       safety_class=SafetyClass.DISRUPTIVE)
    k.submit(_approved(k, bad))
    assert bad.status == JobStatus.REJECTED and "production" in bad.status_reason.lower()
    unapproved = plugin.build_job(bundle, PROD, "ws", "p", plan=plan)
    k.submit(unapproved)
    assert unapproved.status == JobStatus.REJECTED and "approval" in unapproved.status_reason
