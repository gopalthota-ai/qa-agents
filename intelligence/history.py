"""Git history signals: churn per file and co-change pairs (plan §3: dynamic-dependency fallback)."""
from __future__ import annotations

import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path


@dataclass
class History:
    churn: dict[str, int] = field(default_factory=dict)
    authors: dict[str, int] = field(default_factory=dict)
    last_changed: dict[str, int] = field(default_factory=dict)
    co_changes: Counter = field(default_factory=Counter)   # (a, b) sorted -> count
    commits: int = 0
    available: bool = False


def git_sha(root: Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
                              timeout=20).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def git_branch(root: Path) -> str | None:
    try:
        b = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True,
                           check=True, timeout=20).stdout.strip()
        return b or None
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def git_prefix(root: Path) -> str:
    """Path of `root` relative to the git toplevel ('' when root is the toplevel)."""
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "--show-prefix"], capture_output=True, text=True,
                              check=True, timeout=20).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return ""


def collect(root: Path, since_days: int = 180, max_commits: int = 3000, max_files_per_commit: int = 30) -> History:
    h = History()
    try:
        out = subprocess.run(["git", "-C", str(root), "log", f"--since={since_days}.days", f"-n{max_commits}",
                              "--name-only", "--pretty=format:%x01%H%x02%an%x02%ct", "--", "."],
                             capture_output=True, text=True, check=True, timeout=120).stdout
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return h
    prefix = git_prefix(root)
    h.available = True
    authors: dict[str, set[str]] = defaultdict(set)
    for block in out.split("\x01"):
        if not block.strip():
            continue
        header, _, files_blob = block.partition("\n")
        _sha, author, ts = (header.split("\x02") + ["", "0"])[:3]
        files = [f[len(prefix):] if prefix and f.startswith(prefix) else f for f in files_blob.split("\n") if f.strip()]
        files = [f for f in files if not (prefix and not f) ]
        h.commits += 1
        for f in files:
            h.churn[f] = h.churn.get(f, 0) + 1
            authors[f].add(author)
            h.last_changed[f] = max(h.last_changed.get(f, 0), int(ts or 0))
        if 1 < len(files) <= max_files_per_commit:
            for a, b in combinations(sorted(set(files)), 2):
                h.co_changes[(a, b)] += 1
    h.authors = {f: len(s) for f, s in authors.items()}
    return h


def git_dirty(root: Path) -> bool:
    """True when the working tree has uncommitted changes (a snapshot of it must not stand in for its commit)."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, capture_output=True, text=True, check=True).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    return bool(out.strip())
