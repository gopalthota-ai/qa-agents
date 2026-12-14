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
