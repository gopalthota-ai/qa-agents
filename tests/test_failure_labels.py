"""Labelling a run's failures: the shared core, the `qa models failures/label` commands and the REST endpoints the web UI uses."""
from __future__ import annotations

import importlib
import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from qa_core.schemas import ExecutionReport, ExecutionResult, StepStatus
from qa_core.schemas.automation import FailureClass, FailureClassification
from qa_core.training import LabelError, from_labels, label_failure, labels_for, run_failures


def _run(workspace, product="shop"):
    rep = ExecutionReport(product_id=product, package_run_id=None, environment_id="test-01", profile="quick", mode="skeleton", results=[
        ExecutionResult(job_id="j", test_id="test:t.py::ok", status=StepStatus.PASS),
        ExecutionResult(job_id="j", test_id="test:t.py::bad", status=StepStatus.FAIL, message="assert 500 == 200"),
        ExecutionResult(job_id="j", test_id="test:t.py::err", status=StepStatus.ERROR, message="ConnectionRefusedError")],
        classifications=[FailureClassification(test_id="test:t.py::bad", job_id="j", failure_class=FailureClass.PRODUCT_DEFECT, confidence=0.6)])
    out = workspace / "products" / product / "executions"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{rep.id}.json").write_text(rep.model_dump_json())
    return rep.id


def test_failures_and_labels(tmp_path):
    ex = _run(tmp_path)
    rows = run_failures(tmp_path, "shop", ex)
    assert [r["test_id"] for r in rows] == ["test:t.py::bad", "test:t.py::err"]          # passing tests are not listed
    assert rows[0]["classifier"] == "PRODUCT_DEFECT" and rows[0]["label"] is None

    label_failure(tmp_path, "shop", ex, "test:t.py::bad", "test_defect", "the test expects 200 for an invalid order", "dana")
    label_failure(tmp_path, "shop", ex, "test:t.py::bad", "PRODUCT_DEFECT", "spec says 200; the server crashed", "dana")
    assert labels_for(tmp_path, ex)["test:t.py::bad"]["label"] == "PRODUCT_DEFECT"     # the latest label wins
    assert [e.label for e in from_labels(tmp_path)] == ["PRODUCT_DEFECT"]

    for args, msg in [(("test:t.py::ok", "TEST_DEFECT", "x"), "did not fail"), (("test:nope", "TEST_DEFECT", "x"), "is not in"),
                      (("test:t.py::err", "FLAKY", "x"), "label must be one of"), (("test:t.py::err", "UNKNOWN", "  "), "reason is required")]:
        with pytest.raises(LabelError, match=msg):
            label_failure(tmp_path, "shop", ex, *args, "dana")
    for product, execution in [("../x", ex), ("shop", "exec_nope"), ("shop", "../../etc")]:
        with pytest.raises(LabelError):
            run_failures(tmp_path, product, execution)


def test_cli_failures_and_label(tmp_path, monkeypatch):
    import apps.cli.main as cli

    monkeypatch.setattr(cli, "WORKSPACE", tmp_path)
    ex = _run(tmp_path)
    r = CliRunner().invoke(cli.app, ["models", "failures", "shop", ex], env={"COLUMNS": "200"})
    assert r.exit_code == 0 and "test:t.py::bad" in r.output and "PRODUCT_DEFECT" in r.output and "test:t.py::ok" not in r.output
    r = CliRunner().invoke(cli.app, ["models", "label", "shop", ex, "test:t.py::err", "environment_failure", "--reason", "app not started", "--by", "dana"])
    assert r.exit_code == 0 and "ENVIRONMENT_FAILURE" in r.output
    r = CliRunner().invoke(cli.app, ["models", "failures", "shop", ex, "--unlabelled"], env={"COLUMNS": "200"})
    assert "test:t.py::bad" in r.output and "test:t.py::err" not in r.output
    assert CliRunner().invoke(cli.app, ["models", "failures", "shop", "exec_missing"]).exit_code == 2


def test_api_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_API_ROOT", str(tmp_path / "server"))
    import apps.api.main as m

    m = importlib.reload(m)
    admin, viewer, other = m.tokens.create("acme", "dana", "admin"), m.tokens.create("acme", "vic", "viewer"), m.tokens.create("globex", "lee", "member")
    ex = _run(m.workspace_dir(m.ROOT, "acme"))
    c = TestClient(m.app)
    url = f"/api/v1/products/shop/executions/{ex}/labels"
    h = lambda t: {"Authorization": f"Bearer {t}"}

    got = c.get(url, headers=h(admin)).json()
    assert got["labels"] == {} and "CONTRACT_MISMATCH" in got["classes"] and "FLAKY" not in got["classes"]
    body = {"test_id": "test:t.py::bad", "label": "TEST_DEFECT", "reason": "fixture order was missing"}
    assert c.post(url, json=body, headers=h(viewer)).status_code == 403                      # viewers can't label
    assert c.post(url, json=body, headers=h(other)).status_code == 404                       # another workspace can't see the run
    r = c.post(url, json=body | {"by": "someone else"}, headers=h(admin))
    assert r.status_code == 200 and r.json()["by"] == "dana"                                 # attributed to the token, not the request
    assert c.get(url, headers=h(admin)).json()["labels"]["test:t.py::bad"]["label"] == "TEST_DEFECT"
    assert c.post(url, json=body | {"label": "FLAKY"}, headers=h(admin)).status_code == 400
    assert c.post(url, json=body | {"test_id": "test:t.py::ok"}, headers=h(admin)).status_code == 400
    assert c.get("/api/v1/products/shop/executions/exec_nope/labels", headers=h(admin)).status_code == 404
    line = json.loads((m.workspace_dir(m.ROOT, "acme") / "training" / "failure-labels.jsonl").read_text().splitlines()[-1])
    assert line["execution_id"] == ex and line["by"] == "dana"


