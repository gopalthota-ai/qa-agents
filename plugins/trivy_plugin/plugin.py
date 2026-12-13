"""Trivy software-composition analysis (lockfiles) and misconfiguration scan on the read-only source mount. The vulnerability database
is baked into the tool image at prepare time (host side, where egress is allowed); the sandbox runs fully offline."""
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
from plugins._sdk.security import Finding, load_security_policy, scan_result
from qa_core.schemas import Environment, Evidence, ExecutionJob, ExecutionResult, ResourceQuota, SafetyClass

TRIVY_IMAGE = "aquasec/trivy:0.58.1"
LOCKFILES = ["requirements.txt", "poetry.lock", "uv.lock", "Pipfile.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "go.sum", "Cargo.lock", "Gemfile.lock",
             "pom.xml", "build.gradle", "composer.lock", "packages.lock.json"]


class TrivyPlugin:
    meta = PluginMeta(id="trivy", version="0.1.0", api_version="0.1", capabilities=["sca", "supply_chain", "infrastructure_security"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN, filesystem_paths=["/src:ro"]), first_party=True, image=TRIVY_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 1024, "timeout_s": 900}

    def discover(self, repo: Path) -> Detection:
        locks = [str(p.relative_to(repo)) for name in LOCKFILES for p in repo.rglob(name) if "node_modules" not in p.parts and ".venv" not in p.parts] if repo.exists() else []
        return Detection(present=bool(locks), conventions={"lockfiles": locks[:20]}, notes=[f"{len(locks)} lockfile(s)"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        # the DB download happens during the image build on the host; the tag changes with the day so the DB is refreshed daily
        import datetime as dt

        day = dt.date.today().isoformat()
        dockerfile = (f"FROM {TRIVY_IMAGE}\nENV TRIVY_CACHE_DIR=/opt/trivy-db\nRUN echo {day} && trivy --cache-dir /opt/trivy-db image --download-db-only\n"
                      "RUN chmod -R a+rX /opt/trivy-db\nENTRYPOINT []\nCMD [\"sh\"]\n")
        try:
            self.image = ensure_image("trivy", dockerfile, {}, timeout_s=1200, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image} (db {day})"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        locks = conventions.get("lockfiles") or []
        tests = {"security:trivy::sca": {"case_id": None, "capability_id": "sca", "node_ids": [f"package:{d}" for d in plan.get("dependency_changes", [])][:20], "policy": True}}
        return Bundle(files={"qa_generated/trivy.marker": "dependency vulnerability scan of lockfiles:\n" + "\n".join(locks) + "\n"}, mode=mode, tests=tests,
                      notes=[f"lockfiles: {locks[:5]}"] if locks else ["no lockfile found; nothing to scan"])

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["offline scan (--skip-db-update); writes only /work/trivy.json"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        # the cache lives on the host-backed work dir: a tmpfs copy would count against the container's memory; it is removed before exit
        cmd = ("cp -r /opt/trivy-db /work/.trivy-cache && trivy --cache-dir /work/.trivy-cache fs --skip-db-update --skip-java-db-update --skip-check-update --offline-scan "
               "--scanners vuln,misconfig,secret --format json -o /work/trivy.json --skip-dirs node_modules,.venv,qa_generated /src >/work/trivy.log 2>&1; "
               "code=$?; echo $code > /work/exit.txt; rm -rf /work/.trivy-cache; exit 0")
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["sca"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, command=["sh", "-c", cmd], source_dir=str(repo_root) if repo_root else None,
                            quota=ResourceQuota(cpus=1.0, memory_mb=1024, timeout_s=900, disk_mb=2048), env={"QA_ENV": env.id})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        rep = next((e for e in evidence if e.labels.get("file") == "trivy.json"), None)
        ids = [e.id for e in evidence]
        if rep is None:
            log = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("file") == "trivy.log" or e.labels.get("stream") == "stderr"), "")
            return [scan_result(job, "sca", "trivy", [], [], ids, "no report", error=log[-1500:] or f"job {job.status}: {job.status_reason}")]
        data = json.loads(read(rep))
        pol = load_security_policy().get("sca", {})
        fail_on = set(pol.get("fail_on") or ["CRITICAL", "HIGH"])
        findings: list[Finding] = []
        targets = 0
        for res in data.get("Results", []) or []:
            targets += 1
            target = str(res.get("Target", "")).removeprefix("/src/")
            for v in res.get("Vulnerabilities", []) or []:
                findings.append(Finding(rule=f"{v.get('VulnerabilityID')} {v.get('PkgName')}@{v.get('InstalledVersion')}", severity=str(v.get("Severity", "UNKNOWN")).upper(),
                                        path=target, line=0, message=str(v.get("Title") or v.get("Description") or "")[:140], fixed_version=v.get("FixedVersion") or None))
            for m in res.get("Misconfigurations", []) or []:
                findings.append(Finding(rule=str(m.get("ID")), severity=str(m.get("Severity", "UNKNOWN")).upper(), path=target, line=0, message=str(m.get("Title") or "")[:140]))
            for s in res.get("Secrets", []) or []:
                findings.append(Finding(rule=str(s.get("RuleID")), severity=str(s.get("Severity", "HIGH")).upper(), path=target, line=int(s.get("StartLine", 0) or 0),
                                        message=str(s.get("Title") or "secret")[:140]))
        failing = [f for f in findings if f.severity in fail_on and (f.fixed_version or not pol.get("ignore_unfixed"))]
        return [scan_result(job, "sca", "trivy", findings, failing, [rep.id], f"{targets} target(s)")]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["read-only scan"])
