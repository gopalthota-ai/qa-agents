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
    assert "AsyncClient(transport=ASGITransport(app=app), base_url='http://t')" in out and out.startswith("from httpx import ASGITransport\n")


def test_generated_file_brings_its_own_client_fixture_when_the_project_has_none(tmp_path):
    from plugins._sdk.conventions import PytestConventions, find_asgi_app
    from plugins.pytest_plugin.generator import render_file
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    assert find_asgi_app(tmp_path) == "from app.main import app"
    out = render_file(["def test_a(client):\n    assert client.get('/').status_code < 500\n"], PytestConventions(app_import="from app.main import app"), False)
    assert "def client():" in out and "return TestClient(app)" in out and "import pytest" in out
    compile(out, "t.py", "exec")


def test_configured_test_token_becomes_the_generated_tests_identity():
    from plugins._sdk.conventions import Identity, PytestConventions
    from plugins.pytest_plugin.generator import TEST_USER_FIXTURE, render_file
    conv = PytestConventions(app_import="from app.main import app", identities=[Identity(fixture=TEST_USER_FIXTURE)])
    out = render_file([f"def test_a(client, {TEST_USER_FIXTURE}):\n    assert client.get('/x', headers={TEST_USER_FIXTURE}).status_code == 200\n"], conv, False)
    assert f"def {TEST_USER_FIXTURE}():" in out and "QA_AUTH_HEADER_VALUE" in out and "pytest.skip" in out
    compile(out, "t.py", "exec")
