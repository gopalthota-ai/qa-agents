"""First-party diagnostic plugin: proves the kernel path (authorize → run → evidence → manifest → gate)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from plugins._sdk import (
    PLUGIN_API_VERSION,
    Bundle,
    Detection,
    Health,
    PermissionManifest,
    PluginMeta,
    ValidationResult,
)
from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, SafetyClass, StepStatus


class HelloPlugin:
    meta = PluginMeta(id="hello", version="0.1.0", api_version=PLUGIN_API_VERSION, capabilities=["smoke"],
                      domains=["A_functional"], permissions=PermissionManifest(safety_class=SafetyClass.BENIGN),
                      first_party=True, image=None)

    def health_check(self) -> Health:
        return Health(True, "hello plugin ready")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 0.1, "memory_mb": 64, "timeout_s": 10}

    def discover(self, repo: Path) -> Detection:
        return Detection(present=True, notes=["diagnostic plugin; always present"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        return Bundle(files={"hello.txt": "noop"}, mode=mode)

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["dry run: would execute no-op smoke step"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str,
                  command: list[str] | None = None) -> ExecutionJob:
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id,
                            capability_ids=self.meta.capabilities, safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, command=command or ["noop"], image=None)

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        out = []
        for ev in evidence:
            if ev.labels.get("file") == "result.json":
                data = json.loads(read(ev))
                out.append(ExecutionResult(job_id=job.id, test_id="hello.smoke", status=StepStatus(data["status"]),
                                           evidence_ids=[ev.id], message=data.get("note", "")))
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign plugin; nothing to recover"])
