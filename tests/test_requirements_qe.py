"""Requirement-driven QE: extraction keeps requirements whole, review derives criteria and questions from the text, and the
semantic audit never credits a requirement to an unrelated test (the review's invoice-export example)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from intelligence.service import IntelligenceService
from qa_core import requirements as R
from qa_core.orchestration import run_feature_workflow
from qa_core.schemas.planning import Requirement, Trace
from qa_core.schemas.planning import TestCase as Case

INVOICE_EXPORT = """# Feature: Invoice export

## Requirements

R1. Only users with the billing admin role may export invoices. Other roles must receive 403.

R2. An export must only contain invoices belonging to the requesting user's tenant; invoices of other tenants must never appear.

R3. The existing CSV export format must remain backward compatible: existing columns keep their names and order; new columns may only be appended.

R4. Exporting up to 10,000 invoices must complete within 5 seconds at the 95th percentile.
"""

VAGUE = """# Weekly digest
- The digest should be sent regularly and in a timely manner.
- It should include the most relevant leads and some useful stats.
- Users who are not interested should be able to opt out somehow.
"""


def test_labelled_items_stay_whole_and_unlabelled_prose_is_not_split():
    reqs = R.extract(INVOICE_EXPORT, "doc.md")
    assert [r.id for r in reqs] == ["R1", "R2", "R3", "R4"]
    assert "Other roles must receive 403" in reqs[0].text
    labelled = R.extract("AL-3. If the customer has no webhook saved, no alert is sent and nothing fails.\n", "d")
    assert [r.id for r in labelled] == ["AL-3"]          # labelled: a requirement even without "must"


def test_review_derives_criteria_from_the_requirements_own_facts():
    reqs = R.extract(INVOICE_EXPORT, "doc.md")
    for r in reqs:
        R.review(r)
    r1, r2, r3, r4 = reqs
    assert r1.kind == "authorization" and any("403" in a and "billing admin" in a for a in r1.acceptance)
    assert r2.kind == "tenant_isolation" and any("two customers" in a for a in r2.acceptance)
    assert r3.kind == "compatibility" and any("names and order" in a for a in r3.acceptance)
    assert r4.kind == "performance" and any("10,000 invoices" in a and "p95" in a and "5 seconds" in a for a in r4.acceptance)
    assert any("concurrency" in q for q in r4.questions)            # a number, but no load profile: ask
    assert all(r.testable for r in reqs)


def test_vague_document_yields_questions_not_tests():
    reqs = R.extract(VAGUE, "digest.md")
    for r in reqs:
        R.review(r)
    assert reqs and all(not r.testable for r in reqs)
    qs = [q for r in reqs for q in r.questions] + R.document_questions(reqs, VAGUE)
    assert any("how often" in q.lower() for q in qs) and any("relevant" in q.lower() for q in qs) and any("mechanism" in q.lower() for q in qs)
    assert any("email provider" in q for q in qs)


def test_relevance_rejects_the_reviews_false_coverage_and_keeps_real_links():
    perf = "Exporting up to 10,000 invoices must complete within 5 seconds at the 95th percentile."
    assert R.relevance(perf, "test:tests/test_assist.py::test_input_is_masked_before_the_model_sees_it")[0] == "UNRELATED"
    assert R.relevance("Only users with the billing admin role may export invoices", "endpoint:GET /export/invoices.csv")[0] == "RELEVANT"
    # parenthetical examples are context, not the subject
    sched = "The pipeline (discover, score, notify, generate, auto-approve) runs every 15 minutes and once at startup."
    assert R.relevance(sched, "test:tests/test_x.py::test_auto_approve_is_off_by_default")[0] != "RELEVANT"


def test_trace_prunes_unrelated_cases_and_reports_honest_coverage():
    r1 = Requirement(id="R1", text="Only users with the billing admin role may export invoices. Other roles must receive 403.")
    r4 = Requirement(id="R4", text="Exporting up to 10,000 invoices must complete within 5 seconds at the 95th percentile.")
    for r in (r1, r4):
        R.review(r)
    cases = R.design_cases(r1, 1)
    stray = Case(id="TC-099", title="AI assistant masks input before the model sees it", capability_id="ai_data_leakage",
                     expected=["masked"], trace=Trace(requirement_ids=["R4"]), generated_by="llm")
    traces, findings = R.trace([r1, r4], [*cases, stray], ["test:tests/test_assist.py::test_input_is_masked_before_the_model_sees_it"])
    by = {t.requirement_id: t for t in traces}
    assert by["R1"].status == "COVERED"
    assert by["R4"].status == "NOT_COVERED"                  # the stray case was the only link, and it is unrelated
    assert stray.trace.requirement_ids == [] and any("TC-099" in f for f in findings)
    assert not any(lk.target.startswith("test:tests/test_assist") for lk in by["R4"].links)


def test_model_can_only_remove_links():
    r = Requirement(id="R1", text="Only users with the billing admin role may export invoices.")
    R.review(r)
    cases = R.design_cases(r, 1)
    traces, _ = R.trace([r], cases, [], model_rejects={"R1": {cases[0].id}})
    link = next(lk for lk in traces[0].links if lk.target == cases[0].id)
    assert link.verdict == "UNRELATED" and link.judged_by == "model"


def test_feature_workflow_on_the_reference_app(tmp_path):
    src = Path(__file__).resolve().parents[1] / "examples" / "ref-app-py"
    repo = tmp_path / "repo"
    shutil.copytree(src, repo, ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__"))
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)
    svc = IntelligenceService(tmp_path / "ws")
    svc.onboard(repo, product_id="shop")
    doc = tmp_path / "invoice-export.md"
    doc.write_text(INVOICE_EXPORT)
    pkg = run_feature_workflow(svc, "shop", doc, profile="quick", gateway=None, title="Invoice export")
    assert [r.id for r in pkg.requirements] == ["R1", "R2", "R3", "R4"]
    by = {t.requirement_id: t for t in pkg.traceability}
    assert set(by) == {"R1", "R2", "R3", "R4"}
    credited = [lk.target for t in pkg.traceability for lk in t.links if lk.verdict == "RELEVANT"]
    assert not any("test_assist" in x for x in credited)
    r4_nodes = next(r for r in pkg.requirements if r.id == "R4").mapped_nodes
    assert not any(n.startswith("test:") for n in r4_nodes)
    assert all(t.status in ("COVERED", "PARTIAL") for t in pkg.traceability)
    assert any(c.capability_id in ("load", "volume") and "R4" in c.trace.requirement_ids for c in pkg.test_cases)
    assert pkg.requirement_review is not None
    # the PRD gets a test strategy written around its requirements
    st = pkg.prd_strategy
    assert st is not None and st.objectives and all(o.split(":", 1)[0] in {"R1", "R2", "R3", "R4"} for o in st.objectives)
    assert st.approach and all(a.requirement_ids for a in st.approach) and len(st.approach) <= 12
    assert "positive signal" not in st.summary and "capabilities are mandatory" not in st.summary
    from qa_core.orchestration.package import render_package, render_prd_strategy
    doc_md = render_prd_strategy(pkg)
    assert doc_md.startswith("# Test strategy: Invoice export") and "### 4. Approach" in doc_md
    assert "### 1. Summary" in render_package(pkg)


BILLING = """# Billing
BL-1: A user can subscribe to Starter or Pro. The subscription becomes active only after the payment signature is verified.
BL-2: Webhooks must be rejected unless the signature header matches an HMAC-SHA256 of the body with our webhook secret.
BL-3: Processing the same webhook event twice must not change the subscription twice.
BL-4: Cancelling a subscription keeps paid features until the end of the paid period, then falls back to Free.
BL-5: A user can only view or cancel their own subscription.
"""


def test_prd_strategy_is_written_around_the_requirements():
    from qa_core import prd_strategy
    reqs = R.extract(BILLING, "billing.md")
    for r in reqs:
        R.review(r, BILLING)
    st = prd_strategy.build("Billing", reqs, [], [], [], [], [])
    assert st.risk_level == "HIGH" and any("money" in a for a in st.risk_areas)
    kinds = {a.kind: a for a in st.approach}
    assert kinds["Idempotency"].requirement_ids == ["BL-3"] and kinds["Idempotency"].priority == "P1"
    assert "BL-5" in kinds["Data isolation"].requirement_ids
    assert "BL-4" in kinds["Time and scheduling"].requirement_ids
    assert "Performance" not in kinds and "AI output quality" not in kinds and "Model quality" not in kinds   # nothing the requirements don't call for
    assert "Model quality" in {x.kind for x in st.not_included}
    assert st.objectives[0].startswith("BL-1: A user can subscribe") and "signature is verified" in st.objectives[0]
    assert any("stub" in d for d in st.test_data) and any("two users" in d for d in st.test_data)
    assert st.matrix["BL-3"] and "Functional (API)" in st.matrix["BL-1"]


def test_every_kind_of_testing_says_why_and_omissions_are_explained():
    from qa_core import prd_strategy
    from qa_core.orchestration.package import render_prd_strategy  # noqa: F401  (rendering covered by the reference-app test)
    reqs = R.extract(BILLING, "billing.md")
    for r in reqs:
        R.review(r, BILLING)
    st = prd_strategy.build("Billing", reqs, [], [], [], [], [])
    idem = next(a for a in st.approach if a.kind == "Idempotency")
    assert idem.risk and idem.impact and "P1" in idem.priority_why
    assert idem.reasons[0].requirement_id == "BL-3" and "twice" in idem.reasons[0].quote and idem.reasons[0].signal
    assert all(a.reasons and all(r.requirement_id in a.requirement_ids for r in a.reasons) for a in st.approach)
    skipped = {x.kind: x for x in st.not_included}
    assert "Performance" in skipped and "response times" in skipped["Performance"].reason and skipped["Performance"].revisit_when
    assert not ({a.kind for a in st.approach} & set(skipped))       # a kind is either in the approach or explained as left out


def test_ai_requirements_get_model_quality_as_well_as_output_quality():
    from qa_core import prd_strategy
    doc = "# Search\nS-1: The model summarises the top results; the summary must not invent facts.\nS-2: The results page shows a button to save the search.\n"
    reqs = R.extract(doc, "search.md")
    for r in reqs:
        R.review(r, doc)
    st = prd_strategy.build("Search", reqs, [], [], [], [], [], no_code=True)
    kinds = [a.kind for a in st.approach]
    assert "AI output quality" in kinds and "Model quality" in kinds
    mq = next(a for a in st.approach if a.kind == "Model quality")
    assert mq.requirement_ids == ["S-1"] and mq.reasons[0].quote and mq.risk and "evaluation set" in mq.how
    assert "Model quality" in st.matrix["S-1"] and "Model quality" not in st.matrix["S-2"]
    assert any("model" in r.risk.lower() and r.requirement_ids == ["S-1"] for r in st.risks)
    assert any("evaluation set" in d for d in st.test_data) and any("pinned" in e for e in st.environments)
    assert any("last accepted run" in c for c in st.exit_criteria)
    assert "Model quality" not in {x.kind for x in st.not_included}
