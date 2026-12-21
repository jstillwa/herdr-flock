"""Regression tests for detecting unmerged commits on closed beads after merge."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from herdr_team.beads import BeadsError
from herdr_team.commands.complete import complete_bead
from herdr_team.config import TeamConfig
from herdr_team.core.stage_labels import STAGE_REVIEW
from herdr_team.hub.app import create_app
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub_client import HubClient
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import realistic_snapshot

HUB_TOKEN = "test-hub-token-post-merge"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = {**os.environ, **env} if env else None
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=merged_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> str:
    return copy_git_template(repo_dir, files={"app.py": "print('v0')\n"})


def _commit_file(
    repo_dir: Path,
    rel_path: str,
    content: str,
    message: str,
    *,
    author_date: str | None = None,
    committer_date: str | None = None,
) -> str:
    target = repo_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo_dir, "add", "-A")
    env: dict[str, str] = {}
    if author_date:
        env["GIT_AUTHOR_DATE"] = author_date
    if committer_date:
        env["GIT_COMMITTER_DATE"] = committer_date
    elif author_date:
        env["GIT_COMMITTER_DATE"] = author_date
    _git(repo_dir, "commit", "-m", message, env=env or None)
    return _git(repo_dir, "rev-parse", "HEAD")


class _FakeBd:
    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = issues or {}
        self.reopen_calls: list[tuple[str, str | None]] = []
        self.close_calls: list[tuple[str, str | None]] = []
        self.comment_calls: list[tuple[str, str]] = []
        self.list_issues_calls: int = 0
        self.closed_list_issues_calls: int = 0

    def list_issues(
        self,
        all_issues: bool = True,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        del all_issues
        self.list_issues_calls += 1
        if isinstance(status, str) and status.lower() == "closed":
            self.closed_list_issues_calls += 1
        out = list(self.issues.values())
        if status is not None:
            out = [dict(b) for b in out if str(b.get("status") or "").lower() == status.lower()]
        else:
            out = [dict(b) for b in out]
        return out[:limit]

    def get_issue(
        self,
        bead_id: str,
        include_comments: bool = True,
        include_dependents: bool = False,
    ) -> dict[str, Any]:
        del include_comments, include_dependents
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        return dict(self.issues[bead_id])

    def update_issue(self, bead_id: str, **fields: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        labels = list(issue.get("labels") or [])
        for lbl in fields.get("add_labels") or ():
            if lbl not in labels:
                labels.append(lbl)
        for lbl in fields.get("remove_labels") or ():
            labels = [x for x in labels if x != lbl]
        issue["labels"] = labels
        return dict(issue)

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        return self.update_issue(bead_id, add_labels=[label])

    def remove_label(self, bead_id: str, label: str) -> dict[str, Any]:
        return self.update_issue(bead_id, remove_labels=[label])

    def close_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        self.close_calls.append((bead_id, reason))
        issue = self.issues[bead_id]
        issue["status"] = "closed"
        if reason:
            issue["close_reason"] = reason
        return dict(issue)

    def reopen_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        self.reopen_calls.append((bead_id, reason))
        issue = self.issues[bead_id]
        issue["status"] = "open"
        return dict(issue)

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        self.comment_calls.append((bead_id, text))
        self.issues[bead_id].setdefault("comments", []).append({"author": author, "text": text})
        return {"bead_id": bead_id, "text": text}

    def close(self) -> None:
        return None


class _FakeHc:
    def __init__(self, own_core: str = "core:local-core-1", terminals: list[dict[str, Any]] | None = None) -> None:
        self.own_core = own_core
        self.terminals = list(terminals or [])
        self.sent: list[tuple[str, str]] = []

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> Any:
        del input_text, cwd
        args = argv[1:] if argv and argv[0] == "hc" else list(argv)
        if args[:2] == ["server", "status"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"core": {"id": self.own_core.split(":", 1)[1], "name": "local-box"}}),
                stderr="",
            )
        if args[:2] == ["machine", "ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
        if args[:1] == ["ls"]:
            payload = {"machines": [], "terminals": list(self.terminals)}
            if argv and argv[0] == "hc":
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")
            return payload
        if args[:1] == ["send"]:
            if "--" in args:
                tail = args[args.index("--") + 1 :]
                target = tail[0] if len(tail) > 0 else ""
                message = tail[1] if len(tail) > 1 else ""
            else:
                pos = [a for a in args[1:] if not a.startswith("-")]
                target = pos[0] if len(pos) > 0 else ""
                message = pos[1] if len(pos) > 1 else ""
            self.sent.append((target, message))
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")


class _AsgiHubTransport(HubClient):
    def __init__(self, tc: TestClient, token: str) -> None:
        super().__init__("http://testserver", token)
        self._tc = tc

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        hdrs = {"Authorization": f"Bearer {HUB_TOKEN}", **(headers or {})}
        return self._tc.request(method, path, params=params, json=json_body, headers=hdrs)


def _make_env(
    tmp_path: Path,
    *,
    bd: _FakeBd,
    terminals: list[dict[str, Any]] | None = None,
) -> tuple[TeamConfig, Any, TestClient, _AsgiHubTransport, _FakeHc]:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    hc = _FakeHc(terminals=terminals)
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:local-core-1",
        bd_client=bd,
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        hc_runner=hc,
        start_scheduler=False,
    )
    tc = TestClient(app)
    tc.__enter__()
    hub = _AsgiHubTransport(tc, HUB_TOKEN)
    cfg = TeamConfig(
        hub_url="http://testserver",
        hub_token_file=str(tmp_path / "hub.token"),
        bd_url="http://127.0.0.1:8420",
        bd_token_file=str(tmp_path / "bd.token"),
    )
    return cfg, app, tc, hub, hc


def test_complete_closed_bead_reopens_and_notifies_lead_on_unmerged_commits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base0 = _init_repo(repo)
    wt = tmp_path / "wt-1"
    branch = "bead/bd-1--111111"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base0)
    _commit_file(wt, "feat.py", "X = 1\n", "feat: initial work", author_date="2026-12-03T10:00:00Z")

    # Merge into main (--no-ff) and close bead
    _git(
        repo,
        "merge",
        "--no-ff",
        branch,
        "-m",
        f"Merge {branch}: initial work",
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:05:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:05:00Z"},
    )

    # Worker pushes follow-up commits authored after merge
    fix1 = _commit_file(wt, "feat.py", "X = 2\n", "fix: follow-up 1", author_date="2026-12-03T10:06:00Z")
    fix2 = _commit_file(wt, "feat.py", "X = 3\n", "fix: follow-up 2", author_date="2026-12-03T10:07:00Z")

    bd = _FakeBd(
        {
            "bd-1": {
                "id": "bd-1",
                "title": "Fix permissions",
                "status": "closed",
                "labels": ["project:alpha"],
                "comments": [],
            }
        }
    )
    terminals = [{"address": "t1", "state": "live", "status": "idle", "agent": "claude"}]
    cfg, _app, tc, hub, hc = _make_env(tmp_path, bd=bd, terminals=terminals)
    try:
        run = hub.create_run_intent(
            bead_id="bd-1",
            agent="coder",
            machine="core:local-core-1",
            project="alpha",
            repo=str(repo),
            worktree=str(wt),
            branch=branch,
            base_commit=base0,
            base_branch="main",
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t1",
        )
        hub.update_run(run["id"], status="completed", outcome="done")

        # Calling complete_bead with --outcome done + passing verification must STILL reopen to stage:review!
        res = complete_bead(
            bead_id="bd-1",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            verify_cmd="pytest -q",
            verify_exit_code=0,
            note="pushed follow-up fix",
            cfg=cfg,
            hc_runner=hc,
        )

        assert res["outcome"] == "review"
        assert res["post_merge_unmerged"]["detected"] is True
        assert res["post_merge_unmerged"]["count"] == 2
        assert res["post_merge_unmerged"]["unmerged_commits"] == [fix1, fix2]

        # Auto-reopen to stage:review with expected comment on team complete path
        assert len(bd.reopen_calls) == 1
        assert bd.issues["bd-1"]["status"] == "open"
        assert STAGE_REVIEW in bd.issues["bd-1"]["labels"]
        expected_snippet = f"2 unmerged commits after merge: {fix1[:12]}, {fix2[:12]}"
        assert any(expected_snippet in c[1] for c in bd.comment_calls)
        assert not bd.close_calls

        msgs = hub.list_messages(bead_id="bd-1")
        lead_targets = {"core:local-core-1/t1", "t1"}
        assert all(target in lead_targets for target, _ in hc.sent), hc.sent
        delivered = [(m["to_addr"], m["body"]) for m in msgs] + list(hc.sent)
        assert any(
            target in lead_targets and expected_snippet in txt and "stage:review" in txt for target, txt in delivered
        ), delivered
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_complete_closed_bead_without_unmerged_commits_does_not_reopen(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base0 = _init_repo(repo)
    wt = tmp_path / "wt-clean"
    branch = "bead/bd-2--222222"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base0)
    _commit_file(wt, "clean.py", "C = 1\n", "feat: clean")
    _git(repo, "merge", "--no-ff", branch, "-m", f"Merge {branch}: clean")

    bd = _FakeBd(
        {
            "bd-2": {
                "id": "bd-2",
                "title": "Already merged",
                "status": "closed",
                "labels": ["project:alpha"],
                "comments": [],
            }
        }
    )
    cfg, _app, tc, hub, hc = _make_env(tmp_path, bd=bd)
    try:
        run = hub.create_run_intent(
            bead_id="bd-2",
            agent="coder",
            machine="core:local-core-1",
            project="alpha",
            repo=str(repo),
            worktree=str(wt),
            branch=branch,
            base_commit=base0,
            base_branch="main",
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t1",
        )
        hub.update_run(run["id"], status="completed", outcome="done")

        res = complete_bead(
            bead_id="bd-2",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            verify_cmd="pytest -q",
            verify_exit_code=0,
            cfg=cfg,
            hc_runner=hc,
        )
        assert res["outcome"] == "done"
        assert "post_merge_unmerged" not in res
        assert bd.reopen_calls == []
        assert bd.issues["bd-2"]["status"] == "closed"
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_reconciler_comments_and_notifies_lead_without_auto_reopen(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base0 = _init_repo(repo)
    wt = tmp_path / "wt-rec"
    branch = "bead/bd-rec--111111"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base0)
    _commit_file(wt, "mod.py", "V = 1\n", "feat: initial", author_date="2026-12-03T10:00:00Z")
    _git(
        repo,
        "merge",
        "--no-ff",
        branch,
        "-m",
        f"Merge {branch}: initial",
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:05:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:05:00Z"},
    )

    # Worker pushes follow-up fix to bd-rec after merge & close
    followup = _commit_file(
        wt,
        "mod.py",
        "V = 2\n",
        "fix: post-merge redraw fix",
        author_date="2026-12-03T10:06:00Z",
    )

    bd = _FakeBd(
        {
            "bd-rec": {
                "id": "bd-rec",
                "title": "Redraw bug",
                "status": "closed",
                "labels": ["project:alpha"],
                "comments": [],
            }
        }
    )
    _cfg, app, tc, hub, _hc = _make_env(tmp_path, bd=bd)
    store = app.state.store
    try:
        _, r1 = store.create_run_intent(
            bead_id="bd-rec",
            agent="coder",
            machine="core:local-core-1",
            project="alpha",
            repo=str(repo),
            worktree=str(wt),
            branch=branch,
            base_commit=base0,
            base_branch="main",
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t1",
        )
        store.update_run(r1["id"], {"status": "completed", "outcome": "done"})

        snapshot = realistic_snapshot(
            machines=[{"id": "local-core-1", "name": "local-box", "state": "connected"}],
            terminals=[{"address": "core:local-core-1/t1", "state": "live", "status": "idle", "agent": "claude"}],
        )
        snapshot["observer_machine"] = "core:local-core-1"
        t0 = datetime(2026, 12, 3, 10, 10, 0, tzinfo=UTC)

        res = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=t0,
        )
        assert len(res["post_merge_warnings"]) == 1
        item = res["post_merge_warnings"][0]
        assert item["bead_id"] == "bd-rec"
        assert item["count"] == 1
        assert item["unmerged_commits"] == [followup]

        # Reconciler MUST NOT auto-reopen or add stage:review: it posts bead comment + notifies lead!
        assert bd.reopen_calls == []
        assert bd.issues["bd-rec"]["status"] == "closed"
        assert STAGE_REVIEW not in bd.issues["bd-rec"]["labels"]
        expected_comment = f"1 unmerged commits after merge: {followup[:12]}"
        assert any(c == ("bd-rec", expected_comment) for c in bd.comment_calls)

        msgs = store.list_messages(bead_id="bd-rec")
        assert len(msgs) == 1
        assert msgs[0]["to_addr"] == "core:local-core-1/t1"
        assert msgs[0]["status"] == "queued"
        assert expected_comment in msgs[0]["body"]

        # Subsequent scan after 10 min interval is idempotent (already noted in bead comments)
        res2 = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=t0 + timedelta(minutes=11),
        )
        assert res2["post_merge_warnings"] == []
        assert len(bd.comment_calls) == 1
        assert len(store.list_messages(bead_id="bd-rec")) == 1
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_reconciler_ignores_parked_wip_older_pre_rebase_and_superseded_commits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base0 = _init_repo(repo)

    # 1. Parked wip(...) commit on closed bead (e.g. herdr-996.1) -> MUST BE IGNORED
    wt_wip = tmp_path / "wt-wip"
    br_wip = "bead/bd-wip--111111"
    _git(repo, "worktree", "add", "-b", br_wip, str(wt_wip), base0)
    _commit_file(
        wt_wip,
        "wip.py",
        "W = 1\n",
        "wip(bd-wip): parked by lead before cutover",
        author_date="2026-12-03T10:00:00Z",
    )

    # 2. Pre-rebase commit authored BEFORE Merge commit on main whose patch-id differs after conflict resolution
    #    (e.g. herdr-t7i.29.1 / herdr-t7i.22) -> MUST BE IGNORED
    wt_old = tmp_path / "wt-old"
    br_old = "bead/bd-old--222222"
    _git(repo, "worktree", "add", "-b", br_old, str(wt_old), base0)
    _commit_file(
        wt_old,
        "shared.py",
        "S = 'branch'\n",
        "feat: pre-rebase commit",
        author_date="2026-12-03T10:01:00Z",
    )
    # Main advances on shared.py, then lead lands conflict-resolved rebased commit and creates 'Merge bead/bd-old--222222'
    _commit_file(repo, "shared.py", "S = 'main'\n", "main: advance shared", author_date="2026-12-03T10:02:00Z")
    wt_rebased = tmp_path / "wt-old-rebased"
    _git(repo, "worktree", "add", "-b", "tmp-old-rebased", str(wt_rebased), "main")
    _commit_file(
        wt_rebased,
        "shared.py",
        "S = 'resolved'\n",
        "feat: conflict-resolved rebased commit",
        author_date="2026-12-03T10:03:00Z",
    )
    _git(
        repo,
        "merge",
        "--no-ff",
        "tmp-old-rebased",
        "-m",
        f"Merge {br_old}: conflict-resolved",
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:05:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:05:00Z"},
    )
    _git(repo, "worktree", "remove", "--force", str(wt_rebased))
    _git(repo, "branch", "-D", "tmp-old-rebased")

    # 3. Commit on a closed bead that is already an ancestor of another merged bead branch -> MUST BE IGNORED
    wt_other = tmp_path / "wt-other"
    br_other = "bead/bd-other--333333"
    _git(repo, "worktree", "add", "-b", br_other, str(wt_other), base0)
    shared_sha = _commit_file(
        wt_other,
        "superseded.py",
        "SUP = 1\n",
        "fix: shared fix",
        author_date="2026-12-03T10:06:00Z",
    )
    # br_dup contains shared_sha (which is an ancestor of merged br_other, even before/if br_other rebased)
    wt_dup = tmp_path / "wt-dup"
    br_dup = "bead/bd-dup--444444"
    _git(repo, "worktree", "add", "-b", br_dup, str(wt_dup), shared_sha)
    _git(
        repo,
        "merge",
        "--no-ff",
        br_other,
        "-m",
        f"Merge {br_other}: superseded work",
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:07:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:07:00Z"},
    )

    # Also test a commit authored AFTER bd-old's merge commit that has wip( prefix -> MUST BE IGNORED
    _commit_file(
        wt_old,
        "wip_after.py",
        "WA = 1\n",
        "wip(bd-old): parked follow-up",
        author_date="2026-12-03T10:10:00Z",
    )

    bd = _FakeBd(
        {
            "bd-wip": {"id": "bd-wip", "status": "closed", "labels": [], "comments": []},
            "bd-old": {
                "id": "bd-old",
                "status": "closed",
                "labels": [],
                "comments": [{"author": "lead", "text": "Merged"}],
            },
            "bd-dup": {
                "id": "bd-dup",
                "status": "closed",
                "labels": [],
                "comments": [{"author": "lead", "text": "Merged via other"}],
            },
        }
    )
    cfg, app, tc, hub, hc = _make_env(tmp_path, bd=bd)
    store = app.state.store
    try:
        for bid, wt_path, br in (
            ("bd-wip", wt_wip, br_wip),
            ("bd-old", wt_old, br_old),
            ("bd-dup", wt_dup, br_dup),
        ):
            _, r = store.create_run_intent(
                bead_id=bid,
                agent="coder",
                machine="core:local-core-1",
                project="alpha",
                repo=str(repo),
                worktree=str(wt_path),
                branch=br,
                base_commit=base0,
                base_branch="main",
                terminal="core:local-core-1/t2",
                lead_addr="core:local-core-1/t1",
            )
            store.update_run(r["id"], {"status": "completed", "outcome": "done"})

        snapshot = realistic_snapshot(
            machines=[{"id": "local-core-1", "name": "local-box", "state": "connected"}],
            terminals=[{"address": "core:local-core-1/t1", "state": "live", "status": "idle", "agent": "claude"}],
        )
        snapshot["observer_machine"] = "core:local-core-1"

        res = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=datetime(2026, 12, 3, 10, 15, 0, tzinfo=UTC),
        )
        assert res["post_merge_warnings"] == []
        assert bd.reopen_calls == []
        assert bd.comment_calls == []
        assert store.list_messages() == []

        # Also calling complete_bead on bd-old and bd-wip does NOT trigger false positives!
        comp_old = complete_bead(
            bead_id="bd-old",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            verify_cmd="pytest -q",
            verify_exit_code=0,
            cfg=cfg,
            hc_runner=hc,
        )
        assert "post_merge_unmerged" not in comp_old
        assert bd.reopen_calls == []

        comp_wip = complete_bead(
            bead_id="bd-wip",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            verify_cmd="pytest -q",
            verify_exit_code=0,
            cfg=cfg,
            hc_runner=hc,
        )
        assert "post_merge_unmerged" not in comp_wip
        assert bd.reopen_calls == []
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_reconciler_10_min_interval_and_merge_queue_cases(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base0 = _init_repo(repo)

    # Case 1: merge_queue rebased C1 -> R1, branch stayed at C1 (worktree_not_synced), NO new commits -> ignored
    wt_unsynced = tmp_path / "wt-unsynced"
    br_unsynced = "bead/bd-mq-clean--111111"
    _git(repo, "worktree", "add", "-b", br_unsynced, str(wt_unsynced), base0)
    _commit_file(wt_unsynced, "mq1.py", "MQ1 = 1\n", "feat: mq1", author_date="2026-12-03T10:00:00Z")
    _commit_file(repo, "other.py", "O = 1\n", "main advance", author_date="2026-12-03T10:01:00Z")
    _git(
        repo,
        "cherry-pick",
        br_unsynced,
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:02:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:02:00Z"},
    )
    r1_sha = _git(repo, "rev-parse", "HEAD")

    # Case 2: merge_queue synced branch to R2, then worker added follow-up commit C2 -> warned
    wt_after = tmp_path / "wt-after"
    br_after = "bead/bd-mq-after--222222"
    _git(repo, "worktree", "add", "-b", br_after, str(wt_after), r1_sha)
    _commit_file(wt_after, "mq2.py", "MQ2 = 1\n", "feat: mq2", author_date="2026-12-03T10:03:00Z")
    _git(repo, "merge", "--ff-only", br_after)
    r2_sha = _git(repo, "rev-parse", "HEAD")
    c2_sha = _commit_file(wt_after, "mq2.py", "MQ2 = 2\n", "fix: post-merge mq2", author_date="2026-12-03T10:04:00Z")

    bd = _FakeBd(
        {
            "bd-mq-clean": {"id": "bd-mq-clean", "status": "closed", "labels": [], "comments": []},
            "bd-mq-after": {"id": "bd-mq-after", "status": "closed", "labels": [], "comments": []},
        }
    )
    _cfg, app, tc, hub, _hc = _make_env(
        tmp_path,
        bd=bd,
        terminals=[{"address": "t1", "state": "live", "status": "idle", "agent": "claude"}],
    )
    store = app.state.store
    try:
        _, mq1 = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch=br_unsynced,
            base_branch="main",
            bead_id="bd-mq-clean",
            machine="core:local-core-1",
            lead_addr="core:local-core-1/t1",
        )
        _, c_mq1 = store.claim_specific_merge_queue_item(mq1["id"])
        assert c_mq1 is not None
        store.finish_merge_queue_item(
            mq1["id"],
            claim_token=c_mq1["_claim_token"],
            fields={
                "status": "merged",
                "phase": "merged",
                "merge_commit": r1_sha,
                "rebased_commit": r1_sha,
                "worktree_not_synced": True,
            },
        )

        _, mq2 = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch=br_after,
            base_branch="main",
            bead_id="bd-mq-after",
            machine="core:local-core-1",
            lead_addr="core:local-core-1/t1",
        )
        _, c_mq2 = store.claim_specific_merge_queue_item(mq2["id"])
        assert c_mq2 is not None
        store.finish_merge_queue_item(
            mq2["id"],
            claim_token=c_mq2["_claim_token"],
            fields={
                "status": "merged",
                "phase": "merged",
                "merge_commit": r2_sha,
                "rebased_commit": r2_sha,
            },
        )

        snapshot = realistic_snapshot(
            machines=[{"id": "local-core-1", "name": "local-box", "state": "connected"}],
            terminals=[{"address": "core:local-core-1/t1", "state": "live", "status": "idle", "agent": "claude"}],
        )
        snapshot["observer_machine"] = "core:local-core-1"
        t0 = datetime(2026, 12, 3, 10, 10, 0, tzinfo=UTC)

        # Tick 1 at t0: runs post-merge scan -> 1 closed list_issues call
        r_t0 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="core:local-core-1", now_ts=t0)
        assert [x["bead_id"] for x in r_t0["post_merge_warnings"]] == ["bd-mq-after"]
        assert r_t0["post_merge_warnings"][0]["unmerged_commits"] == [c2_sha]
        assert bd.closed_list_issues_calls == 1
        assert bd.reopen_calls == []
        assert bd.issues["bd-mq-after"]["status"] == "closed"
        assert any(f"1 unmerged commits after merge: {c2_sha[:12]}" in txt for _, txt in bd.comment_calls)

        # Worker now pushes a post-merge commit on unsynced worktree
        c_unsynced_new = _commit_file(
            wt_unsynced,
            "mq1.py",
            "MQ1 = 2\n",
            "fix: post-merge on unsynced wt",
            author_date="2026-12-03T10:11:00Z",
        )

        # Tick 2 at t0 + 60s (< 10 min interval): post-merge scan is skipped (no closed list_issues call!)
        r_t1 = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=t0 + timedelta(seconds=60),
        )
        assert r_t1["post_merge_warnings"] == []
        assert bd.closed_list_issues_calls == 1

        # Tick 3 at t0 + 601s (>= 10 min interval): post-merge scan runs again and detects ONLY c_unsynced_new!
        r_t2 = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=t0 + timedelta(seconds=601),
        )
        assert [x["bead_id"] for x in r_t2["post_merge_warnings"]] == ["bd-mq-clean"]
        assert r_t2["post_merge_warnings"][0]["unmerged_commits"] == [c_unsynced_new]
        assert bd.closed_list_issues_calls == 2
        assert bd.reopen_calls == []
        assert any(f"1 unmerged commits after merge: {c_unsynced_new[:12]}" in txt for _, txt in bd.comment_calls)
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_integration_branch_setting_respected_on_both_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    _git(repo, "checkout", "-b", "integration/v2")
    integ_base = _git(repo, "rev-parse", "HEAD")

    wt = tmp_path / "wt-int"
    branch = "bead/bd-int--333333"
    _git(repo, "worktree", "add", "-b", branch, str(wt), integ_base)
    _commit_file(wt, "integ.py", "I = 1\n", "feat: integ work", author_date="2026-12-03T10:00:00Z")
    _git(
        repo,
        "merge",
        "--no-ff",
        branch,
        "-m",
        f"Merge {branch}: into integration/v2",
        env={"GIT_AUTHOR_DATE": "2026-12-03T10:05:00Z", "GIT_COMMITTER_DATE": "2026-12-03T10:05:00Z"},
    )

    bd = _FakeBd({"bd-int": {"id": "bd-int", "status": "closed", "labels": ["project:alpha"], "comments": []}})
    cfg, app, tc, hub, hc = _make_env(tmp_path, bd=bd)
    store = app.state.store
    try:
        store.set_repo_main_branches({str(repo): "integration/v2"})
        run = hub.create_run_intent(
            bead_id="bd-int",
            agent="coder",
            machine="core:local-core-1",
            project="alpha",
            repo=str(repo),
            worktree=str(wt),
            branch=branch,
            base_commit=integ_base,
            base_branch="integration/v2",
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t1",
        )
        hub.update_run(run["id"], status="completed", outcome="done")

        snapshot = realistic_snapshot(
            machines=[{"id": "local-core-1", "name": "local-box", "state": "connected"}],
            terminals=[],
        )
        snapshot["observer_machine"] = "core:local-core-1"

        # 1. Merged into integration/v2 with no new commits -> ignored
        rec1 = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="core:local-core-1",
            now_ts=datetime(2026, 12, 3, 10, 6, 0, tzinfo=UTC),
        )
        assert rec1["post_merge_warnings"] == []
        assert bd.issues["bd-int"]["status"] == "closed"

        # 2. Push follow-up commit to branch -> complete_bead detects it against integration/v2 and reopens!
        fix_sha = _commit_file(
            wt,
            "integ.py",
            "I = 2\n",
            "fix: post-merge on integration",
            author_date="2026-12-03T10:07:00Z",
        )
        res_comp = complete_bead(
            bead_id="bd-int",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            cfg=cfg,
            hc_runner=hc,
        )
        assert res_comp["post_merge_unmerged"]["main_branch"] == "integration/v2"
        assert res_comp["post_merge_unmerged"]["unmerged_commits"] == [fix_sha]
        assert bd.issues["bd-int"]["status"] == "open"
        assert STAGE_REVIEW in bd.issues["bd-int"]["labels"]
        assert any(f"1 unmerged commits after merge: {fix_sha[:12]}" in c[1] for c in bd.comment_calls)
    finally:
        hub.close()
        tc.__exit__(None, None, None)


def test_realistic_hc_runner_stops_option_parsing_at_double_dash() -> None:
    """C-276: child flags after `--` in `hc run` must not overwrite outer terminal metadata."""
    from tests._hc_fixtures import RealisticHcRunner

    runner = RealisticHcRunner()
    proc = runner(
        [
            "hc",
            "run",
            "--name",
            "outer-worker",
            "--cwd",
            "/outer/work",
            "--on",
            "remote-a",
            "--label",
            "role=coder",
            "--",
            "pi",
            "--name",
            "inner-name",
            "--on",
            "wrong-host",
            "--cwd",
            "/bad/cwd",
            "--label",
            "role=evil",
        ]
    )
    assert proc.returncode == 0
    assert len(runner.terminals) == 1
    term = runner.terminals[0]
    assert term["address"] == "remote-a/t1"
    assert term["name"] == "outer-worker"
    assert term["cwd"] == "/outer/work"
    assert term["labels"] == {"role": "coder"}
