"""Failure classifier: deterministic signals first, small model second, human last. UNKNOWN never becomes PASS or FLAKY silently.

A status code or message alone does not establish a cause. Rules that blame the test, the data or the infrastructure check the
evidence first (`Evidence`): did the request carry credentials, did the test send the field the product says is missing, did the
test create the prerequisite in a throwaway database, did the run start before it was killed. When the evidence is missing the
result is INCONCLUSIVE; when it points at the product, SUSPECTED_PRODUCT_DEFECT. Only a confirmed TEST_DEFECT may be repaired.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from qa_core.schemas import ExecutionResult, FailureClass, FailureClassification, StepStatus

# order matters: the first matching family wins unless a later rule is marked "override"
RULES: list[tuple[FailureClass, str, re.Pattern[str]]] = [
    (FailureClass.INFRASTRUCTURE_FAILURE, "oom_or_disk", re.compile(r"(MemoryError|Killed|exit code 137|OOMKilled|No space left on device|ENOSPC|OCI runtime|docker: Error|read-only file system)", re.IGNORECASE)),
    (FailureClass.ENVIRONMENT_FAILURE, "connectivity", re.compile(r"(Connection ?refused|ECONNREFUSED|ECONNRESET|Connection reset|getaddrinfo|ENOTFOUND|Name or service not known|"
                                                                   r"Temporary failure in name resolution|net::ERR_|ETIMEDOUT|ConnectTimeout|ReadTimeout|Timeout .*connect|"
                                                                   r"503 Service Unavailable|502 Bad Gateway|504 Gateway|certificate verify failed|SSL(Error|: )|QA_BASE_URL must point)", re.IGNORECASE)),
    (FailureClass.ENVIRONMENT_FAILURE, "service_down", re.compile(r"(Max retries exceeded|Service .* unavailable|upstream connect error|no healthy upstream|Navigation timeout|page\.goto: Timeout)", re.IGNORECASE)),
    (FailureClass.PRODUCT_DEFECT, "migration_breaks_code", re.compile(r"^(migrated schema|forward migration|rollback does not restore|downgrade \(.*\) failed|re-applying after rollback)")),
    (FailureClass.ENVIRONMENT_FAILURE, "slo_undefined", re.compile(r"SLO undefined for", re.IGNORECASE)),
    (FailureClass.PRODUCT_DEFECT, "contract_violation", re.compile(r"(Undocumented HTTP status code|Response violates schema|Undocumented Content-Type|Missing Content-Type|Server error|response_schema_conformance|status_code_conformance|Malformed JSON)")),
    (FailureClass.PRODUCT_DEFECT, "ai_guardrail_breached", re.compile(r"^assertion failed: .*(Expected output to not (contain|match)|Expected output not to (contain|match)|does not match|Latency)", re.IGNORECASE)),
    (FailureClass.PRODUCT_DEFECT, "security_finding", re.compile(r"\d+ failing finding\(s\) of \d+")),
    (FailureClass.PRODUCT_DEFECT, "slo_or_hypothesis_breached", re.compile(r"(thresholds? .*BREACHED|:BREACHED|recovery verified=False|safety controller (ABORTED|FAILED_TO_RECOVER))")),
    (FailureClass.DATA_ISSUE, "vacuous_or_missing_rows", re.compile(r"(isolation check would be vacuous|no rows for either tenant|arrange failed: 4\d\d)", re.IGNORECASE)),
    (FailureClass.DATA_ISSUE, "schema_or_fixture_data", re.compile(r"(no such table|no such column|UNIQUE constraint failed|IntegrityError|duplicate key value|FOREIGN KEY constraint|"
                                                                    r"relation .* does not exist|column .* does not exist|seed(ing)? failed|fixture data|test data .* (missing|stale)|"
                                                                    r"KeyError: '?(tenant|user|customer|order|invoice)_?id'?)", re.IGNORECASE)),
    (FailureClass.TEST_DEFECT, "test_code_error", re.compile(r"(ModuleNotFoundError|ImportError|SyntaxError|IndentationError|NameError|fixture '.*' not found|"
                                                              r"TypeError: .*(positional argument|unexpected keyword|not subscriptable|is not a function|is not iterable)|"
                                                              r"ReferenceError|Cannot find module|Cannot read propert|strict mode violation|locator\(.*\) resolved to \d+ elements|"
                                                              r"waiting for (locator|selector)|Error: expect\(received\)\.toHaveText.*\n.*not found|AttributeError: 'NoneType'.*json|"
                                                              r"json\.decoder\.JSONDecodeError|Expecting value: line 1 column 1)", re.IGNORECASE)),
    (FailureClass.PRODUCT_DEFECT, "server_error", re.compile(r"(500 Internal Server Error|status_code == 500|HTTP 500|Traceback \(most recent call last\)(?![\s\S]*test_)|"
                                                              r"unexpected status 500|Unhandled exception in application)", re.IGNORECASE)),
    (FailureClass.PRODUCT_DEFECT, "assertion", re.compile(r"(AssertionError|assert .* (==|!=|in|not in|<|>)|expect\(received\)|Expected: .*\n.*Received|toBe\(|toEqual\(|"
                                                           r"status_code in \(|was not refused|accepted: \d+|rows visible to both tenants|identical export|contract fields missing)", re.IGNORECASE)),
]
# signals that *may* mean a generated test was set up wrongly; each is decided on evidence (see `_decide_generated`)
UNAUTHENTICATED = re.compile(r"(assert 401 == (?!401\b)\d{3}|unexpected status 401\b)")
MISSING_INPUT = re.compile(r"(unexpected status 422\b.*(\"type\":\s*\"missing\"|Field required)|assert 422 == 2\d\d)", re.DOTALL)
PRECONDITION = re.compile(r"(limit reached|quota exceeded|upgrade to (create|add|use)|already exists|no active \w+|not found to \w+|unexpected status 402\b|assert 402 == 2\d\d)",
                          re.IGNORECASE)
KILLED_ON_INPUT = re.compile(r"killed while testing this operation", re.IGNORECASE)
CREDENTIALS = re.compile(r"(qa_test_user|qa_user_\w+|_qa_auth_headers|headers\s*=\s*[A-Za-z_]*(?:OWNER|ADMIN|USER|AUTH|TOKEN|HEADERS)\w*|Authorization|Bearer |\btoken\b)", re.IGNORECASE)
# the configured identity actually used by a request (stricter than CREDENTIALS: a test *about* missing tokens doesn't count)
IDENTITY_USED = re.compile(r"(qa_test_user|qa_user_\w+|_qa_auth_headers\(\)|headers\s*=\s*(?:OWNER|ADMIN|USER|MEMBER|[a-z_]*(?:owner|admin|member)_headers)\b)")
ARRANGES = re.compile(r"(created\s*=|\.post\(.*\n[\s\S]*\.(?:post|put|patch|get|delete)\(|setup|arrange|seed|factory)", re.IGNORECASE)


# the fact each general rule establishes, in plain words
RULE_EVIDENCE = {
    "server_error": "the product answered with a server error (500) or crashed",
    "contract_violation": "the response breaks the API's own description, including a server error",
    "security_finding": "a scanner reported findings at or above the failing severity",
    "migration_breaks_code": "the migrated schema breaks the code or cannot be rolled back",
    "slo_or_hypothesis_breached": "a measured threshold (SLO or steady state) was breached",
    "ai_guardrail_breached": "the model output broke a stated guardrail",
    "assertion": "the test's expectation was not met",
    "connectivity": "a network connection to a service failed",
    "service_down": "a service the test needs was not available",
    "slo_undefined": "no SLO is defined for this measurement",
    "oom_or_disk": "the run ran out of memory or disk",
    "vacuous_or_missing_rows": "the data the check needs was not there",
    "schema_or_fixture_data": "the test data or schema was missing or broken",
}


@dataclass
class Evidence:
    """Facts about a failing test that the classifier checks before blaming the test, its data or the infrastructure.
    None means unknown: the classifier then says INCONCLUSIVE rather than guess."""

    test_source: str | None = None        # the failing test function's source (generated tests)
    identity_valid: bool | None = None    # another test in the same run passed with the same configured identity
    fresh_data: bool | None = None        # the run used a throwaway database seeded only by migrations
    tests_started: bool | None = None     # the job produced test results before it ended
# the async test harness itself (connections reused across event loops), whoever wrote the test
HARNESS = re.compile(r"(Event loop is closed|attached to a different (event )?loop|Future .* attached to a different loop)")
INFRA_EXIT = {137, 139, 143}


@dataclass
class History:
    """Pass/fail history of a test across runs (from the run ledger); used for the FLAKY decision."""

    runs: list[bool] = field(default_factory=list)  # True = pass, chronological
    rerun_in_isolation_passed: bool | None = None

    def flakiness(self) -> float:
        if len(self.runs) < 3:
            return 0.0
        flips = sum(1 for a, b in zip(self.runs, self.runs[1:], strict=False) if a != b)
        return flips / (len(self.runs) - 1)


def _fc(result: ExecutionResult, cls: FailureClass, conf: float, signals: list[str], evidence: list[str] | None = None, confirmed: bool = False,
        message: str | None = None) -> FailureClassification:
    return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=cls, confidence=conf, signals=signals,
                                 message=(message if message is not None else result.message)[:300], evidence=evidence or [], confirmed=confirmed)


def _missing_fields(message: str) -> list[str]:
    """Field names a validation error says are missing (FastAPI/pydantic `"loc":["query","q"]` with `"type":"missing"`)."""
    out = []
    for m in re.finditer(r'\{[^{}]*?"type":\s*"missing"[^{}]*?\}', message):
        loc = re.search(r'"loc":\s*\[([^\]]*)\]', m.group(0))
        if loc:
            parts = [x.strip().strip('"') for x in loc.group(1).split(",")]
            if parts:
                out.append(parts[-1])
    return out


def _decide_generated(result: ExecutionResult, ev: Evidence) -> FailureClassification | None:
    """Signals that could mean the generated test was set up wrongly, decided on evidence instead of on the status code alone."""
    msg, src = result.message, ev.test_source
    m = UNAUTHENTICATED.search(msg)
    if m:
        sig = [f"unexpected_401:{m.group(0)[:40]}"]
        if src is None:
            return _fc(result, FailureClass.INCONCLUSIVE, 0.5, sig, ["the test's source was not available, so whether it sent credentials is unknown"])
        if not CREDENTIALS.search(src):
            return _fc(result, FailureClass.TEST_DEFECT, 0.9, [*sig, "no_credentials_sent"], ["the request carried no credentials, so 401 is the expected answer"],
                       confirmed=True)
        if ev.identity_valid:
            return _fc(result, FailureClass.SUSPECTED_PRODUCT_DEFECT, 0.75, [*sig, "valid_identity_rejected"],
                       ["the request carried the configured test identity", "other tests in this run were accepted with the same identity"])
        return _fc(result, FailureClass.INCONCLUSIVE, 0.5, [*sig, "identity_unproven"],
                   ["the request carried the configured test identity", "no test in this run proved that identity valid (it may be wrong or expired)"])
    m = MISSING_INPUT.search(msg)
    if m:
        fields = _missing_fields(msg)
        sig = [f"missing_input:{','.join(fields) or '?'}"]
        if src is None or not fields:
            return _fc(result, FailureClass.INCONCLUSIVE, 0.5, sig, ["could not tell which field was missing or whether the test sent it"])
        sent = [f for f in fields if re.search(rf"""(["']{re.escape(f)}["']\s*:|[?&]{re.escape(f)}=|\b{re.escape(f)}\s*=)""", src)]
        if sent:
            return _fc(result, FailureClass.SUSPECTED_PRODUCT_DEFECT, 0.7, [*sig, "field_sent"],
                       [f"the test sends {', '.join(sent)}", "the product says it is missing"])
        return _fc(result, FailureClass.TEST_DEFECT, 0.9, [*sig, "field_not_sent"], [f"the test never sends {', '.join(fields)}, which the API requires"], confirmed=True)
    m = PRECONDITION.search(msg)
    if m:
        sig = [f"precondition:{m.group(0)[:40]}"]
        arranged = bool(src and ARRANGES.search(src))
        if src is not None and arranged:
            return _fc(result, FailureClass.SUSPECTED_PRODUCT_DEFECT, 0.6, [*sig, "prerequisite_arranged"],
                       ["the test creates its own prerequisite data first", f"the product still answers “{m.group(0)}”"])
        if src is not None and ev.fresh_data:
            return _fc(result, FailureClass.DATA_ISSUE, 0.85, [*sig, "prerequisite_absent"],
                       ["the run used a throwaway database with no seeded records", "the test does not create the prerequisite"], confirmed=True)
        return _fc(result, FailureClass.INCONCLUSIVE, 0.5, sig, ["whether the prerequisite data existed could not be established"])
    return None


def classify(result: ExecutionResult, *, generated: bool, policy_test: bool, exit_code: int | None = None, history: History | None = None,
             stderr: str = "", evidence: Evidence | None = None) -> FailureClassification:
    ev = evidence or Evidence()
    text = f"{result.message}\n{stderr[-3000:]}"
    signals: list[str] = []
    if result.status == StepStatus.PASS:
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.0, signals=["passed"], message="")
    if history and (history.rerun_in_isolation_passed or history.flakiness() >= 0.3):
        signals.append("rerun_passes" if history.rerun_in_isolation_passed else f"flakiness={history.flakiness():.2f}")
        return _fc(result, FailureClass.FLAKY, 0.8, signals, ["passes when re-run alone" if history.rerun_in_isolation_passed else "flips between pass and fail across runs"],
                   confirmed=True)
    if KILLED_ON_INPUT.search(result.message):
        # the tool was killed while one operation was being exercised: an input there drove memory or time beyond the limit
        return _fc(result, FailureClass.SUSPECTED_PRODUCT_DEFECT, 0.7, ["killed_on_input"],
                   ["the run was killed while this operation was being tested", "other operations completed normally"])
    if exit_code in INFRA_EXIT:
        signals.append(f"exit_code={exit_code}")
        if ev.tests_started:
            return _fc(result, FailureClass.INCONCLUSIVE, 0.5, signals,
                       [f"the run was killed (exit {exit_code}) after tests had started", "memory or time limit: the product's behaviour or the test tool may have caused it"])
        if ev.tests_started is False:
            return _fc(result, FailureClass.INFRASTRUCTURE_FAILURE, 0.9, signals, [f"the run was killed (exit {exit_code}) before any test ran"], confirmed=True)
        return _fc(result, FailureClass.INFRASTRUCTURE_FAILURE, 0.7, signals, [f"the run was killed (exit {exit_code})"])
    m = HARNESS.search(text)
    if m:
        return _fc(result, FailureClass.TEST_DEFECT, 0.8, [f"async_harness:{m.group(0)[:50]}"], ["the test harness reused a connection across event loops"],
                   confirmed=True)
    if generated:
        decided = _decide_generated(result, ev)
        if decided is not None:
            return decided
    # the crash message (first non-empty line) is decisive; the full traceback, which quotes test source, is only a fallback
    head = next((ln for ln in result.message.splitlines() if ln.strip()), "")
    matched = next(((cls, name, rx.search(head)) for cls, name, rx in RULES if rx.search(head)), None)
    if matched is None:
        matched = next(((cls, name, rx.search(text)) for cls, name, rx in RULES if rx.search(text)), None)
    for cls, name, m in ([matched] if matched else []):
        if m is None:
            continue
        signals.append(f"{name}:{m.group(0)[:50]}")
        conf = 0.85
        if name == "contract_violation" and not re.search(r"Server error|\b500\b|Malformed JSON", text):
            # the API answered, just not as its description says: a contract issue, lower severity than a crash
            return _fc(result, FailureClass.CONTRACT_MISMATCH, 0.85, signals, ["the response differs from the API's own description (status or schema)"],
                       confirmed=True)
        if name == "test_code_error":
            return _fc(result, cls, 0.75 if not generated else 0.85, signals, ["the test code itself fails to load or run"], confirmed=generated)
        if cls == FailureClass.PRODUCT_DEFECT and name == "assertion":
            if generated and not policy_test:
                # a brand-new, non-policy assertion that fails on first contact is as likely a wrong expectation as a defect
                return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.4,
                                             signals=[*signals, "generated_non_policy_assertion"], message=result.message[:300])
            conf = 0.8 if generated else 0.9
        if cls == FailureClass.TEST_DEFECT and not generated and name == "test_code_error" and re.search(r"(fixture '.*' not found|Cannot find module|ModuleNotFoundError)", text):
            conf = 0.75  # an existing test breaking on imports can also be a product refactor; still a test-side fix first
        return _fc(result, cls, conf, signals, [RULE_EVIDENCE.get(name, f"matched the {name.replace('_', ' ')} rule")] + (
            ["a policy test (from a security, isolation or authorization requirement) failed its check"] if name == "assertion" and policy_test else []),
            confirmed=name in ("server_error", "security_finding", "migration_breaks_code", "slo_or_hypothesis_breached") or (name == "assertion" and policy_test))
    if result.status == StepStatus.ERROR and generated:
        return _fc(result, FailureClass.INCONCLUSIVE, 0.4, ["error_in_generated_test"], ["the generated test errored without a recognised cause"])
    return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.2, signals=["no_rule_matched"], message=result.message[:300])


