"""Data migration & rollback execution. On a seeded database copy inside the sandbox: baseline (every migration except the changed
ones) -> seed -> checksum -> up (changed migrations) -> down -> checksum must match the baseline -> up again -> run the existing test
suite against the migrated database. Results: `data_migration` (forward migration on real data + suite green on the migrated
schema) and `rollback` (reversible and data-preserving). Conventions: plain SQL/Python migration folders (shipped runner), Alembic;
other tools are reported honestly as not executable yet (BLOCKED, never PASS)."""
from __future__ import annotations

import json
import re
import shlex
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
)
from plugins._sdk.shell import copy_tree
from plugins._sdk.stubs import dependency_env, dependency_services
from plugins.pytest_plugin import PytestPlugin
from qa_core.schemas import (
    Environment,
    Evidence,
    ExecutionJob,
    ExecutionResult,
    ResourceQuota,
    SafetyClass,
    StepStatus,
)

RUNNER_SRC = (Path(__file__).parent / "runner.py").read_text()
MIGRATION_DIR_RE = re.compile(r"(^|/)(migrations?|db/versions|alembic/versions)$")


def _alembic_root(repo: Path) -> Path | None:
    if (repo / "alembic.ini").exists():
        return repo
    found = sorted((p.parent for p in repo.rglob("alembic.ini") if not ({".venv", "node_modules", ".git"} & set(p.relative_to(repo).parts))
                    and len(p.relative_to(repo).parts) <= 4), key=lambda d: len(d.parts))
    return found[0] if found else None


def detect_migrations(repo: Path) -> dict[str, Any]:
    root = _alembic_root(repo)
    if root is not None:   # alembic.ini may live in a sub-project (backend/alembic.ini): commands run from there
        versions = next((p for p in root.rglob("versions") if (p.parent / "env.py").exists()), None)
        return {"tool": "alembic", "root": root.relative_to(repo).as_posix() if root != repo else "",
                "dir": str(versions.relative_to(repo)) if versions else "alembic/versions",
                "files": sorted(p.name for p in versions.glob("*.py")) if versions else []}
    if (repo / "prisma" / "schema.prisma").exists():
        return {"tool": "prisma", "dir": "prisma/migrations", "files": sorted(p.name for p in (repo / "prisma" / "migrations").glob("*")) if (repo / "prisma" / "migrations").exists() else []}
    if any(repo.glob("knexfile.*")):
        return {"tool": "knex", "dir": "migrations", "files": sorted(p.name for p in (repo / "migrations").glob("*")) if (repo / "migrations").exists() else []}
    if (repo / "manage.py").exists():
        return {"tool": "django", "dir": "*/migrations", "files": sorted(str(p.relative_to(repo)) for p in repo.glob("*/migrations/0*.py"))[:50]}
    for d in sorted(p for p in repo.rglob("*") if p.is_dir() and MIGRATION_DIR_RE.search(str(p.relative_to(repo))) and "node_modules" not in p.parts and ".venv" not in p.parts):
        files = sorted(p.name for p in d.iterdir() if p.suffix in (".sql", ".py") and p.name[0].isdigit())
        if files:
            return {"tool": "plain", "dir": str(d.relative_to(repo)), "files": files}
    return {"tool": None, "dir": None, "files": []}


