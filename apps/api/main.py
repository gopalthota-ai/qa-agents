"""REST API (plan §14 Phase 6). One process serves the API under /api/v1, the QA web UI under /agents/qa/ and, when the portal is
enabled, the aiagentgalaxy portal shell at /. Every request is authenticated with a workspace token and confined to that workspace.

Configuration (environment):
  QA_API_ROOT                 server data root (workspaces, tokens); default ./.qa-server
  QA_API_ALLOW_LOCAL_PATHS    1 to allow onboarding repositories by local path (self-hosted); hosted deployments clone by URL only
  QA_API_GIT_HOSTS            hosts allowed for `repo_url` onboarding; default github.com,gitlab.com,bitbucket.org
  QA_API_MAX_JOBS             concurrent background jobs; default 2
  QA_PORTAL                   1 to serve the portal shell at /
  QA_API_EXECUTION            enabled | disabled (default enabled; hosted multi-tenant deployments set disabled unless the sandbox host runs an
                              isolating runtime such as gVisor: executing other people's repositories needs more than a shared Docker socket)
  QA_UI_DIST                  built web UI directory; default <repo>/web/dist
  QA_API_NO_AUTH              1 to skip the token check for requests from this machine (set by `qa serve --no-auth`; local use only)
  QA_API_NO_AUTH_WORKSPACE    workspace used when no token is sent in no-auth mode; default `default`"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from intelligence.service import IntelligenceService, ProductRegistryError
from qa_core.paths import DATA

from .auth import Principal, TokenStore, workspace_dir
from .jobs import JobManager

REPO = DATA
ROOT = Path(os.environ.get("QA_API_ROOT", ".qa-server")).resolve()
UI_DIST = Path(os.environ.get("QA_UI_DIST", REPO / "web" / "dist"))
PORTAL_DIR = REPO / "portal"
GIT_HOSTS = {h.strip() for h in os.environ.get("QA_API_GIT_HOSTS", "github.com,gitlab.com,bitbucket.org").split(",") if h.strip()}
PRODUCT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

app = FastAPI(title="qa-agents", version="0.7.0", description="Evidence-based quality engineering: plan, execute, verify and decide releases.",
              docs_url="/api/docs", openapi_url="/api/openapi.json")
tokens = TokenStore(ROOT)
jobs = JobManager(int(os.environ.get("QA_API_MAX_JOBS", "2")))


# -- auth and workspace scoping ------------------------------------------------------------------------
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def no_auth() -> bool:
    """Local no-auth mode: on only when `qa serve --no-auth` set it, and never together with the portal."""
    return os.environ.get("QA_API_NO_AUTH") == "1" and os.environ.get("QA_PORTAL") != "1"


def principal(request: Request, authorization: Annotated[str | None, Header()] = None) -> Principal:
    token = authorization.split(" ", 1)[1].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    if not token and no_auth():
        if not request.client or request.client.host not in LOOPBACK:
            raise HTTPException(401, "no-auth mode accepts requests from this machine only")
        return Principal(os.environ.get("QA_API_NO_AUTH_WORKSPACE", "default"), "local", "admin")
    if not token:
        raise HTTPException(401, "missing bearer token")
    p = tokens.resolve(token)
    if p is None:
        raise HTTPException(401, "invalid token")
    return p


def writer(p: Annotated[Principal, Depends(principal)]) -> Principal:
    if p.role == "viewer":
        raise HTTPException(403, "viewer tokens are read-only")
    return p


def executor(p: Annotated[Principal, Depends(writer)]) -> Principal:
    if os.environ.get("QA_API_EXECUTION", "enabled") != "enabled":
        raise HTTPException(403, "execution is disabled on this server (planning, release assessment and evidence review remain available)")
    return p


def ws(p: Principal) -> Path:
    d = workspace_dir(ROOT, p.workspace)
    d.mkdir(parents=True, exist_ok=True)
    cohorts = REPO / "examples" / "cohorts" / "cohorts.example.yaml"
    if not (d / "cohorts.yaml").exists() and cohorts.exists():
        shutil.copy(cohorts, d / "cohorts.yaml")
    return d


def svc_for(p: Principal) -> IntelligenceService:
    return IntelligenceService(ws(p))


def _stage(svc: IntelligenceService, product_id: str) -> dict:
    """Where the product is in its quality journey, for the web UI: requirements -> code -> changes -> tests -> release.
    Each step says whether it is done, what it found, and whether it is available yet (and why not)."""
    base = svc.workspace / "products" / product_id
    pkgs = []
    for f in sorted((base / "packages").glob("run_*.json"), key=lambda x: x.stat().st_mtime):
        if f.name.endswith("-test-strategy.json"):
            continue
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        pkgs.append({"run_id": d.get("run_id"), "workflow": d.get("workflow"), "title": (d.get("changeset") or {}).get("title"),
                     "has_strategy": bool(d.get("prd_strategy")), "risk": (d.get("risk") or {}).get("level")})
    feats = [x for x in pkgs if x["workflow"] == "feature"]
    changes = [x for x in pkgs if x["workflow"] != "feature"]
    execs = []
    for f in sorted((base / "executions").glob("exec_*.json"), key=lambda x: x.stat().st_mtime):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        m = d.get("results") or []
        execs.append({"id": d.get("id"), "package": d.get("package_run_id"), "decision": (d.get("release") or {}).get("decision"),
                      "passed": sum(1 for r in m if r.get("status") == "PASS"), "total": len(m)})
    releases = sorted((base / "releases").glob("*.json")) if (base / "releases").is_dir() else []
    no_code = svc.is_requirements_only(product_id)
    prof = svc.profile(product_id)
    return {
        "requirements_only": no_code,
        "requirements": {"done": bool(feats), "count": len(feats), "latest": feats[-1] if feats else None},
        "code": {"done": not no_code, "endpoints": prof.endpoints if prof and not no_code else 0, "tests": prof.tests if prof and not no_code else 0},
        "changes": {"done": bool(changes), "count": len(changes), "latest": changes[-1] if changes else None,
                    "blocked": "attach the code first" if no_code else None},
        "testing": {"done": bool(execs), "count": len(execs), "latest": execs[-1] if execs else None,
                    "blocked": "attach the code first" if no_code else (None if pkgs else "analyse a PRD or a change first")},
        "release": {"done": bool(releases), "count": len(releases), "blocked": "run tests first" if not execs else None},
    }


def _product(svc: IntelligenceService, product_id: str) -> Path:
    try:
        return svc.repo_root(product_id)
    except ProductRegistryError as e:
        raise HTTPException(404, str(e)) from e


def _json_files(d: Path, pattern: str) -> list[dict]:
    out = []
    for f in sorted(d.glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True) if d.exists() else []:
        try:
            out.append(json.loads(f.read_text()))
        except ValueError:
            continue
    return out


@app.exception_handler(ValueError)
async def _value_error(_req, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


# -- meta ------------------------------------------------------------------------------------------------
@app.get("/api/v1/health")
def health() -> dict:
    return {"status": "ok", "ui": UI_DIST.exists(), "portal": os.environ.get("QA_PORTAL") == "1", "execution": os.environ.get("QA_API_EXECUTION", "enabled"),
            "auth": "none" if no_auth() else "token"}


@app.get("/api/v1/whoami")
def whoami(p: Annotated[Principal, Depends(principal)]) -> dict:
    return {"workspace": p.workspace, "name": p.name, "role": p.role}


@app.get("/api/v1/registry")
def registry(p: Annotated[Principal, Depends(principal)]) -> dict:
    from qa_core.registry import load_registry

    reg = load_registry()
    return {"version": reg.registry_version, "domains": sorted({c.domain for c in reg.capabilities}),
            "capabilities": [{"id": c.id, "name": c.name, "domain": c.domain, "priority": str(c.priority_default)} for c in reg.capabilities]}


@app.get("/api/v1/settings")
def settings(p: Annotated[Principal, Depends(principal)]) -> dict:
    import yaml

    from qa_core.kernel.bootstrap import DEFAULT_ENV_CONFIG
    from qa_core.model_gateway import load_config
    from qa_core.policy_engine import policy_packs

    cfg = load_config()
    envs = (yaml.safe_load(DEFAULT_ENV_CONFIG.read_text()) or {}).get("environments", [])
    return {"models": {str(r): {"provider": v.provider, "model": v.model} for r, v in cfg.roles.items()},
            "environments": [{k: e.get(k) for k in ("id", "env_class", "base_url", "allowed_safety_classes")} for e in envs], "policy_packs": policy_packs()}


# -- products --------------------------------------------------------------------------------------------
class OnboardIn(BaseModel):
    product_id: str
    repo_url: str | None = None
    path: str | None = None
    branch: str | None = None
    requirements_only: bool = False    # no code yet: start from PRDs, attach the repository later


@app.get("/api/v1/products")
def products(p: Annotated[Principal, Depends(principal)]) -> list[dict]:
    svc = svc_for(p)
    out = []
    for pid, rec in sorted(svc.products().items()):
        if "@" in pid:
            continue
        prof = svc.profile(pid)
        snap = svc.latest(pid)
        out.append({"id": pid, "requirements_only": bool(rec.get("requirements_only")), "branch": rec.get("branch"), "snapshot": snap.id if snap else None, "sha": snap.sha if snap else None,
                    "frameworks": prof.frameworks if prof else [], "endpoints": prof.endpoints if prof else None, "tenancy": prof.tenancy if prof else None})
    return out


@app.post("/api/v1/products", status_code=202)
def onboard(body: OnboardIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    if not PRODUCT_ID.match(body.product_id):
        raise HTTPException(400, "product_id: letters, digits, dot, dash, underscore")
    w = ws(p)
    if body.requirements_only:
        if body.repo_url or body.path:
            raise HTTPException(400, "a requirements-only product has no repository; leave repo_url and path empty")
        try:
            IntelligenceService(w).create_requirements_product(body.product_id)
        except ProductRegistryError as e:
            raise HTTPException(409, str(e)) from e
        return {"product_id": body.product_id, "requirements_only": True, "status": "succeeded"}
    if body.repo_url:
        u = urllib.parse.urlsplit(body.repo_url)
        if u.scheme != "https" or (u.hostname or "") not in GIT_HOSTS or u.username or u.password:
            raise HTTPException(400, f"repo_url must be https on an allowed host ({sorted(GIT_HOSTS)}) without credentials")
        dest = w / "repos" / body.product_id
    elif body.path:
        if os.environ.get("QA_API_ALLOW_LOCAL_PATHS") != "1":
            raise HTTPException(403, "onboarding by local path is disabled on this server; use repo_url")
        dest = Path(body.path).expanduser().resolve()
        if not (dest / ".git").exists():
            raise HTTPException(400, "path is not a git repository")
    else:
        raise HTTPException(400, "repo_url or path is required")

    def run(log):
        svc = IntelligenceService(w)
        if body.repo_url:
            if dest.exists():
                subprocess.run(["git", "-C", str(dest), "fetch", "--quiet", "origin"], check=True, capture_output=True, timeout=600)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                log(f"cloning {body.repo_url}")
                args = ["git", "clone", "--quiet", "--no-tags", *(["--branch", body.branch] if body.branch else []), body.repo_url, str(dest)]
                subprocess.run(args, check=True, capture_output=True, timeout=900, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        log("indexing")
        snap, prof = svc.onboard(dest, product_id=body.product_id, branch=body.branch, progress=lambda m: log(str(m)))
        return {"product_id": body.product_id, "snapshot": snap.id, "files": snap.stats.get("files"), "endpoints": prof.endpoints, "tiers": prof.tiers}

    return jobs.submit(w, "onboard", run, body.model_dump())


@app.post("/api/v1/products/{product_id}/attach", status_code=202)
def attach_repository(product_id: str, body: OnboardIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    """Give a requirements-only product its code (repo_url or local path, as for onboarding). Configuration and analyses are kept."""
    w = ws(p)
    svc = IntelligenceService(w)
    _product(svc, product_id)
    if body.repo_url:
        u = urllib.parse.urlsplit(body.repo_url)
        if u.scheme != "https" or (u.hostname or "") not in GIT_HOSTS or u.username or u.password:
            raise HTTPException(400, f"repo_url must be https on an allowed host ({sorted(GIT_HOSTS)}) without credentials")
        dest = w / "repos" / product_id
    elif body.path:
        if os.environ.get("QA_API_ALLOW_LOCAL_PATHS") != "1":
            raise HTTPException(403, "attaching by local path is disabled on this server; use repo_url")
        dest = Path(body.path).expanduser().resolve()
        if not (dest / ".git").exists():
            raise HTTPException(400, "path is not a git repository")
    else:
        raise HTTPException(400, "repo_url or path is required")

    def run(log):
        if body.repo_url and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            log(f"cloning {body.repo_url}")
            args = ["git", "clone", "--quiet", "--no-tags", *(["--branch", body.branch] if body.branch else []), body.repo_url, str(dest)]
            subprocess.run(args, check=True, capture_output=True, timeout=900, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        log("indexing")
        snap, prof = IntelligenceService(w).attach_repo(product_id, dest, body.branch, progress=lambda m: log(str(m)))
        return {"product_id": product_id, "snapshot": snap.id, "files": snap.stats.get("files"), "endpoints": prof.endpoints}

    return jobs.submit(w, "attach", run, {"product_id": product_id, **body.model_dump()})


@app.get("/api/v1/products/{product_id}")
def product(product_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)
    prof = svc.profile(product_id)
    return {"id": product_id, "requirements_only": svc.is_requirements_only(product_id), "profile": json.loads(prof.model_dump_json()) if prof else None,
            "config": svc.product_config(product_id), "stage": _stage(svc, product_id)}


@app.put("/api/v1/products/{product_id}/config/{key}")
def product_config(product_id: str, key: str, value: Any, p: Annotated[Principal, Depends(writer)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)
    if key not in {"service", "slos", "dependencies", "flags", "migrations", "security", "policy_packs", "tracker", "production", "regression",
                   "identities", "seed"}:
        raise HTTPException(400, f"unknown configuration key {key}")
    return svc.set_product_config(product_id, key, value)


@app.get("/api/v1/products/{product_id}/assessment")
def assessment(product_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    from intelligence.assessment import assess, render_markdown

    svc = svc_for(p)
    root = _product(svc, product_id)
    snap = svc.latest(product_id)
    if snap is None:
        raise HTTPException(409, "product not indexed yet")
    a = assess(svc.store, snap, root, svc.workspace)
    return {"assessment": json.loads(a.model_dump_json()), "markdown": render_markdown(a)}


class StrategyIn(BaseModel):
    use_llm: bool = True


@app.get("/api/v1/products/{product_id}/strategy")
def get_strategy(product_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    from qa_core.orchestration.product_strategy import load_strategy, render_strategy_markdown

    svc = svc_for(p)
    _product(svc, product_id)
    st = load_strategy(svc, product_id)
    if st is None:
        raise HTTPException(404, "no test strategy yet: generate one")
    latest = svc.latest(product_id)
    return {"strategy": json.loads(st.model_dump_json()), "markdown": render_strategy_markdown(st), "current": st.snapshot_id == latest.id}


@app.post("/api/v1/products/{product_id}/strategy", status_code=202)
def make_strategy(product_id: str, body: StrategyIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)

    def run(log):
        from qa_core.model_gateway import gateway_if_reachable
        from qa_core.orchestration.product_strategy import build_product_strategy, save_strategy

        gw = gateway_if_reachable(body.use_llm)
        log(f"building the test strategy · models: {'on' if gw else 'off (rules only)'}")
        st = build_product_strategy(svc, product_id, gateway=gw)
        save_strategy(svc, st)
        return {"product_id": product_id, "generated_by": st.generated_by, "must": sum(1 for a in st.areas if a.priority == "must"),
                "priorities": len(st.focus)}

    return jobs.submit(svc.workspace, "strategy", run, body.model_dump())


# -- requirement analysis ---------------------------------------------------------------------------------
class RequirementIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=10, max_length=200_000)     # Markdown or plain text
    profile: str = "standard"
    use_llm: bool = True


class DocumentIn(BaseModel):
    file_name: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=4, max_length=21_000_000)   # ~15 MB file


@app.post("/api/v1/products/{product_id}/requirements/extract")
def extract_requirements_text(product_id: str, body: DocumentIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    """Text of an uploaded requirements document (PDF, Word .docx, Markdown or text), to review before analysing it."""
    import base64
    import binascii

    from qa_core.doc_text import DocumentError, extract_text
    _product(svc_for(p), product_id)
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(400, "content_base64 is not valid base64") from e
    try:
        text = extract_text(body.file_name, data)
    except DocumentError as e:
        raise HTTPException(422, str(e)) from e
    return {"text": text[:200_000], "truncated": len(text) > 200_000, "characters": len(text)}


@app.post("/api/v1/products/{product_id}/requirements", status_code=202)
def analyze_requirements(product_id: str, body: RequirementIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    """Requirement document -> review, strategy, test plan, test cases traced to each requirement (semantic audit), regression."""
    svc = svc_for(p)
    _product(svc, product_id)
    slug = re.sub(r"[^a-z0-9]+", "-", body.title.lower()).strip("-")[:60] or "requirements"
    docs = svc.workspace / "products" / product_id / "requirements"
    docs.mkdir(parents=True, exist_ok=True)
    doc = docs / f"{slug}.md"
    doc.write_text(body.text)

    def run(log):
        from qa_core.model_gateway import gateway_if_reachable
        from qa_core.orchestration import run_feature_workflow, write_package

        gw = gateway_if_reachable(body.use_llm)
        log(f"analyzing requirements '{body.title}' · models: {'on' if gw else 'off (rules only)'}")
        pkg = run_feature_workflow(svc, product_id, doc, profile=body.profile, gateway=gw, title=body.title)
        write_package(pkg, svc.workspace / "products" / product_id / "packages")
        status: dict[str, int] = {}
        for t in pkg.traceability:
            status[t.status] = status.get(t.status, 0) + 1
        return {"package": pkg.run_id, "requirements": len(pkg.requirements), "coverage": status, "cases": len(pkg.test_cases), "audit": pkg.audit.verdict}

    return jobs.submit(svc.workspace, "requirements", run, {"title": body.title, "profile": body.profile, "use_llm": body.use_llm})


# -- change analysis ------------------------------------------------------------------------------------
class ChangeIn(BaseModel):
    base: str = "HEAD~1"
    head: str | None = "HEAD"
    profile: str = "quick"
    title: str = ""
    description: str = ""
    patch_versions: list[str] = Field(default_factory=list)
    use_llm: bool = True   # use the configured models when reachable; false = deterministic tiers only


@app.post("/api/v1/products/{product_id}/changes", status_code=202)
def analyze_change(product_id: str, body: ChangeIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)

    def run(log):
        from qa_core.model_gateway import gateway_if_reachable
        from qa_core.orchestration import run_change_workflow, write_package

        gw = gateway_if_reachable(body.use_llm)
        log(f"analyzing {body.base}..{body.head or 'working tree'} · models: {'on' if gw else 'off (deterministic tiers only)'}")
        pkg = run_change_workflow(svc, product_id, body.base, body.head, profile=body.profile, gateway=gw, title=body.title, description=body.description,
                                  workflow="patch" if body.patch_versions else "change", target_versions=body.patch_versions or None)
        write_package(pkg, svc.workspace / "products" / product_id / "packages")
        return {"package": pkg.run_id, "risk": str(pkg.risk.level), "cases": len(pkg.test_cases), "selected": len(pkg.regression.selected)}

    return jobs.submit(svc.workspace, "change", run, body.model_dump())


@app.get("/api/v1/products/{product_id}/packages")
def packages(product_id: str, p: Annotated[Principal, Depends(principal)]) -> list[dict]:
    svc = svc_for(p)
    d = svc.workspace / "products" / product_id / "packages"
    return [{"run_id": x.get("run_id"), "title": (x.get("changeset") or {}).get("title"), "workflow": x.get("workflow"), "risk": (x.get("risk") or {}).get("level"),
             "created_at": x.get("created_at") or x.get("generated_at"), "cases": len(x.get("test_cases") or []),
             "selected": len((x.get("regression") or {}).get("selected") or []), "requirements": len(x.get("requirements") or []),
             "covered": sum(1 for t in x.get("traceability") or [] if t.get("status") == "COVERED")}
            for x in _json_files(d, "*.json")]


def _package_path(svc: IntelligenceService, product_id: str, run_id: str, ext: str) -> Path:
    if not re.match(r"^[A-Za-z0-9_-]+$", run_id):
        raise HTTPException(400, "bad id")
    f = svc.workspace / "products" / product_id / "packages" / f"{run_id}.{ext}"
    if not f.exists():
        raise HTTPException(404, "package not found")
    return f


@app.get("/api/v1/products/{product_id}/packages/{run_id}")
def package(product_id: str, run_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    return json.loads(_package_path(svc_for(p), product_id, run_id, "json").read_text())


@app.get("/api/v1/products/{product_id}/packages/{run_id}/markdown", response_class=PlainTextResponse)
def package_md(product_id: str, run_id: str, p: Annotated[Principal, Depends(principal)]) -> str:
    return _package_path(svc_for(p), product_id, run_id, "md").read_text()


@app.get("/api/v1/products/{product_id}/packages/{run_id}/test-strategy", response_class=PlainTextResponse)
def package_test_strategy(product_id: str, run_id: str, p: Annotated[Principal, Depends(principal)]) -> str:
    """The test strategy of a requirements (PRD) analysis, as a Markdown document to share."""
    from qa_core.orchestration.package import render_prd_strategy
    from qa_core.schemas.planning import QualityPackage
    pkg = QualityPackage.model_validate_json(_package_path(svc_for(p), product_id, run_id, "json").read_text())
    if pkg.prd_strategy is None:
        raise HTTPException(404, "this analysis has no requirements-based test strategy (only requirement documents get one)")
    return render_prd_strategy(pkg)


# -- automation and executions -----------------------------------------------------------------------------
class AutomateIn(BaseModel):
    package: str
    environment: str = "test-01"
    plugins: list[str] = Field(default_factory=lambda: ["pytest", "vitest", "semgrep", "gitleaks"])
    enable: list[str] = Field(default_factory=list)
    approve_disruptive_by: str | None = None
    mode: str = "skeleton"
    use_llm: bool = True


@app.post("/api/v1/products/{product_id}/automation", status_code=202)
def automate(product_id: str, body: AutomateIn, p: Annotated[Principal, Depends(executor)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)
    from qa_core.orchestration import load_package

    pkg_path = _package_path(svc, product_id, body.package, "json")

    def run(log):
        from qa_core.orchestration import AutomationOptions, run_automation, write_report

        opts = AutomationOptions(environment_id=body.environment, plugins=body.plugins, enable=body.enable, approve_disruptive_by=body.approve_disruptive_by,
                                 mode=body.mode, profile="quick")
        from qa_core.model_gateway import gateway_if_reachable

        try:
            svc.require_code(product_id, "Generating and running tests")
        except ProductRegistryError as e:
            raise RuntimeError(str(e)) from e
        rep = run_automation(svc, load_package(pkg_path), opts, gateway=gateway_if_reachable(body.use_llm), progress=log)
        write_report(rep, svc.workspace / "products" / product_id / "executions")
        return {"execution": rep.id, "metrics": rep.metrics, "release": rep.release.decision if rep.release else None}

    return jobs.submit(svc.workspace, "automation", run, body.model_dump())


@app.get("/api/v1/products/{product_id}/executions")
def executions(product_id: str, p: Annotated[Principal, Depends(principal)]) -> list[dict]:
    svc = svc_for(p)
    base = svc.workspace / "products" / product_id
    out = []
    for sub in ("executions", "manual", "production", "continuous", "fixes"):
        for x in _json_files(base / sub, "**/exec_*.json"):
            out.append({"id": x["id"], "kind": sub, "generated_at": x.get("generated_at"), "environment": x.get("environment_id"), "metrics": x.get("metrics"),
                        "release": (x.get("release") or {}).get("decision"), "results": len(x.get("results") or [])})
    return sorted(out, key=lambda r: r.get("generated_at") or "", reverse=True)


@app.get("/api/v1/products/{product_id}/executions/{exec_id}")
def execution(product_id: str, exec_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    if not re.match(r"^exec_[A-Za-z0-9]+$", exec_id):
        raise HTTPException(400, "bad id")
    base = svc_for(p).workspace / "products" / product_id
    hit = next(iter(base.rglob(f"{exec_id}.json")), None) if base.exists() else None
    if hit is None:
        raise HTTPException(404, "execution not found")
    return json.loads(hit.read_text())


class LabelIn(BaseModel):
    test_id: str = Field(min_length=1, max_length=500)
    label: str = Field(min_length=1, max_length=40)
    reason: str = Field(min_length=1, max_length=2000)


@app.get("/api/v1/products/{product_id}/executions/{exec_id}/labels")
def execution_labels(product_id: str, exec_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    """Labels people recorded for this run's failures, by test id (the latest per test)."""
    from qa_core.training import MODEL_CLASSES, LabelError, find_report, labels_for

    ws_dir = svc_for(p).workspace
    try:
        find_report(ws_dir, product_id, exec_id)
    except LabelError as e:
        raise HTTPException(404, str(e)) from e
    return {"classes": list(MODEL_CLASSES), "labels": labels_for(ws_dir, exec_id)}


