"""Test strategy for a requirements document (PRD): written around the requirements, not around code.

Every line is derived from the requirements, their tags and facts, the designed test cases, the semantic traceability and the
applicability decisions. Nothing is invented: a kind of testing appears only when a requirement calls for it (or, for the
always-on kinds, when the requirements map to code), and the reason names those requirements in plain words.
Deterministic; a model may later rephrase the summary but cannot add or drop lines.
"""

from __future__ import annotations

import re
from typing import Any

from qa_core import requirements as req_mod
from qa_core.schemas.planning import (
    PrdApproach,
    PrdReason,
    PrdRisk,
    PrdSkipped,
    PrdStrategy,
    Requirement,
    RequirementTrace,
    TestCase,
)
from qa_core.specialists import build_specialists

# tag -> (kind of testing, what it proves, how it is tested, capability whose decision supplies tools, priority)
TYPE_FOR_TAG: dict[str, tuple[str, str, str, str, str]] = {
    "authorization": ("Access control", "each role can do what it is allowed to and nothing more", "API tests per role, allowed and refused", "authorization", "P1"),
    "authentication": ("Authentication", "only signed-in users get in, and sessions end when they should", "API tests with valid, missing and expired credentials", "authentication", "P1"),
    "tenant_isolation": ("Data isolation", "a user or tenant never sees or changes another's data", "API tests with two users acting on each other's records", "tenant_isolation", "P1"),
    "security": ("Security", "forged, tampered or malicious input is refused", "API tests with forged and tampered input, plus code and dependency scans", "api_security", "P1"),
    "idempotency": ("Idempotency", "repeating the same request or event changes nothing the second time", "API tests that send the same request or event twice", "idempotency", "P1"),
    "concurrency": ("Concurrency", "simultaneous actions leave consistent data", "parallel API calls on the same record", "concurrency", "P2"),
    "state": ("State transitions", "every allowed change of status works and every forbidden one is refused", "API tests that walk the lifecycle, including forbidden moves", "state_transition", "P2"),
    "schedule": ("Time and scheduling", "behaviour is right just before, at and after each time boundary", "tests with a controlled clock", "clock_skew", "P2"),
    "limit": ("Boundary values", "behaviour is right at, just below and just above each limit", "API tests at each boundary", "boundary", "P1"),
    "performance": ("Performance", "the stated response times and volumes hold", "load test against the stated targets", "load", "P2"),
    "failure": ("Failure handling", "outages and errors of outside services are handled as specified", "tests with outside services failing or slow (stubs, fault injection)", "dependency_failure", "P2"),
    "compatibility": ("Compatibility", "existing clients and data keep working", "tests against the previous version's clients and data", "backward_compatibility", "P3"),
    "compliance": ("Compliance", "retention, consent and audit rules are met", "tests and checks for each stated rule", "compliance_validation", "P2"),
    "ai": ("AI output quality", "model output is relevant, safe and grounded", "evaluation suite with expected and forbidden outputs", "groundedness", "P2"),
    "ui": ("End-to-end (UI)", "a user can complete the flow in the browser", "browser tests of the main journeys", "e2e", "P3"),
}
# a requirement tagged `ai` calls for both: what users see (AI output quality) and how good the model itself is (Model quality)
MODEL_QUALITY = ("Model quality", "the model meets an agreed accuracy bar, answers consistently, and a model, prompt or setting change does not make it worse",
                 ("a labelled evaluation set scored against the pinned model and every new model, prompt or setting, compared with the last accepted "
                  "run; repeated runs for consistency; accuracy by user group for bias; latency, cost per request and fallback when the model is down"),
                 "model_regression", "P2")
