"""Repository convention discovery shared by generators: fixtures, auth/tenant identities, naming, test roots."""
from __future__ import annotations

import ast
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

EMAIL = re.compile(r"[\w.+-]+@([\w-]+)\.[\w.]+")
ROLE_WORDS = ("admin", "owner", "ops", "manager", "member", "user", "viewer", "guest", "service")


@dataclass
class Identity:
    """An authenticated principal a test suite can act as, discovered from fixtures."""

    fixture: str
    tenant: str | None = None
    role: str | None = None


@dataclass
class PytestConventions:
    test_root: str = "tests"
    conftest: str | None = None
    client_fixture: str | None = None
    identities: list[Identity] = field(default_factory=list)
    fixtures: list[str] = field(default_factory=list)
    app_import: str | None = None
    requirements: list[str] = field(default_factory=list)
    python: str = "3.12"
    project_root: str = ""      # Python project folder inside the repo ("" = repo root); pytest runs from here
    seed: list[dict] = field(default_factory=list)   # API calls that create known test data before the tests (product config `seed`)
    mailbox: bool = False                            # the product has an SMTP simulator dependency: tests get `qa_mailbox`

    def by_tenant(self) -> dict[str, list[Identity]]:
        out: dict[str, list[Identity]] = {}
        for i in self.identities:
            out.setdefault(i.tenant or "?", []).append(i)
        return out

    def most_privileged(self) -> Identity | None:
        order = {"admin": 0, "owner": 0, "ops": 1, "manager": 1, "member": 2, "user": 2, "viewer": 3, "guest": 4}
        return min(self.identities, key=lambda i: order.get(i.role or "", 5), default=None)

    def with_role_not_in(self, roles: list[str]) -> Identity | None:
        return next((i for i in self.identities if i.role and i.role not in roles), None)

    def two_tenants(self) -> tuple[Identity, Identity] | None:
        groups = [v for k, v in self.by_tenant().items() if k != "?"]
        if len(groups) < 2:
            return None
        a = min(groups[0], key=lambda i: 0 if i.role in ("admin", "owner") else 1)
        b = min(groups[1], key=lambda i: 0 if i.role in ("admin", "owner") else 1)
        return a, b


def python_requirements(repo: Path) -> list[str]:
    reqs: list[str] = []
    pp = repo / "pyproject.toml"
    if pp.exists():
        try:
            doc = tomllib.loads(pp.read_text())
            reqs += list(doc.get("project", {}).get("dependencies", []))
            for extra in doc.get("project", {}).get("optional-dependencies", {}).values():
                reqs += [r for r in extra if any(r.lower().startswith(x) for x in ("pytest", "httpx", "requests", "freezegun", "faker", "respx"))]
        except tomllib.TOMLDecodeError:
            pass
    for name in ("requirements.txt", "requirements-dev.txt", "requirements/test.txt", "requirements-test.txt"):
        f = repo / name
        if f.exists():
            reqs += [line.split("#", 1)[0].strip() for line in f.read_text().splitlines() if line.strip() and not line.startswith(("#", "-"))]
    seen: set[str] = set()
    out = []
    for r in reqs:
        key = re.split(r"[<>=!~\[ ]", r, 1)[0].lower()
        if key and key not in seen:
            seen.add(key); out.append(r)
    return out


PY_PROJECT_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
SKIP_DIRS = {".venv", "venv", "node_modules", ".git", ".tox", "dist", "build", "__pycache__"}


def python_project_root(repo: Path) -> str:
    """The Python project to test: the repo root when it is one; otherwise the sub-folder project holding the most tests
    (a monorepo with `backend/pyproject.toml` and `frontend/`). Returns a repo-relative path ("" for the root)."""
    if any((repo / f).exists() for f in PY_PROJECT_FILES):
        return ""
    best, best_n = "", 0
    for f in repo.rglob("pyproject.toml"):
        rel = f.parent.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel.parts) or len(rel.parts) > 3:
            continue
        n = sum(1 for t in f.parent.rglob("test_*.py") if not any(part in SKIP_DIRS for part in t.relative_to(f.parent).parts))
        if n > best_n:
            best, best_n = rel.as_posix(), n
    return best


