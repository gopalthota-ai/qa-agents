"""Executed requirement coverage: a requirement is green only when every designed scenario ran, was verified and passed."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from intelligence.service import IntelligenceService
from qa_core.coverage import release_effect, requirement_coverage
from qa_core.orchestration import run_feature_workflow
from qa_core.schemas import ExecutionResult, FailureClass, FailureClassification, StepStatus

PRD = """# Invoice export
R1. Only users with the billing admin role may export invoices. Other roles must receive 403.
R2. An export must only contain invoices belonging to the requesting user's tenant; invoices of other tenants must never appear.
R3. The existing CSV export format must remain backward compatible: existing columns keep their names and order.
R4. Exporting up to 10,000 invoices must complete within 5 seconds at the 95th percentile.
"""


def _pkg(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__"))
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True)
    svc = IntelligenceService(tmp_path / "ws")
    svc.onboard(repo, product_id="shop")
    doc = tmp_path / "prd.md"
    doc.write_text(PRD)
    return run_feature_workflow(svc, "shop", doc, profile="quick", gateway=None, title="Invoice export")


def test_requirement_takes_the_worst_outcome_of_its_scenarios(tmp_path):
    pkg = _pkg(tmp_path)
    from qa_core.coverage import _cases_for
    cases = {r.id: [c.id for c in _cases_for(pkg, r.id)] for r in pkg.requirements}
    assert all(cases[r] for r in ("R1", "R2", "R3"))
    results, cls, meta = [], [], {}

    def run(case_id, status, klass=None, verified=True):
        tid = f"test:tests/qa_generated/test_generated.py::t_{case_id}"
        meta[tid.split(":", 1)[1]] = {"case_id": case_id}
        r = ExecutionResult(job_id="j", test_id=tid, status=status, case_id=case_id, verifier_verdict="VERIFIED" if verified else "UNVERIFIED")
        results.append(r)
        if klass:
            cls.append(FailureClassification(test_id=tid, job_id="j", failure_class=klass, confidence=0.9))

    # scenarios can serve several requirements; pick ones that belong to a single requirement for the failing/blocked cases
    only = {r: [c for c in cs if sum(c in v for v in cases.values()) == 1] for r, cs in cases.items()}
    assert only["R2"] and only["R3"]
    for c in cases["R1"]:
        run(c, StepStatus.PASS)                                            # R1: every scenario verified passing
    run(only["R2"][0], StepStatus.FAIL, FailureClass.SUSPECTED_PRODUCT_DEFECT)   # R2: one scenario points at the product
    for c in cases["R2"]:
        if c != only["R2"][0] and c not in cases["R1"]:
            run(c, StepStatus.PASS)
    run(only["R3"][0], StepStatus.ERROR, FailureClass.DATA_ISSUE)         # R3: blocked by missing data
    # R4: nothing executed
    cov = {c.requirement_id: c for c in requirement_coverage(pkg, results, cls, meta)}
    assert cov["R1"].status == "PASSED" and cov["R1"].passed == cov["R1"].designed
    assert cov["R2"].status == "FAILED" and "suspected product defect" in cov["R2"].reason      # one passing scenario never makes it green
    assert cov["R3"].status == "BLOCKED" and "missing test data" in cov["R3"].reason
    assert cov["R4"].status in ("NOT_RUN", "NOT_DESIGNED")
    decision, actions = release_effect(list(cov.values()))
    assert decision == "BLOCKED" and any("R2" in a for a in actions) and any("R3" in a for a in actions)
    from qa_core.coverage import coverage_audit
    audit = coverage_audit(pkg, list(cov.values()), results, meta, decision)
    assert audit.requirements == 4 and audit.requirements_verified == 1 and audit.requirements_failed == 1
    assert audit.gaps[0].startswith("R2 failed") and any(g.startswith("R3 blocked") for g in audit.gaps)
    assert audit.critical_kinds >= 1 and audit.recommendation.startswith("BLOCK")


def test_passing_but_unverified_results_are_only_partial(tmp_path):
    pkg = _pkg(tmp_path)
    from qa_core.coverage import _cases_for
    cs = [c.id for c in _cases_for(pkg, "R1")]
    results, meta = [], {}
    for i, c in enumerate(cs):
        tid = f"test:x.py::t{i}"
        meta[tid.split(":", 1)[1]] = {"case_id": c}
        results.append(ExecutionResult(job_id="j", test_id=tid, status=StepStatus.PASS, case_id=c, verifier_verdict="VERIFIED" if i else "UNVERIFIED"))
    r1 = next(c for c in requirement_coverage(pkg, results, [], meta) if c.requirement_id == "R1")
    assert r1.status == ("PARTIAL" if len(cs) > 1 else "NOT_RUN") and r1.verified == len(cs) - 1
