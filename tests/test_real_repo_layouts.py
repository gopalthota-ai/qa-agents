"""Repository layouts found when running on a real product (0.6.1): a backend in a subfolder with its own import root,
routers mounted with prefixes in another file, a Next.js frontend with tsconfig path aliases and an API wrapper,
SQL-looking prose in docstrings, and tests added by the change itself."""

from __future__ import annotations

import json
from pathlib import Path

from agents.roles import merge_items
from intelligence.analyzers.sqltext import looks_like_sql, tables_in
from intelligence.analyzers.ts_analyzer import _path_pattern
from intelligence.graph.model import EdgeType, NodeType
from intelligence.graph.store import GraphStore
from intelligence.indexer import Indexer
from intelligence.resolve import http_target


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


REPO = {
    "backend/app/__init__.py": "",
    "backend/app/api/__init__.py": "",
    "backend/app/main.py": (
        "from fastapi import FastAPI\nfrom app.api import admin, projects\n\napp = FastAPI()\n"
        "app.include_router(admin.router, prefix=\"/api/admin\")\napp.include_router(projects.router, prefix=\"/api/projects\")\n"),
    "backend/app/api/admin.py": (
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n\n@router.get(\"/users\")\nasync def list_users():\n"
        "    \"\"\"Update a member's role and create a summary from its users.\"\"\"\n    return []\n"),
    "backend/app/api/projects.py": (
        "from fastapi import APIRouter\nfrom app.services.seeding import seed\nrouter = APIRouter(prefix=\"/v1\")\n\n\n"
        "@router.get(\"/\")\nasync def list_projects():\n    return []\n\n\n@router.post(\"/{project_id}/seed\")\n"
        "async def autoseed(project_id: str):\n    return seed(project_id)\n"),
    "backend/app/services/__init__.py": "",
    "backend/app/services/seeding.py": (
        "\"\"\"Seed a project with monitors derived from its keywords.\"\"\"\n\nCOUNT = 3\n\n\ndef seed(project_id):\n"
        "    rows = db.execute(\"SELECT id FROM monitors WHERE project_id = :p\")\n    return rows\n"),
    "backend/tests/test_seeding.py": (
        "from app.services.seeding import seed\n\n\nclass FakeDb:\n    def execute(self, q):\n        return []\n\n\n"
        "def test_seed_returns_rows():\n    assert seed('p') is not None\n"),
    "frontend/tsconfig.json": json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}),
    "frontend/src/lib/api.ts": (
        "const API_BASE = 'http://localhost:8000';\n"
        "export async function apiFetch(path: string, init?: RequestInit) { return fetch(`${API_BASE}${path}`, init); }\n"
        "export async function listUsers(q?: string) { return apiFetch(`/api/admin/users${q ? `?${q}` : \"\"}`); }\n"
        "export async function seedProject(id: string) { return apiFetch(`/api/projects/v1/${id}/seed`, { method: \"POST\" }); }\n"
        "export async function reddit() { return fetch(\"https://www.reddit.com/subreddits/search.json\"); }\n"),
    "frontend/src/app/page.tsx": (
        "import { listUsers } from \"@/lib/api\";\n"
        "export default function Page() { requestAnimationFrame(() => {}); listUsers(); return null; }\n"),
}


def _index(tmp_path: Path):
    root = tmp_path / "repo"
    _write(root, REPO)
    store = GraphStore(tmp_path / "g.db")
    return store, Indexer(store, root, "p").index()


def test_mounted_router_prefixes_compose_with_own_prefix(tmp_path):
    store, snap = _index(tmp_path)
    eps = {n.id for n in store.nodes(snap.id, type=NodeType.ENDPOINT)}
    assert "endpoint:GET /api/admin/users" in eps
    assert "endpoint:POST /api/projects/v1/{project_id}/seed" in eps
    assert "endpoint:GET /api/projects/v1" in eps
    assert not any(e in eps for e in ("endpoint:GET /users", "endpoint:GET /v1"))


