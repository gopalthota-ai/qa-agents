"""Semgrep SAST over the read-only source mount with the offline baseline ruleset (plus any configs the product declares under
config.security.semgrep_configs that exist in the repository). Egress stays blocked: no registry downloads, no metrics."""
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
from plugins._sdk.security import SEMGREP_BASELINE, Finding, load_security_policy, scan_result
from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, ResourceQuota, SafetyClass

SEMGREP_IMAGE = "semgrep/semgrep:1.99.0"
CODE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rb", ".php", ".cs", ".kt", ".rs"}


class SemgrepPlugin:
    meta = PluginMeta(id="semgrep", version="0.1.0", api_version="0.1", capabilities=["sast"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN, filesystem_paths=["/src:ro"]), first_party=True, image=SEMGREP_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 2.0, "memory_mb": 2048, "timeout_s": 900}

    def discover(self, repo: Path) -> Detection:
        own = [str(p.relative_to(repo)) for p in repo.glob(".semgrep*") if p.is_file()] + [str(p.relative_to(repo)) for p in (repo / ".semgrep").glob("*.y*ml")] if repo.exists() else []
        code = any(p.suffix in CODE_SUFFIXES for p in repo.rglob("*") if "node_modules" not in p.parts and ".venv" not in p.parts) if repo.exists() else False
        return Detection(present=code, conventions={"own_configs": own[:10]}, notes=[f"repository semgrep configs: {own[:5]}" if own else "baseline ruleset only"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("semgrep", f"FROM {SEMGREP_IMAGE}\nENV HOME=/tmp SEMGREP_SEND_METRICS=off\n", {}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        rules = SEMGREP_BASELINE.read_text()
        changed = sorted({s.split(":", 1)[1].rsplit(".", 1)[0] for s in plan.get("changed_symbols", []) if ":" in s})
        tests = {"security:semgrep::sast": {"case_id": None, "capability_id": "sast", "node_ids": plan.get("changed_symbols", [])[:20], "policy": True}}
        extra = [c for c in (plan.get("security_config") or {}).get("semgrep_configs", []) if isinstance(c, str)] + list(conventions.get("own_configs") or [])
        return Bundle(files={"qa_generated/semgrep-baseline.yaml": rules}, mode=mode, tests=tests,
                      notes=[f"baseline ruleset ({rules.count('- id:')} rules)" + (f" + repository configs {extra[:3]}" if extra else ""), f"{len(changed)} changed symbol module(s)"])

    def validate(self, bundle: Bundle) -> ValidationResult:
        import yaml

        try:
            doc = yaml.safe_load(bundle.files.get("qa_generated/semgrep-baseline.yaml", ""))
            ok = bool(doc and doc.get("rules"))
        except yaml.YAMLError as e:
            return ValidationResult(False, [f"ruleset invalid: {e}"])
        return ValidationResult(ok, [] if ok else ["ruleset has no rules"])

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["scans /src read-only; writes only /work/semgrep.json"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        configs = ["--config", "/work/generated/qa_generated/semgrep-baseline.yaml"]
        for c in ((plan or {}).get("security_config") or {}).get("semgrep_configs", []):
            if isinstance(c, str) and not c.startswith(("p/", "r/", "http")) and repo_root and (repo_root / c).exists():
                configs += ["--config", f"/src/{c}"]
        cmd = ("semgrep scan " + " ".join(configs) + " --metrics=off --json -o /work/semgrep.json --timeout 30 --max-target-bytes 2000000 "
               "--exclude node_modules --exclude .venv --exclude qa_generated --exclude '*.min.js' /src; code=$?; echo $code > /work/exit.txt; exit 0")
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["sast"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, command=["sh", "-c", cmd], inputs={f"generated/{p}": c for p, c in bundle.files.items()},
                            source_dir=str(repo_root) if repo_root else None, quota=ResourceQuota(cpus=2.0, memory_mb=2048, timeout_s=900), env={"QA_ENV": env.id})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        rep = next((e for e in evidence if e.labels.get("file") == "semgrep.json"), None)
        ids = [e.id for e in evidence]
        if rep is None:
            stderr = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stderr"), "")
            return [scan_result(job, "sast", "semgrep", [], [], ids, "no report", error=stderr[-1500:] or f"job {job.status}: {job.status_reason}")]
        data = json.loads(read(rep))
        pol = load_security_policy().get("sast", {})
        fail_on = set(pol.get("fail_on") or ["ERROR"])
        findings = [Finding(rule=_rule_id(r.get("check_id", "?")), severity=str((r.get("extra") or {}).get("severity", "INFO")).upper(), path=str(r.get("path", "")).removeprefix("/src/"),
                            line=int((r.get("start") or {}).get("line", 0)), message=str((r.get("extra") or {}).get("message", ""))) for r in data.get("results", [])]
        failing = [f for f in findings if f.severity in fail_on]
        errors = [e for e in data.get("errors", []) if str(e.get("level", "")).lower() == "error" and "Timeout" not in str(e.get("type", ""))]
        scanned = f"{len((data.get('paths') or {}).get('scanned', []))} files"
        if errors and not findings:
            return [scan_result(job, "sast", "semgrep", findings, failing, [rep.id], scanned, error=f"semgrep errors: {errors[:3]}")]
        return [scan_result(job, "sast", "semgrep", findings, failing, [rep.id], scanned)]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["read-only scan"])


def _rule_id(check_id: str) -> str:
    """semgrep prefixes rule ids with the config path (generated.qa_generated.qa.python...); keep the id as written in the ruleset."""
    for marker in (".qa.", "qa."):
        if marker in check_id and not check_id.startswith("qa."):
            return "qa." + check_id.split(".qa.", 1)[1] if ".qa." in check_id else check_id
    return check_id
