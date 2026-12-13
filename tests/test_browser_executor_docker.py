"""Browser executor in the sandbox: Playwright drives a fake product through the egress proxy, secrets arrive as job environment, the
broker refuses a step that would leave the environment, and verifier v2 judges each step from its saved page. Skipped without Docker."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from execution.manual import BrowserAction, ManualCase, ManualStep
from execution.manual.browser import PW_IMAGE, BrowserExecutor
from intelligence.service import IntelligenceService
from plugins._sdk.images import docker_available, image_exists
from qa_core.kernel import build_kernel
from qa_core.schemas import EnvClass, Environment, StepStatus

pytestmark = pytest.mark.skipif(not docker_available() or not image_exists(PW_IMAGE), reason="docker or the Playwright image not available")
ROOT = Path(__file__).resolve().parents[1]
APP = r'''
from http.server import BaseHTTPRequestHandler, HTTPServer
PAGES = {"/": b"<html><h1>Acme invoices</h1><input id='email'><input id='password' type='password'><a href='/invoices'>Invoices</a></html>",
         "/invoices": b"<html><table><tr><td>INV-0042</td><td>acme</td></tr></table></html>"}
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], b"<html>not found</html>")
        self.send_response(200 if self.path.split("?")[0] in PAGES else 404); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
HTTPServer(("0.0.0.0", 8080), H).serve_forever()
'''


def test_browser_agent_runs_through_broker_and_proxy(monkeypatch):
    net = f"qa-test-upstream-{uuid.uuid4().hex[:8]}"
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    names = []
    subprocess.run(["docker", "network", "create", net], check=True, capture_output=True)
    try:
        for alias in ("shop.acme.test", "other.acme.test"):
            name = f"{net}-{alias.split('.')[0]}"
            subprocess.run(["docker", "run", "-d", "--name", name, "--network", net, "--network-alias", alias, "python:3.12-slim", "python3", "-c", APP],
                           check=True, capture_output=True)
            names.append(name)
        root = base / "app"; root.mkdir(parents=True)
        (root / "README.md").write_text("x\n")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
        svc = IntelligenceService(base / "ws")
        svc.register("shop", root)
        monkeypatch.setenv("QA_EGRESS_NETWORK", net)
        kernel = build_kernel(svc.workspace / "kernel")
        kernel.ctx.environments.register(Environment(id="shop-test", env_class=EnvClass.TEST, base_url="http://shop.acme.test:8080",
                                                     allowed_hosts=["shop.acme.test"]))
        case = ManualCase(id="TC-WEB-1", title="Invoices reachable after sign-in", capability_id="functional", steps=[
            ManualStep(action="Open the app and enter the password", expected="Acme invoices", check={"type": "text", "value": "Acme invoices"},
                       browser=[BrowserAction(kind="goto", target="/"), BrowserAction(kind="fill", target="#password", value="{{secret:QA_PASSWORD}}")]),
            ManualStep(action="Open invoices", expected="INV-0042", check={"type": "text", "value": "INV-0042"},
                       browser=[BrowserAction(kind="goto", target="/invoices"), BrowserAction(kind="expect_text", value="INV-0042")]),
            ManualStep(action="(injected) visit a partner page", expected="-", browser=[BrowserAction(kind="goto", target="http://other.acme.test:8080/")]),
        ])
        rep = BrowserExecutor(svc, kernel).run("shop", case, "shop-test", secrets={"QA_PASSWORD": "pw-test-only"}, progress=print)
        res = {r.test_id: r for r in rep.results}
        assert "manual:TC-WEB-1::step-1" in res, [(r.test_id, r.message[:800]) for r in rep.results]
        assert res["manual:TC-WEB-1::step-1"].status == StepStatus.PASS and res["manual:TC-WEB-1::step-1"].verifier_verdict == "VERIFIED", res["manual:TC-WEB-1::step-1"].message
        assert res["manual:TC-WEB-1::step-2"].status == StepStatus.PASS and res["manual:TC-WEB-1::step-2"].verifier_verdict == "VERIFIED"
        assert res["manual:TC-WEB-1::step-3"].status == StepStatus.ERROR and "broker refused" in res["manual:TC-WEB-1::step-3"].message
        job_id = res["manual:TC-WEB-1::step-1"].job_id
        evs = {e.labels.get("file"): e for e in kernel.ctx.evidence.for_job(job_id)}
        assert {"step-1.png", "step-1.html", "steps.json", "egress.log"} <= set(evs)
        egress = kernel.ctx.evidence.read(evs["egress.log"]).decode()
        assert "shop.acme.test" in egress and "other.acme.test" not in egress
        assert b"pw-test-only" not in kernel.ctx.evidence.read(evs["steps.json"]), "secrets never land in evidence"
        actions = json.loads(kernel.ctx.evidence.read(evs["steps.json"]))
        assert actions["executor"] == "browser:scripted"
        assert os.environ.get("QA_EGRESS_NETWORK") == net
    finally:
        for n in names:
            subprocess.run(["docker", "rm", "-f", n], check=False, capture_output=True)
        subprocess.run(["docker", "network", "rm", net], check=False, capture_output=True)
        shutil.rmtree(base, ignore_errors=True)
