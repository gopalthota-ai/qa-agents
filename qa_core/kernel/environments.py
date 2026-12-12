"""Environment registry and authorization (plan §7). Production disruptive execution is disabled in code."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from qa_core.schemas import Approval, EnvClass, Environment, ExecutionJob, SafetyClass

from .audit import AuditLog

PROD_DISRUPTIVE_DISABLED_MSG = (
    "production execution of disruptive/destructive capabilities is disabled in MVP and V1 (plan §7, §10)")


@dataclass
class AuthorizationDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    effective_egress: list[str] = field(default_factory=list)


class EnvironmentRegistry:
    def __init__(self, audit: AuditLog, environments: list[Environment] | None = None):
        self._envs: dict[str, Environment] = {e.id: e for e in (environments or [])}
        self._approvals: dict[str, Approval] = {}
        self._audit = audit

    @classmethod
    def from_yaml(cls, path: Path, audit: AuditLog) -> EnvironmentRegistry:
        raw = yaml.safe_load(path.read_text()) or {}
        envs = [Environment.model_validate(e) for e in raw.get("environments", [])]
        return cls(audit, envs)

    def register(self, env: Environment) -> None:
        self._envs[env.id] = env
        self._audit.record("kernel", "env.register", env.id, env_class=env.env_class)

    def get(self, env_id: str) -> Environment:
        if env_id not in self._envs:
            raise KeyError(f"unknown environment {env_id!r}; refusing unregistered target")
        return self._envs[env_id]

    def add_approval(self, approval: Approval) -> None:
        self._approvals[approval.id] = approval
        self._audit.record(approval.approver, "approval.grant", approval.scope, approval_id=approval.id,
                           expires_at=approval.expires_at)

    def authorize(self, job: ExecutionJob) -> AuthorizationDecision:
        reasons: list[str] = []
        try:
            env = self.get(job.environment_id)
        except KeyError as e:
            self._audit.record("kernel", "job.authorize", job.id, allowed=False, reason=str(e))
            return AuthorizationDecision(False, [str(e)])

        # Hard, code-level guard: never disrupt production in MVP/V1.
        if env.env_class == EnvClass.PROD and job.safety_class != SafetyClass.BENIGN:
            reasons.append(PROD_DISRUPTIVE_DISABLED_MSG)

        if job.safety_class not in env.allowed_safety_classes:
            reasons.append(f"safety class {job.safety_class} not allowed in environment {env.id} ({env.env_class})")

        if job.safety_class != SafetyClass.BENIGN or env.env_class == EnvClass.PROD:
            ap = self._approvals.get(job.approval_id or "")
            if ap is None:
                reasons.append("approval required and missing")
            elif not ap.is_valid():
                reasons.append(f"approval {ap.id} expired at {ap.expires_at.isoformat()}")
            elif ap.scope not in {f"job:{job.id}", f"env:{env.id}:{job.safety_class.value}"}:
                reasons.append(f"approval scope {ap.scope!r} does not cover this job")

        egress = sorted(set(job.quota.egress_hosts) & set(env.allowed_hosts))
        dropped = sorted(set(job.quota.egress_hosts) - set(env.allowed_hosts))
        if dropped:
            reasons.append(f"egress hosts not allowed for environment and dropped: {dropped}")
        allowed = not any(r for r in reasons if not r.startswith("egress hosts not allowed"))
        self._audit.record("kernel", "job.authorize", job.id, allowed=allowed, reasons=reasons, env=env.id,
                           safety_class=job.safety_class)
        return AuthorizationDecision(allowed, reasons, egress)
