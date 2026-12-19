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
