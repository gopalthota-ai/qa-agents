"""Example third-party plugin (out-of-process): flags insecure defaults in a repository - debug mode on, TLS verification off, CORS
wide open, binding to all interfaces in production config. It runs `grep` in the kernel sandbox over the read-only source and reports
one `sast` result. Start it as a plugin process with:  python examples/plugins/insecure_defaults/plugin.py
See docs/plugin-guide.md."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from plugins._sdk import Bundle, Detection, Health, PermissionManifest, PluginMeta, ValidationResult
from plugins._sdk.rpc import serve
from qa_core.schemas import ExecutionJob, ExecutionResult, ResourceQuota, SafetyClass, StepStatus

PATTERNS = {
    "debug-enabled": r"(DEBUG\s*=\s*True|app\.run\([^)]*debug\s*=\s*True)",
    "tls-verify-off": r"verify\s*=\s*False",
    "cors-wildcard": r"allow_origins\s*=\s*\[\s*[\"']\*[\"']\s*\]",
}


class InsecureDefaults:
    meta = PluginMeta(id="insecure-defaults", version="0.1.0", api_version="0.1", capabilities=["sast"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN), image="alpine:3.20")

    def health_check(self) -> Health:
        return Health(True, "grep over the read-only source")

    def discover(self, repo: Path) -> Detection:
        return Detection(present=True, conventions={"languages": sorted({p.suffix for p in repo.rglob("*.py")} | {p.suffix for p in repo.rglob("*.ts")})})

    def generate(self, plan: dict, conventions: dict, mode: str) -> Bundle:
        return Bundle(files={"patterns.json": json.dumps(PATTERNS)}, tests={"lint:insecure-defaults::sast": {"case_id": None, "capability_id": "sast",
                                                                                                           "node_ids": [], "policy": True}}, mode=mode)

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult("patterns.json" in bundle.files)

    def build_job(self, bundle: Bundle, env, workspace_id: str, product_id: str) -> ExecutionJob:
        script = " ; ".join(f"grep -rnE --include='*.py' --include='*.ts' --include='*.js' '{rx}' /src | sed 's/^/{name}\\t/' >> /work/findings.tsv"
                            for name, rx in PATTERNS.items()) + " ; touch /work/findings.tsv ; exit 0"
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["sast"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image="alpine:3.20", command=["sh", "-c", script], quota=ResourceQuota(cpus=0.5, memory_mb=128, timeout_s=120),
                            inputs={f"generated/{k}": v for k, v in bundle.files.items()})

    def normalize(self, job: ExecutionJob, evidence, read) -> list[ExecutionResult]:
        rep = next((e for e in evidence if e.labels.get("file") == "findings.tsv"), None)
        if rep is None:
            return [ExecutionResult(job_id=job.id, test_id="lint:insecure-defaults::sast", status=StepStatus.ERROR, message="no findings report collected")]
        try:
            lines = [ln for ln in read(rep).decode().splitlines() if ln.strip() and "/tests/" not in ln]
        except UnicodeDecodeError:
            return [ExecutionResult(job_id=job.id, test_id="lint:insecure-defaults::sast", status=StepStatus.ERROR, message="unreadable report")]
        return [ExecutionResult(job_id=job.id, test_id="lint:insecure-defaults::sast", status=StepStatus.FAIL if lines else StepStatus.PASS,
                                message=(f"{len(lines)} insecure default(s): " + "; ".join(ln.replace("/src/", "")[:120] for ln in lines[:5])) if lines else
                                "no insecure defaults found", evidence_ids=[rep.id])]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)


if __name__ == "__main__":
    serve(InsecureDefaults())