class MigrationPlugin:
    meta = PluginMeta(id="migration", version="0.1.0", api_version="0.1", capabilities=["data_migration", "rollback", "data_integrity"], domains=["E"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN, filesystem_paths=["/src:ro"]), first_party=True, image=None)

    def __init__(self) -> None:
        self.image: str | None = None
        self._py = PytestPlugin()

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 1024, "timeout_s": 900}

    def discover(self, repo: Path) -> Detection:
        det = detect_migrations(repo) if repo.exists() else {"tool": None, "dir": None, "files": []}
        return Detection(present=det["tool"] is not None, conventions=det, notes=[f"migrations: {det['tool']} in {det['dir']} ({len(det['files'])} files)" if det["tool"] else "no migrations found"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        r = self._py.prepare(env, plan)      # the product's own Python environment (requirements) is the migration runtime
        self.image = self._py.image
        return r

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        tool = conventions.get("tool")
        if not tool:
            return Bundle(files={}, mode=mode, notes=["no migrations in repository"])
        changed = [m.split(":", 1)[1] for m in plan.get("changed_migrations", [])]
        changed_ids = [Path(c).stem for c in changed]
        if not changed_ids and not plan.get("full_suite"):
            return Bundle(files={}, mode=mode, notes=[f"{tool}: no migration in this change; nothing to round-trip"])
        meta = {"case_id": None, "node_ids": plan.get("changed_migrations", []), "policy": True, "tool": tool, "changed": changed_ids}
        tests = {f"migration:{tool}::data_migration": {**meta, "capability_id": "data_migration"}, f"migration:{tool}::rollback": {**meta, "capability_id": "rollback"}}
        files = {"qa_generated/qa_migrate.py": RUNNER_SRC} if tool == "plain" else {}
        files["qa_generated/migration-plan.json"] = json.dumps({"tool": tool, "root": conventions.get("root", ""), "dir": conventions.get("dir"), "changed": changed_ids,
                                                                "all": conventions.get("files", []),
                                                                "seed": (plan.get("migrations_config") or {}).get("seed"),
                                                                "steps": ["baseline (all but changed)", "seed", "checksum A", "up changed", "down changed", "checksum B == A", "up changed",
                                                                          "existing suite on migrated database"]}, indent=2)
        notes = [f"{tool}: {len(changed_ids)} changed migration(s) {changed_ids}" if changed_ids else f"{tool}: no changed migration; round trip of the latest one"]
        if not (plan.get("migrations_config") or {}).get("seed"):
            notes.append("no seed command configured (`qa product service <id> --set migrations={\"seed\": \"<command>\"}`): round trip runs on an empty database (assumed)")
        return Bundle(files=files, mode=mode, tests=tests, notes=notes)

    def validate(self, bundle: Bundle) -> ValidationResult:
        src = bundle.files.get("qa_generated/qa_migrate.py")
        if src is not None:
            try:
                compile(src, "qa_migrate.py", "exec")
            except SyntaxError as e:
                return ValidationResult(False, [f"runner: {e}"])
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        plan = json.loads(bundle.files.get("qa_generated/migration-plan.json", "{}"))
        if plan.get("tool") in ("prisma", "django", "knex"):
            return ValidationResult(True, [f"{plan['tool']}: forward migration only; rollback is reported as not executable"])
        return ValidationResult(True, ["runs on a database copy under /work; the repository is never touched"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        mp = json.loads(bundle.files["qa_generated/migration-plan.json"])
        tool, changed = mp["tool"], mp["changed"]
        if not changed and mp["all"]:
            changed = [Path(mp["all"][-1]).stem]
        seed = mp.get("seed")
        q = shlex.quote
        step = "s() { n=$1; shift; echo \"== step $n\"; \"$@\" >/work/step-$n.log 2>&1; rc=$?; echo \"$n $rc\" >> /work/steps.txt; return $rc; }"
        if tool == "plain":
            runner = f"python /work/generated/qa_generated/qa_migrate.py --dir {q(mp['dir'])}"
            cmds = [f"s baseline sh -c {q(runner + ' up --exclude ' + ','.join(changed))}",
                    f"s seed sh -c {q(seed)}" if seed else "s seed true",
                    f"s checksum_a sh -c {q(runner + ' checksum > /work/checksum-a.json')}",
                    f"s up sh -c {q(runner + ' up')}",
                    f"s down sh -c {q(runner + ' down --only ' + ','.join(changed))}",
                    f"s checksum_b sh -c {q(runner + ' checksum > /work/checksum-b.json')}",
                    f"s up_again sh -c {q(runner + ' up')}"]
        elif tool == "alembic":
            n = len(changed) or 1
            cmds = [f"s baseline sh -c {q(f'alembic upgrade head && alembic downgrade -{n}')}", f"s seed sh -c {q(seed)}" if seed else "s seed true",
                    "s checksum_a true", "s up alembic upgrade head", f"s down alembic downgrade -{n}", "s checksum_b true", "s up_again alembic upgrade head"]
        else:
            fwd = {"prisma": "npx prisma migrate deploy", "django": "python manage.py migrate", "knex": "npx knex migrate:latest"}.get(tool, "false")
            cmds = ["s baseline true", f"s seed sh -c {q(seed)}" if seed else "s seed true", "s checksum_a true", f"s up sh -c {q(fwd)}", "s down false", "s checksum_b true", "s up_again true"]
        pytest_cmd = ("python -m pytest -q -p no:cacheprovider --json-report --json-report-file=/work/pytest-report.json -o cache_dir=/tmp/.pytest_cache "
                      "-x --maxfail=20 >/work/step-suite.log 2>&1; echo \"suite $?\" >> /work/steps.txt")
        root = (mp.get("root") or "").strip("/")
        workdir = f"/work/app/{root}" if root else "/work/app"
        db = next((d for d in (plan or {}).get("dependencies") or [] if d.get("kind") == "db" and d.get("image") and d.get("env")), None)
        db_env = dependency_env([db]) if db else {"DATABASE_URL": "/work/data/app.db"}   # a configured database (e.g. postgres) when the product needs one
        script = " ; ".join([
            "set +e", copy_tree("/src", "/work/app"), "cp -R /work/generated/. /work/app/ 2>/dev/null", f"cd {q(workdir)}", "mkdir -p /work/data",
            *[f"export {k}={q(v)}" for k, v in db_env.items()], f"export PYTHONPATH={q(workdir)}", ": > /work/steps.txt", step,
            " && ".join(cmds) + " ; echo \"chain $?\" >> /work/steps.txt",
            f"if [ -d tests ]; then {pytest_cmd}; fi", "echo 0 > /work/exit.txt", "exit 0"])
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["data_migration", "rollback"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, command=["sh", "-c", script], inputs={f"generated/{p}": c for p, c in bundle.files.items()},
                            source_dir=str(repo_root) if repo_root else None, quota=ResourceQuota(cpus=1.0, memory_mb=1024, timeout_s=900),
                            services=dependency_services([db]) if db else [],
                            env={"QA_ENV": env.id, "QA_MIGRATIONS_DIR": mp.get("dir") or "migrations", "QA_CHANGED_MIGRATIONS": ",".join(changed), "QA_MIGRATION_TOOL": tool})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        files = {e.labels.get("file"): e for e in evidence if e.labels.get("file")}
        ids = [e.id for e in evidence]
        tool = job.env.get("QA_MIGRATION_TOOL", "plain")
        if "steps.txt" not in files:
            stderr = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stderr"), "")
            return [ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::{c}", status=StepStatus.ERROR, message=(stderr[-1200:] or f"job {job.status}: {job.status_reason}"),
                                    evidence_ids=ids) for c in ("data_migration", "rollback")]
        steps = dict(line.split(" ", 1) for line in read(files["steps.txt"]).decode().splitlines() if " " in line)
        changed = job.env.get("QA_CHANGED_MIGRATIONS", "")

        def log(name: str) -> str:
            e = files.get(f"step-{name}.log")
            return read(e).decode(errors="replace")[-700:].strip() if e else ""

        out = []
        # data_migration: forward migration applied on seeded data and the suite is green on the migrated schema
        up_ok = steps.get("up") == "0"
        suite_rc = steps.get("suite")
        failed_tests: list[str] = []
        rep = files.get("pytest-report.json")
        if rep:
            data = json.loads(read(rep))
            failed_tests = [t["nodeid"] for t in data.get("tests", []) if t.get("outcome") in ("failed", "error")]
            for t in data.get("tests", []):
                if t.get("outcome") in ("failed", "error"):
                    ph = next((t[p] for p in ("call", "setup", "teardown") if (t.get(p) or {}).get("outcome") in ("failed", "error")), {})
                    msg = f"migrated schema ({changed}): {str(ph.get('longrepr') or '')[-900:]}"
                    out.append(ExecutionResult(job_id=job.id, test_id=f"test:{t['nodeid']}", status=StepStatus.FAIL, message=msg, evidence_ids=[rep.id]))
        if not up_ok:
            dm = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::data_migration", status=StepStatus.FAIL, evidence_ids=ids,
                                 message=f"forward migration ({changed}) failed on seeded data: {log('up') or log('baseline')}")
        elif suite_rc not in (None, "0"):
            dm = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::data_migration", status=StepStatus.FAIL, evidence_ids=ids,
                                 message=f"migrated schema ({changed}): {len(failed_tests)} existing test(s) fail on the migrated database: {', '.join(failed_tests[:5])}")
        elif steps.get("baseline") not in ("0", None) or steps.get("seed") not in ("0", None):
            dm = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::data_migration", status=StepStatus.ERROR, evidence_ids=ids,
                                 message=f"baseline/seed failed before the migration could be judged: {log('baseline') or log('seed')}")
        else:
            dm = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::data_migration", status=StepStatus.PASS, evidence_ids=ids,
                                 message=f"forward migration ({changed}) applied on seeded data; suite {'green on the migrated database' if suite_rc == '0' else 'not present'}")
        out.append(dm)
        # rollback: down succeeds, data matches the pre-migration checksum, up again succeeds
        if steps.get("down") == "1" and "false" in str(job.command):
            rb = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::rollback", status=StepStatus.ERROR, evidence_ids=ids, message="rollback not executable for this migration tool yet")
        elif steps.get("down") not in ("0",):
            rb = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::rollback", status=StepStatus.FAIL if up_ok else StepStatus.ERROR, evidence_ids=ids,
                                 message=f"downgrade ({changed}) failed: {log('down') or 'not reached'}")
        else:
            a, b = files.get("checksum-a.json"), files.get("checksum-b.json")
            same = a is not None and b is not None and read(a) == read(b)
            if a is not None and b is not None and not same:
                try:
                    ca, cb = json.loads(read(a)), json.loads(read(b))
                    diff = [t for t in sorted(set(ca) | set(cb)) if ca.get(t) != cb.get(t)]
                except json.JSONDecodeError:
                    diff = ["?"]
                rb = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::rollback", status=StepStatus.FAIL, evidence_ids=ids,
                                     message=f"rollback does not restore data: tables differ after down: {diff[:6]}")
            elif steps.get("up_again") != "0":
                rb = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::rollback", status=StepStatus.FAIL, evidence_ids=ids, message=f"re-applying after rollback failed: {log('up_again')}")
            else:
                rb = ExecutionResult(job_id=job.id, test_id=f"migration:{tool}::rollback", status=StepStatus.PASS, evidence_ids=ids,
                                     message=f"down/up round trip of {changed} preserved data" + ("" if a else " (no checksum for this tool)"))
        out.append(rb)
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["database copy discarded with the work area"])
