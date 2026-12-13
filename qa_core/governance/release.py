"""Release-driven workflow (plan §14 Phase 5): is this candidate build safe to release, on the evidence that exists?

1. Applicability for everything shipped since the last release (`since..candidate`), from the change workflow (deterministic profile).
2. Every stored execution result for the product, judged for the candidate: FRESH (same build or carried forward: no later change touched
   its scope), STALE, INCOMPATIBLE, UNTRUSTED (see freshness.py). Per test, the newest usable result wins; unusable ones remain visible.
3. Gates from the base policies plus the product's policy packs, with active waivers and the open-defect ledger; decision RELEASE / HOLD /
   BLOCKED, never LLM-authored.
4. A release record with every input needed to replay the decision; `replay` re-evaluates it as of the original instant and must agree."""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

from pydantic import Field

from execution.defect_store import DefectStore
from intelligence.service import IntelligenceService
from qa_core.kernel.bootstrap import build_kernel
from qa_core.policy_engine import decide, evaluate, load_policies
from qa_core.schemas import (
    ApplicabilityMatrix,
    EvidenceStatus,
    ExecutionResult,
    GateResult,
    GateState,
    StepStatus,
    Waiver,
)
from qa_core.schemas.common import QAModel, new_id, now

from .freshness import FreshnessJudge, StoredResult, load_results
from .waivers import WaiverStore


class EvidenceRow(QAModel):
    test_id: str
    job_id: str
    report_id: str
    status: str
    verdict: str | None
    built_sha: str | None
    completed_at: datetime | None
    freshness: str
    reason: str
    used: bool
    capability_ids: list[str] = Field(default_factory=list)


class ReleaseRecord(QAModel):
    id: str = Field(default_factory=lambda: new_id("rel"))
    product_id: str
    candidate_ref: str
    candidate_sha: str
    since_ref: str | None
    since_sha: str | None
    evaluated_at: datetime = Field(default_factory=now)
    packs: list[str] = Field(default_factory=list)
    policy_version: str = ""
    matrix: ApplicabilityMatrix | None = None
    evidence: list[EvidenceRow] = Field(default_factory=list)
    waivers: list[Waiver] = Field(default_factory=list)
    open_defects: list[str] = Field(default_factory=list)
    required_tests: list[str] = Field(default_factory=list)  # regression selection for since..candidate: each needs a fresh result
    gates: list[GateResult] = Field(default_factory=list)
    decision: str = "HOLD"
    required_actions: list[str] = Field(default_factory=list)
    digest: str = ""
    notes: list[str] = Field(default_factory=list)


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False, timeout=60)
    return r.stdout.strip() if r.returncode == 0 else ""


def _since(root: Path, candidate: str, since_ref: str | None, previous: str | None) -> str | None:
    if since_ref:
        return _git(root, "rev-parse", "--verify", f"{since_ref}^{{commit}}") or None
    if previous:
        return previous
    tag = _git(root, "describe", "--tags", "--abbrev=0", f"{candidate}^")
    if tag:
        return _git(root, "rev-parse", f"{tag}^{{commit}}") or None
    return _git(root, "rev-parse", "--verify", f"{candidate}^") or None


def digest_of(rec: ReleaseRecord) -> str:
    blob = {"candidate": rec.candidate_sha, "policy": rec.policy_version, "packs": sorted(rec.packs),
            "matrix": sorted((d.capability_id, d.classification.value) for d in (rec.matrix.decisions if rec.matrix else [])),
            "evidence": sorted((e.test_id, e.job_id, e.status, e.verdict or "", e.freshness, e.used) for e in rec.evidence),
            "waivers": sorted(w.id for w in rec.waivers), "open_defects": sorted(rec.open_defects), "required": sorted(rec.required_tests),
            "gates": sorted((g.gate_id, g.state.value) for g in rec.gates), "decision": rec.decision}
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()


