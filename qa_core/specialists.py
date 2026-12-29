"""Specialist test architects for a requirements document (PRD).

Each architect reads the PRD for its own area and produces what a senior specialist would bring to a test-strategy review: a
verdict (needed, baseline only, not needed) with the reason, what the PRD says (quoted), a model of the area (workload, threats,
failure modes, integrity rules), the tests with why/how/priority/stage, environment, data, tools, entry and exit criteria, metrics,
and the gaps to raise with the product owner. Everything is derived from the requirements and the product's configuration;
anything assumed is labelled as an assumption. Deterministic.
"""

from __future__ import annotations

import re

from qa_core import requirements as req_mod
from qa_core.schemas.planning import Calculation, Requirement, SpecialistItem, SpecialistPlan, SpecialistTest

MONEY = re.compile(r"\b(pay(ment|s|ing)?|billing|invoice|refund|subscri(be|ption)s?|charge[sd]?|checkout|price|plan)\b", re.IGNORECASE)
PERSONAL = re.compile(r"\b(personal data|pii|e-?mail(?: address)?|phone|date of birth|address|name|gdpr|consent)\b", re.IGNORECASE)
INBOUND = re.compile(r"\b(webhooks?|callbacks?|events? from|notifications? from|public (?:\w+ )?endpoint)\b", re.IGNORECASE)
OUTSIDE = re.compile(r"\b(webhooks?|provider|third[- ]party|external|razorpay|stripe|paypal|slack|e-?mail|sms|oauth|model|llm|api of)\b", re.IGNORECASE)
JOBS = re.compile(r"\b(every \d+ \w+|schedul\w*|daily|weekly|nightly|background|batch|digest|pipeline|queue|worker|cron)\b", re.IGNORECASE)
TIME = re.compile(r"\b(end of the (?:paid |billing |trial )?period|expir\w*|renew\w*|after \d+ \w+|within \d+ \w+|trial)\b", re.IGNORECASE)
ADMIN = re.compile(r"\b(admins?|operators?|staff|internal)\b", re.IGNORECASE)
UPLOAD = re.compile(r"\b(upload\w*|import\w*|files?|attachments?|csv|export\w*)\b", re.IGNORECASE)


def _sent(text: str, rx: re.Pattern) -> str:
    for s in re.split(r"(?<=[.;!?])\s+", re.sub(r"\s+", " ", text).strip()):
        if rx.search(s):
            return s.strip().rstrip(".")
    return ""


def _quotes(reqs: list[Requirement], rx: re.Pattern, limit: int = 6) -> list[str]:
    out = []
    for r in reqs:
        s = _sent(r.text, rx)
        if s:
            out.append(f"{r.id}: “{s}”")
    return out[:limit]


def _ids(reqs: list[Requirement], rx: re.Pattern | None = None, tag: str | None = None) -> list[str]:
    return [r.id for r in reqs if (rx is not None and rx.search(r.text)) or (tag is not None and tag in r.tags)]


def _endpoints(reqs: list[Requirement], ids: list[str] | None = None) -> list[str]:
    """Endpoints a requirement is really about: mapped, and passing the semantic check on the endpoint's own words."""
    out = []
    for r in reqs:
        if ids is not None and r.id not in ids:
            continue
        for n in r.mapped_nodes:
            if n.startswith("endpoint:"):
                path = n.split(":", 1)[1]
                if req_mod.relevance(r.text, re.sub(r"[/_{}-]+", " ", path))[0] == "RELEVANT" and path not in out:
                    out.append(path)
    return out


# -- capacity arithmetic --------------------------------------------------------------------------------
RATE = re.compile(r"\b([\d][\d,]*(?:\.\d+)?)\s*(million|thousand|billion|[kmb])?\s+([a-z]+(?:\s[a-z]+)?)\s+(?:per|a|an|each|every|/)\s*(second|minute|hour|day|week|month)\b",
                  re.IGNORECASE)
PER_SECOND = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2_592_000}
SCALE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "b": 1e9}
PEAK = re.compile(r"\bpeak\b[^.]*?\b([\d][\d,]*)\s*(?:x|times)\b|\b([\d][\d,]*)\s*(?:x|times)\b[^.]*\bpeak\b", re.IGNORECASE)
SIZE = re.compile(r"\b([\d][\d,]*(?:\.\d+)?)\s*(kb|mb|kilobytes?|megabytes?)\b", re.IGNORECASE)


def _num(x: float) -> str:
    return f"{x:,.0f}" if x >= 10 else f"{x:,.2f}"


