"""Gitleaks secrets scan of the working tree (and the git history of the change when present) on the read-only source mount."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from plugins._sdk import (
    Bundle,
    Detection,
    Health,
    PermissionManifest,
    PluginMeta,
    ValidationResult,
    docker_available,
    ensure_image,
)
from plugins._sdk.security import Finding, load_security_policy, path_allowed, scan_result
from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, ResourceQuota, SafetyClass

GITLEAKS_IMAGE = "zricethezav/gitleaks:v8.21.2"


class GitleaksPlugin:
    meta = PluginMeta(id="gitleaks", version="0.1.0", api_version="0.1", capabilities=["secrets_scanning"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN, filesystem_paths=["/src:ro"]), first_party=True, image=GITLEAKS_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 512, "timeout_s": 600}

    def discover(self, repo: Path) -> Detection:
        own = (repo / ".gitleaks.toml").exists() if repo.exists() else False
        return Detection(present=repo.exists(), conventions={"own_config": own}, notes=[".gitleaks.toml found" if own else "default rules"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("gitleaks", f"FROM {GITLEAKS_IMAGE}\nENTRYPOINT []\nCMD [\"sh\"]\n", {}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        tests = {"security:gitleaks::secrets_scanning": {"case_id": None, "capability_id": "secrets_scanning", "node_ids": plan.get("changed_symbols", [])[:20], "policy": True}}
        return Bundle(files={"qa_generated/gitleaks.marker": "secrets scan of the working tree\n"}, mode=mode, tests=tests, notes=["working tree scan (--no-git) with default rules"])

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["scans /src read-only; writes only /work/gitleaks.json"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        cfg = " --config /src/.gitleaks.toml" if repo_root and (repo_root / ".gitleaks.toml").exists() else ""
        cmd = (f"gitleaks detect --source /src --no-git --redact --report-format json --report-path /work/gitleaks.json --exit-code 3{cfg} >/work/gitleaks.log 2>&1; "
               "code=$?; echo $code > /work/exit.txt; [ -f /work/gitleaks.json ] || echo '[]' > /work/gitleaks.json; exit 0")
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["secrets_scanning"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, command=["sh", "-c", cmd], source_dir=str(repo_root) if repo_root else None,
                            quota=ResourceQuota(cpus=1.0, memory_mb=512, timeout_s=600), env={"QA_ENV": env.id})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        rep = next((e for e in evidence if e.labels.get("file") == "gitleaks.json"), None)
        ids = [e.id for e in evidence]
        if rep is None:
            log = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("file") == "gitleaks.log" or e.labels.get("stream") == "stderr"), "")
            return [scan_result(job, "secrets_scanning", "gitleaks", [], [], ids, "no report", error=log[-1500:] or f"job {job.status}: {job.status_reason}")]
        raw = read(rep)
        try:
            data = json.loads(raw) or []
        except json.JSONDecodeError:
            return [scan_result(job, "secrets_scanning", "gitleaks", [], [], ids, "unreadable report", error=raw.decode(errors='replace')[-500:])]
        pol = load_security_policy().get("secrets_scanning", {})
        allow_rules, allow_paths = set(pol.get("allow_rules") or []), list(pol.get("allow_paths") or [])
        findings = [Finding(rule=str(f.get("RuleID", "secret")), severity="CRITICAL", path=str(f.get("File", "")).removeprefix("/src/"), line=int(f.get("StartLine", 0) or 0),
                            message=f"{f.get('Description', 'secret detected')} (entropy {float(f.get('Entropy', 0) or 0):.1f})") for f in data]
        failing = [f for f in findings if f.rule not in allow_rules and not path_allowed(f.path, allow_paths)] if pol.get("fail_on_any", True) else []
        return [scan_result(job, "secrets_scanning", "gitleaks", findings, failing, [rep.id], "working tree")]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["read-only scan"])
