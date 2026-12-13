"""Build a KernelContext for a workspace directory (default ./.qa)."""
from __future__ import annotations

import socket
from pathlib import Path

from qa_core.paths import DATA

from .audit import AuditLog
from .coordinator import Coordinator, KernelContext
from .environments import EnvironmentRegistry
from .evidence import EvidenceStore, RunnerIdentity
from .runner import DockerRunner, LocalTrustedRunner, ManualRunner

DEFAULT_ENV_CONFIG = DATA / "config" / "environments.yaml"


def build_kernel(workspace_root: Path, env_config: Path | None = None, with_docker: bool = True) -> Coordinator:
    from qa_core.policy_engine import load_policies  # local import: avoids kernel<->policy_engine cycle
    from qa_core.registry import load_registry

    workspace_root.mkdir(parents=True, exist_ok=True)
    audit = AuditLog(workspace_root / "audit.sqlite")
    envs = EnvironmentRegistry.from_yaml(env_config or DEFAULT_ENV_CONFIG, audit)
    evidence = EvidenceStore(workspace_root / "evidence")
    identity = RunnerIdentity(workspace_root / "keys" / "runner.pem", identity=f"runner@{socket.gethostname()}")
    runners = {"local-trusted": LocalTrustedRunner(), "manual": ManualRunner(workspace_root / "manual-staging")}
    if with_docker:
        try:
            runners["docker"] = DockerRunner()
        except RuntimeError:
            pass
    ctx = KernelContext(workspace_root=workspace_root, audit=audit, environments=envs, evidence=evidence,
                        runner_identity=identity, registry_version=load_registry().registry_version,
                        policy_version_hash=load_policies().policy_version, runners=runners)
    return Coordinator(ctx)
