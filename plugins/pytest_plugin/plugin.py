"""pytest plugin: discover conventions → generate → validate → dry-run (collect-only) → execute in the sandbox → normalize."""
from __future__ import annotations

import ast
import dataclasses
import json
import re
import shlex
from pathlib import Path
from typing import Any

from plugins._sdk import (
    PLUGIN_API_VERSION,
    Bundle,
    Detection,
    Health,
    PermissionManifest,
    PluginMeta,
    ValidationResult,
    docker_available,
    ensure_image,
)
from plugins._sdk.conventions import SERVICE_LEVEL, Identity, PytestConventions, discover_pytest
from plugins._sdk.shell import copy_tree
from plugins._sdk.stubs import dependency_env, dependency_services
from plugins._sdk.sut import identity_slug
from qa_core.mutation import HARNESS as MUTATION_HARNESS
from qa_core.schemas import (
    Environment,
    Evidence,
    ExecutionJob,
    ExecutionResult,
    ResourceQuota,
    SafetyClass,
    StepStatus,
)

from . import generator

GENERATED_DIR = "qa_generated"
OUTCOME = {"passed": StepStatus.PASS, "failed": StepStatus.FAIL, "error": StepStatus.ERROR, "skipped": StepStatus.SKIPPED, "xfailed": StepStatus.SKIPPED,
           "xpassed": StepStatus.PASS}


