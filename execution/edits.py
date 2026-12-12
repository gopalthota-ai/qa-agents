"""TestEdit store: proposals live in the workspace; the repository is written only on apply() after approval."""
from __future__ import annotations

import json
from pathlib import Path

from qa_core.schemas import TestEdit, TestEditKind, TestEditStatus, now


class EditStore:
    def __init__(self, workspace: Path):
        self.dir = workspace / "edits"
        self.dir.mkdir(parents=True, exist_ok=True)

    def propose(self, edit: TestEdit) -> TestEdit:
        (self.dir / f"{edit.id}.json").write_text(edit.model_dump_json(indent=2))
        return edit

    def get(self, edit_id: str) -> TestEdit:
        return TestEdit.model_validate_json((self.dir / f"{edit_id}.json").read_text())

    def list(self, status: TestEditStatus | None = None) -> list[TestEdit]:
        out = [TestEdit.model_validate_json(p.read_text()) for p in sorted(self.dir.glob("edit_*.json"))]
        return [e for e in out if status is None or e.status == status]

    def decide(self, edit_id: str, approve: bool, by: str) -> TestEdit:
        e = self.get(edit_id)
        if e.status != TestEditStatus.PROPOSED:
            raise ValueError(f"edit {edit_id} is {e.status}")
        e.status = TestEditStatus.APPROVED if approve else TestEditStatus.REJECTED
        e.decided_by, e.decided_at = by, now()
        self.propose(e)
        return e

    def apply(self, edit_id: str, repo_root: Path) -> TestEdit:
        e = self.get(edit_id)
        if e.status != TestEditStatus.APPROVED:
            raise PermissionError(f"edit {edit_id} is {e.status}; approval required before writing to the repository")
        target = (repo_root / e.path).resolve()
        if repo_root.resolve() not in target.parents:
            raise PermissionError(f"edit path escapes the repository: {e.path}")
        if e.kind in (TestEditKind.ADD, TestEditKind.UPDATE, TestEditKind.REBASELINE):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(e.after or "")
        elif e.kind == TestEditKind.DELETE:
            if target.exists():
                target.unlink()
        elif e.kind == TestEditKind.QUARANTINE:
            # quarantine = the plugin-native skip marker with owner and expiry recorded in the edit, never a silent skip
            target.write_text(e.after or "")
        e.status, e.applied_at = TestEditStatus.APPLIED, now()
        self.propose(e)
        return e

    def summary(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for e in self.list():
            c[e.status.value] = c.get(e.status.value, 0) + 1
        return c


def edits_to_markdown(edits: list[TestEdit]) -> str:
    L = ["| id | kind | path | status | by | checks |", "|---|---|---|---|---|---|"]
    for e in edits:
        L.append(f"| {e.id} | {e.kind.value} | `{e.path}` | {e.status.value} | {e.generated_by} | {'; '.join(e.checks) or 'clean'} |")
    return "\n".join(L)


def dumps(edits: list[TestEdit]) -> str:
    return json.dumps([json.loads(e.model_dump_json()) for e in edits], indent=2)