# kind of testing -> (what could go wrong without it, what that would cost if it reached users)
RISK_IMPACT: dict[str, tuple[str, str]] = {
    "Functional (API)": ("the feature does something other than what the requirement says, or only works on the happy path",
                         "users can't do what the product promises; support tickets and rework after release"),
    "Access control": ("a user does something their role should not allow, or an allowed action is refused",
                       "privilege escalation: data changed or exposed by the wrong people; or legitimate users blocked"),
    "Authentication": ("requests without a valid login get through, or sessions never end",
                       "anyone can use the API as someone else; account takeover"),
    "Data isolation": ("one user or customer sees or changes another's records",
                       "a data breach between customers: loss of trust, contractual and legal exposure"),
    "Security": ("forged, tampered or replayed input is accepted as genuine",
                 "attackers trigger actions they shouldn't (for example activating paid features or faking events)"),
    "Idempotency": ("a retried request or redelivered event is applied twice (providers and clients retry by design)",
                    "double charges, duplicate records or notifications, state that drifts from reality"),
    "Concurrency": ("simultaneous actions on the same record race and leave inconsistent data",
                    "lost updates or duplicates that appear only under real traffic and are hard to reproduce"),
    "State transitions": ("a status changes when it shouldn't, skips a step, or can't be undone when it should",
                          "items stuck in the wrong state; users charged, blocked or shown the wrong thing"),
    "Time and scheduling": ("behaviour is wrong just before, at or after a time boundary (period end, expiry, schedule)",
                            "features end too early or never end; jobs run twice or not at all; usually found by customers"),
    "Boundary values": ("an off-by-one at a stated limit: the limit is one too high, one too low, or not enforced",
                        "free users get paid capacity, or paying users are blocked below their limit"),
    "Performance": ("the stated response times or volumes don't hold under realistic load",
                    "slow pages and timeouts at peak; the SLO is missed"),
    "Failure handling": ("an outage or error in an outside service is not handled as the requirement says",
                         "lost work, confusing errors, or a cascade from one failing dependency"),
    "Compatibility": ("existing clients, files or data stop working after the change",
                      "integrations and customers' automations break on upgrade"),
    "Compliance": ("a stated rule (disclosure, consent, retention, audit) is not followed",
                   "regulatory or platform penalties, and reputational damage"),
    "AI output quality": ("model output is wrong, unsafe, ungrounded or off-brand",
                          "misleading or harmful content shown to users under the product's name"),
    "Model quality": (("a new model version, prompt or setting quietly lowers accuracy, answers change from run to run, some user groups get worse "
                       "results, or the model is slow, costly or down with no fallback"),
                      "quality drops without anyone noticing until users complain; decisions based on the model are wrong for some users"),
    "End-to-end (UI)": ("the screens don't let a user complete the flow, even though the API works",
                        "users get stuck in the interface; the feature is unusable in practice"),
    "Contract and fuzzing": ("unexpected input crashes the API (500), or responses differ from the API's own description",
                             "client integrations break, and crashes can leak internal errors"),
    "Regression": ("the new work breaks something that already worked",
                   "previously working features fail after release"),
}
# kind of testing left out -> (why, when to add it)
NOT_INCLUDED: dict[str, tuple[str, str]] = {
    "Access control": ("no requirement names roles, permissions or who may do what", "a requirement restricts an action to some users or roles"),
    "Authentication": ("no requirement is about signing in, tokens or sessions", "login, tokens or session lifetime are specified"),
    "Data isolation": ("no requirement separates one user's or customer's data from another's", "records belong to users, teams or customers"),
    "Security": ("no requirement mentions signatures, secrets, verification or abuse", "the feature accepts input from outside (webhooks, public endpoints)"),
    "Idempotency": ("no requirement says what happens when the same request or event arrives twice", "retries, webhooks or 'exactly once' behaviour matter"),
    "Concurrency": ("no requirement mentions simultaneous actions on the same data", "several users or jobs can change the same record at once"),
    "State transitions": ("no requirement describes statuses or a lifecycle", "items move between statuses (pending, active, cancelled…)"),
    "Time and scheduling": ("no requirement depends on dates, periods, expiry or schedules", "something expires, renews or runs on a schedule"),
    "Boundary values": ("no requirement states a number limit", "a limit, quota or threshold is specified"),
    "Performance": ("no requirement gives response times, throughput or data volumes", "targets such as 'within 2 seconds at p95' are stated"),
    "Failure handling": ("no requirement says what should happen when something fails", "the author answers the open question on errors and outages"),
    "Compatibility": ("no requirement mentions existing clients, formats or data that must keep working", "an API, export format or data model changes"),
    "Compliance": ("no requirement states a disclosure, consent, retention or audit rule", "legal or platform rules apply to the feature"),
    "AI output quality": ("no requirement involves AI or model-generated content", "the feature uses a model to generate or decide"),
    "Model quality": ("no requirement involves AI or model-generated content", "the feature uses a model to generate or decide"),
    "End-to-end (UI)": ("no requirement describes screens or browser flows", "the PRD includes UI behaviour or designs"),
}
ORDER = ["Functional (API)", *[k for v in TYPE_FOR_TAG.values() for k in ((v[0], MODEL_QUALITY[0]) if v[0] == "AI output quality" else (v[0],))],
         "Contract and fuzzing", "Regression"]
