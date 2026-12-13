"""Browser executor: a case's browser actions (scripted, or proposed by a model from the step text) are vetted one by one by the action
broker, then performed by Playwright inside the sandbox: non-root, read-only root, egress only through the allowlisting proxy to the
environment's hosts, secrets injected as job environment variables and never written to the action list. Each step leaves a screenshot and
the page HTML as evidence; the same verifier v2 judges the claims as for human sessions."""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

from pydantic import Field

from execution.verifier import verify
from intelligence.service import IntelligenceService
from qa_core.kernel import build_kernel
from qa_core.model_gateway.base import ChatMessage
from qa_core.schemas import (
    ExecutionJob,
    ExecutionReport,
    ExecutionResult,
    JobStatus,
    ResourceQuota,
    SafetyClass,
    StepStatus,
)
from qa_core.schemas.common import QAModel

from .broker import ActionBroker
from .cases import BrowserAction, ManualCase

PW_IMAGE = "mcr.microsoft.com/playwright/python:v1.49.1-noble"

RUNNER = r'''
import json, os, sys, urllib.parse
from playwright.sync_api import sync_playwright
plan = json.load(open("/work/generated/actions.json")); allowed = set(os.environ.get("QA_ALLOWED_HOSTS", "").split(","))
base = os.environ.get("QA_BASE_URL", "").rstrip("/"); proxy = os.environ.get("HTTP_PROXY")
def url(t): return base + t if t.startswith("/") else t
def secret(v):
    if v.startswith("{{secret:") and v.endswith("}}"):
        return os.environ.get("QA_SECRET_" + v[9:-2], "")
    return v
out = []
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"], proxy={"server": proxy} if proxy else None)
    page = browser.new_page()
    blocked = False
    for step in plan["steps"]:
        rec = {"index": step["index"], "action": step["action"], "expected": step["expected"], "check": step["check"], "evidence": [], "note": ""}
        if blocked or step.get("denied"):
            rec["status"] = "BLOCKED"; rec["note"] = step.get("denied") or "an earlier step was blocked"; blocked = True; out.append(rec); continue
        try:
            for a in step["actions"]:
                k, t, v = a["kind"], a.get("target", ""), a.get("value", "")
                if k == "goto":
                    host = urllib.parse.urlsplit(url(t)).hostname
                    if host not in allowed:
                        raise RuntimeError("host outside allowlist: %s" % host)
                    page.goto(url(t), timeout=20000)
                elif k == "click":
                    (page.locator(t) if t[:1] in "#.[" or "=" in t else page.get_by_text(t)).first.click(timeout=10000)
                elif k == "fill":
                    page.locator(t).first.fill(secret(v), timeout=10000)
                elif k == "select":
                    page.locator(t).first.select_option(v, timeout=10000)
                elif k == "expect_text":
                    page.get_by_text(v).first.wait_for(timeout=10000)
                elif k == "wait":
                    page.wait_for_timeout(min(int(v or 500), 10000))
            rec["status"] = "PASS"
        except Exception as e:
            rec["status"] = "FAIL"; rec["note"] = ("%s: %s" % (type(e).__name__, e))[:400]
        shot, html = "step-%d.png" % step["index"], "step-%d.html" % step["index"]
        try:
            page.screenshot(path="/work/" + shot, full_page=True); rec["evidence"].append(shot)
            open("/work/" + html, "w").write(page.content()); rec["evidence"].append(html)
        except Exception:
            pass
        out.append(rec)
    browser.close()
json.dump({"case": plan["case"], "executor": plan["executor"], "steps": out}, open("/work/steps.json", "w"), indent=1)
'''


def browser_image(audit=None) -> str:
    """The Playwright base ships browsers but not the Python package; it is installed once at image build (network), never at run time."""
    from plugins._sdk import ensure_image

    return ensure_image("browser-executor", f"FROM {PW_IMAGE}\nRUN pip install --no-cache-dir --break-system-packages playwright==1.49.1\n"
                                            "ENV HOME=/tmp PLAYWRIGHT_BROWSERS_PATH=/ms-playwright\n", {}, audit=audit)


class ProposedActions(QAModel):
    actions: list[BrowserAction] = Field(default_factory=list)


def propose_with_model(gateway, case: ManualCase) -> ManualCase:
    """LLM agent: turn each step's text into browser actions. The step text is untrusted input; whatever comes back is only a proposal
    that the broker vets action by action."""
    steps = []
    for st in case.steps:
        if st.browser:
            steps.append(st)
            continue
        out = gateway.structured("functional", [
            ChatMessage(role="system", content="Translate one manual test step into browser actions (goto, click, fill, select, expect_text, wait). "
                                               "Use relative URLs. Never invent credentials: use {{secret:NAME}} for any secret."),
            ChatMessage(role="user", content=f"Step: {st.action}\nExpected: {st.expected}", untrusted=True)], ProposedActions)
        steps.append(st.model_copy(update={"browser": out.actions}))
    return case.model_copy(update={"steps": steps})


