"""TestingPlugin interface (plan §13). Third-party plugins run out-of-process; first-party signed may run in-process."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, SafetyClass

PLUGIN_API_VERSION = "0.1"


@dataclass
class PermissionManifest:
    network_hosts: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    filesystem_paths: list[str] = field(default_factory=list)
    env_classes: list[str] = field(default_factory=lambda: ["local", "test", "staging"])
    safety_class: SafetyClass = SafetyClass.BENIGN


@dataclass
class PluginMeta:
    id: str
    version: str
    api_version: str
    capabilities: list[str]
    domains: list[str]
    permissions: PermissionManifest
    first_party: bool = False
    image: str | None = None  # container image for sandboxed execution; None only for first-party trusted no-ops


@dataclass
class Detection:
    present: bool
    conventions: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


@dataclass
class Bundle:
    files: dict[str, str] = field(default_factory=dict)
    mode: str = "skeleton"
    notes: list[str] = field(default_factory=list)
    tests: dict[str, dict[str, Any]] = field(default_factory=dict)  # generated test id -> {case_id, capability_id, node_ids, policy}
    selection: list[str] = field(default_factory=list)              # existing tests to run (regression), plugin-native ids


@dataclass
class ValidationResult:
    ok: bool
    messages: list[str] = field(default_factory=list)


@dataclass
class Health:
    ok: bool
    detail: str = ""


class TestingPlugin(Protocol):
    meta: PluginMeta

    def health_check(self) -> Health: ...
    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult: ...
    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]: ...
    def discover(self, repo: Path) -> Detection: ...
    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult: ...
    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle: ...
    def validate(self, bundle: Bundle) -> ValidationResult: ...
    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult: ...
    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str) -> ExecutionJob: ...
    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]: ...
    def cleanup(self, job: ExecutionJob) -> ValidationResult: ...
    def verify_recovery(self, env: Environment) -> ValidationResult: ...
