"""Regression and static invariant tests for PR-W2-HUB (INV-HUB-06..11, INV-HUB-20, INV-HUB-21)."""

from __future__ import annotations

import ast
import os
import re
import struct
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.core.errors import _Conflict
from herdr_team.hub import _roster_watch
from herdr_team.hub._bd_ops import list_issues_filtered
from herdr_team.hub._reconciler_bead_notices import poll_and_notify_bead_notices
from herdr_team.hub._reconciler_exit_and_lead import _is_terminal_shell_or_dead
from herdr_team.hub._reconciler_post_merge import (
    _build_post_merge_lead_notice,
    reconcile_closed_beads_post_merge,
)
from herdr_team.hub._reconciler_starting import enrich_lead_run_labels
from herdr_team.hub._reconciler_watchdog_helpers import ReconcileTick
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.wave import run_wave_automation, wave_has_pending_work
from herdr_team.hub_server import create_app
from herdr_team.terminals import SHELL_AGENTS, TerminalIndex
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers, _snap_with_terms

REPO_ROOT = Path(__file__).resolve().parents[1]
HUB_DIR = REPO_ROOT / "src" / "herdr_team" / "hub"


# ---------------------------------------------------------------------------
# Static Hub Hygiene & Encapsulation Guards (INV-HUB-08, 09, 10, 11)
# ---------------------------------------------------------------------------


def test_no_pragma_table_info_in_hub_stores() -> None:
    offenders: list[str] = []
    for path in sorted(HUB_DIR.glob("*.py")):
        if path.name.startswith("_migrations"):
            continue
        text = path.read_text(encoding="utf-8")
        if "PRAGMA table_info" in text:
            offenders.append(path.name)
    assert offenders == [], f"Unexpected PRAGMA table_info in: {offenders}"