def test_imports_resolve_through_a_subfolder_source_root(tmp_path):
    store, snap = _index(tmp_path)
    packages = {n.name for n in store.nodes(snap.id, type=NodeType.PACKAGE)}
    assert "app" not in packages
    covered = {e.dst for e in store.edges(snap.id, src="test:backend/tests/test_seeding.py::test_seed_returns_rows", type=EdgeType.COVERS)}
    assert "symbol:backend.app.services.seeding.seed" in covered


def test_tsconfig_aliases_and_api_wrappers_link_frontend_to_endpoints(tmp_path):
    store, snap = _index(tmp_path)
    assert not any(n.name.startswith("@/") for n in store.nodes(snap.id, type=NodeType.PACKAGE))
    consumers = {e.src for e in store.edges(snap.id, dst="endpoint:GET /api/admin/users", type=EdgeType.CONSUMES)}
    assert any("listUsers" in c for c in consumers)
    assert store.edges(snap.id, dst="endpoint:POST /api/projects/v1/{project_id}/seed", type=EdgeType.CONSUMES)
    assert snap.stats.get("resolution_http_unmatched", 0) == 0
    assert snap.stats.get("resolution_resolved_http_external", 0) >= 1


def test_prose_in_docstrings_is_not_sql(tmp_path):
    store, snap = _index(tmp_path)
    tables = {n.name for n in store.nodes(snap.id, type=NodeType.TABLE)}
    assert tables == {"monitors"}
    assert not looks_like_sql("Create subreddit monitors for a project from its keywords.")
    assert not looks_like_sql("Update a member's role")
    assert looks_like_sql("UPDATE accounts SET x = 1") and tables_in("UPDATE accounts SET x = 1")[1] == {"accounts"}
    assert tables_in("select * from orders o join items i on o.id = i.oid")[0] == {"orders", "items"}


def test_incremental_reindex_keeps_mounted_paths(tmp_path):
    store, snap = _index(tmp_path)
    root = tmp_path / "repo"
    p = root / "backend/app/api/admin.py"
    p.write_text(p.read_text() + "\n\n@router.get(\"/overview\")\nasync def overview():\n    return {}\n")
    snap2 = Indexer(store, root, "p").index(base=snap)
    eps = {n.id for n in store.nodes(snap2.id, type=NodeType.ENDPOINT)}
    assert {"endpoint:GET /api/admin/users", "endpoint:GET /api/admin/overview"} <= eps
    m = root / "backend/app/main.py"
    m.write_text(m.read_text().replace("/api/admin", "/api/v2/admin"))
    snap3 = Indexer(store, root, "p").index(base=snap2)
    eps = {n.id for n in store.nodes(snap3.id, type=NodeType.ENDPOINT)}
    assert "endpoint:GET /api/v2/admin/users" in eps and "endpoint:GET /api/admin/users" not in eps


def test_url_patterns_and_targets():
    assert _path_pattern('`/api/threads${q ? `?${q}` : ""}`') == "/api/threads"
    assert _path_pattern("`${API}/api/x/${id}/y`") == "/api/x/{}/y"
    assert _path_pattern('"/users/:id"') == "/users/{}"
    assert http_target("https://api.stripe.com/v1/charges") == "external:api.stripe.com"
    assert http_target("http://localhost:8000/api/x") == "/api/x"
    assert http_target("timestamp") is None


def test_strategy_items_fold_rephrased_duplicates():
    merged = merge_items(["Prove no regression in the 5 impacted endpoints", "Prove tenant isolation for every impacted scoped endpoint"],
                         ["Verify no regression in 5 impacted endpoints (GET /users)", "Prove backfill is idempotent"], 10)
    assert merged == ["Verify no regression in 5 impacted endpoints (GET /users)", "Prove tenant isolation for every impacted scoped endpoint",
                      "Prove backfill is idempotent"]
