"""Sandboxed runners. DockerRunner: quotas, read-only source, default-deny network, no credentials in image.
Egress is all-or-nothing: `--network none` when no hosts are authorized, or a job-private *internal* network when the job
declares services (the product under test, dependencies, Toxiproxy): containers reach each other by name and nothing
reaches the outside. Jobs that need real egress are flagged in their labels until a host-allowlisting proxy lands."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol

from qa_core.schemas import ExecutionJob, ServiceSpec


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

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event,
            on_ready: Callable[[], None] | None = None, on_finished: Callable[[], None] | None = None) -> RunResult: ...

    def cleanup(self, job: ExecutionJob) -> None: ...


PROBE_IMAGE = "alpine:3.20"


class DockerRunner:
    name = "docker"

    def __init__(self, source_dir: Path | None = None, egress_network: str | None = None):
        self.source_dir = source_dir
        # the network the egress proxy uses to reach allowlisted hosts (default bridge = the host's internet access)
        self.egress_network = egress_network or os.environ.get("QA_EGRESS_NETWORK", "bridge")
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
        # `--entrypoint sh`: tool images (k6, trivy, semgrep...) have their own entrypoints and would not run the probe
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", "65534:65534", "--entrypoint", "sh",
                        "-v", f"{workdir}:/work:rw", image, "-c", "echo ok > /work/.mount-probe"],
                       capture_output=True, check=False, timeout=60)
        ok = marker.exists()
        if ok:
            marker.unlink()
        self._mount_ok[key] = ok
        if not ok:
            raise RuntimeError(f"workdir root {key} is not shared with Docker; set QA_WORKSPACE under a shared path")

    # -- services on a private network -------------------------------------------------------------
    def _network_name(self, job: ExecutionJob) -> str:
        return f"qa-net-{job.id}"

    def _service_name(self, job: ExecutionJob, svc: ServiceSpec) -> str:
        return f"qa-{job.id}-{svc.name}"

    def _ensure_network(self, job: ExecutionJob) -> str:
        net = self._network_name(job)
        exists = subprocess.run(["docker", "network", "inspect", net], capture_output=True, check=False).returncode == 0
        if not exists:
            subprocess.run(["docker", "network", "create", "--internal", net], capture_output=True, check=True, timeout=60)
        return net

    # -- egress through the allowlisting proxy -----------------------------------------------------
    def _proxy_name(self, job: ExecutionJob) -> str:
        return f"qa-{job.id}-egress"

    def start_egress_proxy(self, job: ExecutionJob, hosts: list[str]) -> None:
        """The job's only route out: a proxy on the job network that is also attached to the upstream network."""
        from .egress_proxy import PROXY_ALIAS, PROXY_IMAGE, PROXY_PORT, PROXY_SCRIPT

        net = self._ensure_network(job)
        name = self._proxy_name(job)
        cmd = ["docker", "run", "-d", "--name", name, "--network", net, "--network-alias", PROXY_ALIAS, "--read-only", "--tmpfs", "/tmp:rw,size=16m",
               "--cpus", "0.5", "--memory", "128m", "--pids-limit", "128", "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
               "--user", "65534:65534", "-e", "EGRESS_ALLOW=" + ",".join(hosts), "-e", f"EGRESS_PORT={PROXY_PORT}",
               PROXY_IMAGE, "python3", "-u", "-c", PROXY_SCRIPT]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"egress proxy failed to start: {proc.stderr[-600:]}")
        up = subprocess.run(["docker", "network", "connect", self.egress_network, name], capture_output=True, text=True, check=False, timeout=60)
        if up.returncode != 0:
            raise RuntimeError(f"egress proxy cannot join upstream network {self.egress_network}: {up.stderr[-400:]}")
        spec = ServiceSpec(name=PROXY_ALIAS, image=PROXY_IMAGE, port=PROXY_PORT, health_path=None)
        deadline = time.time() + 60
        while time.time() < deadline:
            r = subprocess.run(["docker", "run", "--rm", "--network", net, "--entrypoint", "sh", PROBE_IMAGE, "-c", f"nc -z {PROXY_ALIAS} {PROXY_PORT}"],
                               capture_output=True, check=False, timeout=30)
            if r.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError(f"egress proxy {spec.name} not reachable")

    def stop_egress_proxy(self, job: ExecutionJob, workdir: Path | None) -> None:
        name = self._proxy_name(job)
        if workdir is not None:
            logs = subprocess.run(["docker", "logs", name], capture_output=True, check=False)
            if logs.stdout:
                try:
                    (workdir / "egress.log").write_bytes(logs.stdout[-512_000:])
                except OSError:
                    pass
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)

    def start_services(self, job: ExecutionJob, workdir: Path) -> None:
        """Create the internal network and start every service; wait until each is healthy or fail the job before it runs."""
        net = self._ensure_network(job)
        src = job.source_dir or (str(self.source_dir) if self.source_dir else None)
        for svc in job.services:
            cmd = ["docker", "run", "-d", "--name", self._service_name(job, svc), "--network", net, "--network-alias", svc.name,
                   "--cpus", str(svc.cpus), "--memory", f"{svc.memory_mb}m", "--pids-limit", "512",
                   "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "-e", "HOME=/tmp"]
            if not svc.writable:
                cmd += ["--read-only", "--tmpfs", "/tmp:rw,size=512m"]
            if svc.user:
                if svc.user in ("root", "0") or svc.user.startswith("0:"):
                    raise ValueError(f"service {svc.name}: running as root is not allowed")
                cmd += ["--user", svc.user]
            if svc.source_mount and src:
                cmd += ["-v", f"{src}:/src:ro"]
            for k, v in svc.env.items():
                if k.isidentifier() and "\n" not in v:
                    cmd += ["-e", f"{k}={v}"]
            cmd += [svc.image, *svc.command]
            if svc.oneshot:
                # ordering matters: a one-shot step (proxy setup, migration) runs after the services declared before it are healthy
                for earlier in job.services[: job.services.index(svc)]:
                    if not earlier.oneshot:
                        self._wait_healthy(job, earlier)
                cmd.remove("-d")
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=svc.startup_timeout_s)
                if workdir is not None and (proc.stdout or proc.stderr):
                    (workdir / f"service-{svc.name}.log").write_text((proc.stdout + proc.stderr)[-200_000:])
                if proc.returncode != 0:
                    raise RuntimeError(f"one-shot service {svc.name} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-800:]}")
                continue
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
            if proc.returncode != 0:
                raise RuntimeError(f"service {svc.name} failed to start: {proc.stderr[-800:]}")
        for svc in job.services:
            if not svc.oneshot:
                self._wait_healthy(job, svc)

    def probe(self, job: ExecutionJob, svc: ServiceSpec, path: str | None = None, timeout_s: int = 5) -> bool:
        """Health probe from inside the network (the host cannot reach an internal network). Uses the service's own image when it
        ships wget/curl/python, else a throwaway alpine."""
        url = f"http://{svc.name}:{svc.port}{path or svc.health_path or '/'}"
        if not (path or svc.health_path):
            # no health path (a database, a broker): ready when the port accepts connections, which an HTTP GET cannot tell
            host, port = svc.name, svc.port
            script = (f"if command -v nc >/dev/null; then nc -z -w {timeout_s} {host} {port}; "
                      f"elif command -v python3 >/dev/null; then python3 -c 'import socket; socket.create_connection((\"{host}\", {port}), timeout={timeout_s})'; "
                      f"else exit 90; fi")
            return self._probe_with(job, svc, script, timeout_s)
        script = (f"if command -v wget >/dev/null; then wget -q -T {timeout_s} -O /dev/null {url}; "
                  f"elif command -v curl >/dev/null; then curl -fsS -m {timeout_s} -o /dev/null {url}; "
                  f"elif command -v python3 >/dev/null; then python3 -c 'import urllib.request,sys; urllib.request.urlopen(\"{url}\", timeout={timeout_s})'; "
                  f"else exit 90; fi")
        return self._probe_with(job, svc, script, timeout_s)

    def _probe_with(self, job: ExecutionJob, svc: ServiceSpec, script: str, timeout_s: int) -> bool:
        for image in (svc.image, PROBE_IMAGE):
            r = subprocess.run(["docker", "run", "--rm", "--network", self._network_name(job), "--entrypoint", "sh", image, "-c", script],
                               capture_output=True, check=False, timeout=timeout_s + 20)
            if r.returncode == 0:
                return True
            # 90: no http client in the image; 125-127 / "not found": the image has no shell at all (distroless). Both fall back to alpine.
            if r.returncode in (90, 125, 126, 127) or b"not found" in r.stderr or b"no such file" in r.stderr.lower():
                continue
            return False
        return False

    def _wait_healthy(self, job: ExecutionJob, svc: ServiceSpec) -> None:
        deadline = time.time() + svc.startup_timeout_s
        while time.time() < deadline:
            state = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", self._service_name(job, svc)], capture_output=True, text=True, check=False)
            if state.stdout.strip() != "true":
                logs = subprocess.run(["docker", "logs", "--tail", "40", self._service_name(job, svc)], capture_output=True, text=True, check=False)
                raise RuntimeError(f"service {svc.name} exited during startup: {(logs.stderr or logs.stdout)[-800:]}")
            if self.probe(job, svc):
                return
            time.sleep(1.0)
        raise RuntimeError(f"service {svc.name} not healthy within {svc.startup_timeout_s}s")

    def stop_services(self, job: ExecutionJob, workdir: Path | None = None) -> None:
        for svc in job.services:
            name = self._service_name(job, svc)
            if svc.oneshot:
                # its output was saved when it finished; the stopped container is removed so runs don't leave them behind
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                continue
            if workdir is not None:
                logs = subprocess.run(["docker", "logs", "--tail", "2000", name], capture_output=True, check=False)
                data = logs.stdout + logs.stderr
                if data:
                    try:
                        (workdir / f"service-{svc.name}.log").write_bytes(data[-512_000:])
                    except OSError:
                        pass
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", self._network_name(job)], capture_output=True, check=False)

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event,
            on_ready: Callable[[], None] | None = None, on_finished: Callable[[], None] | None = None) -> RunResult:
        if not job.image:
            raise ValueError("DockerRunner requires job.image")
        labels: dict[str, str] = {}
        self._assert_mount_roundtrip(workdir, job.image)
        if job.services:
            try:
                self.start_services(job, workdir)
            except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                self.stop_services(job, workdir)
                return RunResult(exit_code=-2, stdout=b"", stderr=f"service startup failed: {e}".encode(), labels={"runner_error": "services"})
        if egress_hosts:
            try:
                self.start_egress_proxy(job, egress_hosts)
            except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                self.stop_egress_proxy(job, workdir)
                if job.services:
                    self.stop_services(job, workdir)
                subprocess.run(["docker", "network", "rm", self._network_name(job)], capture_output=True, check=False)
                return RunResult(exit_code=-2, stdout=b"", stderr=f"egress proxy startup failed: {e}".encode(), labels={"runner_error": "egress"})
        if on_ready is not None:
            on_ready()  # services are healthy: the Safety Controller may start watching before the experiment begins
        try:
            return self._run_container(job, workdir, egress_hosts, cancel, labels)
        finally:
            if on_finished is not None:
                on_finished()  # the Safety Controller removes faults and verifies recovery while the services are still up
            if egress_hosts:
                self.stop_egress_proxy(job, workdir)
            if job.services:
                self.stop_services(job, workdir)
            elif egress_hosts:
                subprocess.run(["docker", "network", "rm", self._network_name(job)], capture_output=True, check=False)

    def _run_container(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event, labels: dict[str, str]) -> RunResult:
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
            from .egress_proxy import PROXY_ALIAS, PROXY_PORT

            proxy = f"http://{PROXY_ALIAS}:{PROXY_PORT}"
            no_proxy = ",".join(["localhost", "127.0.0.1", *[s.name for s in job.services]])
            cmd += ["--network", self._network_name(job)]
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                cmd += ["-e", f"{k}={proxy}"]
            cmd += ["-e", f"NO_PROXY={no_proxy}", "-e", f"no_proxy={no_proxy}"]
            labels["egress_enforcement"] = "allowlist-proxy"  # internal network; the proxy is the only route out
            labels["egress_allow"] = ",".join(egress_hosts)
        elif job.services:
            cmd += ["--network", self._network_name(job)]
            labels["egress_enforcement"] = "internal-network"  # services reachable by name; no route to the outside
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
        if job.services:
            self.stop_services(job)


