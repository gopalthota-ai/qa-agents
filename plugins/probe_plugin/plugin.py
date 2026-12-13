"""Production verification, benign and read-only (plan §7, §14 Phase 5): synthetic GET/HEAD probes against a deployed environment's
`base_url`, through the kernel's allowlisting egress proxy, plus an identity check (the build the environment reports is the build under
assessment). Anything but GET/HEAD is refused at build time, in the probe script, and the environment's safety class keeps disruptive
jobs out of production regardless. Probes come from the product config (`production.probes`) or, by default, the unauthenticated GET
endpoints without path parameters in the graph."""
from __future__ import annotations

import json
import urllib.parse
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
from qa_core.schemas import (
    Environment,
    Evidence,
    ExecutionJob,
    ExecutionResult,
    ResourceQuota,
    SafetyClass,
    StepStatus,
)

PROBE_IMAGE = "python:3.12-slim"
READ_ONLY = ("GET", "HEAD")

PROBE_SCRIPT = r'''
import json, os, sys, time, urllib.error, urllib.request
cfg = json.load(open(sys.argv[1])); base = os.environ["QA_TARGET_URL"].rstrip("/"); out = []
for p in cfg["probes"]:
    if p.get("method", "GET").upper() not in ("GET", "HEAD"):
        out.append({**p, "status": "REFUSED", "detail": "only GET/HEAD probes are allowed"}); continue
    req = urllib.request.Request(base + p["path"], method=p.get("method", "GET").upper(), headers={"User-Agent": "qa-agents-probe/1", "Accept": "*/*"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=p.get("timeout_s", 10)) as r:
            code, body = r.status, r.read(65536).decode(errors="replace")
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read(4096).decode(errors="replace")
    except Exception as e:
        out.append({**p, "status": "ERROR", "detail": f"{type(e).__name__}: {e}"[:300], "ms": int((time.time() - t0) * 1000)}); continue
    out.append({**p, "code": code, "ms": int((time.time() - t0) * 1000), "body_head": body[:400]})
json.dump(out, open("/work/probes.json", "w"), indent=1)
'''


def judge(row: dict[str, Any]) -> tuple[str, str]:
    if row.get("status") in ("REFUSED", "ERROR"):
        return ("FAIL" if row["status"] == "REFUSED" else "ERROR"), row.get("detail", "")
    want = int(row.get("expect_status", 200))
    problems = []
    if row.get("code") != want:
        problems.append(f"status {row.get('code')} != {want}")
    if row.get("expect_text") and row["expect_text"] not in (row.get("body_head") or ""):
        problems.append(f"body lacks {row['expect_text']!r}")
    if row.get("max_ms") and row.get("ms", 0) > int(row["max_ms"]):
        problems.append(f"{row['ms']}ms > {row['max_ms']}ms")
    if row.get("identity"):
        # environment identity (plan §7): the deployment must report the build under assessment
        try:
            got = json.loads(row.get("body_head") or "{}").get(row.get("field", "build"))
        except ValueError:
            got = None
        want = str(row.get("expected_build") or "")
        if not want:
            problems.append("no expected build to compare against")
        elif not got or not (want.startswith(str(got)) and len(str(got)) >= 7 or str(got).startswith(want)):
            problems.append(f"environment reports build {got!r}, assessment is for {want[:12]!r}")
    return ("FAIL", "; ".join(problems)) if problems else ("PASS", f"{row.get('code')} in {row.get('ms')}ms")


def parse_probes(raw: bytes) -> list[tuple[str, str, str]]:
    rows = json.loads(raw or b"[]")
    return [(f"probe:{r.get('method', 'GET')} {r['path']}", *judge(r)) for r in rows]