def capacity_model(reqs: list[Requirement], email: bool) -> tuple[list[Calculation], list[str]]:
    """Throughput, peak, stress, payload and backlog recovery from the volumes the PRD states. Every assumed input is labelled."""
    rates = []
    for r in reqs:
        for m in RATE.finditer(r.text):
            sentence = next((x for x in re.split(r"(?<=[.;])\s+", r.text) if m.group(0) in x), r.text)
            before = r.text[max(0, m.start() - 40): m.start()]
            # a cap ("at most 50,000 per day") or a per-customer quota is not the platform's volume
            if re.search(r"\b(at most|up to|no more than|maximum|max\.?|limit\w*)\s*$", before, re.IGNORECASE) or \
               re.search(r"\b(each|every|per)\s+(workspace|user|customer|account|tenant|team|project|seat)s?\b|\bon the \w+ plan\b", sentence, re.IGNORECASE):
                continue
            n = float(m.group(1).replace(",", "")) * SCALE.get((m.group(2) or "").lower(), 1)
            rates.append((r.id, n, m.group(3).lower(), m.group(4).lower()))
    if not rates:
        return [], []
    rid, n, what, per = max(rates, key=lambda x: x[1] / PER_SECOND[x[3]])
    text = " ".join(r.text for r in reqs)
    avg = n / PER_SECOND[per]
    calc = [Calculation(metric=f"stated volume ({what})", value=f"{_num(n)} per {per}", basis=f"from {rid}"),
            Calculation(metric="average throughput", value=f"{_num(avg)} per second", basis=f"{_num(n)} ÷ {PER_SECOND[per]:,} seconds in a {per}")]
    assumptions = []
    pk = PEAK.search(text)
    mult = float((pk.group(1) or pk.group(2)).replace(",", "")) if pk else 10.0
    if not pk:
        assumptions.append("peak traffic is 10× the average (not stated in the PRD)")
    peak, stress = avg * mult, avg * mult * 2
    calc += [Calculation(metric="peak throughput", value=f"{_num(peak)} per second", basis=("from the PRD" if pk else "assumption") + f": peak is {mult:g}× average"),
             Calculation(metric="stress level", value=f"{_num(stress)} per second", basis="2× peak, to find the breaking point")]
    if email:
        sz = SIZE.search(text)
        kb = (float(sz.group(1).replace(",", "")) * (1024 if sz.group(2).lower().startswith("m") else 1)) if sz else 100.0
        if not sz:
            assumptions.append("an average message is 100 KB (not stated in the PRD)")
        per_day = avg * 86400 * kb / 1024 / 1024
        calc.append(Calculation(metric="daily message payload", value=f"{_num(per_day)} GB" if per_day < 1024 else f"{per_day / 1024:,.1f} TB",
                                basis=f"{_num(avg * 86400)} messages × {kb:g} KB"))
    outage_min, capacity_mult = 30, 1.5
    assumptions += [f"an outage of a dependency lasts {outage_min} minutes while traffic continues at peak",
                    f"after recovery the system processes {capacity_mult:g}× peak until the backlog is gone"]
    backlog = peak * outage_min * 60
    net = peak * capacity_mult - peak
    calc += [Calculation(metric=f"backlog after a {outage_min}-minute outage", value=f"{_num(backlog)} {what}", basis=f"{_num(peak)}/s × {outage_min * 60:,} s"),
             Calculation(metric="net drain rate after recovery", value=f"{_num(net)} per second", basis=f"{capacity_mult:g}× peak capacity − peak incoming traffic"),
             Calculation(metric="time to clear the backlog", value=f"{backlog / net / 60:,.0f} minutes", basis="backlog ÷ net drain rate; compare with the agreed recovery objective")]
    return calc, assumptions


