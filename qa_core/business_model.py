"""Business model of a PRD: entity states and transitions, decision tables, and invariants.

Extracted deterministically from the requirements' own words:
- **states and transitions**: an entity named with a state adjective ("a scheduled campaign") and an action verb on it ("cancel") gives a
  transition (scheduled → cancelled); "X becomes Y" / "falls back to Y" gives one directly. Terminal states (cancelled, deleted, expired…)
  are terminal: a derived negative test checks that nothing moves out of them.
- **decision tables**: a rule that varies along a dimension the PRD names (plans, roles) gets one row per value; cells the PRD defines
  become test cases, cells it leaves open become questions.
- **invariants**: "never", "exactly once", "at most once", "cannot exceed", "only … can": checked after every scenario.
"""

from __future__ import annotations

import re
from typing import Any

from qa_core.schemas.planning import (
    BusinessModel,
    CompletenessItem,
    DecisionRow,
    DecisionTable,
    Invariant,
    Requirement,
    StateModel,
    TestCase,
    Trace,
    Transition,
)

STATE_WORDS = ["draft", "scheduled", "queued", "sending", "running", "paused", "sent", "delivered", "bounced", "failed", "cancelled", "canceled",
               "completed", "active", "inactive", "pending", "approved", "rejected", "published", "archived", "deleted", "expired", "suspended",
               "trialing", "past due", "refunded", "free", "verified", "unverified", "open", "closed", "resolved", "disabled", "enabled", "locked"]
TERMINAL = {"cancelled", "canceled", "deleted", "expired", "refunded", "completed", "closed", "rejected", "archived"}
# action verb → resulting state
VERB_STATE = [(r"cancel\w*", "cancelled"), (r"schedul\w*", "scheduled"), (r"pause\w*", "paused"), (r"resum\w*", "running"), (r"approv\w*", "approved"),
              (r"reject\w*", "rejected"), (r"publish\w*", "published"), (r"archiv\w*", "archived"), (r"delet\w*", "deleted"), (r"expir\w*", "expired"),
              (r"suspend\w*", "suspended"), (r"refund\w*", "refunded"), (r"activat\w*", "active"), (r"complet\w*|finish\w*", "completed"),
              (r"send (it )?now|send\w*", "sending"), (r"creat\w*", "draft")]
PARTICIPLE = {"send": "sent", "schedule": "scheduled", "cancel": "cancelled", "pause": "paused", "resume": "resumed", "approve": "approved",
              "reject": "rejected", "publish": "published", "archive": "archived", "delete": "deleted", "refund": "refunded", "activate": "activated"}
STATE_RX = "|".join(sorted((re.escape(s) for s in STATE_WORDS), key=len, reverse=True))
NOUN = r"([a-z][a-z]+)"
ARTICLE = r"(?:a|an|the|their|its|each|any)"


def _norm(s: str) -> str:
    return "cancelled" if s == "canceled" else s.lower()


def _entity(word: str) -> str:
    w = word.lower()
    return w[:-1] if w.endswith("s") and not w.endswith("ss") else w


