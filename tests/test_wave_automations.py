"""Tests for hub wave automations (`kind=wave`) over `bd ready` and verification-gated merges."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.beads import BeadsError
from herdr_team.commands.merge import merge_run
from herdr_team.config import TeamConfig
from herdr_team.hub.app import create_app
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, run_migrations
from herdr_team.hub.scheduler import run_due_automations
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "test-wave-token-1234"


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
    copy_git_template(repo, files={"app.py": "base = 1\n"})
    return repo


def _create_wt(repo: Path, wt_path: Path, branch: str, base_commit: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt_path), base_commit)


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 4.0, desc: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.015)
    raise AssertionError(f"Timed out waiting for {desc} within {timeout:.1f}s")


class _WaveFakeBd:
    """Thread-safe fake `bd` client supporting dependencies (`blocks`), parent/dotted children, and `list_ready`."""

    def __init__(self, issues: list[dict[str, Any]], deps: list[tuple[str, str]] | None = None) -> None:
        self._lock = threading.Lock()
        self.issues: dict[str, dict[str, Any]] = {str(b["id"]): dict(b) for b in issues}
        self.deps: list[tuple[str, str]] = list(deps or [])
        self.ready_calls = 0

    def get_issue(
        self, bead_id: str, include_comments: bool = True, include_dependents: bool = False
    ) -> dict[str, Any]:
        del include_comments, include_dependents
        with self._lock:
            if bead_id not in self.issues:
                raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
            return dict(self.issues[bead_id])

    def list_issues(self, **_: Any) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(b) for b in self.issues.values()]

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        with self._lock:
            self.ready_calls += 1
            out: list[dict[str, Any]] = []
            for bid, issue in self.issues.items():
                if str(issue.get("status") or "open").lower() != "open":
                    continue
                blocked = False
                for child_id, blocker_id in self.deps:
                    if child_id == bid:
                        blocker = self.issues.get(blocker_id)
                        if blocker is not None and str(blocker.get("status") or "").lower() != "closed":
                            blocked = True
                            break
                if not blocked:
                    out.append(dict(issue))
            return out

    def close_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        del reason
        with self._lock:
            self.issues[bead_id]["status"] = "closed"
            return dict(self.issues[bead_id])

    def update_issue(self, bead_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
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


def _local_identity() -> IdentityContext:
    return IdentityContext.from_discovery(
        {"core": {"id": "wave-core-1", "name": "wave-box"}},
        {"machines": []},
    )


def test_migration_24_adds_wave_columns_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "wave_mig.db"
    conn = sqlite3.connect(db_path)
    try:
        ver = run_migrations(conn)
        # Later migrations may exist; v24 must be applied and re-running must be a no-op.
        assert ver == LATEST_SCHEMA_VERSION >= 24
        assert run_migrations(conn) == ver
        cols = {row[1] for row in conn.execute("PRAGMA table_info(automations)").fetchall()}
        assert {"kind", "epic_id", "auto_merge", "merge_into", "max_concurrent_runs"} <= cols
    finally:
        conn.close()

    # Simulate an existing v23 database whose automations table lacks v24 columns
    v23_path = tmp_path / "wave_v23.db"
    v23 = sqlite3.connect(v23_path)
    try:
        run_migrations(v23)
        v23.execute("DROP TABLE automations")
        v23.execute(
            """
            CREATE TABLE automations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                agent TEXT NOT NULL,
                machine TEXT NOT NULL DEFAULT '',
                repo TEXT NOT NULL DEFAULT '',
                prompt TEXT NOT NULL,
                interval_sec INTEGER NOT NULL DEFAULT 3600,
                enabled INTEGER NOT NULL DEFAULT 1,
                next_run_at TEXT NOT NULL,
                last_run_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                schedule_kind TEXT NOT NULL DEFAULT 'interval',
                schedule_spec TEXT NOT NULL DEFAULT '',
                timezone TEXT NOT NULL DEFAULT 'UTC',
                target_mode TEXT NOT NULL DEFAULT 'temp',
                team_slug TEXT NOT NULL DEFAULT '',
                project TEXT NOT NULL DEFAULT '',
                bypass_permissions INTEGER NOT NULL DEFAULT 0,
                allow_unscoped INTEGER NOT NULL DEFAULT 0,
                claim_token TEXT NOT NULL DEFAULT '',
                claim_expires_at TEXT,
                identity_state TEXT NOT NULL DEFAULT 'canonical'
            )
            """
        )
        v23.execute("DELETE FROM schema_version WHERE version >= 24")
        v23.commit()
        assert run_migrations(v23) == LATEST_SCHEMA_VERSION
        cols2 = {row[1] for row in v23.execute("PRAGMA table_info(automations)").fetchall()}
        assert {"kind", "epic_id", "auto_merge", "merge_into", "max_concurrent_runs"} <= cols2
    finally:
        v23.close()


def test_wave_automation_crud_validation_and_capabilities(tmp_path: Path) -> None:
    hc = RealisticHcRunner(core_id="wave-core-1", core_name="wave-box")
    bd = _WaveFakeBd([{"id": "epic-1", "title": "Epic", "status": "open", "issue_type": "epic"}])
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        discover_identity=True,
        start_scheduler=False,
    )
    with TestClient(app) as tc:
        hub = _AsgiHubTransport(tc, HUB_TOKEN)
        health = tc.get("/healthz", headers={"Authorization": f"Bearer {HUB_TOKEN}"}).json()
        assert "wave_automations" in health["features"]

        # Reject missing epic_id on kind=wave
        resp_bad = tc.post(
            "/automations",
            headers={"Authorization": f"Bearer {HUB_TOKEN}"},
            json={"name": "Bad Wave", "kind": "wave", "merge_into": "main", "agent": "coder"},
        )
        assert resp_bad.status_code == 400

        # Reject missing or invalid merge_into on kind=wave
        with pytest.raises(HubError) as exc_missing_into:
            hub.create_wave_automation(
                "Missing Into",
                epic_id="epic-1",
                merge_into="",
                agent="coder",
                machine="core:wave-core-1",
            )
        assert exc_missing_into.value.status_code == 400

        with pytest.raises(HubError) as exc_bad_into:
            hub.create_wave_automation(
                "Bad Into",
                epic_id="epic-1",
                merge_into="HEAD",
                agent="coder",
                machine="core:wave-core-1",
            )
        assert exc_bad_into.value.status_code == 400

        # Reject relative machine selector
        resp_mach = tc.post(
            "/automations",
            headers={"Authorization": f"Bearer {HUB_TOKEN}"},
            json={"name": "Bad Mach", "kind": "wave", "epic_id": "epic-1", "merge_into": "main", "machine": "local"},
        )
        assert resp_mach.status_code == 400

        # Create valid wave: prompt optional, auto_merge defaults to False (opt-in)
        created = hub.create_wave_automation(
            "Epic Wave",
            epic_id="epic-1",
            merge_into="main",
            agent="coder",
            machine="core:wave-core-1",
            max_concurrent_runs=3,
        )
        assert created["kind"] == "wave"
        assert created["epic_id"] == "epic-1"
        assert created["merge_into"] == "main"
        assert created["auto_merge"] is False
        assert created["max_concurrent_runs"] == 3
        assert created["schedule_label"] == "Wave: epic-1"

        # PATCH cannot clear merge_into on a wave
        with pytest.raises(HubError) as exc_patch_empty:
            hub.update_automation(created["id"], merge_into="")
        assert exc_patch_empty.value.status_code == 400

        snap = tc.get("/snapshot", headers={"Authorization": f"Bearer {HUB_TOKEN}"}).json()
        assert "wave_automations" in snap["features"]
        assert snap["automations"][0]["epic_id"] == "epic-1"
        assert snap["automations"][0]["merge_into"] == "main"


def test_wave_spawns_ready_children_up_to_max_concurrent_runs_and_requeries_on_close(
    tmp_path: Path,
) -> None:
    hc = RealisticHcRunner(core_id="wave-core-1", core_name="wave-box")
    bd = _WaveFakeBd(
        issues=[
            {"id": "epic-1", "title": "Epic", "status": "open", "issue_type": "epic", "labels": []},
            {
                "id": "epic-1.1",
                "title": "Child 1",
                "status": "open",
                "parent_id": "epic-1",
                "labels": ["agent:implementer", "project:alpha"],
            },
            {
                "id": "epic-1.2",
                "title": "Child 2",
                "status": "open",
                "parent_id": "epic-1",
                "labels": ["project:alpha"],
                "assignee": "reviewer",
            },
            {
                "id": "epic-1.3",
                "title": "Child 3",
                "status": "open",
                "parent_id": "epic-1",
                "labels": ["project:alpha"],
            },
            {
                "id": "epic-1.4",
                "title": "Child 4 (dep on 1.1)",
                "status": "open",
                "parent_id": "epic-1",
                "labels": ["project:alpha"],
            },
            {"id": "other-99", "title": "Other", "status": "open", "labels": []},
        ],
        deps=[("epic-1.4", "epic-1.1")],
    )

    spawned_cmds: list[list[str]] = []
    app: Any = None

    def _parse_spawn_pos(args: list[str]) -> tuple[str, str]:
        sep = args.index("--")
        return args[sep + 1], args[sep + 2]

    def fake_team_cli(args: list[str]) -> dict[str, Any]:
        spawned_cmds.append(list(args))
        agent_slug, bead_id = _parse_spawn_pos(args)
        _, run_obj = app.state.store.create_run_intent(
            bead_id=bead_id,
            agent=agent_slug,
            machine="core:wave-core-1",
            project="alpha",
            terminal=f"core:wave-core-1/t-{bead_id}",
            is_temp=True,
        )
        app.state.store.adopt_starting_run(run_obj["id"], terminal=f"core:wave-core-1/t-{bead_id}")
        bd.issues[bead_id]["status"] = "in_progress"
        return {"run": run_obj, "terminal": run_obj["terminal"], "bead_id": bead_id}

    app = create_app(
        db_path=tmp_path / "wave.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        team_cli_runner=fake_team_cli,
        max_concurrent_runs=2,
        discover_identity=True,
        start_scheduler=False,
    )

    with TestClient(app) as tc:
        hub = _AsgiHubTransport(tc, HUB_TOKEN)
        wave = hub.create_wave_automation(
            "Epic 1 Wave",
            epic_id="epic-1",
            merge_into="main",
            agent="coder",
            machine="core:wave-core-1",
            repo=str(tmp_path),
        )

        # Pass 1: spawns 2 ready children (cap max_concurrent_runs=2), leaving epic-1.3 waiting
        ar1 = hub.run_automation(wave["id"])
        assert ar1["status"] == "succeeded"
        assert "spawned 2" in ar1["summary"]
        assert "ready_remaining 1" in ar1["summary"]
        assert [_parse_spawn_pos(c)[1] for c in spawned_cmds] == ["epic-1.1", "epic-1.2"]
        assert _parse_spawn_pos(spawned_cmds[0])[0] == "implementer"
        assert _parse_spawn_pos(spawned_cmds[1])[0] == "reviewer"
        assert "--on" in spawned_cmds[0]
        assert spawned_cmds[0][spawned_cmds[0].index("--on") + 1] == "local"

        # Running again while 2 runs active spawns 0 (respects max_concurrent_runs)
        ar2 = hub.run_automation(wave["id"])
        assert "spawned 0" in ar2["summary"]
        assert len(spawned_cmds) == 2

        # Close epic-1.1 -> unblocks epic-1.4 and frees 1 slot -> spawns epic-1.3
        r1 = app.state.store.list_runs(bead_id="epic-1.1")[0]
        hub.update_run(r1["id"], status="completed", outcome="done")
        bd.close_issue("epic-1.1")

        results = run_due_automations(
            app.state.store,
            bd_client=bd,
            hc_runner=hc.hub_runner,
            team_cli_runner=fake_team_cli,
            hub_machine="core:wave-core-1",
            identity_ctx=_local_identity(),
            wave_seen_state=app.state.ctx.wave_seen_state,
        )
        assert len(results) == 1
        assert "spawned 1" in results[0]["summary"]
        assert _parse_spawn_pos(spawned_cmds[-1])[1] == "epic-1.3"
        assert _parse_spawn_pos(spawned_cmds[-1])[0] == "coder"

        # Close epic-1.2 -> frees 1 slot -> spawns newly unblocked epic-1.4
        r2 = app.state.store.list_runs(bead_id="epic-1.2")[0]
        hub.update_run(r2["id"], status="completed", outcome="done")
        bd.close_issue("epic-1.2")

        results2 = run_due_automations(
            app.state.store,
            bd_client=bd,
            hc_runner=hc.hub_runner,
            team_cli_runner=fake_team_cli,
            hub_machine="core:wave-core-1",
            identity_ctx=_local_identity(),
            wave_seen_state=app.state.ctx.wave_seen_state,
        )
        assert len(results2) == 1
        assert _parse_spawn_pos(spawned_cmds[-1])[1] == "epic-1.4"
        assert all(_parse_spawn_pos(c)[1] != "other-99" for c in spawned_cmds)


def test_wave_opt_in_auto_merge_reports_ready_to_merge_and_refuses_wrong_target_branch(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-optin"
    _create_wt(repo, wt1, "bead/epic-3.1--111111", base_commit)
    (wt1 / "optin.py").write_text("ok = True\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "optin commit")

    # Checkout a DIFFERENT branch in repo to test wrong_target_branch refusal
    _git(repo, "checkout", "-b", "other-branch")

    hc = RealisticHcRunner(core_id="wave-core-1", core_name="wave-box")
    bd = _WaveFakeBd(
        issues=[
            {"id": "epic-3", "title": "Epic 3", "status": "open", "issue_type": "epic", "labels": []},
            {"id": "epic-3.1", "title": "Child 1", "status": "open", "parent_id": "epic-3", "labels": []},
        ]
    )

    app: Any = None

    def fake_team_cli(args: list[str]) -> dict[str, Any]:
        sep = args.index("--")
        agent_slug, bead_id = args[sep + 1], args[sep + 2]
        _, run_obj = app.state.store.create_run_intent(
            bead_id=bead_id,
            agent=agent_slug,
            machine="core:wave-core-1",
            repo=str(repo),
            worktree=str(wt1),
            branch="bead/epic-3.1--111111",
            base_commit=base_commit,
            base_branch="main",
            worktree_kept=True,
            terminal=f"core:wave-core-1/t-{bead_id}",
            is_temp=True,
        )
        app.state.store.adopt_starting_run(run_obj["id"], terminal=f"core:wave-core-1/t-{bead_id}")
        bd.issues[bead_id]["status"] = "in_progress"
        return {"run": run_obj, "terminal": run_obj["terminal"], "bead_id": bead_id}

    app = create_app(
        db_path=tmp_path / "wave_optin.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        team_cli_runner=fake_team_cli,
        max_concurrent_runs=2,
        discover_identity=True,
        start_scheduler=False,
    )

    with TestClient(app) as tc:
        hub = _AsgiHubTransport(tc, HUB_TOKEN)
        # Default auto_merge=False: wave spawns child, never merges even with passing verification
        wave = hub.create_wave_automation(
            "Opt-in Wave",
            epic_id="epic-3",
            merge_into="main",
            agent="coder",
            machine="core:wave-core-1",
            repo=str(repo),
        )
        assert wave["auto_merge"] is False

        ar1 = hub.run_automation(wave["id"])
        assert "spawned 1" in ar1["summary"]

        r1 = app.state.store.list_runs(bead_id="epic-3.1")[0]
        hub.update_run(r1["id"], status="completed", outcome="review")
        bd.add_label("epic-3.1", "stage:review")
        hub.create_handoff(
            bead_id="epic-3.1",
            run_id=r1["id"],
            agent="coder",
            outcome="review",
            verification={"cmd": "pytest -q", "exit_code": 0},
        )

        # Opt-out of auto-merge -> reports 'ready to merge', does not merge, does not close
        ar2 = hub.run_automation(wave["id"])
        assert "merged 0" in ar2["summary"]
        assert "ready to merge 1" in ar2["summary"]
        assert not (repo / "optin.py").exists()
        assert bd.issues["epic-3.1"]["status"] == "in_progress"

        # Enable auto_merge while repo is on 'other-branch' (not 'main') -> refuses with wrong_target_branch
        hub.update_automation(wave["id"], auto_merge=True)
        ar3 = hub.run_automation(wave["id"])
        assert "merged 0" in ar3["summary"]
        assert "wrong_target_branch" in ar3["summary"]
        assert not (repo / "optin.py").exists()
        assert bd.issues["epic-3.1"]["status"] == "in_progress"

        # Checkout exact target branch 'main' -> merge succeeds and closes epic-3.1
        _git(repo, "checkout", "main")
        ar4 = hub.run_automation(wave["id"])
        assert "merged 1" in ar4["summary"]
        assert (repo / "optin.py").exists()
        assert bd.issues["epic-3.1"]["status"] == "closed"


def test_wave_gates_merges_on_verification_and_wakes_lifespan_loop_on_close(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt1 = tmp_path / "wt-c1"
    _create_wt(repo, wt1, "bead/epic-2.1--111111", base_commit)
    (wt1 / "c1.py").write_text("done = True\n", encoding="utf-8")
    _git(wt1, "add", "-A")
    _git(wt1, "commit", "-m", "c1 commit")

    hc = RealisticHcRunner(core_id="wave-core-1", core_name="wave-box")
    bd = _WaveFakeBd(
        issues=[
            {"id": "epic-2", "title": "Epic 2", "status": "open", "issue_type": "epic", "labels": []},
            {"id": "epic-2.1", "title": "Child 1", "status": "open", "parent_id": "epic-2", "labels": []},
            {"id": "epic-2.2", "title": "Child 2", "status": "open", "parent_id": "epic-2", "labels": []},
        ],
        deps=[("epic-2.2", "epic-2.1")],
    )

    spawn_lock = threading.Lock()
    spawned_beads: list[str] = []
    app: Any = None

    def fake_team_cli(args: list[str]) -> dict[str, Any]:
        sep = args.index("--")
        agent_slug, bead_id = args[sep + 1], args[sep + 2]
        with spawn_lock:
            spawned_beads.append(bead_id)
        branch = "bead/epic-2.1--111111" if bead_id == "epic-2.1" else f"bead/{bead_id}--222222"
        wt = str(wt1) if bead_id == "epic-2.1" else ""
        _, run_obj = app.state.store.create_run_intent(
            bead_id=bead_id,
            agent=agent_slug,
            machine="core:wave-core-1",
            repo=str(repo),
            worktree=wt,
            branch=branch,
            base_commit=base_commit,
            base_branch="main",
            worktree_kept=bool(wt),
            terminal=f"core:wave-core-1/t-{bead_id}",
            is_temp=True,
        )
        app.state.store.adopt_starting_run(run_obj["id"], terminal=f"core:wave-core-1/t-{bead_id}")
        bd.issues[bead_id]["status"] = "in_progress"
        return {"run": run_obj, "terminal": run_obj["terminal"], "bead_id": bead_id}

    app = create_app(
        db_path=tmp_path / "wave_live.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        team_cli_runner=fake_team_cli,
        max_concurrent_runs=2,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=5.0,
        delivery_interval_sec=5.0,
    )

    with TestClient(app) as tc:
        hub = _AsgiHubTransport(tc, HUB_TOKEN)
        wave = hub.create_wave_automation(
            "Verified Wave",
            epic_id="epic-2",
            merge_into="main",
            auto_merge=True,
            agent="coder",
            machine="core:wave-core-1",
            repo=str(repo),
        )

        _wait_until(lambda: "epic-2.1" in spawned_beads, desc="initial wave spawn of epic-2.1")
        r1 = app.state.store.list_runs(bead_id="epic-2.1")[0]

        hub.update_run(r1["id"], status="completed", outcome="review")
        bd.add_label("epic-2.1", "stage:review")
        hub.create_handoff(
            bead_id="epic-2.1",
            run_id=r1["id"],
            agent="coder",
            outcome="review",
            verification={"cmd": "pytest -q", "exit_code": 1},
        )

        _wait_until(
            lambda: any("gated 1" in str(ar.get("summary") or "") for ar in hub.list_automation_runs(wave["id"])),
            desc="wave gating unverified merge",
        )
        assert not (repo / "c1.py").exists()
        assert bd.issues["epic-2.1"]["status"] == "in_progress"
        assert "epic-2.2" not in spawned_beads

        hub.create_handoff(
            bead_id="epic-2.1",
            run_id=r1["id"],
            agent="coder",
            outcome="review",
            verification={"cmd": "pytest -q", "exit_code": 0},
        )

        _wait_until(
            lambda: (
                (repo / "c1.py").exists()
                and bd.issues["epic-2.1"]["status"] == "closed"
                and "epic-2.2" in spawned_beads
            ),
            desc="wave merging verified c1, closing epic-2.1, and spawning epic-2.2",
        )
        assert "stage:review" not in (bd.issues["epic-2.1"].get("labels") or ())


def test_merge_require_verification_gate_blocks_unverified_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    base_commit = _git(repo, "rev-parse", "HEAD")

    wt = tmp_path / "wt-req"
    _create_wt(repo, wt, "bead/b-req--111111", base_commit)
    (wt / "verified.py").write_text("v = 1\n", encoding="utf-8")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-m", "work")

    app = create_app(
        db_path=tmp_path / "merge_gate.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:wave-core-1",
        start_scheduler=False,
    )
    monkeypatch.setattr("herdr_team.commands.merge.discover_identity_context", lambda **_kw: _local_identity())

    with TestClient(app) as tc:
        hub = _AsgiHubTransport(tc, HUB_TOKEN)
        _, run_obj = app.state.store.create_run_intent(
            bead_id="b-req",
            agent="coder",
            machine="core:wave-core-1",
            repo=str(repo),
            worktree=str(wt),
            branch="bead/b-req--111111",
            base_commit=base_commit,
            base_branch="main",
            worktree_kept=True,
            is_temp=True,
        )
        hub.update_run(run_obj["id"], status="completed", outcome="review")

        preview = merge_run(
            target_id="b-req",
            hub_client=hub,
            dry_run=True,
            require_verification=True,
            identity_ctx=_local_identity(),
        )
        assert preview["can_merge"] is False
        assert any(b["code"] == "verification_required" for b in preview["blockers"])

        with pytest.raises(cli.CliError) as exc:
            merge_run(
                target_id="b-req",
                hub_client=hub,
                dry_run=False,
                require_verification=True,
                identity_ctx=_local_identity(),
            )
        assert exc.value.payload["error"] == "verification_required"
        assert not (repo / "verified.py").exists()

        hub.create_handoff(
            bead_id="b-req",
            run_id=run_obj["id"],
            agent="coder",
            outcome="review",
            verification={"cmd": "pytest -q", "exit_code": 0},
        )
        rc = cli.main(
            ["merge", "b-req", "--require-verification", "--json"],
            cfg=TeamConfig(),
            hub_client=hub,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["merged"] is True
        assert (repo / "verified.py").exists()
