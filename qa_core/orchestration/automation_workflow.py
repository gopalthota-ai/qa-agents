"""Automation & regression execution (Phase 3): quality package -> plugin bundles -> validate -> dry-run -> execute in the
kernel -> normalize -> classify -> bounded repair -> verify -> defects -> TestEdits -> gates -> release assessment."""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from agents import roles
from agents.base import AgentContext, digest
from execution.classifier import IDENTITY_USED, Evidence, classify, classify_with_model
from execution.defects import draft_defects, render_defect
from execution.edits import EditStore
from execution.repair import check_repair
from execution.verifier import verify
from intelligence.graph.model import EdgeType, NodeType, Snapshot
from intelligence.impact import impact
from intelligence.service import IntelligenceService
from plugins._sdk import Bundle, docker_available, get_plugin
from plugins._sdk.conventions import base_test_id
from plugins._sdk.sut import auth_env, build_service, detect_service, from_config, identity_env
from qa_core.coverage import coverage_audit, release_effect, requirement_coverage
from qa_core.kernel import build_kernel
from qa_core.policy_engine import decide, evaluate, load_policies
from qa_core.profiles import get_profile
from qa_core.schemas import (
    Approval,
    Budget,
    BundleRecord,
    ExecutionReport,
    ExecutionResult,
    FailureClass,
    JobStatus,
    QualityPackage,
    RepairAttempt,
    SafetyClass,
    StepStatus,
    TestEdit,
    TestEditKind,
)
from qa_core.schemas.common import now
from qa_core.security.redact import redact

DEFAULT_PLUGINS = ["pytest", "vitest", "playwright", "k6", "chaos", "semgrep", "gitleaks", "trivy", "migration", "schemathesis", "zap", "promptfoo"]
OPT_IN = {"playwright", "k6", "chaos", "schemathesis", "zap", "promptfoo"}          # heavy images or disruptive: generated and validated always, executed only when enabled
SUT_PLUGINS = {"k6", "chaos", "schemathesis", "zap", "promptfoo"}                   # need the product itself running as a sandbox service
PLAN_PLUGINS = {"k6", "chaos", "semgrep", "gitleaks", "trivy", "migration", "schemathesis", "zap", "promptfoo"}   # receive the full plan in build_job


@dataclass
class AutomationOptions:
    environment_id: str = "local-dev"
    profile: str = "standard"
    mode: str = "skeleton"            # skeleton | full
    plugins: list[str] = field(default_factory=lambda: list(DEFAULT_PLUGINS))
    include_regression: bool = True
    repair: bool = True
    max_repairs: int = 2
    execute: bool = True              # False -> generate/validate/dry-run only
    playwright_execute: bool = False  # large image; opt in (same as enable=["playwright"])
    k6_execute: bool = False
    full_suite: bool = False          # run every existing test instead of the regression selection (calibration / benchmarks)
    enable: list[str] = field(default_factory=list)   # opt-in executions: playwright | k6 | chaos | all
    approve_disruptive_by: str | None = None          # approver for disruptive (chaos) jobs in this run; creates an approval with a TTL
    approval_ttl_min: int = 30

    @property
    def service_level(self) -> bool:
        """Also run the generated pytest suite against the started product over HTTP (opt in: enable "service")."""
        return "all" in self.enable or "service" in self.enable

    def enabled(self, pid: str) -> bool:
        return "all" in self.enable or pid in self.enable or (pid == "playwright" and self.playwright_execute) or (pid == "k6" and self.k6_execute)


# -- plan construction from the graph ---------------------------------------------------------------
def _model_dict(store, snap: Snapshot, name: str | None) -> dict[str, Any] | None:
    if not name:
        return None
    short = str(name).replace("list[", "").rstrip("]").split(".")[-1].split("|")[0].strip()
    for n in store.nodes(snap.id, type=NodeType.SYMBOL):
        if n.name == short and n.attrs.get("kind") == "class":
            return {"name": short, "fields": n.attrs.get("fields", []), "field_types": n.attrs.get("field_types", {}), "field_required": n.attrs.get("field_required", {})}
    return None


def _table_access(store, snap: Snapshot, endpoint_id: str, out_adj: dict[str, list[Any]], depth: int = 3) -> tuple[dict[str, int], dict[str, int]]:
    """Tables a request to this endpoint reads/writes with the hop distance from the handler (CALLS edges, up to `depth`).
    Distance separates the resource an endpoint serves (depth 0-1) from tables touched by shared dependencies such as auth."""
    handlers = [e.dst for e in out_adj.get(endpoint_id, []) if e.type == EdgeType.ROUTES_TO]
    seen: set[str] = set()
    frontier = list(handlers)
    reads: dict[str, int] = {}
    writes: dict[str, int] = {}
    for d in range(depth + 1):
        nxt: list[str] = []
        for sid in frontier:
            if sid in seen:
                continue
            seen.add(sid)
            for e in out_adj.get(sid, []):
                if e.type == EdgeType.READS and e.dst.startswith("table:"):
                    reads[e.dst[6:]] = min(d, reads.get(e.dst[6:], d))
                elif e.type == EdgeType.WRITES and e.dst.startswith("table:"):
                    writes[e.dst[6:]] = min(d, writes.get(e.dst[6:], d))
                elif e.type == EdgeType.CALLS and e.dst.startswith("symbol:"):
                    nxt.append(e.dst)
        frontier = nxt
    return reads, writes


def _deps_reached(store, snap: Snapshot, endpoint_id: str, out_adj: dict[str, list[Any]], depth: int = 5) -> list[str]:
    """External dependencies a request to this endpoint can reach through CALLS edges (names of dependency nodes)."""
    frontier = [e.dst for e in out_adj.get(endpoint_id, []) if e.type == EdgeType.ROUTES_TO]
    seen: set[str] = set()
    deps: list[str] = []
    for _ in range(depth + 1):
        nxt: list[str] = []
        for sid in frontier:
            if sid in seen:
                continue
            seen.add(sid)
            for e in out_adj.get(sid, []):
                if e.type == EdgeType.CALLS and e.dst.startswith("dependency:") and e.dst[11:] not in deps:
                    deps.append(e.dst[11:])
                elif e.type == EdgeType.CALLS and e.dst.startswith("symbol:"):
                    nxt.append(e.dst)
        frontier = nxt
    return deps


TENANT_HEADER_RE = re.compile(r"tenant|org(anization)?_id|account_id|workspace_id", re.IGNORECASE)


def tenant_header(store, snap: Snapshot) -> str | None:
    """The HTTP header the product uses to select a tenant, if any function reads one (e.g. `x_tenant_id: str = Header(...)`).
    A product-wide convention: tenant-scoped endpoints must refuse a value that is not the caller's own tenant."""
    for n in store.nodes(snap.id, type=NodeType.SYMBOL):
        for h in n.attrs.get("header_params") or []:
            if TENANT_HEADER_RE.search(h):
                return "-".join(part.capitalize() for part in h.replace("-", "_").split("_"))
    return None


def tenant_header_readers(store, snap: Snapshot) -> set[str]:
    return {n.id for n in store.nodes(snap.id, type=NodeType.SYMBOL) if any(TENANT_HEADER_RE.search(h) for h in n.attrs.get("header_params") or [])}