# -- performance -----------------------------------------------------------------------------------------
def performance(reqs: list[Requirement], slos: dict, no_code: bool) -> SpecialistPlan:
    perf_ids = _ids(reqs, tag="performance")
    calcs, calc_assumptions = capacity_model(reqs, email=bool(re.search(r"\be-?mails?\b", " ".join(r.text for r in reqs), re.IGNORECASE)))
    facts = {r.id: req_mod.facts_of(r.text) for r in reqs}
    stated = [(r.id, d) for r in reqs for d in facts[r.id].durations] + [(r.id, facts[r.id].percentile) for r in reqs if facts[r.id].percentile]
    volumes = [(r.id, v) for r in reqs for v in facts[r.id].volumes]
    inbound = _ids(reqs, INBOUND)
    jobs = _ids(reqs, JOBS)
    default_slo = (slos or {}).get("default") or {}
    plan = SpecialistPlan(role="Performance Testing Architect", area="performance", model_title="Workload model")
    plan.findings = _quotes(reqs, req_mod.TAGS["performance"]) + [f"{rid}: volume “{v}”" for rid, v in volumes[:4]]
    if default_slo:
        plan.findings.append("product SLO (configured): " + ", ".join(f"{k} {v}" for k, v in default_slo.items()))
    if perf_ids or stated:
        plan.verdict, plan.verdict_why = "NEEDED", "the PRD states performance targets; they must be measured, not assumed"
    elif inbound or jobs or volumes or any(_ids(reqs, MONEY)):
        plan.verdict = "BASELINE"
        plan.verdict_why = ("no performance targets are stated, but the feature " +
                            "; ".join(x for x in [f"receives bursts from outside ({', '.join(inbound)})" if inbound else "",
                                                  f"runs background or scheduled work ({', '.join(jobs)})" if jobs else "",
                                                  f"handles volumes ({', '.join(rid for rid, _ in volumes)})" if volumes else "",
                                                  "sits on a money path, where slowness loses conversions" if _ids(reqs, MONEY) else ""] if x) +
                            ": measure a baseline now and agree targets before release")
    else:
        plan.verdict, plan.verdict_why = "NOT_NEEDED", "no targets, volumes, bursts or background work in this PRD; the product-wide load test covers it"
    # workload model: one flow per testable requirement that maps to an endpoint (or describes an action), with its traffic shape
    for r in reqs:
        if r.testable is False:
            continue
        eps = _endpoints([r])
        shape = ("bursts: the provider delivers events in spikes and retries" if INBOUND.search(r.text)
                 else "scheduled: runs on a timer, contends with user traffic" if JOBS.search(r.text)
                 else "steady user traffic")
        plan.model.append(SpecialistItem(title=f"{r.id} flow" + (f": {', '.join(eps[:2])}" if eps else ""), detail=shape, requirement_ids=[r.id],
                                         reference="target: " + (", ".join(d for rid, d in stated if rid == r.id) or
                                                                 (f"p95 ≤ {default_slo['p95_ms']} ms (product SLO)" if default_slo.get("p95_ms") else "not stated")),
                                         test="spike test" if INBOUND.search(r.text) else "soak test" if JOBS.search(r.text) else "load test"))
    if plan.verdict != "NOT_NEEDED":
        target = (", ".join(f"{rid}: {d}" for rid, d in stated) or
                  (f"p95 ≤ {default_slo.get('p95_ms')} ms and errors ≤ {default_slo.get('error_rate', 0.01) * 100:.1f}% (product SLO)" if default_slo else ""))
        plan.tests.append(SpecialistTest(name="Load test", priority="P1" if perf_ids else "P2", stage="before release",
                                         why="proves the flows hold their response time at expected peak traffic" + (f" ({target})" if target else " (baseline: record p50/p95/p99)"),
                                         how="ramp to expected peak, hold 10–15 minutes, mix of the flows in the workload model (k6)"))
        if inbound:
            plan.tests.append(SpecialistTest(name="Spike test", priority="P2", stage="before release",
                                             why=f"{', '.join(inbound)}: outside services deliver events in bursts and retry on slow responses, so a slow handler causes a retry storm",
                                             how="send 10× normal event rate for 60 seconds, then check latency, errors and duplicate processing"))
        if jobs:
            plan.tests.append(SpecialistTest(name="Soak test", priority="P3", stage="before release",
                                             why=f"{', '.join(jobs)}: background or scheduled work leaks memory or connections over hours, not minutes",
                                             how="run normal load for 2–4 hours with the jobs on their real schedule; watch memory, connections and job duration"))
        plan.tests.append(SpecialistTest(name="Stress test", priority="P3", stage="before release",
                                         why="finds the breaking point and checks the product fails safely (errors, not corrupted data or double processing)",
                                         how="increase load until errors exceed 5% or latency triples; record the limit and how it fails"))
        if volumes:
            plan.tests.append(SpecialistTest(name="Volume test", priority="P2", stage="before release",
                                             why=f"{', '.join(rid for rid, _ in volumes)} state data volumes; queries slow down as tables grow",
                                             how="seed the stated volumes (×2 for growth) and re-run the load test"))
        plan.gaps = [g for g in [
            "What response time is acceptable for each flow (for example p95 at peak), and what error rate?" if not stated else "",
            "What is the expected peak: users at once, requests per second, events per minute from outside services?",
            "How much data will a large customer have after a year (records per table)?" if not volumes else "",
            "Is there a time window when background jobs must finish?" if jobs else "",
        ] if g]
        plan.environment = ["production-like: same instance sizes and database tier as production", "data seeded to realistic volumes, not an empty database",
                            "outside services stubbed with realistic latency (not instant), so the product's timeouts are exercised"]
        plan.tools = ["k6 (load, spike, soak, stress)", "the product's metrics or APM for server-side CPU, memory and database time"]
        plan.entry_criteria = ["targets agreed with the product owner (or the baseline accepted as the target)", "a build deployed to the performance environment",
                               "test data seeded to the agreed volumes"]
        plan.exit_criteria = [f"p95 latency within target for every flow ({target or 'baseline recorded and accepted'})", "error rate within target at peak",
                              "no degradation over the soak period (memory and latency flat)" if jobs else "no errors caused by load alone",
                              "the breaking point is at least 2× expected peak"]
        plan.metrics = ["latency p50 / p95 / p99 per flow", "throughput (requests or events per second)", "error rate", "CPU, memory, database connections and slow queries",
                        *(["duplicate processing under retry (should be zero)"] if inbound else [])]
        if not stated:
            plan.assumptions.append("no targets in the PRD: the workload model uses the product SLO where configured, otherwise records a baseline")
    if not calcs and plan.verdict != "NOT_NEEDED":
        plan.gaps.append("What total volume must the platform handle (for example messages or requests per day across all customers)? "
                         "Without it, capacity cannot be planned.")
    if calcs:
        plan.calculations = calcs
        plan.assumptions += calc_assumptions
        if plan.verdict == "NOT_NEEDED":
            plan.verdict, plan.verdict_why = "BASELINE", "the PRD states volumes; capacity must be measured against them"
        plan.gaps.append("What recovery time is acceptable after an outage (how fast must a backlog clear), and what is the real peak?")
    plan.summary = {"NEEDED": "Performance targets are stated; the plan measures them under realistic load.",
                    "BASELINE": "No targets are stated, so the plan measures a baseline and asks the product owner for targets before release.",
                    "NOT_NEEDED": "Nothing in this PRD changes the performance profile."}[plan.verdict]
    if no_code:
        plan.assumptions.append("no code yet: endpoints and load scripts are written once the repository is attached")
    return plan


