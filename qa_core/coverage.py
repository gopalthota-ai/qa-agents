"""Executed requirement coverage: how far each requirement's designed scenarios actually got.

Planned coverage (a relevant test case exists) is not coverage. After a run, every designed scenario of a requirement is followed
through designed → automated → executed → verified → outcome, and the requirement takes the worst outcome of its scenarios:

    FAILED       a scenario's failure points at the product (product defect, suspected defect, contract mismatch)
    BLOCKED      a scenario could not establish a result (missing data, environment, infrastructure, test mistake, not enough evidence)
    PARTIAL      some scenarios passed, others were not automated, not run, or not verified
    PASSED       every designed scenario ran, its result was verified, and it passed
    NOT_RUN      nothing for it was executed
    NOT_DESIGNED no scenario was designed for it
    UNTESTABLE   the requirement cannot be tested as written

A single passing test never makes a requirement green while other scenarios of it are unexercised.
"""

from __future__ import annotations

from typing import Any

from qa_core.schemas import ExecutionResult, FailureClass, FailureClassification, StepStatus
from qa_core.schemas.automation import CoverageAudit, RequirementCoverage, ScenarioCoverage
from qa_core.schemas.planning import QualityPackage

FAILS_PRODUCT = {FailureClass.PRODUCT_DEFECT, FailureClass.SUSPECTED_PRODUCT_DEFECT, FailureClass.CONTRACT_MISMATCH}
CAUSE_TEXT = {
    FailureClass.PRODUCT_DEFECT: "product defect", FailureClass.SUSPECTED_PRODUCT_DEFECT: "suspected product defect",
    FailureClass.CONTRACT_MISMATCH: "API differs from its description", FailureClass.TEST_DEFECT: "test mistake",
    FailureClass.DATA_ISSUE: "missing test data", FailureClass.ENVIRONMENT_FAILURE: "environment problem",
    FailureClass.INFRASTRUCTURE_FAILURE: "infrastructure problem", FailureClass.SPECIFICATION_GAP: "requirement doesn't say",
    FailureClass.INCONCLUSIVE: "not enough evidence", FailureClass.FLAKY: "flaky", FailureClass.UNKNOWN: "needs review",
}
SEVERITY = {"FAILED": 0, "BLOCKED": 1, "PARTIAL": 2, "NOT_RUN": 3, "PASSED": 4}


def _cases_for(pkg: QualityPackage, rid: str) -> list[Any]:
    """The requirement's scenarios: cases the semantic audit kept as RELEVANT, else cases that name it."""
    trace = next((t for t in pkg.traceability if t.requirement_id == rid), None)
    relevant = {lk.target for lk in (trace.links if trace else []) if lk.kind == "case" and lk.verdict == "RELEVANT"}
    cases = [c for c in pkg.test_cases if c.id in relevant] if relevant else [c for c in pkg.test_cases if rid in c.trace.requirement_ids]
    return cases


