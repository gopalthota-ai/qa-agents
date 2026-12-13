"""Issue trackers for defects. Filing happens only for APPROVED defects and only through these adapters; bodies are the redacted defect
rendering. `file` (Markdown into a folder) works offline and is the default; GitHub uses the `gh` CLI of the product repository; Jira uses
its REST API with credentials from the environment (JIRA_URL, JIRA_USER, JIRA_TOKEN), never from configuration files."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from execution.defects import render_defect
from qa_core.schemas import Defect
from qa_core.security.redact import redact


class Tracker(Protocol):
    name: str

    def file(self, d: Defect) -> str: ...


class FileTracker:
    name = "file"

    def __init__(self, folder: Path):
        self.folder = folder

    def file(self, d: Defect) -> str:
        self.folder.mkdir(parents=True, exist_ok=True)
        p = self.folder / f"{d.id}.md"
        p.write_text(redact(render_defect(d)))
        return str(p)


class GitHubIssues:
    name = "github"

    def __init__(self, repo_root: Path, labels: list[str] | None = None):
        self.repo_root, self.labels = repo_root, labels or ["qa-agents"]

    def file(self, d: Defect) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(redact(render_defect(d)))
            body = f.name
        try:
            args = ["gh", "issue", "create", "--title", d.title, "--body-file", body]
            for lab in self.labels:
                args += ["--label", lab]
            r = subprocess.run(args, cwd=self.repo_root, capture_output=True, text=True, check=False, timeout=120)
            if r.returncode != 0:
                raise RuntimeError(f"gh issue create failed: {r.stderr.strip()[:400]}")
            return r.stdout.strip().splitlines()[-1]
        finally:
            os.unlink(body)


class JiraTracker:
    name = "jira"

    def __init__(self, project: str, issue_type: str = "Bug", url: str | None = None):
        self.project, self.issue_type = project, issue_type
        self.url = (url or os.environ.get("JIRA_URL", "")).rstrip("/")
        self.user, self.token = os.environ.get("JIRA_USER", ""), os.environ.get("JIRA_TOKEN", "")
        if not (self.url and self.user and self.token):
            raise RuntimeError("Jira needs JIRA_URL, JIRA_USER and JIRA_TOKEN in the environment")

    def file(self, d: Defect) -> str:
        payload = {"fields": {"project": {"key": self.project}, "summary": d.title[:250], "issuetype": {"name": self.issue_type},
                              "description": redact(render_defect(d))[:30000], "labels": ["qa-agents", d.severity]}}
        auth = base64.b64encode(f"{self.user}:{self.token}".encode()).decode()
        req = urllib.request.Request(f"{self.url}/rest/api/2/issue", data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Basic {auth}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            key = json.loads(r.read())["key"]
        return f"{self.url}/browse/{key}"


def tracker_from_config(cfg: dict[str, Any] | None, workspace: Path, repo_root: Path | None = None) -> Tracker:
    cfg = cfg or {}
    kind = cfg.get("kind", "file")
    if kind == "github":
        if repo_root is None:
            raise RuntimeError("github tracker needs the product repository")
        return GitHubIssues(repo_root, cfg.get("labels"))
    if kind == "jira":
        return JiraTracker(cfg["project"], cfg.get("issue_type", "Bug"), cfg.get("url"))
    return FileTracker(Path(cfg.get("folder") or workspace / "defects"))
