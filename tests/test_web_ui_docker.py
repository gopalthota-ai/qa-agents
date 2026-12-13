"""Web UI end to end: the API serves the portal and the QA web UI; a real Chromium (Playwright, in Docker) opens the portal, follows the QA
Agent card, signs in with a workspace token, finds the onboarded product, and opens a release record with its gates and evidence table.
Skipped without Docker, the browser image, or a built UI (web/dist)."""
from __future__ import annotations

import importlib
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest

from plugins._sdk.images import docker_available

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not docker_available() or not (ROOT / "web" / "dist" / "index.html").exists(), reason="docker or web/dist missing")

SCRIPT = r'''
import sys
from playwright.sync_api import sync_playwright
base, token = sys.argv[1], sys.argv[2]
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"]); page = b.new_page()
    page.goto(base + "/"); page.get_by_text("QA Agent").first.wait_for(timeout=15000)
    page.get_by_text("QA Agent").first.click(); page.get_by_placeholder("workspace token (qa_…)").fill(token)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_role("link", name="shop", exact=True).wait_for(timeout=15000); print("PRODUCTS_OK")
    page.goto(base + "/agents/qa/#/p/shop/releases"); page.get_by_text("HOLD").first.wait_for(timeout=15000); print("RELEASES_OK")
    page.locator("a[href*='/releases/rel_']").first.click(); page.get_by_text("Evidence judged for this candidate").wait_for(timeout=15000)
    page.get_by_role("button", name="Replay decision").click(); page.get_by_text("Reproduced").wait_for(timeout=15000); print("REPLAY_OK")
    page.goto(base + "/agents/qa/#/p/shop/changes"); page.get_by_text("Quality packages").wait_for(timeout=15000)
    page.locator("a[href*='/packages/']").first.click(); page.get_by_text("Applicability across the capability registry").wait_for(timeout=15000); print("PACKAGE_OK")
    page.screenshot(path="/out/package.png", full_page=True); b.close()
'''


def _free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    return port


def test_portal_to_release_in_a_real_browser(monkeypatch):
    from execution.manual.browser import browser_image

    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    base.mkdir(parents=True)
    monkeypatch.setenv("QA_API_ROOT", str(base / "server"))
    monkeypatch.setenv("QA_API_ALLOW_LOCAL_PATHS", "1")
    monkeypatch.setenv("QA_PORTAL", "1")
    import uvicorn

    import apps.api.main as m

    m = importlib.reload(m)
    repo = base / "shop"
    shutil.copytree(ROOT / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache", "uv.lock"))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "README.md").write_text("docs\n")
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-qam", "b"], check=True, capture_output=True)
    token = m.tokens.create("acme", "dana", "admin")
    from fastapi.testclient import TestClient

    c = TestClient(m.app)
    H = {"Authorization": f"Bearer {token}"}

    def run(path, body):
        j = c.post(path, json=body, headers=H).json()
        while j["status"] in ("queued", "running"):
            time.sleep(0.3)
            j = c.get(f"/api/v1/jobs/{j['id']}", headers=H).json()
        assert j["status"] == "succeeded", j
    run("/api/v1/products", {"product_id": "shop", "path": str(repo)})
    run("/api/v1/products/shop/changes", {"base": "HEAD~1", "head": "HEAD", "title": "docs"})
    run("/api/v1/products/shop/releases", {"since": "HEAD~1"})
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(m.app, host="0.0.0.0", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(50):
            if server.started:
                break
            time.sleep(0.1)
        out = base / "out"; out.mkdir(); out.chmod(0o777)
        (base / "ui.py").write_text(SCRIPT)
        r = subprocess.run(["docker", "run", "--rm", "--add-host", "host.docker.internal:host-gateway", "-v", f"{base / 'ui.py'}:/ui.py:ro", "-v", f"{out}:/out",
                            "--user", "65534:65534", "-e", "HOME=/tmp", browser_image(), "python3", "/ui.py", f"http://host.docker.internal:{port}", token],
                           capture_output=True, text=True, timeout=300, check=False)
        assert r.returncode == 0, (r.stdout + r.stderr)[-2000:]
        for marker in ("PRODUCTS_OK", "RELEASES_OK", "REPLAY_OK", "PACKAGE_OK"):
            assert marker in r.stdout, r.stdout
        assert (out / "package.png").stat().st_size > 10_000
    finally:
        server.should_exit = True
        t.join(timeout=10)
        shutil.rmtree(base, ignore_errors=True)
