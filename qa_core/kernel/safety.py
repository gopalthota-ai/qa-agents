"""Independent Safety Controller for disruptive experiments (plan §10).

It runs as a separate OS process started by the coordinator and keeps running if the coordinator, orchestrator or model die.
It never calls an LLM. Everything it needs is in a JSON spec: shell commands that probe steady state, remove injected faults
and kill the experiment, plus hard limits. In the kernel those commands are `docker` invocations on the job's private network;
in tests they are plain shell commands. Decisions, probes and the final verdict go to `safety-report.json` in the work area.

Controls: hard wall-clock deadline (duration + grace), continuous health monitoring with an abort threshold, automatic
abort -> fault removal -> recovery verification, a dead-man switch file (`qa chaos kill`), one experiment per environment at a time.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class ControllerSpec:
    job_id: str
    env_id: str
    report_path: str
    max_duration_s: int
    grace_s: int
    health_cmd: list[str]                 # exit 0 = healthy
    health_interval_s: float
    max_consecutive_unhealthy: int
    recover_cmds: list[list[str]]         # remove every injected fault
    kill_cmd: list[str]                   # stop the experiment container
    recovery_probes: int
    recovery_timeout_s: int
    done_file: str                        # the coordinator touches it when the job finished normally
    kill_switch: str                      # dead-man switch file; its presence aborts
    parent_pid: int | None = None         # informational: the controller must outlive it


@dataclass
class ControllerReport:
    job_id: str
    status: str = "RUNNING"               # COMPLETED | ABORTED | FAILED_TO_RECOVER
    reason: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    probes: int = 0
    unhealthy_probes: int = 0
    max_consecutive_unhealthy: int = 0
    aborted_at: float | None = None
    recovery_verified: bool | None = None
    recovery_probes: int = 0
    faults_removed: bool | None = None
    events: list[str] = field(default_factory=list)

    def log(self, msg: str) -> None:
        self.events.append(f"{time.time() - self.started_at:7.1f}s {msg}")


def _run(cmd: list[str], timeout: float) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, check=False, timeout=timeout).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _write(report: ControllerReport, path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(report), indent=1))
    os.replace(tmp, path)


def run_controller(spec: ControllerSpec) -> ControllerReport:
    rep = ControllerReport(job_id=spec.job_id)
    report_path = Path(spec.report_path)
    deadline = rep.started_at + spec.max_duration_s + spec.grace_s
    consecutive = 0
    rep.log(f"controller started for job {spec.job_id} in {spec.env_id}; deadline in {spec.max_duration_s + spec.grace_s}s")
    _write(rep, report_path)
    abort_reason = ""
    while True:
        if Path(spec.done_file).exists():
            rep.log("job finished normally")
            break
        if Path(spec.kill_switch).exists():
            abort_reason = f"kill switch {spec.kill_switch} present"
            break
        if time.time() > deadline:
            abort_reason = f"hard deadline exceeded ({spec.max_duration_s}s + {spec.grace_s}s grace)"
            break
        healthy = _run(spec.health_cmd, timeout=max(2.0, spec.health_interval_s * 5))
        rep.probes += 1
        if healthy:
            consecutive = 0
        else:
            consecutive += 1
            rep.unhealthy_probes += 1
            rep.max_consecutive_unhealthy = max(rep.max_consecutive_unhealthy, consecutive)
            rep.log(f"unhealthy probe ({consecutive}/{spec.max_consecutive_unhealthy})")
            if consecutive >= spec.max_consecutive_unhealthy:
                abort_reason = f"steady state lost: {consecutive} consecutive unhealthy probes"
                break
        _write(rep, report_path)
        time.sleep(spec.health_interval_s)
    if abort_reason:
        rep.aborted_at = time.time()
        rep.log(f"ABORT: {abort_reason}")
        rep.faults_removed = all(_run(c, timeout=30) for c in spec.recover_cmds) if spec.recover_cmds else True
        rep.log(f"faults removed: {rep.faults_removed}")
        if spec.kill_cmd:
            _run(spec.kill_cmd, timeout=30)
            rep.log("experiment killed")
    else:
        # normal completion still removes faults (a plugin that crashed may have left them) and verifies recovery
        rep.faults_removed = all(_run(c, timeout=30) for c in spec.recover_cmds) if spec.recover_cmds else True
    # recovery verification: N consecutive healthy probes within the timeout
    ok = 0
    t_end = time.time() + spec.recovery_timeout_s
    while time.time() < t_end and ok < spec.recovery_probes:
        if _run(spec.health_cmd, timeout=max(2.0, spec.health_interval_s * 5)):
            ok += 1
        else:
            ok = 0
        rep.recovery_probes += 1
        time.sleep(min(spec.health_interval_s, 1.0))
    rep.recovery_verified = ok >= spec.recovery_probes
    rep.log(f"recovery verified: {rep.recovery_verified} ({ok}/{spec.recovery_probes} consecutive healthy)")
    if abort_reason:
        rep.status, rep.reason = ("ABORTED" if rep.recovery_verified else "FAILED_TO_RECOVER"), abort_reason
    else:
        rep.status, rep.reason = ("COMPLETED" if rep.recovery_verified else "FAILED_TO_RECOVER"), ("" if rep.recovery_verified else "steady state not restored after the experiment")
    rep.finished_at = time.time()
    _write(rep, report_path)
    return rep


def spawn(spec: ControllerSpec, spec_path: Path) -> subprocess.Popen:
    """Start the controller as its own session so it survives the parent's death."""
    spec_path.write_text(json.dumps(asdict(spec)))
    return subprocess.Popen([sys.executable, "-m", "qa_core.kernel.safety", str(spec_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, cwd=str(Path(__file__).resolve().parents[2]))


def load_report(path: Path) -> ControllerReport | None:
    if not path.exists():
        return None
    d = json.loads(path.read_text())
    return ControllerReport(**d)


class ChaosLock:
    """One disruptive experiment per environment at a time (file lock in the kernel workspace)."""

    def __init__(self, root: Path, env_id: str):
        self.path = root / "locks" / f"chaos-{env_id}.lock"

    def acquire(self, job_id: str) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                holder = self.path.read_text().strip()
                pid = int(holder.split(":")[-1])
                os.kill(pid, 0)
                return False  # holder alive
            except (ValueError, ProcessLookupError, PermissionError, OSError):
                self.path.unlink(missing_ok=True)  # stale lock
                return self.acquire(job_id)
        with os.fdopen(fd, "w") as f:
            f.write(f"{job_id}:{os.getpid()}")
        return True

    def release(self) -> None:
        self.path.unlink(missing_ok=True)


def kill_switch_path(root: Path, env_id: str) -> Path:
    return root / "locks" / f"chaos-{env_id}.kill"


if __name__ == "__main__":
    _spec = ControllerSpec(**json.loads(Path(sys.argv[1]).read_text()))
    run_controller(_spec)
