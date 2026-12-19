"""Several configured identities and seeded test data reach generated tests: the conftest gives one fixture per identity and creates
the declared data through the product's own API before the tests."""
from __future__ import annotations

import subprocess
import sys
import textwrap

from plugins._sdk.conventions import Identity, PytestConventions
from plugins._sdk.sut import ServiceConfig, identity_env
from plugins.pytest_plugin.generator import harness_conftest

APP = '''
from fastapi import FastAPI, Header, HTTPException
app = FastAPI()
TOKENS = {"Bearer tok-a": ("alice", "t1"), "Bearer tok-b": ("bob", "t2")}
PROJECTS = {}

def who(authorization):
    if authorization not in TOKENS:
        raise HTTPException(401)
    return TOKENS[authorization]

@app.post("/projects")
def create(body: dict, authorization: str = Header(default="")):
    user, tenant = who(authorization)
    pid = str(len(PROJECTS) + 1)
    PROJECTS[pid] = {"id": pid, "tenant": tenant, "name": body["name"]}
    return PROJECTS[pid]

@app.get("/projects/{pid}")
def read(pid: str, authorization: str = Header(default="")):
    _, tenant = who(authorization)
    p = PROJECTS.get(pid)
    if not p or p["tenant"] != tenant:
        raise HTTPException(404)
    return p
'''

TEST = '''
def test_owner_sees_seeded_project(client, qa_seed, qa_user_alice):
    assert client.get(f"/projects/{qa_seed['project_id']}", headers=qa_user_alice).status_code == 200

def test_other_tenant_cannot_see_it(client, qa_seed, qa_user_bob):
    assert client.get(f"/projects/{qa_seed['project_id']}", headers=qa_user_bob).status_code == 404
'''


def test_identities_and_seed_reach_generated_tests(tmp_path):
    identities = [{"name": "alice", "role": "admin", "tenant": "t1", "token": "tok-a"}, {"name": "bob", "role": "member", "tenant": "t2", "token": "tok-b"}]
    conv = PytestConventions(app_import="from app.main import app",
                             identities=[Identity(fixture=f"qa_user_{i['name']}", role=i["role"], tenant=i["tenant"]) for i in identities],
                             seed=[{"as": "alice", "call": "POST /projects", "json": {"name": "QA"}, "save": "project_id"}])
    assert conv.two_tenants() is not None                     # the two-tenant templates switch on
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "main.py").write_text(APP)
    gen = tmp_path / "tests" / "qa_generated"
    gen.mkdir(parents=True)
    (gen / "conftest.py").write_text(harness_conftest(conv))
    (gen / "test_x.py").write_text(textwrap.dedent(TEST))
    env = {**identity_env(identities, ServiceConfig(kind="fastapi", auth={"header_format": "Bearer {token}"})), "PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"}
    assert env["QA_IDENTITY_ALICE"] == "Bearer tok-a"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(gen)], check=False, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert "2 passed" in r.stdout


def test_a_failing_seed_step_fails_with_a_data_message(tmp_path):
    from execution.classifier import classify
    from qa_core.schemas import ExecutionResult, StepStatus
    conv = PytestConventions(app_import="from app.main import app", identities=[Identity(fixture="qa_user_alice")],
                             seed=[{"as": "alice", "call": "GET /projects/999"}])
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "main.py").write_text(APP)
    gen = tmp_path / "tests" / "qa_generated"
    gen.mkdir(parents=True)
    (gen / "conftest.py").write_text(harness_conftest(conv))
    (gen / "test_x.py").write_text("def test_a(client):\n    assert client\n")
    env = {"QA_IDENTITY_ALICE": "Bearer tok-a", "PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(gen)], check=False, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "seed failed at step 1" in r.stdout
    msg = next(ln for ln in r.stdout.splitlines() if "seed failed" in ln)
    assert classify(ExecutionResult(job_id="j", test_id="t", status=StepStatus.ERROR, message=msg), generated=True, policy_test=False).failure_class.value == "DATA_ISSUE"


def test_the_same_generated_tests_run_against_the_started_service(tmp_path):
    """Service level: the conftest's client and seed talk HTTP to the running product instead of calling it in-process."""
    import socket
    import time

    identities = [{"name": "alice", "role": "admin", "tenant": "t1", "token": "tok-a"}, {"name": "bob", "role": "member", "tenant": "t2", "token": "tok-b"}]
    conv = PytestConventions(app_import="from app.main import app",
                             identities=[Identity(fixture=f"qa_user_{i['name']}", role=i["role"], tenant=i["tenant"]) for i in identities],
                             seed=[{"as": "alice", "call": "POST /projects", "json": {"name": "QA"}, "save": "project_id"}])
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "main.py").write_text(APP)
    gen = tmp_path / "tests" / "qa_generated"
    gen.mkdir(parents=True)
    (gen / "conftest.py").write_text(harness_conftest(conv))
    (gen / "test_x.py").write_text(textwrap.dedent(TEST))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=tmp_path,
                              env={"PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        env = {**identity_env(identities, ServiceConfig(kind="fastapi", auth={"header_format": "Bearer {token}"})), "PATH": "/usr/bin:/bin",
               "PYTHONPATH": str(tmp_path / "nonexistent"),         # the app is NOT importable: only HTTP can reach it
               "QA_TEST_LEVEL": "service", "QA_BASE_URL": f"http://127.0.0.1:{port}"}
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(gen)], check=False, cwd=tmp_path / "tests", env=env,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        assert "2 passed" in r.stdout
    finally:
        server.terminate()
        server.wait(timeout=10)
