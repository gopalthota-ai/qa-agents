"""Training data for fine-tuning the failure classifier."""
import json
from pathlib import Path

import pytest

from qa_core.training import (
    FailureExample,
    evaluate_classifier,
    export_classifier,
    from_datasets,
    from_labels,
    model_class,
    record_label,
    split_of,
    to_chat,
)

DATASETS = [Path("benchmarks/dev/failures")]


def test_labels_map_onto_what_the_model_may_answer():
    assert model_class("SUSPECTED_PRODUCT_DEFECT") == "PRODUCT_DEFECT" and model_class("INCONCLUSIVE") == "UNKNOWN"
    assert model_class("FLAKY") is None and model_class("TEST_DEFECT") == "TEST_DEFECT"


def test_splits_are_stable_and_the_test_split_is_never_trained_on(tmp_path):
    assert split_of("dataset:f001") == split_of("dataset:f001")
    s = export_classifier(tmp_path, from_datasets(DATASETS))
    assert s["examples"] >= 50 and all(s["by_split"][k] > 0 for k in ("train", "valid", "test"))
    ids = {k: {json.dumps(json.loads(line)["messages"][1:]) for line in (tmp_path / f"{k}.jsonl").read_text().splitlines()} for k in ("train", "test")}
    assert not ids["train"] & ids["test"]
    row = json.loads((tmp_path / "train.jsonl").read_text().splitlines()[0])
    assert row["messages"][0]["role"] == "system" and row["messages"][-1]["role"] == "assistant"
    assert json.loads(row["messages"][-1]["content"])["failure_class"] in {"PRODUCT_DEFECT", "TEST_DEFECT", "ENVIRONMENT_FAILURE", "DATA_ISSUE",
                                                                         "INFRASTRUCTURE_FAILURE", "CONTRACT_MISMATCH", "SPECIFICATION_GAP", "UNKNOWN"}


def test_training_prompt_is_exactly_what_the_classifier_sends():
    """If the classifier's prompt changes, the training data changes with it."""
    from execution.classifier import classify_with_model
    from qa_core.schemas import ExecutionResult, FailureClass, FailureClassification, StepStatus
    from qa_core.training import CLASSIFIER_SYSTEM, chat_messages

    seen = {}

    class Ctx:
        def allows(self, *_a):
            return True

        def structured(self, role, schema, system, parts, what=""):
            seen["msgs"] = chat_messages(system, parts)

    res = ExecutionResult(job_id="j", test_id="test:t.py::test_a", status=StepStatus.FAIL, message="AssertionError: boom")
    c = FailureClassification(test_id=res.test_id, job_id="j", failure_class=FailureClass.UNKNOWN, confidence=0.3)
    classify_with_model(Ctx(), c, res, "def test_a(): ...")
    ex = FailureExample(id="x", test_id=res.test_id, status="FAIL", message="AssertionError: boom", label="UNKNOWN", test_source="def test_a(): ...")
    assert to_chat(ex)["messages"][:-1] == seen["msgs"] and CLASSIFIER_SYSTEM in seen["msgs"][0]["content"]


def test_people_label_failures_and_the_latest_label_wins(tmp_path):
    record_label(tmp_path, test_id="test:a.py::t", status="FAIL", message="boom", label="TEST_DEFECT", reason="wrong fixture", by="qa lead", execution_id="e1")
    record_label(tmp_path, test_id="test:a.py::t", status="FAIL", message="boom", label="PRODUCT_DEFECT", reason="spec says 403", by="qa lead", execution_id="e1")
    with pytest.raises(ValueError):
        record_label(tmp_path, test_id="test:a.py::t", status="FAIL", message="boom", label="FLAKY", reason="", by="x")
    got = from_labels(tmp_path)
    assert [(e.label, e.origin, e.reason) for e in got] == [("PRODUCT_DEFECT", "human", "spec says 403")]


def test_evaluation_compares_answers_with_labels(tmp_path):
    export_classifier(tmp_path, [FailureExample(id=f"d{i}", test_id="t", status="FAIL", message=f"m{i}", label="TEST_DEFECT") for i in range(30)])

    class Gw:
        def structured(self, role, msgs, schema, max_repairs=1):
            return schema(failure_class="TEST_DEFECT" if "m1" in msgs[1].content else "UNKNOWN", confidence=0.5, reason="r")

    data = next(p for p in (tmp_path / f"{k}.jsonl" for k in ("test", "valid", "train")) if p.read_text().strip())
    r = evaluate_classifier(Gw(), data)
    assert r["cases"] > 0 and 0 <= r["accuracy"] <= 1


def test_docs_point_at_the_adapter_model() -> None:
    # mlx_lm's server applies the adapter only to "default_model"; naming the base repo id silently drops it
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[1] / "docs" / "models.md").read_text()
    assert "local-mlx/default_model" in doc
    assert "local-mlx/mlx-community" not in doc
