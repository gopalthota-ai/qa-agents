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
product_app = typer.Typer(help="Products: onboard, refresh, profile, assess, strategy")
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


@product_app.command("create")
def product_create(product: str) -> None:
    """Start a product from its requirements, before there is code: analyse PRDs now (`qa feature analyze`), attach the repository later."""
    _svc().create_requirements_product(product)
    console.print(f"created {product} (requirements only). Next: qa feature analyze {product} <prd.pdf|.docx|.md> --out out/ ; "
                  f"when code exists: qa product attach {product} <path>")


@product_app.command("attach")
def product_attach(product: str, path: Path, branch: str | None = None) -> None:
    """Attach a repository to a product created from requirements; its configuration and earlier analyses are kept."""
    snap, prof = _svc().attach_repo(product, path, branch, progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print(_scores_table(snap))
    console.print(f"profile: {prof.name} · {prof.endpoints} endpoints · {prof.tests} tests. Run the requirements analysis again to map it to this code.")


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
        t.add_row(pid, "(requirements only, no code yet)" if meta.get("requirements_only") else meta["repo_root"], str(len(snaps)),
                  snaps[-1].sha[:12] if snaps else "-")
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


@product_app.command("strategy")
def product_strategy(product: str, no_llm: bool = False, out: Path | None = None) -> None:
    """Whole-product test strategy: which kinds of testing the product needs, in priority order, and why."""
    from rich.markdown import Markdown

    from qa_core.orchestration.product_strategy import (
        build_product_strategy,
        render_strategy_markdown,
        save_strategy,
    )

    svc = _svc()
    st = build_product_strategy(svc, product, gateway=_gateway(no_llm))
    path = save_strategy(svc, st)
    md = render_strategy_markdown(st)
    if out:
        out.write_text(md)
        console.print(f"written {out}")
    else:
        console.print(Markdown(md))
    console.print(f"[dim]saved {path} · {st.generated_by}[/dim]")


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
    from qa_core.model_gateway import gateway_if_reachable

    gw = gateway_if_reachable()
    if gw is None:
        console.print("[yellow]no model provider reachable: running deterministic tiers only[/yellow]")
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


@bench_app.command("requirements")
def bench_requirements(kit: Annotated[Path, typer.Option("--kit", help="folder with requirements/*.md and answer-key/*.yaml")],
                       packages: Annotated[Path, typer.Option("--packages", help="folder with one sub-folder of package JSON per document")],
                       out: Path | None = None) -> None:
    """Score requirement analyses against answer keys: extraction, code mapping, false coverage, test types, boundaries, criteria, ambiguities."""
    import json as _json

    from benchmarks.requirements_eval import render, run

    result = run(kit, packages)
    console.print(render(result))
    if out:
        out.write_text(_json.dumps(result, indent=1))
        console.print(f"written {out}")


@bench_app.command("defects")
def bench_defects(product: Annotated[list[str] | None, typer.Option("--product", help="only these examples/<product>")] = None,
                  workspace: Path = Path(".tmp-docker-ws/bench-defects"), out: Path = Path("benchmarks/baselines")) -> None:
    """PRD to caught defects, end to end: analyse each example PRD, generate and run tests in the sandbox, mutation-test the code behind
    the requirements; reports coverage and the share of deliberate defects the generated tests catch. Needs Docker."""
    from benchmarks.defects import render, run, save

    agg = run(workspace.resolve(), product, progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print(render(agg))
    console.print(f"written {save(agg, out)}")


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


@plugins_app.command("certify")
def plugins_certify(command: Annotated[str | None, typer.Option("--command", help="out-of-process plugin command line")] = None,
                    builtin: Annotated[str | None, typer.Option("--builtin")] = None, sandbox: bool = False, out: Path | None = None) -> None:
    """Run the certification suite against a plugin (an out-of-process command, or a first-party plugin id)."""
    import shlex

    from plugins._sdk import get_plugin
    from plugins._sdk.certify import certify
    from plugins._sdk.rpc import RemotePlugin
    from qa_core.kernel import build_kernel

    plugin = RemotePlugin(shlex.split(command)) if command else get_plugin(builtin or "")
    try:
        rep = certify(plugin, kernel=build_kernel(WORKSPACE / "kernel") if sandbox else None, run_sandbox=sandbox)
    finally:
        if command:
            plugin.close()
    text = rep.render()
    console.print(text)
    if out:
        out.write_text(text)
    if not rep.passed:
        raise typer.Exit(1)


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
    """Analyze a requirement document (Markdown, text, PDF or Word) and write the quality package, with its test strategy."""
    from qa_core.orchestration import run_feature_workflow

    pkg = run_feature_workflow(_svc(), product, doc, profile=profile, gateway=_gateway(no_llm), title=title)
    _emit(pkg, out, product)
    for r in pkg.requirements[:15]:
        console.print(f"  {r.id} [{r.kind}] {r.text[:90]} -> {', '.join(r.mapped_nodes) or ('no code yet' if _svc().is_requirements_only(product) else 'unmapped')}{'  ⚠ ' + '; '.join(r.ambiguities) if r.ambiguities else ''}")



# -- Phase 5: delivery governance ---------------------------------------------------------------------
release_app = typer.Typer(help="Release-driven workflow: assess a candidate build on stored evidence; replay decisions")
waiver_app = typer.Typer(help="Waivers: owner, reason, different approver, expiry (policy-enforced)")
defect_app = typer.Typer(help="Defect ledger: triage, file to a tracker, verify fixes in the sandbox")
manual_app = typer.Typer(help="Manual execution: human sessions with step evidence; browser agent through the action broker")
continuous_app = typer.Typer(help="Continuous workflow: graph refresh, flakiness, selection calibration and tuning")
verify_app = typer.Typer(help="Benign, read-only production verification")
for _name, _sub in (("release", release_app), ("waiver", waiver_app), ("defect", defect_app), ("manual", manual_app), ("continuous", continuous_app),
                    ("verify", verify_app)):
    app.add_typer(_sub, name=_name)


@product_app.command("config")
def product_config_cmd(product: str, key: str, value: str) -> None:
    """Set one product configuration key to a JSON value, e.g. `policy_packs '["release"]'` or `tracker '{"kind":"github"}'`."""
    import json as _json

    try:
        parsed = _json.loads(value)
    except ValueError:
        parsed = value
    _svc().set_product_config(product, key, parsed)
    console.print(f"{product}.{key} = {_json.dumps(parsed)}")


@app.command("policy-packs")
def policy_packs_cmd() -> None:
    """List the policy library packs a product can enable (`qa product config <id> policy_packs '[...]'`)."""
    from qa_core.policy_engine import load_policies, policy_packs

    for pack in policy_packs():
        console.print(f"{pack:12} " + ", ".join(g.id for g in load_policies(packs=[pack]).gates if g.id not in {x.id for x in load_policies().gates}))


@release_app.command("assess")
def release_assess(product: str, candidate: str = "HEAD", since: str | None = None, pack: Annotated[list[str] | None, typer.Option("--pack")] = None,
                   no_llm: bool = True) -> None:
    """Judge every stored result for the candidate (fresh / carried / stale / incompatible / untrusted), evaluate gates, decide."""
    from qa_core.governance import assess_release, write_release

    rec = assess_release(_svc(), product, candidate, since, packs=pack, gateway=_gateway(no_llm), progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    md, _ = write_release(rec, WORKSPACE)
    for g in rec.gates:
        if g.state.value not in ("NOT_APPLICABLE",):
            console.print(f"  gate {g.gate_id}: {g.state.value}")
    console.print(f"[bold]decision: {rec.decision}[/bold] · record {rec.id} · digest {rec.digest[:16]}\nreport: {md}")
    if rec.decision != "RELEASE":
        raise typer.Exit(3)


@release_app.command("replay")
def release_replay(product: str, release_id: str) -> None:
    """Re-evaluate a stored release record as of its original instant; exit 1 if anything differs."""
    from qa_core.governance import load_release, replay

    ok, again, diffs = replay(_svc(), load_release(WORKSPACE, product, release_id))
    console.print(f"{'reproduced' if ok else 'DIFFERS'}: {again.decision} digest {again.digest[:16]}")
    for d in diffs:
        console.print(f"  - {d}")
    if not ok:
        raise typer.Exit(1)


@waiver_app.command("grant")
def waiver_grant(gate: str, owner: str, reason: str, approved_by: Annotated[str, typer.Option("--approved-by")],
                 expires_in: Annotated[str, typer.Option("--expires-in", help="e.g. 12h, 7d (max 30d)")], product: str | None = None,
                 candidate: str | None = None, pack: Annotated[list[str] | None, typer.Option("--pack")] = None) -> None:
    from qa_core.governance import WaiverError, WaiverStore, parse_duration
    from qa_core.kernel import build_kernel
    from qa_core.policy_engine import load_policies
    from qa_core.schemas.common import now

    try:
        w = WaiverStore(WORKSPACE, load_policies(packs=pack), audit=build_kernel(WORKSPACE / "kernel", with_docker=False).ctx.audit).grant(
            gate_id=gate, owner=owner, reason=reason, approved_by=approved_by, expires_at=now() + parse_duration(expires_in), product_id=product, candidate=candidate)
    except WaiverError as e:
        console.print(f"[red]refused:[/red] {e}")
        raise typer.Exit(2) from e
    console.print(f"{w.id} {w.gate_id} until {w.expires_at.isoformat()[:16]} (owner {w.owner}, approved by {w.approved_by})")


@waiver_app.command("list")
def waiver_list(product: str | None = None, all_: Annotated[bool, typer.Option("--all")] = False) -> None:
    from qa_core.governance import WaiverStore
    from qa_core.policy_engine import load_policies

    st = WaiverStore(WORKSPACE, load_policies())
    for w in (st.all() if all_ else st.active(product)):
        console.print(f"{w.id} {w.gate_id:24} {'active ' if w.is_valid() else 'expired'} until {w.expires_at.isoformat()[:16]} owner={w.owner} approver={w.approved_by} · {w.reason}")


@waiver_app.command("revoke")
def waiver_revoke(waiver_id: str, by: str, reason: str = "") -> None:
    from qa_core.governance import WaiverStore
    from qa_core.kernel import build_kernel
    from qa_core.policy_engine import load_policies

    WaiverStore(WORKSPACE, load_policies(), audit=build_kernel(WORKSPACE / "kernel", with_docker=False).ctx.audit).revoke(waiver_id, by, reason)
    console.print(f"{waiver_id} revoked")


def _defects():
    from execution.defect_store import DefectStore
    from qa_core.kernel import build_kernel

    return DefectStore(WORKSPACE, audit=build_kernel(WORKSPACE / "kernel", with_docker=False).ctx.audit)


@defect_app.command("list")
def defect_list(product: str | None = None, status: str | None = None) -> None:
    for d in _defects().list(product, {status} if status else None):
        console.print(f"{d.id} {d.severity} {d.status:12} {d.title[:90]} ({len(d.occurrences)} more occurrence(s))")


@defect_app.command("show")
def defect_show(defect_id: str) -> None:
    from execution.defects import render_defect

    d = _defects().get(defect_id)
    console.print(render_defect(d))
    for h in d.history:
        console.print(f"  {h['at'][:19]} {h.get('from')} -> {h['to']} by {h['by']} {h.get('note', '')}")


@defect_app.command("approve")
def defect_approve(defect_id: str, by: str, note: str = "") -> None:
    console.print(_defects().transition(defect_id, "approved", by=by, note=note).status)


@defect_app.command("reject")
def defect_reject(defect_id: str, by: str, note: str = "") -> None:
    console.print(_defects().transition(defect_id, "rejected", by=by, note=note).status)


@defect_app.command("close")
def defect_close(defect_id: str, by: str, note: str = "") -> None:
    console.print(_defects().transition(defect_id, "closed", by=by, note=note).status)


@defect_app.command("file")
def defect_file(defect_id: str, by: str) -> None:
    """File an APPROVED defect with the product's tracker (config `tracker`: file | github | jira)."""
    from integrations.trackers import tracker_from_config

    store = _defects()
    d = store.get(defect_id)
    if d.status != "approved":
        console.print(f"[red]{defect_id} is {d.status}; only approved defects are filed[/red]")
        raise typer.Exit(2)
    svc = _svc()
    ref = tracker_from_config(svc.product_config(d.product_id).get("tracker"), WORKSPACE, svc.repo_root(d.product_id)).file(d)
    store.transition(defect_id, "filed", by=by, note=ref, tracker_ref=ref)
    console.print(f"filed: {ref}")


@defect_app.command("verify")
def defect_verify(defect_id: str, fix: str, by: str, env: str = "test-01", no_llm: bool = True) -> None:
    """Re-run the defect's failing checks and the regression selection on the fixing commit, in the sandbox."""
    from qa_core.orchestration.fix_verification import verify_fix

    fv = verify_fix(_svc(), defect_id, fix, by=by, environment_id=env, gateway=_gateway(no_llm), progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    for r in fv.reproduction:
        console.print(f"  {r['test_id']}: {r['status']} ({r['verdict']})")
    console.print(f"[bold]{fv.outcome}[/bold] " + "; ".join(fv.notes))
    if fv.outcome != "VERIFIED":
        raise typer.Exit(3)


@manual_app.command("start")
def manual_start(product: str, cases: Path, case_id: str, executor: str, env: str = "test-01", approval: str | None = None) -> None:
    """Start a human session for one case from a YAML file of manual cases."""
    from execution.manual import ManualExecutor, load_cases

    case = next((c for c in load_cases(cases) if c.id == case_id), None)
    if case is None:
        console.print(f"[red]no case {case_id} in {cases}[/red]")
        raise typer.Exit(2)
    ex = ManualExecutor(_svc())
    s = ex.start(product, case, executor, env, approval_id=approval)
    console.print(ex.checklist(s.id))


@manual_app.command("record")
def manual_record(session: str, step: int, status: str, note: str = "", evidence: Annotated[list[Path] | None, typer.Option("--evidence")] = None) -> None:
    from execution.manual import ManualExecutor

    ManualExecutor(_svc()).record(session, step, status.upper(), note, list(evidence or []))
    console.print(f"step {step}: {status.upper()}")


@manual_app.command("complete")
def manual_complete(session: str, vision: bool = False) -> None:
    from execution.manual import ManualExecutor

    rep = ManualExecutor(_svc()).complete(session, gateway=_gateway(not vision) if vision else None)
    for r in rep.results:
        console.print(f"  {r.test_id}: {r.status.value} ({r.verifier_verdict}) {r.message[:100]}")


@manual_app.command("show")
def manual_show(session: str) -> None:
    from execution.manual import ManualExecutor

    console.print(ManualExecutor(_svc()).checklist(session))


@manual_app.command("browser")
def manual_browser(product: str, cases: Path, case_id: str, env: str = "test-01", secret: Annotated[list[str] | None, typer.Option("--secret", help="NAME=ENVVAR: value read from your environment")] = None,
                   approval: str | None = None, llm: bool = False) -> None:
    """Run a case with the browser agent: actions (scripted, or proposed by a model with --llm) pass the action broker, then Playwright runs them in the sandbox."""
    import os as _os

    from execution.manual import load_cases
    from execution.manual.browser import BrowserExecutor, propose_with_model

    case = next((c for c in load_cases(cases) if c.id == case_id), None)
    if case is None:
        console.print(f"[red]no case {case_id} in {cases}[/red]")
        raise typer.Exit(2)
    if llm:
        case = propose_with_model(_gateway(False), case)
    secrets = {}
    for item in secret or []:
        name, _, var = item.partition("=")
        secrets[name] = _os.environ.get(var or name, "")
    rep = BrowserExecutor(_svc()).run(product, case, env, secrets=secrets, approval_id=approval, agent="llm" if llm else "scripted",
                                      progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    for r in rep.results:
        console.print(f"  {r.test_id}: {r.status.value} ({r.verifier_verdict}) {r.message[:100]}")
    for n in rep.notes[1:]:
        console.print(f"  [yellow]{n}[/yellow]")


@continuous_app.command("run")
def continuous_run(product: str, full_suite: bool = False, env: str = "test-01", no_tune: bool = False, no_llm: bool = True) -> None:
    from qa_core.orchestration.continuous import render_continuous, run_continuous

    rep = run_continuous(_svc(), product, full_suite=full_suite, environment_id=env, gateway=_gateway(no_llm), apply_tuning=not no_tune,
                         progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    out = WORKSPACE / "products" / product / "continuous"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{rep.id}.md").write_text(render_continuous(rep))
    (out / f"{rep.id}.json").write_text(rep.model_dump_json(indent=1))
    console.print(render_continuous(rep))


@verify_app.command("production")
def verify_production_cmd(product: str, env: str, approved_by: Annotated[str, typer.Option("--approved-by")], build: str = "HEAD") -> None:
    """Read-only probes (GET/HEAD) and the build-identity check against a deployed environment."""
    from qa_core.orchestration.production import verify_production

    rep = verify_production(_svc(), product, env, approved_by=approved_by, build_ref=build, progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
    out = WORKSPACE / "products" / product / "production"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{rep.id}.json").write_text(rep.model_dump_json(indent=1))
    for r in rep.results:
        console.print(f"  {r.test_id}: {r.status.value} ({r.verifier_verdict}) {r.message}")
    for n in rep.notes:
        console.print(f"  {n}")
    if any(r.status.value != "PASS" for r in rep.results) or not rep.results:
        raise typer.Exit(3)


@bench_app.command("release")
def bench_release_cmd(out: Path = Path("benchmarks/baselines/dev-release")) -> None:
    """Known-blocking release situations must never release, positive controls must, every decision must replay."""
    from benchmarks.release import run_release_benchmark, write_release_bench

    agg, results = run_release_benchmark(progress=lambda r: console.print(f"  {'[green]ok[/green]' if r.correct else '[red]XX[/red]'} {r.id} {r.decision} replay={r.replay_ok}"))
    md = write_release_bench(agg, results, out)
    console.print(f"[{'green' if agg['passed'] else 'red'}]passed={agg['passed']}[/] false approvals={agg['false_release_approvals']} report: {md}")
    if not agg["passed"]:
        raise typer.Exit(1)


api_app = typer.Typer(help="REST API server and tokens")
app.add_typer(api_app, name="api")


@api_app.command("token")
def api_token(workspace: str, name: str, role: str = "member", root: Path = Path(".qa-server")) -> None:
    """Create an API token for one workspace (shown once; stored hashed)."""
    from apps.api.auth import TokenStore

    console.print(TokenStore(root.resolve()).create(workspace, name, role))


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8080, root: Path = Path(".qa-server"), portal: bool = False, allow_local_paths: bool = True,
          workspace: str = "default",
          no_auth: Annotated[bool, typer.Option("--no-auth", help="skip the token check (localhost only, not with --portal); "
                                                "requests without a token act as admin of `workspace`")] = False) -> None:
    """Run the API + web UI (http://host:port/agents/qa/). On first start an admin token is created for `workspace` and printed once."""
    import os as _os

    try:
        import uvicorn
    except ImportError:
        console.print("[red]qa serve needs the server extra:[/red] uv tool install 'qa-agents\\[server] @ git+https://github.com/gopalthota-ai/qa-agents'")
        raise typer.Exit(1) from None

    from apps.api.auth import TokenStore

    root = root.resolve()
    _os.environ["QA_API_ROOT"] = str(root)
    if allow_local_paths:
        _os.environ["QA_API_ALLOW_LOCAL_PATHS"] = "1"
    if portal:
        _os.environ["QA_PORTAL"] = "1"
    if no_auth:
        if host not in ("127.0.0.1", "localhost", "::1"):
            console.print("[red]--no-auth is for local use only: bind to 127.0.0.1[/red]")
            raise typer.Exit(2)
        if portal:
            console.print("[red]--no-auth cannot be combined with --portal[/red]")
            raise typer.Exit(2)
        _os.environ["QA_API_NO_AUTH"] = "1"
        _os.environ["QA_API_NO_AUTH_WORKSPACE"] = workspace
        console.print(f"[yellow]no-auth mode: requests from this machine act as admin of workspace '{workspace}' without a token[/yellow]")
    store = TokenStore(root)
    if not no_auth and not store.path.exists():
        console.print(f"admin token for workspace '{workspace}' (shown once): [bold]{store.create(workspace, 'admin', 'admin')}[/bold]")
    if host not in ("127.0.0.1", "localhost") and allow_local_paths:
        console.print("[yellow]local-path onboarding is enabled on a non-local interface; use --no-allow-local-paths for shared servers[/yellow]")
    uvicorn.run("apps.api.main:app", host=host, port=port, log_level="info")


ci_app = typer.Typer(help="CI entry point (used by the GitHub Action)")
app.add_typer(ci_app, name="ci")


@ci_app.command("run")
def ci_run(product: str = "app", repo: Path = Path("."), base: str = "origin/main", head: str = "HEAD", pr: int | None = None,
           publish: bool = False, automate: bool = False, plugins: Annotated[list[str] | None, typer.Option("--plugin")] = None,
           release_gate: bool = False, pack: Annotated[list[str] | None, typer.Option("--pack")] = None, env: str = "test-01",
           summary: Path | None = None) -> None:
    """Onboard (incrementally) -> analyze base..head -> optionally execute in the sandbox -> optionally gate the release.
    Exit codes: 0 ok, 3 release gate not RELEASE, 4 sandbox results failing. Writes a Markdown summary for the CI job page."""
    import os as _os

    from qa_core.governance import assess_release, write_release
    from qa_core.orchestration import (
        AutomationOptions,
        render_package,
        run_automation,
        run_change_workflow,
        write_package,
        write_report,
    )

    svc = _svc()
    root = repo.resolve()
    if product not in svc.products():
        svc.onboard(root, product_id=product)
    else:
        svc.refresh(product)
    pkg = run_change_workflow(svc, product, base, head, profile="quick", gateway=None, title=f"CI {base}..{head}")
    md, _ = write_package(pkg, WORKSPACE / "products" / product / "packages")
    lines = [f"## qa-agents: {base}..{head}", "", (f"Risk **{pkg.risk.level}** ({pkg.risk.score}) · {len(pkg.test_cases)} test cases · "
             f"{len(pkg.regression.selected)}/{pkg.regression.total_tests} regression tests selected"), ""]
    mand = [d.capability_id for d in pkg.applicability.decisions if d.classification.value == "MANDATORY"]
    lines.append("Mandatory: " + (", ".join(mand) or "none"))
    code = 0
    if publish and pr is not None:
        from integrations import github

        console.print(github.publish_comment(root, pr, render_package(pkg, pr_mode=True)))
    if automate:
        rep = run_automation(svc, pkg, AutomationOptions(environment_id=env, plugins=plugins or ["pytest", "vitest", "semgrep", "gitleaks"], profile="quick"),
                             gateway=None, progress=lambda m: console.print(f"  [dim]{m}[/dim]"))
        write_report(rep, WORKSPACE / "products" / product / "executions")
        m = rep.metrics
        lines += ["", (f"Sandbox: {m.get('passed')} passed, {m.get('failed')} failed, {m.get('errors')} errors, {m.get('verified')} verified · "
                      f"{m.get('defects')} defect draft(s)")]
        if m.get("failed") or m.get("errors"):
            code = 4
    if release_gate:
        rec = assess_release(svc, product, head, base, packs=pack)
        write_release(rec, WORKSPACE)
        lines += ["", f"Release gate: **{rec.decision}**", *[f"- {a}" for a in rec.required_actions[:10]]]
        if rec.decision != "RELEASE":
            code = 3
    text = "\n".join(lines) + "\n"
    console.print(text)
    target = summary or (Path(_os.environ["GITHUB_STEP_SUMMARY"]) if _os.environ.get("GITHUB_STEP_SUMMARY") else None)
    if target:
        with target.open("a") as f:
            f.write(text + f"\nPackage: `{md}`\n")
    if code:
        raise typer.Exit(code)


export_app = typer.Typer(help="Push designed cases and results to test management; publish packages to Confluence (credentials from env)")
app.add_typer(export_app, name="export")


def _pkg_and_report(product: str, package: str, execution: str | None):
    from qa_core.orchestration import load_package
    from qa_core.schemas import ExecutionReport

    pkg = load_package(WORKSPACE / "products" / product / "packages" / f"{package}.json")
    rep = None
    if execution:
        hit = next((WORKSPACE / "products" / product).rglob(f"{execution}.json"), None)
        if hit is None:
            console.print(f"[red]execution {execution} not found[/red]")
            raise typer.Exit(2)
        rep = ExecutionReport.model_validate_json(hit.read_text())
    return pkg, rep


@export_app.command("testrail")
def export_testrail(product: str, package: str, section_id: int, project_id: int, execution: str | None = None) -> None:
    from integrations.test_management import TestRail

    pkg, rep = _pkg_and_report(product, package, execution)
    console.print(TestRail(section_id, project_id).push(pkg, rep))


@export_app.command("xray")
def export_xray(product: str, package: str, execution: str, project_key: str) -> None:
    from integrations.test_management import Xray

    pkg, rep = _pkg_and_report(product, package, execution)
    console.print(Xray().push(pkg, rep, project_key))


@export_app.command("zephyr")
def export_zephyr(product: str, package: str, project_key: str, execution: str | None = None) -> None:
    from integrations.test_management import ZephyrScale

    pkg, rep = _pkg_and_report(product, package, execution)
    console.print(ZephyrScale(project_key).push(pkg, rep))


@export_app.command("confluence")
def export_confluence(product: str, package: str, space: str, parent_id: str | None = None) -> None:
    from integrations.test_management import Confluence
    from qa_core.orchestration import render_package

    pkg, _ = _pkg_and_report(product, package, None)
    console.print(Confluence(space, parent_id).publish(f"Quality package: {pkg.changeset.title or pkg.run_id}", render_package(pkg)))


# -- models: share local models with a hosted server; fine-tune them on qa-agents' own work --------------------------
models_app = typer.Typer(help="Share local models behind API keys; build training data and fine-tune local models")
models_key_app = typer.Typer(help="API keys for `qa models share`")
models_app.add_typer(models_key_app, name="key")
app.add_typer(models_app, name="models")
MLX_SERVED_MODEL = "default_model"  # the name under which mlx_lm serves the model with the adapter
TRAIN_BASE = "mlx-community/Qwen3-8B-4bit"


@models_app.command("share")
def models_share(host: str = "127.0.0.1", port: int = 11500,
                 model: Annotated[list[str] | None, typer.Option("--model", help="model to share (repeat); default: the models config/models.yaml routes to")] = None,
                 upstream: str = "http://127.0.0.1:11434", concurrency: int = 2, queue: int = 8,
                 keys_file: Path | None = None,
                 allow_public: Annotated[bool, typer.Option(help="allow a public address; only behind a TLS tunnel")] = False) -> None:
    """Serve local Ollama models to a hosted qa-agents server, behind API keys (Ollama itself stays on localhost)."""
    import logging

    import uvicorn

    from qa_core.model_gateway import load_config
    from qa_core.model_gateway.share import DEFAULT_KEYS, KeyStore, ShareConfig, create_app, host_is_private

    if not host_is_private(host) and not allow_public:
        console.print(f"[red]{host} is a public address.[/red] Share over a private network (a Tailscale 100.x address) or put a TLS tunnel in front "
                      "and pass --allow-public.")
        raise typer.Exit(2)
    keys = KeyStore(keys_file or DEFAULT_KEYS)
    if not keys.names():
        console.print("[red]no API keys yet.[/red] Create one first: qa models key create <name>")
        raise typer.Exit(2)
    models = list(model or sorted({r.model for r in load_config().roles.values() if r.provider == "local-ollama"}))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    console.print(f"sharing {', '.join(models)} at http://{host}:{port} for {len(keys.names())} key(s); Ollama at {upstream} stays private")
    uvicorn.run(create_app(ShareConfig(upstream=upstream, models=models, concurrency=concurrency, queue=queue), keys), host=host, port=port, log_level="warning")


@models_key_app.command("create")
def models_key_create(name: str, keys_file: Path | None = None) -> None:
    """Create a key for one hosted server or person (shown once; stored hashed)."""
    from qa_core.model_gateway.share import DEFAULT_KEYS, KeyStore
    key = KeyStore(keys_file or DEFAULT_KEYS).create(name)
    console.print(f"key for {name} (shown once, set it as QA_SHARED_API_KEY on the hosted server): [bold]{key}[/bold]")


@models_key_app.command("list")
def models_key_list(keys_file: Path | None = None) -> None:
    from qa_core.model_gateway.share import DEFAULT_KEYS, KeyStore
    for n in KeyStore(keys_file or DEFAULT_KEYS).names():
        console.print(n)


@models_key_app.command("revoke")
def models_key_revoke(name: str, keys_file: Path | None = None) -> None:
    from qa_core.model_gateway.share import DEFAULT_KEYS, KeyStore
    console.print(f"revoked {KeyStore(keys_file or DEFAULT_KEYS).revoke(name)} key(s) named {name}")


@models_app.command("failures")
def models_failures(product: str, execution: str,
                    unlabelled: Annotated[bool, typer.Option(help="only failures without a label yet")] = False) -> None:
    """The failed tests of a run, what the classifier said, and any label recorded, to label with `qa models label`."""
    from rich.table import Table as RichTable

    from qa_core.training import LabelError, run_failures

    try:
        rows = run_failures(WORKSPACE, product, execution)
    except LabelError as e:
        console.print(f"[red]{e}[/red] (workspace {WORKSPACE}; set QA_WORKSPACE for runs started from the web UI)")
        raise typer.Exit(2) from None
    if unlabelled:
        rows = [r for r in rows if not r["label"]]
    if not rows:
        console.print("no failures to label" if unlabelled else f"no failed tests in {execution}")
        return
    t = RichTable("test id", "status", "classifier said", "your label", "message")
    for r in rows:
        said = (r["classifier"] or "-") + (" (confirmed)" if r["confirmed"] else "")
        t.add_row(r["test_id"], r["status"], said, r["label"] or "-", r["message"][:80].replace("\n", " "))
    console.print(t)
    console.print(f'label one with: qa models label {product} {execution} "<test id>" <LABEL> --reason "..." --by "..."')


@models_app.command("label")
def models_label(product: str, execution: str, test_id: str, label: str,
                 reason: Annotated[str, typer.Option(help="why: the fact that decides it")],
                 by: Annotated[str, typer.Option(help="who decided")]) -> None:
    """Record what really caused a failing test. These labels are the most valuable training examples."""
    from qa_core.training import LabelError, label_failure

    try:
        rec = label_failure(WORKSPACE, product, execution, test_id, label, reason, by)
    except LabelError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from None
    console.print(f"labelled {test_id} as {rec['label']}")


@models_app.command("training-data")
def models_training_data(out: Path = Path(".qa/training/classifier"),
                         dataset: Annotated[list[Path] | None, typer.Option("--dataset", help="labelled failure folder (repeat)")] = None,
                         include_runs: Annotated[bool, typer.Option(help="add run classifications the evidence confirmed")] = False) -> None:
    """Failure-classifier training data: train / valid / test JSONL in chat format, from your labels and labelled datasets."""
    from qa_core.training import export_classifier, from_datasets, from_labels, from_runs

    folders = list(dataset or [p for p in (Path("benchmarks/dev/failures"), Path("benchmarks/validation/failures")) if p.is_dir()])
    examples = [*from_labels(WORKSPACE), *from_datasets(folders), *(from_runs(WORKSPACE) if include_runs else [])]
    s = export_classifier(out, examples)
    console.print(f"{s['examples']} examples ({', '.join(f'{k} {v}' for k, v in s['origins'].items())}) -> {out}: "
                  f"train {s['by_split']['train']}, valid {s['by_split']['valid']}, test {s['by_split']['test']}")
    if s["by_split"]["train"] < 200:
        console.print("[yellow]under 200 training examples: expect little gain over the base model. Label more failures with `qa models label`.[/yellow]")


@models_app.command("train")
def models_train(data: Path = Path(".qa/training/classifier"), base: str = TRAIN_BASE, out: Path = Path(".qa/models/classifier-lora"),
                 iters: int = 300, batch_size: int = 2, num_layers: int = 16, learning_rate: float = 1e-5) -> None:
    """Fine-tune a LoRA adapter on the training data with MLX (Apple silicon). The base model downloads on first use."""
    import subprocess
    import sys

    for split in ("train", "valid"):
        if not (data / f"{split}.jsonl").exists() or not (data / f"{split}.jsonl").read_text().strip():
            console.print(f"[red]{data / (split + '.jsonl')} is missing or empty: run qa models training-data first[/red]")
            raise typer.Exit(2)
    cmd = [sys.executable, "-m", "mlx_lm", "lora", "--model", base, "--train", "--data", str(data), "--adapter-path", str(out), "--iters", str(iters),
           "--batch-size", str(batch_size), "--num-layers", str(num_layers), "--learning-rate", str(learning_rate), "--mask-prompt",
           "--max-seq-length", "4096", "--grad-checkpoint", "--steps-per-eval", str(max(25, iters // 6))]
    console.print(" ".join(cmd))
    code = subprocess.run(cmd, check=False).returncode
    if code:
        raise typer.Exit(code)
    (out / "qa-training.json").write_text(json.dumps({"base": base, "data": str(data), "iters": iters}, indent=1))
    console.print(f"adapter saved to {out}. Next: qa models serve-trained, then qa models eval-classifier --model local-mlx/{MLX_SERVED_MODEL}")


def _mlx_model_cached(repo: str) -> bool:
    """True when the model's config and weights are in the Hugging Face cache (MLX downloads skip README files,
    so huggingface_hub's own completeness check would call the snapshot incomplete)."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    config = try_to_load_from_cache(repo, "config.json")
    return isinstance(config, str) and any(Path(config).parent.glob("*.safetensors"))


@models_app.command("serve-trained")
def models_serve_trained(adapter: Path = Path(".qa/models/classifier-lora"), base: str | None = None, port: int = 8081) -> None:
    """Serve the base model with the fine-tuned adapter on 127.0.0.1 (OpenAI-compatible), for the `local-mlx` provider."""
    import subprocess
    import sys

    meta = adapter / "qa-training.json"
    base = base or (json.loads(meta.read_text())["base"] if meta.exists() else TRAIN_BASE)
    if not (adapter / "adapters.safetensors").exists():
        console.print(f"[red]no adapter in {adapter}[/red]: run qa models train first")
        raise typer.Exit(1)
    cmd = [sys.executable, "-m", "mlx_lm", "server", "--model", base, "--adapter-path", str(adapter), "--host", "127.0.0.1", "--port", str(port),
           "--chat-template-args", json.dumps({"enable_thinking": False})]
    env = dict(os.environ)
    if _mlx_model_cached(base):  # once downloaded, stay offline: the server otherwise asks Hugging Face on every load
        env.setdefault("HF_HUB_OFFLINE", "1")
    # mlx_lm's server applies --adapter-path only to the model it calls "default_model"; a request naming the
    # base model by its id gets the plain base model, without the adapter
    console.print(f"serving {base} + {adapter} at http://127.0.0.1:{port}/v1. Use it with QA_MODEL_CLASSIFIER=local-mlx/{MLX_SERVED_MODEL}")
    raise typer.Exit(subprocess.run(cmd, check=False, env=env).returncode)


@models_app.command("eval-classifier")
def models_eval_classifier(data: Path = Path(".qa/training/classifier/test.jsonl"),
                           model: Annotated[str | None, typer.Option(help="provider/model to evaluate, e.g. local-ollama/qwen3:8b or local-mlx/default_model")] = None,
                           limit: int | None = None) -> None:
    """Accuracy of a classifier model on the held-back test split, to compare the base and the fine-tuned model."""
    from qa_core.model_gateway import ModelGateway, load_config
    from qa_core.training import evaluate_classifier

    if model:
        os.environ["QA_MODEL_CLASSIFIER"] = model
    gw = ModelGateway(load_config())
    gw.config.cache = False
    r = evaluate_classifier(gw, data, limit)
    console.print(f"{model or 'configured classifier'}: accuracy {r['accuracy']} on {r['cases']} cases")
    for k, v in r["wrong"].items():
        console.print(f"  {k}: {v}")

if __name__ == "__main__":
    app()