class ProbePlugin:
    meta = PluginMeta(id="probe", version="0.1.0", api_version="0.1", capabilities=["production_verification", "synthetic_monitoring", "smoke"], domains=["I"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN), first_party=True, image=PROBE_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 0.5, "memory_mb": 256, "timeout_s": 180}

    def discover(self, repo: Path) -> Detection:
        return Detection(present=True)

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        prod = plan.get("production_config") or {}
        probes = [dict(p) for p in prod.get("probes") or []]
        if not probes:
            probes = [{"method": "GET", "path": e["path"], "expect_status": 200} for e in plan.get("endpoints", [])
                      if e["method"] == "GET" and not e.get("authenticated") and not e.get("path_params")]
        ident = prod.get("identity")
        if ident and ident.get("path"):
            probes.append({"method": "GET", "path": ident["path"], "expect_status": 200, "identity": True, "field": ident.get("field", "build")})
        bad = [p for p in probes if str(p.get("method", "GET")).upper() not in READ_ONLY]
        if bad:
            raise ValueError(f"production probes must be read-only (GET/HEAD); refused: {[p.get('method', '') + ' ' + p.get('path', '') for p in bad]}")
        if not probes:
            return Bundle(mode=mode, notes=["no read-only probe targets (configure production.probes)"])
        tests = {f"probe:{p.get('method', 'GET')} {p['path']}": {"case_id": None, "capability_id": "production_verification", "node_ids": [f"endpoint:GET {p['path']}"],
                                                                 "policy": True} for p in probes}
        return Bundle(mode=mode, tests=tests, files={"qa_generated/probes.json": json.dumps({"probes": probes}, indent=1), "qa_generated/qa_probe.py": PROBE_SCRIPT},
                      notes=[f"{len(probes)} read-only probe(s)"])

    def validate(self, bundle: Bundle) -> ValidationResult:
        cfg = json.loads(bundle.files.get("qa_generated/probes.json", '{"probes": []}'))
        bad = [p for p in cfg["probes"] if str(p.get("method", "GET")).upper() not in READ_ONLY]
        return ValidationResult(not bad, [f"non read-only probe: {p}" for p in bad])

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        if not env.base_url:
            return ValidationResult(False, [f"environment {env.id} has no base_url"])
        return ValidationResult(True, [f"GET/HEAD only, egress limited to {urllib.parse.urlsplit(env.base_url).hostname}"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        self.image = PROBE_IMAGE
        return ValidationResult(docker_available(), [] if docker_available() else ["docker unavailable"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, plan: dict[str, Any] | None = None, **_: Any) -> ExecutionJob:
        v = self.validate(bundle)
        if not v.ok:
            raise ValueError("; ".join(v.messages))
        if not env.base_url:
            raise ValueError(f"environment {env.id} has no base_url to probe")
        host = urllib.parse.urlsplit(env.base_url).hostname or ""
        cfg = json.loads(bundle.files["qa_generated/probes.json"])
        for p in cfg["probes"]:
            if p.get("identity"):
                p["expected_build"] = str((plan or {}).get("head_sha") or "")
        files = {**bundle.files, "qa_generated/probes.json": json.dumps(cfg, indent=1)}
        job = ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["production_verification", "synthetic_monitoring"],
                           safety_class=SafetyClass.BENIGN, environment_id=env.id, image=self.image or PROBE_IMAGE,
                           inputs={f"generated/{p}": c for p, c in files.items()},
                           command=["python3", "/work/generated/qa_generated/qa_probe.py", "/work/generated/qa_generated/probes.json"],
                           quota=ResourceQuota(cpus=0.5, memory_mb=256, timeout_s=180, egress_hosts=[host]), env={"QA_TARGET_URL": env.base_url, "QA_ENV": env.id})
        return job

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        rep = next((e for e in evidence if e.labels.get("file") == "probes.json"), None)
        if rep is None:
            err = next((read(e).decode(errors="replace")[-800:] for e in evidence if e.labels.get("stream") == "stderr"), job.status_reason or "")
            return [ExecutionResult(job_id=job.id, test_id="probe:session", status=StepStatus.ERROR, message=f"no probe report: {err}", evidence_ids=[e.id for e in evidence])]
        return [ExecutionResult(job_id=job.id, test_id=tid, status=StepStatus(st), message=msg, evidence_ids=[rep.id]) for tid, st, msg in parse_probes(read(rep))]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign"])
