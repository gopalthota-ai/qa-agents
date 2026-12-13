"""Plugin certification suite (plan §13): what a plugin must satisfy before a workspace trusts it. Each check is independent and
reported; certification passes only when all required checks pass. With Docker, the plugin's job also runs in the kernel sandbox with no
network, and its results are re-normalized from the evidence the kernel collected."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from qa_core.paths import DATA
from qa_core.registry import load_registry
from qa_core.schemas import EnvClass, Environment, Evidence, EvidenceKind, ExecutionJob, StepStatus

from .protocol import PLUGIN_API_VERSION, Bundle

REF = DATA / "examples" / "ref-app-py" if (DATA / "examples" / "ref-app-py").is_dir() else Path.cwd()
SAMPLE_PLAN: dict[str, Any] = {
    "product_id": "certify", "repo_root": str(REF), "head_sha": "0" * 40, "cases": [], "selection": {},
    "endpoints": [{"id": "endpoint:GET /health", "method": "GET", "path": "/health", "authenticated": False, "tenant_scoped": False, "roles": [],
                   "path_params": [], "body_model": None, "response_fields": [], "dependencies": []},
                  {"id": "endpoint:POST /orders", "method": "POST", "path": "/orders", "authenticated": True, "tenant_scoped": True, "roles": [],
                   "path_params": [], "body_model": {"name": "OrderCreate", "fields": ["customer_id", "amount_cents"], "field_types": {}, "field_required": {}},
                   "response_fields": [], "dependencies": []}],
}
ENV = Environment(id="certify", env_class=EnvClass.TEST, allowed_hosts=[])


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    required: bool = True


@dataclass
class CertificationReport:
    plugin_id: str
    version: str
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks if c.required)

    def render(self) -> str:
        L = [f"# Plugin certification: {self.plugin_id} {self.version}", "", f"**{'CERTIFIED' if self.passed else 'NOT CERTIFIED'}**", "",
             "| check | result | detail |", "|---|---|---|"]
        L += [f"| {c.name}{'' if c.required else ' (advisory)'} | {'pass' if c.ok else 'FAIL'} | {c.detail.replace('|', '/')[:200]} |" for c in self.checks]
        return "\n".join(L) + "\n"


def _ev(job: ExecutionJob, name: str, data: bytes) -> tuple[Evidence, bytes]:
    return Evidence(job_id=job.id, kind=EvidenceKind.REPORT, uri=f"mem://{name}", sha256="0" * 64, size_bytes=len(data), source="certify", labels={"file": name}), data


def certify(plugin: Any, *, kernel=None, run_sandbox: bool = False) -> CertificationReport:
    rep = CertificationReport(plugin_id=getattr(plugin.meta, "id", "?"), version=getattr(plugin.meta, "version", "?"))
    add = rep.checks.append

    def guard(name: str, fn, required: bool = True) -> Any:
        try:
            ok, detail, value = fn()
        except Exception as e:  # noqa: BLE001 - a crashing check is a failed check
            add(Check(name, False, f"{type(e).__name__}: {e}"[:300], required))
            return None
        add(Check(name, ok, detail, required))
        return value

    meta = plugin.meta
    caps = {c.id for c in load_registry().capabilities}
    guard("api version compatible", lambda: (meta.api_version.split(".")[0] == PLUGIN_API_VERSION.split(".")[0], f"plugin {meta.api_version}, host {PLUGIN_API_VERSION}", None))
    guard("capabilities exist in the registry", lambda: (bool(meta.capabilities) and set(meta.capabilities) <= caps,
                                                         f"unknown: {sorted(set(meta.capabilities) - caps)}" if set(meta.capabilities) - caps else f"{len(meta.capabilities)} declared", None))
    guard("permission manifest declared", lambda: (meta.permissions is not None, f"safety {meta.permissions.safety_class.value}, hosts {meta.permissions.network_hosts}", None))
    guard("runs in a container image", lambda: (bool(meta.image), meta.image or "no image declared", None))
    guard("health check answers", lambda: (True, plugin.health_check().detail, None))

    def discover():
        d = plugin.discover(REF)
        return True, f"present={d.present}", d
    det = guard("discover returns a detection", discover)

    def generate():
        b = plugin.generate(dict(SAMPLE_PLAN), det.conventions if det else {}, "skeleton")
        return True, f"{len(b.files)} file(s), {len(b.tests)} test(s)", b
    bundle: Bundle | None = guard("generate returns a bundle", generate)
    if bundle is not None:
        foreign = {m.get("capability_id") for m in bundle.tests.values()} - set(meta.capabilities)
        guard("bundle tests use declared capabilities", lambda: (not foreign, f"undeclared: {sorted(foreign)}" if foreign else "ok", None))
        guard("validate answers", lambda: (True, f"ok={plugin.validate(bundle).ok}", None))
    job: ExecutionJob | None = None
    if bundle is not None and (bundle.files or bundle.tests):
        def build():
            if hasattr(plugin, "prepare"):
                prep = plugin.prepare(ENV, dict(SAMPLE_PLAN))
                if not prep.ok:
                    return False, "prepare failed: " + "; ".join(prep.messages)[:200], None
            j = plugin.build_job(bundle, ENV, "certify", "certify")
            problems = []
            if not j.image:
                problems.append("no image")
            if j.plugin_id != meta.id:
                problems.append("plugin_id mismatch")
            if set(j.quota.egress_hosts) - set(meta.permissions.network_hosts):
                problems.append("undeclared egress")
            if j.safety_class != meta.permissions.safety_class and meta.permissions.safety_class.value == "benign":
                problems.append("safety class above manifest")
            return (not problems, "; ".join(problems) or f"image {j.image}, timeout {j.quota.timeout_s}s", j)
        job = guard("build_job stays within the manifest", build)
    probe_job = job or ExecutionJob(workspace_id="certify", product_id="certify", plugin_id=meta.id, environment_id="certify")

    def empty():
        r = plugin.normalize(probe_job, [], lambda e: b"")
        return bool(r) and all(x.status != StepStatus.PASS for x in r), f"{len(r)} result(s): {sorted({x.status.value for x in r})}", None
    guard("no evidence never passes", empty)
    garbage = [_ev(probe_job, n, d) for n, d in (("report.json", b"{not json"), ("results.xml", b"<x"), ("stdout", b"\x00\xff"))]
    data = {e.id: d for e, d in garbage}

    def junk():
        r = plugin.normalize(probe_job, [e for e, _ in garbage], lambda e: data[e.id])
        return all(x.status != StepStatus.PASS for x in r), f"{len(r)} result(s)", None
    guard("garbage evidence never passes", junk)
    guard("cleanup is idempotent", lambda: (plugin.cleanup(probe_job).ok and plugin.cleanup(probe_job).ok, "ok", None))
    if run_sandbox and kernel is not None and job is not None:
        def sandbox():
            env = kernel.ctx.environments.get("test-01")
            j = plugin.build_job(bundle, env, "certify", "certify")
            j.source_dir = str(REF)
            kernel.submit(j)
            kernel.run(j.id, "docker", meta.version)
            evs = kernel.ctx.evidence.for_job(j.id)
            res = plugin.normalize(j, evs, kernel.ctx.evidence.read)
            enforcement = {e.labels.get("egress_enforcement") for e in evs if e.labels.get("egress_enforcement")}
            ok = j.status.value in ("SUCCEEDED", "FAILED") and bool(res) and enforcement <= {"none", "internal-network", "allowlist-proxy"}
            return ok, f"job {j.status.value}, {len(res)} result(s), egress {sorted(enforcement)}", None
        guard("executes in the sandbox without network", sandbox, required=False)
    return rep