def discover_pytest(repo: Path) -> PytestConventions:
    proj = python_project_root(repo)
    if proj:
        conv = discover_pytest(repo / proj)
        conv.project_root = proj
        conv.test_root = f"{proj}/{conv.test_root}"
        if conv.conftest:
            conv.conftest = f"{proj}/{conv.conftest}"
        return conv
    conv = PytestConventions(requirements=python_requirements(repo))
    pp = repo / "pyproject.toml"
    if pp.exists():
        try:
            doc = tomllib.loads(pp.read_text())
            paths = doc.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths")
            if paths:
                conv.test_root = paths[0] if isinstance(paths, list) else str(paths)
            rp = doc.get("project", {}).get("requires-python", "")
            m = re.search(r"3\.(\d+)", rp)
            if m:
                conv.python = f"3.{m.group(1)}"
        except tomllib.TOMLDecodeError:
            pass
    conftest = repo / conv.test_root / "conftest.py"
    if not conftest.exists():
        conftest = repo / "conftest.py"
    if conftest.exists():
        conv.conftest = str(conftest.relative_to(repo))
        try:
            tree = ast.parse(conftest.read_text())
        except SyntaxError:
            tree = None
        if tree:
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.module and node.names and any(a.name in ("app", "application", "create_app") for a in node.names):
                    conv.app_import = f"from {node.module} import {node.names[0].name}"
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any("fixture" in ast.unparse(d) for d in node.decorator_list):
                    conv.fixtures.append(node.name)
                    low = node.name.lower()
                    src = ast.unparse(node)
                    if "client" in low and conv.client_fixture is None:
                        conv.client_fixture = node.name
                    elif any(w in low for w in ("header", "token", "auth", "session", "login")):
                        tenant = None
                        m = EMAIL.search(src)
                        if m:
                            tenant = m.group(1)
                        role = next((w for w in ROLE_WORDS if w in low), None) or next((w for w in ROLE_WORDS if m and w in m.group(0).split("@")[0]), None)
                        conv.identities.append(Identity(fixture=node.name, tenant=tenant, role=role))
    if conv.app_import is None:
        conv.app_import = find_asgi_app(repo)
    return conv


def find_asgi_app(repo: Path) -> str | None:
    """`from app.main import app` for the module-level FastAPI/Starlette app of a Python project (repo-relative import), the
    shallowest match first; None when there is none."""
    hits = []
    for f in repo.rglob("*.py"):
        rel = f.relative_to(repo)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts) or "tests" in rel.parts or f.name.startswith("test_"):
            continue
        try:
            src = f.read_text(errors="ignore")
        except OSError:
            continue
        m = re.search(r"^(\w+)\s*(?::\s*\w+\s*)?=\s*(?:FastAPI|Starlette)\(", src, re.MULTILINE)
        if m:
            mod = ".".join(rel.with_suffix("").parts)
            hits.append((len(rel.parts), mod, m.group(1)))
    if not hits:
        return None
    _, mod, name = min(hits)
    return f"from {mod.removesuffix('.__init__')} import {name}"


SERVICE_LEVEL = " @service"   # suffix of results from tests run against the started product (HTTP), as opposed to in-process


def base_test_id(test_id: str) -> str:
    """The test id without its level suffix: the same generated test runs in-process and against the running service."""
    return test_id.removesuffix(SERVICE_LEVEL)


@dataclass
class NodeConventions:
    root: str = "."
    package_json: str | None = None
    runner: str | None = None  # vitest | jest | playwright
    config: str | None = None
    test_glob: str = "**/*.test.ts"
    module: bool = True
    typescript: bool = True
    dev_dependencies: dict[str, str] = field(default_factory=dict)


def discover_node(repo: Path, runner: str) -> list[NodeConventions]:
    out: list[NodeConventions] = []
    for pj in sorted(repo.rglob("package.json")):
        if "node_modules" in pj.parts:
            continue
        try:
            doc = json.loads(pj.read_text())
        except json.JSONDecodeError:
            continue
        deps = {**doc.get("dependencies", {}), **doc.get("devDependencies", {})}
        present = runner in deps or (runner == "playwright" and "@playwright/test" in deps)
        root = pj.parent
        conf = next((str(p.relative_to(repo)) for p in root.glob(f"{runner}.config.*")), None)
        if present or conf:
            out.append(NodeConventions(root=str(root.relative_to(repo)) or ".", package_json=str(pj.relative_to(repo)), runner=runner, config=conf,
                                       module=doc.get("type") == "module", typescript="typescript" in deps or any(root.glob("tsconfig*.json")),
                                       dev_dependencies=doc.get("devDependencies", {})))
    return out
