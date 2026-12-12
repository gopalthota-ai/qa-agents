"""GitHub via the `gh` CLI: PR metadata, diff, and idempotent package comments. No tokens are handled here."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

MARKER = "<!-- qa-agents:quality-package -->"


@dataclass
class PullRequest:
    number: int
    title: str
    body: str
    base_ref: str
    head_ref: str
    head_sha: str
    base_sha: str
    url: str


def _gh(root: Path, *args: str) -> str:
    return subprocess.run(["gh", *args], cwd=root, capture_output=True, text=True, check=True, timeout=120).stdout


def pull_request(root: Path, number: int) -> PullRequest:
    raw = json.loads(_gh(root, "pr", "view", str(number), "--json", "number,title,body,baseRefName,headRefName,headRefOid,url"))
    base_sha = subprocess.run(["git", "-C", str(root), "merge-base", f"origin/{raw['baseRefName']}", raw["headRefOid"]], capture_output=True, text=True,
                              timeout=60, check=False).stdout.strip() or f"origin/{raw['baseRefName']}"
    return PullRequest(number=raw["number"], title=raw["title"], body=raw.get("body") or "", base_ref=raw["baseRefName"], head_ref=raw["headRefName"],
                       head_sha=raw["headRefOid"], base_sha=base_sha, url=raw["url"])


def checkout_pr(root: Path, number: int) -> None:
    _gh(root, "pr", "checkout", str(number))


def publish_comment(root: Path, number: int, body: str, dry_run: bool = False) -> str:
    """Create or update the single qa-agents comment on the PR. Returns the comment URL or the body in dry-run."""
    body = f"{MARKER}\n{body}"
    if dry_run:
        return body
    repo = json.loads(_gh(root, "repo", "view", "--json", "nameWithOwner"))["nameWithOwner"]
    comments = json.loads(_gh(root, "api", f"repos/{repo}/issues/{number}/comments", "--paginate"))
    existing = next((c for c in comments if MARKER in (c.get("body") or "")), None)
    tmp = Path(root) / ".qa" / "pr-comment.md"
    tmp.parent.mkdir(exist_ok=True)
    tmp.write_text(body)
    try:
        if existing:
            out = _gh(root, "api", "-X", "PATCH", f"repos/{repo}/issues/comments/{existing['id']}", "-F", f"body=@{tmp}")
        else:
            out = _gh(root, "api", "-X", "POST", f"repos/{repo}/issues/{number}/comments", "-F", f"body=@{tmp}")
    finally:
        tmp.unlink(missing_ok=True)
    return json.loads(out).get("html_url", "")
