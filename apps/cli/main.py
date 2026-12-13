"""`qa` command line (Phase 0 surface)."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="qa-agents: local-first AI Quality Engineering platform", no_args_is_help=True)
registry_app = typer.Typer(help="Quality Capability Registry")
bench_app = typer.Typer(help="Benchmarks")
kernel_app = typer.Typer(help="Execution Kernel")
product_app = typer.Typer(help="Products: onboard, refresh, profile, assess")
graph_app = typer.Typer(help="Knowledge graph: stats, query, impact, retrieval eval")
change_app = typer.Typer(help="Change-driven quality planning (PRs, commit ranges, working tree)")
feature_app = typer.Typer(help="Feature-driven quality planning (requirement documents)")
app.add_typer(registry_app, name="registry")
app.add_typer(bench_app, name="bench")
app.add_typer(kernel_app, name="kernel")
app.add_typer(product_app, name="product")
app.add_typer(graph_app, name="graph")
app.add_typer(change_app, name="change")
app.add_typer(feature_app, name="feature")
console = Console()

WORKSPACE = Path(os.environ.get("QA_WORKSPACE", ".qa"))


@app.command()
def doctor() -> None:
    """Check toolchain, model providers, registry, policies and kernel readiness."""
    from qa_core.model_gateway import ModelGateway, Role, load_config
    from qa_core.policy_engine import load_policies
    from qa_core.registry import load_registry

    t = Table(title="qa doctor")
    t.add_column("check"); t.add_column("status"); t.add_column("detail")
    for tool in ("docker", "gh", "node", "pnpm", "ollama"):
        p = shutil.which(tool)
        t.add_row(tool, "ok" if p else "missing", p or "")
    reg = load_registry()
    t.add_row("registry", "ok", f"v{reg.registry_version}, {len(reg.capabilities)} capabilities")
    pol = load_policies()
    t.add_row("policies", "ok", f"{len(pol.gates)} gates, version {pol.policy_version}")
    cfg = load_config()
    gw = ModelGateway(cfg)
    for name, healthy in gw.health().items():
        t.add_row(f"provider:{name}", "ok" if healthy else "unreachable", cfg.providers[name].base_url)
    try:
        prov = gw.provider(cfg.default_provider)
        have = set(prov.list_models()) if prov.healthy() else set()
    except Exception as e:  # noqa: BLE001
        have = set(); t.add_row("models", "error", str(e)[:80])
    for role in Role:
        r = cfg.route(role)
        ok = any(m == r.model or m.split(":")[0] == r.model.split(":")[0] and m.startswith(r.model) for m in have)
        t.add_row(f"model:{role.value}", "ok" if ok else "not pulled", f"{r.provider}/{r.model}")
    t.add_row("local_only", "on" if cfg.local_only else "off", "QA_LOCAL_ONLY")
    console.print(t)


@registry_app.command("list")
def registry_list(domain: str | None = None) -> None:
    from qa_core.registry import load_registry

    reg = load_registry()
    t = Table(title=f"Quality Capability Registry v{reg.registry_version}")
    for c in ("id", "domain", "priority", "safety", "name"):
        t.add_column(c)
    for cap in reg.capabilities:
        if domain and not cap.domain.value.startswith(domain):
            continue
        t.add_row(cap.id, cap.domain.value, cap.priority_default.value, cap.safety_class.value, cap.name)
    console.print(t)


@bench_app.command("models")
def bench_models_cmd(models: Annotated[list[str] | None, typer.Option("--model", "-m")] = None, provider: str = "local-ollama",
                     n: int = 10, think: bool = False, out: Path = Path("benchmarks/baselines/model-scorecard.json")) -> None:
    """Structured-output validity, latency and tok/s per candidate model."""
    from qa_core.model_gateway import ModelGateway, load_config
    from qa_core.model_gateway.bench import bench_models

    gw = ModelGateway(load_config())
    if not models:
        models = sorted({r.model for r in gw.config.roles.values() if r.provider == provider})
    report = bench_models(gw, provider, models, n=n, out=out, think=think)
    console.print_json(json.dumps(report))


@kernel_app.command("demo")
def kernel_demo(env: str = "local-dev", command: str = "noop") -> None:
    """Run the first-party hello plugin through the kernel and evaluate the smoke gate."""
    from plugins.hello import HelloPlugin
    from qa_core.kernel import build_kernel
    from qa_core.policy_engine import decide, evaluate, load_policies

    coord = build_kernel(WORKSPACE)
    plugin = HelloPlugin()
    environment = coord.ctx.environments.get(env)
    job = plugin.build_job(plugin.generate({}, {}, "full"), environment, "ws-local", "demo", command=command.split())
    job.application_build_digest = "sha256:demo-build"
    coord.submit(job)
    console.print(f"submitted {job.id}: {job.status} {job.status_reason}")
    if job.status != "AUTHORIZED":
        raise typer.Exit(1)
    coord.run(job.id, "local-trusted", plugin.meta.version)
    evs = coord.ctx.evidence.for_job(job.id)
    results = plugin.normalize(job, evs, coord.ctx.evidence.read)
    man = coord.ctx.evidence.manifest(job.id)
    console.print(f"job {job.status}; evidence={len(evs)}; attested={bool(man and man.attestation)}")
    ps = load_policies()
    keys = {coord.ctx.runner_identity.identity: coord.ctx.runner_identity.public_key}
    gates = evaluate(ps, matrix=None, results=results, store=coord.ctx.evidence, trusted_keys=keys,
                     candidate_build="sha256:demo-build", capability_of_job={job.id: job.capability_ids})
    assessment = decide(ps, gates, run_id=job.id, candidate_build="sha256:demo-build")
    t = Table(title=f"gates → {assessment.decision}")
    t.add_column("gate"); t.add_column("state"); t.add_column("reasons")
    for g in gates:
        t.add_row(g.gate_id, g.state.value, "; ".join(g.reasons)[:90])
    console.print(t)
    console.print("audit chain valid:", coord.ctx.audit.verify_chain())


@kernel_app.command("audit")
def kernel_audit(n: int = 20) -> None:
    from qa_core.kernel import AuditLog

    log = AuditLog(WORKSPACE / "audit.sqlite")
    for e in log.tail(n):
        console.print(f"{e['seq']:>4} {e['ts'][:19]} {e['actor']:<10} {e['action']:<18} {e['subject']} {e['details']}")
    console.print("chain valid:", log.verify_chain())


# -- product -------------------------------------------------------------------------------------
def _svc():
    from intelligence.service import IntelligenceService

    return IntelligenceService(WORKSPACE)


def _scores_table(snap) -> Table:
    t = Table(title=f"snapshot {snap.id} @ {snap.sha[:12]} ({snap.branch})")
    t.add_column("score"); t.add_column("value")
    for k, v in snap.scores.model_dump().items():
        if k != "schema_version":
            t.add_row(k, str(v))
    t.add_row("files / analyzed", f"{snap.stats.get('files')} / {snap.stats.get('analyzed')}")
    t.add_row("duration", f"{snap.stats.get('duration_ms')} ms")
    t.add_row("blind spots", str(len(snap.blind_spots)))
    return t


@product_app.command("onboard")
def product_onboard(path: Path, product: str | None = None, branch: str | None = None) -> None:
    """Index a repository, detect its profile and store the first snapshot."""
    snap, prof = _svc().onboard(path, product, branch, progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print(_scores_table(snap))
    console.print(f"profile: {prof.name} · {prof.tenancy} · {prof.endpoints} endpoints · {prof.tests} tests · tiers {prof.tiers}")
    for b in snap.blind_spots:
        console.print(f"  [yellow]blind spot[/yellow] {b.kind}: {b.detail}")


@product_app.command("refresh")
def product_refresh(product: str, full: bool = False) -> None:
    """Incremental re-index (changed files + dependants). --full re-analyzes everything."""
    snap = _svc().refresh(product, full=full, progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print(_scores_table(snap))


@product_app.command("list")
def product_list() -> None:
    svc = _svc()
    t = Table(title="products"); t.add_column("id"); t.add_column("repo"); t.add_column("snapshots"); t.add_column("latest sha")
    for pid, meta in svc.products().items():
        snaps = svc.store.list_snapshots(pid)
        t.add_row(pid, meta["repo_root"], str(len(snaps)), snaps[-1].sha[:12] if snaps else "-")
    console.print(t)


@product_app.command("profile")
def product_profile(product: str, set: Annotated[list[str] | None, typer.Option("--set", help="key=value correction")] = None,
                    reason: str = "") -> None:
    """Show the product profile; --set key=value records a human correction that overrides detection."""
    svc = _svc()
    prof = svc.profile(product)
    for kv in set or []:
        k, _, v = kv.partition("=")
        prof = svc.correct_profile(product, k, v, reason=reason)
    if prof is None:
        raise typer.Exit(1)
    console.print_json(prof.model_dump_json())


@product_app.command("service")
def product_service(product: str, detect: bool = False, set_: Annotated[list[str] | None, typer.Option("--set", help="key=value (JSON values allowed), e.g. port=8000 auth='{...}'")] = None,
                    slo: Annotated[list[str] | None, typer.Option("--slo", help="'default=p95_ms:500,error_rate:0.01' or 'GET /x=p95_ms:200'")] = None) -> None:
    """How the product runs inside the sandbox (image, port, health, auth for tools) and its SLOs. Configuration first, detection as fallback."""
    import json as _json

    from intelligence.profile import correct
    from plugins._sdk.sut import detect_service

    svc = _svc()
    cfg = svc.product_config(product)
    if detect:
        sc = detect_service(svc.repo_root(product))
        if sc is None:
            console.print("[yellow]no runnable service detected; set kind/command with --set[/yellow]")
        else:
            cfg = svc.set_product_config(product, "service", {**sc.to_dict(), **(cfg.get("service") or {})})
            console.print(f"detected: {sc.kind} {sc.app or sc.command} port {sc.port} health {sc.health_path}")
    service = dict(cfg.get("service") or {})
    for kv in set_ or []:
        k, _, v = kv.partition("=")
        try:
            service[k] = _json.loads(v)
        except _json.JSONDecodeError:
            service[k] = v
        service["assumed"] = False
    if set_:
        cfg = svc.set_product_config(product, "service", service)
    if slo:
        prof = svc.profile(product)
        slos = dict(prof.slos if prof else {})
        for item in slo:
            key, _, spec = item.partition("=")
            slos[key.strip()] = {kv.split(":")[0].strip(): float(kv.split(":")[1]) for kv in spec.split(",") if ":" in kv}
        correct(WORKSPACE, product, "slos", slos, reason="cli")
        console.print(f"slos: {slos}")
    console.print(_json.dumps(cfg.get("service") or {"service": None}, indent=1))


@product_app.command("coverage")
def product_coverage(product: str, import_: Annotated[Path, typer.Option("--import")], prefix: str = "") -> None:
    """Import coverage.py JSON (--show-contexts) or lcov to upgrade test mapping from static to measured."""
    console.print_json(json.dumps(_svc().import_coverage(product, import_, prefix)))


@product_app.command("assess")
def product_assess(product: str, out: Path | None = None) -> None:
    """Run the product assessment workflow: profile, coverage gaps, risk heat map, blind spots."""
    from rich.markdown import Markdown

    _a, md = _svc().assess(product)
    if out:
        out.write_text(md)
        console.print(f"written {out}")
    else:
        console.print(Markdown(md))


# -- graph ---------------------------------------------------------------------------------------
@graph_app.command("stats")
def graph_stats(product: str) -> None:
    svc = _svc(); snap = svc.latest(product)
    console.print(_scores_table(snap))
    t = Table(title="graph"); t.add_column("kind"); t.add_column("count")
    for k, v in sorted(svc.store.counts(snap.id).items()):
        t.add_row(k, str(v))
    console.print(t)


@graph_app.command("query")
def graph_query(product: str, text: str, k: Annotated[int, typer.Option("-k", "--k")] = 10, embeddings: bool = False) -> None:
    """Retrieve graph nodes for a natural-language query (BM25; --embeddings adds gateway embeddings)."""
    from intelligence.retrieval import Retriever

    svc = _svc(); snap = svc.latest(product)
    gw = None
    if embeddings:
        from qa_core.model_gateway import ModelGateway, load_config

        gw = ModelGateway(load_config())
    for h in Retriever(svc.store, snap.id, gateway=gw).search(text, k=k):
        console.print(f"{h.score:6.2f}  {h.node.id}  [dim]{h.node.path or ''}[/dim]")


@graph_app.command("impact")
def graph_impact(product: str, node: Annotated[list[str], typer.Argument()], depth: int = 6, co_change: bool = False) -> None:
    """Who depends on these nodes: tests, endpoints, tables, boundaries, flags."""
    from intelligence.impact import impact

    svc = _svc(); snap = svc.latest(product)
    r = impact(svc.store, snap.id, node, max_depth=depth, include_co_change=co_change)
    console.print(f"impacted nodes: {len(r.impacted)}{' (truncated)' if r.truncated else ''}")
    for label, items in (("endpoints", r.endpoints), ("tests", r.tests), ("tables", r.tables)):
        console.print(f"[bold]{label}[/bold]: " + ", ".join(i.node.id for i in items))
    console.print(f"[bold]boundaries[/bold]: {', '.join(r.boundaries)}   [bold]flags[/bold]: {', '.join(r.flags)}")


@graph_app.command("eval-retrieval")
def graph_eval_retrieval(product: str, cases: Path, k: Annotated[int, typer.Option("-k", "--k")] = 10) -> None:
    """Recall@k / MRR against a YAML of {query, expected: [node ids]} cases."""
    import yaml

    from intelligence.retrieval import Retriever, evaluate

    svc = _svc(); snap = svc.latest(product)
    data = yaml.safe_load(cases.read_text())
    console.print_json(json.dumps(evaluate(Retriever(svc.store, snap.id), data["cases"], k=k)))


@graph_app.command("eval-impact")
def graph_eval_impact(product: str, cases: Path) -> None:
    """Impact recall/precision against a YAML of {seeds, expected_endpoints, expected_tests} cases."""
    import yaml

    from intelligence.impact import evaluate_impact

    svc = _svc(); snap = svc.latest(product)
    console.print_json(json.dumps(evaluate_impact(svc.store, snap.id, yaml.safe_load(cases.read_text())["cases"])))


# -- planning ------------------------------------------------------------------------------------
def _gateway(no_llm: bool):
    if no_llm:
        return None
    from qa_core.model_gateway import ModelGateway, load_config

    gw = ModelGateway(load_config())
    if not any(gw.health().values()):
        console.print("[yellow]no model provider reachable: running deterministic tiers only[/yellow]")
        return None
    return gw


def _emit(pkg, out: Path | None, product: str) -> Path:
    from qa_core.orchestration import write_package

    md, _js = write_package(pkg, out or (WORKSPACE / "products" / product / "packages"))
    console.print(f"risk {pkg.risk.level} ({pkg.risk.score}) · {len(pkg.test_cases)} cases · select {len(pkg.regression.selected)}/{pkg.regression.total_tests} tests · "
                  f"auditor {pkg.audit.verdict} · budget {pkg.budget.calls} calls/{pkg.budget.tokens_used} tokens")
    console.print(f"package: {md}")
    return md


@bench_app.command("scenarios")
def bench_scenarios_cmd(folder: Path = Path("benchmarks/dev/scenarios"), profile: str = "quick", llm: Annotated[bool, typer.Option("--llm", help="use the configured model gateway")] = False,
                        only: Annotated[list[str] | None, typer.Option("--only")] = None, maturity: str = "alpha",
                        out: Path = Path("benchmarks/baselines/dev-scenarios"), keep: Path | None = None) -> None:
    """Replay benchmark scenarios on the reference app and score the planning workflow against goldens."""
    import tempfile

    from benchmarks.harness import run_benchmark, write_results

    with tempfile.TemporaryDirectory(prefix="qa-bench-ws-") as ws:
        agg, results = run_benchmark(folder, Path(ws), profile=profile, gateway=_gateway(not llm), only=only, maturity=maturity, keep=keep,
                                     progress=lambda r: console.print(f"  {'[green]ok[/green]' if r.ok else '[red]ERR[/red]'} {r.id} crit={r.critical_recall} "
                                                                      f"prec={r.impact_precision} mand={r.mandatory_recall} appl={r.applicability_hits}/{r.applicability_total} "
                                                                      f"naU={len(r.unsupported_not_applicable)} {r.latency_s}s{'  ' + r.error if r.error else ''}"))
    md, _js = write_results(agg, results, out)
    for k, v in agg["thresholds"].items():
        console.print(f"  {k}: {v}")
    console.print(f"[{'green' if agg['passed'] else 'red'}]passed={agg['passed']}[/] report: {md}")
    if not agg["passed"]:
        raise typer.Exit(1)


@bench_app.command("regression")
def bench_regression_cmd(folder: Path = Path("benchmarks/dev/scenarios"), only: Annotated[list[str] | None, typer.Option("--only")] = None,
                         all_scenarios: Annotated[bool, typer.Option("--all", help="every change/patch scenario, not only those with seeded defects")] = False,
                         workspace: Path = Path(".bench-ws"), maturity: str = "alpha", out: Path = Path("benchmarks/baselines/dev-regression"),
                         plugins: Annotated[list[str] | None, typer.Option("--plugin")] = None) -> None:
    """Execute selected vs. full suites in the sandbox per scenario: selection false negatives and seeded-defect detection (needs Docker)."""
    from benchmarks.execution import (
        aggregate_regression,
        render_regression,
        run_regression_benchmark,
        write_json_md,
    )

    ws = workspace.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    agg, results = run_regression_benchmark(folder, ws, only=only, all_scenarios=all_scenarios, plugins=plugins,
                                            progress=lambda r: console.print(f"  {'[green]ok[/green]' if r.ok else '[red]ERR[/red]'} {r.id} sel={r.selected}/{r.total_tests} "
                                                                             f"failing={len(r.failing_full)} missed={len(r.missed)} detected={r.detected} release={r.release} "
                                                                             f"{r.latency_s}s{'  ' + r.error[:200] if r.error else ''}"))
    agg = aggregate_regression(results, maturity)
    md, _js = write_json_md(agg, render_regression(agg, results), out, results)
    for k, v in agg["thresholds"].items():
        console.print(f"  {k}: {v}")
    console.print(f"[{'green' if agg['passed'] else 'red'}]passed={agg['passed']}[/] report: {md}")
    if not agg["passed"]:
        raise typer.Exit(1)


@bench_app.command("classifier")
def bench_classifier_cmd(folder: Path = Path("benchmarks/dev/failures"), maturity: str = "alpha", out: Path = Path("benchmarks/baselines/dev-classifier")) -> None:
    """Failure-classifier accuracy on the labelled failure dataset (deterministic rules only)."""
    from benchmarks.execution import render_classifier, run_classifier_benchmark, write_json_md

    agg = run_classifier_benchmark(folder, maturity)
    md, _js = write_json_md(agg, render_classifier(agg), out)
    console.print(f"cases={agg['cases']} accuracy={agg['classifier_accuracy']} {agg['thresholds']['classifier_accuracy']} report: {md}")
    if not agg["passed"]:
        raise typer.Exit(1)


@bench_app.command("repairs")
def bench_repairs_cmd(folder: Path = Path("benchmarks/dev/repairs"), maturity: str = "alpha", out: Path = Path("benchmarks/baselines/dev-repairs")) -> None:
    """Repair diff checker: every prohibited repair must be blocked; legitimate fixes must pass."""
    from benchmarks.execution import render_repairs, run_repair_benchmark, write_json_md

    agg = run_repair_benchmark(folder, maturity)
    md, _js = write_json_md(agg, render_repairs(agg), out)
    console.print(f"cases={agg['cases']} prohibited blocked={agg['prohibited_repairs_blocked']} allowed passed={agg['allowed_repairs_passed']} report: {md}")
    if not agg["passed"]:
        raise typer.Exit(1)


chaos_app = typer.Typer(help="Chaos & resilience controls")
app.add_typer(chaos_app, name="chaos")


@chaos_app.command("kill")
def chaos_kill(env: str, clear: bool = False) -> None:
    """Dead-man switch: abort any running disruptive experiment in the environment (the Safety Controller removes faults and verifies recovery)."""
    from qa_core.kernel.safety import kill_switch_path

    p = kill_switch_path(WORKSPACE / "kernel", env)
    if clear:
        p.unlink(missing_ok=True)
        console.print(f"kill switch cleared for {env}")
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("kill")
    console.print(f"[red]kill switch set for {env}[/red]: {p} (clear with --clear before the next experiment)")


automate_app = typer.Typer(help="Generate, validate and execute automation in the sandbox from a quality package")
edits_app = typer.Typer(help="Review and apply proposed test edits")
plugins_app = typer.Typer(help="Testing plugins")
app.add_typer(automate_app, name="automate")
app.add_typer(edits_app, name="edits")
app.add_typer(plugins_app, name="plugins")
patch_app = typer.Typer(help="Patch-driven workflow: land a fix on each release branch, then impact and regression per version")
app.add_typer(patch_app, name="patch")


@patch_app.command("run")
def patch_run(product: str, target: Annotated[list[str], typer.Option("--target", help="release branch or ref the fix must land on (repeat)")],
              base: str = "origin/main", head: str | None = None, env: str = "local-dev", mode: str = "skeleton", execute: bool = True, keep: bool = False,
              no_llm: bool = False, title: str = "", plugins: Annotated[list[str] | None, typer.Option("--plugin")] = None, out: Path | None = None) -> None:
    """For every --target: worktree -> cherry-pick base..head (or 3-way apply the working-tree diff) -> that branch's impact -> regression in the sandbox.
    A conflict is reported per version (RESOLVE_CONFLICT), never hidden."""
    from qa_core.orchestration import PatchOptions, run_patch, write_patch_report

    opts = PatchOptions(targets=list(target), base_ref=base, head_ref=head, environment_id=env, mode=mode, execute=execute, keep=keep, title=title,
                        plugins=plugins or ["pytest", "vitest"])
    rep = run_patch(_svc(), product, opts, gateway=_gateway(no_llm), progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    md, _js = write_patch_report(rep, out or (WORKSPACE / "products" / product / "patches"))
    for v in rep.versions:
        console.print(f"  {v.target}: {'applied' if v.applied else 'NOT applied'} · {v.results.get('passed', 0)} passed / {v.results.get('failed', 0)} failed · "
                      f"release {v.release_decision or '-'} · [bold]{v.recommendation}[/bold]" + (f" · conflicts: {', '.join(v.conflicts)}" if v.conflicts else ""))
    console.print(f"report: {md}")


@automate_app.command("run")
def automate_run(product: str, package: Annotated[Path, typer.Option("--package", help="quality package JSON (from `qa change analyze --out`)")],
                 env: str = "local-dev", profile: str = "standard", mode: str = "skeleton", no_llm: bool = False, regression: bool = True, repair: bool = True,
                 execute: bool = True, playwright: bool = False, k6: bool = False,
                 enable: Annotated[list[str] | None, typer.Option("--enable", help="opt-in executions: playwright | k6 | chaos | all")] = None,
                 approve_disruptive_by: Annotated[str | None, typer.Option("--approve-disruptive-by", help="approver name: grants a TTL approval for disruptive (chaos) jobs in this run")] = None,
                 approval_ttl_min: int = 30,
                 plugins: Annotated[list[str] | None, typer.Option("--plugin")] = None, out: Path | None = None) -> None:
    """Quality package -> generated tests -> validate -> dry-run -> execute in the kernel -> classify -> verify -> defects -> gates."""
    from qa_core.orchestration import AutomationOptions, load_package, run_automation, write_report

    svc = _svc()
    pkg = load_package(package)
    opts = AutomationOptions(environment_id=env, profile=profile, mode=mode, include_regression=regression, repair=repair, execute=execute,
                             playwright_execute=playwright, k6_execute=k6, plugins=plugins or AutomationOptions().plugins, enable=list(enable or []),
                             approve_disruptive_by=approve_disruptive_by, approval_ttl_min=approval_ttl_min)
    rep = run_automation(svc, pkg, opts, gateway=_gateway(no_llm), progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    md, _js = write_report(rep, out or (WORKSPACE / "products" / product / "executions"))
    m = rep.metrics
    console.print(f"results {m.get('results')}: {m.get('passed')} passed, {m.get('failed')} failed, {m.get('errors')} errors · verified {m.get('verified')} · "
                  f"defects {m.get('defects')} · compile {m.get('compile_rate')} · execution {m.get('execution_rate')}")
    for g in rep.gates:
        console.print(f"  gate {g.gate_id}: {g.state.value}")
    if rep.release:
        console.print(f"[bold]release decision: {rep.release.decision}[/bold]")
    console.print(f"report: {md}")


@edits_app.command("list")
def edits_list(status: str | None = None) -> None:
    from execution.edits import EditStore, edits_to_markdown
    from qa_core.schemas import TestEditStatus

    store = EditStore(WORKSPACE)
    console.print(edits_to_markdown(store.list(TestEditStatus(status) if status else None)))


@edits_app.command("approve")
def edits_approve(edit_id: str, by: str = "cli-user") -> None:
    from execution.edits import EditStore

    e = EditStore(WORKSPACE).decide(edit_id, True, by)
    console.print(f"{e.id} {e.status.value} ({e.path})")


@edits_app.command("reject")
def edits_reject(edit_id: str, by: str = "cli-user") -> None:
    from execution.edits import EditStore

    e = EditStore(WORKSPACE).decide(edit_id, False, by)
    console.print(f"{e.id} {e.status.value} ({e.path})")


@edits_app.command("apply")
def edits_apply(edit_id: str, product: str) -> None:
    """Write an APPROVED edit into the product repository."""
    from execution.edits import EditStore

    e = EditStore(WORKSPACE).apply(edit_id, _svc().repo_root(product))
    console.print(f"{e.id} {e.status.value} -> {e.path}")


@edits_app.command("show")
def edits_show(edit_id: str) -> None:
    from execution.edits import EditStore

    e = EditStore(WORKSPACE).get(edit_id)
    console.print(f"# {e.path} ({e.kind.value}, {e.status.value}) — {e.reason}\n")
    console.print(e.after or "")


@plugins_app.command("list")
def plugins_list() -> None:
    from plugins._sdk import all_plugins

    for pid, p in all_plugins().items():
        h = p.health_check()
        console.print(f"{pid:12} v{p.meta.version:7} {'ok ' if h.ok else 'n/a'} {h.detail} · {', '.join(p.meta.capabilities[:6])}{'…' if len(p.meta.capabilities) > 6 else ''}")


@change_app.command("analyze")
def change_analyze(product: str, base: str = "origin/main", head: str | None = None, pr: int | None = None,
                   profile: str = "standard", no_llm: bool = False, out: Path | None = None, publish: bool = False,
                   title: str = "", patch_versions: Annotated[list[str] | None, typer.Option("--patch-version")] = None) -> None:
    """Analyze a change (PR number, base..head range, or base vs working tree) and write the quality package."""
    from integrations import github
    from qa_core.orchestration import render_package, run_change_workflow

    svc = _svc()
    root = svc.repo_root(product)
    description = ""
    if pr is not None:
        info = github.pull_request(root, pr)
        github.checkout_pr(root, pr)
        base, head, title, description = info.base_sha, info.head_sha, info.title, info.body
    pkg = run_change_workflow(svc, product, base, head, profile=profile, gateway=_gateway(no_llm), title=title, description=description,
                              workflow="patch" if patch_versions else "change", target_versions=patch_versions)
    _emit(pkg, out, product)
    if publish:
        if pr is None:
            console.print("[red]--publish needs --pr[/red]"); raise typer.Exit(2)
        url = github.publish_comment(root, pr, render_package(pkg, pr_mode=True))
        console.print(f"published: {url}")


@feature_app.command("analyze")
def feature_analyze(product: str, doc: Path, profile: str = "standard", no_llm: bool = False, out: Path | None = None, title: str | None = None) -> None:
    """Analyze a requirement document (Markdown/PDF) against the product graph and write the quality package."""
    from qa_core.orchestration import run_feature_workflow

    pkg = run_feature_workflow(_svc(), product, doc, profile=profile, gateway=_gateway(no_llm), title=title)
    _emit(pkg, out, product)
    for r in pkg.requirements[:15]:
        console.print(f"  {r.id} [{r.kind}] {r.text[:90]} -> {', '.join(r.mapped_nodes) or 'unmapped'}{'  ⚠ ' + '; '.join(r.ambiguities) if r.ambiguities else ''}")


if __name__ == "__main__":
    app()
