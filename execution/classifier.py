"""Failure classifier: deterministic signals first, small model second, human last. UNKNOWN never becomes PASS or FLAKY silently."""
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
# failures that say a *generated* test was set up wrongly, not that the product misbehaved; checked first for generated tests
GENERATED_RULES = [
    (FailureClass.TEST_DEFECT, "request_not_authenticated", re.compile(r"(assert 401 == (?!401\b)\d{3}|unexpected status 401\b)")),
    (FailureClass.TEST_DEFECT, "required_input_missing", re.compile(r"(unexpected status 422\b.*(\"type\":\s*\"missing\"|Field required)|assert 422 == 2\d\d)")),
    (FailureClass.DATA_ISSUE, "precondition_state", re.compile(r"(limit reached|quota exceeded|upgrade to (create|add|use)|already exists|no active \w+|not found to \w+|unexpected status 402\b|assert 402 == 2\d\d)",
                                                               re.IGNORECASE)),
]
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


def classify(result: ExecutionResult, *, generated: bool, policy_test: bool, exit_code: int | None = None, history: History | None = None,
             stderr: str = "") -> FailureClassification:
    text = f"{result.message}\n{stderr[-3000:]}"
    signals: list[str] = []
    if result.status == StepStatus.PASS:
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.0, signals=["passed"], message="")
    if history and (history.rerun_in_isolation_passed or history.flakiness() >= 0.3):
        signals.append("rerun_passes" if history.rerun_in_isolation_passed else f"flakiness={history.flakiness():.2f}")
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.FLAKY, confidence=0.8, signals=signals, message=result.message[:300])
    if exit_code in INFRA_EXIT:
        signals.append(f"exit_code={exit_code}")
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.INFRASTRUCTURE_FAILURE, confidence=0.85, signals=signals,
                                     message=result.message[:300])
    m = HARNESS.search(text)
    if m:
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.TEST_DEFECT, confidence=0.8,
                                     signals=[f"async_harness:{m.group(0)[:50]}"], message=result.message[:300])
    if generated:
        for cls, name, rx in GENERATED_RULES:
            m = rx.search(result.message)
            if m:
                return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=cls, confidence=0.75,
                                             signals=[f"{name}:{m.group(0)[:50]}", "generated_test_setup"], message=result.message[:300])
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
        if cls == FailureClass.PRODUCT_DEFECT and name == "assertion":
            if generated and not policy_test:
                # a brand-new, non-policy assertion that fails on first contact is as likely a wrong expectation as a defect
                return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.4,
                                             signals=[*signals, "generated_non_policy_assertion"], message=result.message[:300])
            conf = 0.8 if generated else 0.9
        if cls == FailureClass.TEST_DEFECT and not generated and name == "test_code_error" and re.search(r"(fixture '.*' not found|Cannot find module|ModuleNotFoundError)", text):
            conf = 0.75  # an existing test breaking on imports can also be a product refactor; still a test-side fix first
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=cls, confidence=conf, signals=signals, message=result.message[:300])
    if result.status == StepStatus.ERROR and generated:
        return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.TEST_DEFECT, confidence=0.55, signals=["error_in_generated_test"],
                                     message=result.message[:300])
    return FailureClassification(test_id=result.test_id, job_id=result.job_id, failure_class=FailureClass.UNKNOWN, confidence=0.2, signals=["no_rule_matched"], message=result.message[:300])


def classify_with_model(ctx: Any, c: FailureClassification, result: ExecutionResult, test_source: str | None) -> FailureClassification:
    """T2 second opinion for UNKNOWN only; the model can refine the class but never produce PASS."""
    if c.failure_class != FailureClass.UNKNOWN or ctx is None or not ctx.allows("T2", "failure classifier"):
        return c
    from pydantic import BaseModel, Field

    from qa_core.model_gateway import Role

    class Out(BaseModel):
        failure_class: str
        confidence: float = Field(ge=0, le=1)
        reason: str

    system = ("Role: Failure classifier. Given a failing test's message and (optional) source, choose one of PRODUCT_DEFECT, TEST_DEFECT, ENVIRONMENT_FAILURE, "
              "DATA_ISSUE, INFRASTRUCTURE_FAILURE, UNKNOWN. PRODUCT_DEFECT only when the assertion encodes required behaviour and the product violated it.")
    parts = [(f"TEST: {result.test_id}\nSTATUS: {result.status}\nMESSAGE:\n{result.message[:3000]}", True)]
    if test_source:
        parts.append((f"TEST SOURCE:\n{test_source[:4000]}", True))
    out = ctx.structured(Role.CLASSIFIER, Out, system, parts, what="failure classifier")
    if out and out.failure_class == "PRODUCT_DEFECT" and "generated_non_policy_assertion" in c.signals:
        # a new, unreviewed expectation cannot become a defect on the model's word: it stays for review, with the model's reason
        return FailureClassification(test_id=c.test_id, job_id=c.job_id, failure_class=FailureClass.UNKNOWN, confidence=c.confidence,
                                     signals=[*c.signals, "model_suggests_product_defect"], source="model", message=out.reason[:300])
    if out and out.failure_class in FailureClass.__members__ and out.failure_class != "UNKNOWN":
        return FailureClassification(test_id=c.test_id, job_id=c.job_id, failure_class=FailureClass(out.failure_class), confidence=min(0.7, out.confidence),
                                     signals=[*c.signals, "model_opinion"], source="model", message=out.reason[:300])
    return c