def _select(judged: list[tuple[StoredResult, EvidenceStatus, str]]) -> dict[tuple[str, str], bool]:
    """Per test id the newest usable result is used; when none is usable, the newest unusable one is kept so the gate shows why."""
    by_test: dict[str, list[tuple[StoredResult, EvidenceStatus, str]]] = {}
    for item in judged:
        by_test.setdefault(item[0].result.test_id, []).append(item)
    used: dict[tuple[str, str], bool] = {}
    for items in by_test.values():
        items.sort(key=lambda x: x[0].completed_at or datetime.min.replace(tzinfo=now().tzinfo), reverse=True)
        usable = [x for x in items if x[1] == EvidenceStatus.FRESH]
        pick = usable[0] if usable else items[0]
        for x in items:
            used[(x[0].result.job_id, x[0].result.test_id)] = x is pick
    return used


def _gates(rec: ReleaseRecord, results: list[ExecutionResult], kernel, at: datetime | None = None):
    ps = load_policies(packs=rec.packs)
    used_rows = [e for e in rec.evidence if e.used]
    result_status = {f"{e.job_id}::{e.test_id}": (EvidenceStatus(e.freshness), e.reason) for e in used_rows}
    keyed = {(r.job_id, r.test_id): r for r in results}
    chosen = [keyed[(e.job_id, e.test_id)] for e in used_rows if (e.job_id, e.test_id) in keyed]
    trusted = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    gates = evaluate(ps, matrix=rec.matrix, results=chosen, store=kernel.ctx.evidence, trusted_keys=trusted, candidate_build=rec.candidate_sha,
                     waivers=rec.waivers, capability_of_result={r.test_id: r.capability_ids for r in chosen if r.capability_ids},
                     result_status=result_status, open_defects=rec.open_defects, at=at)
    # a selected regression test whose only results are stale (or absent) cannot be replaced by unrelated fresh passes
    fresh = {e.test_id for e in used_rows if e.freshness == EvidenceStatus.FRESH.value}
    missing = [t for t in rec.required_tests if t not in fresh]
    if missing:
        gp = {g.id: g for g in ps.gates}
        for g in gates:
            if "regression" in gp[g.gate_id].requires.capability_ids and g.state in (GateState.PASS, GateState.NOT_RUN):
                g.state = GateState.BLOCKED
                g.reasons.append(f"{len(missing)} selected regression test(s) without a fresh result: {', '.join(m.split('::')[-1] for m in missing[:5])}"
                                 f"{' …' if len(missing) > 5 else ''}")
                w = next((w for w in rec.waivers if w.gate_id == g.gate_id and w.is_valid(at)), None) if gp[g.gate_id].waivable else None
                if w:
                    g.state, g.waiver_id = GateState.WAIVED, w.id
                    g.reasons.append(f"waived by {w.approved_by} until {w.expires_at.isoformat()}: {w.reason}")
    return ps, gates, decide(ps, gates, rec.id, rec.candidate_sha)