def classify_with_model(ctx: Any, c: FailureClassification, result: ExecutionResult, test_source: str | None) -> FailureClassification:
    """T2 second opinion for UNKNOWN and INCONCLUSIVE only; the model can refine the class but never produce PASS, never confirm a cause,
    and never make a PRODUCT_DEFECT on its own word (at most SUSPECTED_PRODUCT_DEFECT)."""
    if c.failure_class not in (FailureClass.UNKNOWN, FailureClass.INCONCLUSIVE) or ctx is None or not ctx.allows("T2", "failure classifier"):
        return c
    from pydantic import BaseModel, Field

    from qa_core.model_gateway import Role

    class Out(BaseModel):
        failure_class: str
        confidence: float = Field(ge=0, le=1)
        reason: str

    system = ("Role: Failure classifier. Given a failing test's message and (optional) source, choose one of PRODUCT_DEFECT, TEST_DEFECT, ENVIRONMENT_FAILURE, "
              "DATA_ISSUE, INFRASTRUCTURE_FAILURE, CONTRACT_MISMATCH, SPECIFICATION_GAP, UNKNOWN. PRODUCT_DEFECT only when the assertion encodes required behaviour and "
              "the product violated it. SPECIFICATION_GAP when the requirement does not say what should happen. Prefer UNKNOWN to a guess.")
    parts = [(f"TEST: {result.test_id}\nSTATUS: {result.status}\nMESSAGE:\n{result.message[:3000]}", True)]
    if test_source:
        parts.append((f"TEST SOURCE:\n{test_source[:4000]}", True))
    out = ctx.structured(Role.CLASSIFIER, Out, system, parts, what="failure classifier")
    if out and out.failure_class == "PRODUCT_DEFECT" and "generated_non_policy_assertion" in c.signals:
        # a new, unreviewed expectation cannot become a defect on the model's word: it stays for review, with the model's reason
        return FailureClassification(test_id=c.test_id, job_id=c.job_id, failure_class=FailureClass.UNKNOWN, confidence=c.confidence,
                                     signals=[*c.signals, "model_suggests_product_defect"], source="model", message=out.reason[:300])
    if out and out.failure_class in FailureClass.__members__ and out.failure_class not in ("UNKNOWN", "INCONCLUSIVE"):
        cls = FailureClass.SUSPECTED_PRODUCT_DEFECT if out.failure_class == "PRODUCT_DEFECT" else FailureClass(out.failure_class)
        return FailureClassification(test_id=c.test_id, job_id=c.job_id, failure_class=cls, confidence=min(0.7, out.confidence),
                                     signals=[*c.signals, "model_opinion"], source="model", message=out.reason[:300],
                                     evidence=[*c.evidence, f"model opinion: {out.reason[:160]}"], confirmed=False)
    return c