# -- security ---------------------------------------------------------------------------------------------
def security(reqs: list[Requirement], no_code: bool) -> SpecialistPlan:
    plan = SpecialistPlan(role="Security Testing Architect", area="security", model_title="Threat model (STRIDE, OWASP API Security Top 10 2023)")
    sec, authz, authn, tenant = (_ids(reqs, tag=t) for t in ("security", "authorization", "authentication", "tenant_isolation"))
    money, personal, inbound, admin, upload = (_ids(reqs, rx) for rx in (MONEY, PERSONAL, INBOUND, ADMIN, UPLOAD))
    rate = _ids(reqs, re.compile(r"\brate[- ]limit\w*|per (?:minute|hour|day)|abuse|spam\b", re.IGNORECASE))
    plan.findings = (_quotes(reqs, req_mod.TAGS["security"]) + _quotes(reqs, req_mod.TAGS["tenant_isolation"], 3) + _quotes(reqs, req_mod.TAGS["authorization"], 3))[:8]
    assets = [a for a in ["money (payments, subscriptions)" if money else "", "customers' data" if tenant or authz else "",
                          "personal data" if personal else "", "signing secrets and credentials" if sec else "", "accounts and sessions" if authn else ""] if a]
    if assets:
        plan.findings.insert(0, "assets to protect: " + ", ".join(assets))
    if inbound:
        plan.findings.insert(1, f"trust boundary: input from outside services ({', '.join(inbound)})")

    def threat(title: str, detail: str, ids: list[str], ref: str, test: str) -> None:
        if ids:
            plan.model.append(SpecialistItem(title=title, detail=detail, requirement_ids=ids, reference=ref, test=test))

    threat("Forged or replayed inbound events", "an attacker calls the webhook/callback directly, or replays a genuine one, to trigger state changes",
           sorted({*inbound, *sec}), "STRIDE: Spoofing · OWASP API10 Unsafe Consumption of APIs",
           "unsigned, wrongly signed, and replayed requests are refused (4xx) and change nothing")
    threat("Signing secret missing or misconfigured", "verification is skipped or weakened when the secret is absent (fail open)",
           [rid for rid in sec if re.search(r"secret|configured", next(r.text for r in reqs if r.id == rid), re.IGNORECASE)],
           "OWASP API8 Security Misconfiguration", "with the secret unset, every signed request is refused (fail closed)")
    threat("Access to another user's records", "changing an ID in the URL or body reaches another user's or customer's data", tenant,
           "STRIDE: Information disclosure · OWASP API1 Broken Object Level Authorization", "two-user tests on every record type: read, change, delete")
    threat("Action beyond the user's role", "a lower role calls an action reserved for another role or for admins", sorted({*authz, *admin}),
           "STRIDE: Elevation of privilege · OWASP API5 Broken Function Level Authorization", "every role × every action, allowed and refused")
    threat("Requests without a valid login", "missing, expired or forged tokens are accepted", authn,
           "STRIDE: Spoofing · OWASP API2 Broken Authentication", "missing, expired, malformed and other-user tokens are refused")
    threat("Paid features without paying", "the business flow is completed out of order or with a tampered amount, plan or status", money,
           "STRIDE: Tampering · OWASP API6 Unrestricted Access to Sensitive Business Flows", "skip steps, tamper amount/plan fields, call activation directly")
    threat("Unbounded or abusive input", "huge values, payloads or request rates exhaust memory or the database", sorted({*rate, *upload, *[r.id for r in reqs if r.mapped_nodes]}),
           "STRIDE: Denial of service · OWASP API4 Unrestricted Resource Consumption", "API fuzzing with extreme values; rate tests on public endpoints")
    threat("No trail of sensitive changes", "money or permission changes cannot be traced to who made them", sorted({*money, *authz}),
           "STRIDE: Repudiation", "each sensitive change writes an audit record (who, what, when)")
    if personal:
        threat("Personal data exposed", "personal fields returned to users who shouldn't see them, or written to logs", personal,
               "STRIDE: Information disclosure · OWASP API3 Broken Object Property Level Authorization", "responses and logs checked for personal fields")

    plan.verdict = "NEEDED" if plan.model else "BASELINE"
    plan.verdict_why = (f"the PRD touches {', '.join(assets) or 'externally reachable functionality'}; {len(plan.model)} threats apply" if plan.model
                        else "no security-relevant requirement, but every change still gets code, dependency and secret scans")
    plan.tests = [t for t in [
        SpecialistTest(name="Signature and replay tests", priority="P1", stage="CI on every change",
                       why="inbound events are a trust boundary; forged or replayed events change state", how="generated API tests: unsigned, forged, replayed, secret unset")
        if inbound or sec else None,
        SpecialistTest(name="Authorization matrix", priority="P1", stage="CI on every change",
                       why="who may do what is stated in the PRD; one missing check is a breach", how="every role and two users × every action on every record type")
        if authz or tenant or admin else None,
        SpecialistTest(name="Authentication tests", priority="P1", stage="CI on every change",
                       why="login and tokens guard everything else", how="missing, expired, malformed and other-user tokens") if authn else None,
        SpecialistTest(name="Business-flow abuse tests", priority="P1", stage="before release",
                       why="money flows are attacked by skipping or reordering steps, not by malformed input", how="call steps out of order, tamper amounts and plans, repeat activation")
        if money else None,
        SpecialistTest(name="API fuzzing", priority="P2", stage="CI on every change",
                       why="unexpected input should be refused cleanly, never crash (500) or leak internals", how="schemathesis against the API description")
        if not no_code else None,
        SpecialistTest(name="Static analysis, dependency and secret scans", priority="P2", stage="CI on every change",
                       why="catches injection patterns, vulnerable libraries and committed secrets before review", how="semgrep, trivy, gitleaks"),
        SpecialistTest(name="Dynamic scan", priority="P3", stage="before release",
                       why="finds misconfiguration only visible in a running app (headers, error pages, TLS)", how="OWASP ZAP baseline against the test environment"),
    ] if t is not None]
    plan.gaps = [g for g in [
        "What should happen to an inbound event with an unknown type or for an unknown customer?" if inbound else "",
        "Are inbound events checked for freshness (timestamp window) to stop replays?" if inbound else "",
        "Is there rate limiting on public and inbound endpoints, and what are the limits?" if inbound or not rate else "",
        "Must sensitive changes (payments, plan, permissions) be recorded in an audit trail?" if money or authz else "",
        "Which fields are personal data, and who may see them?" if personal else "",
    ] if g]
    plan.environment = ["test environment with test secrets only (never production keys)", "two test users (different customers) and one per role",
                        "outside services stubbed, with a known test signing secret"]
    plan.tools = ["generated API tests (pytest/vitest)", "schemathesis (fuzzing)", "semgrep (SAST)", "trivy (dependencies)", "gitleaks (secrets)", "OWASP ZAP (DAST)"]
    plan.entry_criteria = ["threat model reviewed with the developer of the feature", "test users, roles and secrets provisioned"]
    plan.exit_criteria = ["every threat above has a passing test", "no open critical or high finding from scans", "no secrets in the repository",
                          "fuzzing produces no server errors (500)"]
    plan.metrics = ["threats covered by passing tests / threats identified", "open findings by severity", "authorization matrix cells verified"]
    plan.summary = (f"{len(plan.model)} threats identified from the PRD, each with the test that covers it." if plan.model
                    else "No security-specific requirements; baseline scans run on every change.")
    if no_code:
        plan.assumptions.append("no code yet: scans and API tests run once the repository is attached; the threat model can be reviewed now")
    return plan