def assess_release(svc: IntelligenceService, product_id: str, candidate_ref: str = "HEAD", since_ref: str | None = None, *,
                   packs: list[str] | None = None, gateway=None, progress=None) -> ReleaseRecord:
    from qa_core.orchestration.change_workflow import run_change_workflow

    log = progress or (lambda _m: None)
    root = svc.repo_root(product_id)
    candidate = _git(root, "rev-parse", "--verify", f"{candidate_ref}^{{commit}}")
    if not candidate:
        raise ValueError(f"unknown candidate ref {candidate_ref!r}")
    packs = list(packs if packs is not None else (svc.product_config(product_id).get("policy_packs") or []))
    prev = latest_release(svc.workspace, product_id)
    since = _since(root, candidate, since_ref, prev.candidate_sha if prev and prev.decision == "RELEASE" and prev.candidate_sha != candidate else None)
    kernel = build_kernel(svc.workspace / "kernel", with_docker=False)
    rec = ReleaseRecord(product_id=product_id, candidate_ref=candidate_ref, candidate_sha=candidate, since_ref=since_ref, since_sha=since, packs=sorted(packs))
    if since and since != candidate:
        log(f"applicability for {since[:10]}..{candidate[:10]}")
        pkg = run_change_workflow(svc, product_id, since, candidate, profile="quick", gateway=gateway, title=f"release {candidate_ref}")
        rec.matrix = pkg.applicability
        rec.required_tests = [t if t.startswith("test:") else f"test:{t}" for t in pkg.regression.selected]
    else:
        rec.notes.append("no earlier release point: gates that depend on applicability are not applicable; base gates still apply")
    trusted = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    stored = load_results(svc.workspace, product_id, kernel.ctx.evidence, trusted)
    log(f"judging {len(stored)} stored result(s) against {candidate[:10]}")
    judge = FreshnessJudge(svc, product_id, candidate)
    judged = [(sr, *judge.judge(sr)) for sr in stored]
    used = _select(judged)
    rec.evidence = [EvidenceRow(test_id=sr.result.test_id, job_id=sr.result.job_id, report_id=sr.report_id, status=sr.result.status.value,
                                verdict=sr.result.verifier_verdict, built_sha=sr.built_sha, completed_at=sr.completed_at, freshness=st.value, reason=why,
                                used=used.get((sr.result.job_id, sr.result.test_id), False), capability_ids=list(sr.result.capability_ids)) for sr, st, why in judged]
    waiver_store = WaiverStore(svc.workspace, load_policies(packs=rec.packs), audit=kernel.ctx.audit)
    rec.waivers = [w for w in waiver_store.active(product_id) if not w.candidate or candidate.startswith(w.candidate)]
    rec.open_defects = DefectStore(svc.workspace).open_severities(product_id)
    ps, rec.gates, assessment = _gates(rec, [sr.result for sr in stored], kernel, at=rec.evaluated_at)
    rec.policy_version, rec.decision, rec.required_actions = ps.policy_version, assessment.decision, assessment.required_actions
    rec.digest = digest_of(rec)
    kernel.ctx.audit.record("release-workflow", "release.assess", rec.id, product=product_id, candidate=candidate, decision=rec.decision, digest=rec.digest,
                            policy=rec.policy_version, waivers=[w.id for w in rec.waivers])
    return rec


def replay(svc: IntelligenceService, rec: ReleaseRecord) -> tuple[bool, ReleaseRecord, list[str]]:
    """Re-evaluate a stored release record from its own inputs (evidence rows, waivers, defects, matrix) as of its original instant."""
    kernel = build_kernel(svc.workspace / "kernel", with_docker=False)
    trusted = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    stored = {(sr.result.job_id, sr.result.test_id): sr.result for sr in load_results(svc.workspace, rec.product_id, kernel.ctx.evidence, trusted)}
    diffs: list[str] = []
    missing = [e.test_id for e in rec.evidence if e.used and (e.job_id, e.test_id) not in stored]
    if missing:
        diffs.append(f"{len(missing)} result(s) of the record are no longer stored: {missing[:3]}")
    again = rec.model_copy(deep=True)
    ps, again.gates, assessment = _gates(again, list(stored.values()), kernel, at=rec.evaluated_at)
    if ps.policy_version != rec.policy_version:
        diffs.append(f"policy changed: {rec.policy_version} -> {ps.policy_version}")
    again.decision, again.required_actions, again.policy_version = assessment.decision, assessment.required_actions, ps.policy_version
    for a, b in zip(sorted(rec.gates, key=lambda g: g.gate_id), sorted(again.gates, key=lambda g: g.gate_id), strict=False):
        if a.gate_id != b.gate_id or a.state != b.state:
            diffs.append(f"gate {a.gate_id}: {a.state.value} -> {b.state.value}")
    if again.decision != rec.decision:
        diffs.append(f"decision: {rec.decision} -> {again.decision}")
    again.digest = digest_of(again)
    if not diffs and again.digest != rec.digest:
        diffs.append("digest differs")
    kernel.ctx.audit.record("release-workflow", "release.replay", rec.id, reproduced=not diffs, diffs=diffs[:5])
    return not diffs, again, diffs


