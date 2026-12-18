"""The product under test as a sandbox service: detect how to run it, build its image from the source tree, describe how tools
authenticate against it. All of it is configuration first (`service:` block of the product in products.yaml) with detection as the
fallback, so any web product can be run inside the kernel's private network."""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plugins._sdk.conventions import python_requirements
from plugins._sdk.images import ensure_image_dir
from qa_core.schemas import ServiceSpec

FASTAPI_RE = re.compile(r"^(\w+)\s*=\s*FastAPI\(", re.MULTILINE)
FLASK_RE = re.compile(r"^(\w+)\s*=\s*Flask\(", re.MULTILINE)


@dataclass
class ServiceConfig:
    kind: str                                  # fastapi | flask | node | custom
    port: int = 8000
    health_path: str | None = "/health"
    app: str | None = None                     # python import path "pkg.module:app"
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)       # e.g. {"REF_APP_SEED": "1"}
    python: str = "3.12"
    node: str = "20"
    auth: dict[str, Any] = field(default_factory=dict)      # {login_path, body, token_field, header_format}
    openapi_path: str | None = None            # for schema-based tools; FastAPI default /openapi.json
    root: str = ""                             # service folder inside the repo (e.g. "backend"); build context and import root
    notes: list[str] = field(default_factory=list)
    assumed: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "port": self.port, "health_path": self.health_path, "app": self.app, "command": self.command, "env": self.env,
                "python": self.python, "node": self.node, "auth": self.auth, "openapi_path": self.openapi_path, "root": self.root,
                "assumed": self.assumed, "notes": self.notes}


def from_config(cfg: dict[str, Any]) -> ServiceConfig:
    sc = ServiceConfig(kind=str(cfg.get("kind", "custom")), port=int(cfg.get("port", 8000)), health_path=cfg.get("health_path", "/health"),
                       app=cfg.get("app"), command=list(cfg.get("command") or []), env={str(k): str(v) for k, v in (cfg.get("env") or {}).items()},
                       python=str(cfg.get("python", "3.12")), node=str(cfg.get("node", "20")), auth=dict(cfg.get("auth") or {}),
                       openapi_path=cfg.get("openapi_path"), root=str(cfg.get("root") or "").strip("/"), assumed=False)
    if sc.kind == "fastapi" and not sc.openapi_path:
        sc.openapi_path = "/openapi.json"
    return sc


def detect_service(repo: Path) -> ServiceConfig | None:
    """Best-effort detection for the common cases; everything found is marked `assumed` until the product config confirms it."""
    for p in sorted(repo.rglob("*.py")):
        if any(part in (".venv", "node_modules", "tests", "test") for part in p.relative_to(repo).parts):
            continue
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        m = FASTAPI_RE.search(text)
        if m:
            root = _project_root(repo, p)
            mod = ".".join(p.relative_to(root).with_suffix("").parts)
            health = "/health" if re.search(r'["\']/health["\']', text) else None
            sc = ServiceConfig(kind="fastapi", app=f"{mod}:{m.group(1)}", health_path=health, openapi_path="/openapi.json",
                               root="" if root == repo else root.relative_to(repo).as_posix(),
                               notes=[f"FastAPI app detected in {p.relative_to(repo)}"])
            pp = root / "pyproject.toml"
            if pp.exists():
                mm = re.search(r'requires-python\s*=\s*"[^0-9]*3\.(\d+)', pp.read_text())
                if mm:
                    sc.python = f"3.{mm.group(1)}"
            return sc
        m = FLASK_RE.search(text)
        if m:
            mod = ".".join(p.relative_to(repo).with_suffix("").parts)
            return ServiceConfig(kind="flask", app=f"{mod}:{m.group(1)}", health_path=None, notes=[f"Flask app detected in {p.relative_to(repo)}"])
    pj = repo / "package.json"
    if pj.exists():
        try:
            doc = json.loads(pj.read_text())
        except json.JSONDecodeError:
            doc = {}
        start = (doc.get("scripts") or {}).get("start")
        if start:
            return ServiceConfig(kind="node", port=3000, health_path=None, command=["npm", "start"], notes=["package.json start script"])
    return None


def _project_root(repo: Path, file: Path) -> Path:
    """Nearest folder above `file` (up to the repo) holding a Python project file: a backend in `backend/` imports `app.*`."""
    d = file.parent
    while d != repo and repo in d.parents:
        if any((d / n).exists() for n in ("pyproject.toml", "setup.py", "requirements.txt")):
            return d
        d = d.parent
    return repo


def service_root(sc: ServiceConfig, repo: Path) -> Path:
    root = (repo / sc.root).resolve() if sc.root else repo
    if repo.resolve() not in [root, *root.parents]:
        raise ValueError(f"service root {sc.root!r} is outside the repository")
    return root