# -- reliability ------------------------------------------------------------------------------------------
def reliability(reqs: list[Requirement], open_questions: list[str], no_code: bool) -> SpecialistPlan:
    plan = SpecialistPlan(role="Reliability and Resilience Architect", area="reliability", model_title="Failure modes")
    outside, failure, jobs, idem = _ids(reqs, OUTSIDE), _ids(reqs, tag="failure"), _ids(reqs, JOBS), _ids(reqs, tag="idempotency")
    plan.findings = (_quotes(reqs, req_mod.TAGS["failure"], 4) + _quotes(reqs, OUTSIDE, 4))[:6]
    asynchronous = _ids(reqs, ASYNC)
    if not (outside or failure or jobs or asynchronous):
        plan.verdict, plan.verdict_why = "NOT_NEEDED", "no outside services, background work or failure behaviour in this PRD"
        plan.summary = "Nothing in this PRD depends on other services or background work."
        return plan
    services: dict[str, list[str]] = {}
    for rid in outside:
        r = next(x for x in reqs if x.id == rid)
        names = [m.group(0).lower() for m in OUTSIDE.finditer(r.text) if not re.match(r"webhooks?|callbacks?|external|api of", m.group(0), re.IGNORECASE)]
        name = names[0] if names else ("the provider sending webhooks" if INBOUND.search(r.text) else "the outside service")
        name = SERVICE_NAMES.get(re.sub(r"-", "", name), name)
        services.setdefault(name, []).append(rid)
    named = [n for n in services if not n.startswith("the ")]
    if len(named) == 1:      # the PRD names one provider: unnamed webhook/outside requirements are about it
        for n in [n for n in services if n.startswith("the ")]:
            services[named[0]] = sorted({*services[named[0]], *services.pop(n)})
    for name, ids in services.items():
        inbound = any(INBOUND.search(next(x for x in reqs if x.id == i).text) for i in ids)
        plan.model.append(SpecialistItem(title=f"{name} slow or down", requirement_ids=ids, reference="dependency failure",
                                         detail="calls time out or fail" + ("; inbound deliveries stop, then arrive late and in a burst" if inbound else ""),
                                         test="stub latency and outage; the product times out, reports a clear error and recovers"))
    if (idem or outside) and not asynchronous:      # asynchronous processing adds the fuller "Duplicate message" mode instead
        plan.model.append(SpecialistItem(title="Retries and duplicate deliveries", detail="the same request or event arrives twice after a timeout",
                                         requirement_ids=sorted({*idem, *outside}), reference="at-least-once delivery",
                                         test="deliver the same event twice and after a timeout; state changes once"))
    if jobs:
        plan.model.append(SpecialistItem(title="Background job fails midway or runs twice", detail="a crash or restart leaves partial work, or two instances overlap",
                                         requirement_ids=jobs, reference="job recovery", test="kill the job midway and run two at once; the result is complete and not duplicated"))
    plan.verdict = "NEEDED" if (failure or outside) else "BASELINE"
    plan.verdict_why = "the feature depends on " + ", ".join(x for x in ["outside services" if outside else "", "background work" if jobs else ""] if x) + \
        " and will meet their failures in production"
    plan.tests = [
        SpecialistTest(name="Dependency failure tests", priority="P2", stage="before release", why="outside services time out and fail in production; the product must degrade, not break",
                       how="stubs that return errors, hang, or answer slowly; check timeouts, messages and recovery"),
        SpecialistTest(name="Duplicate-delivery tests", priority="P1" if idem else "P2", stage="CI on every change",
                       why="providers and clients retry by design", how="replay the same request or event; check nothing changes the second time"),
        *([SpecialistTest(name="Job recovery tests", priority="P2", stage="before release", why="scheduled work fails silently",
                          how="interrupt jobs, run them twice in parallel, check completeness")] if jobs else []),
        SpecialistTest(name="Chaos experiment", priority="P3", stage="before release", why="proves recovery under a real fault, not only in unit tests",
                       how="inject latency or an outage on one dependency in a staging-class environment, under load, with automatic abort"),
    ]
    plan.gaps = [g for g in [
        *[q for q in open_questions if re.search(r"error|outage|fail|retr", q, re.IGNORECASE)][:2],
        "How long may an outside service be down before users must be told, and what do they see?" if outside else "",
        "Should failed operations be retried automatically, how often, and for how long?" if outside or jobs else "",
    ] if g]
    plan.environment = ["stubs that can be switched to slow, failing or duplicate-delivering", "a staging-class environment for chaos, never production"]
    plan.tools = ["generated API tests with fault-injecting stubs", "Toxiproxy (latency and outages)", "the platform's Safety Controller for chaos (abort, recovery check)"]
    plan.entry_criteria = ["expected behaviour on failure agreed (the open questions answered)"]
    plan.exit_criteria = ["every failure mode above has a passing test", "recovery verified after each chaos experiment", "no duplicate effects under retry"]
    plan.metrics = ["recovery time after a dependency outage", "errors shown to users during the outage", "duplicate effects (should be zero)"]
    if asynchronous:
        _asynchronous(plan, asynchronous)
    plan.summary = f"{len(plan.model)} failure modes from the PRD's dependencies and background work, each with a test."
    if no_code:
        plan.assumptions.append("no code yet: fault-injection tests are written once the repository is attached")
    return plan


