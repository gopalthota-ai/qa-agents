"""Training data for fine-tuning local models on qa-agents' own work, starting with the failure classifier.

Each example is the exact conversation the classifier role sends at run time (same system prompt, same untrusted
wrapping) followed by the answer it should give. Sources, most trustworthy first:

1. failure labels people recorded (`qa models label`), stored in the workspace,
2. labelled failure datasets (benchmarks/*/failures),
3. optionally, run classifications the evidence confirmed (rules, not model opinions).

Examples are split by a stable hash of their id into train / valid / test, so a case never moves between splits
and the test split is never trained on.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

# what the classifier role may answer (execution/classifier.py), and how the richer run-time classes map onto it
MODEL_CLASSES = ("PRODUCT_DEFECT", "TEST_DEFECT", "ENVIRONMENT_FAILURE", "DATA_ISSUE", "INFRASTRUCTURE_FAILURE",
                 "CONTRACT_MISMATCH", "SPECIFICATION_GAP", "UNKNOWN")
TO_MODEL_CLASS = {"SUSPECTED_PRODUCT_DEFECT": "PRODUCT_DEFECT", "INCONCLUSIVE": "UNKNOWN"}
WHY = {
    "PRODUCT_DEFECT": "The assertion encodes required behaviour and the product violated it.",
    "TEST_DEFECT": "The failure comes from the test itself (its setup, inputs or expectations), not from the product.",
    "ENVIRONMENT_FAILURE": "The environment the test ran in was not working (a dependency or service was unavailable).",
    "DATA_ISSUE": "The data the test relied on was missing or not in the expected state.",
    "INFRASTRUCTURE_FAILURE": "The runner or sandbox failed (resources, timeouts, container problems), not the code under test.",
    "CONTRACT_MISMATCH": "The product's behaviour differs from its documented contract (API spec or schema).",
    "SPECIFICATION_GAP": "The requirement does not say what should happen here, so neither side can be judged wrong.",
    "UNKNOWN": "The message and source do not establish a cause; more evidence is needed.",
}
SPLITS = (("test", 0.2), ("valid", 0.1), ("train", 0.7))


@dataclass
class FailureExample:
    id: str
    test_id: str
    status: str
    message: str
    label: str
    reason: str = ""
    test_source: str | None = None
    origin: str = "dataset"           # human | dataset | run


def model_class(label: str) -> str | None:
    label = TO_MODEL_CLASS.get(label, label)
    return label if label in MODEL_CLASSES else None     # FLAKY and others are decided by reruns, never by the model


def split_of(example_id: str) -> str:
    x = int(hashlib.sha256(example_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    edge = 0.0
    for name, share in SPLITS:
        edge += share
        if x < edge:
            return name
    return "train"


# -- the classifier's prompt, shared with execution/classifier.py so training and use never drift ----------------
CLASSIFIER_SYSTEM = ("Role: Failure classifier. Given a failing test's message and (optional) source, choose one of PRODUCT_DEFECT, TEST_DEFECT, ENVIRONMENT_FAILURE, "
                     "DATA_ISSUE, INFRASTRUCTURE_FAILURE, CONTRACT_MISMATCH, SPECIFICATION_GAP, UNKNOWN. PRODUCT_DEFECT only when the assertion encodes required behaviour and "
                     "the product violated it. SPECIFICATION_GAP when the requirement does not say what should happen. Prefer UNKNOWN to a guess.")


SOURCE_LIMIT = 4000   # the classifier prompt keeps at most this much test source


def test_file_of(test_id: str) -> str | None:
    """The file a test id points at (`test:<path>::<name>`, with or without a level suffix); None for ids that are not files."""
    if not test_id.startswith("test:"):
        return None
    path = test_id[len("test:"):].split(" @", 1)[0].split("::", 1)[0].strip()
    return path or None


def function_source(file_text: str, test_id: str) -> str | None:
    """Source of one Python test function (or method) in a file, by the last part of its test id; None when it isn't found."""
    name = test_id.split(" @", 1)[0].split("::")[-1].split("[")[0].strip()
    if not name:
        return None
    lines = file_text.splitlines()
    for i, ln in enumerate(lines):
        m = re.match(r"(\s*)(?:async\s+)?def " + re.escape(name) + r"\b", ln)
        if m:
            indent = len(m.group(1))
            body = [ln]
            for nxt in lines[i + 1:]:
                if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent and not nxt.lstrip().startswith((")", "]", "}")):
                    break
                body.append(nxt)
            return "\n".join(body)
    return None


