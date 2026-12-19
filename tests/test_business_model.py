"""Business model from the PRD: states and transitions, decision tables, invariants; turned into test cases and questions."""
from __future__ import annotations

from pathlib import Path

from intelligence.service import IntelligenceService
from qa_core import requirements as R
from qa_core.business_model import build_model, model_cases, model_questions
from qa_core.orchestration import run_feature_workflow

PRDS = Path(__file__).parent / "fixtures" / "prds"


def _model(text: str):
    reqs = R.extract(text, "x.md")
    for r in reqs:
        R.review(r, text)
    return reqs, build_model(reqs)


def test_campaign_lifecycle_becomes_state_transition_tests_and_a_question():
    reqs, m = _model((PRDS / "bulk-email.md").read_text())
    sm = next(s for s in m.states if s.entity == "campaign")
    pairs = {(t.source, t.target) for t in sm.transitions}
    assert ("scheduled", "cancelled") in pairs and ("draft", "scheduled") in pairs and sm.terminal == ["cancelled"]
    titles = [c.title for c in model_cases(m, reqs, 1)]
    assert "EM-5: campaign scheduled → cancelled by cancel" in titles
    assert any(t.startswith("EM-5: a cancelled campaign cannot be") and "sent" in t for t in titles)
    assert any("while it is in progress" in q.text for q in model_questions(m))


def test_rules_by_plan_become_a_decision_table_with_open_cells():
    text = ("L-1: Free workspaces can create at most 3 projects.\nL-2: Pro workspaces can create at most 50 projects.\n"
            "L-3: Enterprise customers get dedicated support.\n")
    reqs, m = _model(text)
    tb = m.decision_tables[0]
    rows = {r.condition: r for r in tb.rows}
    assert rows["Free"].outcome == "at most 3 projects" and rows["Pro"].defined and not rows["Enterprise"].defined
    q = model_questions(m)[0]
    assert q.kind == "QUESTION" and "Enterprise" in q.text and set(q.requirement_ids) == {"L-1", "L-2"}
    assert {c.capability_id for c in model_cases(m, reqs, 1)} == {"boundary"}


def test_invariants_are_recognised():
    _, m = _model("I-1: A customer must never be charged twice for the same order.\nI-2: Only the account owner can delete the account.\n")
    kinds = {iv.requirement_id: iv.kind for iv in m.invariants}
    assert kinds == {"I-1": "never", "I-2": "only"}


def test_model_reaches_the_package_and_its_cases_count_for_coverage(tmp_path):
    svc = IntelligenceService(tmp_path / "ws")
    svc.create_requirements_product("mail")
    pkg = run_feature_workflow(svc, "mail", PRDS / "bulk-email.md", profile="quick", gateway=None, title="Bulk email")
    assert pkg.business_model and pkg.business_model.states
    em5 = next(t for t in pkg.traceability if t.requirement_id == "EM-5")
    model_case_ids = {c.id for c in pkg.test_cases if c.trace.notes == "business model"}
    assert any(lk.target in model_case_ids and lk.verdict == "RELEVANT" for lk in em5.links)
    assert any(i.source == "model:state-machine" for i in pkg.completeness.items)
