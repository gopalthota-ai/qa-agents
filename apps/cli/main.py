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
app.add_typer(registry_app, name="registry")
app.add_typer(bench_app, name="bench")
app.add_typer(kernel_app, name="kernel")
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


if __name__ == "__main__":
    app()
