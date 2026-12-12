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
