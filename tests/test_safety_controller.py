"""The Safety Controller is itself safety-critical: it must abort on lost steady state, on the hard deadline and on the kill switch,
remove faults, verify recovery, and keep working when the process that started it dies. Exercised with plain shell commands."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from qa_core.kernel.safety import ChaosLock, ControllerSpec, load_report, run_controller, spawn


def _spec(tmp: Path, **kw) -> ControllerSpec:
    flag = tmp / "unhealthy"
    base = {"job_id": "job_t", "env_id": "test-01", "report_path": str(tmp / "safety-report.json"), "max_duration_s": 30, "grace_s": 5,
                "health_cmd": ["sh", "-c", f"test ! -e {flag}"], "health_interval_s": 0.05, "max_consecutive_unhealthy": 3,
                "recover_cmds": [["sh", "-c", f"rm -f {flag}; touch {tmp / 'faults-removed'}"]], "kill_cmd": ["sh", "-c", f"touch {tmp / 'killed'}"],
                "recovery_probes": 3, "recovery_timeout_s": 5, "done_file": str(tmp / "done"), "kill_switch": str(tmp / "kill")}
    base.update(kw)
    return ControllerSpec(**base)


def test_normal_completion_removes_faults_and_verifies_recovery(tmp_path):
    (tmp_path / "done").write_text("x")
    rep = run_controller(_spec(tmp_path))
    assert rep.status == "COMPLETED" and rep.faults_removed and rep.recovery_verified and not (tmp_path / "killed").exists()


def test_lost_steady_state_aborts_recovers_and_kills_experiment(tmp_path):
    (tmp_path / "unhealthy").write_text("x")  # health probe fails from the start
    rep = run_controller(_spec(tmp_path))
    assert rep.status == "ABORTED" and "steady state lost" in rep.reason
    assert (tmp_path / "faults-removed").exists() and (tmp_path / "killed").exists()
    assert rep.recovery_verified is True, rep.events  # recover_cmd removed the unhealthy flag, so recovery probes pass


def test_failed_recovery_is_reported_not_hidden(tmp_path):
    (tmp_path / "unhealthy").write_text("x")
    rep = run_controller(_spec(tmp_path, recover_cmds=[["true"]], recovery_timeout_s=1))
    assert rep.status == "FAILED_TO_RECOVER" and rep.recovery_verified is False


def test_hard_deadline_aborts_even_when_healthy(tmp_path):
    rep = run_controller(_spec(tmp_path, max_duration_s=0, grace_s=0))
    assert rep.status == "ABORTED" and "deadline" in rep.reason and (tmp_path / "killed").exists()


def test_kill_switch_aborts(tmp_path):
    (tmp_path / "kill").write_text("x")
    rep = run_controller(_spec(tmp_path))
    assert rep.status == "ABORTED" and "kill switch" in rep.reason


def test_controller_survives_death_of_the_process_that_spawned_it(tmp_path):
    spec = _spec(tmp_path, max_duration_s=1, grace_s=0, health_interval_s=0.05, recovery_timeout_s=3)
    spec_path = tmp_path / "spec.json"
    # a parent that spawns the controller and dies immediately
    code = ("import json,sys;from pathlib import Path;from qa_core.kernel.safety import ControllerSpec, spawn;"
            f"spawn(ControllerSpec(**json.loads(Path({str(spec_path)!r}).read_text())), Path({str(spec_path)!r}));sys.exit(0)")
    spec_path.write_text(json.dumps(spec.__dict__))
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(Path(__file__).resolve().parents[1]), timeout=60)
    deadline = time.time() + 20
    rep = None
    while time.time() < deadline:
        rep = load_report(tmp_path / "safety-report.json")
        if rep and rep.status != "RUNNING":
            break
        time.sleep(0.2)
    assert rep is not None and rep.status == "ABORTED" and "deadline" in rep.reason, rep and rep.events


def test_one_disruptive_experiment_per_environment(tmp_path):
    a, b = ChaosLock(tmp_path, "staging-01"), ChaosLock(tmp_path, "staging-01")
    assert a.acquire("job_a") and not b.acquire("job_b")
    a.release()
    assert b.acquire("job_b")
    b.path.write_text("job_x:999999")  # stale lock from a dead process is reclaimed
    assert ChaosLock(tmp_path, "staging-01").acquire("job_c")
    assert os.path.exists(b.path)
    spawn_ok = spawn is not None
    assert spawn_ok