def requirement_coverage(pkg: QualityPackage, results: list[ExecutionResult], classifications: list[FailureClassification],
                         test_meta: dict[str, dict]) -> list[RequirementCoverage]:
    if not pkg.requirements:
        return []
    cls = {c.test_id: c for c in classifications}
    automated_cases = {m.get("case_id") for m in test_meta.values() if m.get("case_id")}
    by_case: dict[str, list[ExecutionResult]] = {}
    for r in results:
        if r.case_id:
            by_case.setdefault(r.case_id, []).append(r)
    out: list[RequirementCoverage] = []
    for req in pkg.requirements:
        cov = RequirementCoverage(requirement_id=req.id, text=req.text[:200])
        if req.testable is False:
            cov.status, cov.reason = "UNTESTABLE", "the requirement cannot be tested as written; see the questions for the author"
            out.append(cov)
            continue
        cases = _cases_for(pkg, req.id)
        if not cases:
            cov.status, cov.reason = "NOT_DESIGNED", "no test scenario was designed for it"
            out.append(cov)
            continue
        for c in cases:
            rs = by_case.get(c.id, [])
            sc = ScenarioCoverage(case_id=c.id, title=c.title, automated=c.id in automated_cases or bool(rs), test_ids=[r.test_id for r in rs])
            sc.executed = any(r.status in (StepStatus.PASS, StepStatus.FAIL) for r in rs)
            sc.verified = bool(rs) and all(r.verifier_verdict == "VERIFIED" for r in rs)
            bad = [r for r in rs if r.status != StepStatus.PASS]
            if not sc.automated:
                sc.outcome = "NOT_AUTOMATED"
            elif not rs:
                sc.outcome = "NOT_RUN"
            elif bad:
                causes = [cls.get(r.test_id) for r in bad]
                if any(c_ and c_.failure_class in FAILS_PRODUCT for c_ in causes):
                    sc.outcome = "FAILED"
                else:
                    sc.outcome = "BLOCKED"
                sc.cause = ", ".join(sorted({CAUSE_TEXT.get(c_.failure_class, c_.failure_class.value) if c_ else "unclassified" for c_ in causes}))
            elif sc.verified:
                sc.outcome = "PASSED"
            else:
                sc.outcome = "UNVERIFIED"
            cov.scenarios.append(sc)
        cov.designed = len(cov.scenarios)
        cov.automated = sum(s.automated for s in cov.scenarios)
        cov.executed = sum(s.executed for s in cov.scenarios)
        cov.verified = sum(s.verified for s in cov.scenarios)
        cov.passed = sum(s.outcome == "PASSED" for s in cov.scenarios)
        outcomes = [s.outcome for s in cov.scenarios]
        if "FAILED" in outcomes:
            failed = [s for s in cov.scenarios if s.outcome == "FAILED"]
            cov.status = "FAILED"
            cov.reason = f"{len(failed)} scenario(s) failed: " + "; ".join(f"{s.case_id} ({s.cause})" for s in failed[:3])
        elif "BLOCKED" in outcomes:
            blocked = [s for s in cov.scenarios if s.outcome == "BLOCKED"]
            cov.status = "BLOCKED"
            cov.reason = f"{len(blocked)} scenario(s) could not establish a result: " + "; ".join(f"{s.case_id} ({s.cause})" for s in blocked[:3])
        elif cov.passed == cov.designed:
            cov.status, cov.reason = "PASSED", f"all {cov.designed} scenario(s) ran, were verified and passed"
        elif cov.passed:
            missing = [s for s in cov.scenarios if s.outcome != "PASSED"]
            cov.status = "PARTIAL"
            cov.reason = f"{cov.passed} of {cov.designed} scenarios verified passing; not yet: " + "; ".join(
                f"{s.case_id} ({s.outcome.lower().replace('_', ' ')})" for s in missing[:4])
        else:
            cov.status = "NOT_RUN"
            cov.reason = "no scenario was executed" + (f" ({cov.designed - cov.automated} not automated)" if cov.automated < cov.designed else "")
        out.append(cov)
    return out


def release_effect(coverage: list[RequirementCoverage]) -> tuple[str | None, list[str]]:
    """What requirement coverage does to the release decision: any FAILED requirement blocks it; anything short of PASSED holds it."""
    if not coverage:
        return None, []
    failed = [c.requirement_id for c in coverage if c.status == "FAILED"]
    open_ = [c.requirement_id for c in coverage if c.status not in ("PASSED", "FAILED", "UNTESTABLE")]
    untestable = [c.requirement_id for c in coverage if c.status == "UNTESTABLE"]
    actions = []
    if failed:
        actions.append(f"requirement(s) failed: {', '.join(failed)}; fix or accept with a waiver")
    if open_:
        actions.append(f"requirement(s) not yet verified: {', '.join(open_)}; complete their scenarios (data, automation, execution)")
    if untestable:
        actions.append(f"requirement(s) not testable as written: {', '.join(untestable)}; get the author's answers")
    return ("BLOCKED" if failed else "HOLD" if (open_ or untestable) else None), actions