def dockerfile_for(sc: ServiceConfig, repo: Path) -> str:
    if sc.kind in ("fastapi", "flask"):
        reqs = python_requirements(repo)
        server = "uvicorn[standard]>=0.30" if sc.kind == "fastapi" else "gunicorn>=22"
        req_text = "\\n".join([*reqs, server])
        run = (f"CMD {json.dumps(sc.command)}" if sc.command      # e.g. migrate, then serve
               else f'CMD ["uvicorn", "{sc.app}", "--host", "0.0.0.0", "--port", "{sc.port}"]' if sc.kind == "fastapi"
               else f'CMD ["gunicorn", "-b", "0.0.0.0:{sc.port}", "{sc.app}"]')
        return (f"FROM python:{sc.python}-slim\nENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1\n"
                f"RUN printf '{req_text}\\n' > /tmp/requirements.txt && pip install -r /tmp/requirements.txt\n"
                f"WORKDIR /app\nENV PYTHONPATH=/app\nCOPY . /app\nRUN chown -R 65534:65534 /app\nUSER 65534:65534\nEXPOSE {sc.port}\n{run}\n")
    if sc.kind == "node":
        return (f"FROM node:{sc.node}-slim\nENV npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false\nWORKDIR /app\n"
                f"COPY package.json /app/\nRUN npm install --no-package-lock --loglevel=error\nCOPY . /app\nUSER 65534:65534\nEXPOSE {sc.port}\n"
                f"CMD {json.dumps(sc.command or ['npm', 'start'])}\n")
    if sc.command:
        return f"FROM python:{sc.python}-slim\nWORKDIR /app\nCOPY . /app\nUSER 65534:65534\nEXPOSE {sc.port}\nCMD {json.dumps(sc.command)}\n"
    raise ValueError("custom service needs a command")


def build_service(sc: ServiceConfig, repo: Path, *, name: str = "app", audit=None, env: dict[str, str] | None = None) -> ServiceSpec:
    root = service_root(sc, repo)
    image = ensure_image_dir(f"sut-{sc.kind}", dockerfile_for(sc, root), root, audit=audit)
    return ServiceSpec(name=name, image=image, port=sc.port, health_path=sc.health_path, env={**sc.env, **(env or {})},
                       writable=False, startup_timeout_s=120)


def base_url(spec: ServiceSpec) -> str:
    return f"http://{spec.name}:{spec.port}"


def auth_env(sc: ServiceConfig) -> dict[str, str]:
    """Non-secret description of how to obtain a token inside the sandbox (credentials for a *test* environment come from the product's
    service config; nothing here is baked into images)."""
    a = sc.auth or {}
    if not a:
        return {}
    env = {"QA_AUTH_LOGIN_PATH": str(a.get("login_path", "")), "QA_AUTH_BODY": json.dumps(a.get("body") or {}),
           "QA_AUTH_TOKEN_FIELD": str(a.get("token_field", "token")), "QA_AUTH_HEADER_FORMAT": str(a.get("header_format", "Bearer {token}")),
           "QA_AUTH_HEADER_NAME": str(a.get("header_name", "Authorization"))}
    if a.get("token"):   # products whose identity provider issues tokens elsewhere (Supabase, Auth0...): a test-environment token
        env["QA_AUTH_HEADER_VALUE"] = str(a.get("header_format", "Bearer {token}")).format(token=a["token"])
    return env


def identity_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or "user"


def identity_env(identities: list[dict[str, Any]], sc: ServiceConfig) -> dict[str, str]:
    """Header value per configured test identity (`identities` in the product config: name, role, tenant, token), for the job's
    environment as QA_IDENTITY_<NAME>. Test-environment tokens only; nothing is written to images or reports."""
    fmt = str((sc.auth or {}).get("header_format", "Bearer {token}"))
    out: dict[str, str] = {}
    for ident in identities:
        if ident.get("token") and ident.get("name"):
            out[f"QA_IDENTITY_{identity_slug(ident['name']).upper()}"] = fmt.format(token=ident["token"])
    if out:
        out["QA_IDENTITY_HEADER_NAME"] = str((sc.auth or {}).get("header_name", "Authorization"))
    return out


def login_shell(python: str = "python3") -> str:
    """A POSIX snippet (needs python3 in the tool image) that logs in with QA_AUTH_* and exports QA_AUTH_HEADER_VALUE; a no-op without auth config."""
    code = ("import json,os,urllib.request;b=os.environ.get('QA_AUTH_BODY','{}');p=os.environ.get('QA_AUTH_LOGIN_PATH','');"
            "print(os.environ.get('QA_AUTH_HEADER_VALUE','')) if not p else print(os.environ.get('QA_AUTH_HEADER_FORMAT','Bearer {token}').format(token=json.loads(urllib.request.urlopen("
            "urllib.request.Request(os.environ['QA_BASE_URL']+p,data=b.encode(),headers={'Content-Type':'application/json'}),timeout=20).read())"
            "[os.environ.get('QA_AUTH_TOKEN_FIELD','token')]))")
    return f"export QA_AUTH_HEADER_VALUE=\"$({python} -c {shlex.quote(code)})\""