def test_no_except_typeerror_in_hub_bd_callers() -> None:
    bd_methods = {
        "get_issue",
        "list_issues",
        "list_ready",
        "close_issue",
        "query_issues",
        "release_issue",
        "add_label",
        "remove_label",
        "add_comment",
        "update_issue",
        "claim_issue",
    }
    offenders: list[str] = []
    for path in sorted(HUB_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            has_typeerror = False
            for handler in node.handlers:
                names: set[str] = set()
                if isinstance(handler.type, ast.Name):
                    names.add(handler.type.id)
                elif isinstance(handler.type, ast.Tuple):
                    names.update(e.id for e in handler.type.elts if isinstance(e, ast.Name))
                if "TypeError" in names:
                    has_typeerror = True
                    break
            if not has_typeerror:
                continue
            for sub in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                if not isinstance(sub, ast.Call):
                    continue
                if isinstance(sub.func, ast.Attribute) and sub.func.attr in bd_methods:
                    offenders.append(f"{path.name}:{node.lineno} ({sub.func.attr})")
                elif isinstance(sub.func, ast.Name) and (
                    sub.func.id in bd_methods or (path.name == "_bd_ops.py" and sub.func.id == "fn")
                ):
                    offenders.append(f"{path.name}:{node.lineno} ({sub.func.id})")
    assert offenders == [], f"Unexpected except TypeError around bd_client calls in hub: {offenders}"


def test_no_reconciler_raw_db_or_hub_client_or_ctx_private_leaks() -> None:
    reconciler_files = sorted(HUB_DIR.glob("_reconciler*.py")) + [HUB_DIR / "reconciler.py"]
    for path in reconciler_files:
        text = path.read_text(encoding="utf-8")
        assert ".db.conn" not in text, f"{path.name} accesses .db.conn directly"
        assert ".db.lock" not in text, f"{path.name} accesses .db.lock directly"
        assert "def _SHELL_AGENTS" not in text and "_SHELL_AGENTS:" not in text and "_SHELL_AGENTS =" not in text
        for literal in ('"stage:failed"', '"stage:needs-human"', '"stage:review"'):
            assert literal not in text, f"{path.name} hardcodes stage label {literal}"

    for path in sorted((HUB_DIR / "routes").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert re.search(r"\bctx\._[A-Za-z]", text) is None, f"{path.name} accesses private ctx._ attribute"

    for path in sorted(HUB_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "hub_client" not in text, f"{path.relative_to(HUB_DIR)} imports hub_client"

    pm_text = (HUB_DIR / "_reconciler_post_merge.py").read_text(encoding="utf-8")
    assert "type: ignore[attr-defined]" not in pm_text
    assert "_last_post_merge_scan_dt" not in pm_text


def test_create_webhook_event_removed() -> None:
    from herdr_team.hub.store_webhook_events import WebhookEventsRepo

    assert not hasattr(HubStore, "create_webhook_event")
    assert not hasattr(WebhookEventsRepo, "create_webhook_event")


# ---------------------------------------------------------------------------
# INV-HUB-06 (F-057): Directory-identity-bound watch handles
# ---------------------------------------------------------------------------


def test_roster_watch_rearms_after_directory_replacement(tmp_path: Path) -> None:
    watch_dir = tmp_path / "agents"
    watch_dir.mkdir()
    (watch_dir / "a.md").write_text("---\nslug: a\n---\n", encoding="utf-8")

    watcher = _roster_watch.RosterWatcher([watch_dir])
    try:
        watcher.sync({})
        assert watcher.has_changes() is False or watcher._backend == "fallback"

        old_dir = tmp_path / "agents_old"
        watch_dir.rename(old_dir)
        watch_dir.mkdir()
        watcher.has_changes()
        watcher.sync({})

        time.sleep(0.02)
        (watch_dir / "b.md").write_text("---\nslug: b\n---\n", encoding="utf-8")
        assert watcher.has_changes() is True
    finally:
        watcher.close()


def test_roster_watch_inotify_unpacks_drop_events_and_rebinds_inode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch_dir = tmp_path / "agents"
    watch_dir.mkdir()

    watcher = _roster_watch.RosterWatcher([])
    watcher._backend = "inotify"
    watcher._dirs = (watch_dir,)
    watcher._armed = True
    watcher._state["ifd"] = 99
    old_id = _roster_watch._dir_identity(watch_dir)
    assert old_id is not None
    watcher._state["inotify_watches"] = {watch_dir: (7, old_id)}
    watcher._state["inotify_buf"] = bytearray()

    ev_bytes = struct.pack("iIII", 7, _roster_watch._IN_MOVE_SELF | _roster_watch._IN_IGNORED, 0, 0)
    reads = [ev_bytes, BlockingIOError()]

    def _fake_read(fd: int, n: int) -> bytes:
        assert fd == 99 and n == 4096
        item = reads.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(os, "read", _fake_read)
    assert watcher.has_changes() is True
    assert watcher._state["inotify_watches"] == {}
    assert watcher._armed is False

    # Re-arming via _sync_inotify tracks new inode and removes stale watch on replacement.
    calls: list[tuple[str, Any]] = []

    class _FakeLibc:
        def inotify_rm_watch(self, ifd: int, wd: int) -> int:
            calls.append(("rm", wd))
            return 0

        def inotify_add_watch(self, ifd: int, path_b: bytes, mask: int) -> int:
            calls.append(("add", path_b))
            return 11

    watcher._libc = _FakeLibc()
    watcher._sync_inotify([watch_dir])
    assert watcher._state["inotify_watches"] == {watch_dir: (11, old_id)}

    watch_dir.rename(tmp_path / "agents_old")
    watch_dir.mkdir()
    new_id = _roster_watch._dir_identity(watch_dir)
    assert new_id is not None and new_id != old_id
    watcher._sync_inotify([watch_dir])
    assert ("rm", 11) in calls
    assert watcher._state["inotify_watches"][watch_dir] == (11, new_id)


def test_roster_watch_win32_rearms_on_dir_identity_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch_dir = tmp_path / "agents"
    watch_dir.mkdir()
    old_id = _roster_watch._dir_identity(watch_dir)
    assert old_id is not None

    closed: list[int] = []
    next_h = [101]

    class _FakeK32:
        def WaitForSingleObject(self, handle: int, ms: int) -> int:
            return _roster_watch._WAIT_TIMEOUT

        def FindCloseChangeNotification(self, handle: int) -> int:
            closed.append(handle)
            return 1

        def FindFirstChangeNotificationW(self, path_s: str, sub: int, mask: int) -> int:
            h = next_h[0]
            next_h[0] += 1
            return h

    watcher = _roster_watch.RosterWatcher([])
    watcher._backend = "win32"
    watcher._dirs = (watch_dir,)
    watcher._libc = _FakeK32()
    watcher._state["k32"] = watcher._libc
    monkeypatch.setattr(_roster_watch, "_run_win32_irp", lambda fn: fn())

    watcher.sync({})
    assert watcher._state["win_watches"] == {watch_dir: (101, old_id)}

    watch_dir.rename(tmp_path / "agents_old")
    watch_dir.mkdir()
    new_id = _roster_watch._dir_identity(watch_dir)
    assert new_id is not None and new_id != old_id
    assert watcher.has_changes() is True
    assert closed == [101]
    watcher.sync({})
    assert watcher._state["win_watches"] == {watch_dir: (102, new_id)}


# ---------------------------------------------------------------------------
# INV-HUB-07 (F-062): Wave memoization key includes (auto_merge, merge_into) + eviction
# ---------------------------------------------------------------------------


def test_wave_seen_state_tracks_merge_policy_and_evicts_on_patch_delete(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "wave.db", hub_token=HUB_TOKEN, start_scheduler=False)
    store: HubStore = app.state.store
    with _asgi_client(app) as client:
        auto = store.create_automation(
            name="wave-pol",
            kind="wave",
            epic_id="ep-1",
            auto_merge=False,
            merge_into="main",
        )
        store.update_automation(auto["id"], {"last_run_at": "2026-06-01T00:00:00+00:00"})
        auto = store.get_automation(auto["id"])
        assert auto is not None

        _, run = store.create_run_intent(
            bead_id="ep-1.1",
            agent="coder",
            machine="local",
            repo=str(tmp_path),
            branch="bead/ep-1.1",
        )
        store.update_run(run["id"], {"status": "completed", "outcome": "review"})
        store.create_handoff(
            run_id=run["id"],
            bead_id="ep-1.1",
            outcome="review",
            next_step="merge",
            verification={"cmd": "pytest", "exit_code": 0},
        )

        class _WaveBd:
            def get_issue(self, bid: str, **_: Any) -> dict[str, Any]:
                return {"id": bid, "status": "open", "labels": []}

            def list_issues(self, **_: Any) -> list[dict[str, Any]]:
                return [{"id": "ep-1.1", "parent_id": "ep-1", "status": "open", "labels": []}]

            def list_ready(self, **_: Any) -> list[dict[str, Any]]:
                return []

            def close_issue(self, bid: str, **_: Any) -> dict[str, Any]:
                return {"id": bid, "status": "closed"}

        seen = app.state.ctx.wave_seen_state
        bd = _WaveBd()
        res = run_wave_automation(
            store,
            auto,
            bd_client=bd,
            team_cli_runner=lambda _: {},
            seen_state=seen,
        )
        assert len(res["ready_to_merge"]) == 1
        assert wave_has_pending_work(store, auto, bd_client=bd, seen_state=seen) is False

        # Changing auto_merge or merge_into invalidates the signature without clearing seen_state.
        toggled = {**auto, "auto_merge": True}
        assert wave_has_pending_work(store, toggled, bd_client=bd, seen_state=seen) is True
        retarg = {**auto, "merge_into": "release"}
        assert wave_has_pending_work(store, retarg, bd_client=bd, seen_state=seen) is True

        # PATCH /automations/{aid} evicts cached seen_state.
        assert auto["id"] in seen
        r_patch = client.patch(
            f"/automations/{auto['id']}",
            json={"auto_merge": True},
            headers=_auth_headers(),
        )
        assert r_patch.status_code == 200
        assert auto["id"] not in seen

        # DELETE /automations/{aid} also evicts cached seen_state.
        seen[auto["id"]] = {}
        r_del = client.delete(f"/automations/{auto['id']}", headers=_auth_headers())
        assert r_del.status_code == 200
        assert auto["id"] not in seen


# ---------------------------------------------------------------------------
# INV-HUB-08 (F-052, F-053, F-112) & INV-HUB-09 (F-054)
# ---------------------------------------------------------------------------


def test_bead_notice_unrelated_label_edit_skips_hc_ls(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "notices.db")
    try:
        t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        issues = [
            {
                "id": "bd-1",
                "title": "Task",
                "status": "open",
                "labels": ["project:alpha", "area:ui"],
                "comment_count": 0,
                "updated_at": "2026-06-01T12:00:00+00:00",
            }
        ]

        class _Bd:
            def list_issues(self, **_: Any) -> list[dict[str, Any]]:
                return [dict(it) for it in issues]

        hc_calls: list[list[str]] = []

        def _hc(args: list[str]) -> dict[str, Any]:
            hc_calls.append(list(args))
            return {"terminals": []}

        idx = TerminalIndex.from_snapshot({"terminals": [{"address": "t1", "state": "live"}]})
        active = [{"id": "r1", "machine": "local", "terminal": "t1", "status": "running", "project": "alpha"}]

        # Initial baseline poll
        poll_and_notify_bead_notices(
            store, bd_client=_Bd(), all_active_runs=active, index=idx, hc_runner=_hc, now_dt=t0, poll_interval_sec=0
        )
        # Unrelated label edit ("area:ui" -> "area:api") must NOT query hc ls --label team.lead=1
        issues[0] = {
            **issues[0],
            "labels": ["project:alpha", "area:api"],
            "updated_at": "2026-06-01T12:01:00+00:00",
        }
        hc_calls.clear()
        poll_and_notify_bead_notices(
            store,
            bd_client=_Bd(),
            all_active_runs=active,
            index=idx,
            hc_runner=_hc,
            now_dt=t0 + timedelta(seconds=60),
            poll_interval_sec=0,
        )
        assert hc_calls == []
        _, fps = store.get_bead_watch_state()
        assert fps["bd-1"]["labels"] == ["area:api", "project:alpha"]
    finally:
        store.close()


def test_shell_agents_and_case_insensitive_lead_role_enrichment(tmp_path: Path) -> None:
    assert "dash" in SHELL_AGENTS and "ksh" in SHELL_AGENTS
    assert _is_terminal_shell_or_dead({"state": "live", "agent": "dash"}) is True
    assert _is_terminal_shell_or_dead({"state": "live", "agent": "ksh"}) is True

    store = HubStore(tmp_path / "roles.db")
    try:
        store.create_run_intent(bead_id="", agent="lead-bot", machine="local", terminal="t1", is_temp=False)
        snap = {"terminals": [{"address": "t1", "state": "live"}]}

        def _fake_hc(args: list[str]) -> dict[str, Any]:
            if "--label" in args and args[args.index("--label") + 1] == "team.role=Orchestrator":
                return {"terminals": [{"address": "t1", "state": "live", "labels": {"team.role": "Orchestrator"}}]}
            return {"terminals": []}

        enriched = enrich_lead_run_labels(store, snap, _fake_hc)
        assert enriched["terminals"][0]["labels"]["team.role"] == "Orchestrator"
    finally:
        store.close()


def test_bd_ops_propagates_internal_typeerror() -> None:
    class _BrokenBd:
        def list_issues(self, *, all_issues: bool = False, status: str | None = None, limit: int = 100) -> Any:
            raise TypeError("malformed items inside bd_client")

    with pytest.raises(TypeError, match="malformed items inside bd_client"):
        list_issues_filtered(_BrokenBd(), all_issues=True, status="closed", limit=500)


# ---------------------------------------------------------------------------
# INV-HUB-10 (F-055): Post-merge scan throttle persists across reopen
# ---------------------------------------------------------------------------


def test_post_merge_scan_throttle_persists_across_store_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "pm.db"
    t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    class _DummyBd:
        def __init__(self) -> None:
            self.calls = 0

        def list_issues(self, **_: Any) -> list[dict[str, Any]]:
            self.calls += 1
            return []

    def _make_tick(store: HubStore, now_dt: datetime, bd: _DummyBd) -> ReconcileTick:
        return ReconcileTick(
            store=store,
            index=TerminalIndex.from_snapshot({"terminals": []}),
            hub_machine="local",
            local_machine="local",
            visible_machines={"local"},
            complete_machines=None,
            reconcilable_machines={"local"},
            all_active_runs=[],
            now_dt=now_dt,
            now_iso=now_dt.isoformat(),
            idle_watchdog_sec=0,
            working_watchdog_sec=0,
            loop_watchdog_count=0,
            stall_watchdog_sec=0,
            stall_auto_interrupt=False,
            bead_lease_sec=0,
            breaker_interrupt_sec=0,
            breaker_release_sec=0,
            starting_timeout_sec=90.0,
            running_grace_sec=15.0,
            crash_rearm_cooldown_sec=120.0,
            bd_client=bd,
        )

    store1 = HubStore(db_path)
    try:
        reconcile_closed_beads_post_merge(_make_tick(store1, t0, _DummyBd()), post_merge_interval_sec=600.0)
        assert store1.get_setting("last_post_merge_scan_at") is not None
    finally:
        store1.close()

    store2 = HubStore(db_path)
    try:
        raw = store2.get_setting("last_post_merge_scan_at")
        assert raw is not None
        reconcile_closed_beads_post_merge(
            _make_tick(store2, t0 + timedelta(seconds=120), _DummyBd()),
            post_merge_interval_sec=600.0,
        )
        assert store2.get_setting("last_post_merge_scan_at") == raw
    finally:
        store2.close()


# ---------------------------------------------------------------------------
# INV-HUB-20 (C-014, C-019, C-020, C-052)
# ---------------------------------------------------------------------------


def test_api_contracts_merge_mismatch_bool_multi_reserved_slug_and_repair_conflicts(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    app = create_app(
        db_path=tmp_path / "contracts.db",
        hub_token=HUB_TOKEN,
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    with _asgi_client(app) as client:
        # C-014: conflicting run_id + bead_id returns 400
        _, run_a = store.create_run_intent(
            bead_id="bead-A",
            agent="coder",
            machine="local",
            repo=str(tmp_path),
            branch="bead/A",
        )
        r_mq = client.post(
            "/merge-queue",
            json={"run_id": run_a["id"], "bead_id": "bead-B", "close_on_merge": True},
            headers=_auth_headers(),
        )
        assert r_mq.status_code == 400
        assert "merge_identifier_mismatch" in r_mq.json()["detail"]

        # C-019: multi="false" is strictly rejected via _parse_bool (never bool("false") == True)
        r_q_bad = client.post(
            "/questions",
            json={"bead_id": "bd-q", "question": "Pick one?", "options": ["a", "b"], "multi": "false"},
            headers=_auth_headers(),
        )
        assert r_q_bad.status_code == 400
        assert "multi_must_be_bool" in r_q_bad.json()["detail"]
        r_q_ok = client.post(
            "/questions",
            json={"bead_id": "bd-q", "question": "Pick one?", "options": ["a", "b"], "multi": False},
            headers=_auth_headers(),
        )
        assert r_q_ok.status_code == 201
        assert r_q_ok.json()["multi"] is False

        # C-020: static route slug is reserved on PUT/DELETE/import-roomodes while GET still works
        assert client.get("/agents/export-roomodes", headers=_auth_headers()).status_code == 200
        r_put = client.put(
            "/agents/export-roomodes",
            json={"name": "Bad", "harness": "claude", "model": "sonnet"},
            headers=_auth_headers(),
        )
        assert r_put.status_code == 400
        assert "reserved_agent_slug" in r_put.json()["detail"]
        assert client.delete("/agents/export-roomodes", headers=_auth_headers()).status_code == 400
        roomodes_yaml = (
            "customModes:\n"
            "  - slug: valid-peer\n"
            "    name: Valid Peer\n"
            "    roleDefinition: Helper\n"
            "    groups: [read]\n"
            "  - slug: export-roomodes\n"
            "    name: Shadow\n"
            "    roleDefinition: Shadow\n"
            "    groups: [read]\n"
        )
        r_imp = client.post(
            "/agents/import-roomodes",
            json={"yaml": roomodes_yaml},
            headers=_auth_headers(),
        )
        assert r_imp.status_code == 400
        assert "reserved_agent_slug" in r_imp.json()["detail"]
        assert not (agents_dir / "export-roomodes.md").exists()
        assert not (agents_dir / "valid-peer.md").exists()

        # C-052: duplicate conflicting repair mappings fail preflight and raise 409 on apply
        conflicting_mappings = [
            {
                "entity_type": "runs",
                "row_id": run_a["id"],
                "field": "machine",
                "expected_old_value": "local",
                "replacement": "core:A",
                "evidence": "first",
            },
            {
                "entity_type": "runs",
                "row_id": run_a["id"],
                "field": "machine",
                "expected_old_value": "local",
                "replacement": "core:B",
                "evidence": "second",
            },
        ]
        prev = store.preview_identity_repairs(conflicting_mappings)
        assert prev["conflict"] == 1
        with pytest.raises(_Conflict, match="repair_conflict"):
            store.apply_identity_repairs(conflicting_mappings)


# ---------------------------------------------------------------------------
# INV-HUB-21 (C-054, C-055)
# ---------------------------------------------------------------------------


def test_bead_notice_cursor_holds_back_on_partial_comment_fetch_failure(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "cursor.db")
    try:
        t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        issues = [
            {
                "id": "bd-A",
                "title": "A",
                "status": "open",
                "labels": ["project:alpha"],
                "comment_count": 0,
                "updated_at": "2026-06-01T12:00:00+00:00",
            },
            {
                "id": "bd-B",
                "title": "B",
                "status": "open",
                "labels": ["project:alpha"],
                "comment_count": 0,
                "updated_at": "2026-06-01T12:00:00+00:00",
            },
        ]
        fail_a = [True]

        class _PartialBd:
            def list_issues(self, **_: Any) -> list[dict[str, Any]]:
                return [dict(it) for it in issues]

            def get_issue(self, bid: str, **_: Any) -> dict[str, Any]:
                if bid == "bd-A" and fail_a[0]:
                    raise RuntimeError("transient 503")
                return {
                    "id": bid,
                    "comments": [{"id": "c1", "author": "human", "text": "Please check this"}],
                }

        idx = TerminalIndex.from_snapshot(
            {"terminals": [{"address": "t1", "state": "live", "labels": {"team.lead": "1", "team.project": "alpha"}}]}
        )
        active = [{"id": "r1", "machine": "local", "terminal": "t1", "status": "running", "project": "alpha"}]

        poll_and_notify_bead_notices(
            store, bd_client=_PartialBd(), all_active_runs=active, index=idx, now_dt=t0, poll_interval_sec=0
        )

        # A fails at T1=12:05, B succeeds at T2=12:10 -> cursor must stay strictly < T1.
        issues[0] = {**issues[0], "comment_count": 1, "updated_at": "2026-06-01T12:05:00+00:00"}
        issues[1] = {**issues[1], "updated_at": "2026-06-01T12:10:00+00:00"}
        poll_and_notify_bead_notices(
            store,
            bd_client=_PartialBd(),
            all_active_runs=active,
            index=idx,
            now_dt=t0 + timedelta(seconds=60),
            poll_interval_sec=0,
            batch_window_sec=0,
        )
        cur_after_fail, fps_after_fail = store.get_bead_watch_state()
        assert cur_after_fail["cursor_updated_at"] < "2026-06-01T12:05:00+00:00"
        assert fps_after_fail["bd-A"]["comment_count"] == 0

        # Next poll succeeds -> A's comment notice is emitted and cursor advances to T2.
        fail_a[0] = False
        flushed = poll_and_notify_bead_notices(
            store,
            bd_client=_PartialBd(),
            all_active_runs=active,
            index=idx,
            now_dt=t0 + timedelta(seconds=120),
            poll_interval_sec=0,
            batch_window_sec=0,
        )
        assert len(flushed) == 1
        msg = store.get_message(flushed[0]["message_id"])
        assert msg is not None
        assert "Please check this" in msg["body"]
        cur_after_ok, _ = store.get_bead_watch_state()
        assert cur_after_ok["cursor_updated_at"] == "2026-06-01T12:10:00+00:00"
    finally:
        store.close()


def test_post_merge_lead_notice_does_not_cross_project_on_shared_repo(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "proj.db")
    try:
        shared_repo = str(tmp_path / "shared-repo")
        idx = TerminalIndex.from_snapshot(
            _snap_with_terms(
                [
                    {"address": "lead-a", "state": "live", "status": "idle"},
                    {"address": "lead-b", "state": "live", "status": "idle"},
                ]
            )
        )
        active = [
            {"id": "rb", "project": "proj-b", "repo": shared_repo, "machine": "local", "lead_addr": "lead-b"},
            {"id": "ra", "project": "proj-a", "repo": shared_repo, "machine": "local", "lead_addr": "lead-a"},
        ]
        notice = _build_post_merge_lead_notice(
            store,
            bead_id="bd-a1",
            body_text="Unmerged commit warning",
            matched_run=None,
            matched_mq=None,
            project="proj-a",
            norm_repo=shared_repo,
            recent_runs=[],
            all_active_runs=active,
            hub_machine="local",
            local_machine="local",
            index=idx,
            identity_ctx=None,
        )
        assert notice is not None
        assert notice["to_addr"] == "lead-a"
    finally:
        store.close()