@app.post("/api/v1/products/{product_id}/executions/{exec_id}/labels")
def execution_label(product_id: str, exec_id: str, body: LabelIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    """Record what really caused a failed test. The label is attributed to the token's name."""
    from qa_core.training import LabelError, label_failure

    try:
        return label_failure(svc_for(p).workspace, product_id, exec_id, body.test_id, body.label, body.reason, p.name)
    except LabelError as e:
        raise HTTPException(404 if "not found" in str(e) else 400, str(e)) from e


# -- releases, waivers, defects -------------------------------------------------------------------------------
class ReleaseIn(BaseModel):
    candidate: str = "HEAD"
    since: str | None = None
    packs: list[str] | None = None


@app.post("/api/v1/products/{product_id}/releases", status_code=202)
def release_assess(product_id: str, body: ReleaseIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)

    def run(log):
        from qa_core.governance import assess_release, write_release

        rec = assess_release(svc, product_id, body.candidate, body.since, packs=body.packs, progress=log)
        write_release(rec, svc.workspace)
        return {"release": rec.id, "decision": rec.decision, "digest": rec.digest}

    return jobs.submit(svc.workspace, "release", run, body.model_dump())


@app.get("/api/v1/products/{product_id}/releases")
def releases(product_id: str, p: Annotated[Principal, Depends(principal)]) -> list[dict]:
    from qa_core.governance.release import releases_dir

    return [{"id": r["id"], "candidate_ref": r["candidate_ref"], "candidate_sha": r["candidate_sha"], "decision": r["decision"], "evaluated_at": r["evaluated_at"],
             "packs": r.get("packs")} for r in _json_files(releases_dir(svc_for(p).workspace, product_id), "rel_*.json")]


@app.get("/api/v1/products/{product_id}/releases/{release_id}")
def release(product_id: str, release_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    from qa_core.governance import load_release

    if not re.match(r"^rel_[A-Za-z0-9]+$", release_id):
        raise HTTPException(400, "bad id")
    try:
        return json.loads(load_release(svc_for(p).workspace, product_id, release_id).model_dump_json())
    except FileNotFoundError as e:
        raise HTTPException(404, "release not found") from e


@app.post("/api/v1/products/{product_id}/releases/{release_id}/replay")
def release_replay(product_id: str, release_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    from qa_core.governance import load_release, replay

    svc = svc_for(p)
    ok, again, diffs = replay(svc, load_release(svc.workspace, product_id, release_id))
    return {"reproduced": ok, "decision": again.decision, "digest": again.digest, "diffs": diffs}


class WaiverIn(BaseModel):
    gate_id: str
    owner: str
    reason: str
    approved_by: str
    expires_in: str
    product_id: str | None = None
    candidate: str | None = None


def _waivers(svc: IntelligenceService):
    from qa_core.governance import WaiverStore
    from qa_core.kernel import build_kernel
    from qa_core.policy_engine import load_policies

    return WaiverStore(svc.workspace, load_policies(packs=None), audit=build_kernel(svc.workspace / "kernel", with_docker=False).ctx.audit)


@app.get("/api/v1/waivers")
def waivers(p: Annotated[Principal, Depends(principal)], product_id: str | None = None, include_expired: bool = False) -> list[dict]:
    st = _waivers(svc_for(p))
    return [json.loads(w.model_dump_json()) | {"active": w.is_valid()} for w in (st.all() if include_expired else st.active(product_id))]


@app.post("/api/v1/waivers", status_code=201)
def waiver_grant(body: WaiverIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    from qa_core.governance import WaiverError, parse_duration
    from qa_core.schemas.common import now

    if body.approved_by.strip().lower() != p.name.strip().lower() and p.role != "admin":
        raise HTTPException(403, "the approver of a waiver must be the caller (or the caller must be an admin)")
    try:
        w = _waivers(svc_for(p)).grant(gate_id=body.gate_id, owner=body.owner, reason=body.reason, approved_by=body.approved_by,
                                        expires_at=now() + parse_duration(body.expires_in), product_id=body.product_id, candidate=body.candidate)
    except WaiverError as e:
        raise HTTPException(422, str(e)) from e
    return json.loads(w.model_dump_json())


@app.delete("/api/v1/waivers/{waiver_id}")
def waiver_revoke(waiver_id: str, p: Annotated[Principal, Depends(writer)], reason: str = "") -> dict:
    _waivers(svc_for(p)).revoke(waiver_id, p.name, reason)
    return {"revoked": waiver_id}


@app.get("/api/v1/products/{product_id}/defects")
def defects(product_id: str, p: Annotated[Principal, Depends(principal)], status: str | None = None) -> list[dict]:
    from execution.defect_store import DefectStore

    return [json.loads(d.model_dump_json()) for d in DefectStore(svc_for(p).workspace).list(product_id, {status} if status else None)]


class TransitionIn(BaseModel):
    to: str
    note: str = ""


@app.post("/api/v1/defects/{defect_id}/transition")
def defect_transition(defect_id: str, body: TransitionIn, p: Annotated[Principal, Depends(writer)]) -> dict:
    from execution.defect_store import DefectError, DefectStore

    if body.to in ("verified",):
        raise HTTPException(400, "a defect becomes verified only through fix verification")
    try:
        d = DefectStore(svc_for(p).workspace).transition(defect_id, body.to, by=p.name, note=body.note)
    except DefectError as e:
        raise HTTPException(409, str(e)) from e
    return json.loads(d.model_dump_json())


class VerifyIn(BaseModel):
    fix_ref: str
    environment: str = "test-01"


@app.post("/api/v1/defects/{defect_id}/verify", status_code=202)
def defect_verify(defect_id: str, body: VerifyIn, p: Annotated[Principal, Depends(executor)]) -> dict:
    svc = svc_for(p)

    def run(log):
        from qa_core.orchestration.fix_verification import verify_fix

        return json.loads(verify_fix(svc, defect_id, body.fix_ref, by=p.name, environment_id=body.environment, progress=log).model_dump_json())

    return jobs.submit(svc.workspace, "fix-verification", run, body.model_dump())


class PatchIn(BaseModel):
    targets: list[str]
    base: str
    head: str | None = None
    environment: str = "test-01"


@app.post("/api/v1/products/{product_id}/patches", status_code=202)
def patch(product_id: str, body: PatchIn, p: Annotated[Principal, Depends(executor)]) -> dict:
    svc = svc_for(p)
    _product(svc, product_id)

    def run(log):
        from qa_core.orchestration import PatchOptions, run_patch, write_patch_report

        rep = run_patch(svc, product_id, PatchOptions(targets=body.targets, base_ref=body.base, head_ref=body.head, environment_id=body.environment), progress=log)
        write_patch_report(rep, svc.workspace / "products" / product_id / "patches")
        return {"patch": rep.id, "versions": [{"target": v.target, "applied": v.applied, "recommendation": v.recommendation} for v in rep.versions]}

    return jobs.submit(svc.workspace, "patch", run, body.model_dump())


@app.get("/api/v1/products/{product_id}/patches")
def patches(product_id: str, p: Annotated[Principal, Depends(principal)]) -> list[dict]:
    return _json_files(svc_for(p).workspace / "products" / product_id / "patches", "patch_*.json")


# -- jobs and benchmarks ---------------------------------------------------------------------------------------
@app.get("/api/v1/jobs")
def job_list(p: Annotated[Principal, Depends(principal)], limit: int = Query(50, le=500)) -> list[dict]:
    return [{k: v for k, v in r.items() if k != "trace"} for r in jobs.list(ws(p), limit)]


@app.get("/api/v1/jobs/{job_id}")
def job(job_id: str, p: Annotated[Principal, Depends(principal)]) -> dict:
    if not re.match(r"^apijob_[A-Za-z0-9]+$", job_id):
        raise HTTPException(400, "bad id")
    rec = jobs.get(ws(p), job_id)
    if rec is None:
        raise HTTPException(404, "job not found")
    return {k: v for k, v in rec.items() if k != "trace"}


@app.get("/api/v1/benchmarks")
def benchmarks(p: Annotated[Principal, Depends(principal)]) -> dict:
    out = {}
    for f in sorted((REPO / "benchmarks" / "baselines").glob("dev-*.json")):
        try:
            out[f.stem] = json.loads(f.read_text()).get("aggregate")
        except ValueError:
            continue
    return out


@app.get("/api/v1/products/{product_id}/audit")
def audit(product_id: str, p: Annotated[Principal, Depends(principal)], limit: int = Query(100, le=1000)) -> list[dict]:
    from qa_core.kernel import build_kernel

    log = build_kernel(ws(p) / "kernel", with_docker=False).ctx.audit
    return [r for r in log.tail(limit) if product_id in json.dumps(r, default=str)]


# -- web UI and portal -------------------------------------------------------------------------------------------
@app.get("/agents/qa", include_in_schema=False)
def qa_ui_root() -> RedirectResponse:
    return RedirectResponse("/agents/qa/")


if UI_DIST.exists():
    app.mount("/agents/qa/assets", StaticFiles(directory=UI_DIST / "assets"), name="qa-ui-assets")

    @app.get("/agents/qa/{path:path}", include_in_schema=False)
    def qa_ui(path: str) -> FileResponse:
        f = (UI_DIST / path).resolve()
        if path and f.is_file() and UI_DIST.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(UI_DIST / "index.html")


if os.environ.get("QA_PORTAL") == "1" and PORTAL_DIR.exists():
    @app.get("/portal/agents.json", include_in_schema=False)
    def portal_agents() -> FileResponse:
        return FileResponse(PORTAL_DIR / "agents.json")

    app.mount("/", StaticFiles(directory=PORTAL_DIR, html=True), name="portal")

