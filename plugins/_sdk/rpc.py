"""Out-of-process plugins (plan §13): third-party plugins run as a separate process and speak JSON-RPC 2.0, one message per line, over
stdio. The host never imports their code. Whatever the plugin returns is validated on the host side against its declared permission
manifest before the kernel sees it:

- jobs must run a container image (no in-process execution) at or below the declared safety class;
- egress only to declared hosts; no host source overrides; no secret-looking environment variables;
- results must carry ids, statuses and evidence ids the kernel knows.

Plugin authors write a normal class implementing the TestingPlugin methods and end their module with `serve(MyPlugin())`. Isolation of the
plugin process itself: run its command inside a container (e.g. `docker run -i --rm --network none --read-only <image>`)."""
from __future__ import annotations

import base64
import dataclasses
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, SafetyClass

from .protocol import (
    PLUGIN_API_VERSION,
    Bundle,
    Detection,
    Health,
    PermissionManifest,
    PluginMeta,
    ValidationResult,
)

SAFETY_ORDER = [SafetyClass.BENIGN, SafetyClass.DISRUPTIVE, SafetyClass.DESTRUCTIVE]


def _plain(o: Any) -> Any:
    if dataclasses.is_dataclass(o):
        return {k: _plain(v) for k, v in dataclasses.asdict(o).items()}
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    if isinstance(o, dict):
        return {k: _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if isinstance(o, Path):
        return str(o)
    return o.value if hasattr(o, "value") and not isinstance(o, (str, int, float, bool)) else o


# -- plugin side ---------------------------------------------------------------------------------------
def serve(plugin: Any, stdin=None, stdout=None) -> None:
    """Run a plugin object as a JSON-RPC server on stdio until EOF."""
    inp, out = stdin or sys.stdin, stdout or sys.stdout

    def evs(raw: list[dict]) -> tuple[list[Evidence], Any]:
        items = [(Evidence.model_validate(e["evidence"]), base64.b64decode(e.get("data_b64") or "")) for e in raw]
        data = {ev.id: d for ev, d in items}
        return [ev for ev, _ in items], (lambda ev: data[ev.id])

    for line in inp:
        if not line.strip():
            continue
        req = json.loads(line)
        rid, method, p = req.get("id"), req.get("method"), req.get("params") or {}
        try:
            if method == "meta":
                res = _plain(plugin.meta)
            elif method == "health_check":
                res = _plain(plugin.health_check())
            elif method == "discover":
                res = _plain(plugin.discover(Path(p["repo"])))
            elif method == "generate":
                res = _plain(plugin.generate(p["plan"], p.get("conventions") or {}, p.get("mode", "skeleton")))
            elif method == "validate":
                res = _plain(plugin.validate(Bundle(**p["bundle"])))
            elif method == "build_job":
                res = _plain(plugin.build_job(Bundle(**p["bundle"]), Environment.model_validate(p["env"]), p["workspace_id"], p["product_id"]))
            elif method == "normalize":
                ev, read = evs(p.get("evidence") or [])
                res = _plain(plugin.normalize(ExecutionJob.model_validate(p["job"]), ev, read))
            elif method == "cleanup":
                res = _plain(plugin.cleanup(ExecutionJob.model_validate(p["job"])))
            else:
                raise ValueError(f"unknown method {method}")
            msg = {"jsonrpc": "2.0", "id": rid, "result": res}
        except Exception as e:  # noqa: BLE001 - reported to the host as a JSON-RPC error
            msg = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": f"{type(e).__name__}: {e}"[:2000]}}
        out.write(json.dumps(msg) + "\n")
        out.flush()


# -- host side -----------------------------------------------------------------------------------------
class PluginRPCError(RuntimeError):
    pass


class PermissionViolation(PluginRPCError):
    pass


class RemotePlugin:
    """A TestingPlugin backed by a plugin process. Every call has a timeout; a plugin that hangs or dies is an error, never a pass."""

    def __init__(self, command: list[str], *, timeout_s: float = 60.0, cwd: Path | None = None):
        self.command, self.timeout_s = command, timeout_s
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd, bufsize=1)
        self._n = 0
        self._lock = threading.Lock()
        m = self._call("meta")
        perms = m.get("permissions") or {}
        self.meta = PluginMeta(id=m["id"], version=m["version"], api_version=m["api_version"], capabilities=list(m.get("capabilities") or []),
                               domains=list(m.get("domains") or []), first_party=False, image=m.get("image"),
                               permissions=PermissionManifest(network_hosts=list(perms.get("network_hosts") or []), secrets=list(perms.get("secrets") or []),
                                                              filesystem_paths=list(perms.get("filesystem_paths") or []),
                                                              env_classes=list(perms.get("env_classes") or ["local", "test", "staging"]),
                                                              safety_class=SafetyClass(perms.get("safety_class", "benign"))))
        if m.get("first_party"):
            raise PermissionViolation("an out-of-process plugin cannot declare itself first-party")
        if self.meta.api_version.split(".")[0] != PLUGIN_API_VERSION.split(".")[0]:
            raise PluginRPCError(f"plugin api {self.meta.api_version} is not compatible with host api {PLUGIN_API_VERSION}")

    def _call(self, method: str, **params) -> Any:
        with self._lock:
            self._n += 1
            if self.proc.poll() is not None:
                raise PluginRPCError(f"plugin process exited ({self.proc.returncode}): {self.proc.stderr.read()[-500:] if self.proc.stderr else ''}")
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._n, "method": method, "params": _plain(params)}) + "\n")
            self.proc.stdin.flush()
            box: dict[str, str] = {}
            t = threading.Thread(target=lambda: box.__setitem__("line", self.proc.stdout.readline()), daemon=True)
            t.start()
            t.join(self.timeout_s)
            if t.is_alive():
                self.proc.kill()
                raise PluginRPCError(f"plugin did not answer {method} within {self.timeout_s}s")
            line = box.get("line") or ""
            if not line:
                raise PluginRPCError(f"plugin closed its output during {method}")
            msg = json.loads(line)
            if msg.get("id") != self._n:
                raise PluginRPCError("out-of-order JSON-RPC response")
            if "error" in msg:
                raise PluginRPCError(f"{method}: {msg['error'].get('message')}")
            return msg.get("result")

    # TestingPlugin surface
    def health_check(self) -> Health:
        return Health(**self._call("health_check"))

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {}

    def discover(self, repo: Path) -> Detection:
        return Detection(**self._call("discover", repo=str(repo)))

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True, ["out-of-process plugins bring their own image"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        b = Bundle(**self._call("generate", plan={k: v for k, v in plan.items() if k != "audit"}, conventions=conventions, mode=mode))
        foreign = {m.get("capability_id") for m in b.tests.values()} - set(self.meta.capabilities)
        if foreign:
            raise PermissionViolation(f"bundle tests claim undeclared capabilities {sorted(foreign)}")
        return b

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(**self._call("validate", bundle=bundle))

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True)

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, **_: Any) -> ExecutionJob:
        job = ExecutionJob.model_validate(self._call("build_job", bundle=bundle, env=env, workspace_id=workspace_id, product_id=product_id))
        self.check_job(job)
        return job

    def check_job(self, job: ExecutionJob) -> None:
        perms = self.meta.permissions
        problems = []
        if not job.image:
            problems.append("jobs must run a container image")
        if job.plugin_id != self.meta.id:
            problems.append(f"job plugin_id {job.plugin_id!r} != {self.meta.id!r}")
        if SAFETY_ORDER.index(job.safety_class) > SAFETY_ORDER.index(perms.safety_class):
            problems.append(f"job safety class {job.safety_class.value} exceeds the declared {perms.safety_class.value}")
        extra = sorted(set(job.quota.egress_hosts) - set(perms.network_hosts))
        if extra:
            problems.append(f"undeclared egress hosts {extra}")
        if job.source_dir:
            problems.append("plugins cannot choose the source mount")
        bad_env = [k for k in job.env if any(s in k.upper() for s in ("SECRET", "TOKEN", "PASSWORD", "API_KEY")) and k not in perms.secrets]
        if bad_env:
            problems.append(f"undeclared secret-like environment {bad_env}")
        if job.quota.timeout_s > 3600:
            problems.append("job timeout above one hour")
        if problems:
            raise PermissionViolation("; ".join(problems))

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        payload = [{"evidence": e.model_dump(mode="json"), "data_b64": base64.b64encode(read(e)).decode()} for e in evidence]
        results = [ExecutionResult.model_validate(r) for r in self._call("normalize", job=job, evidence=payload)]
        known = {e.id for e in evidence}
        for r in results:
            r.job_id = job.id
            r.evidence_ids = [i for i in r.evidence_ids if i in known]   # a plugin cannot cite evidence the kernel did not collect
        return results

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(**self._call("cleanup", job=job))

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign"])

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