MONEY = re.compile(r"\b(pay(ment|s|ing)?|billing|invoice|refund|subscri(be|ption)s?|charge[sd]?|checkout|price|plan upgrade)\b", re.IGNORECASE)
PERSONAL = re.compile(r"\b(personal data|pii|e-?mail address|phone number|date of birth|address|gdpr|consent)\b", re.IGNORECASE)
OUTSIDE = re.compile(r"\b(webhooks?|razorpay|stripe|paypal|provider|third[- ]party|external|slack|email|sms|oauth|api of)\b", re.IGNORECASE)
TIME = re.compile(r"\b(end of the (paid |billing |trial )?period|period end|expir(es|y|ed|ation)|renew(s|al)?|after \d+ (days?|hours?|minutes?)|"
                  r"within \d+ (days?|hours?)|every (day|week|month|hour)|daily|weekly|monthly|trial)\b", re.IGNORECASE)
P1_TAGS = {"security", "authorization", "authentication", "tenant_isolation", "idempotency", "limit"}


def _short(text: str, n: int = 90) -> str:
    t = re.sub(r"\s+", " ", req_mod.core_text(text)).strip().rstrip(".;")
    t = t.rstrip(".; ")
    if len(t) <= n:
        return t
    first = re.split(r"(?<=[.;])\s", t)[0].rstrip(".;")      # too long: the first sentence, when it fits
    return first if len(first) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def _quote(text: str, rx: re.Pattern | None) -> tuple[str, str]:
    """The sentence of the requirement that calls for a kind of testing, and the word that was recognised in it."""
    core = re.sub(r"\s+", " ", text).strip()
    sentences = [x.strip() for x in re.split(r"(?<=[.;!?])\s+", core) if x.strip()]
    if rx is not None:
        for sent in sentences:
            m = rx.search(sent)
            if m:
                return _short(sent, 200), m.group(0)
    return (_short(sentences[0], 200) if sentences else ""), ""


PRIORITY_WHY = {
    "P1": "P1: a failure here costs money, exposes data or access, or breaks a stated limit; test it first and block the release on it",
    "P2": "P2: important, but a failure is limited or recoverable; test before release, and a failure needs the product owner's acceptance",
    "P3": "P3: a failure is visible but low-risk; test when time allows",
}


def _priority(r: Requirement) -> str:
    if set(r.tags) & P1_TAGS or MONEY.search(r.text):
        return "P1"
    return "P2"


def _tool_for(cap: str, decisions: dict[str, Any], framework: str | None) -> str:
    plugins = [p for p in (decisions.get(cap) or {}).get("recommended_plugins", []) if p]
    if framework and cap not in ("load", "e2e", "fuzz", "contract"):
        return framework
    return ", ".join(plugins[:2]) or (framework or "")


def _framework(test_ids: list[str]) -> str | None:
    ids = " ".join(test_ids)
    if ".py" in ids:
        return "pytest"
    if ".spec.ts" in ids or ".spec.js" in ids:
        return "playwright"
    if ".test.ts" in ids or ".test.js" in ids:
        return "vitest/jest"
    return None


