"""`qa ci run` on a fixture repository: analysis, summary file, release-gate exit code; the composite action is well-formed."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import yaml
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]


def test_ci_run_writes_summary_and_gates(tmp_path, monkeypatch):
    repo = tmp_path / "shop"
    shutil.copytree(ROOT / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache", "uv.lock"))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "README.md").write_text("docs\n")
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-qam", "b"], check=True, capture_output=True)
    import apps.cli.main as cli

    monkeypatch.setattr(cli, "WORKSPACE", tmp_path / "ws")
    summary = tmp_path / "summary.md"
    r = CliRunner().invoke(cli.app, ["ci", "run", "--product", "shop", "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD", "--summary", str(summary)])
    assert r.exit_code == 0, r.output
    assert "qa-agents: HEAD~1..HEAD" in summary.read_text()
    r = CliRunner().invoke(cli.app, ["ci", "run", "--product", "shop", "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD", "--release-gate",
                                     "--summary", str(summary)])
    assert r.exit_code == 3 and "Release gate: **HOLD**" in summary.read_text()


def test_action_definition():
    a = yaml.safe_load((ROOT / ".github" / "actions" / "qa-agents" / "action.yml").read_text())
    assert a["runs"]["using"] == "composite" and {"publish-comment", "automate", "release-gate"} <= set(a["inputs"])
    assert any("qa ci run" in (s.get("run") or "") for s in a["runs"]["steps"])