def failing_test_source(file_text: str | None, test_id: str) -> str | None:
    """What the classifier sees of a failed test: its function when it can be found, else the start of its file."""
    if not file_text:
        return None
    return (function_source(file_text, test_id) or file_text)[:SOURCE_LIMIT]


def classifier_parts(test_id: str, status: str, message: str, test_source: str | None) -> list[tuple[str, bool]]:
    parts = [(f"TEST: {test_id}\nSTATUS: {status}\nMESSAGE:\n{message[:3000]}", True)]
    if test_source:
        parts.append((f"TEST SOURCE:\n{test_source[:SOURCE_LIMIT]}", True))
    return parts


def chat_messages(system: str, parts: list[tuple[str, bool]]) -> list[dict[str, str]]:
    """The messages exactly as the gateway sends them: base system prompt plus role prompt, untrusted parts wrapped."""
    from agents.base import SYSTEM_BASE
    from qa_core.model_gateway import wrap_untrusted
    return [{"role": "system", "content": SYSTEM_BASE + "\n" + system},
            *({"role": "user", "content": wrap_untrusted(t) if u else t} for t, u in parts)]


def to_chat(ex: FailureExample) -> dict[str, Any]:
    answer = {"failure_class": ex.label, "confidence": 0.35 if ex.label == "UNKNOWN" else 0.85, "reason": ex.reason or WHY[ex.label]}
    msgs = chat_messages(CLASSIFIER_SYSTEM, classifier_parts(ex.test_id, ex.status, ex.message, ex.test_source))
    return {"messages": [*msgs, {"role": "assistant", "content": json.dumps(answer)}]}


# -- sources ------------------------------------------------------------------------------------------------------
class LabelError(ValueError):
    """A label that can't be recorded: unknown run or test, a test that didn't fail, or a label outside MODEL_CLASSES."""


def labels_file(workspace: Path) -> Path:
    return workspace / "training" / "failure-labels.jsonl"


def record_label(workspace: Path, *, test_id: str, status: str, message: str, label: str, reason: str, by: str,
                 test_source: str | None = None, execution_id: str | None = None, source_origin: str | None = None) -> dict[str, Any]:
    if model_class(label) is None:
        raise LabelError(f"label must be one of {', '.join(MODEL_CLASSES)} (or SUSPECTED_PRODUCT_DEFECT / INCONCLUSIVE)")
    rec = {"id": f"human:{execution_id or '-'}:{test_id}", "test_id": test_id, "status": status, "message": message, "label": label,
           "reason": reason, "by": by, "test_source": test_source, "source_origin": source_origin, "execution_id": execution_id, "at": datetime.now(UTC).isoformat()}
    f = labels_file(workspace)
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as fh:
        fh.write(json.dumps(rec) + "\n")
    return rec


_PRODUCT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EXEC_ID = re.compile(r"^exec_[A-Za-z0-9]+$")
FAILED = ("FAIL", "ERROR")


def find_report(workspace: Path, product: str, execution: str) -> tuple[Path, Any]:
    """The stored ExecutionReport for one run of one product."""
    from qa_core.schemas import ExecutionReport

    if not _PRODUCT_ID.match(product) or not _EXEC_ID.match(execution):
        raise LabelError("bad product or execution id")
    base = workspace / "products" / product
    hit = next(iter(base.rglob(f"{execution}.json")), None) if base.is_dir() else None
    if hit is None:
        raise LabelError(f"execution {execution} not found for {product}")
    return hit, ExecutionReport.model_validate_json(hit.read_text())


def labels_for(workspace: Path, execution: str) -> dict[str, dict[str, Any]]:
    """The latest label per test for one run."""
    f = labels_file(workspace)
    out: dict[str, dict[str, Any]] = {}
    for line in (f.read_text().splitlines() if f.exists() else []):
        if line.strip():
            r = json.loads(line)
            if r.get("execution_id") == execution:
                out[r["test_id"]] = r
    return out


