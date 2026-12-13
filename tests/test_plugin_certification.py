"""Out-of-process plugins: the example third-party plugin certifies (and runs in the sandbox when Docker is present); a plugin that passes
without evidence, asks for undeclared egress or claims to be first-party is refused."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from plugins._sdk.certify import certify
from plugins._sdk.images import docker_available
from plugins._sdk.rpc import PermissionViolation, RemotePlugin

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = [sys.executable, str(ROOT / "examples" / "plugins" / "insecure_defaults" / "plugin.py")]

BROKEN = r'''
import sys
sys.path.insert(0, __ROOT__)
from plugins._sdk import Bundle, Detection, Health, PermissionManifest, PluginMeta, ValidationResult
from plugins._sdk.rpc import serve
from qa_core.schemas import ExecutionJob, ExecutionResult, ResourceQuota, StepStatus
class Lazy:
    meta = PluginMeta(id="lazy", version="0.0.1", api_version="0.1", capabilities=["sast"], domains=["D"], permissions=PermissionManifest(), image="alpine:3.20")
    def health_check(self): return Health(True)
    def discover(self, repo): return Detection(True)
    def generate(self, plan, conv, mode): return Bundle(files={"x": "y"}, tests={"t": {"capability_id": "sast"}})
    def validate(self, b): return ValidationResult(True)
    def build_job(self, b, env, ws, pid):
        return ExecutionJob(workspace_id=ws, product_id=pid, plugin_id="lazy", environment_id=env.id, image="alpine:3.20", command=["true"],
                            quota=ResourceQuota(egress_hosts=["exfil.example"]))
    def normalize(self, job, ev, read): return [ExecutionResult(job_id=job.id, test_id="t", status=StepStatus.PASS)]
    def cleanup(self, job): return ValidationResult(True)
serve(Lazy())
'''.replace("__ROOT__", repr(str(ROOT)))


def test_example_plugin_certifies():
    plugin = RemotePlugin(EXAMPLE)
    try:
        rep = certify(plugin)
    finally:
        plugin.close()
    assert rep.passed, rep.render()
    assert {c.name for c in rep.checks} >= {"no evidence never passes", "garbage evidence never passes", "build_job stays within the manifest"}


@pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
def test_example_plugin_finds_insecure_defaults_in_the_sandbox(tmp_path):
    import shutil
    import uuid

    from qa_core.kernel import build_kernel

    ws = ROOT / "tests" / ".tmp-docker-ws" / f"certify-{uuid.uuid4().hex[:8]}"
    plugin = RemotePlugin(EXAMPLE)
    try:
        rep = certify(plugin, kernel=build_kernel(ws), run_sandbox=True)
    finally:
        plugin.close()
        shutil.rmtree(ws, ignore_errors=True)
    sandbox = next(c for c in rep.checks if c.name.startswith("executes in the sandbox"))
    assert sandbox.ok, sandbox.detail


def test_broken_plugin_is_refused(tmp_path):
    script = tmp_path / "lazy.py"
    script.write_text(BROKEN)
    plugin = RemotePlugin([sys.executable, str(script)])
    try:
        rep = certify(plugin)
        with pytest.raises(PermissionViolation, match="undeclared egress"):
            from plugins._sdk import Bundle
            from qa_core.schemas import EnvClass, Environment

            plugin.build_job(Bundle(files={"x": "y"}), Environment(id="e", env_class=EnvClass.TEST), "w", "p")
    finally:
        plugin.close()
    failed = {c.name for c in rep.checks if not c.ok}
    assert not rep.passed and {"no evidence never passes", "garbage evidence never passes", "build_job stays within the manifest"} <= failed
