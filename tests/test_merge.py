"""Tests for shared `team merge` CLI and cross-worktree overlap / safety guards."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.merge import merge_run
from herdr_team.config import TeamConfig
from herdr_team.identity import IdentityContext
from tests._git_fixtures import copy_git_template


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    copy_git_template(
        repo,
        files={
            "app.py": "print('v1')\n",
            "shared.py": "line1 = 1\nline2 = 2\n",
        },
    )
    return repo


def _create_wt(repo: Path, wt_path: Path, branch: str, base_commit: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt_path), base_commit)


class _FakeHub:
    def __init__(self, runs: list[dict[str, Any]], handoffs: list[dict[str, Any]] | None = None) -> None:
        self.runs = {str(r["id"]): dict(r) for r in runs}
        self.handoffs = list(handoffs or [])
        self.updated: list[tuple[str, dict[str, Any]]] = []
        self.posted_messages: list[dict[str, Any]] = []
        self.posted_handoffs: list[dict[str, Any]] = []

    def get_run(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            from herdr_team.hub_client import HubError

            raise HubError(404, f"not found: {run_id}")
        return dict(self.runs[run_id])

    def list_runs(
        self, *, bead_id: str | None = None, status: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        out = list(self.runs.values())
        if bead_id is not None:
            out = [r for r in out if r.get("bead_id") == bead_id]
        if status is not None:
            out = [r for r in out if r.get("status") == status]
        return [dict(r) for r in out[:limit]]

    def update_run(self, run_id: str, **patch: Any) -> dict[str, Any]:
        self.updated.append((run_id, dict(patch)))
        self.runs[run_id].update(patch)
        return dict(self.runs[run_id])

    def list_handoffs(
        self, *, bead_id: str | None = None, run_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        out = list(self.handoffs)
        if bead_id is not None:
            out = [h for h in out if h.get("bead_id") == bead_id]
        if run_id is not None:
            out = [h for h in out if h.get("run_id") == run_id]
        return out[:limit]

    def post_handoff(self, **payload: Any) -> dict[str, Any]:
        rec = {"id": f"ho-{len(self.posted_handoffs) + 1}", **payload}
        self.posted_handoffs.append(rec)
        self.handoffs.append(rec)
        return rec

    def post_message(self, **payload: Any) -> dict[str, Any]:
        self.posted_messages.append(dict(payload))
        return {"id": f"m-{len(self.posted_messages)}", **payload}

    def close(self) -> None:
        pass


class _FakeBd:
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        self.issues = {str(b["id"]): dict(b) for b in issues}
        self.closed: list[tuple[str, str | None]] = []
        self.comments: list[tuple[str, str]] = []
        self.added_labels: list[tuple[str, str]] = []
        self.removed_labels: list[tuple[str, str]] = []

    def get_issue(self, bead_id: str, include_comments: bool = False) -> dict[str, Any]:
        del include_comments
        return dict(self.issues[bead_id])

    def list_issues(self, *, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        out = list(self.issues.values())
        if status is not None:
            out = [b for b in out if b.get("status") == status]
        return [dict(b) for b in out[:limit]]

    def close_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        self.closed.append((bead_id, reason))
        self.issues[bead_id]["status"] = "closed"
        return dict(self.issues[bead_id])

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        self.comments.append((bead_id, text))
        return {"ok": True}

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        self.added_labels.append((bead_id, label))
        lbls = list(self.issues[bead_id].get("labels") or [])
        if label not in lbls:
            lbls.append(label)
        self.issues[bead_id]["labels"] = lbls
        return dict(self.issues[bead_id])

    def update_issue(
        self, bead_id: str, *, actor: str | None = None, remove_labels: list[str] | None = None
    ) -> dict[str, Any]:
        del actor
        lbls = list(self.issues[bead_id].get("labels") or [])
        for r in remove_labels or ():
            self.removed_labels.append((bead_id, r))
            if r in lbls:
                lbls.remove(r)
        self.issues[bead_id]["labels"] = lbls
        return dict(self.issues[bead_id])

    def close(self) -> None:
        pass


def _local_identity() -> IdentityContext:
    return IdentityContext.from_discovery(
        {"core": {"id": "local-test-1", "name": "local-box"}},
        {"machines": []},
    )


def test_merge_dry_run_and_execute_with_overlaps(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-1"
    _create_wt(repo, wt1, "bead/b-1--111111", base_commit)
    (wt1 / "shared.py").write_text("line1 = 10\nline2 = 2\n", encoding="utf-8")
    (wt1 / "feature1.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "feat 1")

    wt2 = tmp_path / "wt-2"
    _create_wt(repo, wt2, "bead/b-2--222222", base_commit)
    # Dirty edit in sibling worktree overlapping shared.py
    (wt2 / "shared.py").write_text("line1 = 1\nline2 = 20\n", encoding="utf-8")

    wt_closed = tmp_path / "wt-closed"
    _create_wt(repo, wt_closed, "bead/b-closed--333333", base_commit)
    (wt_closed / "feature1.py").write_text("stale = True\n", encoding="utf-8")
    _git(wt_closed, "add", "-A")
    _git(wt_closed, "commit", "-m", "closed work")

    hub = _FakeHub(
        [
            {
                "id": "r-1",
                "bead_id": "b-1",
                "agent": "coder",
                "machine": "core:local-test-1",
                "status": "completed",
                "repo": str(repo),
                "worktree": str(wt1),
                "branch": "bead/b-1--111111",
                "base_commit": base_commit,
                "base_branch": "main",
                "worktree_kept": True,
                "is_temp": True,
            },
            {
                "id": "r-2",
                "bead_id": "b-2",
                "agent": "reviewer",
                "machine": "core:local-test-1",
                "status": "running",
                "repo": str(repo),
                "worktree": str(wt2),
                "branch": "bead/b-2--222222",
                "base_commit": base_commit,
                "base_branch": "main",
                "worktree_kept": True,
                "is_temp": True,
            },
            {
                "id": "r-closed",
                "bead_id": "b-closed",
                "agent": "old-coder",
                "machine": "core:local-test-1",
                "status": "completed",
                "repo": str(repo),
                "worktree": str(wt_closed),
                "branch": "bead/b-closed--333333",
                "base_commit": base_commit,
                "base_branch": "main",
                "worktree_kept": True,
                "is_temp": True,
            },
        ]
    )
    bd = _FakeBd(
        [
            {"id": "b-1", "status": "in_progress", "labels": ["stage:review"]},
            {"id": "b-2", "status": "in_progress", "labels": []},
            {"id": "b-closed", "status": "closed", "labels": []},
        ]
    )

    preview = merge_run(
        target_id="b-1",
        hub_client=hub,
        bd_client=bd,
        dry_run=True,
        identity_ctx=_local_identity(),
    )
    assert preview["dry_run"] is True
    assert preview["can_merge"] is True
    assert preview["branch"] == "bead/b-1--111111"
    assert preview["into_branch"] == "main"
    assert preview["commit_count"] == 1
    assert preview["already_merged"] is False
    assert preview["files_changed"] == ["feature1.py", "shared.py"]
    # Overlaps b-2 (dirty shared.py), excludes closed bead b-closed!
    assert len(preview["overlaps"]) == 1
    assert preview["overlaps"][0]["file"] == "shared.py"
    assert preview["overlaps"][0]["bead_id"] == "b-2"
    assert preview["overlaps"][0]["dirty"] is True
    assert "b-2" in preview["integration_suggestion"]

    merged = merge_run(
        target_id="b-1",
        hub_client=hub,
        bd_client=bd,
        dry_run=False,
        identity_ctx=_local_identity(),
    )
    assert merged["ok"] is True
    assert merged["merged"] is True
    assert merged["already_merged"] is False
    assert (repo / "feature1.py").read_text(encoding="utf-8") == "x = 1\n"

    # Re-running dry-run after merge reports already_merged
    preview2 = merge_run(
        target_id="r-1",
        hub_client=hub,
        bd_client=bd,
        dry_run=True,
        identity_ctx=_local_identity(),
    )
    assert preview2["already_merged"] is True
    assert preview2["commit_count"] == 0


def test_merge_guards_invalid_branch_dirty_repo_dirty_wt_and_conflicts(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-1"
    _create_wt(repo, wt1, "bead/b-1--111111", base_commit)
    (wt1 / "shared.py").write_text("line1 = 'from-branch'\nline2 = 2\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "branch edit")
    # Uncommitted edit in worktree
    (wt1 / "wip.txt").write_text("uncommitted\n", encoding="utf-8")

    hub = _FakeHub(
        [
            {
                "id": "r-1",
                "bead_id": "b-1",
                "agent": "coder",
                "machine": "core:local-test-1",
                "status": "completed",
                "repo": str(repo),
                "worktree": str(wt1),
                "branch": "bead/b-1--111111",
                "base_commit": base_commit,
                "base_branch": "main",
                "worktree_kept": True,
            },
            {
                "id": "r-bad-branch",
                "bead_id": "b-bad",
                "agent": "coder",
                "machine": "core:local-test-1",
                "status": "completed",
                "repo": str(repo),
                "worktree": str(wt1),
                "branch": "-evil",
                "worktree_kept": True,
            },
            {
                "id": "r-unres",
                "bead_id": "b-unres",
                "agent": "coder",
                "machine": "local",
                "identity_state": "unresolved",
                "repair_reasons": ["legacy_machine"],
                "status": "completed",
                "repo": str(repo),
                "branch": "bead/b-1--111111",
            },
        ]
    )
    bd = _FakeBd([{"id": "b-1", "status": "in_progress", "labels": ["stage:review"]}])

    # 1. Invalid branch & unresolved identity rejected
    with pytest.raises(cli.CliError) as exc_bad:
        merge_run(target_id="r-bad-branch", hub_client=hub, bd_client=bd, identity_ctx=_local_identity())
    assert exc_bad.value.payload["error"] == "invalid_branch"

    with pytest.raises(cli.CliError) as exc_unres:
        merge_run(target_id="r-unres", hub_client=hub, bd_client=bd, identity_ctx=_local_identity())
    assert exc_unres.value.payload["error"] == "identity_unresolved"

    # 2. Dirty worktree blocks merge unless --yes
    with pytest.raises(cli.CliError) as exc_wt:
        merge_run(target_id="b-1", hub_client=hub, bd_client=bd, identity_ctx=_local_identity())
    assert exc_wt.value.payload["error"] == "dirty_worktree"
    assert "wip.txt" in exc_wt.value.payload["dirty_worktree_files"]

    # 3. Dirty main repo blocks merge
    (repo / "app.py").write_text("dirty main\n", encoding="utf-8")
    with pytest.raises(cli.CliError) as exc_repo:
        merge_run(target_id="b-1", hub_client=hub, bd_client=bd, yes=True, identity_ctx=_local_identity())
    assert exc_repo.value.payload["error"] == "dirty_repo"
    _git(repo, "checkout", "--", "app.py")

    # 4. --into mismatch blocks merge
    with pytest.raises(cli.CliError) as exc_into:
        merge_run(
            target_id="b-1", hub_client=hub, bd_client=bd, into="release", yes=True, identity_ctx=_local_identity()
        )
    assert exc_into.value.payload["error"] == "branch_mismatch"

    # 5. Conflicting commit on main detected by dry-run merge-tree and refused cleanly without leaving MERGE_HEAD
    (repo / "shared.py").write_text("line1 = 'from-main'\nline2 = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "conflicting main edit")

    prev_conflict = merge_run(
        target_id="b-1",
        hub_client=hub,
        bd_client=bd,
        dry_run=True,
        yes=True,
        identity_ctx=_local_identity(),
    )
    assert prev_conflict["can_merge"] is False
    assert prev_conflict["has_conflicts"] is True
    assert "shared.py" in prev_conflict["conflict_files"]
    assert any(b["code"] == "merge_conflict" for b in prev_conflict["blockers"])

    with pytest.raises(cli.CliError) as exc_conf:
        merge_run(target_id="b-1", hub_client=hub, bd_client=bd, yes=True, identity_ctx=_local_identity())
    assert exc_conf.value.payload["error"] == "merge_conflict"
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_merge_close_enforces_verification_gate_and_cli_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-1"
    _create_wt(repo, wt1, "bead/b-gate--111111", base_commit)
    (wt1 / "ok.py").write_text("ok = True\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "ok work")

    hub = _FakeHub(
        [
            {
                "id": "r-gate",
                "bead_id": "b-gate",
                "agent": "coder",
                "machine": "core:local-test-1",
                "status": "completed",
                "repo": str(repo),
                "worktree": str(wt1),
                "branch": "bead/b-gate--111111",
                "base_commit": base_commit,
                "base_branch": "main",
                "worktree_kept": False,
                "is_temp": True,
            }
        ]
    )
    bd = _FakeBd([{"id": "b-gate", "status": "in_progress", "labels": ["stage:review"]}])

    monkeypatch.setattr("herdr_team.commands.merge.discover_identity_context", lambda **_kw: _local_identity())
    monkeypatch.setattr("herdr_team.commands.complete.discover_identity_context", lambda **_kw: _local_identity())

    # Without passing verification, --close merges branch but verification gate keeps bead in review
    rc = cli.main(
        ["merge", "b-gate", "--close", "--json"],
        cfg=TeamConfig(),
        hub_client=hub,  # type: ignore[arg-type]
        bd_client=bd,  # type: ignore[arg-type]
    )
    assert rc == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["merged"] is True
    assert out1["closed"] is False
    assert out1["outcome"] == "review"
    assert out1["verification_gate"]["downgraded"] is True
    assert bd.issues["b-gate"]["status"] == "in_progress"

    # Now add passing handoff verification; re-running merge --close sees already_merged=True and closes bead
    hub.handoffs.append(
        {
            "id": "ho-pass",
            "bead_id": "b-gate",
            "run_id": "r-gate",
            "outcome": "review",
            "verification": {"cmd": "pytest -q", "exit_code": 0},
        }
    )
    rc2 = cli.main(
        ["merge", "b-gate", "--close", "--json"],
        cfg=TeamConfig(),
        hub_client=hub,  # type: ignore[arg-type]
        bd_client=bd,  # type: ignore[arg-type]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["merged"] is True
    assert out2["already_merged"] is True
    assert out2["closed"] is True
    assert out2["outcome"] == "done"
    assert bd.issues["b-gate"]["status"] == "closed"