def run_failures(workspace: Path, product: str, execution: str) -> list[dict[str, Any]]:
    """The failed tests of a run, with what the classifier said and any label already recorded."""
    _, rep = find_report(workspace, product, execution)
    cls = {c.test_id: c for c in rep.classifications}
    labels = labels_for(workspace, execution)
    out = []
    for r in rep.results:
        if str(getattr(r.status, "value", r.status)) not in FAILED:
            continue
        c, lab = cls.get(r.test_id), labels.get(r.test_id)
        out.append({"test_id": r.test_id, "status": str(getattr(r.status, "value", r.status)), "message": r.message or "",
                    "classifier": c.failure_class.value if c else None, "confirmed": bool(c and c.confirmed), "source": c.source if c else None,
                    "label": lab["label"] if lab else None, "reason": lab["reason"] if lab else None, "by": lab["by"] if lab else None})
    return out


def _source_from_git(workspace: Path, product: str, rep: Any, res: Any) -> tuple[str | None, str]:
    """For runs recorded before test source was kept: an existing repository test, read at the commit the run used.
    Generated tests were never stored, so they have none."""
    rel = test_file_of(res.test_id)
    if not rel:
        return None, "not a test file"
    if any(rel == f or rel.endswith("/" + f) or f.endswith("/" + rel) for b in rep.bundles for f in b.files):
        return None, "generated test, not kept by this run"
    man = workspace / "kernel" / "evidence" / "manifests" / f"{res.job_id}.json"
    prods_file = workspace / "products.yaml"
    try:
        commit = next(iter((json.loads(man.read_text()).get("repository_commits") or {}).values()), None)
        root = ((yaml.safe_load(prods_file.read_text()) or {}).get(product) or {}).get("repo_root")
    except (OSError, ValueError, yaml.YAMLError):
        return None, "run manifest or product not found"
    if not commit or not root or not re.fullmatch(r"[0-9a-f]{7,64}", commit) or rel.startswith(("-", "/")) or ".." in rel.split("/"):
        return None, "run commit or repository unknown"
    import subprocess

    r = subprocess.run(["git", "-C", root, "show", f"{commit}:{rel}"], capture_output=True, text=True, timeout=30, check=False)
    if r.returncode != 0:
        return None, f"{rel} not found at {commit[:12]}"
    return failing_test_source(r.stdout, res.test_id), f"git {commit[:12]}"


def label_failure(workspace: Path, product: str, execution: str, test_id: str, label: str, reason: str, by: str) -> dict[str, Any]:
    """Record what really caused one failed test of a stored run, with the test's source as the classifier saw it."""
    _, rep = find_report(workspace, product, execution)
    res = next((r for r in rep.results if r.test_id == test_id), None)
    if res is None:
        raise LabelError(f"{test_id} is not in {execution}")
    status = str(getattr(res.status, "value", res.status))
    if status not in FAILED:
        raise LabelError(f"{test_id} did not fail in {execution} (status {status})")
    if not reason.strip():
        raise LabelError("a reason is required: the fact that decides the cause")
    c = next((c for c in rep.classifications if c.test_id == test_id), None)
    if c is not None and c.test_source:
        src, origin = c.test_source, "run"
    else:
        src, origin = _source_from_git(workspace, product, rep, res)
    rec = record_label(workspace, test_id=test_id, status=status, message=res.message or "", label=label.strip().upper(),
                       reason=reason.strip(), by=by.strip(), execution_id=execution, test_source=src, source_origin=origin)
    return rec


def from_labels(workspace: Path) -> list[FailureExample]:
    f = labels_file(workspace)
    latest: dict[str, dict[str, Any]] = {}
    for line in (f.read_text().splitlines() if f.exists() else []):
        if line.strip():
            r = json.loads(line)
            latest[r["id"]] = r                       # a later label for the same failure replaces the earlier one
    out = []
    for r in latest.values():
        lab = model_class(r["label"])
        if lab:
            out.append(FailureExample(id=r["id"], test_id=r["test_id"], status=r.get("status", "FAIL"), message=r["message"], label=lab,
                                      reason=r.get("reason", ""), test_source=r.get("test_source"), origin="human"))
    return out


