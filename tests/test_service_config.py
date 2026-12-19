"""Running a real product in the sandbox: a backend in a subfolder, a start command that migrates first, a test token from an
external identity provider, and connection-string dependencies."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from plugins._sdk.stubs import dependency_env
from plugins._sdk.sut import auth_env, detect_service, dockerfile_for, from_config, login_shell, service_root


def test_subfolder_backend_is_detected_with_its_own_root(tmp_path):
    (tmp_path / "backend/app").mkdir(parents=True)
    (tmp_path / "backend/pyproject.toml").write_text('[project]\nname="x"\nrequires-python=">=3.12"\ndependencies=["fastapi"]\n')
    (tmp_path / "backend/app/__init__.py").write_text("")
    (tmp_path / "backend/app/main.py").write_text('from fastapi import FastAPI\napp = FastAPI()\n@app.get("/health")\ndef h(): return {}\n')
    sc = detect_service(tmp_path)
    assert sc.root == "backend" and sc.app == "app.main:app" and sc.health_path == "/health" and sc.python == "3.12"
    assert service_root(sc, tmp_path) == (tmp_path / "backend").resolve()
    assert "fastapi" in dockerfile_for(sc, service_root(sc, tmp_path))


def test_root_outside_the_repo_is_refused(tmp_path):
    with pytest.raises(ValueError):
        service_root(from_config({"kind": "fastapi", "app": "a:b", "root": "../elsewhere"}), tmp_path)


def test_custom_start_command_replaces_the_default_server(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=["fastapi"]\n')
    sc = from_config({"kind": "fastapi", "app": "app.main:app", "command": ["sh", "-c", "alembic upgrade head && uvicorn app.main:app"]})
    df = dockerfile_for(sc, tmp_path)
    assert 'CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app"]' in df and 'CMD ["uvicorn"' not in df


def test_static_test_token_is_exported_and_survives_the_login_step():
    env = auth_env(from_config({"kind": "fastapi", "app": "a:b", "auth": {"token": "t0k", "header_format": "Bearer {token}"}}))
    assert env["QA_AUTH_HEADER_VALUE"] == "Bearer t0k" and env["QA_AUTH_LOGIN_PATH"] == ""
    # no login path: the login step keeps the preset value instead of blanking it
    out = subprocess.run(["sh", "-c", f"{login_shell(sys.executable)}; printf %s \"$QA_AUTH_HEADER_VALUE\""], capture_output=True, text=True,
                         env={**os.environ, **env}, check=True).stdout
    assert out == "Bearer t0k"


def test_connection_string_dependencies():
    deps = [{"name": "db", "kind": "db", "port": 5432, "env": "DATABASE_URL", "url": "postgresql+asyncpg://qa:qa@{host}/qa"},
            {"name": "llm", "kind": "llm", "port": 9000, "env": "LLM_BASE_URL"}]
    env = dependency_env(deps)
    assert env == {"DATABASE_URL": "postgresql+asyncpg://qa:qa@db:5432/qa", "LLM_BASE_URL": "http://llm:9000"}
    assert dependency_env(deps, {"db": "toxi:15432"})["DATABASE_URL"] == "postgresql+asyncpg://qa:qa@toxi:15432/qa"
    json.dumps(env)


def test_model_written_tests_import_from_the_project_root():
    from qa_core.orchestration.automation_workflow import _normalize_llm_test, _test_names
    src = "import pytest\nfrom backend.app.main import app\nimport backend.app.db as db\n\nclass TestUsers:\n    @pytest.mark.asyncio\n    async def test_a(self):\n        pass\n\ndef test_b():\n    pass\n"
    path, out = _normalize_llm_test("backend/tests/test_admin_users.py", src, "TC-9", {"project_root": "backend", "test_root": "backend/tests"})
    assert path == "backend/tests/qa_generated/test_admin_users.py"
    assert "from app.main import app" in out and "import app.db as db" in out and "backend." not in out
    assert _test_names(out) == ["TestUsers::test_a", "test_b"]
    path, out2 = _normalize_llm_test("../evil.py", src, "TC-9", {"project_root": "", "test_root": "tests"})
    assert path == "tests/qa_generated/test_llm_tc_9.py" and out2 == src


def test_model_written_tests_use_the_supported_httpx_client():
    from qa_core.orchestration.automation_workflow import _normalize_llm_test
    _, out = _normalize_llm_test("tests/test_x.py", "from httpx import AsyncClient\nasync def test_a():\n    async with AsyncClient(app=app, base_url='http://t') as c:\n        pass\n", "TC-1", {"test_root": "tests"})
    assert "AsyncClient(transport=ASGITransport(app=app), base_url='http://t', headers=_qa_auth_headers())" in out and out.startswith("from httpx import ASGITransport\n")


def test_generated_file_brings_its_own_client_fixture_when_the_project_has_none(tmp_path):
    from plugins._sdk.conventions import PytestConventions, find_asgi_app
    from plugins.pytest_plugin.generator import render_file
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    assert find_asgi_app(tmp_path) == "from app.main import app"
    from plugins.pytest_plugin.generator import harness_conftest
    conv = PytestConventions(app_import="from app.main import app")
    out = harness_conftest(conv)
    assert "def client():" in out and "yield TestClient(app, raise_server_exceptions=False)" in out and "QA_TEST_LEVEL" in out and "import pytest" in out
    compile(out, "conftest.py", "exec")
    assert "def client" not in render_file(["def test_a(client):\n    assert client.get('/').status_code < 500\n"], conv, False)


def test_configured_test_token_becomes_the_generated_tests_identity():
    from plugins._sdk.conventions import Identity, PytestConventions
    from plugins.pytest_plugin.generator import TEST_USER_FIXTURE, render_file
    conv = PytestConventions(app_import="from app.main import app", identities=[Identity(fixture=TEST_USER_FIXTURE)])
    from plugins.pytest_plugin.generator import harness_conftest
    out = harness_conftest(conv)
    assert f"def {TEST_USER_FIXTURE}():" in out and "QA_AUTH_HEADER_VALUE" in out and "pytest.skip" in out
    compile(out, "conftest.py", "exec")
    assert render_file(["def test_a(client):\n    assert True\n"], conv, False).count("def ") >= 1


def test_model_written_clients_act_as_the_test_user_except_anonymous_tests():
    from qa_core.orchestration.automation_workflow import _normalize_llm_test
    src = ("from fastapi.testclient import TestClient\nfrom app.main import app\n\nclass TestX:\n"
           "    def test_missing_query(self):\n        client = TestClient(app)\n        assert client.get('/x').status_code == 422\n\n"
           "    def test_unauthenticated(self):\n        client = TestClient(app)\n        assert client.get('/x').status_code == 401\n")
    _, out = _normalize_llm_test("tests/test_x.py", src, "TC-1", {"test_root": "tests"})
    assert out.count("TestClient(app, headers=_qa_auth_headers())") == 1 and out.count("TestClient(app)\n") == 1
    assert out.index("def _qa_auth_headers") < out.index("class TestX")
    compile(out, "t.py", "exec")


def test_async_sqlalchemy_projects_get_an_unpooled_harness():
    from plugins._sdk.conventions import PytestConventions
    from plugins.pytest_plugin.generator import harness_conftest
    assert harness_conftest(PytestConventions(requirements=["sqlalchemy[asyncio]>=2.0.0", "asyncpg>=0.30.0"]))
    assert harness_conftest(PytestConventions(requirements=["fastapi", "sqlalchemy>=2"])) is None


def test_classifier_decides_test_setup_mistakes_on_evidence_not_on_status_codes():
    from execution.classifier import Evidence, classify
    from qa_core.schemas import ExecutionResult, StepStatus
    def c(msg, ev=None, generated=True):
        return classify(ExecutionResult(job_id="j", test_id="t", status=StepStatus.FAIL, message=msg), generated=generated, policy_test=False, evidence=ev)
    anon = Evidence(test_source="def test_x(client):\n    assert client.get('/x').status_code == 422\n")
    with_id = Evidence(test_source="def test_x(client, qa_test_user):\n    assert client.get('/x', headers=qa_test_user).status_code == 200\n", identity_valid=True)
    r = c("assert 401 == 422", anon)
    assert r.failure_class.value == "TEST_DEFECT" and r.confirmed and r.evidence
    assert c("assert 401 == 200", with_id).failure_class.value == "SUSPECTED_PRODUCT_DEFECT"      # a valid identity rejected is not a test mistake
    assert c("assert 401 == 422").failure_class.value == "INCONCLUSIVE"                             # no source: no guess
    fresh = Evidence(test_source="def test_x(client, qa_test_user):\n    r = client.post('/cancel', headers=qa_test_user)\n    assert r.status_code == 200\n", fresh_data=True)
    d = c('AssertionError: {"detail":"No active subscription to cancel"}', fresh)
    assert d.failure_class.value == "DATA_ISSUE" and d.confirmed
    assert c("RuntimeError: Event loop is closed", generated=False).failure_class.value == "TEST_DEFECT"
    assert c("assert 403 == 401").failure_class.value == "UNKNOWN"          # an unexpected 403 for an anonymous request stays for review


def test_killed_fuzz_run_still_reports_each_operation():
    from plugins.schemathesis_plugin.plugin import _from_progress
    from qa_core.schemas import ExecutionJob
    log = "GET /api/a .                [ 10%]\nGET /api/b F                [ 20%]\nGET /api/admin/activity Killed\n"
    job = ExecutionJob(workspace_id="w", product_id="p", plugin_id="schemathesis", environment_id="e", image="i", command=["true"])
    rs = {r.test_id.split("::")[1]: r for r in _from_progress(job, log, [])}
    assert rs["GET /api/a"].status.value == "PASS" and rs["GET /api/b"].status.value == "FAIL"
    assert "killed while testing" in rs["GET /api/admin/activity"].message


def test_model_written_tests_do_not_import_fixtures_from_conftest():
    from qa_core.orchestration.automation_workflow import _normalize_llm_test
    _, out = _normalize_llm_test("tests/test_x.py", "from tests.conftest import client\nfrom conftest import qa_test_user\n\ndef test_a(client):\n    assert client\n", "TC-1", {"test_root": "tests"})
    assert "conftest" not in out and "def test_a(client)" in out


def test_signed_endpoints_get_a_forged_signature_test():
    from plugins._sdk.conventions import PytestConventions
    from plugins.pytest_plugin import generator as g
    case = {"id": "TC-1", "title": "R: the secret is not configured → It is rejected (fail closed)", "capability_id": "api_security",
            "preconditions": ["the secret is not configured"], "requirement_text": "Webhooks must be rejected unless the x-acme-signature header matches."}
    ep = {"id": "endpoint:POST /hooks", "method": "POST", "path": "/hooks", "path_params": [], "body_model": None}
    fn, src, _ = g.gen_case(case, ep, [ep], PytestConventions(), "full")
    assert fn.startswith("test_") and "fails_closed" in fn and '"x-acme-signature": "qa-forged-signature"' in src
    compile(src, "t.py", "exec")


def test_requirement_subject_decides_the_first_endpoint():
    from qa_core.requirements import subject_first
    nodes = ["endpoint:POST /api/payments/confirm", "symbol:x", "endpoint:POST /api/payments/webhook"]
    assert subject_first("Payment webhooks must be rejected unless the signature matches.", nodes)[0] == "endpoint:POST /api/payments/webhook"
    assert subject_first("Processing the same webhook event twice must not change anything.", nodes)[0] == "endpoint:POST /api/payments/webhook"
    assert subject_first("A user can subscribe; it becomes active after the signature is confirmed.", nodes) == nodes