def build(title: str, reqs: list[Requirement], cases: list[TestCase], traces: list[RequirementTrace], doc_questions: list[str],
          decisions: list[Any], existing_tests: list[str], no_code: bool = False, slos: dict | None = None, completeness: Any = None) -> PrdStrategy:
    """`no_code`: the product has only requirements so far; tools and endpoints are left for when its code is attached."""
    dec = {} if no_code else {d.capability_id: (d.model_dump() if hasattr(d, "model_dump") else d) for d in decisions}
    testable = [r for r in reqs if r.testable is not False]
    untestable = [r for r in reqs if r.testable is False]
    framework = _framework(existing_tests)
    text_all = " ".join(r.text for r in reqs)

    # risk: from what the requirements are about, not from how much code they happen to touch
    areas: list[str] = []
    if MONEY.search(text_all):
        areas.append("money (payments, subscriptions or billing)")
    if any(set(r.tags) & {"security", "authorization", "authentication"} for r in reqs):
        areas.append("access and security")
    if any("tenant_isolation" in r.tags for r in reqs):
        areas.append("one user's data reaching another")
    if PERSONAL.search(text_all):
        areas.append("personal data")
    if any("ai" in r.tags for r in reqs):
        areas.append("AI output")
    level = "HIGH" if len(areas) >= 2 or (areas and areas[0].startswith("money")) else ("MEDIUM" if areas or any("state" in r.tags for r in reqs) else "LOW")

    # objectives: one per testable requirement, in its own words
    objectives = [f"{r.id}: {_short(r.text, 220)}" for r in testable]

    # approach: the kinds of testing the requirements call for
    rows: dict[str, PrdApproach] = {}

    def add(kind: str, proves: str, how: str, cap: str, prio: str, rid: str, quote: str = "", signal: str = "") -> None:
        row = rows.get(kind)
        if row is None:
            tool = _tool_for(cap, dec, framework)
            risk, impact = RISK_IMPACT.get(kind, ("", ""))
            rows[kind] = row = PrdApproach(kind=kind, proves=proves, how=how + (f" ({tool})" if tool else ""), priority=prio, requirement_ids=[],
                                           automated=kind not in ("Usability",), risk=risk, impact=impact)
        if rid not in row.requirement_ids:
            row.requirement_ids.append(rid)
            row.reasons.append(PrdReason(requirement_id=rid, quote=quote, signal=signal))
        row.priority = min(row.priority, prio)

    for r in testable:
        q, _ = _quote(r.text, None)
        money = MONEY.search(r.text)
        add("Functional (API)", "each requirement's acceptance criteria hold", "API tests from the acceptance criteria", "api", _priority(r), r.id,
            q, f"money: {money.group(0).lower()}" if money else "")
        for t in r.tags:
            if t in TYPE_FOR_TAG:
                kind, proves, how, cap, prio = TYPE_FOR_TAG[t]
                add(kind, proves, how, cap, prio, r.id, *_quote(r.text, req_mod.TAGS.get(t)))
        if "ai" in r.tags:
            add(*MODEL_QUALITY, r.id, *_quote(r.text, req_mod.TAGS["ai"]))
        if TIME.search(r.text) and "schedule" not in r.tags:
            add(*TYPE_FOR_TAG["schedule"][:4], "P2", r.id, *_quote(r.text, TIME))
        f = req_mod.facts_of(r.text)
        if f.thresholds and "limit" not in r.tags:
            add(*TYPE_FOR_TAG["limit"][:4], "P1", r.id, *_quote(r.text, re.compile(r"\b(at most|at least|up to|no more than|or more|or fewer)\s*[\d,]*", re.IGNORECASE)))
    mapped = [r for r in testable if any(n.startswith("endpoint:") for n in r.mapped_nodes)]
    for r in mapped:
        eps = [n.split(":", 1)[1] for n in r.mapped_nodes if n.startswith("endpoint:")][:2]
        add("Contract and fuzzing", "the API matches its description and survives unexpected input", "generated contract checks and fuzzing of the mapped endpoints",
            "fuzz", "P2", r.id, f"maps to {', '.join(eps)}", "API endpoint")
    if existing_tests:
        for r in testable:
            if r.mapped_nodes:
                add("Regression", "what already works keeps working", f"run the {len(existing_tests)} existing tests near this code", "regression", "P1", r.id,
                    "the code it maps to already has tests", "existing tests")
    approach = sorted(rows.values(), key=lambda a: (a.priority, ORDER.index(a.kind) if a.kind in ORDER else 99))
    for a in approach:
        a.priority_why = PRIORITY_WHY.get(a.priority, "")
    present = {a.kind for a in approach}
    seen_kinds: set[str] = set()
    not_included = []
    for kind, _proves, _how, _cap, _prio in [*TYPE_FOR_TAG.values(), MODEL_QUALITY]:
        if kind in present or kind in seen_kinds:
            continue
        seen_kinds.add(kind)
        why, when = NOT_INCLUDED.get(kind, ("no requirement calls for it", ""))
        if kind == "Access control" and "Data isolation" in present:
            why += "; who may act on whose records is covered under Data isolation"
        not_included.append(PrdSkipped(kind=kind, reason=why, revisit_when=when))

    # requirement x kind of testing
    matrix = {r.id: [a.kind for a in approach if r.id in a.requirement_ids] for r in reqs}

    # top risks: what would hurt most if it broke, with how the strategy covers it
    risks: list[PrdRisk] = []
    by_tag = lambda tag: [r.id for r in testable if tag in r.tags]
    if MONEY.search(text_all):
        ids = [r.id for r in testable if MONEY.search(r.text)]
        risks.append(PrdRisk(risk="Customers are charged wrongly, or get paid features without paying", requirement_ids=ids,
                             mitigation="P1 API tests for every payment state, forged-signature and duplicate-event tests"))
    if by_tag("security") or by_tag("authorization") or by_tag("authentication"):
        risks.append(PrdRisk(risk="Someone does what they shouldn't (forged requests, wrong role)", requirement_ids=sorted({*by_tag("security"), *by_tag("authorization"), *by_tag("authentication")}),
                             mitigation="refusal tests for every role and every forged or missing credential"))
    if by_tag("tenant_isolation"):
        risks.append(PrdRisk(risk="One user sees or changes another user's data", requirement_ids=by_tag("tenant_isolation"),
                             mitigation="two-user tests on every record type in scope"))
    if by_tag("idempotency"):
        risks.append(PrdRisk(risk="A retried request or event is applied twice", requirement_ids=by_tag("idempotency"),
                             mitigation="send-twice tests; check the data after the second call"))
    timed = [r.id for r in testable if TIME.search(r.text)]
    if by_tag("state") or by_tag("schedule") or timed:
        risks.append(PrdRisk(risk="Status changes at the wrong time or into the wrong state", requirement_ids=sorted({*by_tag("state"), *by_tag("schedule"), *timed}),
                             mitigation="lifecycle tests with a controlled clock at each boundary"))
    if by_tag("failure") or OUTSIDE.search(text_all):
        risks.append(PrdRisk(risk="An outside service fails or misbehaves", requirement_ids=sorted({*by_tag("failure"), *[r.id for r in testable if OUTSIDE.search(r.text)]}),
                             mitigation="stub the service; test its errors, timeouts and duplicate deliveries"))
    if by_tag("ai"):
        risks.append(PrdRisk(risk="AI output is wrong, unsafe or made up, or a model or prompt change quietly makes it worse", requirement_ids=by_tag("ai"),
                             mitigation="score a labelled evaluation set on every model, prompt or setting change and block on a drop from the last "
                                        "accepted run; forbidden-output and prompt-injection tests"))
    if untestable:
        risks.append(PrdRisk(risk="Requirements that can't be tested as written ship untested", requirement_ids=[r.id for r in untestable],
                             mitigation="get the open questions answered before testing starts"))

    # scope
    scope_in = [f"requirements {', '.join(r.id for r in testable)}"] if testable else []
    text_of = {r.id: r.text for r in reqs}
    # endpoints the requirement is really about: the code link must also pass the semantic check on the endpoint's own words
    eps = sorted({lk.target.split(":", 1)[1] for t in traces for lk in t.links
                  if lk.kind == "code" and lk.target.startswith("endpoint:") and t.requirement_id in text_of
                  and req_mod.relevance(text_of[t.requirement_id], re.sub(r"[/_{}-]+", " ", lk.target.split(":", 1)[1]))[0] == "RELEVANT"})
    if no_code:
        scope_in.append("no code yet: the API and existing tests are mapped once the repository is attached")
    if eps:
        scope_in.append("the API they map to: " + ", ".join(eps[:12]) + (f" and {len(eps) - 12} more" if len(eps) > 12 else ""))
    scope_out = []
    if OUTSIDE.search(text_all):
        scope_out.append("the outside services' own behaviour: they are stubbed, and only our handling of them is tested")
    scope_out += [f"{r.id}: not testable as written (see open questions)" for r in untestable]
    not_covered = [t.requirement_id for t in traces if t.status == "NOT_COVERED"]

    # test data and environments
    data: list[str] = []
    roles = sorted({x for r in reqs for x in req_mod.facts_of(r.text).roles})
    if by_tag("tenant_isolation") or by_tag("authorization"):
        data.append("at least two users" + (f", covering roles: {', '.join(roles)}" if roles else ", one of them without the needed role"))
    limits = [(r.id, k, v) for r in reqs for k, v in req_mod.facts_of(r.text).thresholds]
    if limits:
        data.append("records at each limit: " + "; ".join(f"{rid} {'at least' if k == 'min' else 'at most'} {v} (test {v - 1}, {v}, {v + 1})" for rid, k, v in limits[:6]))
    if MONEY.search(text_all):
        data.append("users on each plan, and a subscription in each state (active, cancelled, expired)")
    if by_tag("ai"):
        data.append("a labelled evaluation set for each AI feature: real-looking inputs with expected answers, forbidden outputs and "
                    "injection attempts, covering each user group and edge case")
    if OUTSIDE.search(text_all):
        data.append("a stub of each outside service, with a known test secret for signatures")
    envs = ["a test environment with the build under test and a throwaway database", "outside services stubbed; no real payments or messages"]
    if any("schedule" in r.tags or TIME.search(r.text) for r in reqs):
        envs.append("a controllable clock for time-based rules")
    if by_tag("ai"):
        envs.append("the model version, prompt and settings pinned and recorded with each run, so scores can be compared")

    # entry and exit
    questions = [*doc_questions, *[f"{r.id}: {q}" for r in reqs for q in r.questions]]
    gaps = list(getattr(completeness, "items", []) or [])
    questions += [f"{', '.join(i.requirement_ids)}: {i.text}" for i in gaps if i.kind in ("QUESTION", "CONTRADICTION")]
    for i in gaps:
        if i.kind == "OBLIGATION" and i.severity in ("critical", "high"):
            risks.append(PrdRisk(risk=f"Possible obligation not addressed in the PRD: {i.text}", requirement_ids=i.requirement_ids,
                                 mitigation="confirm whether it applies (legal or compliance review); if it does, add it as a requirement and test it"))
        if i.kind == "CONTRADICTION":
            risks.append(PrdRisk(risk=i.text, requirement_ids=i.requirement_ids, mitigation="resolve the contradiction before testing"))
    entry = (["the code is written and the repository is attached, so tests can be mapped and generated"] if no_code else []) + \
        ["the build is deployed to the test environment", "test data and stubs are in place"]
    if questions:
        entry.append(f"the {len(questions)} open question{'s are' if len(questions) != 1 else ' is'} answered, or accepted as assumptions")
    p1 = sorted({rid for a in approach if a.priority == "P1" for rid in a.requirement_ids})
    exit_ = [f"every P1 test passes ({len(p1)} requirement{'s' if len(p1) != 1 else ''}: {', '.join(p1)})" if p1 else "every P1 test passes",
             "every testable requirement is covered by relevant, passing tests",
             "no open defect of severity 1 or 2", "failures of P2 tests are fixed or accepted by the product owner"]
    if by_tag("ai"):
        exit_.append("the evaluation score meets the agreed bar and is no lower than the last accepted run")

    automated = [a.kind for a in approach if a.automated]
    manual = ["exploratory session on the main flows before release"]
    if untestable:
        manual.insert(0, f"review of {', '.join(r.id for r in untestable)} once the author clarifies them")

    covered = sum(1 for t in traces if t.status == "COVERED")
    summary = (f"{title or 'This feature'}: {level.lower()} risk" + (f", because it involves {', '.join(areas)}" if areas else "") + ". "
               f"{len(reqs)} requirement{'s' if len(reqs) != 1 else ''}, {len(testable)} testable now"
               + (f", {len(untestable)} not testable as written" if untestable else "")
               + (f", {len(questions)} open question{'s' if len(questions) != 1 else ''}" if questions else "") + ". "
               f"{len(approach)} kinds of testing; {covered} of {len(reqs)} requirements already have relevant test cases"
               + (f"; not covered yet: {', '.join(not_covered)}" if not_covered else "") + "."
               + (" No code yet: this is the plan to build the tests from once the code exists." if no_code else ""))
    return PrdStrategy(summary=summary, risk_level=level, risk_areas=areas, objectives=objectives, scope_in=scope_in, scope_out=scope_out,
                       open_questions=questions, approach=approach, risks=risks, matrix=matrix, test_data=data, environments=envs,
                       entry_criteria=entry, exit_criteria=exit_, automated=automated, manual=manual,
                       case_counts={r.id: sum(1 for c in cases if r.id in c.trace.requirement_ids) for r in reqs}, not_included=not_included,
                       specialists=build_specialists(reqs, questions, slos, no_code))