def from_datasets(folders: Iterable[Path]) -> list[FailureExample]:
    out = []
    for folder in folders:
        for p in sorted(Path(folder).glob("*.yaml")):
            for c in (yaml.safe_load(p.read_text()) or {}).get("cases", []):
                lab = model_class(c["expected"])
                if lab:
                    out.append(FailureExample(id=f"dataset:{c['id']}", test_id=c.get("test_id", "test:tests/test_x.py::test_x"), status=c.get("status", "FAIL"),
                                              message=c["message"], label=lab, reason=c.get("reason", ""), test_source=c.get("test_source")))
    return out


def from_runs(workspace: Path) -> list[FailureExample]:
    """Classifications the evidence confirmed, made by rules or people (never a model's own opinion)."""
    from qa_core.schemas import ExecutionReport
    out = []
    for p in sorted((workspace / "products").glob("*/executions/exec_*.json")):
        try:
            rep = ExecutionReport.model_validate_json(p.read_text())
        except ValueError:
            continue
        msgs = {r.test_id: (r.status, r.message) for r in rep.results}
        for c in rep.classifications:
            lab = model_class(c.failure_class.value)
            if not lab or not c.confirmed or c.source == "model" or c.test_id not in msgs or not msgs[c.test_id][1]:
                continue
            status, message = msgs[c.test_id]
            out.append(FailureExample(id=f"run:{rep.id}:{c.test_id}", test_id=c.test_id, status=str(status), message=message, label=lab,
                                      reason="; ".join(c.evidence)[:300], test_source=c.test_source, origin="run"))
    return out


def export_classifier(out_dir: Path, examples: list[FailureExample]) -> dict[str, Any]:
    """Write train/valid/test JSONL in the chat format MLX-LM (and most fine-tuning tools) read."""
    out_dir.mkdir(parents=True, exist_ok=True)
    seen: dict[str, FailureExample] = {}
    for ex in examples:                        # first source wins: people, then datasets, then runs
        seen.setdefault(ex.id, ex)
    rows: dict[str, list[str]] = {name: [] for name, _ in SPLITS}
    counts: dict[str, dict[str, int]] = {name: {} for name, _ in SPLITS}
    for ex in seen.values():
        s = split_of(ex.id)
        rows[s].append(json.dumps(to_chat(ex)))
        counts[s][ex.label] = counts[s].get(ex.label, 0) + 1
    for name, lines in rows.items():
        (out_dir / f"{name}.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""))
    origins: dict[str, int] = {}
    for ex in seen.values():
        origins[ex.origin] = origins.get(ex.origin, 0) + 1
    summary = {"task": "failure-classifier", "examples": len(seen), "by_split": {k: len(v) for k, v in rows.items()},
               "labels_by_split": counts, "origins": origins, "created_at": datetime.now(UTC).isoformat()}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    return summary


def evaluate_classifier(gateway: Any, data_file: Path, limit: int | None = None) -> dict[str, Any]:
    """Accuracy of the configured classifier model on a JSONL split (normally test.jsonl, never trained on)."""
    from pydantic import BaseModel, Field

    from qa_core.model_gateway import ChatMessage, Role

    class Out(BaseModel):
        failure_class: str
        confidence: float = Field(ge=0, le=1)
        reason: str

    rows = [json.loads(line) for line in data_file.read_text().splitlines() if line.strip()][:limit]
    results, confusion = [], {}
    for row in rows:
        *prompt, answer = row["messages"]
        want = json.loads(answer["content"])["failure_class"]
        # the rendered messages already carry the wrapping, so they go out as they are
        msgs = [ChatMessage(role=m["role"], content=m["content"]) for m in prompt]
        try:
            got = gateway.structured(Role.CLASSIFIER, msgs, Out, max_repairs=1).failure_class
        except Exception as e:  # noqa: BLE001 - a failed call counts as a wrong answer, with its reason
            got = f"ERROR: {type(e).__name__}"
        results.append({"expected": want, "got": got, "ok": got == want})
        confusion[f"{want} -> {got}"] = confusion.get(f"{want} -> {got}", 0) + 1
    n = len(results)
    return {"cases": n, "accuracy": round(sum(r["ok"] for r in results) / n, 4) if n else None,
            "wrong": {k: v for k, v in sorted(confusion.items()) if k.split(" -> ")[0] != k.split(" -> ")[1]}}
