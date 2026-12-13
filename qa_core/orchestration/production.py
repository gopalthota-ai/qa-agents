"""Production verification (benign, read-only): the probe plugin against a registered environment's base_url, through the kernel's egress
allowlist, with a TTL approval (production jobs always need one) and the build under assessment as the identity to check."""
from __future__ import annotations

import subprocess
from datetime import timedelta

from intelligence.graph.model import NodeType
from intelligence.service import IntelligenceService
from plugins.probe_plugin import ProbePlugin
from qa_core.kernel import build_kernel
from qa_core.schemas import Approval, ExecutionReport, JobStatus, StepStatus
from qa_core.schemas.common import now

from .automation_workflow import endpoint_dicts


def verify_production(svc: IntelligenceService, product_id: str, environment_id: str, *, approved_by: str, build_ref: str = "HEAD",
                      ttl_min: int = 30, progress=None) -> ExecutionReport:
    log = progress or (lambda _m: None)
    from execution.verifier import verify

    root = svc.repo_root(product_id)
    sha = subprocess.run(["git", "-C", str(root), "rev-parse", build_ref], capture_output=True, text=True, check=False).stdout.strip()
    snap = svc.latest(product_id)
    eps = endpoint_dicts(svc.store, snap, [n.id for n in svc.store.nodes(snap.id, type=NodeType.ENDPOINT)]) if snap else []
    plan = {"endpoints": eps, "head_sha": sha, "production_config": svc.product_config(product_id).get("production") or {}}
    kernel = build_kernel(svc.workspace / "kernel")
    env = kernel.ctx.environments.get(environment_id)
    plugin = ProbePlugin()
    bundle = plugin.generate(plan, {}, "skeleton")
    rep = ExecutionReport(product_id=product_id, package_run_id=None, environment_id=environment_id, profile="production", mode="probe")
    if not bundle.files:
        rep.notes += bundle.notes
        return rep
    plugin.prepare(env, plan)
    job = plugin.build_job(bundle, env, "default", product_id, plan=plan)
    job.application_build_digest = sha
    ap = Approval(approver=approved_by, scope=f"env:{environment_id}:benign", reason=f"read-only verification of {sha[:10]}",
                  expires_at=now() + timedelta(minutes=ttl_min))
    kernel.ctx.environments.add_approval(ap)
    job.approval_id = ap.id
    kernel.submit(job)
    if job.status != JobStatus.AUTHORIZED:
        rep.notes.append(f"refused: {job.status_reason}")
        return rep
    log(f"probing {env.base_url} ({len(bundle.tests)} read-only probe(s))")
    kernel.run(job.id, "docker", plugin.meta.version)
    evs = kernel.ctx.evidence.for_job(job.id)
    rep.results = plugin.normalize(job, evs, kernel.ctx.evidence.read)
    for r in rep.results:
        r.verifier_verdict = verify(r, evs, kernel.ctx.evidence.read, None).verdict
        r.capability_ids = ["production_verification"]
    rep.metrics = {"passed": sum(r.status == StepStatus.PASS for r in rep.results), "failed": sum(r.status == StepStatus.FAIL for r in rep.results)}
    return rep
