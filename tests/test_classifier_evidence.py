"""Evidence-based classification: suspected defects get drafted for triage, contract mismatches are capped, and only confirmed
test mistakes may be repaired."""
from __future__ import annotations

from execution.classifier import Evidence, classify
from execution.defects import draft_defects
from qa_core.schemas import ExecutionResult, StepStatus


def _r(tid, msg):
    return ExecutionResult(job_id="j1", test_id=tid, status=StepStatus.FAIL, message=msg)


def test_suspected_defects_and_contract_mismatches_are_drafted_with_their_evidence():
    r1 = _r("test:t.py::test_send", 'AssertionError: unexpected status 401: {"detail":"Not authenticated"}')
    c1 = classify(r1, generated=True, policy_test=False,
                  evidence=Evidence(test_source="def test_send(client, qa_test_user):\n    client.post('/send', headers=qa_test_user)\n", identity_valid=True))
    r2 = _r("contract:schemathesis::POST /api/plans", "1. Test Case ID: x - Undocumented HTTP status code Received: 400 Documented: 200, 422")
    c2 = classify(r2, generated=False, policy_test=False)
    r3 = _r("test:t.py::test_cancel", 'AssertionError: {"detail":"No active subscription to cancel"}')
    c3 = classify(r3, generated=True, policy_test=False, evidence=Evidence(test_source="def test_cancel(client):\n    client.post('/cancel')\n", fresh_data=True))
    defects = draft_defects("p", [r1, r2, r3], [c1, c2, c3], {}, [], policy={"default": "S1"})
    by_test = {d.test_ids[0]: d for d in defects}
    assert by_test[r1.test_id].title.startswith("[S1] Suspected:") and any(h.startswith("evidence:") for h in by_test[r1.test_id].rca_hypotheses)
    assert by_test[r2.test_id].severity == "S3" and "Contract:" in by_test[r2.test_id].title   # capped below S1/S2
    assert r3.test_id not in by_test                                                            # a confirmed data issue is not a defect


def test_model_opinion_can_never_confirm_or_make_a_product_defect():
    from execution.classifier import classify_with_model

    class Ctx:
        def allows(self, *_):
            return True

        def structured(self, *_a, **_k):
            from types import SimpleNamespace
            return SimpleNamespace(failure_class="PRODUCT_DEFECT", confidence=0.95, reason="looks like a product bug")

    # an unrecognised failure: the model's "product defect" becomes at most a suspected one, never confirmed
    r = _r("test:t.py::test_x", "something unexpected happened")
    out = classify_with_model(Ctx(), classify(r, generated=False, policy_test=False), r, None)
    assert out.failure_class.value == "SUSPECTED_PRODUCT_DEFECT" and not out.confirmed and out.confidence <= 0.7
    # a new, unreviewed generated assertion stays for review whatever the model says
    r = _r("test:t.py::test_y", "assert 403 == 401")
    c = classify(r, generated=True, policy_test=False, evidence=Evidence(test_source="def test_y(client):\n    assert client.get('/x').status_code == 401\n"))
    assert classify_with_model(Ctx(), c, r, None).failure_class.value == "UNKNOWN"


def test_verifier_finds_report_entries_for_projects_in_a_subfolder():
    import json

    from execution.verifier import verify
    from qa_core.schemas import Evidence as Ev
    report = Ev(job_id="j", kind="result", uri="blob://x", sha256="0" * 64, size_bytes=1, source="pytest", labels={"file": "pytest-report.json"})
    data = json.dumps({"tests": [{"nodeid": "tests/qa_generated/test_generated.py::test_a", "outcome": "passed"}]}).encode()
    r = ExecutionResult(job_id="j", test_id="test:backend/tests/qa_generated/test_generated.py::test_a", status=StepStatus.PASS, duration_ms=12)
    v = verify(r, [report], lambda _e: data, "def test_a(client):\n    assert client.get('/').status_code == 200\n")
    assert v.verdict == "VERIFIED", v.checks
