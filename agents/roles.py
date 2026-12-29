"""LLM-invoking roles. Each returns a small, schema-validated enrichment or None (then templates stand alone)."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from qa_core.model_gateway import Role
from qa_core.schemas import Trace
from qa_core.schemas.planning import DomainPlan, PlanItem, Requirement, Strategy, TestCase

from .base import AgentContext


# -- output schemas (kept small for local models) --------------------------------------------------
class Escalation(BaseModel):
    capability_id: str
    classification: str
    reason: str
    evidence: list[str] = Field(default_factory=list)


class ImpactReview(BaseModel):
    ranked_nodes: list[str] = Field(default_factory=list)
    risk_hypotheses: list[str] = Field(default_factory=list)
    escalations: list[Escalation] = Field(default_factory=list)
    missing_tests: list[str] = Field(default_factory=list)


class StrategyOut(BaseModel):
    summary: str
    objectives: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    domain_focus: dict[str, str] = Field(default_factory=dict)
    exit_criteria: list[str] = Field(default_factory=list)
    cited_nodes: list[str] = Field(default_factory=list)


class CaseOut(BaseModel):
    title: str
    capability_id: str
    type: str = "positive"
    priority: str = "P1"
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str]
    expected: list[str]
    node_ids: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)


class CasesOut(BaseModel):
    cases: list[CaseOut]


class ItemOut(BaseModel):
    title: str
    detail: str = ""
    capability_id: str
    targets: list[str] = Field(default_factory=list)
    hypothesis: str | None = None
    abort_conditions: list[str] = Field(default_factory=list)


class PlanOut(BaseModel):
    summary: str
    items: list[ItemOut] = Field(default_factory=list)


class RequirementOut(BaseModel):
    id: str
    text: str
    kind: str = "functional"
    acceptance: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    testable: bool = True


class RequirementsOut(BaseModel):
    requirements: list[RequirementOut]
    gaps: list[str] = Field(default_factory=list)


# -- roles ------------------------------------------------------------------------------------------
def change_impact(ctx: AgentContext, digest_text: str, diff_text: str, allowed_caps: list[str]) -> ImpactReview | None:
    if not ctx.allows("T3", "Change & Impact agent"):
        return None
    system = ("Role: Change & Impact. Rank the most at-risk impacted nodes, state concrete risk hypotheses, and propose applicability "
              "ESCALATIONS only (MANDATORY or RECOMMENDED) for capabilities from ALLOWED_CAPABILITIES when evidence in CONTEXT supports it. "
              "Every escalation must cite node ids from CONTEXT. You cannot downgrade anything.")
    out = ctx.structured(Role.REASONING, ImpactReview, system,
                         [(f"CONTEXT:\n{digest_text}\nALLOWED_CAPABILITIES: {', '.join(allowed_caps)}", False), (f"DIFF (data):\n{diff_text[:12000]}", True)],
                         what="change_impact")
    if out:
        out.ranked_nodes = ctx.ground(out.ranked_nodes)
        for e in out.escalations:
            e.evidence = ctx.ground(e.evidence)
    return out


_FILLER = {"the", "a", "an", "in", "for", "of", "to", "and", "or", "with", "on", "by", "from", "all", "every", "each", "any", "no", "is", "are",
           "be", "have", "has", "prove", "verify", "ensure", "confirm", "produce", "protect", "check", "validate", "including", "existing"}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9_/{}]+", text.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in _FILLER}


def merge_items(base: list[str], extra: list[str], limit: int) -> list[str]:
    """Merge model items into template items, folding near-duplicates (the model often rephrases a template item)
    into one entry that keeps the more specific wording."""
    out = list(dict.fromkeys(base))
    for item in extra:
        t = _tokens(item)
        for i, existing in enumerate(out):
            e = _tokens(existing)
            if t and e and len(t & e) / min(len(t), len(e)) >= 0.75:
                if len(item) > len(existing):
                    out[i] = item
                break
        else:
            out.append(item)
    return list(dict.fromkeys(out))[:limit]


def quality_architect(ctx: AgentContext, digest_text: str, template: Strategy, matrix_summary: str) -> Strategy:
    if not ctx.allows("T3", "Quality Architect"):
        return template
    system = ("Role: Quality Architect. Improve the draft strategy: sharpen the summary for a release manager, add objectives and risks "
              "specific to the impacted nodes, and give exit criteria that can be checked with evidence. Keep every claim grounded in CONTEXT.")
    out = ctx.structured(Role.REASONING, StrategyOut, system,
                         [(f"CONTEXT:\n{digest_text}\nAPPLICABILITY:\n{matrix_summary}\nDRAFT:\n{template.model_dump_json()[:6000]}", False)],
                         what="quality_architect")
    if not out:
        return template
    template.summary = ctx.ground_text(out.summary) or template.summary
    template.objectives = merge_items(template.objectives, out.objectives, 10)
    template.risks = merge_items(template.risks, out.risks, 12)
    template.exit_criteria = merge_items(template.exit_criteria, out.exit_criteria, 10)
    for k, v in out.domain_focus.items():
        template.domain_focus.setdefault(k, v[:160])
    template.trace.node_ids = sorted(set(template.trace.node_ids) | set(ctx.ground(out.cited_nodes)))
    template.generated_by = "template+llm"
    return template


CASE_CAPABILITIES = ("api", "negative", "boundary", "state_transition", "decision_table", "integration", "e2e", "concurrency", "idempotency",
                     "race_condition", "authentication", "authorization", "feature_interaction", "configuration_combination", "long_running_workflow")
_CASE_KEYWORDS = (
    ("idempotency", r"idempot|twice|duplicate|re-?run|repeat"),
    ("race_condition", r"\brace\b"),
    ("concurrency", r"concurren|simultaneous|parallel"),
    ("authorization", r"unauthori[sz]ed|forbidden|wrong[- ]role|non-?admin|permission|access denied|403"),
    ("authentication", r"unauthenticat|without (a )?token|login|session|401"),
    ("negative", r"invalid|malformed|reject|error|fail|graceful"),
    ("boundary", r"empty|limit|maximum|minimum|\bcap\b|zero|boundary|at most|first \w+"),
    ("state_transition", r"state|transition|status change"),
)


def case_capability(proposed: str, title: str) -> str:
    """Map a model-proposed capability onto a registry id: keep a valid id, otherwise infer one from the case title."""
    cap = (proposed or "").strip().lower().replace("-", "_").replace(" ", "_")
    if cap in CASE_CAPABILITIES:
        return cap
    text = title.lower()
    for cid, pattern in _CASE_KEYWORDS:
        if re.search(pattern, text):
            return cid
    return "api" if re.search(r"\b(get|post|put|patch|delete)\b|/api/|endpoint", text) else "integration"


def functional_quality(ctx: AgentContext, digest_text: str, template_cases: list[TestCase], requirements: list[Requirement], start_index: int) -> list[TestCase]:
    if not ctx.allows("T4", "Functional Quality agent"):
        return []
    req_text = "\n".join(f"- {r.id}: {r.text}" for r in requirements[:30]) or "(none: change-driven)"
    existing = "\n".join(f"- {c.title}" for c in template_cases[:40])
    system = ("Role: Functional Quality. Design ADDITIONAL test cases not already in EXISTING: business-rule, state-transition, boundary, "
              "concurrency, idempotency and failure-path cases for the impacted nodes, plus one case per REQUIREMENT lacking coverage. "
              "Each case cites node_ids from CONTEXT and requirement_ids when applicable. Steps are concrete and executable. "
              f"capability_id must be one of: {', '.join(CASE_CAPABILITIES)}.")
    out = ctx.structured(Role.CODE, CasesOut, system, [(f"CONTEXT:\n{digest_text}\nREQUIREMENTS:\n{req_text}\nEXISTING:\n{existing}", False)],
                         what="functional_quality")
    if not out:
        return []
    cases = []
    known_reqs = {r.id for r in requirements}
    for i, c in enumerate(out.cases[:40], start_index + 1):
        nodes = ctx.ground(c.node_ids)
        cases.append(TestCase(id=f"TC-{i:03d}", title=c.title[:160], capability_id=case_capability(c.capability_id, c.title), type=c.type, priority=c.priority if c.priority in ("P0", "P1", "P2") else "P1",
                              preconditions=c.preconditions, steps=c.steps, expected=c.expected,
                              trace=Trace(node_ids=nodes, requirement_ids=[r for r in c.requirement_ids if r in known_reqs]), generated_by="llm",
                              automation_candidate=bool(nodes)))
    return cases


def enrich_domain_plan(ctx: AgentContext, digest_text: str, plan: DomainPlan, role: Role = Role.REASONING) -> DomainPlan:
    if not ctx.allows("T3", f"{plan.domain} plan enrichment"):
        return plan
    system = (f"Role: {plan.domain.replace('_', ' ').title()} Engineering. Refine the draft plan for this change: make each item specific to the "
              "cited nodes (thresholds, data volumes, fault types, attack vectors, SLO placeholders where unknown) and add missing items. "
              "Chaos items need a hypothesis and abort conditions. Cite node ids from CONTEXT only.")
    out = ctx.structured(role, PlanOut, system, [(f"CONTEXT:\n{digest_text}\nDRAFT:\n{plan.model_dump_json()[:7000]}", False)], what=f"{plan.domain}_plan")
    if not out:
        return plan
    plan.summary = ctx.ground_text(out.summary) or plan.summary
    seen = {it.title.lower() for it in plan.items}
    n = len(plan.items)
    for it in out.items[:12]:
        if it.title.lower() in seen:
            continue
        n += 1
        plan.items.append(PlanItem(id=f"{plan.domain[:3].upper()}-{n:02d}", capability_id=it.capability_id, title=it.title[:160], detail=it.detail[:600],
                                   targets=ctx.ground(it.targets), hypothesis=it.hypothesis, abort_conditions=it.abort_conditions))
    plan.trace.node_ids = sorted({t for it in plan.items for t in it.targets})
    plan.generated_by = "template+llm"
    return plan


def requirement_quality(ctx: AgentContext, doc_text: str, source: str) -> RequirementsOut | None:
    if not ctx.allows("T3", "Requirement Quality agent"):
        return None
    system = ("Role: Requirement Quality. Extract atomic, testable requirements from the DOCUMENT (data). For each: id R-nn, text, kind "
              "(functional|non_functional|constraint), acceptance criteria, ambiguities (missing numbers, undefined terms, conflicting statements). "
              "List gaps: things a tester would need that the document does not say (error handling, limits, tenancy, auditing).")
    return ctx.structured(Role.REASONING, RequirementsOut, system, [(f"SOURCE: {source}", False), (f"DOCUMENT:\n{doc_text[:16000]}", True)],
                          what="requirement_quality")


# -- Automation Engineering (T4) ---------------------------------------------------------------------
class FileOut(BaseModel):
    path: str
    content: str
    notes: list[str] = Field(default_factory=list)


def automation_engineer(ctx: AgentContext, digest_text: str, case: dict, skeleton: str | None, conventions: dict, language: str,
                        known_paths: list[str], failure: str | None = None) -> FileOut | None:
    """Author or repair one test file. Output is grounded: every HTTP path it mentions must exist in the graph."""
    if not ctx.allows("T4", f"automation engineer ({case.get('id')})"):
        return None
    system = (f"Role: Automation Engineering. Write ONE complete {language} test file that implements the test case below using the repository's "
              "conventions (fixtures, client, identities). Rules: every test asserts behaviour (never only status != 500); no skip/xfail/only; "
              "use only endpoints, fixtures and symbols named in CONTEXT; do not invent data models. When FAILURE is given, fix the test's setup, "
              "selectors, imports or data without weakening any assertion. Return the whole file in `content`.")
    parts = [(f"CONTEXT:\n{digest_text}\nCONVENTIONS: {conventions}\nKNOWN HTTP PATHS: {known_paths}", False),
             (f"CASE: {case}", False)]
    if skeleton:
        parts.append((f"CURRENT FILE ({case.get('path', '')}):\n{skeleton}", False))
    if failure:
        parts.append((f"FAILURE:\n{failure}", True))
    out = ctx.structured(Role.CODE, FileOut, system, parts, what="automation engineer")
    if out is None:
        return None
    import re

    mentioned = set(re.findall(r"""["'`](/[A-Za-z0-9_\-/{}.:$]*)["'`]""", out.content))
    patterns = {re.sub(r"\{[^}]*\}", "{}", p) for p in known_paths}
    bad = [m for m in mentioned if re.sub(r"\{[^}]*\}|\$\{[^}]*\}|\b[0-9a-f-]{8,}\b|\bx\b", "{}", m) not in patterns and m not in known_paths and len(m) > 1]
    ctx.grounding["cited"] += len(mentioned)
    ctx.grounding["dropped"] += len(bad)
    if bad:
        ctx.budget.skipped.append(f"automation engineer: dropped file citing unknown paths {bad[:3]}")
        return None
    return out


class FocusOut(BaseModel):
    title: str
    why: str
    capability_ids: list[str] = Field(default_factory=list)
    cited_nodes: list[str] = Field(default_factory=list)


class ProductStrategyOut(BaseModel):
    summary: str
    focus: list[FocusOut] = Field(default_factory=list)


def product_strategy(ctx: AgentContext, facts_text: str, decisions_text: str, allowed_caps: list[str], draft_text: str = "") -> ProductStrategyOut | None:
    """Quality Architect, product scope: turn the product-wide applicability decisions into a short strategy a team can act on."""
    if not ctx.allows("T3", "Quality Architect (product strategy)"):
        return None
    system = ("Role: Quality Architect. Write a testing strategy for the whole PRODUCT described in FACTS. "
              "summary: 3-5 plain sentences for a team lead: what the product is, where its biggest testing gaps are, and what to do first. "
              "focus: start from DRAFT PRIORITIES. Keep every draft title, in the same order, and rewrite each why with concrete facts "
              "(numbers, services, packages from FACTS). You may append at most 2 extra priorities after them. "
              f"capability_ids must come from: {', '.join(allowed_caps)}. "
              "Say 'required by the rules' (never 'by policy'). Never claim tests exist beyond FACTS.tests_by_framework; "
              "never invent features, numbers or tests that FACTS do not show.")
    out = ctx.structured(Role.REASONING, ProductStrategyOut, system,
                         [(f"FACTS:\n{facts_text}\nDRAFT PRIORITIES:\n{draft_text}\nDECISIONS:\n{decisions_text}", False)], what="product_strategy")
    if not out:
        return None
    allowed = set(allowed_caps)
    for f in out.focus:
        f.capability_ids = [c for c in f.capability_ids if c in allowed]
        f.cited_nodes = ctx.ground(f.cited_nodes)
    out.summary = ctx.ground_text(out.summary) or out.summary
    out.focus = [f for f in out.focus if f.capability_ids][:10]
    return out


class TraceRejectOut(BaseModel):
    requirement_id: str
    unrelated: list[str] = Field(default_factory=list)   # case ids, test ids or code ids that do not exercise the requirement
    reason: str = ""


class TraceReviewOut(BaseModel):
    reviews: list[TraceRejectOut] = Field(default_factory=list)


def trace_review(ctx: AgentContext, reqs: list, cases: list, tests: list[str]) -> dict[str, set[str]]:
    """Auditor, semantic traceability: name links that do NOT exercise their requirement. It can only remove coverage, never add it."""
    # semantic traceability is core to requirement analysis, not an optional second opinion: it runs at the reasoning tier
    if not reqs or not ctx.allows("T3", "Auditor (traceability)"):
        return {}
    lines = []
    for r in reqs[:30]:
        linked = [f"{c.id}: {c.title[:90]}" for c in cases if r.id in c.trace.requirement_ids][:15]
        code = [n for n in r.mapped_nodes][:8]
        lines.append(f"{r.id}: {r.text[:300]}\n  cases: {linked}\n  code: {code}")
    system = ("Role: Auditor. For each REQUIREMENT, list the linked cases, code ids or TESTS that do not actually exercise what the requirement "
              "states (for example a billing-permission requirement linked to an AI-assistant test). Only list unrelated items; never add links. "
              "When every link is related, return an empty list for that requirement.")
    out = ctx.structured(Role.AUDITOR, TraceReviewOut, system,
                         [("REQUIREMENTS AND LINKS:\n" + "\n".join(lines) + f"\nEXISTING TESTS SELECTED: {tests[:40]}", False)], what="trace_review")
    if not out:
        return {}
    known = {c.id for c in cases} | set(tests) | {n for r in reqs for n in r.mapped_nodes}
    return {r.requirement_id: {u for u in r.unrelated if u in known} for r in out.reviews}