def _reaches(store, endpoint_id: str, out_adj: dict[str, list[Any]], targets: set[str], depth: int = 3) -> bool:
    """Does a request to this endpoint run through one of `targets` (handler, dependencies it declares, callees up to `depth`)?"""
    frontier = [e.dst for e in out_adj.get(endpoint_id, []) if e.type == EdgeType.ROUTES_TO]
    seen: set[str] = set()
    for _ in range(depth + 1):
        nxt: list[str] = []
        for sid in frontier:
            if sid in seen:
                continue
            seen.add(sid)
            if sid in targets:
                return True
            nxt += [e.dst for e in out_adj.get(sid, []) if e.type == EdgeType.CALLS and e.dst.startswith("symbol:")]
        frontier = nxt
    return False


def endpoint_dicts(store, snap: Snapshot, ids: list[str]) -> list[dict[str, Any]]:
    out = []
    out_adj, _ = store.adjacency(snap.id, types={EdgeType.ROUTES_TO, EdgeType.CALLS, EdgeType.READS, EdgeType.WRITES})
    t_header = tenant_header(store, snap)
    readers = tenant_header_readers(store, snap)
    for eid in ids:
        n = store.node(snap.id, eid)
        if n is None or n.type != NodeType.ENDPOINT:
            continue
        body = next(iter(n.attrs.get("body_params", {}).values()), None)
        rm = _model_dict(store, snap, n.attrs.get("response_model"))
        reads, writes = _table_access(store, snap, n.id, out_adj)
        deps_reached = _deps_reached(store, snap, n.id, out_adj)
        depths = {**reads, **{t: min(d, reads.get(t, d)) for t, d in writes.items()}}
        nearest = min(depths.values(), default=None)
        out.append({"id": n.id, "method": n.attrs["method"], "path": n.attrs["path"], "authenticated": bool(n.attrs.get("authenticated")),
                    "tenant_scoped": bool(n.attrs.get("tenant_scoped")), "roles": n.attrs.get("roles") or [], "path_params": n.attrs.get("path_params") or [],
                    "body_model": _model_dict(store, snap, body), "response_fields": (rm or {}).get("fields", []), "handler": n.attrs.get("handler"),
                    "tables_read": sorted(reads, key=lambda t: (reads[t], t)), "tables_written": sorted(writes, key=lambda t: (writes[t], t)),
                    "primary_tables": sorted(t for t, d in depths.items() if d == nearest),
                    "tenant_header": t_header if n.attrs.get("tenant_scoped") and _reaches(store, n.id, out_adj, readers) else None, "dependencies": deps_reached})
    return out


def build_plan(svc: IntelligenceService, pkg: QualityPackage, snap: Snapshot, repo_root: Path, audit=None) -> dict[str, Any]:
    store = svc.store
    all_eps = [n.id for n in store.nodes(snap.id, type=NodeType.ENDPOINT)]
    case_eps = {n for c in pkg.test_cases for n in c.trace.node_ids if n.startswith("endpoint:")}
    imp_eps = set(pkg.impact_summary.get("endpoints", []))
    endpoints = endpoint_dicts(store, snap, sorted(case_eps | imp_eps | set(all_eps)))
    flag_mods = {n.id: n.attrs.get("defined_in") for n in store.nodes(snap.id, type=NodeType.FLAG)}
    cases = []
    req_text = {r.id: r.text for r in pkg.requirements}
    for c in pkg.test_cases:
        flags = [n for n in c.trace.node_ids if n.startswith("flag:")]
        nodes = list(c.trace.node_ids)
        own = next((rid for rid in c.trace.requirement_ids if c.title.startswith(f"{rid}:")), None)
        if own and own in req_text:
            # a case designed from a requirement targets the endpoint the requirement is about first
            from qa_core.requirements import subject_first
            nodes = subject_first(req_text[own], nodes)
        cases.append({"id": c.id, "title": c.title, "capability_id": c.capability_id, "node_ids": nodes, "steps": c.steps, "expected": c.expected,
                      "preconditions": c.preconditions, "requirement_ids": list(c.trace.requirement_ids), "requirement_text": req_text.get(own or "", ""),
                      "flag_module": next((flag_mods.get(f) for f in flags if flag_mods.get(f)), None), "automation_target": c.automation_target})
    # TS symbols impacted or changed
    ts_ids = [s for s in pkg.impact_summary.get("impacted", []) if s.startswith("symbol:") and re.search(r"\.(ts|tsx|js|jsx):", s)]
    ts_symbols = []
    for sid in ts_ids:
        n = store.node(snap.id, sid)
        if n is None or n.attrs.get("kind") in ("test",):
            continue
        case = next((c for c in cases if sid in c["node_ids"]), None)
        ts_symbols.append({"id": n.id, "path": n.path, "name": n.name, "exported": bool(n.attrs.get("exported", True)), "kind": n.attrs.get("kind", "function"),
                           "case_id": case["id"] if case else None, "capability_id": case["capability_id"] if case else "unit"})
    ui_routes = [{"id": n.id, "path": n.attrs.get("route") or n.attrs.get("path") or "/", "name": n.name} for n in store.nodes(snap.id, type=NodeType.COMPONENT)
                 if n.attrs.get("route")]
    cohorts = [{"id": a.cohort_id, "concurrent_users": None, "risk": a.risk, "flags": next((c.get("flags") for c in a.representative_configs if c.get("flags")), {})}
               for a in pkg.cohorts.affected]
    cfg = svc.product_config(pkg.product_id)
    prof = svc.profile(pkg.product_id)
    slos = dict(cfg.get("slos") or (prof.slos if prof else {}) or {})
    dependencies = list(cfg.get("dependencies") or (prof.dependencies if prof else []) or [])
    # dependencies the code calls (graph) that nobody declared: proxied through a default stub and marked assumed
    known = {d.get("name") for d in dependencies} | {d.get("env") for d in dependencies}
    for n in store.nodes(snap.id, type=NodeType.DEPENDENCY):
        if n.name in known or (n.attrs.get("env") and n.attrs.get("env") in known):
            continue
        dependencies.append({"name": n.name, "kind": n.attrs.get("kind", "http"), "env": n.attrs.get("env"), "port": 9000, "discovered": True, "assumed": True,
                             "stub": {"json": {}, "mode": "naive_llm"} if n.attrs.get("kind") == "llm" else {"json": {}}, "node_id": n.id})
    items_of = lambda dom: [it.model_dump() for pl in pkg.domain_plans if pl.domain == dom for it in pl.items]
    # regression selection per plugin
    sel_py, sel_ts = [], []
    for tid in pkg.regression.selected:
        raw = tid.split(":", 1)[1] if tid.startswith("test:") else tid
        path = raw.split("::", 1)[0]
        if path.endswith(".py"):
            sel_py.append(raw)
        elif re.search(r"\.(test|spec)\.(ts|tsx|js|jsx)$", path) and path not in sel_ts:
            sel_ts.append(path)
    return {"product_id": pkg.product_id, "repo_root": str(repo_root), "endpoints": endpoints, "cases": cases, "ts_symbols": ts_symbols, "ui_routes": ui_routes,
            "cohorts": cohorts, "selection": {"pytest": sel_py, "vitest": sel_ts}, "audit": audit, "head_sha": pkg.changeset.head_sha,
            "changed_symbols": [s.node_id for s in pkg.changeset.symbols], "known_paths": [e["path"] for e in endpoints],
            "service_config": cfg.get("service"), "identities": list(cfg.get("identities") or []), "seed": list(cfg.get("seed") or []), "slos": slos, "dependencies": dependencies, "security_config": cfg.get("security") or {},
            "dependency_changes": [d.name for d in pkg.changeset.dependency_changes], "changed_migrations": list(pkg.changeset.migrations),
            "migrations_config": cfg.get("migrations") or {},
            "tenancy_matrix": _is(pkg, "tenant_isolation", ("MANDATORY",)) or _is(pkg, "authorization", ("MANDATORY",)),
            "cohort_configs": cohort_configs(pkg, cfg.get("flags")) if _is(pkg, "configuration_combination", ("MANDATORY", "RECOMMENDED")) or
            _is(pkg, "feature_interaction", ("MANDATORY", "RECOMMENDED")) else [],
            "chaos_items": items_of("chaos_resilience"), "perf_items": items_of("performance"), "security_items": items_of("security_privacy")}


