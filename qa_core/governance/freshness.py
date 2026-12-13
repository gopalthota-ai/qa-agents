"""Evidence freshness for a release candidate (plan §9). Every stored result is judged against the candidate build:

- FRESH: produced on the candidate build itself, or on an ancestor build where no later change touched what the result covers
  (carried forward; the reason names the build it came from);
- STALE: a later change touched its scope (its graph nodes are in the impact of `built..candidate`), its scope is unknown, or it is a
  product-wide check (scanners, performance, chaos, contracts, AI, migrations, probes) and any code changed since;
- INCOMPATIBLE: produced on a build that is not an ancestor of the candidate;
- UNTRUSTED: no manifest, or a manifest the workspace's runner keys do not verify.

Judgement is deterministic: git ancestry, the diff, and the graph impact of the diff."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from intelligence.changes import ChangeExtractor
from intelligence.impact import impact
from intelligence.service import IntelligenceService
from qa_core.kernel.evidence import EvidenceStore, verify_attestation
from qa_core.schemas import EvidenceStatus, ExecutionReport, ExecutionResult

PRODUCT_WIDE = {"sast", "sca", "secrets_scanning", "dast", "api_security", "load", "perf_regression", "smoke", "chaos_experiment", "recovery",
                "dependency_failure", "retry_timeout", "contract", "fuzz", "prompt_injection", "ai_data_leakage", "guardrails", "ai_latency",
                "data_migration", "rollback", "production_verification", "synthetic_monitoring", "configuration_combination", "feature_interaction"}
NON_CODE = re.compile(r"(^docs?/|\.(md|rst|txt|adoc)$|^LICENSE|^CHANGELOG|\.(png|jpg|jpeg|gif|svg)$)", re.IGNORECASE)


@dataclass
class StoredResult:
    report_id: str
    result: ExecutionResult
    built_sha: str | None
    completed_at: datetime | None
    trusted: bool


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False, timeout=120)


def report_paths(workspace: Path, product_id: str) -> list[Path]:
    base = workspace / "products" / product_id
    return sorted(p for p in base.rglob("exec_*.json")) if base.exists() else []


def load_results(workspace: Path, product_id: str, evidence: EvidenceStore, trusted_keys: dict) -> list[StoredResult]:
    out: list[StoredResult] = []
    for path in report_paths(workspace, product_id):
        try:
            rep = ExecutionReport.model_validate_json(path.read_text())
        except ValueError:
            continue
        for r in rep.results:
            m = evidence.manifest(r.job_id)
            trusted = bool(m and m.runner_identity in trusted_keys and verify_attestation(m, trusted_keys[m.runner_identity]))
            out.append(StoredResult(report_id=rep.id, result=r, built_sha=m.application_build_digest if m else None,
                                    completed_at=m.completed_at if m else None, trusted=trusted))
    return out


class FreshnessJudge:
    def __init__(self, svc: IntelligenceService, product_id: str, candidate_sha: str):
        self.svc, self.product_id, self.candidate = svc, product_id, candidate_sha
        self.root = svc.repo_root(product_id)
        self._cache: dict[str, tuple[str, list[str], set[str]]] = {}

    def _delta(self, built: str) -> tuple[str, list[str], set[str]]:
        """(relation, code files changed, impacted node ids) between an evidence build and the candidate."""
        if built in self._cache:
            return self._cache[built]
        if built == self.candidate:
            res = ("same", [], set())
        elif _git(self.root, "merge-base", "--is-ancestor", built, self.candidate).returncode != 0:
            res = ("unrelated", [], set())
        else:
            files = [f for f in _git(self.root, "diff", "--name-only", f"{built}..{self.candidate}").stdout.splitlines() if f.strip()]
            code = [f for f in files if not NON_CODE.search(f)]
            ids: set[str] = set()
            if code:
                cs = ChangeExtractor(self.svc.store, self.root, self.product_id).from_range(built, self.candidate)
                seeds = list(cs.seeds)
                ids = set(seeds) | {s.node_id for s in cs.symbols} | {f"file:{f}" for f in code}
                if seeds and cs.head_snapshot_id:
                    ids |= impact(self.svc.store, cs.head_snapshot_id, seeds).ids()
            res = ("ancestor", code, ids)
        self._cache[built] = res
        return res

    def judge(self, sr: StoredResult) -> tuple[EvidenceStatus, str]:
        if not sr.trusted:
            return EvidenceStatus.UNTRUSTED, "no manifest or attestation not verifiable with the workspace runner keys"
        if not sr.built_sha:
            return EvidenceStatus.INCOMPATIBLE, "result is not bound to a build"
        rel, code, ids = self._delta(sr.built_sha)
        if rel == "same":
            return EvidenceStatus.FRESH, "produced on the candidate build"
        if rel == "unrelated":
            return EvidenceStatus.INCOMPATIBLE, f"built from {sr.built_sha[:10]}, which is not an ancestor of the candidate"
        if not code:
            return EvidenceStatus.FRESH, f"carried forward from {sr.built_sha[:10]}: only non-code files changed since"
        caps = set(sr.result.capability_ids)
        if caps & PRODUCT_WIDE:
            return EvidenceStatus.STALE, f"product-wide check ({', '.join(sorted(caps & PRODUCT_WIDE))}) and {len(code)} code file(s) changed since {sr.built_sha[:10]}"
        if not sr.result.node_ids:
            return EvidenceStatus.STALE, f"scope unknown and {len(code)} code file(s) changed since {sr.built_sha[:10]}"
        hit = sorted(set(sr.result.node_ids) & ids)
        if hit:
            return EvidenceStatus.STALE, f"changed since {sr.built_sha[:10]}: {', '.join(hit[:3])}{' …' if len(hit) > 3 else ''}"
        return EvidenceStatus.FRESH, f"carried forward from {sr.built_sha[:10]}: no change since touches its scope ({len(code)} code file(s) changed elsewhere)"
