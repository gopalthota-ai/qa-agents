"""Specialist test architects: each reviews the PRD for its own area, grounded in the requirements, and raises the gaps."""
from __future__ import annotations

from qa_core import requirements as R
from qa_core.specialists import build_specialists

BILLING = """# Billing
BL-1: A user can subscribe to Starter or Pro. The subscription becomes active only after the payment signature is verified.
BL-2: Stripe webhooks must be rejected unless the signature header matches an HMAC-SHA256 of the body with our webhook secret. If the secret is not configured, every webhook must be rejected.
BL-3: Processing the same webhook event twice must not change the subscription twice.
BL-4: Cancelling a subscription keeps paid features until the end of the paid period, then falls back to Free.
BL-5: A user can only view or cancel their own subscription.
"""

SEARCH = """# Search
S-1: Search results must be returned within 300 ms at the 95th percentile for 10,000 projects.
S-2: The model summarises the top results; the summary must not invent facts.
S-3: The results page shows a button to save the search.
"""


def _plans(doc: str, slos=None):
    reqs = R.extract(doc, "prd.md")
    for r in reqs:
        R.review(r, doc)
    return {p.area: p for p in build_specialists(reqs, ["No requirement says what happens on errors or outages?"], slos, no_code=True)}


def test_billing_prd_gets_security_reliability_and_integrity_architects_with_a_threat_model():
    p = _plans(BILLING)
    sec = p["security"]
    assert sec.verdict == "NEEDED"
    refs = " ".join(m.reference for m in sec.model)
    assert "API1" in refs and "API8" in refs and "Spoofing" in refs           # BOLA (BL-5), misconfiguration (secret unset), forged webhooks
    assert any(m.title.startswith("Signing secret") and m.requirement_ids == ["BL-2"] for m in sec.model)
    assert any("replay" in g.lower() for g in sec.gaps)
    rel = p["reliability"]
    assert rel.verdict == "NEEDED" and any(m.title.startswith("stripe") and set(m.requirement_ids) >= {"BL-2", "BL-3"} for m in rel.model)
    assert any("outage" in g for g in rel.gaps)                               # the PRD's open question is raised by the architect who owns it
    data = p["data"]
    assert {m.reference for m in data.model} >= {"idempotency", "reconciliation", "state machine"}
    perf = p["performance"]
    assert perf.verdict == "BASELINE" and any("response time" in g for g in perf.gaps) and any(t.name == "Spike test" for t in perf.tests)
    assert p["ux"].verdict == "NOT_NEEDED" and p["ai"].verdict == "NOT_NEEDED"
    assert all(a for x in p.values() if x.verdict != "NOT_NEEDED" for a in (x.tests, x.exit_criteria))


def test_stated_targets_drive_the_performance_plan_and_ai_and_ui_architects_join_when_called_for():
    p = _plans(SEARCH, slos={"default": {"p95_ms": 800}})
    perf = p["performance"]
    assert perf.verdict == "NEEDED" and any(t.name == "Volume test" for t in perf.tests)
    assert any("300 ms" in m.reference for m in perf.model if "S-1" in m.requirement_ids)       # the PRD's own target wins over the product SLO
    assert p["ai"].verdict == "NEEDED" and any("injection" in t.name.lower() for t in p["ai"].tests)
    assert {"Model regression", "Consistency and bias", "Latency, cost and fallback"} <= {t.name for t in p["ai"].tests}
    assert any("last accepted run" in c for c in p["ai"].exit_criteria)
    assert p["ux"].verdict == "NEEDED" and any("WCAG" in t.why for t in p["ux"].tests)


def test_performance_architect_does_the_capacity_math_and_labels_assumptions():
    from qa_core.specialists import performance
    text = "E-1: The platform sends 100 million emails per day.\n"
    reqs = R.extract(text, "x.md")
    for r in reqs:
        R.review(r, text)
    p = performance(reqs, {}, no_code=True)
    calc = {c.metric: c for c in p.calculations}
    assert calc["average throughput"].value == "1,157 per second"
    assert calc["peak throughput"].value == "11,574 per second" and calc["peak throughput"].basis.startswith("assumption")
    assert calc["stress level"].value == "23,148 per second"
    assert calc["time to clear the backlog"].value == "60 minutes"
    assert any("10×" in a for a in p.assumptions) and any("100 KB" in a for a in p.assumptions)
    assert any("recovery time" in g for g in p.gaps)


def test_stated_peak_replaces_the_assumption():
    from qa_core.specialists import performance
    text = "R-1: The API handles 200 requests per second on average, with peak traffic at 3 times the average.\n"
    reqs = R.extract(text, "x.md")
    for r in reqs:
        R.review(r, text)
    calc = {c.metric: c for c in performance(reqs, {}, no_code=True).calculations}
    assert calc["peak throughput"].value == "600 per second" and calc["peak throughput"].basis.startswith("from the PRD")


def test_reliability_architect_covers_asynchronous_failure_modes():
    from pathlib import Path
    text = (Path(__file__).parent / "fixtures" / "prds" / "bulk-email.md").read_text()
    reqs = R.extract(text, "x.md")
    for r in reqs:
        R.review(r, text)
    rel = {p.area: p for p in build_specialists(reqs, [], None, no_code=True)}["reliability"]
    titles = {m.title for m in rel.model}
    assert {"Duplicate message", "Out-of-order events", "Poison message", "Dead-letter replay", "Backpressure", "Consumer restart"} <= titles
    assert rel.tests[0].name == "End-to-end outcome checks" and "202" in rel.tests[0].why
    assert any("eventual-consistency" in g for g in rel.gaps)
    assert sum(m.title.startswith("Background job") for m in rel.model) == 1


def test_quotas_and_caps_are_not_treated_as_platform_volume():
    from qa_core.specialists import performance
    text = "Q-1: Each workspace can send at most 50,000 emails per day on the Pro plan.\nQ-2: Campaigns are sent by background workers.\n"
    reqs = R.extract(text, "x.md")
    for r in reqs:
        R.review(r, text)
    p = performance(reqs, {}, no_code=True)
    assert not p.calculations and any("total volume" in g for g in p.gaps)