SERVICE_NAMES = {"email": "the email provider or receiving mail servers", "emails": "the email provider or receiving mail servers",
                 "sms": "the SMS provider", "model": "the AI model provider", "llm": "the AI model provider", "oauth": "the identity provider"}
ASYNC = re.compile(r"\b(queues?|workers?|background|asynchronous\w*|async|events?|consumers?|producers?|kafka|sqs|rabbitmq|pub/?sub|streams?|"
                   r"webhooks?|returns? 202|202 accepted|eventual\w*)\b", re.IGNORECASE)
# distributed-systems failure modes for asynchronous processing: (title, detail, test)
ASYNC_MODES = [
    ("Duplicate message", "the same message is delivered twice (at-least-once delivery)", "deliver it twice; one business effect"),
    ("Out-of-order events", "a later event is processed before an earlier one", "reorder two events for the same item; the final state is correct"),
    ("Delayed processing", "a message waits in the queue far longer than usual", "delay one message; the result appears within the agreed time, or is reported late"),
    ("Worker crash mid-processing", "the worker dies after doing part of the work", "kill the worker mid-message; the message is redone once, nothing is lost or doubled"),
    ("Queue unavailable", "the broker is down when the request arrives", "stop the queue; requests are kept durably or clearly refused, never silently dropped"),
    ("Poison message", "one message always fails", "send a malformed message; it is set aside (dead-letter) without blocking the others"),
    ("Retry exhaustion", "retries run out", "fail a message until retries end; it reaches a defined failed state that someone can see"),
    ("Dead-letter replay", "set-aside messages are replayed after a fix", "replay the dead-letter queue; each message takes effect once"),
    ("Backpressure", "messages arrive faster than they can be processed", "send above capacity; latency grows but the system stays up and drains afterwards"),
    ("Consumer restart", "a deploy restarts consumers while messages are in flight", "restart consumers under load; no message is lost or processed twice"),
    ("Message format change", "producers and consumers run different versions during a rollout", "send old-format and new-format messages to the new consumer; both are handled"),
]