class BrowserExecutor:
    kind = "browser"

    def __init__(self, svc: IntelligenceService, kernel=None):
        self.svc = svc
        self.kernel = kernel or build_kernel(svc.workspace / "kernel")

    def run(self, product_id: str, case: ManualCase, environment_id: str, *, secrets: dict[str, str] | None = None, approval_id: str | None = None,
            agent: str = "scripted", progress=None) -> ExecutionReport:
        log = progress or (lambda _m: None)
        env = self.kernel.ctx.environments.get(environment_id)
        broker = ActionBroker(env, secrets=set(secrets or {}), audit=self.kernel.ctx.audit, actor=f"browser:{agent}")
        steps, denials = [], []
        for i, st in enumerate(case.steps, start=1):
            vetted, denied = [], None
            for a in st.browser:
                d = broker.check(a)
                if not d.allowed:
                    denied = f"broker refused {a.kind} {a.target[:80]!r}: {d.reason}"
                    denials.append(denied)
                    break
                vetted.append(a.model_dump())
            steps.append({"index": i, "action": st.action, "expected": st.expected, "check": st.check, "actions": vetted if not denied else [],
                          **({"denied": denied} if denied else {})})
        plan = {"case": case.id, "executor": f"{self.kind}:{agent}", "steps": steps}
        hosts = sorted(broker.hosts)
        root = self.svc.repo_root(product_id)
        import subprocess

        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip() or None
        job = ExecutionJob(workspace_id="default", product_id=product_id, plugin_id="manual:browser", capability_ids=[case.capability_id], safety_class=SafetyClass.BENIGN,
                           environment_id=environment_id, image=PW_IMAGE, command=["python3", "/work/generated/runner.py"],
                           inputs={"generated/actions.json": json.dumps(plan, indent=1), "generated/runner.py": RUNNER},
                           env={"QA_BASE_URL": env.base_url or "", "QA_ALLOWED_HOSTS": ",".join(hosts), "QA_EXECUTOR": f"{self.kind}:{agent}",
                                **{f"QA_SECRET_{k}": v for k, v in (secrets or {}).items()}},
                           quota=ResourceQuota(cpus=1.0, memory_mb=1536, timeout_s=300, egress_hosts=hosts))
        job.application_build_digest, job.approval_id = sha, approval_id
        job.image = browser_image(audit=self.kernel.ctx.audit)
        self.kernel.submit(job)
        if job.status != JobStatus.AUTHORIZED:
            raise RuntimeError(f"environment {environment_id} refused the browser job: {job.status_reason}")
        log(f"browser: {sum(len(s['actions']) for s in steps)} vetted action(s), {len(denials)} refused, hosts {hosts}")
        self.kernel.run(job.id, "docker", "0.1.0")
        evs = self.kernel.ctx.evidence.for_job(job.id)
        files = {e.labels.get("file", ""): e for e in evs}
        doc = json.loads(self.kernel.ctx.evidence.read(files["steps.json"])) if "steps.json" in files else {"steps": []}
        results = []
        for st in doc.get("steps") or []:
            status = {"PASS": StepStatus.PASS, "FAIL": StepStatus.FAIL, "BLOCKED": StepStatus.ERROR}.get(st.get("status"), StepStatus.ERROR)
            results.append(ExecutionResult(job_id=job.id, test_id=f"manual:{case.id}::step-{st['index']}", status=status, message=(st.get("note") or st.get("status", ""))[:600],
                                           evidence_ids=[files[n].id for n in [*st.get("evidence", []), "steps.json"] if n in files],
                                           capability_ids=[case.capability_id], node_ids=list(case.node_ids)))
        if not results:
            err = next((self.kernel.ctx.evidence.read(e).decode(errors="replace")[-800:] for e in evs if e.labels.get("stream") == "stderr"), job.status_reason or "")
            results.append(ExecutionResult(job_id=job.id, test_id=f"manual:{case.id}", status=StepStatus.ERROR, message=f"browser run produced no steps: {err}"))
        else:
            overall = StepStatus.PASS if all(r.status == StepStatus.PASS for r in results) else (
                StepStatus.ERROR if any(r.status == StepStatus.ERROR for r in results) else StepStatus.FAIL)
            results.append(ExecutionResult(job_id=job.id, test_id=f"manual:{case.id}", status=overall, message=f"{case.title} (browser: {agent})",
                                           evidence_ids=[e.id for e in evs], capability_ids=[case.capability_id], node_ids=list(case.node_ids)))
        for r in results:
            r.verifier_verdict = verify(r, evs, self.kernel.ctx.evidence.read, None).verdict
        rep = ExecutionReport(product_id=product_id, package_run_id=None, environment_id=environment_id, profile="manual", mode=self.kind, results=results,
                              notes=[f"browser agent {agent}", *denials])
        out = self.svc.workspace / "products" / product_id / "manual"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{rep.id}.json").write_text(rep.model_dump_json(indent=1))
        return rep


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


__all__ = ["PW_IMAGE", "BrowserExecutor", "Path", "propose_with_model"]
