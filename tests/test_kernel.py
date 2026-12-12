from datetime import timedelta

from plugins.hello import HelloPlugin
from qa_core.kernel import PROD_DISRUPTIVE_DISABLED_MSG, verify_attestation
from qa_core.schemas import Approval, ExecutionJob, JobStatus, ResourceQuota, SafetyClass, now


def _job(env, safety=SafetyClass.BENIGN, approval=None, command=None, timeout=5):
    return ExecutionJob(workspace_id="ws", product_id="p", plugin_id="hello", capability_ids=["smoke"],
                        safety_class=safety, environment_id=env, command=command or ["noop"],
                        approval_id=approval, quota=ResourceQuota(timeout_s=timeout))


def test_unregistered_environment_is_refused(kernel):
    job = kernel.submit(_job("nowhere"))
    assert job.status == JobStatus.REJECTED and "unregistered" in job.status_reason


def test_prod_disruptive_is_disabled_in_code_even_if_env_allows_it(kernel):
    ap = Approval(approver="sre", scope="env:prod:disruptive", expires_at=now() + timedelta(hours=1))
    kernel.ctx.environments.add_approval(ap)
    job = kernel.submit(_job("prod", SafetyClass.DISRUPTIVE, ap.id))
    assert job.status == JobStatus.REJECTED
    assert PROD_DISRUPTIVE_DISABLED_MSG in job.status_reason


def test_disruptive_requires_valid_unexpired_scoped_approval(kernel):
    assert kernel.submit(_job("staging-01", SafetyClass.DISRUPTIVE)).status == JobStatus.REJECTED
    expired = Approval(approver="qe", scope="env:staging-01:disruptive", expires_at=now() - timedelta(seconds=1))
    kernel.ctx.environments.add_approval(expired)
    j = kernel.submit(_job("staging-01", SafetyClass.DISRUPTIVE, expired.id))
    assert j.status == JobStatus.REJECTED and "expired" in j.status_reason
    good = Approval(approver="qe", scope="env:staging-01:disruptive", expires_at=now() + timedelta(hours=1))
    kernel.ctx.environments.add_approval(good)
    assert kernel.submit(_job("staging-01", SafetyClass.DISRUPTIVE, good.id)).status == JobStatus.AUTHORIZED


def test_egress_is_intersected_with_environment_allowlist(kernel):
    job = _job("test-01")
    job.quota.egress_hosts = ["test-01.internal", "evil.example.com"]
    kernel.submit(job)
    assert job.status == JobStatus.AUTHORIZED
    assert job.quota.egress_hosts == ["test-01.internal"]
    assert "evil.example.com" in job.status_reason


def test_run_produces_attested_manifest_and_audit_chain(kernel):
    job = kernel.submit(_job("test-01"))
    job.application_build_digest = "sha256:b1"
    kernel.run(job.id, "local-trusted", "0.1.0")
    assert job.status == JobStatus.SUCCEEDED
    man = kernel.ctx.evidence.manifest(job.id)
    assert man is not None and man.attestation
    assert verify_attestation(man, kernel.ctx.runner_identity.public_key)
    evs = kernel.ctx.evidence.for_job(job.id)
    assert {e.sha256 for e in evs} == set(man.evidence_hashes)
    tampered = man.model_copy(update={"application_build_digest": "sha256:other"})
    assert not verify_attestation(tampered, kernel.ctx.runner_identity.public_key)
    assert kernel.ctx.audit.verify_chain()
    actions = [e["action"] for e in kernel.ctx.audit.tail(50)]
    assert {"job.authorize", "job.submit", "job.start", "job.complete"} <= set(actions)


def test_cancel_stops_running_job_and_cleans_up(kernel):
    import threading

    job = kernel.submit(_job("test-01", command=["sleep", "5"], timeout=30))
    t = threading.Thread(target=kernel.run, args=(job.id, "local-trusted"))
    t.start()
    threading.Event().wait(0.3)
    kernel.cancel(job.id)
    t.join(timeout=5)
    assert job.status == JobStatus.CANCELLED
    assert kernel.ctx.evidence.manifest(job.id) is not None  # even cancelled runs leave an attested record


def test_timeout_is_enforced(kernel):
    job = kernel.submit(_job("test-01", command=["sleep", "1"], timeout=0))
    kernel.run(job.id, "local-trusted")
    assert job.status == JobStatus.TIMED_OUT


def test_hello_plugin_normalizes_results(kernel):
    plugin = HelloPlugin()
    env = kernel.ctx.environments.get("test-01")
    job = plugin.build_job(plugin.generate({}, {}, "full"), env, "ws", "p")
    kernel.submit(job)
    kernel.run(job.id, "local-trusted")
    results = plugin.normalize(job, kernel.ctx.evidence.for_job(job.id), kernel.ctx.evidence.read)
    assert len(results) == 1 and results[0].status == "PASS"