def _asynchronous(plan: SpecialistPlan, ids: list[str]) -> None:
    """Failure modes of asynchronous processing, and the end-to-end check a 202 response does not give."""
    plan.verdict = "NEEDED"
    plan.verdict_why = (plan.verdict_why + "; " if plan.verdict_why else "") + f"work is processed asynchronously ({', '.join(ids)}), so delivery is at-least-once and order is not guaranteed"
    for title, detail, test in ASYNC_MODES:
        plan.model.append(SpecialistItem(title=title, detail=detail, requirement_ids=ids, reference="asynchronous processing", test=test))
    plan.tests.insert(0, SpecialistTest(name="End-to-end outcome checks", priority="P1", stage="CI on every change",
                                        why="an accepted request (202) only proves the work was queued; the business outcome is what the requirement asks for",
                                        how="after each request, wait for and assert the final outcome (stored state, emitted event, delivered message), not the response"))
    plan.tests.insert(1, SpecialistTest(name="Asynchronous failure tests", priority="P1", stage="before release",
                                        why="duplicates, reordering, crashes and poison messages happen in production by design, not by accident",
                                        how="inject each failure mode above with a controllable broker or test doubles; check outcomes and that nothing is lost or doubled"))
    plan.gaps += ["How long may it take for the result to be visible (eventual-consistency target)?",
                  "Is there a dead-letter queue, who watches it, and how are messages replayed?",
                  "Does processing need to keep order (per customer, per item), or is any order acceptable?"]
    plan.metrics += ["queue depth and age of the oldest message", "messages dead-lettered", "end-to-end latency from request to outcome"]
    plan.tools.append("a controllable broker in the test environment (or test doubles) that can delay, reorder, duplicate and drop messages")


# -- data integrity ---------------------------------------------------------------------------------------
def data_integrity(reqs: list[Requirement], no_code: bool) -> SpecialistPlan:
    plan = SpecialistPlan(role="Data Integrity Architect", area="data", model_title="Integrity rules")
    state, idem, conc, money, limit = (_ids(reqs, tag="state"), _ids(reqs, tag="idempotency"), _ids(reqs, tag="concurrency"), _ids(reqs, MONEY), _ids(reqs, tag="limit"))
    timed = _ids(reqs, TIME)
    plan.findings = (_quotes(reqs, req_mod.TAGS["state"], 3) + _quotes(reqs, req_mod.TAGS["idempotency"], 2) + _quotes(reqs, TIME, 2))[:6]
    if state or timed:
        plan.model.append(SpecialistItem(title="Every status change follows the rules", detail="only allowed transitions happen, at the right time, and none are skipped",
                                         requirement_ids=sorted({*state, *timed}), reference="state machine", test="walk every allowed and forbidden transition, at time boundaries"))
    if idem:
        plan.model.append(SpecialistItem(title="Repeated input has one effect", detail="a duplicate request or event never creates a second record or change",
                                         requirement_ids=idem, reference="idempotency", test="send twice; count records and changes"))
    if conc or idem:
        plan.model.append(SpecialistItem(title="Simultaneous changes stay consistent", detail="two changes to the same record at once do not lose one or duplicate it",
                                         requirement_ids=sorted({*conc, *idem}), reference="concurrency", test="parallel requests on one record; check the final state"))
    if money:
        plan.model.append(SpecialistItem(title="Our records match the provider's", detail="payments and subscriptions in our database agree with the payment provider",
                                         requirement_ids=money, reference="reconciliation", test="after each test flow, compare our state with the provider stub's"))
    if limit:
        plan.model.append(SpecialistItem(title="Limits are enforced on every path", detail="a limit holds for API calls, background jobs and imports alike",
                                         requirement_ids=limit, reference="invariant", test="reach the limit through each path; the next one is refused"))
    if not plan.model:
        plan.verdict, plan.verdict_why = "NOT_NEEDED", "no statuses, duplicates, money or limits in this PRD"
        plan.summary = "No data-integrity rules in this PRD beyond ordinary validation."
        return plan
    plan.verdict, plan.verdict_why = "NEEDED", f"{len(plan.model)} rules about the data's correctness are stated or implied"
    plan.tests = [SpecialistTest(name=i.title, why=i.detail, how=i.test, priority="P1" if i.reference in ("idempotency", "reconciliation", "invariant") else "P2",
                                 stage="CI on every change") for i in plan.model]
    plan.gaps = [g for g in ["When our records and the provider's disagree, which one wins, and who is told?" if money else "",
                             "Can a status change be undone, and by whom?" if state else ""] if g]
    plan.environment = ["a throwaway database per run, seeded with records in every status"]
    plan.tools = ["generated API tests with database checks", "the product's migrations, run before every test run"]
    plan.exit_criteria = ["every rule above has a passing test", "no duplicates after retry or parallel tests", "reconciliation shows no differences" if money else "data checks pass after every flow"]
    plan.metrics = ["rules verified / rules identified", "duplicates found", "reconciliation differences"]
    plan.summary = f"{len(plan.model)} integrity rules, each checked against the database after the test, not only the API response."
    if no_code:
        plan.assumptions.append("no code yet: database checks are written once the data model exists")
    return plan


