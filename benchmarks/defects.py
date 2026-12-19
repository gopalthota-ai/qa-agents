"""Defect-detection benchmark: from a PRD to tests that catch real defects, end to end.

For each example product with PRDs (`examples/<product>/prds/*.md`), in a fresh workspace: onboard the code, analyse each PRD
(review, strategy, designed and derived cases), generate and run the tests in the sandbox, then mutation-test the code behind the
requirements. Reported per PRD: requirements and their executed coverage, generated tests executed and passing, and the mutation score
(the share of small deliberate defects that a test caught), with the defects that went unnoticed. Needs Docker.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _git_copy(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__", "dist", "prds"))
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "benchmark"]):
        subprocess.run(["git", "-C", str(dst), "-c", "user.email=bench@example.com", "-c", "user.name=bench", *args], check=True, capture_output=True)


def run(work: Path, products: list[str] | None = None, progress=print) -> dict[str, Any]:
    from intelligence.service import IntelligenceService
    from qa_core.orchestration import AutomationOptions, run_automation, run_feature_workflow
    rows = []
    for prod_dir in sorted((ROOT / "examples").iterdir()):
        prds = sorted((prod_dir / "prds").glob("*.md")) if (prod_dir / "prds").is_dir() else []
        if not prds or (products and prod_dir.name not in products):
            continue
        ws = work / prod_dir.name
        if ws.exists():
            shutil.rmtree(ws)
        _git_copy(prod_dir, ws / "repo")
        svc = IntelligenceService(ws / "workspace")
        svc.onboard(ws / "repo", product_id=prod_dir.name)
        for prd in prds:
            progress(f"{prod_dir.name}: {prd.stem}")
            pkg = run_feature_workflow(svc, prod_dir.name, prd, profile="quick", gateway=None, title=prd.stem)
            rep = run_automation(svc, pkg, AutomationOptions(environment_id="local-dev", profile="quick", mode="full", plugins=["pytest"],
                                                           enable=["mutation"], repair=False), gateway=None, progress=lambda m: None)
            cov = {c.requirement_id: c.status for c in rep.requirement_coverage}
            mut = rep.mutation or {}
            gen = [r for r in rep.results if "qa_generated" in r.test_id]
            rows.append({
                "product": prod_dir.name, "prd": prd.stem, "requirements": len(pkg.requirements),
                "completeness_items": len(pkg.completeness.items) if pkg.completeness else 0,
                "designed_cases": len(pkg.test_cases), "generated_executed": sum(r.status.value in ("PASS", "FAIL") for r in gen),
                "generated_passed": sum(r.status.value == "PASS" for r in gen), "coverage": cov,
                "verified_requirements": sum(s == "PASSED" for s in cov.values()),
                "mutants": mut.get("ran", 0), "killed": mut.get("killed", 0), "mutation_score": mut.get("score"),
                "missed_defects": [d for b in (mut.get("by_requirement") or {}).values() for d in b.get("survived", [])][:10],
                "release": rep.release.decision if rep.release else None, "note": mut.get("note", ""),
            })
    ran = [r for r in rows if r["mutants"]]
    total_m, total_k = sum(r["mutants"] for r in ran), sum(r["killed"] for r in ran)
    return {"rows": rows, "mutants": total_m, "killed": total_k, "mutation_score": round(total_k / total_m, 3) if total_m else None}


def render(agg: dict[str, Any]) -> str:
    out = ["# Defect-detection benchmark", "",
           (f"Overall: {agg['killed']} of {agg['mutants']} deliberate defects caught by the tests generated from the PRDs "
            f"(mutation score {agg['mutation_score']})."), "",
           "| product | PRD | requirements | gaps found | cases | generated tests run / passed | requirements verified | defects caught | release |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in agg["rows"]:
        out.append(f"| {r['product']} | {r['prd']} | {r['requirements']} | {r['completeness_items']} | {r['designed_cases']} | "
                   f"{r['generated_executed']} / {r['generated_passed']} | {r['verified_requirements']} of {r['requirements']} | "
                   f"{r['killed']} of {r['mutants']}{' (' + str(r['mutation_score']) + ')' if r['mutation_score'] is not None else ''} | {r['release']} |")
    missed = [(r["prd"], d) for r in agg["rows"] for d in r["missed_defects"]]
    if missed:
        out += ["", "## Defects the generated tests missed", "", *[f"- {prd}: `{d}`" for prd, d in missed]]
    out += ["", "## Requirement coverage after the run", ""]
    for r in agg["rows"]:
        out.append(f"- {r['prd']}: " + ", ".join(f"{rid} {s}" for rid, s in r["coverage"].items()))
    return "\n".join(out) + "\n"


def save(agg: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "dev-defects.json").write_text(json.dumps(agg, indent=1, default=str))
    p = out_dir / "dev-defects.md"
    p.write_text(render(agg))
    return p
