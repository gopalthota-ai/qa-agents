from datetime import timedelta

from qa_core.policy_engine import decide, evaluate, load_policies
from qa_core.schemas import (
    ApplicabilityDecision,
    ApplicabilityMatrix,
    Classification,
    DecisionSource,
    ExecutionJob,
    ExecutionResult,
    GateState,
    StepStatus,
    Waiver,
    now,
)


def _run_hello(kernel, build="sha256:b1", status="PASS"):
    job = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="hello", capability_ids=["smoke"],
                       environment_id="test-01", command=["noop"], application_build_digest=build)
    kernel.submit(job)
    kernel.run(job.id, "local-trusted")
    res = ExecutionResult(job_id=job.id, test_id="smoke.1", status=StepStatus(status))
    return job, res


def _keys(kernel):
    return {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}


def test_policies_load_and_states_are_honest_without_evidence(kernel):
    ps = load_policies()
    gates = evaluate(ps, matrix=None, results=[], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                     candidate_build="sha256:b1")
    by = {g.gate_id: g.state for g in gates}
    assert by["smoke"] == GateState.NOT_RUN
    assert by["tenant_isolation"] == GateState.NOT_APPLICABLE  # no applicability matrix => gate does not apply
    assert decide(ps, gates, "r", "sha256:b1").decision == "HOLD"


def test_pass_with_attested_matching_build_evidence(kernel):
    ps = load_policies()
    job, res = _run_hello(kernel)
    gates = evaluate(ps, matrix=None, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                     candidate_build="sha256:b1", capability_of_job={job.id: job.capability_ids})
    assert {g.gate_id: g.state for g in gates}["smoke"] == GateState.PASS


def test_evidence_from_other_build_is_incompatible_and_blocks(kernel):
    ps = load_policies()
    job, res = _run_hello(kernel, build="sha256:old")
    gates = evaluate(ps, matrix=None, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                     candidate_build="sha256:new", capability_of_job={job.id: job.capability_ids})
    smoke = next(g for g in gates if g.gate_id == "smoke")
    assert smoke.state == GateState.BLOCKED and any("INCOMPATIBLE" in r for r in smoke.reasons)


def test_unverified_or_contradicted_results_never_pass(kernel):
    ps = load_policies()
    job, res = _run_hello(kernel)
    res.verifier_verdict = "CONTRADICTED"
    gates = evaluate(ps, matrix=None, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                     candidate_build="sha256:b1", capability_of_job={job.id: job.capability_ids})
    assert next(g for g in gates if g.gate_id == "smoke").state == GateState.BLOCKED


def test_untrusted_runner_evidence_is_rejected(kernel):
    ps = load_policies()
    job, res = _run_hello(kernel)
    gates = evaluate(ps, matrix=None, results=[res], store=kernel.ctx.evidence, trusted_keys={},
                     candidate_build="sha256:b1", capability_of_job={job.id: job.capability_ids})
    smoke = next(g for g in gates if g.gate_id == "smoke")
    assert smoke.state == GateState.BLOCKED and any("untrusted" in r for r in smoke.reasons)


def test_failed_result_fails_gate_and_waiver_requires_validity(kernel):
    ps = load_policies()
    job, res = _run_hello(kernel, status="FAIL")
    matrix = ApplicabilityMatrix(run_id="r", decisions=[ApplicabilityDecision(
        capability_id="regression", classification=Classification.MANDATORY, source=DecisionSource.RULE)])
    job.capability_ids = ["regression"]
    gates = evaluate(ps, matrix=matrix, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                     candidate_build="sha256:b1", capability_of_job={job.id: ["regression"]})
    reg = next(g for g in gates if g.gate_id == "regression_mandatory")
    assert reg.state == GateState.FAIL
    assert decide(ps, gates, "r", "sha256:b1").decision == "BLOCKED"
    expired = Waiver(gate_id="regression_mandatory", owner="qe", reason="known", approved_by="lead",
                     expires_at=now() - timedelta(minutes=1))
    gates2 = evaluate(ps, matrix=matrix, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                      candidate_build="sha256:b1", waivers=[expired], capability_of_job={job.id: ["regression"]})
    assert next(g for g in gates2 if g.gate_id == "regression_mandatory").state == GateState.FAIL
    valid = expired.model_copy(update={"expires_at": now() + timedelta(days=1)})
    gates3 = evaluate(ps, matrix=matrix, results=[res], store=kernel.ctx.evidence, trusted_keys=_keys(kernel),
                      candidate_build="sha256:b1", waivers=[valid], capability_of_job={job.id: ["regression"]})
    g = next(g for g in gates3 if g.gate_id == "regression_mandatory")
    assert g.state == GateState.WAIVED and g.waiver_id == valid.id
