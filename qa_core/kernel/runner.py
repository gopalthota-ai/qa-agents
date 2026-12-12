"""Sandboxed runners. DockerRunner: quotas, read-only source, default-deny network, no credentials in image.
Phase 0 enforces egress as all-or-nothing (`--network none` when no hosts are authorized); a host-allowlisting
egress proxy is a Phase 3 deliverable and until then any job that needs egress is flagged in its labels."""
from __future__ import annotations

import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol

from qa_core.schemas import ExecutionJob


@dataclass
class RunResult:
    exit_code: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    cancelled: bool = False
    labels: dict[str, str] = field(default_factory=dict)


class Runner(Protocol):
    name: str

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event) -> RunResult: ...

    def cleanup(self, job: ExecutionJob) -> None: ...


class DockerRunner:
    name = "docker"

    def __init__(self, source_dir: Path | None = None):
        self.source_dir = source_dir
        if shutil.which("docker") is None:
            raise RuntimeError("docker not found; DockerRunner unavailable")

    _mount_ok: ClassVar[dict[str, bool]] = {}

    def _container_name(self, job: ExecutionJob) -> str:
        return f"qa-{job.id}"

    def _assert_mount_roundtrip(self, workdir: Path, image: str) -> None:
        """Docker Desktop only shares some host paths; an unshared bind mount is silently empty. Probe once per root."""
        key = str(workdir.parent)
        if key in self._mount_ok:
            if not self._mount_ok[key]:
                raise RuntimeError(f"workdir root {key} is not shared with Docker; set QA_WORKSPACE under a shared path")
            return
        marker = workdir / ".mount-probe"
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", "65534:65534",
                        "-v", f"{workdir}:/work:rw", image, "sh", "-c", "echo ok > /work/.mount-probe"],
                       capture_output=True, check=False, timeout=60)
        ok = marker.exists()
        if ok:
            marker.unlink()
        self._mount_ok[key] = ok
        if not ok:
            raise RuntimeError(f"workdir root {key} is not shared with Docker; set QA_WORKSPACE under a shared path")

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event) -> RunResult:
        if not job.image:
            raise ValueError("DockerRunner requires job.image")
        labels: dict[str, str] = {}
        self._assert_mount_roundtrip(workdir, job.image)
        cmd = ["docker", "run", "--rm", "--name", self._container_name(job),
               "--cpus", str(job.quota.cpus), "--memory", f"{job.quota.memory_mb}m",
               "--pids-limit", "512", "--read-only", "--tmpfs", f"/tmp:rw,size={job.quota.disk_mb}m",
               "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "65534:65534",
               "-v", f"{workdir}:/work:rw", "-w", "/work",
               "-e", "QA_JOB_ID=" + job.id]
        src = job.source_dir or (str(self.source_dir) if self.source_dir else None)
        if src:
            cmd += ["-v", f"{src}:/src:ro"]
        for k, v in job.env.items():
            if k.isidentifier() and "\n" not in v:
                cmd += ["-e", f"{k}={v}"]
        cmd += ["-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1"]
        if egress_hosts:
            labels["egress_enforcement"] = "phase0-bridge-no-host-allowlist"  # honest flag until proxy lands
        else:
            cmd += ["--network", "none"]
            labels["egress_enforcement"] = "none"
        cmd += [job.image, *job.command]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        timed_out = cancelled = False
        done = threading.Event()

        def watch() -> None:
            nonlocal cancelled
            while not done.is_set():
                if cancel.wait(0.2) and proc.poll() is None:
                    cancelled = True
                    subprocess.run(["docker", "kill", self._container_name(job)], capture_output=True, check=False)
                    return
                if cancel.is_set():
                    return

        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            out, err = proc.communicate(timeout=job.quota.timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            subprocess.run(["docker", "kill", self._container_name(job)], capture_output=True, check=False)
            out, err = proc.communicate()
        done.set()
        t.join(timeout=1)
        return RunResult(proc.returncode or 0, out, err, timed_out=timed_out, cancelled=cancelled, labels=labels)

    def cleanup(self, job: ExecutionJob) -> None:
        subprocess.run(["docker", "rm", "-f", self._container_name(job)], capture_output=True, check=False)


class LocalTrustedRunner:
    """In-process runner for signed first-party no-op/diagnostic plugins only. Never for generated code."""

    name = "local-trusted"

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event) -> RunResult:
        if job.image is not None:
            raise ValueError("LocalTrustedRunner does not run container images")
        if job.command and job.command[0] == "sleep":
            # cooperative sleep used by tests to exercise cancellation and timeouts
            total = float(job.command[1]) if len(job.command) > 1 else 0.0
            waited = 0.0
            while waited < total:
                if cancel.wait(0.05):
                    return RunResult(137, b"", b"cancelled", cancelled=True)
                waited += 0.05
            if total > job.quota.timeout_s:
                return RunResult(124, b"", b"timeout", timed_out=True)
        (workdir / "result.json").write_text('{"status": "PASS", "note": "hello plugin executed"}')
        return RunResult(0, b"hello plugin ok\n", b"", labels={"egress_enforcement": "none"})

    def cleanup(self, job: ExecutionJob) -> None:
        return None