class PytestPlugin:
    meta = PluginMeta(id="pytest", version="0.1.0", api_version=PLUGIN_API_VERSION,
                      capabilities=["unit", "api", "integration", "regression", "smoke", "sanity", "negative", "boundary", "contract", "authentication",
                                    "authorization", "tenant_isolation", "multi_tenant_data", "feature_flag_states", "idempotency", "api_consumer_impact",
                                    "backward_compatibility", "data_integrity"],
                      domains=["A_functional", "D_security_privacy", "E_data"], permissions=PermissionManifest(safety_class=SafetyClass.BENIGN),
                      first_party=True, image="python:3.12-slim")

    def __init__(self) -> None:
        self.image: str | None = None
        self.conv: PytestConventions | None = None

    # -- lifecycle --------------------------------------------------------------------------------
    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: generation and validation only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 1024, "timeout_s": 600}

    def discover(self, repo: Path) -> Detection:
        self.conv = discover_pytest(repo)
        present = bool(self.conv.conftest) or any((repo / self.conv.test_root).glob("test_*.py")) or any(repo.glob("**/test_*.py"))
        notes = [f"test root {self.conv.test_root}", f"client fixture {self.conv.client_fixture}",
                 f"identities {[(i.fixture, i.tenant, i.role) for i in self.conv.identities]}"]
        return Detection(present=present, conventions=self.conv.__dict__ | {"identities": [i.__dict__ for i in self.conv.identities]}, notes=notes)

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        """Build (once) the execution image with the product's requirements. Network is used here, never at run time."""
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        conv = self.conv or discover_pytest(Path(plan["repo_root"]))
        reqs = "\n".join([*conv.requirements, "pytest>=8", "pytest-json-report>=1.5", "httpx>=0.27"]) + "\n"
        dockerfile = (f"FROM python:{conv.python}-slim\nENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1\n"
                      "COPY requirements.txt /deps/requirements.txt\nRUN pip install -r /deps/requirements.txt\n")
        try:
            self.image = ensure_image("pytest", dockerfile, {"requirements.txt": reqs}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    # -- generation -------------------------------------------------------------------------------
    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        conv = self.conv or discover_pytest(Path(plan["repo_root"]))
        auth = ((plan.get("service_config") or {}).get("auth") or {})
        configured = [i for i in (plan.get("identities") or []) if i.get("name") and i.get("token")]
        if configured:
            # several identities (roles, tenants) from the product config: the role matrix and two-tenant templates use them
            conv = dataclasses.replace(conv, identities=[Identity(fixture=f"qa_user_{identity_slug(i['name'])}", tenant=i.get("tenant"), role=i.get("role"))
                                                         for i in configured], seed=list(plan.get("seed") or []))
        elif not conv.identities and auth.get("token"):
            # no identity fixtures in the project, but the product configures a test-environment token: tests act as that user
            conv = dataclasses.replace(conv, identities=[Identity(fixture=generator.TEST_USER_FIXTURE)], seed=list(plan.get("seed") or []))
        if any(d.get("kind") == "smtp" for d in (plan.get("dependencies") or [])):
            conv = dataclasses.replace(conv, mailbox=True)
        endpoints: list[dict[str, Any]] = plan.get("endpoints", [])
        by_id = {e["id"]: e for e in endpoints}
        sources: list[str] = []
        tests: dict[str, dict[str, Any]] = {}
        seen_fn: set[str] = set()
        notes: list[str] = []
        needs_pytest = False
        for case in plan.get("cases", []):
            eps = [by_id[n] for n in case.get("node_ids", []) if n in by_id]
            if not eps:
                notes.append(f"{case['id']}: no endpoint in trace; left for manual/LLM authoring")
                continue
            for ep in eps[:2]:
                out = generator.gen_case(case, ep, endpoints, conv, mode)
                if out is None:
                    notes.append(f"{case['id']}: no template for {case['capability_id']} on {ep['id']}")
                    continue
                for fn, src, meta in (out if isinstance(out, list) else [out]):
                    if fn in seen_fn:
                        continue
                    seen_fn.add(fn)
                    needs_pytest = needs_pytest or "pytest." in src
                    sources.append(src)
                    tests[f"{conv.test_root}/{GENERATED_DIR}/test_generated.py::{fn}"] = meta
        files: dict[str, str] = {}
        if sources:
            files[f"{conv.test_root}/{GENERATED_DIR}/__init__.py"] = ""
            files[f"{conv.test_root}/{GENERATED_DIR}/test_generated.py"] = generator.render_file(sources, conv, needs_pytest)
            harness = generator.harness_conftest(conv)
            if harness:
                files[f"{conv.test_root}/{GENERATED_DIR}/conftest.py"] = harness
        if plan.get("tenancy_matrix"):
            # the whole product's scoped surface x identity classes, not only the impacted endpoints
            matrix = [t for t in generator.gen_tenancy_matrix(endpoints, conv) if t[0] not in seen_fn]
            if matrix:
                files[f"{conv.test_root}/{GENERATED_DIR}/__init__.py"] = ""
                files[f"{conv.test_root}/{GENERATED_DIR}/test_tenancy_matrix.py"] = generator.render_file([src for _, src, _ in matrix], conv, False)
                for fn, _src, meta in matrix:
                    tests[f"{conv.test_root}/{GENERATED_DIR}/test_tenancy_matrix.py::{fn}"] = meta
                notes.append(f"tenancy/authorization matrix: {len(matrix)} tests over {len({m['node_ids'][0] for _, _, m in matrix})} scoped endpoints")
            else:
                notes.append("tenancy matrix requested but no two-tenant identities or scoped endpoints found")
        return Bundle(files=files, mode=mode, notes=notes, tests=tests, selection=list(plan.get("selection", [])))

    def validate(self, bundle: Bundle) -> ValidationResult:
        msgs: list[str] = []
        ok = True
        for path, src in bundle.files.items():
            if not path.endswith(".py"):
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError as e:
                ok = False
                msgs.append(f"{path}: syntax error line {e.lineno}: {e.msg}")
                continue
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
                    asserts = sum(isinstance(n, ast.Assert) for n in ast.walk(node))
                    if asserts == 0:
                        ok = False
                        msgs.append(f"{path}::{node.name}: no assertion (assertion-quality rule)")
                    if any(isinstance(n, ast.Call) and ast.unparse(n.func) in ("pytest.skip", "pytest.xfail") for n in ast.walk(node)):
                        ok = False
                        msgs.append(f"{path}::{node.name}: skip/xfail in generated test")
        return ValidationResult(ok, msgs)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, [f"would run {len(bundle.tests)} generated tests and {len(bundle.selection)} selected existing tests in {env.id}"])

    # -- execution --------------------------------------------------------------------------------
    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None,
                  selection: list[str] | None = None, capability_ids: list[str] | None = None, collect_only: bool = False,
                  extra_env: dict[str, str] | None = None, dependencies: list[dict[str, Any]] | None = None, level: str = "in_process",
                  service_spec: dict[str, Any] | None = None, mutation_spec: str | None = None, **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first: no execution image")
        targets = list(selection or bundle.selection or [])
        gen_files = [p for p in bundle.files if p.endswith(".py") and "__init__" not in p and not p.endswith("conftest.py")]
        args = ["-q", "-p", "no:cacheprovider", "--continue-on-collection-errors", "--json-report", "--json-report-file=/work/pytest-report.json", "--junitxml=/work/junit.xml", "-o", "cache_dir=/tmp/.pytest_cache"]
        if collect_only:
            args.append("--collect-only")
        proj = (self.conv.project_root if self.conv else "").strip("/")
        rel = (lambda t: t[len(proj) + 1:] if proj and t.startswith(proj + "/") else t)   # run from the project folder: its imports and pytest settings apply
        pytest_cmd = f"python -m pytest {' '.join(shlex.quote(a) for a in args)} {' '.join(shlex.quote(rel(t)) for t in [*gen_files, *targets])}"
        workdir = f"/work/app/{proj}" if proj else "/work/app"
        deps = list(dependencies or [])
        has_db = any(d.get("kind") == "db" for d in deps)
        # tests that reach the database need its schema: the project's own migrations, run against the job's throwaway database
        project_dir = (repo_root / proj) if (repo_root and proj) else repo_root
        migrate = "alembic upgrade head" if has_db and project_dir is not None and (project_dir / "alembic.ini").exists() else ""
        services = dependency_services(deps)
        level_env: dict[str, str] = {}
        if level == "service":
            # the started product (its own start command, migrations, middleware, lifespan, pools) answers the tests over HTTP
            if not service_spec:
                raise RuntimeError("service-level tests need the product running as a sandbox service (configure `service` for the product)")
            from qa_core.schemas import ServiceSpec
            spec = ServiceSpec.model_validate(service_spec)
            spec = spec.model_copy(update={"env": {**spec.env, **dependency_env(deps)}})
            services = [*services, spec]
            level_env = {"QA_TEST_LEVEL": "service", "QA_BASE_URL": f"http://{spec.name}:{spec.port}"}
            migrate = ""                                   # the service migrates its own database on start
        script = "set -o pipefail 2>/dev/null; " + " && ".join([
            copy_tree("/src", "/work/app"),
            "if [ -d /work/generated ]; then cp -R /work/generated/. /work/app/; fi",
            f"cd {shlex.quote(workdir)}",
            *([migrate] if migrate else []),
            (pytest_cmd + "; code=$?; echo $code > /work/exit.txt; exit $code") if not mutation_spec else
            "QA_WORK=/work python /work/mutation_harness.py; code=$?; echo $code > /work/exit.txt; exit $code",
        ])
        caps = capability_ids or sorted({m["capability_id"] for m in bundle.tests.values()} | ({"regression"} if targets else set()))
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=caps, safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, command=["sh", "-c", script],
                            inputs={**{f"generated/{p}": c for p, c in bundle.files.items()},
                                    **({"mutants.json": mutation_spec, "mutation_harness.py": MUTATION_HARNESS} if mutation_spec else {})},
                            source_dir=str(repo_root) if repo_root else None, quota=ResourceQuota(cpus=1.0, memory_mb=1024, timeout_s=600),
                            services=services,
                            env={"QA_ENV": env.id, "QA_BASE_URL": env.base_url or "", "PYTHONPATH": workdir, **(extra_env or {}), **dependency_env(deps), **level_env})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        out = self._normalize(job, evidence, read)
        if job.env.get("QA_TEST_LEVEL") == "service":
            for r in out:
                r.test_id = r.test_id + SERVICE_LEVEL
        return out

    def _normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        report = next((e for e in evidence if e.labels.get("file") == "pytest-report.json"), None)
        out: list[ExecutionResult] = []
        if report is None:
            stderr = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stderr"), "")
            stdout = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stdout"), "")
            msg = (stderr or stdout)[-2000:] or f"job {job.status}: {job.status_reason}"
            return [ExecutionResult(job_id=job.id, test_id="pytest:session", status=StepStatus.ERROR, message=msg, evidence_ids=[e.id for e in evidence])]
        data = json.loads(read(report))
        for t in data.get("tests", []):
            outcome = OUTCOME.get(t.get("outcome", ""), StepStatus.ERROR)
            msg = ""
            for phase in ("setup", "call", "teardown"):
                ph = t.get(phase) or {}
                if ph.get("outcome") in ("failed", "error"):
                    crash = ph.get("crash") or {}
                    longrepr = str(ph.get("longrepr") or "")
                    # setup errors (a missing fixture) have no crash summary: the first "E " line of the report is the message
                    head = crash.get("message") or next((ln[1:].strip() for ln in longrepr.splitlines() if ln.startswith("E ")), "")
                    msg = (head + "\n" + longrepr).strip()
                    break
            if outcome == StepStatus.SKIPPED and not msg:
                msg = str((t.get("setup") or {}).get("longrepr") or "")
            proj = (self.conv.project_root if self.conv else "").strip("/")
            nodeid = f"{proj}/{t['nodeid']}" if proj and not t["nodeid"].startswith(proj + "/") else t["nodeid"]   # repo-relative, like the graph
            out.append(ExecutionResult(job_id=job.id, test_id=f"test:{nodeid}", status=outcome, duration_ms=int(float(t.get("duration") or 0) * 1000),
                                       message=re.sub(r"\x1b\[[0-9;]*m", "", msg)[-4000:], evidence_ids=[report.id]))
        # a file that cannot be collected (bad import, syntax) is one ERROR of its own; the rest of the run still counts
        proj = (self.conv.project_root if self.conv else "").strip("/")
        for c in data.get("collectors", []):
            nid = c.get("nodeid") or ""
            if c.get("outcome") == "failed" and nid.endswith(".py"):
                longrepr = str(c.get("longrepr") or "")
                head = next((ln[1:].strip() for ln in longrepr.splitlines() if ln.startswith("E ")), "collection failed")
                path = f"{proj}/{nid}" if proj and not nid.startswith(proj + "/") else nid
                out.append(ExecutionResult(job_id=job.id, test_id=f"test:{path}", status=StepStatus.ERROR, message=(head + "\n" + longrepr)[-4000:],
                                           evidence_ids=[report.id]))
        if not out:
            out.append(ExecutionResult(job_id=job.id, test_id="pytest:session", status=StepStatus.ERROR, message="no tests collected", evidence_ids=[report.id]))
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign plugin; nothing to recover"])