class LocalTrustedRunner:
    """In-process runner for signed first-party no-op/diagnostic plugins only. Never for generated code."""

    name = "local-trusted"

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event,
            on_ready: Callable[[], None] | None = None, on_finished: Callable[[], None] | None = None) -> RunResult:
        if job.image is not None:
            raise ValueError("LocalTrustedRunner does not run container images")
        if on_ready is not None:
            on_ready()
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


class ManualRunner:
    """Evidence collected outside the sandbox by a person (manual executor) or an approved external executor enters the kernel here:
    files staged under `<staging>/<job id>/` are copied into the job's work dir and the coordinator hashes, attests and audits them like any
    other job. The runner executes nothing."""

    name = "manual"

    def __init__(self, staging_root: Path):
        self.staging_root = staging_root

    def run(self, job: ExecutionJob, workdir: Path, egress_hosts: list[str], cancel: threading.Event,
            on_ready: Callable[[], None] | None = None, on_finished: Callable[[], None] | None = None) -> RunResult:
        if job.image is not None:
            raise ValueError("ManualRunner does not run container images")
        src = self.staging_root / job.id
        n = 0
        if src.exists():
            for f in sorted(src.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    dest = workdir / f.relative_to(src)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(f, dest)
                    n += 1
            shutil.rmtree(src, ignore_errors=True)
        return RunResult(0 if n else 3, f"{n} manual evidence file(s) collected\n".encode(), b"" if n else b"no evidence staged",
                         labels={"egress_enforcement": "none", "executor": job.env.get("QA_EXECUTOR", "manual")})

    def cleanup(self, job: ExecutionJob) -> None:
        shutil.rmtree(self.staging_root / job.id, ignore_errors=True)
