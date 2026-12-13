"""Shared pieces for the security scanners: policy loading, finding normalization and the scanner -> ExecutionResult shape.
One result per scanner capability (sast, secrets_scanning, sca) so gates and defects work the same way as for tests; the findings
themselves are in the message (redacted) and in the raw report evidence."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from qa_core.paths import DATA
from qa_core.schemas import ExecutionJob, ExecutionResult, StepStatus
from qa_core.security.redact import redact

ROOT = DATA
POLICY_PATH = ROOT / "policies" / "security.yaml"
SEMGREP_BASELINE = ROOT / "policies" / "semgrep" / "baseline.yaml"


def load_security_policy(path: Path | None = None) -> dict[str, Any]:
    p = path or POLICY_PATH
    return yaml.safe_load(p.read_text()) if p.exists() else {}


@dataclass
class Finding:
    rule: str
    severity: str
    path: str
    line: int
    message: str
    fixed_version: str | None = None

    def short(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        fix = f" (fix: {self.fixed_version})" if self.fixed_version else ""
        return redact(f"[{self.severity}] {self.rule} {loc}: {self.message[:140]}{fix}")


def path_allowed(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, pat) or path.startswith(pat.rstrip("*")) for pat in patterns or [])


def scan_result(job: ExecutionJob, capability: str, tool: str, findings: list[Finding], failing: list[Finding], evidence_ids: list[str],
                scanned: str, error: str | None = None) -> ExecutionResult:
    test_id = f"security:{tool}::{capability}"
    if error:
        return ExecutionResult(job_id=job.id, test_id=test_id, status=StepStatus.ERROR, message=redact(error[:1500]), evidence_ids=evidence_ids)
    if failing:
        head = "; ".join(f.short() for f in failing[:8])
        more = f" (+{len(failing) - 8} more)" if len(failing) > 8 else ""
        return ExecutionResult(job_id=job.id, test_id=test_id, status=StepStatus.FAIL, evidence_ids=evidence_ids,
                               message=f"{len(failing)} failing finding(s) of {len(findings)} ({scanned}): {head}{more}")
    noted = "; ".join(f.short() for f in findings[:5])
    return ExecutionResult(job_id=job.id, test_id=test_id, status=StepStatus.PASS, evidence_ids=evidence_ids,
                           message=f"no failing findings ({scanned}); {len(findings)} reported" + (f": {noted}" if noted else ""))