# capability families that count as verifying a kind of testing from the PRD strategy
KIND_CAPS = {
    "Functional (API)": {"api", "negative", "boundary", "integration", "smoke"}, "Access control": {"authorization"}, "Authentication": {"authentication"},
    "Data isolation": {"tenant_isolation", "multi_tenant_data"}, "Security": {"api_security", "authentication", "authorization"}, "Idempotency": {"idempotency"},
    "Concurrency": {"concurrency", "race_condition"}, "State transitions": {"state_transition"}, "Time and scheduling": {"clock_skew"},
    "Boundary values": {"boundary"}, "Regression": {"regression"}, "Contract and fuzzing": {"contract", "fuzz"},
}
NOT_EXECUTED_HERE = {"load", "spike", "soak", "stress", "volume", "chaos", "dynamic scan", "accessibility", "end-to-end journeys", "evaluation suite"}


def coverage_audit(pkg: QualityPackage, coverage: list[RequirementCoverage], results: list[ExecutionResult], test_meta: dict[str, dict],
                   decision: str, mutation: dict | None = None) -> CoverageAudit:
    a = CoverageAudit(requirements=len(coverage), generated_tests=len(test_meta))
    a.requirements_designed = sum(c.status not in ("NOT_DESIGNED", "UNTESTABLE") for c in coverage)
    a.requirements_exercised = sum(c.designed > 0 and c.executed == c.designed for c in coverage)
    a.requirements_verified = sum(c.status == "PASSED" for c in coverage)
    a.requirements_failed = sum(c.status == "FAILED" for c in coverage)
    a.executed_tests = sum(r.status in (StepStatus.PASS, StepStatus.FAIL) for r in results)
    a.verified_passing = sum(r.status == StepStatus.PASS and r.verifier_verdict == "VERIFIED" for r in results)
    for c in coverage:
        if c.status == "FAILED":
            a.gaps.append(f"{c.requirement_id} failed: {c.reason}")
    for c in coverage:
        if c.status in ("BLOCKED", "NOT_DESIGNED", "UNTESTABLE"):
            a.gaps.append(f"{c.requirement_id} {c.status.lower().replace('_', ' ')}: {c.reason}")
    # critical kinds of testing from the PRD strategy: verified only when one of their scenarios passed with verification
    st = pkg.prd_strategy
    if st is not None:
        case_cap = {tc.id: tc.capability_id for tc in pkg.test_cases}
        passed_caps: dict[str, set[str]] = {}
        for c in coverage:
            for sc in c.scenarios:
                if sc.outcome == "PASSED":
                    passed_caps.setdefault(c.requirement_id, set()).add(case_cap.get(sc.case_id, ""))
        for kind in [k for k in st.approach if k.priority == "P1"]:
            a.critical_kinds += 1
            caps = KIND_CAPS.get(kind.kind, set())
            ok = [rid for rid in kind.requirement_ids if passed_caps.get(rid, set()) & caps]
            if kind.kind == "Regression":
                ok = kind.requirement_ids if any(r.status == StepStatus.PASS and not r.case_id for r in results) else []
            if ok:
                a.critical_kinds_verified += 1
            else:
                a.gaps.append(f"P1 {kind.kind.lower()} not verified for {', '.join(kind.requirement_ids)}: no scenario of this kind passed with verification")
        for sp in st.specialists:
            if sp.verdict == "NOT_NEEDED":
                continue
            for t in sp.tests:
                if any(w in t.name.lower() for w in NOT_EXECUTED_HERE):
                    a.not_in_this_run.append(f"{sp.role.replace(' Architect', '')}: {t.name} ({t.priority}, {t.stage})")
    if mutation and mutation.get("score") is not None:
        a.mutation_score = mutation["score"]
        for rid, b in sorted((mutation.get("by_requirement") or {}).items()):
            if b.get("survived"):
                a.gaps.append(f"{rid}: tests miss {len(b['survived'])} of {b['mutants']} deliberate defect(s), e.g. {b['survived'][0]}")
    a.recommendation = {"BLOCKED": "BLOCK: failures point at the product", "HOLD": "HOLD: required coverage is not yet verified",
                        "RELEASE": "RELEASE: every required requirement and gate is verified"}.get(decision, decision)
    return a
