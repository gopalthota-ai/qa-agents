"""Verifier v1: a result counts only when the plugin's own report backs it and the test asserts something.
VERIFIED | UNVERIFIED | CONTRADICTED are stored as evidence-bearing verdicts; gates ignore anything but VERIFIED."""
from __future__ import annotations

import contextlib
import json
import re
from typing import Any

from qa_core.schemas import Evidence, ExecutionResult, StepStatus, VerifierVerdict

PY_ASSERT = re.compile(r"^\s*assert\b", re.MULTILINE)
TS_ASSERT = re.compile(r"\bexpect\s*\(|\bcheck\s*\(")


def _report_entries(evidence: list[Evidence], read: Any) -> dict[str, str]:
    """test id -> outcome from any machine report present (pytest json, junit, vitest json, playwright json, k6 summary)."""
    out: dict[str, str] = {}
    ck: dict[str, bytes] = {}
    for ev in evidence:
        if ev.labels.get("file", "") in ("checksum-a.json", "checksum-b.json"):
            with contextlib.suppress(Exception):
                ck[ev.labels["file"]] = read(ev)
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
            metrics = json.loads(raw).get("metrics", {})
            checks = metrics.get("checks", {})
            checks_ok = int(checks.get("fails", 0)) == 0 and int(checks.get("passes", 0)) > 0
            out["test:qa_generated/k6-smoke.js::checks"] = out["test:qa_generated/k6-workload.js::checks"] = "passed" if checks_ok else "failed"
            all_th: list[bool] = []
            for mname, m in metrics.items():
                th = m.get("thresholds") or {}          # expression -> last_failed
                all_th += [bool(v) for v in th.values()]
                mm = re.match(r"http_req_duration\{endpoint:([A-Za-z0-9_]+)\}", mname)
                if mm:
                    ep_th = {**th, **((metrics.get(f"http_req_failed{{endpoint:{mm.group(1)}}}") or {}).get("thresholds") or {})}
                    out[f"test:qa_generated/k6-workload.js::{mm.group(1)}"] = "error" if not ep_th else ("failed" if any(ep_th.values()) else "passed")
            # a chaos experiment's steady state = every threshold of the fault phase held
            out["steady_state"] = "passed" if all_th and not any(all_th) and checks_ok else "failed"
        elif name == "semgrep.json":
            sev = {str((r.get("extra") or {}).get("severity", "")).upper() for r in json.loads(raw).get("results", [])}
            fail_on = set((_security_policy().get("sast") or {}).get("fail_on") or ["ERROR"])
            out["security:semgrep::sast"] = "failed" if sev & fail_on else "passed"
        elif name == "gitleaks.json":
            try:
                leaks = json.loads(raw) or []
            except json.JSONDecodeError:
                leaks = None
            out["security:gitleaks::secrets_scanning"] = "error" if leaks is None else ("failed" if leaks else "passed")
        elif name == "trivy.json":
            fail_on = set((_security_policy().get("sca") or {}).get("fail_on") or ["CRITICAL", "HIGH"])
            sev = {str(v.get("Severity", "")).upper() for res in (json.loads(raw).get("Results") or []) for key in ("Vulnerabilities", "Misconfigurations", "Secrets")
                   for v in (res.get(key) or [])}
            out["security:trivy::sca"] = "failed" if sev & fail_on else "passed"
        elif name == "steps.json" and b'"case"' in raw[:400]:
            # manual / browser executors: judge each step's claim from its own evidence (verifier v2)
            from execution.manual.verify import entries_from_steps

            files = {}
            for other in evidence:
                with contextlib.suppress(Exception):
                    files[other.labels.get("file", "")] = read(other)
            out.update(entries_from_steps(raw, files))
        elif name == "probes.json":
            from plugins.probe_plugin import parse_probes

            for tid, st, _msg in parse_probes(raw):
                out[tid] = {"PASS": "passed", "FAIL": "failed"}.get(st, "error")
        elif name == "zap.json":
            from plugins.zap_plugin import parse_zap

            out["security:zap::dast"] = "failed" if parse_zap(raw)[1] else "passed"
        elif name == "steps.txt":
            # migration round trip: step exit codes written by the sandbox script itself
            steps = dict(line.split(" ", 1) for line in raw.decode(errors="replace").splitlines() if " " in line)
            up_ok, suite = steps.get("up") == "0", steps.get("suite")
            out["data_migration"] = "passed" if up_ok and suite in (None, "0") and steps.get("baseline") in (None, "0") else ("failed" if "up" in steps else "error")
            same = ck.get("checksum-a.json") == ck.get("checksum-b.json") if ck.get("checksum-a.json") is not None else True
            out["rollback"] = "passed" if steps.get("down") == "0" and steps.get("up_again") == "0" and same else ("failed" if steps.get("down") in ("0", "1") else "error")
        elif name == "safety-report.json":
            rep = json.loads(raw)
            out["recovery"] = "passed" if rep.get("recovery_verified") else "failed"
            if rep.get("status") != "COMPLETED":
                out["steady_state"] = "failed"   # an aborted experiment never has a passing steady state
        elif name == "schemathesis-junit.xml":
            text = raw.decode(errors="replace")
            fails = 0
            for m in re.finditer(r'<testcase [^>]*?name="([^"]*)"[^>]*?(?:/>|>(.*?)</testcase>)', text, re.DOTALL):
                failed = "<failure" in (m.group(2) or "") or "<error" in (m.group(2) or "")
                fails += failed
                op = m.group(1).replace("&quot;", '"').replace("&amp;", "&")
                out[f"contract:schemathesis::{op}"] = "failed" if failed else "passed"
            out["contract:schemathesis::session"] = "failed" if fails else ("passed" if "<testcase" in text else "error")
        elif re.fullmatch(r"promptfoo-\d+\.json", name or ""):
            from plugins.promptfoo_plugin.plugin import parse_results

            for row in parse_results(raw):
                out[f"ai:promptfoo::{row['description']}"] = {"PASS": "passed", "FAIL": "failed"}.get(row["status"], "error")
        elif name == "junit.xml":
            text = raw.decode(errors="replace")
            for m in re.finditer(r'<testcase [^>]*classname="([^"]*)"[^>]*name="([^"]*)"[^>]*?(/>|>(.*?)</testcase>)', text, re.DOTALL):
                body = m.group(4) or ""
                status = "failed" if "<failure" in body else ("error" if "<error" in body else ("skipped" if "<skipped" in body else "passed"))
                out.setdefault("junit:" + m.group(1) + "::" + m.group(2), status)
    return out


PASSING = {"passed", "PASS", "xpassed"}


def _security_policy() -> dict:
    from plugins._sdk.security import load_security_policy

    return load_security_policy()


def verify(result: ExecutionResult, evidence: list[Evidence], read: Any, test_source: str | None) -> VerifierVerdict:
    checks: list[str] = []
    entries = _report_entries(evidence, read)
    verdict = "VERIFIED"
    tid = result.test_id.removesuffix(" @service")      # the same test at service level is reported under its plain id
    key_candidates = [tid, tid.split("::", 1)[-1], tid.split("::")[-1]]
    reported = next((entries[k] for k in key_candidates if k in entries), None)
    if reported is None and tid.startswith("test:"):
        # pytest names tests relative to the folder it ran from (a project in a subfolder: `tests/x.py::t` for `backend/tests/x.py::t`)
        rid = tid[len("test:"):]
        reported = next((v for k, v in entries.items() if k.startswith("test:") and rid.endswith("/" + k[len("test:"):])), None)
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
