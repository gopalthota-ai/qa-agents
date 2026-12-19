"""Requirement completeness: what the PRD forgot, labelled honestly, from the core and domain packs."""
from __future__ import annotations

from pathlib import Path

from intelligence.service import IntelligenceService
from qa_core import requirements as R
from qa_core.completeness import review_completeness
from qa_core.orchestration import run_feature_workflow

PRDS = Path(__file__).parent / "fixtures" / "prds"


def _review(name: str, text: str | None = None):
    t = text if text is not None else (PRDS / name).read_text()
    reqs = R.extract(t, name)
    for r in reqs:
        R.review(r, t)
    return reqs, review_completeness(reqs, t)


def test_bulk_email_prd_raises_what_a_senior_reviewer_would():
    _, cr = _review("bulk-email.md")
    assert cr.domains == ["core", "email"]
    by = {i.id: i for i in cr.items}
    sup = by["EMAIL-SUPPRESSION-001"]
    assert sup.kind == "OBLIGATION" and sup.severity == "critical" and "EM-4" in sup.requirement_ids
    assert any("during a retry" in s for s in sup.scenarios) and "CAN-SPAM Act" in sup.references
    assert by["EMAIL-ACCEPTED-014"].requirement_ids == ["EM-3"]          # "returns 202" only queues it
    assert by["EMAIL-DEDUP-007"].kind == "DERIVED"
    assert {"core-schedule-timezone", "core-cancel-in-flight", "core-async-failure", "core-who-may"} <= set(by)
    assert by["EMAIL-TRACKING-010"].kind == "ASSUMPTION"
    assert "payments" not in cr.domains                                   # one mention of a plan is not a payments product
    assert all(len(i.requirement_ids) <= 3 for i in cr.items)


def test_payments_prd_finds_a_contradiction_and_money_rules():
    _, cr = _review("subscriptions.md")
    assert "payments" in cr.domains
    by = {i.id: i for i in cr.items}
    c = by["contradiction-project"]
    assert c.kind == "CONTRADICTION" and set(c.requirement_ids) == {"PAY-2", "PAY-5"} and "20" in c.text and "25" in c.text
    assert by["PAY-IDEMPOTENT-001"].kind == "DERIVED" and by["PAY-ENTITLEMENT-008"].severity == "critical"
    assert "PAY-REFUND-005" in by and "PAY-WEBHOOK-ORDER-002" in by and "PAY-PCI-009" in by
    assert cr.items[0].kind == "CONTRADICTION"                            # most important first


def test_rules_stay_quiet_when_the_prd_already_covers_them():
    text = ("EM-1: A marketer sends a campaign to contact lists. Suppressed contacts (unsubscribed, complained, hard-bounced) are never sent to, "
            "including when they unsubscribe during sending.\nEM-2: Duplicate addresses across lists receive the campaign once.\n")
    _, cr = _review("x.md", text)
    ids = {i.id for i in cr.items}
    assert "EMAIL-SUPPRESSION-001" not in ids and "EMAIL-DEDUP-007" not in ids and "core-bulk-duplicates" not in ids


def test_derived_requirements_become_scenarios_of_their_requirement(tmp_path):
    svc = IntelligenceService(tmp_path / "ws")
    svc.create_requirements_product("mail")
    pkg = run_feature_workflow(svc, "mail", PRDS / "bulk-email.md", profile="quick", gateway=None, title="Bulk email")
    assert pkg.completeness is not None and pkg.completeness.items
    derived = [c for c in pkg.test_cases if c.generated_by == "domain"]
    assert derived and all(c.trace.notes.startswith("derived: ") for c in derived)
    em3 = next(t for t in pkg.traceability if t.requirement_id == "EM-3")
    assert any(lk.kind == "case" and lk.verdict == "RELEVANT" and lk.target in {c.id for c in derived} for lk in em3.links)
    st = pkg.prd_strategy
    assert any("Possible obligation" in r.risk for r in st.risks) and any("time zone" in q for q in st.open_questions)
    from qa_core.orchestration.package import render_prd_strategy
    assert "### 0. What the PRD doesn't say" in render_prd_strategy(pkg)