FILE = '''import pytest


def test_ok(client):
    assert client.get("/a").status_code == 200


def test_bad(client):
    r = client.post("/orders", json={})
    assert r.status_code == 201


class TestX:
    def test_m(self):
        assert 1
'''


def test_source_helpers():
    from qa_core.training import failing_test_source, function_source, test_file_of

    assert test_file_of("test:tests/t.py::test_bad @service") == "tests/t.py" and test_file_of("contract:schemathesis::GET /x") is None
    bad = function_source(FILE, "test:tests/t.py::test_bad")
    assert bad.startswith("def test_bad") and "201" in bad and "test_ok" not in bad
    assert function_source(FILE, "test:tests/t.py::TestX::test_m").strip().startswith("def test_m")
    assert function_source(FILE, "test:tests/t.py::test_bad[case1] @service").startswith("def test_bad")
    assert failing_test_source(FILE, "test:tests/t.py::missing") == FILE          # function not found: the file's start
    assert failing_test_source(None, "test:tests/t.py::test_bad") is None


def test_run_records_failure_source(tmp_path):
    from plugins._sdk.protocol import Bundle
    from qa_core.orchestration.automation_workflow import _failure_source

    b = Bundle(files={"tests/qa_generated/test_generated.py": FILE})
    assert _failure_source(b, None, "test:tests/qa_generated/test_generated.py::test_bad", True).startswith("def test_bad")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_repo.py").write_text(FILE)
    assert "201" in _failure_source(b, tmp_path, "test:tests/test_repo.py::test_bad", False)
    (tmp_path.parent / "secret.py").write_text("def test_bad(): pass\n")
    assert _failure_source(b, tmp_path, "test:../secret.py::test_bad", False) is None   # never outside the repository
    assert _failure_source(b, tmp_path, "contract:schemathesis::GET /x", False) is None


def test_label_keeps_source_from_the_run(tmp_path):
    from qa_core.training import from_labels, to_chat

    ex = _run(tmp_path)
    p = tmp_path / "products" / "shop" / "executions" / f"{ex}.json"
    rep = ExecutionReport.model_validate_json(p.read_text())
    rep.classifications[0].test_source = "def test_bad(client):\n    assert client.get('/x').status_code == 200\n"
    p.write_text(rep.model_dump_json())
    rec = label_failure(tmp_path, "shop", ex, "test:t.py::bad", "TEST_DEFECT", "expects 200 for an invalid order", "dana")
    assert rec["source_origin"] == "run" and rec["test_source"].startswith("def test_bad")
    prompt = "\n".join(m["content"] for m in to_chat(from_labels(tmp_path)[0])["messages"] if m["role"] == "user")
    assert "TEST SOURCE" in prompt and "def test_bad" in prompt


def test_label_reads_older_runs_from_git(tmp_path):
    import subprocess

    import yaml

    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text(FILE)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@qa", "-c", "user.name=t", *a], check=True, capture_output=True, text=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "a")
    sha = git("rev-parse", "HEAD").stdout.strip()
    (repo / "tests" / "test_a.py").write_text("def test_bad():\n    assert 'changed later'\n")       # the run used the earlier commit
    git("commit", "-qam", "b")

    ws = tmp_path / "ws"
    (ws / "kernel" / "evidence" / "manifests").mkdir(parents=True)
    (ws / "kernel" / "evidence" / "manifests" / "j.json").write_text(json.dumps({"repository_commits": {"repo": sha}}))
    (ws / "products.yaml").write_text(yaml.safe_dump({"shop": {"repo_root": str(repo)}}))
    rep = ExecutionReport(product_id="shop", package_run_id=None, environment_id="test-01", profile="quick", mode="full", results=[
        ExecutionResult(job_id="j", test_id="test:tests/test_a.py::test_bad", status=StepStatus.FAIL, message="assert 422 == 201"),
        ExecutionResult(job_id="j", test_id="test:tests/qa_generated/test_g.py::test_x", status=StepStatus.FAIL, message="boom")],
        bundles=[{"plugin_id": "pytest", "mode": "full", "files": ["tests/qa_generated/test_g.py"], "validation_ok": True}])
    (ws / "products" / "shop" / "executions").mkdir(parents=True)
    (ws / "products" / "shop" / "executions" / f"{rep.id}.json").write_text(rep.model_dump_json())

    rec = label_failure(ws, "shop", rep.id, "test:tests/test_a.py::test_bad", "TEST_DEFECT", "empty body is invalid", "dana")
    assert rec["source_origin"] == f"git {sha[:12]}" and "201" in rec["test_source"] and "changed later" not in rec["test_source"]
    rec = label_failure(ws, "shop", rep.id, "test:tests/qa_generated/test_g.py::test_x", "UNKNOWN", "can't tell", "dana")
    assert rec["test_source"] is None and "generated" in rec["source_origin"]