def cohort_configs(pkg: QualityPackage, flags_cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Representative customer configurations (flag assignments from the pairwise cohort matrix) the suite is re-run under. Needs the
    product to accept flag overrides from an environment variable: config.flags = {env: VAR, format: json|csv}."""
    if not flags_cfg or not flags_cfg.get("env"):
        return []
    rows = pkg.cohorts.matrix if pkg.cohorts else []
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        flags = {k[5:]: v == "on" for k, v in row.items() if k.startswith("flag:")}
        if not flags:
            continue
        label = ",".join(f"{k}:{'on' if v else 'off'}" for k, v in sorted(flags.items()))
        fmt = str(flags_cfg.get("format", "json"))
        value = json.dumps(flags) if fmt == "json" else ",".join(f"{k}={'1' if v else '0'}" for k, v in sorted(flags.items()))
        seen.setdefault(label, {"label": label, "flags": flags, "env": {str(flags_cfg["env"]): value}, "cohorts": [a.cohort_id for a in pkg.cohorts.affected]})
    return list(seen.values())[:6]


def _is(pkg: QualityPackage, capability: str, classes: tuple[str, ...]) -> bool:
    d = pkg.applicability.get(capability)
    return bool(d and d.classification.value in classes)


def ensure_service(plan: dict[str, Any], repo_root: Path, audit=None) -> str | None:
    """Build (once per run) the product-under-test image and put its ServiceSpec on the plan; returns a reason when impossible."""
    if plan.get("service"):
        return None
    cfg = plan.get("service_config")
    sc = from_config(cfg) if cfg else detect_service(repo_root)
    if sc is None:
        return "no runnable service detected (`qa product service <id> --detect` or configure `service` in products.yaml)"
    try:
        spec = build_service(sc, repo_root, audit=audit)
    except Exception as e:  # noqa: BLE001
        return f"product image build failed: {str(e)[:400]}"
    plan["service"] = {"spec": spec.model_dump(mode="json"), "config": sc.to_dict()}
    return None


def full_selection(store, snap: Snapshot) -> dict[str, list[str]]:
    """Every existing test file per plugin: the calibration run that measures what the regression selection missed."""
    py, ts = set(), set()
    for n in store.nodes(snap.id, type=NodeType.TEST):
        if not n.path:
            continue
        if n.path.endswith(".py"):
            py.add(n.path)
        elif re.search(r"\.(test|spec)\.(ts|tsx|js|jsx)$", n.path):
            ts.add(n.path)
    return {"pytest": sorted(py), "vitest": sorted(ts)}


# -- execution ------------------------------------------------------------------------------------------
def _test_id_candidates(meta_tests: dict[str, dict], result_id: str) -> dict | None:
    result_id = base_test_id(result_id)
    if result_id in meta_tests:
        return meta_tests[result_id]
    tail = result_id.split("::", 1)[-1]
    for k, v in meta_tests.items():
        if k.endswith("::" + tail) or k.split("::", 1)[-1] == tail:
            return v
    return None


def _file_for_test(bundle: Bundle, test_id: str) -> str | None:
    path = test_id.split(":", 1)[-1].split("::", 1)[0]
    for p in bundle.files:
        if p == path or p.endswith(path) or path.endswith(p):
            return p
    return None


def run_automation(svc: IntelligenceService, pkg: QualityPackage, opts: AutomationOptions, gateway=None, progress=None) -> ExecutionReport:
    log = progress or (lambda _m: None)
    prof = get_profile(opts.profile)
    svc.require_code(pkg.product_id, "Generating and running tests")
    repo_root = svc.repo_root(pkg.product_id)
    snap = svc.store.snapshot(pkg.changeset.head_snapshot_id) if pkg.changeset.head_snapshot_id else svc.latest(pkg.product_id)
    if pkg.workflow == "feature" and snap is not None and not snap.stats.get("files"):
        from intelligence.service import ProductRegistryError
        raise ProductRegistryError(f"analysis {pkg.run_id} was made before the product had code; run the requirements analysis again "
                                   "now that the repository is attached, then generate tests from the new analysis")
    kernel = build_kernel(svc.workspace / "kernel")
    env = kernel.ctx.environments.get(opts.environment_id)
    edits = EditStore(svc.workspace)
    report = ExecutionReport(product_id=pkg.product_id, package_run_id=pkg.run_id, environment_id=env.id, profile=prof.name, mode=opts.mode)
    plan = build_plan(svc, pkg, snap, repo_root, audit=kernel.ctx.audit)
    if opts.full_suite:
        plan["selection"] = full_selection(svc.store, snap)
        report.notes.append("full suite: regression selection replaced by every existing test (calibration run)")
    elif not opts.include_regression:
        plan["selection"] = {k: [] for k in plan["selection"]}
    budget = Budget(profile=prof.name, token_budget=prof.token_budget, wallclock_budget_s=prof.wallclock_s)
    ctx = AgentContext(gateway=gateway, profile=prof, product=svc.profile(pkg.product_id), store=svc.store, snap=snap, budget=budget,
                       known_nodes={n.id for n in svc.store.nodes(snap.id)}, workspace=pkg.product_id)
    seeds = [s for s in pkg.changeset.seeds if svc.store.node(snap.id, s)]
    imp = impact(svc.store, snap.id, seeds) if seeds else None
    digest_text = digest(svc.store, snap, pkg.changeset, imp) if imp else ""
    docker = docker_available()
    if not docker and opts.execute:
        report.notes.append("docker unavailable: generated and validated only; nothing executed (NOT_RUN)")
    all_results: list[ExecutionResult] = []
    cap_of_job: dict[str, list[str]] = {}
    cap_of_result: dict[str, list[str]] = {}
    test_meta: dict[str, dict] = {}
    approvals: dict[str, Approval] = {}
    bundles: dict[str, Bundle] = {}
    plugin_objs: dict[str, Any] = {}
    plugin_of_job: dict[str, str] = {}
    generated_files = validated_files = 0
    for pid in opts.plugins:
        plugin = get_plugin(pid)
        det = plugin.discover(repo_root)
        plan_p = {**plan, "selection": plan["selection"].get(pid, [])}
        bundle = plugin.generate(plan_p, det.conventions, opts.mode)
        rec = BundleRecord(plugin_id=pid, mode=opts.mode, files=sorted(bundle.files), case_ids=sorted({m.get("case_id") for m in bundle.tests.values() if m.get("case_id")}),
                           capability_ids=sorted({m["capability_id"] for m in bundle.tests.values()}), validation_ok=False)
        report.bundles.append(rec)
        if not bundle.files and not bundle.selection:
            rec.skipped_reason = "nothing to generate or select" + (f" ({'; '.join(bundle.notes[:2])})" if bundle.notes else "")
            if not det.present:
                rec.skipped_reason = f"{pid} not present in repository; " + rec.skipped_reason
            continue
        if pid == "playwright" and not det.present and not plan["ui_routes"]:
            # no project of that kind and nothing UI-shaped: keep the generated plan as an artifact, do not execute
            rec.validation_ok = plugin.validate(bundle).ok
            rec.skipped_reason = f"{pid}: no project in repository; bundle kept as planning artifact (execution opt-in)"
            _propose_edits(edits, pkg, bundle, pid, report, validation_ok=rec.validation_ok)
            continue
        # LLM authoring for cases without a template (full mode only)
        if opts.mode == "full" and gateway is not None and pid == "pytest":
            _llm_author(ctx, digest_text, plan_p, bundle, det.conventions, report)
        generated_files += len(bundle.files)
        v = plugin.validate(bundle)
        rec.validation_ok, rec.validation_messages = v.ok, v.messages[:20]
        if v.ok:
            validated_files += len(bundle.files)
        dr = plugin.dry_run(bundle, env)
        rec.dry_run_ok, rec.dry_run_messages = dr.ok, dr.messages[:10]
        test_meta.update(bundle.tests)
        if not v.ok:
            report.notes.append(f"{pid}: validation failed; not executed")
            _propose_edits(edits, pkg, bundle, pid, report, validation_ok=False)
            continue
        if not opts.execute or not docker or (pid in OPT_IN and not opts.enabled(pid)):
            rec.skipped_reason = rec.skipped_reason or ("execution disabled" if not opts.execute else ("docker unavailable" if not docker else f"{pid} execution is opt-in (--enable {pid})"))
            _propose_edits(edits, pkg, bundle, pid, report, validation_ok=True)
            continue
        if pid in SUT_PLUGINS:
            log(f"{pid}: building the product image")
            why = ensure_service(plan, repo_root, audit=kernel.ctx.audit)
            if why:
                rec.skipped_reason = why
                report.notes.append(f"{pid}: {why}")
                continue
            plan_p["service"] = plan["service"]
        log(f"{pid}: preparing image")
        prep = plugin.prepare(env, plan_p)
        if not prep.ok:
            rec.skipped_reason = f"prepare failed: {'; '.join(prep.messages)[:300]}"
            report.notes.append(f"{pid}: {rec.skipped_reason}")
            continue
        runs: list[dict[str, Any]] = [{}]
        if pid == "chaos":
            runs = [{"experiment": x} for x in json.loads(bundle.files.get("qa_generated/chaos-experiments.json", "[]"))] or [{}]
        elif pid == "pytest" and plan.get("cohort_configs"):
            # configuration matrix: the same suite once per representative customer configuration (flags via the product's env variable)
            runs += [{"extra_env": c["env"], "capability_ids": ["configuration_combination", "feature_interaction"], "_config": c["label"]} for c in plan["cohort_configs"]]
            report.notes.append(f"configuration matrix: {len(plan['cohort_configs'])} customer configurations: " + "; ".join(c["label"] for c in plan["cohort_configs"]))
        if pid == "pytest" and opts.service_level:
            why = ensure_service(plan, repo_root, audit=kernel.ctx.audit)
            if why:
                report.notes.append(f"service-level tests not run: {why}")
            else:
                runs.append({"level": "service", "service_spec": plan["service"]["spec"]})
                report.notes.append("generated API tests also run against the started product over HTTP (service level)")
        for extra in runs:
            config_label = extra.pop("_config", None)
            results, job = _execute(kernel, plugin, bundle, env, pkg, repo_root, plan_p, log, harness_only=(pid == "playwright" and not env.base_url),
                                    approvals=approvals, opts=opts, **extra)
            rec.job_id, rec.job_status = job.id, job.status.value
            bundles[pid], plugin_of_job[job.id] = bundle, pid
            plugin_objs[pid] = plugin
            man = kernel.ctx.evidence.manifest(job.id)
            rec.manifest_attested = bool(man and man.attestation)
            cap_of_job[job.id] = list(job.capability_ids)
            # classify, repair (bounded), verify
            results = _postprocess(kernel, plugin, bundle, env, pkg, repo_root, plan_p, results, job, ctx, digest_text, opts, report, test_meta, cap_of_job, log)
            for r in results:
                meta = _test_id_candidates(bundle.tests, r.test_id)
                # scope for later releases: generated/policy tests name their graph nodes; existing tests are graph nodes themselves
                r.node_ids = list(meta.get("node_ids") or []) if meta else ([r.test_id] if r.test_id.startswith("test:") else [])
                r.case_id = (meta or {}).get("case_id")
                if config_label:
                    r.message = f"[config {config_label}] {r.message}".strip()
                    cap_of_result.setdefault(r.test_id, [meta["capability_id"]] if meta else ["regression"])
                    r.capability_ids = list(cap_of_result[r.test_id])
                    continue
                cap_of_result[r.test_id] = [meta["capability_id"]] if meta else (["regression"] if pid in ("pytest", "vitest", "playwright") else list(job.capability_ids)[:1])
                r.capability_ids = list(cap_of_result[r.test_id])
            all_results += results
        _propose_edits(edits, pkg, bundle, pid, report, validation_ok=True, results=results)
    # mutation testing: do the tests notice small defects in the code behind the requirements?
    if opts.enabled("mutation") and "pytest" in bundles:
        report.mutation = _run_mutation(kernel, svc, snap, pkg, plugin_objs["pytest"], bundles["pytest"], env, repo_root, plan, all_results, log)
    # verifier verdict onto results for the gate evaluation
    report.results = all_results
    # defects
    authors = _authors(svc, snap, pkg)
    report.defects = draft_defects(pkg.product_id, all_results, report.classifications, test_meta, plan["changed_symbols"], svc.store, snap, authors)
    for d in report.defects:
        d.head_sha = plan["head_sha"]
        d.repro = _repro_for(d, bundles, plugin_of_job)
    # gates with real evidence
    ps = load_policies()
    trusted = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    report.gates = evaluate(ps, matrix=pkg.applicability, results=all_results, store=kernel.ctx.evidence, trusted_keys=trusted, candidate_build=plan["head_sha"],
                            capability_of_job=cap_of_job, capability_of_result=cap_of_result)
    report.release = decide(ps, report.gates, pkg.run_id, plan["head_sha"])
    unknown = [c for c in report.classifications if c.failure_class in (FailureClass.UNKNOWN, FailureClass.INCONCLUSIVE, FailureClass.SUSPECTED_PRODUCT_DEFECT)]
    if unknown and report.release.decision == "RELEASE":
        # an unexplained or suspected failure is never silently a pass: it holds the release until a person triages it
        report.release.decision = "HOLD"
        report.release.required_actions.append(f"triage {len(unknown)} failure(s) without an established cause: " + ", ".join(c.test_id.split("::")[-1] for c in unknown[:5]))
    # requirement coverage: executed, verified outcomes per requirement, not planned coverage
    report.requirement_coverage = requirement_coverage(pkg, all_results, report.classifications, test_meta)
    effect, actions = release_effect(report.requirement_coverage)
    if effect == "BLOCKED" or (effect == "HOLD" and report.release.decision == "RELEASE"):
        report.release.decision = effect
    report.release.required_actions += actions
    report.coverage_audit = coverage_audit(pkg, report.requirement_coverage, all_results, test_meta, report.release.decision, report.mutation)
    executed = [r for r in all_results if r.status in (StepStatus.PASS, StepStatus.FAIL)]
    gen_results = [r for r in all_results if _test_id_candidates(test_meta, r.test_id) is not None]
    report.metrics = {"generated_files": generated_files, "validated_files": validated_files, "compile_rate": round(validated_files / generated_files, 3) if generated_files else None,
                      "generated_tests": len(test_meta), "generated_executed": len([r for r in gen_results if r.status in (StepStatus.PASS, StepStatus.FAIL)]),
                      "execution_rate": round(len([r for r in gen_results if r.status in (StepStatus.PASS, StepStatus.FAIL)]) / len(test_meta), 3) if test_meta else None,
                      "results": len(all_results), "passed": len([r for r in all_results if r.status == StepStatus.PASS]), "failed": len([r for r in all_results if r.status == StepStatus.FAIL]),
                      "errors": len([r for r in all_results if r.status == StepStatus.ERROR]), "verified": len([v for v in report.verifier if v.verdict == "VERIFIED"]),
                      "contradicted": len([v for v in report.verifier if v.verdict == "CONTRADICTED"]),
                      "classes": {k.value: len([c for c in report.classifications if c.failure_class == k]) for k in FailureClass if any(c.failure_class == k for c in report.classifications)},
                      "repairs_blocked": len([r for r in report.repairs if not r.accepted]), "defects": len(report.defects), "llm_calls": ctx.budget.calls,
                      "executed_total": len(executed)}
    report.notes += [f"skipped: {s}" for s in ctx.budget.skipped[:10]]
    if report.defects:
        # the defect ledger deduplicates across runs; drafts wait for triage (`qa defect approve`)
        from execution.defect_store import DefectStore

        new, seen = DefectStore(svc.workspace, audit=kernel.ctx.audit).ingest(report)
        report.notes.append(f"defect ledger: {len(new)} new draft(s), {len(seen)} occurrence(s) of known open defects")
    return report


def _repro_for(d, bundles: dict[str, Bundle], plugin_of_job: dict[str, str]) -> dict[str, Any]:
    """What a fix verification needs to re-run exactly the failing checks: the plugin, the generated files that hold the failing tests,
    their metadata, and the existing tests to select."""
    pid = next((plugin_of_job[j] for j in d.job_ids if j in plugin_of_job), None)
    if pid is None:
        return {}
    bundle = bundles.get(pid)
    files: dict[str, str] = {}
    tests: dict[str, dict] = {}
    selection: list[str] = []
    for tid in d.test_ids:
        meta = _test_id_candidates(bundle.tests, tid) if bundle else None
        raw = tid.split(":", 1)[1] if tid.startswith("test:") else tid
        path = raw.split("::", 1)[0]
        if meta is not None:
            tests[tid] = meta
            for fp, content in (bundle.files if bundle else {}).items():
                if fp == path or fp.endswith("/" + path) or path.endswith(fp):
                    files[fp] = content
        elif tid.startswith("test:"):
            selection.append(raw)
    if bundle and not files and tests:
        files = dict(bundle.files)   # plan-derived plugins (scanners, k6, contracts): small configs, kept whole
    for fp in list(files):
        init = fp.rsplit("/", 1)[0] + "/__init__.py" if "/" in fp else None
        if init and bundle and init in bundle.files:
            files[init] = bundle.files[init]
    return {"plugin": pid, "files": files, "tests": tests, "selection": selection}


def _execute(kernel, plugin, bundle: Bundle, env, pkg: QualityPackage, repo_root: Path, plan: dict, log, harness_only: bool = False,
             approvals: dict[str, Approval] | None = None, opts: AutomationOptions | None = None, **extra: Any):
    kwargs: dict[str, Any] = {"repo_root": repo_root, **extra}
    if plugin.meta.id == "playwright":
        kwargs["harness_only"] = harness_only
    if plugin.meta.id in PLAN_PLUGINS:
        kwargs["plan"] = plan
    if plugin.meta.id == "pytest" and plan.get("service_config"):
        # in-process tests see the same test-environment settings as the running service, and the configured test identity
        sc = from_config(plan["service_config"])
        svc_env = {k: str(v) for k, v in (plan["service_config"].get("env") or {}).items()}
        kwargs["extra_env"] = {**svc_env, **auth_env(sc), **identity_env(plan.get("identities") or [], sc), **(extra.get("extra_env") or {})}
        kwargs["dependencies"] = plan.get("dependencies") or []
    job = plugin.build_job(bundle, env, workspace_id="default", product_id=pkg.product_id, **kwargs)
    if job.safety_class != SafetyClass.BENIGN and opts is not None and opts.approve_disruptive_by and approvals is not None:
        # one approval per run and safety class, with a TTL; recorded in the audit log by the environment registry
        key = f"env:{env.id}:{job.safety_class.value}"
        if key not in approvals:
            approvals[key] = Approval(approver=opts.approve_disruptive_by, scope=key, reason=f"automation run for {pkg.run_id}",
                                      expires_at=now() + timedelta(minutes=opts.approval_ttl_min))
            kernel.ctx.environments.add_approval(approvals[key])
        job.approval_id = approvals[key].id
    job.application_build_digest = plan["head_sha"]
    job.repository_commits = {str(repo_root.name): plan["head_sha"] or ""}
    job.test_version_sha = plan["head_sha"]
    kernel.submit(job)
    if job.status != JobStatus.AUTHORIZED:
        log(f"{plugin.meta.id}: job rejected: {job.status_reason}")
        return [ExecutionResult(job_id=job.id, test_id=f"{plugin.meta.id}:session", status=StepStatus.ERROR, message=f"rejected: {job.status_reason}")], job
    log(f"{plugin.meta.id}: running {len(bundle.tests)} generated + {len(bundle.selection)} selected tests in {env.id} (docker)")
    kernel.run(job.id, "docker", plugin.meta.version)
    evs = kernel.ctx.evidence.for_job(job.id)
    results = plugin.normalize(job, evs, kernel.ctx.evidence.read)
    for r in results:
        r.message = redact(r.message)
    return results, job


def _postprocess(kernel, plugin, bundle, env, pkg, repo_root, plan, results, job, ctx, digest_text, opts, report, test_meta, cap_of_job, log):
    evs = kernel.ctx.evidence.for_job(job.id)
    read = kernel.ctx.evidence.read
    stderr = next((read(e).decode(errors="replace") for e in evs if e.labels.get("stream") == "stderr"), "")
    exit_code = None
    exit_ev = next((e for e in evs if e.labels.get("file") == "exit.txt"), None)
    if exit_ev:
        try:
            exit_code = int(read(exit_ev).decode().strip())
        except ValueError:
            exit_code = None
    final: list[ExecutionResult] = []
    # evidence shared by every result of this job (see execution/classifier.Evidence)
    fresh_data = any(d.get("kind") == "db" for d in (plan.get("dependencies") or [])) and not plan.get("seed")
    tests_started = any(r.test_id.startswith("test:") or "::" in r.test_id for r in results)
    identity_valid = None
    for r in results:
        if r.status == StepStatus.PASS:
            fn = _function_source(bundle, r.test_id)
            if fn and IDENTITY_USED.search(fn):
                identity_valid = True
                break
    for r in results:
        meta = _test_id_candidates(bundle.tests, r.test_id)
        generated = meta is not None
        src_path = _file_for_test(bundle, r.test_id) if generated else None
        source = bundle.files.get(src_path) if src_path else None
        ev = Evidence(test_source=_function_source(bundle, r.test_id) if generated else None, identity_valid=identity_valid,
                      fresh_data=fresh_data if plugin.meta.id == "pytest" else None, tests_started=tests_started)
        c = classify(r, generated=generated, policy_test=bool(meta and meta.get("policy")), exit_code=exit_code, stderr=stderr if r.status == StepStatus.ERROR else "",
                     evidence=ev)
        failed_src = _failure_source(bundle, repo_root, r.test_id, generated) if r.status != StepStatus.PASS else None
        if c.failure_class in (FailureClass.UNKNOWN, FailureClass.INCONCLUSIVE) and r.status != StepStatus.PASS:
            c = classify_with_model(ctx, c, r, failed_src)
        if r.status != StepStatus.PASS:
            c.test_source = failed_src            # kept with the run, so a label recorded later carries what the classifier saw
            report.classifications.append(c)
        # bounded repair only for test mistakes the evidence confirms: a suspected or inconclusive failure is never "repaired" away
        if c.failure_class == FailureClass.TEST_DEFECT and c.confirmed and generated and opts.repair and src_path and source is not None and ctx.gateway is not None:
            r, repaired = _repair_loop(kernel, plugin, bundle, env, pkg, repo_root, plan, r, src_path, source, ctx, digest_text, opts, report, cap_of_job, log)
            if repaired:
                evs = kernel.ctx.evidence.for_job(r.job_id)
                source = bundle.files.get(src_path)
        v = verify(r, evs, read, source)
        r.verifier_verdict = v.verdict
        report.verifier.append(v)
        final.append(r)
    return final


def _mutation_test_files(results: list[ExecutionResult], rel) -> list[str]:
    """The Python test files that ran in process (other runners' tests, e.g. vitest, and service-level reruns are left out)."""
    files = {base_test_id(r.test_id)[len("test:"):].split("::")[0] for r in results
             if r.test_id.startswith("test:") and not r.test_id.endswith(" @service")}
    return sorted(rel(f) for f in files if f.endswith(".py"))


def _run_mutation(kernel, svc, snap, pkg, plugin, bundle: Bundle, env, repo_root: Path, plan: dict, results: list[ExecutionResult], log) -> dict[str, Any]:
    from intelligence.graph.model import EdgeType
    from plugins._sdk.conventions import python_project_root
    from qa_core.mutation import make_mutants, score, spec_json
    targets: dict[str, dict[str, list[str]]] = {}

    def add(node, rid: str) -> None:
        if node is None or not node.path or not node.path.endswith(".py") or "/tests/" in f"/{node.path}" or node.path.startswith("tests/"):
            return
        fn = node.name.split(".")[-1]
        targets.setdefault(node.path, {}).setdefault(fn, [])
        targets[node.path][fn] = sorted({*targets[node.path][fn], rid})

    for r in pkg.requirements:
        for nid in r.mapped_nodes:
            if not nid.startswith("symbol:"):
                continue
            node = svc.store.node(snap.id, nid)
            add(node, r.id)
            # the checks often live one call away (an access-control dependency, a helper that enforces the limit)
            for e in svc.store.edges(snap.id, src=nid, type=EdgeType.CALLS):
                if e.dst.startswith("symbol:"):
                    add(svc.store.node(snap.id, e.dst), r.id)
    mutants = make_mutants(repo_root, targets)
    if not mutants:
        return {"note": "no Python functions behind the requirements to mutate", "mutants": 0}
    proj = python_project_root(repo_root)
    rel = (lambda t: t[len(proj) + 1:] if proj and t.startswith(proj + "/") else t)
    for m in mutants:
        m.path = rel(m.path)
    # the tests that ran: generated files and the selected existing tests, relative to the project folder pytest runs from
    tests = _mutation_test_files(results, rel)
    if not tests:
        return {"note": "no executed pytest tests to judge mutants with", "mutants": len(mutants)}
    log(f"mutation: {len(mutants)} mutants in {len(targets)} file(s), judged by {len(tests)} test file(s)")
    job = plugin.build_job(bundle, env, workspace_id="default", product_id=pkg.product_id, repo_root=repo_root, selection=[],
                           mutation_spec=spec_json(mutants, tests), extra_env={}, dependencies=plan.get("dependencies") or [])
    job.quota.timeout_s = max(job.quota.timeout_s, 60 * len(mutants) + 300)
    job.application_build_digest = plan["head_sha"]
    kernel.submit(job)
    if job.status != JobStatus.AUTHORIZED:
        return {"note": f"mutation job rejected: {job.status_reason}", "mutants": len(mutants)}
    kernel.run(job.id, "docker", plugin.meta.version)
    ev = next((e for e in kernel.ctx.evidence.for_job(job.id) if e.labels.get("file") == "mutation-report.json"), None)
    if ev is None:
        return {"note": f"mutation job produced no report ({job.status.value})", "mutants": len(mutants)}
    rep = json.loads(kernel.ctx.evidence.read(ev))
    outcomes = {m["id"]: m for m in rep.get("mutants", [])}
    out = score(mutants, outcomes)
    out["baseline_passing"] = len(rep.get("baseline_passing", []))
    if rep.get("baseline_problem"):
        out["note"] = "mutants not judged: " + rep["baseline_problem"]
        log(f"mutation: {out['note'][:300]}")
    out["details"] = [{"id": m.id, "path": m.path, "line": m.line, "symbol": m.symbol, "operator": m.operator, "description": m.description,
                       "requirement_ids": m.requirement_ids, "outcome": outcomes.get(m.id, {}).get("outcome", "NOT_RUN"),
                       "killed_by": outcomes.get(m.id, {}).get("killed_by", [])} for m in mutants]
    log(f"mutation: score {out['score']} ({out['killed']} of {out['ran']} killed)")
    return out


def _function_source(bundle: Bundle, test_id: str) -> str | None:
    """Source of one test function (or method) from the bundle, by its pytest node id; None when it is not a generated test."""
    from qa_core.training import function_source

    path = _file_for_test(bundle, test_id)
    src = bundle.files.get(path) if path else None
    return function_source(src, base_test_id(test_id)) if src else None


def _failure_source(bundle: Bundle, repo_root: Path | None, test_id: str, generated: bool) -> str | None:
    """The failed test's source as the classifier model sees it and labels keep: from the bundle for generated tests,
    from the repository (as the run checked it out) for existing ones."""
    from qa_core.training import failing_test_source, test_file_of

    if generated:
        path = _file_for_test(bundle, test_id)
        return failing_test_source(bundle.files.get(path) if path else None, test_id)
    rel = test_file_of(test_id)
    if not rel or repo_root is None:
        return None
    f = (repo_root / rel).resolve()
    if not f.is_relative_to(repo_root.resolve()) or not f.is_file():
        return None
    try:
        return failing_test_source(f.read_text(errors="replace"), test_id)
    except OSError:
        return None


def _repair_loop(kernel, plugin, bundle, env, pkg, repo_root, plan, result, src_path, source, ctx, digest_text, opts, report, cap_of_job, log):
    case = {"id": result.test_id, "path": src_path, "failure_class": "TEST_DEFECT"}
    current = source
    for i in range(1, opts.max_repairs + 1):
        out = roles.automation_engineer(ctx, digest_text, case, current, {"plugin": plugin.meta.id}, "python" if src_path.endswith(".py") else "typescript",
                                        plan["known_paths"], failure=result.message)
        if out is None:
            report.repairs.append(RepairAttempt(test_id=result.test_id, iteration=i, proposed_by="llm", accepted=False, blocked_reasons=["no proposal"], outcome="NOT_RUN"))
            return result, False
        chk = check_repair(src_path, current, out.content)
        if not chk.ok:
            report.repairs.append(RepairAttempt(test_id=result.test_id, iteration=i, proposed_by="llm", accepted=False, blocked_reasons=chk.reasons, outcome="NOT_RUN"))
            log(f"repair {i} for {result.test_id} blocked: {chk.reasons}")
            continue
        trial = Bundle(files={**bundle.files, src_path: out.content}, mode=bundle.mode, tests=bundle.tests, selection=[])
        if not plugin.validate(trial).ok:
            report.repairs.append(RepairAttempt(test_id=result.test_id, iteration=i, proposed_by="llm", accepted=False, blocked_reasons=["repaired file fails validation"], outcome="NOT_RUN"))
            continue
        bundle.files[src_path] = out.content
        current = out.content
        results, job = _execute(kernel, plugin, bundle, env, pkg, repo_root, plan, log)
        cap_of_job[job.id] = list(job.capability_ids)
        again = next((r for r in results if r.test_id == result.test_id), None)
        outcome = again.status.value if again else "NOT_RUN"
        report.repairs.append(RepairAttempt(test_id=result.test_id, iteration=i, proposed_by="llm", accepted=True, outcome=outcome))
        if again is not None:
            result = again
            if again.status == StepStatus.PASS:
                return result, True
    return result, True


def _llm_author(ctx, digest_text, plan_p, bundle: Bundle, conventions, report):
    """Cases that no template covered get one model-authored file each (validated like any other)."""
    untemplated = [c for c in plan_p["cases"] if not any(m.get("case_id") == c["id"] for m in bundle.tests.values())]
    # the model's few tests go first to cases designed from requirements, then to those linked to one, then the rest
    untemplated = sorted(untemplated, key=lambda c: (not c.get("requirement_text"), not c.get("requirement_ids")))[:5]
    conv = conventions if isinstance(conventions, dict) else getattr(conventions, "__dict__", {})
    test_user = bool(((plan_p.get("service_config") or {}).get("auth") or {}).get("token"))
    available = [conv.get("client_fixture") or "client", *[i["fixture"] if isinstance(i, dict) else i.fixture for i in conv.get("identities") or []],
                 *(["qa_test_user"] if test_user and not conv.get("identities") else []), *(conv.get("fixtures") or [])]
    hints = {**conv, "available_fixtures": sorted(set(available)),
             "rules": "Use only the fixtures in available_fixtures; never invent fixtures. `client` is a requests-style test client on the app. "
                      + ("Send `headers=qa_test_user` to act as the configured test user; omit headers only in a test about anonymous access." if test_user else "")}
    for c in untemplated:
        out = roles.automation_engineer(ctx, digest_text, c, None, hints, "python", plan_p["known_paths"])
        if out is None:
            continue
        path, content = _normalize_llm_test(out.path, out.content, c["id"], conventions)
        bundle.files[path] = content
        _ensure_harness(bundle, path, conventions, test_user=bool(((plan_p.get("service_config") or {}).get("auth") or {}).get("token")))
        for name in _test_names(content):
            bundle.tests[f"{path}::{name}"] = {"case_id": c["id"], "capability_id": c["capability_id"], "node_ids": c["node_ids"], "policy": False, "generated_by": "llm"}
        report.notes.append(f"llm authored {path} for {c['id']}")


def _normalize_llm_test(path: str, content: str, case_id: str, conventions) -> tuple[str, str]:
    """Model-written tests go under the project's generated-test folder, and imports are made relative to the Python project
    root: a monorepo whose tests run from `backend/` imports `app.main`, not `backend.app.main`."""
    conv = conventions if isinstance(conventions, dict) else getattr(conventions, "__dict__", {})
    proj = str(conv.get("project_root") or "").strip("/")
    test_root = str(conv.get("test_root") or "tests").strip("/")
    name = path.rsplit("/", 1)[-1] if path.endswith(".py") and ".." not in path else ""
    if not re.fullmatch(r"test_\w+\.py", name):
        name = f"test_llm_{re.sub(r'[^a-z0-9]+', '_', case_id.lower())}.py"
    new_path = f"{test_root}/qa_generated/{name}"
    if proj:
        pkg = re.escape(proj.replace("/", "."))
        content = re.sub(rf"^(\s*)(from|import)\s+{pkg}\.", r"\1\2 ", content, flags=re.MULTILINE)
    # fixtures reach a test through conftest discovery; importing them from a conftest module fails (and the names may not exist there)
    content = re.sub(r"^\s*from\s+(?:[\w.]+\.)?conftest\s+import\s+[^\n]+\n", "", content, flags=re.MULTILINE)
    content = _with_test_identity(content)
    # httpx 0.28 removed AsyncClient(app=...): the supported form wraps the app in an ASGITransport
    fixed = re.sub(r"AsyncClient\(\s*app\s*=\s*([\w.]+)", r"AsyncClient(transport=ASGITransport(app=\1)", content)
    if fixed != content:
        content = fixed if "ASGITransport" in re.sub(r"AsyncClient\(transport=ASGITransport", "", fixed) else "from httpx import ASGITransport\n" + fixed
    return new_path, content


ANONYMOUS_TEST = re.compile(r"(unauth|anonym|no_token|without_(auth|token|login)|missing_(auth|token)|not_logged|logged_out|no_auth)", re.IGNORECASE)
AUTH_HELPER = ('def _qa_auth_headers():\n    """The product\'s configured test identity (service.auth.token), set by qa-agents; empty when none is configured."""\n'
               '    import os\n    value = os.environ.get("QA_AUTH_HEADER_VALUE")\n'
               '    return {os.environ.get("QA_AUTH_HEADER_NAME", "Authorization"): value} if value else {}\n')


def _with_test_identity(content: str) -> str:
    """Clients a model-written test builds itself act as the configured test user, except in tests that are about being anonymous.
    Clients that already set headers are left alone."""
    out, fn, changed = [], "", False
    for line in content.splitlines(keepends=True):
        m = re.match(r"\s*(?:async\s+)?def (\w+)", line)
        if m:
            fn = m.group(1)
        if fn.startswith("test") and not ANONYMOUS_TEST.search(fn) and "headers=" not in line:
            new = re.sub(r"\b(TestClient\(\s*[\w.]+)\s*\)", r"\1, headers=_qa_auth_headers())", line)
            new = re.sub(r"\b(AsyncClient\((?:[^()]|\([^()]*\))*?)\)", lambda mm: mm.group(1) + ", headers=_qa_auth_headers())", new) if "AsyncClient(" in new else new
            changed = changed or new != line
            line = new
        out.append(line)
    if not changed:
        return content
    text = "".join(out)
    lines = text.splitlines(keepends=True)
    first_def = next((i for i, ln in enumerate(lines) if re.match(r"(class |def |async def |@)", ln)), len(lines))
    return "".join([*lines[:first_def], "\n" + AUTH_HELPER + "\n\n", *lines[first_def:]])


def _ensure_harness(bundle: Bundle, path: str, conventions, *, test_user: bool = False) -> None:
    """Model-written files share the generated folder's conftest (client, test user, unpooled async engines) even when no template
    test made one."""
    from plugins._sdk.conventions import Identity, PytestConventions
    from plugins.pytest_plugin.generator import TEST_USER_FIXTURE, harness_conftest
    conv = conventions if isinstance(conventions, dict) else getattr(conventions, "__dict__", {})
    folder = path.rsplit("/", 1)[0]
    if f"{folder}/conftest.py" in bundle.files:
        return
    idents = [Identity(**i) if isinstance(i, dict) else i for i in (conv.get("identities") or [])]
    if test_user and not idents:
        idents = [Identity(fixture=TEST_USER_FIXTURE)]
    harness = harness_conftest(PytestConventions(requirements=list(conv.get("requirements") or []), app_import=conv.get("app_import"),
                                                 client_fixture=conv.get("client_fixture"), identities=idents))
    if harness:
        bundle.files[f"{folder}/conftest.py"] = harness
        bundle.files.setdefault(f"{folder}/__init__.py", "")


def _test_names(content: str) -> list[str]:
    """Module-level test functions and test methods of Test* classes, as pytest node-id suffixes."""
    names, cls = [], None
    for line in content.splitlines():
        m = re.match(r"class (Test\w*)\b", line)
        if m:
            cls = m.group(1)
            continue
        if line and not line[0].isspace():
            cls = None
        m = re.match(r"(\s*)(?:async\s+)?def (test\w+)", line)
        if m:
            if not m.group(1):
                names.append(m.group(2))
            elif cls:
                names.append(f"{cls}::{m.group(2)}")
    return names


def _propose_edits(edits: EditStore, pkg: QualityPackage, bundle: Bundle, pid: str, report: ExecutionReport, *, validation_ok: bool, results: list[ExecutionResult] | None = None):
    failed = {r.test_id for r in (results or []) if r.status != StepStatus.PASS}
    for path, content in bundle.files.items():
        if path.endswith("__init__.py"):
            continue
        tests_in_file = [t for t in bundle.tests if t.split("::", 1)[0].endswith(path.split("/")[-1]) or path in t]
        caps = sorted({bundle.tests[t]["capability_id"] for t in tests_in_file})
        cases = sorted({bundle.tests[t]["case_id"] for t in tests_in_file if bundle.tests[t].get("case_id")})
        checks = [] if validation_ok else ["validation failed"]
        bad = [t for t in tests_in_file if t in failed]
        if bad:
            checks.append(f"{len(bad)} test(s) failing on the current build (defects or wrong expectations; review before merging)")
        gen_by = next((bundle.tests[t].get("generated_by", "template") for t in tests_in_file), "template")
        e = TestEdit(product_id=pkg.product_id, path=path, kind=TestEditKind.ADD, after=content, reason=f"generated from quality package {pkg.run_id} ({pid}, {bundle.mode})",
                     plugin_id=pid, capability_ids=caps, case_ids=cases, generated_by=gen_by, checks=checks)
        edits.propose(e)
        report.test_edits.append(e.id)


def _authors(svc: IntelligenceService, snap: Snapshot, pkg: QualityPackage) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in pkg.changeset.symbols:
        f = svc.store.node(snap.id, f"file:{s.path}")
        names = f.attrs.get("author_names") if f else None  # history keeps counts by default; names only when the profile opts in
        if isinstance(names, list) and names:
            out[s.node_id] = [str(n) for n in names][:3]
    return out


# -- rendering --------------------------------------------------------------------------------------------
def render_report(rep: ExecutionReport) -> str:
    m = rep.metrics
    L = [f"# Execution report `{rep.id}`", "", f"product `{rep.product_id}` · package `{rep.package_run_id}` · environment `{rep.environment_id}` · profile `{rep.profile}` · mode `{rep.mode}` · {rep.generated_at[:19]}Z", ""]
    if rep.release:
        L += [f"## Release decision: **{rep.release.decision}**", "", *[f"- {a}" for a in rep.release.required_actions], ""]
    L += ["## Gates", "", "| gate | state | reasons |", "|---|---|---|"]
    for g in rep.gates:
        L.append(f"| {g.gate_id} | **{g.state.value}** | {'; '.join(g.reasons)[:200]} |")
    L += ["", "## Bundles", "", "| plugin | mode | files | tests | validated | dry-run | job | attested | note |", "|---|---|---|---|---|---|---|---|---|"]
    for b in rep.bundles:
        L.append(f"| {b.plugin_id} | {b.mode} | {len(b.files)} | {len(b.case_ids)} cases / {', '.join(b.capability_ids)[:60]} | {'✓' if b.validation_ok else '✗'} | "
                 f"{'✓' if b.dry_run_ok else ('✗' if b.dry_run_ok is False else '-')} | {b.job_status or '-'} | {'✓' if b.manifest_attested else '-'} | {b.skipped_reason or '; '.join(b.validation_messages[:2])} |")
    L += ["", "## Results", "", (f"{m.get('results', 0)} results: {m.get('passed', 0)} passed, {m.get('failed', 0)} failed, {m.get('errors', 0)} errors · "
                                 f"verified {m.get('verified', 0)}, contradicted {m.get('contradicted', 0)} · compile rate {m.get('compile_rate')} · execution rate {m.get('execution_rate')}"), "",
          "| test | status | verifier | class | message |", "|---|---|---|---|---|"]
    cls = {c.test_id: c for c in rep.classifications}
    ver = {v.test_id: v.verdict for v in rep.verifier}
    for r in rep.results:
        c = cls.get(r.test_id)
        L.append(f"| `{r.test_id[-90:]}` | {r.status.value} | {ver.get(r.test_id, '-')} | {c.failure_class.value + f' ({c.confidence})' if c else '-'} | {r.message.splitlines()[0][:100] if r.message else ''} |")
    if rep.repairs:
        L += ["", "## Repair attempts", "", "| test | iteration | accepted | outcome | blocked reasons |", "|---|---|---|---|---|"]
        for a in rep.repairs:
            L.append(f"| `{a.test_id[-80:]}` | {a.iteration} | {'✓' if a.accepted else '✗'} | {a.outcome} | {'; '.join(a.blocked_reasons)} |")
    L += ["", f"## Defects ({len(rep.defects)})", ""]
    for d in rep.defects:
        L += [render_defect(d).replace("# ", "### ", 1), ""]
    L += ["## Test edits proposed", "", f"{len(rep.test_edits)} edit(s) await approval: `qa edits list` / `qa edits approve <id>` / `qa edits apply <id>`", "",
          "## Notes", "", *[f"- {n}" for n in rep.notes], ""]
    return "\n".join(L)


def write_report(rep: ExecutionReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md, js = out_dir / f"{rep.id}.md", out_dir / f"{rep.id}.json"
    md.write_text(render_report(rep))
    js.write_text(json.dumps(json.loads(rep.model_dump_json()), indent=1))
    return md, js


def load_package(path: Path) -> QualityPackage:
    return QualityPackage.model_validate_json(path.read_text())


def git_head(root: Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except subprocess.CalledProcessError:
        return None
