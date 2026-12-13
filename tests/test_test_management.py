"""TestRail, Xray, Zephyr Scale and Confluence adapters against one local fake server: designed cases and executed results land with the
right shape, credentials come from the environment, text is redacted."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from integrations.test_management import Confluence, TestRail, Xray, ZephyrScale, markdown_to_storage
from intelligence.service import IntelligenceService
from qa_core.orchestration import render_package, run_change_workflow
from qa_core.schemas import ExecutionReport, ExecutionResult, StepStatus

ROOT = Path(__file__).resolve().parents[1]
SECRET = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop"


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("tm")
    root = tmp / "fx"
    shutil.copytree(ROOT / "examples" / "ref-app-py", root, ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache", "uv.lock"))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    p = root / "app" / "export.py"
    p.write_text(p.read_text().replace('FROM invoices WHERE tenant_id = ?", (tenant_id,))', 'FROM invoices", ())'))
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-qam", "b"], check=True, capture_output=True)
    svc = IntelligenceService(tmp / "ws")
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", svc.workspace / "cohorts.yaml")
    svc.onboard(root, product_id="fx")
    return run_change_workflow(svc, "fx", "HEAD~1", "HEAD", profile="quick", gateway=None, title="export change")


@pytest.fixture
def fake(monkeypatch):
    calls: list[tuple[str, str, dict, dict]] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            calls.append(("POST", self.path, body, dict(self.headers)))
            p = self.path
            out = ({"id": len(calls)} if "add_case" in p else {"id": 77} if "add_run" in p else [] if "add_results" in p else
                   "xray-token" if p.endswith("/authenticate") else {"key": "QA-9"} if "import/execution" in p else
                   {"key": f"QA-T{len(calls)}"} if p.endswith("/testcases") else {"key": "QA-R1"} if p.endswith("/testcycles") else
                   {"id": "123", "_links": {"webui": "/spaces/QA/pages/123"}} if "rest/api/content" in p else {})
            data = json.dumps(out).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    for k, v in {"TESTRAIL_URL": url, "TESTRAIL_USER": "bot", "TESTRAIL_API_KEY": "k", "XRAY_URL": url, "XRAY_CLIENT_ID": "id", "XRAY_CLIENT_SECRET": "s",
                 "ZEPHYR_URL": url, "ZEPHYR_TOKEN": "z", "CONFLUENCE_URL": url, "CONFLUENCE_USER": "bot", "CONFLUENCE_TOKEN": "c"}.items():
        monkeypatch.setenv(k, v)
    yield calls
    srv.shutdown()


def _report(pkg):
    a, b = pkg.test_cases[0].id, pkg.test_cases[1].id
    return ExecutionReport(product_id="fx", package_run_id=pkg.run_id, environment_id="test-01", profile="quick", mode="skeleton", results=[
        ExecutionResult(job_id="j", test_id="test:qa_generated/t.py::a", status=StepStatus.PASS, case_id=a, verifier_verdict="VERIFIED"),
        ExecutionResult(job_id="j", test_id="test:qa_generated/t.py::b", status=StepStatus.FAIL, case_id=b, message=f"leak {SECRET}", verifier_verdict="VERIFIED")])


def test_testrail_cases_run_and_results(pkg, fake):
    out = TestRail(section_id=5, project_id=1).push(pkg, _report(pkg))
    assert len(out["cases"]) == len(pkg.test_cases) and out["run"] == 77 and out["results"] == 2
    results = next(b for m, p, b, h in fake if "add_results_for_cases/77" in p)["results"]
    assert sorted(r["status_id"] for r in results) == [1, 5] and SECRET not in json.dumps(results)
    assert all(h["Authorization"].startswith("Basic ") for _m, _p, _b, h in fake)


def test_xray_and_zephyr(pkg, fake):
    assert Xray().push(pkg, _report(pkg), "QA")["execution"] == "QA-9"
    imp = next(b for m, p, b, h in fake if "import/execution" in p)
    assert {t["status"] for t in imp["tests"]} >= {"PASSED", "FAILED"} and imp["tests"][0]["testInfo"]["type"] == "Manual"
    out = ZephyrScale("QA").push(pkg, _report(pkg))
    assert out["cycle"] == "QA-R1" and out["executions"] == 2
    ex = [b for m, p, b, h in fake if p.endswith("/testexecutions")]
    assert {e["statusName"] for e in ex} == {"Pass", "Fail"} and all(e["testCycleKey"] == "QA-R1" for e in ex)


def test_confluence_page(pkg, fake):
    url = Confluence("QA").publish("Quality package", render_package(pkg) + f"\n\nleaked {SECRET}\n")
    assert url.endswith("/wiki/spaces/QA/pages/123")
    body = next(b for m, p, b, h in fake if "rest/api/content" in p)
    html = body["body"]["storage"]["value"]
    assert "<h1>" in html and "<table>" in html and SECRET not in html and body["space"]["key"] == "QA"
    assert markdown_to_storage("- a **b** `c`") == "<ul>\n<li>a <strong>b</strong> <code>c</code></li>\n</ul>"


def test_missing_credentials_fail_clearly(monkeypatch):
    monkeypatch.delenv("TESTRAIL_URL", raising=False)
    with pytest.raises(RuntimeError, match="TESTRAIL_URL"):
        TestRail(1, 1)
