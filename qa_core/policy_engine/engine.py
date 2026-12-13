"""Deterministic gate evaluation over the evidence store (plan §15). No LLM anywhere in this module."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from qa_core.kernel.evidence import EvidenceStore
from qa_core.schemas import (
    ApplicabilityMatrix,
    Classification,
    EvidenceStatus,
    ExecutionResult,
    GatePolicy,
    GateResult,
    GateState,
    PolicySet,
    ReleaseAssessment,
    StepStatus,
    Waiver,
)

DEFAULT_POLICY_DIR = Path(__file__).resolve().parents[2] / "policies" / "gates"


def load_policies(policy_dir: Path | None = None) -> PolicySet:
    root = policy_dir or DEFAULT_POLICY_DIR
    gates = []
    blob = b""
    for p in sorted(root.glob("*.yaml")):
        data = p.read_bytes()
        blob += data
        doc = yaml.safe_load(data) or {}
        gates += [GatePolicy.model_validate(g) for g in doc.get("gates", [])]
    return PolicySet(policy_version=hashlib.sha256(blob).hexdigest()[:16], gates=gates)


def _applies(gate: GatePolicy, matrix: ApplicabilityMatrix | None) -> bool:
    if gate.applies_when == "always":
        return True
    if gate.applies_when.startswith("capability:"):
        _, cap, *rest = gate.applies_when.split(":")
        wanted = {Classification(c) for c in (rest[0].split("|") if rest else ["MANDATORY"])}
        d = matrix.get(cap) if matrix else None
        return d is not None and d.classification in wanted
    return False


def evaluate(policy_set: PolicySet, *, matrix: ApplicabilityMatrix | None, results: list[ExecutionResult],
             store: EvidenceStore, trusted_keys: dict[str, Ed25519PublicKey], candidate_build: str | None,
             waivers: list[Waiver] | None = None, capability_of_job: dict[str, list[str]] | None = None,
             capability_of_result: dict[str, list[str]] | None = None) -> list[GateResult]:
    """`capability_of_result` (test id -> capabilities) takes precedence over the job-level mapping, so one job running tests for several
    capabilities does not let an unrelated failure fail every gate."""
    waivers = waivers or []
    capability_of_job = capability_of_job or {}
    capability_of_result = capability_of_result or {}
    out: list[GateResult] = []
    for gate in policy_set.gates:
        if not _applies(gate, matrix):
            out.append(GateResult(gate_id=gate.id, state=GateState.NOT_APPLICABLE, policy_version=policy_set.policy_version,
                                  reasons=[f"applies_when={gate.applies_when} not met"]))
            continue
        req = gate.requires
        relevant = [r for r in results if not req.capability_ids
                    or set(capability_of_result.get(r.test_id) or capability_of_job.get(r.job_id, [])) & set(req.capability_ids)]
        reasons: list[str] = []
        usable: list[ExecutionResult] = []
        for r in relevant:
            evs = [e for e in store.for_job(r.job_id)]
            max_age = timedelta(hours=req.max_evidence_age_hours) if req.max_evidence_age_hours else None
            statuses = {store.status_for(e, candidate_build=candidate_build, trusted_keys=trusted_keys, max_age=max_age)
                        for e in evs} or {EvidenceStatus.UNTRUSTED}
            if EvidenceStatus.UNTRUSTED in statuses and req.require_attested:
                reasons.append(f"{r.test_id}: evidence untrusted or unattested")
                continue
            if EvidenceStatus.INCOMPATIBLE in statuses:
                reasons.append(f"{r.test_id}: evidence from a different build (INCOMPATIBLE)")
                continue
            if EvidenceStatus.STALE in statuses:
                reasons.append(f"{r.test_id}: evidence stale")
                continue
            if r.verifier_verdict not in (None, "VERIFIED"):
                reasons.append(f"{r.test_id}: verifier verdict {r.verifier_verdict}")
                continue
            usable.append(r)
        unusable_failures = [r for r in relevant if r not in usable and r.status != StepStatus.PASS]
        if len(usable) < req.min_verified_results:
            state = GateState.NOT_RUN if not relevant else GateState.BLOCKED
            reasons.append(f"{len(usable)}/{req.min_verified_results} verified results")
        elif unusable_failures:
            # a failed or errored result whose evidence cannot be trusted never disappears into a PASS
            state = GateState.BLOCKED
            reasons += [f"{r.test_id}: {r.status} with unusable evidence" for r in unusable_failures]
        elif any(u.status == StepStatus.ERROR for u in usable):
            # could not be judged (SLO undefined, harness error): blocked, not failed and never passed
            state = GateState.BLOCKED
            reasons += [f"{u.test_id}: ERROR: {u.message[:160]}" for u in usable if u.status == StepStatus.ERROR]
        elif req.require_all_pass and any(u.status != StepStatus.PASS for u in usable):
            state = GateState.FAIL
            reasons += [f"{u.test_id}: {u.status}" for u in usable if u.status != StepStatus.PASS]
        else:
            state = GateState.PASS
        waiver_id = None
        if state in (GateState.FAIL, GateState.BLOCKED, GateState.NOT_RUN) and gate.waivable:
            w = next((w for w in waivers if w.gate_id == gate.id and w.is_valid()), None)
            if w:
                state, waiver_id = GateState.WAIVED, w.id
                reasons.append(f"waived by {w.approved_by} until {w.expires_at.isoformat()}: {w.reason}")
        out.append(GateResult(gate_id=gate.id, state=state, reasons=reasons, waiver_id=waiver_id,
                              evidence_ids=[e.id for u in usable for e in store.for_job(u.job_id)],
                              policy_version=policy_set.policy_version))
    return out


def decide(policy_set: PolicySet, gates: list[GateResult], run_id: str, candidate_build: str | None) -> ReleaseAssessment:
    blocking = {g.id for g in policy_set.gates if g.blocking}
    bad = [g for g in gates if g.gate_id in blocking and g.state in (GateState.FAIL, GateState.BLOCKED, GateState.NOT_RUN)]
    if any(g.state == GateState.FAIL for g in bad):
        decision = "BLOCKED"
    elif bad:
        decision = "HOLD"
    else:
        decision = "RELEASE"
    actions = [f"{g.gate_id}: {g.state} — {'; '.join(g.reasons)}" for g in bad]
    return ReleaseAssessment(run_id=run_id, candidate_build_digest=candidate_build, gates=gates, decision=decision,
                             required_actions=actions, policy_version=policy_set.policy_version)