def extract_states(reqs: list[Requirement]) -> list[StateModel]:
    models: dict[str, StateModel] = {}

    def model(ent: str) -> StateModel:
        return models.setdefault(ent, StateModel(entity=ent))

    for r in reqs:
        t = r.text
        # "a scheduled campaign" → the entity has this state; an action verb on it is a transition out of it
        for m in re.finditer(rf"\b(\w+)\s+{ARTICLE}\s+({STATE_RX})\s+{NOUN}\b", t, re.IGNORECASE):
            verb, state, ent = m.group(1).lower(), _norm(m.group(2)), _entity(m.group(3))
            to = next((st for rx, st in VERB_STATE if re.fullmatch(rx, verb)), None)
            sm = model(ent)
            sm.states = list(dict.fromkeys([*sm.states, state, *([to] if to else [])]))
            if to and to != state:
                sm.transitions.append(Transition(source=state, target=to, trigger=verb, requirement_id=r.id))
        # "X becomes / falls back to / changes to / is set to Y"
        for m in re.finditer(rf"\b{NOUN}\s+(?:becomes?|falls? back to|changes? to|moves? to|is set to|turns?)\s+(?:\w+\s+)?({STATE_RX})\b", t, re.IGNORECASE):
            ent, state = _entity(m.group(1)), _norm(m.group(2))
            if ent in ("it", "this", "that", "which", "then"):
                ent = next(iter(models), ent)
            sm = model(ent)
            sm.states = list(dict.fromkeys([*sm.states, state]))
            prev = sm.states[-2] if len(sm.states) > 1 else "(any)"
            sm.transitions.append(Transition(source=prev, target=state, trigger="becomes", requirement_id=r.id))
        # an action on a plain entity ("cancel a campaign", "send it now or schedule it") from its initial state
        for m in re.finditer(rf"\b(create|schedule|cancel|send|pause|approve|reject|publish|archive|delete|refund|activate)\w*\s+(?:it\s+(?:now|later)?|{ARTICLE}\s+{NOUN})",
                             t, re.IGNORECASE):
            verb = m.group(1).lower()
            ent = _entity(m.group(2)) if m.group(2) else (next(iter(models)) if models else None)
            if not ent or ent in STATE_WORDS:
                continue
            to = next((st for rx, st in VERB_STATE if re.fullmatch(rx, verb)), None)
            if not to:
                continue
            sm = model(ent)
            source = "(new)" if verb == "create" else (sm.states[0] if sm.states and sm.states[0] != to else "draft")
            sm.states = list(dict.fromkeys([*([source] if source not in ("(new)",) else []), *sm.states, to]))
            if not any(x.source == source and x.target == to for x in sm.transitions):
                sm.transitions.append(Transition(source=source, target=to, trigger=verb, requirement_id=r.id))
    out = []
    for sm in models.values():
        if len(sm.states) < 2 and not sm.transitions:
            continue
        sm.terminal = [s for s in sm.states if s in TERMINAL]
        seen, uniq = set(), []
        for tr in sm.transitions:
            key = (tr.source, tr.target)
            if key not in seen:
                seen.add(key)
                uniq.append(tr)
        sm.transitions = uniq
        out.append(sm)
    return out


PLAN = r"\b(Free|Starter|Basic|Pro|Plus|Team|Business|Premium|Enterprise)\b(?:\s+(?:plan|tier|customers?|users?|accounts?|workspaces?))?"
LIMIT = r"\b(?:at most|up to|no more than|maximum of|max\.?)\s+([\d,]+)\s+([a-z]+(?:\s+per\s+\w+)?)"


def extract_decision_tables(reqs: list[Requirement], roles: list[str] | None = None) -> list[DecisionTable]:
    """Rules that vary by plan: one row per plan the PRD names, with the limit it states or 'not specified'."""
    text = " ".join(r.text for r in reqs)
    plans = list(dict.fromkeys(m.group(1).title() for m in re.finditer(PLAN, text)))
    tables: dict[str, DecisionTable] = {}
    for r in reqs:
        for sent in re.split(r"(?<=[.;])\s+", r.text):
            lim = list(re.finditer(LIMIT, sent, re.IGNORECASE))
            if not lim:
                continue
            for m in lim:
                what = re.sub(r"s\b", "", m.group(2).lower())
                # the plan this limit belongs to: the nearest plan name before it in the sentence, else any plan in the sentence
                before = sent[: m.start()]
                plan_hits = list(re.finditer(PLAN, before)) or list(re.finditer(PLAN, sent))
                plan = plan_hits[-1].group(1).title() if plan_hits else None
                if not plan:
                    continue
                tb = tables.setdefault(what, DecisionTable(rule=f"maximum {m.group(2)}", dimension="plan"))
                tb.requirement_ids = list(dict.fromkeys([*tb.requirement_ids, r.id]))
                tb.rows.append(DecisionRow(condition=plan, outcome=f"at most {m.group(1)} {m.group(2)}", requirement_id=r.id, defined=True))
    out = []
    for tb in tables.values():
        if len(plans) >= 2 or len(tb.rows) >= 2:
            have = {row.condition for row in tb.rows}
            for p in plans:
                if p not in have:
                    tb.rows.append(DecisionRow(condition=p, outcome="not specified", defined=False))
            out.append(tb)
    return out


INVARIANT_RX = [
    (r"\bmust never\b|\bnever\b", "never"), (r"\bexactly once\b", "exactly once"), (r"\bat most once\b|\bonly once\b|\bmust not\b[^.]*\btwice\b", "at most once"),
    (r"\bcannot exceed\b|\bmust not exceed\b|\bnever exceed\w*\b|\bat most\b", "upper bound"), (r"\bonly (?:the |a |an )?\w+(?: \w+)? (?:can|may)\b", "only"),
    (r"\balways\b", "always"),
]


