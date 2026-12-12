"""Verifier v1: a result counts only when the plugin's own report backs it and the test asserts something.
VERIFIED | UNVERIFIED | CONTRADICTED are stored as evidence-bearing verdicts; gates ignore anything but VERIFIED."""
from __future__ import annotations

import json
import re
from typing import Any

from qa_core.schemas import Evidence, ExecutionResult, StepStatus, VerifierVerdict

PY_ASSERT = re.compile(r"^\s*assert\b", re.MULTILINE)
TS_ASSERT = re.compile(r"\bexpect\s*\(|\bcheck\s*\(")


def _report_entries(evidence: list[Evidence], read: Any) -> dict[str, str]:
    """test id -> outcome from any machine report present (pytest json, junit, vitest json, playwright json, k6 summary)."""
    out: dict[str, str] = {}
    for ev in evidence:
        name = ev.labels.get("file", "")
        try:
            raw = read(ev)
        except Exception as e:  # noqa: BLE001
            out[f"unreadable:{ev.id}"] = f"error:{type(e).__name__}"
            continue
        if name == "pytest-report.json":
            for t in json.loads(raw).get("tests", []):
                out[f"test:{t['nodeid']}"] = t.get("outcome", "")
        elif name == "vitest.json":
            for f in json.loads(raw).get("testResults", []):
                for a in f.get("assertionResults", []):
                    out[a.get("fullName") or a.get("title")] = a.get("status", "")
        elif name == "playwright.json":
            def walk(s):
                for spec in s.get("specs", []):
                    for t in spec.get("tests", []):
                        out[spec.get("title", "")] = ((t.get("results") or [{}])[-1].get("status") or t.get("status") or "")
                for c in s.get("suites", []):
                    walk(c)
            for s in json.loads(raw).get("suites", []):
                walk(s)
        elif name == "k6-summary.json":
            checks = json.loads(raw).get("metrics", {}).get("checks", {})
            out["test:qa_generated/k6-smoke.js::checks"] = "passed" if int(checks.get("fails", 0)) == 0 and int(checks.get("passes", 0)) > 0 else "failed"
        elif name == "junit.xml":
            text = raw.decode(errors="replace")
            for m in re.finditer(r'<testcase [^>]*classname="([^"]*)"[^>]*name="([^"]*)"[^>]*?(/>|>(.*?)</testcase>)', text, re.DOTALL):
                body = m.group(4) or ""
                status = "failed" if "<failure" in body else ("error" if "<error" in body else ("skipped" if "<skipped" in body else "passed"))
                out.setdefault("junit:" + m.group(1) + "::" + m.group(2), status)
    return out


PASSING = {"passed", "PASS", "xpassed"}


def verify(result: ExecutionResult, evidence: list[Evidence], read: Any, test_source: str | None) -> VerifierVerdict:
    checks: list[str] = []
    entries = _report_entries(evidence, read)
    verdict = "VERIFIED"
    key_candidates = [result.test_id, result.test_id.split("::", 1)[-1], result.test_id.split("::")[-1]]
    reported = next((entries[k] for k in key_candidates if k in entries), None)
    if reported is None:
        verdict = "UNVERIFIED"
        checks.append("no report entry backs this result")
    else:
        checks.append(f"report outcome {reported}")
        if result.status == StepStatus.PASS and reported not in PASSING:
            verdict = "CONTRADICTED"
            checks.append("result says PASS but the report does not")
        elif result.status != StepStatus.PASS and reported in PASSING:
            verdict = "CONTRADICTED"
            checks.append("result says failure but the report says passed")
    if test_source is not None:
        n = len(PY_ASSERT.findall(test_source)) if result.test_id.endswith(")") or ".py::" in result.test_id else len(TS_ASSERT.findall(test_source))
        checks.append(f"{n} assertions in test source")
        if n == 0 and result.status == StepStatus.PASS:
            verdict = "CONTRADICTED"
            checks.append("a passing test without assertions proves nothing")
    if result.status == StepStatus.PASS and result.duration_ms == 0 and ".py::" in result.test_id and reported in PASSING:
        checks.append("zero duration (suspicious but reported)")
    return VerifierVerdict(test_id=result.test_id, job_id=result.job_id, verdict=verdict, checks=checks, evidence_ids=[e.id for e in evidence][:10])