def releases_dir(workspace: Path, product_id: str) -> Path:
    return workspace / "products" / product_id / "releases"


def write_release(rec: ReleaseRecord, workspace: Path) -> tuple[Path, Path]:
    d = releases_dir(workspace, rec.product_id)
    d.mkdir(parents=True, exist_ok=True)
    md, js = d / f"{rec.id}.md", d / f"{rec.id}.json"
    md.write_text(render_release(rec))
    js.write_text(rec.model_dump_json(indent=1))
    return md, js


def load_release(workspace: Path, product_id: str, release_id: str) -> ReleaseRecord:
    return ReleaseRecord.model_validate_json((releases_dir(workspace, product_id) / f"{release_id}.json").read_text())


def latest_release(workspace: Path, product_id: str) -> ReleaseRecord | None:
    d = releases_dir(workspace, product_id)
    recs = [ReleaseRecord.model_validate_json(p.read_text()) for p in d.glob("rel_*.json")] if d.exists() else []
    return max(recs, key=lambda r: r.evaluated_at) if recs else None


def render_release(rec: ReleaseRecord) -> str:
    used = [e for e in rec.evidence if e.used]
    counts: dict[str, int] = {}
    for e in used:
        counts[e.freshness] = counts.get(e.freshness, 0) + 1
    L = [f"# Release assessment `{rec.id}`", "",
         (f"product `{rec.product_id}` · candidate `{rec.candidate_ref}` = `{rec.candidate_sha[:12]}` · since `{(rec.since_sha or '-')[:12]}` · "
         f"policy `{rec.policy_version}`{' + ' + ', '.join(rec.packs) if rec.packs else ''} · {rec.evaluated_at.isoformat()[:19]}Z"), "",
         f"## Decision: **{rec.decision}**", ""]
    L += [f"- {a}" for a in rec.required_actions] or ["- no blocking gate"]
    L += ["", "## Gates", "", "| gate | state | reasons |", "|---|---|---|"]
    for g in rec.gates:
        L.append(f"| {g.gate_id} | {g.state.value} | {'; '.join(g.reasons)[:300].replace('|', '/')} |")
    L += ["", "## Evidence", "", "Used per test: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none") +
          f" · {len(rec.evidence) - len(used)} older or superseded result(s) not used", "",
          "| test | status | verdict | built | freshness | reason |", "|---|---|---|---|---|---|"]
    for e in sorted(used, key=lambda e: (e.freshness != "FRESH", e.test_id))[:200]:
        L.append(f"| `{e.test_id[:90]}` | {e.status} | {e.verdict or '-'} | {(e.built_sha or '-')[:8]} | {e.freshness} | {e.reason[:140].replace('|', '/')} |")
    if rec.waivers:
        L += ["", "## Waivers in force", *[f"- `{w.id}` {w.gate_id}: {w.reason} (owner {w.owner}, approved by {w.approved_by}, until {w.expires_at.isoformat()[:16]})"
                                           for w in rec.waivers]]
    if rec.open_defects:
        L += ["", f"## Open defects: {', '.join(f'{s}×{rec.open_defects.count(s)}' for s in sorted(set(rec.open_defects)))}"]
    L += ["", f"Replay digest `{rec.digest[:16]}` (`qa release replay {rec.product_id} {rec.id}`)", *[f"- {n}" for n in rec.notes], ""]
    return "\n".join(L)


__all__ = ["EvidenceRow", "ReleaseRecord", "StepStatus", "assess_release", "latest_release", "load_release", "render_release", "replay", "write_release"]