def extract_invariants(reqs: list[Requirement]) -> list[Invariant]:
    out = []
    for r in reqs:
        for sent in re.split(r"(?<=[.;])\s+", r.text):
            for rx, kind in INVARIANT_RX:
                if re.search(rx, sent, re.IGNORECASE):
                    out.append(Invariant(text=sent.strip().rstrip("."), kind=kind, requirement_id=r.id))
                    break
    return out


def build_model(reqs: list[Requirement]) -> BusinessModel:
    testable = [r for r in reqs if r.testable is not False]
    return BusinessModel(states=extract_states(testable), decision_tables=extract_decision_tables(testable), invariants=extract_invariants(testable))


def model_cases(model: BusinessModel, reqs: list[Requirement], start: int) -> list[TestCase]:
    """State-transition cases (each stated transition, and nothing leaves a terminal state) and decision-table cases (each defined row)."""
    by_id = {r.id: r for r in reqs}
    out: list[TestCase] = []
    i = start

    def add(rid: str, title: str, cap: str, pre: list[str], steps: list[str], exp: list[str], kind: str) -> None:
        nonlocal i
        req = by_id.get(rid)
        if req is None:
            return
        out.append(TestCase(id=f"TC-{i:03d}", title=f"{rid}: {title}", capability_id=cap, type=kind, priority="P1", preconditions=pre, steps=steps, expected=exp,
                            trace=Trace(node_ids=list(req.mapped_nodes), requirement_ids=[rid], notes="business model"),
                            automation_candidate=True, automation_target="pytest", generated_by="domain"))
        i += 1

    for sm in model.states:
        for tr in sm.transitions:
            add(tr.requirement_id, f"{sm.entity} {tr.source} → {tr.target} by {tr.trigger}"[:140], "state_transition",
                [f"a {sm.entity} in state {tr.source}"], [f"{tr.trigger} the {sm.entity}"], [f"the {sm.entity} is {tr.target}"], "state_transition")
        for term in sm.terminal:
            rid = next((tr.requirement_id for tr in sm.transitions if tr.target == term), None)
            others = [tr for tr in sm.transitions if tr.source not in (term, "(new)") and tr.target != term and tr.trigger != "becomes"][:3]
            if rid and others:
                done = sorted({PARTICIPLE.get(o.trigger, o.trigger + "ed") for o in others})
                verbs = ", ".join(done[:-1]) + (" or " if len(done) > 1 else "") + done[-1]
                add(rid, f"a {term} {sm.entity} cannot be {verbs}"[:140], "state_transition",
                    [f"a {sm.entity} in state {term}"], [f"try to {o.trigger} it" for o in others], [f"refused; the {sm.entity} stays {term}"], "negative")
    for tb in model.decision_tables:
        for row in tb.rows:
            if row.defined and row.requirement_id:
                add(row.requirement_id, f"{tb.dimension} {row.condition}: {row.outcome}"[:140], "boundary",
                    [f"a {row.condition} account at the limit"], ["try one more"], [f"{row.outcome}; the next one is refused"], "boundary")
    return out


def model_questions(model: BusinessModel) -> list[CompletenessItem]:
    """Open cells of decision tables and missing transitions become questions for the PRD's author."""
    out = []
    for tb in model.decision_tables:
        open_ = [row.condition for row in tb.rows if not row.defined]
        if open_:
            out.append(CompletenessItem(id=f"model-table-{re.sub(r'[^a-z]+', '-', tb.rule.lower()).strip('-')}", kind="QUESTION", category="business rules",
                                        severity="high", requirement_ids=tb.requirement_ids, source="model:decision-table",
                                        text=f"What is the {tb.rule} for {', '.join(open_)}? The PRD states it only for "
                                             f"{', '.join(r.condition for r in tb.rows if r.defined)}.",
                                        why="An undefined cell of a business rule has no correct answer to test against."))
    for sm in model.states:
        if any(s in sm.states for s in ("sending", "running")) and not any(tr.source in ("sending", "running") for tr in sm.transitions):
            rid = sm.transitions[0].requirement_id if sm.transitions else ""
            out.append(CompletenessItem(id=f"model-state-{sm.entity}-in-progress", kind="QUESTION", category="state machine", severity="high",
                                        requirement_ids=[rid] if rid else [], source="model:state-machine",
                                        text=f"What can happen to a {sm.entity} while it is in progress (cancel, pause, fail)? The PRD gives no way out of that state.",
                                        why="A state with no exits leaves stuck items when something goes wrong."))
    return out


def as_dict(model: BusinessModel) -> dict[str, Any]:
    return model.model_dump()
