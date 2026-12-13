"""Test management and documentation integrations: designed test cases and executed results go to the tools teams already use.
Every adapter takes credentials from the environment only, sends redacted text, and returns the remote references it created.

| Tool | Cases | Results |
|---|---|---|
| TestRail | add_case per designed case (separated steps) | a run with those cases + add_results_for_cases |
| Xray (Jira Cloud) | test definitions inline in the execution import | /import/execution with PASSED / FAILED / TODO |
| Zephyr Scale (Cloud) | testcases + test steps | a test cycle + testexecutions |
| Confluence | the quality package as a page (storage format) | - |
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import urllib.request
from typing import Any, ClassVar

from qa_core.schemas import ExecutionReport, StepStatus
from qa_core.schemas.planning import QualityPackage
from qa_core.security.redact import redact


def _http(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None, timeout: int = 30) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _env(*names: str) -> list[str]:
    vals = [os.environ.get(n, "") for n in names]
    missing = [n for n, v in zip(names, vals, strict=True) if not v]
    if missing:
        raise RuntimeError(f"missing environment variable(s): {', '.join(missing)}")
    return vals


def _cases(pkg: QualityPackage, limit: int = 500) -> list[dict]:
    out = []
    for c in pkg.test_cases[:limit]:
        exp = list(c.expected or [])
        out.append({"id": c.id, "title": redact(c.title)[:250], "capability": c.capability_id,
                    "steps": [{"action": redact(s)[:1000], "expected": redact(exp[i])[:1000] if i < len(exp) else ""} for i, s in enumerate(c.steps or [])]})
    return out


def _case_outcomes(rep: ExecutionReport) -> dict[str, tuple[str, str]]:
    """case id -> (PASS | FAIL | BLOCKED, comment) from the results that execute it (any failure wins)."""
    out: dict[str, tuple[str, str]] = {}
    for r in rep.results:
        if not r.case_id:
            continue
        st = {StepStatus.PASS: "PASS", StepStatus.FAIL: "FAIL"}.get(r.status, "BLOCKED")
        note = f"{r.test_id}: {r.status.value} ({r.verifier_verdict or 'unverified'}) {redact(r.message)[:300]}"
        prev = out.get(r.case_id)
        if prev is None or prev[0] == "PASS" or (prev[0] == "BLOCKED" and st == "FAIL"):
            out[r.case_id] = (st if prev is None or st != "PASS" else prev[0], ((prev[1] + "\n") if prev else "") + note)
    return out


class TestRail:
    __test__ = False  # not a pytest class
    name = "testrail"
    STATUS: ClassVar[dict[str, Any]] = {"PASS": 1, "BLOCKED": 2, "FAIL": 5}

    def __init__(self, section_id: int, project_id: int):
        self.url, user, key = _env("TESTRAIL_URL", "TESTRAIL_USER", "TESTRAIL_API_KEY")
        self.url = self.url.rstrip("/")
        self.auth = {"Authorization": "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()}
        self.section_id, self.project_id = section_id, project_id

    def _api(self, method: str, path: str, body: Any = None) -> Any:
        return _http(method, f"{self.url}/index.php?/api/v2/{path}", body, self.auth)

    def push(self, pkg: QualityPackage, rep: ExecutionReport | None = None) -> dict:
        ids: dict[str, int] = {}
        for c in _cases(pkg):
            made = self._api("POST", f"add_case/{self.section_id}", {"title": c["title"], "refs": c["id"],
                                                                     "custom_steps_separated": [{"content": s["action"], "expected": s["expected"]} for s in c["steps"]]})
            ids[c["id"]] = made["id"]
        out: dict[str, Any] = {"cases": ids}
        if rep is not None and ids:
            run = self._api("POST", f"add_run/{self.project_id}", {"name": f"qa-agents {rep.id}", "include_all": False, "case_ids": list(ids.values())})
            res = [{"case_id": ids[cid], "status_id": self.STATUS[st], "comment": note} for cid, (st, note) in _case_outcomes(rep).items() if cid in ids]
            if res:
                self._api("POST", f"add_results_for_cases/{run['id']}", {"results": res})
            out.update(run=run["id"], results=len(res))
        return out


class Xray:
    name = "xray"
    STATUS: ClassVar[dict[str, Any]] = {"PASS": "PASSED", "FAIL": "FAILED", "BLOCKED": "TODO"}

    def __init__(self, base_url: str = "https://xray.cloud.getxray.app"):
        self.base = os.environ.get("XRAY_URL", base_url).rstrip("/")
        cid, secret = _env("XRAY_CLIENT_ID", "XRAY_CLIENT_SECRET")
        self.token = _http("POST", f"{self.base}/api/v2/authenticate", {"client_id": cid, "client_secret": secret})

    def push(self, pkg: QualityPackage, rep: ExecutionReport, project_key: str) -> dict:
        outcomes = _case_outcomes(rep)
        tests = [{"testInfo": {"summary": c["title"], "type": "Manual", "projectKey": project_key, "labels": ["qa-agents", c["capability"]],
                               "steps": [{"action": s["action"], "result": s["expected"]} for s in c["steps"]]},
                  "status": self.STATUS[outcomes.get(c["id"], ("BLOCKED", ""))[0]], "comment": outcomes.get(c["id"], ("", "not executed"))[1][:2000]}
                 for c in _cases(pkg)]
        body = {"info": {"summary": f"qa-agents execution {rep.id}", "description": f"package {pkg.run_id}", "project": project_key,
                         "testEnvironments": [rep.environment_id]}, "tests": tests}
        res = _http("POST", f"{self.base}/api/v2/import/execution", body, {"Authorization": f"Bearer {self.token}"})
        return {"execution": (res or {}).get("key"), "tests": len(tests)}


class ZephyrScale:
    name = "zephyr"
    STATUS: ClassVar[dict[str, Any]] = {"PASS": "Pass", "FAIL": "Fail", "BLOCKED": "Blocked"}

    def __init__(self, project_key: str, base_url: str = "https://api.zephyrscale.smartbear.com/v2"):
        (token,) = _env("ZEPHYR_TOKEN")
        self.base = os.environ.get("ZEPHYR_URL", base_url).rstrip("/")
        self.h = {"Authorization": f"Bearer {token}"}
        self.project = project_key

    def push(self, pkg: QualityPackage, rep: ExecutionReport | None = None) -> dict:
        keys: dict[str, str] = {}
        for c in _cases(pkg):
            made = _http("POST", f"{self.base}/testcases", {"projectKey": self.project, "name": c["title"], "objective": f"{c['capability']} ({c['id']})",
                                                            "labels": ["qa-agents"]}, self.h)
            keys[c["id"]] = made["key"]
            if c["steps"]:
                _http("POST", f"{self.base}/testcases/{made['key']}/teststeps",
                      {"mode": "OVERWRITE", "items": [{"inline": {"description": s["action"], "expectedResult": s["expected"]}} for s in c["steps"]]}, self.h)
        out: dict[str, Any] = {"cases": keys}
        if rep is not None and keys:
            cycle = _http("POST", f"{self.base}/testcycles", {"projectKey": self.project, "name": f"qa-agents {rep.id}"}, self.h)
            n = 0
            for cid, (st, note) in _case_outcomes(rep).items():
                if cid in keys:
                    _http("POST", f"{self.base}/testexecutions", {"projectKey": self.project, "testCaseKey": keys[cid], "testCycleKey": cycle["key"],
                                                                 "statusName": self.STATUS[st], "comment": note[:2000]}, self.h)
                    n += 1
            out.update(cycle=cycle["key"], executions=n)
        return out


def markdown_to_storage(md: str) -> str:
    """Enough Markdown for quality packages (headings, lists, tables, code, bold, inline code) in Confluence storage format."""
    out, in_code, table, lst = [], False, [], False

    def inline(t: str) -> str:
        t = html.escape(t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", t)

    def flush_table() -> None:
        if table:
            rows = [r for r in table if not re.match(r"^\|\s*-", r)]
            cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
            body = "".join("<tr>" + "".join(f"<{'th' if i == 0 else 'td'}>{inline(c)}</{'th' if i == 0 else 'td'}>" for c in row) + "</tr>" for i, row in enumerate(cells))
            out.append(f"<table><tbody>{body}</tbody></table>")
            table.clear()

    for line in md.splitlines():
        if line.startswith("```"):
            flush_table()
            out.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        if line.startswith("|"):
            table.append(line)
            continue
        flush_table()
        if lst and not line.startswith("- "):
            out.append("</ul>")
            lst = False
        if m := re.match(r"^(#{1,6})\s+(.*)", line):
            out.append(f"<h{len(m.group(1))}>{inline(m.group(2))}</h{len(m.group(1))}>")
        elif line.startswith("- "):
            if not lst:
                out.append("<ul>")
                lst = True
            out.append(f"<li>{inline(line[2:])}</li>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    flush_table()
    if lst:
        out.append("</ul>")
    return "\n".join(out)


class Confluence:
    name = "confluence"

    def __init__(self, space: str, parent_id: str | None = None):
        url, user, token = _env("CONFLUENCE_URL", "CONFLUENCE_USER", "CONFLUENCE_TOKEN")
        self.url, self.space, self.parent = url.rstrip("/"), space, parent_id
        self.auth = {"Authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()}

    def publish(self, title: str, markdown: str) -> str:
        body = {"type": "page", "title": title[:250], "space": {"key": self.space},
                "body": {"storage": {"value": markdown_to_storage(redact(markdown)), "representation": "storage"}}}
        if self.parent:
            body["ancestors"] = [{"id": self.parent}]
        res = _http("POST", f"{self.url}/wiki/rest/api/content", body, self.auth)
        return f"{self.url}/wiki{(res.get('_links') or {}).get('webui', '/pages/' + str(res.get('id')))}"
