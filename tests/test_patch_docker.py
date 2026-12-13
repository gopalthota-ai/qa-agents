"""Patch workflow executing in the sandbox: the clean release branch runs its regression suite and generated tests in the kernel; the
conflicting one is reported without execution. Skipped without a Docker daemon."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from plugins._sdk.images import docker_available
from qa_core.orchestration import PatchOptions, run_patch
from tests.test_patch_workflow import make_three_branch_fixture

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
ROOT = Path(__file__).resolve().parents[1]


def test_patch_regression_executes_per_version():
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    base.mkdir(parents=True)
    try:
        _root, svc = make_three_branch_fixture(base)
        rep = run_patch(svc, "fx", PatchOptions(targets=["release-1.0", "release-1.1"], base_ref="main~1", head_ref="main", environment_id="test-01",
                                                 plugins=["pytest"]), progress=print)
        by = {v.target: v for v in rep.versions}
        assert by["release-1.0"].recommendation == "RESOLVE_CONFLICT"
        v = by["release-1.1"]
        assert v.applied and v.results["executed"] > 0, v.notes
        assert v.recommendation in ("SHIP", "HOLD"), v.notes
        assert any(r.test_id.startswith("patch:release-1.1::test:") for r in rep.results)
        assert v.gates, "gates evaluated against the version's own evidence"
    finally:
        shutil.rmtree(base, ignore_errors=True)
