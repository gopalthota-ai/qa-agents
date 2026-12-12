"""Tool permission broker: allowlists enforced at the call boundary, independent of model output."""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch

from .audit import AuditLog


class PermissionDenied(PermissionError):
    pass


@dataclass
class Grant:
    principal: str  # agent or plugin id
    tools: list[str] = field(default_factory=list)  # tool name patterns, e.g. "graph.*", "publish.pr_comment"
    hosts: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    env_classes: list[str] = field(default_factory=list)
    side_effects_require_approval: bool = True


SIDE_EFFECT_PREFIXES = ("publish.", "execute.", "tracker.", "repo.write", "env.")


class PermissionBroker:
    def __init__(self, audit: AuditLog):
        self._grants: dict[str, Grant] = {}
        self._audit = audit

    def grant(self, g: Grant) -> None:
        self._grants[g.principal] = g

    def check_tool(self, principal: str, tool: str, *, approved: bool = False) -> None:
        g = self._grants.get(principal)
        allowed = bool(g) and any(fnmatch(tool, pat) for pat in g.tools)
        if allowed and tool.startswith(SIDE_EFFECT_PREFIXES) and g.side_effects_require_approval and not approved:
            allowed = False
            reason = "side effect requires approval"
        else:
            reason = "" if allowed else "tool not in allowlist"
        self._audit.record(principal, "permission.check", tool, allowed=allowed, reason=reason)
        if not allowed:
            raise PermissionDenied(f"{principal} may not call {tool}: {reason}")

    def allowed_hosts(self, principal: str) -> list[str]:
        g = self._grants.get(principal)
        return list(g.hosts) if g else []
