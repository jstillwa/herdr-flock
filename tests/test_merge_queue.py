"""Tests for hub-serialized worktree merge queue with rebase, verification, fast-forward, and bounce."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub.app import create_app
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, run_migrations
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.identity import IdentityContext
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "test-merge-queue-token-1234"


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    copy_git_template(path, files={"shared.py": "base = 1\n"})
    return path


def _create_wt(repo: Path, wt_path: Path, branch: str, base_commit: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt_path), base_commit)
    _git(wt_path, "config", "user.name", "Test User")
    _git(wt_path, "config", "user.email", "test@example.com")


class _FakeBd:
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        self._lock = threading.Lock()
        self.issues = {str(b["id"]): dict(b) for b in issues}
        self.closed: list[tuple[str, str | None]] = []
        self.comments: list[tuple[str, str]] = []

    def get_issue(self, bead_id: str, include_comments: bool = False) -> dict[str, Any]:
        del include_comments
        with self._lock:
            return dict(self.issues[bead_id])

    def list_issues(
        self, *, all_issues: bool = False, status: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        del all_issues
        with self._lock:
            out = list(self.issues.values())
        if status is not None:
            out = [b for b in out if b.get("status") == status]
        return [dict(b) for b in out[:limit]]

    def list_ready(self, limit: int = 100) -> list[dict[str, Any]]:
        del limit
        return []

    def close_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        with self._lock:
            self.closed.append((bead_id, reason))
            self.issues[bead_id]["status"] = "closed"
            return dict(self.issues[bead_id])

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        with self._lock:
            self.comments.append((bead_id, text))
        return {"ok": True}

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        with self._lock:
            lbls = list(self.issues[bead_id].get("labels") or [])
            if label not in lbls:
                lbls.append(label)
            self.issues[bead_id]["labels"] = lbls
            return dict(self.issues[bead_id])

    def update_issue(
        self, bead_id: str, *, actor: str | None = None, remove_labels: list[str] | None = None
    ) -> dict[str, Any]:
        del actor
        with self._lock:
            lbls = list(self.issues[bead_id].get("labels") or [])
            for r in remove_labels or ():
                if r in lbls:
                    lbls.remove(r)
            self.issues[bead_id]["labels"] = lbls
            return dict(self.issues[bead_id])


def _make_hub_and_client(
    tmp_path: Path,
    *,
    bd: _FakeBd | None = None,
    hc: RealisticHcRunner | None = None,
    hc_sender: Any = None,
    start_scheduler: bool = False,
) -> tuple[Any, HubClient]:
    eff_hc = hc or RealisticHcRunner(core_id="hub-core-1", core_name="hub-box", terminals=[])
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=eff_hc.hub_runner,
        hc_sender=hc_sender or (lambda _addr, _body: True),
        discover_identity=True,
        start_scheduler=start_scheduler,
        reconcile_interval_sec=0.05,
        delivery_interval_sec=0.05,
    )
    client = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    return app, client


def test_migration_24_and_per_repo_serialization_store(tmp_path: Path) -> None:
    db_path = tmp_path / "mq.db"
    store = HubStore(db_path, strict_identity=False)
    try:
        assert run_migrations(store._conn) == LATEST_SCHEMA_VERSION

        c1, it1 = store.enqueue_merge_queue_item(
            repo="/tmp/repo-a",
            branch="bead/b-1--111",
            bead_id="b-1",
        )
        assert c1 == 201
        # Trailing slash normalizes to same repo_key -> serializes with repo-a!
        c2, it2 = store.enqueue_merge_queue_item(
            repo="/tmp/repo-a/",
            branch="bead/b-2--222",
            bead_id="b-2",
        )
        assert c2 == 201
        assert it1["repo_key"] == it2["repo_key"]

        # Duplicate queued branch/bead returns 409 Conflict
        c_dup, dup_payload = store.enqueue_merge_queue_item(
            repo="/tmp/repo-a",
            branch="bead/b-1--111",
            bead_id="b-1",
        )
        assert c_dup == 409
        assert dup_payload["detail"] == "merge_already_queued"

        # Different repo can claim concurrently!
        c3, it3 = store.enqueue_merge_queue_item(
            repo="/tmp/repo-b",
            branch="bead/b-3--333",
            bead_id="b-3",
        )
        assert c3 == 201

        st1, cl1 = store.claim_next_merge_queue_item()
        assert st1 == "ok" and cl1 is not None and cl1["id"] == it1["id"]

        # Next claim skips repo-a (busy!) and claims repo-b instead!
        st2, cl2 = store.claim_next_merge_queue_item()
        assert st2 == "ok" and cl2 is not None and cl2["id"] == it3["id"]

        # Specific claim on it2 refuses because repo-a has cl1 processing
        st_busy, _ = store.claim_specific_merge_queue_item(it2["id"])
        assert st_busy == "repo_busy"

        # Orphan recovery on restart resets processing rows back to queued
        recovered = store.recover_orphaned_merge_queue_items()
        assert {r["id"] for r in recovered} == {it1["id"], it3["id"]}
        assert all(r["status"] == "queued" for r in recovered)
    finally:
        store.close()


def test_retry_merge_queue_item_rejects_active_branch_or_bead_duplicate(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "mq_retry_dup.db", strict_identity=False)
    try:
        # Case 1: cancelled item collides on (repo_key, branch) with newer active item.
        c_a, item_a = store.enqueue_merge_queue_item(
            repo="/tmp/repo-retry",
            branch="bead/shared-branch",
            bead_id="b-retry-1a",
        )
        assert c_a == 201
        c_cancel, _ = store.cancel_merge_queue_item(item_a["id"])
        assert c_cancel == 200

        c_b, item_b = store.enqueue_merge_queue_item(
            repo="/tmp/repo-retry/",
            branch="bead/shared-branch",
            bead_id="b-retry-1b",
        )
        assert c_b == 201

        c_dup_branch, payload_branch = store.retry_merge_queue_item(item_a["id"])
        assert c_dup_branch == 409
        assert payload_branch["detail"] == "merge_already_queued"
        assert payload_branch["existing"]["id"] == item_b["id"]
        assert store.get_merge_queue_item(item_a["id"])["status"] == "cancelled"

        # Case 2: bounced item collides on bead_id with newer active item on a different branch.
        c_c, item_c = store.enqueue_merge_queue_item(
            repo="/tmp/repo-retry",
            branch="bead/old-c",
            bead_id="b-retry-2",
        )
        assert c_c == 201
        st_c, claimed_c = store.claim_specific_merge_queue_item(item_c["id"])
        assert st_c == "ok" and claimed_c is not None
        bounced_c = store.finish_merge_queue_item(
            item_c["id"],
            claim_token=claimed_c["_claim_token"],
            fields={"status": "bounced", "phase": "bounced", "error_code": "verification_failed"},
        )
        assert bounced_c is not None and bounced_c["status"] == "bounced"

        c_d, item_d = store.enqueue_merge_queue_item(
            repo="/tmp/repo-retry",
            branch="bead/new-d",
            bead_id="b-retry-2",
        )
        assert c_d == 201

        c_dup_bead, payload_bead = store.retry_merge_queue_item(item_c["id"])
        assert c_dup_bead == 409
        assert payload_bead["detail"] == "merge_already_queued"
        assert payload_bead["existing"]["id"] == item_d["id"]
        assert store.get_merge_queue_item(item_c["id"])["status"] == "bounced"

        # Once active duplicate D is cancelled, retrying C succeeds cleanly.
        assert store.cancel_merge_queue_item(item_d["id"])[0] == 200
        c_ok, retried_c = store.retry_merge_queue_item(item_c["id"])
        assert c_ok == 200
        assert retried_c["status"] == "queued"
    finally:
        store.close()


def test_merge_queue_rebase_verify_fast_forward_and_close(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base0 = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-1"
    _create_wt(repo, wt1, "bead/b-1--111111", base0)
    (wt1 / "part1.py").write_text("VAL_1 = 10\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "add part1")

    wt2 = tmp_path / "wt-2"
    _create_wt(repo, wt2, "bead/b-2--222222", base0)
    (wt2 / "part2.py").write_text("VAL_2 = 20\n", encoding="utf-8")
    _git(wt2, "add", "-A")
    _git(wt2, "commit", "-m", "add part2")

    # Advance main independently so both branches MUST rebase before fast-forward!
    (repo / "base_extra.py").write_text("BASE_EXTRA = True\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "main advance")
    main_before = _git(repo, "rev-parse", "main")

    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        terminals=[
            {"address": "t1", "name": "worker-1", "state": "live", "status": "idle", "agent": "pi"},
            {"address": "t2", "name": "worker-2", "state": "live", "status": "idle", "agent": "pi"},
        ],
    )
    bd = _FakeBd(
        [
            {"id": "b-1", "status": "in_progress", "labels": ["stage:review"]},
            {"id": "b-2", "status": "in_progress", "labels": ["stage:review"]},
        ]
    )
    app, client = _make_hub_and_client(tmp_path, bd=bd, hc=hc, start_scheduler=False)

    with TestClient(app) as _:
        run1 = client.create_run_intent(
            bead_id="b-1",
            agent="coder-1",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt1),
            branch="bead/b-1--111111",
            base_commit=base0,
            base_branch="main",
            terminal="core:hub-core-1/t1",
        )
        client.create_run_intent(
            bead_id="b-2",
            agent="coder-2",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt2),
            branch="bead/b-2--222222",
            base_commit=base0,
            base_branch="main",
            terminal="core:hub-core-1/t2",
        )

        # Configure repo verification command on hub settings
        verify_cmd = "python3 -c \"import pathlib; assert pathlib.Path('base_extra.py').exists(); print('VERIFY_OK')\""
        updated_settings = client.set_repo_verify_cmds({f"{repo}/": verify_cmd})
        assert updated_settings["repo_verify_cmds"][str(repo.resolve())] == verify_cmd

        q1 = client.enqueue_merge_queue(target_id=run1["id"], close_on_merge=True, auto_process=False)
        q2 = client.enqueue_merge_queue(
            target_id="b-2",
            verify_cmd=(
                'python3 -c "import pathlib; '
                "assert pathlib.Path('part1.py').exists() and pathlib.Path('part2.py').exists(); "
                "print('VERIFY_COMBINED_OK')\""
            ),
            close_on_merge=True,
            auto_process=False,
        )
        assert q1["status"] == "queued"
        assert q2["status"] == "queued"

        # Process #1: rebases onto main_before, runs repo verify_cmd, fast-forwards main, closes b-1
        res1 = client.process_merge_queue()
        assert res1["processed"] is True
        it1 = res1["item"]
        assert it1["id"] == q1["id"]
        assert it1["status"] == "merged"
        assert it1["phase"] == "merged"
        assert it1["merge_commit"] != main_before
        assert (repo / "part1.py").read_text(encoding="utf-8") == "VAL_1 = 10\n"
        assert bd.issues["b-1"]["status"] == "closed"
        assert bd.issues["b-1"]["labels"] == []

        # Process #2: rebases onto new main (with part1.py!), verifies combined tree, fast-forwards, closes b-2
        res2 = client.process_merge_queue()
        assert res2["processed"] is True
        it2 = res2["item"]
        assert it2["id"] == q2["id"]
        assert it2["status"] == "merged"
        assert (repo / "part2.py").read_text(encoding="utf-8") == "VAL_2 = 20\n"
        assert bd.issues["b-2"]["status"] == "closed"
        # Fast-forward history: linear (no merge commits)
        parents_line = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
        assert len(parents_line) == 2

        # Snapshot includes merge_queue and repo_verify_cmds
        snap = client.get_snapshot()
        assert "merge_queue" in snap["features"]
        assert len(snap["merge_queue"]) == 2
        assert snap["settings"]["repo_verify_cmds"][str(repo.resolve())] == verify_cmd

    client.close()


def test_merge_queue_bounces_on_verification_failure_and_rebase_conflict_then_retries(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    base0 = _git(repo, "rev-parse", "HEAD")

    # Branch 1: fails verification until fixed
    wt_fail = tmp_path / "wt-fail"
    _create_wt(repo, wt_fail, "bead/b-fail--111111", base0)
    (wt_fail / "check_me.txt").write_text("bad\n", encoding="utf-8")
    _git(wt_fail, "add", "-A")
    _git(wt_fail, "commit", "-m", "bad value")

    # Branch 2: conflicts on shared.py with main
    wt_conf = tmp_path / "wt-conf"
    _create_wt(repo, wt_conf, "bead/b-conf--222222", base0)
    (wt_conf / "shared.py").write_text("base = 'branch-edit'\n", encoding="utf-8")
    _git(wt_conf, "add", "-A")
    _git(wt_conf, "commit", "-m", "branch conflict edit")

    # Main edits shared.py to create a real rebase conflict
    (repo / "shared.py").write_text("base = 'main-edit'\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "main conflict edit")
    main_sha_before = _git(repo, "rev-parse", "main")

    sent_msgs: list[tuple[str, str]] = []
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        terminals=[
            {"address": "t1", "name": "worker-fail", "state": "live", "status": "idle", "agent": "pi"},
            {"address": "t2", "name": "worker-conf", "state": "live", "status": "idle", "agent": "pi"},
        ],
    )
    bd = _FakeBd(
        [
            {"id": "b-fail", "status": "in_progress", "labels": ["stage:review"]},
            {"id": "b-conf", "status": "in_progress", "labels": ["stage:review"]},
        ]
    )
    app, client = _make_hub_and_client(
        tmp_path,
        bd=bd,
        hc=hc,
        hc_sender=lambda addr, body: sent_msgs.append((addr, body)) or True,
        start_scheduler=False,
    )

    with TestClient(app) as _:
        client.create_run_intent(
            bead_id="b-fail",
            agent="coder-fail",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt_fail),
            branch="bead/b-fail--111111",
            base_commit=base0,
            base_branch="main",
            terminal="core:hub-core-1/t1",
        )
        client.create_run_intent(
            bead_id="b-conf",
            agent="coder-conf",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt_conf),
            branch="bead/b-conf--222222",
            base_commit=base0,
            base_branch="main",
            terminal="core:hub-core-1/t2",
        )

        fail_cmd = (
            'python3 -c "import pathlib, sys; '
            "val = pathlib.Path('check_me.txt').read_text().strip(); "
            "sys.exit(0) if val == 'good' else (print('CHECK_ME_BAD'), sys.exit(1))\""
        )
        qf = client.enqueue_merge_queue(
            target_id="b-fail",
            verify_cmd=fail_cmd,
            close_on_merge=True,
            auto_process=False,
        )
        qc = client.enqueue_merge_queue(
            target_id="b-conf",
            verify_cmd="exit 0",
            auto_process=False,
        )

        # 1. Process b-fail -> bounces at verifying phase
        res_fail = client.process_merge_queue()
        assert res_fail["processed"] is True
        it_f = res_fail["item"]
        assert it_f["id"] == qf["id"]
        assert it_f["status"] == "bounced"
        assert it_f["phase"] == "bounced"
        assert it_f["error_code"] == "verification_failed"
        assert "CHECK_ME_BAD" in it_f["output_excerpt"]
        assert it_f["bounced_to"] == "core:hub-core-1/t1"
        assert it_f["bounced_msg_id"]
        # Main was NOT modified; stage:review stripped back to In Progress
        assert _git(repo, "rev-parse", "main") == main_sha_before
        assert "stage:review" not in bd.issues["b-fail"]["labels"]
        assert any("CHECK_ME_BAD" in body and "b-fail" in body for _addr, body in sent_msgs)

        # 2. Process b-conf -> bounces at rebasing phase with conflict_files
        res_conf = client.process_merge_queue()
        assert res_conf["processed"] is True
        it_c = res_conf["item"]
        assert it_c["id"] == qc["id"]
        assert it_c["status"] == "bounced"
        assert it_c["error_code"] == "rebase_conflict"
        assert "shared.py" in it_c["conflict_files"]
        assert it_c["bounced_to"] == "core:hub-core-1/t2"
        assert _git(repo, "rev-parse", "main") == main_sha_before
        assert "stage:review" not in bd.issues["b-conf"]["labels"]

        # 3. Fix b-fail in worktree and retry -> succeeds and closes bead!
        (wt_fail / "check_me.txt").write_text("good\n", encoding="utf-8")
        _git(wt_fail, "add", "-A")
        _git(wt_fail, "commit", "-m", "fix check_me")

        retried = client.retry_merge_queue_item(qf["id"], auto_process=False)
        assert retried["status"] == "queued"
        res_ok = client.process_merge_queue()
        assert res_ok["item"]["status"] == "merged"
        assert (repo / "check_me.txt").read_text(encoding="utf-8") == "good\n"
        assert bd.issues["b-fail"]["status"] == "closed"

    client.close()


def test_merge_queue_requires_verification_unless_explicitly_opted_out(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base0 = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-nov"
    _create_wt(repo, wt1, "bead/b-nov--111111", base0)
    (wt1 / "nov.py").write_text("NOV = 1\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "no verify")

    wt2 = tmp_path / "wt-none"
    _create_wt(repo, wt2, "bead/b-none--222222", base0)
    (wt2 / "optnone.py").write_text("OPT = 2\n", encoding="utf-8")
    _git(wt2, "add", "-A")
    _git(wt2, "commit", "-m", "verify none")

    main_sha_before = _git(repo, "rev-parse", "main")
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        terminals=[
            {"address": "t1", "name": "worker-1", "state": "live", "status": "idle", "agent": "pi"},
        ],
    )
    bd = _FakeBd(
        [
            {"id": "b-nov", "status": "in_progress", "labels": ["stage:review"]},
            {"id": "b-none", "status": "in_progress", "labels": ["stage:review"]},
        ]
    )
    app, client = _make_hub_and_client(tmp_path, bd=bd, hc=hc, start_scheduler=False)

    with TestClient(app) as _:
        client.create_run_intent(
            bead_id="b-nov",
            agent="coder-1",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt1),
            branch="bead/b-nov--111111",
            base_commit=base0,
            base_branch="main",
            terminal="core:hub-core-1/t1",
        )
        client.create_run_intent(
            bead_id="b-none",
            agent="coder-2",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt2),
            branch="bead/b-none--222222",
            base_commit=base0,
            base_branch="main",
        )

        # No verify_cmd configured -> must bounce with verification_required and NOT touch main
        q_nov = client.enqueue_merge_queue(target_id="b-nov", close_on_merge=True, auto_process=False)
        res_bounced = client.process_merge_queue()
        assert res_bounced["processed"] is True
        it_b = res_bounced["item"]
        assert it_b["id"] == q_nov["id"]
        assert it_b["status"] == "bounced"
        assert it_b["error_code"] == "verification_required"
        assert _git(repo, "rev-parse", "main") == main_sha_before
        assert not (repo / "nov.py").exists()

        # Retrying with allow_unverified=True opts in to fast-forward (bead stays in review via verification gate)
        client.retry_merge_queue_item(q_nov["id"], allow_unverified=True, auto_process=False)
        res_allow = client.process_merge_queue()
        assert res_allow["item"]["status"] == "merged"
        assert (repo / "nov.py").exists()
        assert bd.issues["b-nov"]["status"] == "in_progress"

        # verify_cmd='none' also explicitly opts in
        q_none = client.enqueue_merge_queue(
            target_id="b-none",
            verify_cmd="none",
            auto_process=False,
        )
        res_none = client.process_merge_queue()
        assert res_none["item"]["id"] == q_none["id"]
        assert res_none["item"]["status"] == "merged"
        assert (repo / "optnone.py").exists()

    client.close()


def test_merge_queue_never_resets_worker_worktree_with_newer_commits_or_dirty_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    base0 = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-race"
    _create_wt(repo, wt1, "bead/b-race--111111", base0)
    (wt1 / "c1.py").write_text("C1 = 1\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "commit C1")

    # Advance main so rebase produces a new SHA distinct from C1
    (repo / "main_advance.py").write_text("M = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "main advance")

    app, client = _make_hub_and_client(tmp_path, start_scheduler=False)
    with TestClient(app) as _:
        client.create_run_intent(
            bead_id="b-race",
            agent="coder",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt1),
            branch="bead/b-race--111111",
            base_commit=base0,
            base_branch="main",
        )
        # During verification in integ_dir, simulate worker adding an unmerged commit C2 in wt1
        import herdr_team.merge_queue as mq_mod

        orig_run_ver = mq_mod._run_integ_verification
        added_c2 = False

        def _hooked_verify(cmd: str, **kw: Any) -> tuple[int, str]:
            nonlocal added_c2
            if not added_c2:
                added_c2 = True
                (wt1 / "c2.py").write_text("C2 = 2\n", encoding="utf-8")
                _git(wt1, "add", "-A")
                _git(wt1, "commit", "-m", "commit C2 after pre_merge_branch_sha")
            return orig_run_ver(cmd, **kw)

        monkeypatch.setattr(mq_mod, "_run_integ_verification", _hooked_verify)

        q1 = client.enqueue_merge_queue(target_id="b-race", verify_cmd="exit 0", auto_process=False)
        res = client.process_merge_queue()
        assert res["processed"] is True
        it = res["item"]
        assert it["id"] == q1["id"]
        assert it["status"] == "merged"
        assert it["worktree_not_synced"] is True
        # C1 is in main, C2 was NOT merged and MUST still be intact in wt1!
        assert (repo / "c1.py").exists()
        assert not (repo / "c2.py").exists()
        assert (wt1 / "c2.py").exists()
        assert _git(wt1, "log", "-1", "--pretty=%s") == "commit C2 after pre_merge_branch_sha"

    client.close()


def test_merge_queue_background_worker_serializes_per_repo_and_cli_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    base0 = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-bg1"
    _create_wt(repo, wt1, "bead/b-bg1--111111", base0)
    (wt1 / "bg1.py").write_text("BG1 = 1\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "bg1")

    wt2 = tmp_path / "wt-bg2"
    _create_wt(repo, wt2, "bead/b-bg2--222222", base0)
    (wt2 / "bg2.py").write_text("BG2 = 2\n", encoding="utf-8")
    _git(wt2, "add", "-A")
    _git(wt2, "commit", "-m", "bg2")

    hc = RealisticHcRunner(core_id="hub-core-1", core_name="hub-box", terminals=[])
    bd = _FakeBd(
        [
            {"id": "b-bg1", "status": "in_progress", "labels": ["stage:review"]},
            {"id": "b-bg2", "status": "in_progress", "labels": ["stage:review"]},
        ]
    )
    app, client = _make_hub_and_client(tmp_path, bd=bd, hc=hc, start_scheduler=True)

    monkeypatch.setattr(
        "herdr_team.commands.merge.discover_identity_context",
        lambda **_kw: IdentityContext.from_discovery(
            {"core": {"id": "hub-core-1", "name": "hub-box"}},
            {"machines": []},
        ),
    )

    with TestClient(app) as _:
        client.create_run_intent(
            bead_id="b-bg1",
            agent="coder-1",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt1),
            branch="bead/b-bg1--111111",
            base_commit=base0,
            base_branch="main",
        )
        client.create_run_intent(
            bead_id="b-bg2",
            agent="coder-2",
            machine="core:hub-core-1",
            repo=str(repo),
            worktree=str(wt2),
            branch="bead/b-bg2--222222",
            base_commit=base0,
            base_branch="main",
        )

        # CLI `team merge-queue verify-cmd`
        rc_vc = cli.main(
            ["merge-queue", "verify-cmd", str(repo), "exit 0", "--json"],
            cfg=TeamConfig(),
            hub_client=client,
            bd_client=bd,  # type: ignore[arg-type]
        )
        assert rc_vc == 0
        vc_out = json.loads(capsys.readouterr().out)
        assert vc_out[str(repo.resolve())] == "exit 0"

        # CLI `team merge b-bg1 --queue --close --json`
        rc_q1 = cli.main(
            ["merge", "b-bg1", "--queue", "--close", "--json"],
            cfg=TeamConfig(),
            hub_client=client,
            bd_client=bd,  # type: ignore[arg-type]
        )
        assert rc_q1 == 0
        q1_out = json.loads(capsys.readouterr().out)

        # CLI `team merge-queue enqueue b-bg2 --close --json`
        rc_q2 = cli.main(
            ["merge-queue", "enqueue", "b-bg2", "--close", "--json"],
            cfg=TeamConfig(),
            hub_client=client,
            bd_client=bd,  # type: ignore[arg-type]
        )
        assert rc_q2 == 0
        q2_out = json.loads(capsys.readouterr().out)

        deadline = time.monotonic() + (25.0 if os.name == "nt" else 8.0)
        while time.monotonic() < deadline:
            items = client.list_merge_queue()
            if len(items) == 2 and all(i["status"] == "merged" for i in items):
                break
            time.sleep(0.05)

        items = client.list_merge_queue()
        by_id = {i["id"]: i for i in items}
        assert by_id[q1_out["id"]]["status"] == "merged"
        assert by_id[q2_out["id"]]["status"] == "merged"
        assert (repo / "bg1.py").exists()
        assert (repo / "bg2.py").exists()
        assert bd.issues["b-bg1"]["status"] == "closed"
        assert bd.issues["b-bg2"]["status"] == "closed"

        # CLI `team merge-queue list --json`
        rc_ls = cli.main(
            ["merge-queue", "list", "--json"],
            cfg=TeamConfig(),
            hub_client=client,
            bd_client=bd,  # type: ignore[arg-type]
        )
        assert rc_ls == 0
        ls_out = json.loads(capsys.readouterr().out)
        assert len(ls_out) == 2

    client.close()


def test_merge_queue_integ_verification_selects_powershell_on_windows_and_sh_on_posix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    del tmp_path
    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP
    from herdr_team.merge_queue import _run_integ_verification

    orig_os_name = os.name
    seen_local: list[tuple[list[str], str | None]] = []

    def fake_local_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text
        seen_local.append((list(argv), cwd))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    # 1. Local POSIX -> /bin/sh -c
    monkeypatch.setattr(os, "name", "posix")
    rc1, _ = _run_integ_verification(
        "pytest -q",
        integ_dir="/tmp/herdr-mq-local",
        machine=None,
        runner=fake_local_runner,
        timeout_sec=10.0,
    )
    assert rc1 == 0
    assert seen_local[-1] == (["/bin/sh", "-c", "pytest -q"], "/tmp/herdr-mq-local")

    # 2. Local Windows -> PowerShell
    monkeypatch.setattr(os, "name", "nt")
    rc2, _ = _run_integ_verification(
        "pytest -q",
        integ_dir="/tmp/herdr-mq-local",
        machine="local",
        runner=fake_local_runner,
        timeout_sec=10.0,
    )
    assert rc2 == 0
    assert seen_local[-1] == (
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "pytest -q"],
        "/tmp/herdr-mq-local",
    )

    monkeypatch.setattr(os, "name", orig_os_name)

    # 3. Remote Windows via drive-letter temp worktree path (no probe)
    remote_drive_calls: list[list[str]] = []

    def fake_drive_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        remote_drive_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    rc3, _ = _run_integ_verification(
        "pytest -q",
        integ_dir=r"D:\Temp\herdr-mq-1",
        machine="win-box",
        runner=fake_drive_runner,
        timeout_sec=10.0,
    )
    assert rc3 == 0
    assert remote_drive_calls == [
        [
            "hc",
            "exec",
            "--on",
            "win-box",
            "--cwd",
            r"D:\Temp\herdr-mq-1",
            "--",
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "pytest -q",
        ]
    ]

    # 4. Remote Windows via OS probe when path is relative/ambiguous
    probe_calls: list[list[str]] = []

    def fake_probe_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        probe_calls.append(list(argv))
        inner = argv[argv.index("--") + 1 :]
        if inner[:3] == ["python3", "-c", _HC_SCRIPT_BOOTSTRAP]:
            return subprocess.CompletedProcess(argv, 0, stdout="nt\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    rc4, _ = _run_integ_verification(
        "pytest -q",
        integ_dir="relative-mq-dir",
        machine="win-box",
        runner=fake_probe_runner,
        timeout_sec=10.0,
    )
    assert rc4 == 0
    assert len(probe_calls) == 2
    assert probe_calls[1][probe_calls[1].index("--") + 1 :] == [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "pytest -q",
    ]

    # 5. Remote POSIX path -> /bin/sh -c without probe
    remote_posix_calls: list[list[str]] = []

    def fake_posix_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        remote_posix_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    rc5, _ = _run_integ_verification(
        "pytest -q",
        integ_dir="/tmp/herdr-mq-1",
        machine="linux-box",
        runner=fake_posix_runner,
        timeout_sec=10.0,
    )
    assert rc5 == 0
    assert remote_posix_calls == [
        [
            "hc",
            "exec",
            "--on",
            "linux-box",
            "--cwd",
            "/tmp/herdr-mq-1",
            "--",
            "/bin/sh",
            "-c",
            "pytest -q",
        ]
    ]
