import pytest

from qa_core.kernel import (
    AuditLog,
    Coordinator,
    EnvironmentRegistry,
    EvidenceStore,
    KernelContext,
    LocalTrustedRunner,
    RunnerIdentity,
)
from qa_core.schemas import EnvClass, Environment, SafetyClass


@pytest.fixture
def envs():
    return [
        Environment(id="test-01", env_class=EnvClass.TEST, allowed_hosts=["test-01.internal"],
                    allowed_safety_classes=[SafetyClass.BENIGN, SafetyClass.DISRUPTIVE, SafetyClass.DESTRUCTIVE]),
        Environment(id="staging-01", env_class=EnvClass.STAGING, allowed_hosts=["staging.internal"],
                    allowed_safety_classes=[SafetyClass.BENIGN, SafetyClass.DISRUPTIVE]),
        Environment(id="prod", env_class=EnvClass.PROD, allowed_hosts=["app.example.com"],
                    allowed_safety_classes=[SafetyClass.BENIGN, SafetyClass.DISRUPTIVE]),  # even if misconfigured
    ]


@pytest.fixture
def kernel(tmp_path, envs):
    audit = AuditLog(tmp_path / "audit.sqlite")
    ctx = KernelContext(workspace_root=tmp_path, audit=audit, environments=EnvironmentRegistry(audit, envs),
                        evidence=EvidenceStore(tmp_path / "evidence"),
                        runner_identity=RunnerIdentity(tmp_path / "keys" / "runner.pem", "runner@test"),
                        registry_version="0.1.0", policy_version_hash="testpolicy",
                        runners={"local-trusted": LocalTrustedRunner()})
    return Coordinator(ctx)