# -- UX and accessibility, AI quality (only when the PRD calls for them) ---------------------------------------------
def ux(reqs: list[Requirement]) -> SpecialistPlan:
    ui = _ids(reqs, tag="ui")
    plan = SpecialistPlan(role="UX and Accessibility Architect", area="ux", model_title="User journeys")
    if not ui:
        plan.verdict, plan.verdict_why = "NOT_NEEDED", "no screens or user-facing flows are described; add when designs or UI requirements exist"
        plan.summary = "No UI requirements in this PRD."
        return plan
    plan.findings = _quotes(reqs, req_mod.TAGS["ui"])
    plan.verdict, plan.verdict_why = "NEEDED", "the PRD describes what users see and do on screen"
    plan.model = [SpecialistItem(title=f"{rid} journey", requirement_ids=[rid], test="browser test of the journey, keyboard only, at mobile width") for rid in ui]
    plan.tests = [SpecialistTest(name="End-to-end journeys", why="the API can work while the screens don't", how="Playwright tests of each journey", priority="P2"),
                  SpecialistTest(name="Accessibility checks", why="keyboard, screen-reader and contrast problems exclude users (WCAG 2.2 AA)",
                                 how="axe checks on each screen plus a keyboard-only pass", priority="P2"),
                  SpecialistTest(name="Visual and responsive checks", why="layouts break at other widths and browsers", how="screenshots at mobile and desktop widths", priority="P3")]
    plan.tools = ["Playwright", "axe-core"]
    plan.exit_criteria = ["every journey passes", "no serious or critical accessibility violations"]
    plan.gaps = ["Are there designs for each screen state (empty, loading, error)?"]
    plan.summary = f"{len(ui)} user journeys to test in the browser, with accessibility."
    return plan


def ai_quality(reqs: list[Requirement]) -> SpecialistPlan:
    ai = _ids(reqs, tag="ai")
    plan = SpecialistPlan(role="AI Quality Architect", area="ai", model_title="Output risks")
    if not ai:
        plan.verdict, plan.verdict_why = "NOT_NEEDED", "no AI or model-generated output in this PRD"
        plan.summary = "No AI features in this PRD."
        return plan
    plan.findings = _quotes(reqs, req_mod.TAGS["ai"])
    plan.verdict, plan.verdict_why = "NEEDED", "the PRD includes model-generated output shown to users or acted on"
    plan.model = [SpecialistItem(title="Ungrounded or wrong output", requirement_ids=ai, test="evaluation set with expected facts"),
                  SpecialistItem(title="Prompt injection through user or outside content", requirement_ids=ai, test="adversarial inputs that try to change instructions"),
                  SpecialistItem(title="Unsafe or off-policy content", requirement_ids=ai, test="forbidden-output checks"),
                  SpecialistItem(title="Model quality drops after a model, prompt or setting change", requirement_ids=ai,
                                 test="score the evaluation set against the last accepted run"),
                  SpecialistItem(title="Inconsistent or biased answers", requirement_ids=ai, test="repeated runs and accuracy by user group")]
    plan.tests = [SpecialistTest(name="Evaluation suite", why="model output can't be checked with exact asserts", how="promptfoo/DeepEval: expected and forbidden outputs, scored", priority="P1"),
                  SpecialistTest(name="Prompt injection tests", why="content from users or outside sources can hijack the model", how="adversarial corpus", priority="P1"),
                  SpecialistTest(name="Model regression", why="model or prompt changes silently change quality", how="re-run the evaluation suite on every prompt or model change", priority="P2",
                                 stage="CI on every change"),
                  SpecialistTest(name="Consistency and bias", why="the same input can get different answers, and some user groups can get worse ones",
                                 how="repeat each evaluation input several times; compare accuracy across user groups", priority="P2"),
                  SpecialistTest(name="Latency, cost and fallback", why="a slow, costly or unavailable model breaks the feature even when answers are good",
                                 how="time and cost per request on the evaluation set; tests with the model unavailable", priority="P2")]
    plan.tools = ["promptfoo or DeepEval"]
    plan.exit_criteria = ["evaluation score at or above the agreed threshold and no lower than the last accepted run", "no prompt-injection test succeeds"]
    plan.gaps = ["What does a good output look like (examples), and what must never appear?",
                 "What accuracy is good enough, and how much may it drop before a model or prompt change is rejected?"]
    plan.summary = ("Model output is evaluated against expected and forbidden content, including injection attempts; model quality is "
                    "scored on every model, prompt or setting change.")
    return plan


def build_specialists(reqs: list[Requirement], open_questions: list[str], slos: dict | None, no_code: bool) -> list[SpecialistPlan]:
    testable = [r for r in reqs if r.testable is not False]
    return [performance(testable, slos or {}, no_code), security(testable, no_code), reliability(testable, open_questions, no_code),
            data_integrity(testable, no_code), ux(testable), ai_quality(testable)]
