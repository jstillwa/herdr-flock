"""Regression tests for hub connection performance, caching, indexes, and reconciler cleanup."""

from __future__ import annotations

import inspect
import json
import sqlite3
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from herdr_team import herdr, hub_server
from herdr_team.hub import (
    _reconciler_exit_and_lead,
    _reconciler_watchdog_helpers,
    _reconciler_watchdog_silence,
    migrations,
    reconciler,
)
from herdr_team.hub.app import create_app
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.runtime import HubOptions
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubError
from tests._hc_fixtures import RealisticHcRunner
from tests._hub_fixtures import HUB_TOKEN, IdentityHcRunner, _asgi_client, _auth_headers


class _CountingBdClient:
    def __init__(self, issues: list[dict[str, Any]], ready_ids: set[str] | None = None) -> None:
        self.issues = [dict(item) for item in issues]
        self.ready_ids = set(ready_ids or ())
        self.list_issues_calls = 0
        self.list_ready_calls = 0
        self.fail = False

    def list_issues(self, all_issues: bool = True, **_: Any) -> list[dict[str, Any]]:
        del all_issues
        self.list_issues_calls += 1
        if self.fail:
            raise TimeoutError("bd serve timed out")
        return [dict(item) for item in self.issues]

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        self.list_ready_calls += 1
        if self.fail:
            raise TimeoutError("bd serve timed out")
        return [dict(item) for item in self.issues if item.get("id") in self.ready_ids]


def test_hub_server_main_passes_keep_alive_65_to_uvicorn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tok_file = tmp_path / "hub-token"
    tok_file.write_text(HUB_TOKEN, encoding="utf-8")
    monkeypatch.setenv("HERDR_TEAM_HUB_TOKEN_FILE", str(tok_file))
    monkeypatch.setenv("HERDR_TEAM_DB_PATH", str(tmp_path / "srv.db"))

    runner = IdentityHcRunner(
        server_status={"core": {"id": "H-keepalive", "name": "hub-box"}},
        machine_ls={"machines": []},
    )
    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: Any, **kwargs: Any) -> None:
        captured["app"] = app
        captured["kwargs"] = kwargs
        app.state.store.close()

    monkeypatch.setattr(hub_server.uvicorn, "run", fake_uvicorn_run)
    hub_server.main(["--host", "127.0.0.1", "--port", "9421"], hc_runner=runner, run_server=True)
    assert captured["kwargs"]["timeout_keep_alive"] == 65
    assert captured["kwargs"]["timeout_graceful_shutdown"] == 2


def test_hub_database_revision_read_is_lock_free(tmp_path: Path) -> None:
    db = HubDatabase(tmp_path / "rev.db")
    try:
        expected = db.revision
        read_result: list[int] = []
        done = threading.Event()

        def _reader() -> None:
            read_result.append(db.revision)
            done.set()

        with db.lock:
            t = threading.Thread(target=_reader, daemon=True)
            t.start()
            assert done.wait(timeout=0.5), "HubDatabase.revision blocked on db.lock"
            t.join(timeout=0.5)
        assert read_result == [expected]
    finally:
        db.close()

    mem_db = HubDatabase(":memory:")
    try:
        assert mem_db.revision > 0
    finally:
        mem_db.close()


def test_snapshot_304_skips_bd_and_locks_and_200_releases_locks_before_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bd = _CountingBdClient(
        issues=[{"id": "bd-1", "title": "Task", "status": "open", "assignee": "", "labels": []}],
        ready_ids={"bd-1"},
    )
    app = create_app(
        db_path=tmp_path / "snap_perf.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        start_scheduler=False,
    )
    ctx = app.state.ctx
    assert ctx.has_fresh_bd_snapshot() is False

    lock_states_during_sqlite: list[tuple[bool, bool]] = []
    orig_snapshot_state = ctx.store.snapshot_state

    def _spy_snapshot_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        lock_states_during_sqlite.append((ctx.snapshot_lock.locked(), ctx.activity_lock.locked()))
        return orig_snapshot_state(*args, **kwargs)

    monkeypatch.setattr(ctx.store, "snapshot_state", _spy_snapshot_state)

    with _asgi_client(app) as client:
        r1 = client.get("/snapshot", headers=_auth_headers())
        assert r1.status_code == 200
        etag = r1.headers["etag"]
        assert bd.list_issues_calls == 1
        assert bd.list_ready_calls == 1
        assert ctx.has_fresh_bd_snapshot() is True
        # INV-HUB-17 / C-013: snapshot_lock stays held across store.snapshot_state()
        # for atomic roster+ETag capture; activity_lock is released before SQLite.
        assert lock_states_during_sqlite == [(True, False)]

        # 304 fast path must not hit bd serve or block on activity_lock / db.lock.
        result_box: list[int] = []
        done = threading.Event()

        def _poll_304() -> None:
            resp = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": etag})
            result_box.append(resp.status_code)
            done.set()

        with ctx.activity_lock, ctx.store.db.lock:
            t = threading.Thread(target=_poll_304, daemon=True)
            t.start()
            assert done.wait(timeout=1.0), "GET /snapshot 304 blocked on activity_lock or db.lock"
            t.join(timeout=1.0)

        assert result_box == [304]
        assert bd.list_issues_calls == 1
        assert bd.list_ready_calls == 1

        # Fresh fetch_bd_snapshot_data hits TTL cache; force=True bypasses it; timeout falls back to cache.
        beads_cached, ready_cached, _ = ctx.fetch_bd_snapshot_data()
        assert [b["id"] for b in beads_cached] == ["bd-1"]
        assert ready_cached == {"bd-1"}
        assert bd.list_issues_calls == 1

        bd.fail = True
        beads_fallback, ready_fallback, ok_fallback = ctx.fetch_bd_snapshot_data(force=True)
        assert ok_fallback is False
        assert bd.list_issues_calls == 2
        assert [b["id"] for b in beads_fallback] == ["bd-1"]
        assert ready_fallback == {"bd-1"}


def test_identity_bindings_ttl_cache_and_runner_swap(tmp_path: Path) -> None:
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        machines=[{"id": "worker-1", "name": "box-1", "state": "connected"}],
        terminals=[{"address": "t1", "state": "live", "status": "idle"}],
    )
    status_calls = 0
    machine_calls = 0

    def counting_runner(args: list[str]) -> dict[str, Any]:
        nonlocal status_calls, machine_calls
        if args[:2] == ["server", "status"]:
            status_calls += 1
        elif args[:2] == ["machine", "ls"]:
            machine_calls += 1
        return hc.hub_runner(args)

    app = create_app(
        db_path=tmp_path / "id_ttl.db",
        hub_token=HUB_TOKEN,
        hc_runner=counting_runner,
        discover_identity=True,
        start_scheduler=False,
    )
    try:
        ctx = app.state.ctx
        assert ctx.identity_ttl_sec == 60.0
        # Initial create_app discovery ran once; polling terminal snapshots within TTL reuses cache.
        initial_status = status_calls
        initial_machine = machine_calls

        ctx.poll_terminal_snapshot()
        ctx.poll_terminal_snapshot()
        assert status_calls == initial_status
        assert machine_calls == initial_machine

        # force=True bypasses TTL and refreshes immediately.
        ctx.refresh_identity_bindings(force=True)
        assert status_calls == initial_status + 1
        assert machine_calls == initial_machine + 1

        # Swapping hc_runner invalidates cached bindings so mock swaps in tests still take effect.
        hc2 = RealisticHcRunner(
            core_id="hub-core-1",
            core_name="hub-box",
            machines=[{"id": "worker-1", "name": "box-renamed", "state": "connected"}],
        )
        ctx.hc_runner = hc2.hub_runner
        refreshed = ctx.refresh_identity_bindings()
        assert refreshed is not None
        assert refreshed.route_for_machine("core:worker-1") == "box-renamed"
    finally:
        app.state.store.close()


def test_sse_heartbeat_default_is_15_seconds(tmp_path: Path) -> None:
    assert HubOptions().sse_heartbeat_sec == 15.0
    app = create_app(db_path=tmp_path / "hb.db", hub_token=HUB_TOKEN, start_scheduler=False)
    try:
        assert app.state.ctx.sse_heartbeat_sec == 15.0
    finally:
        app.state.store.close()


def test_migration_snapshot_indexes_created_and_used(tmp_path: Path) -> None:
    db_path = tmp_path / "snap_idx.db"
    store = HubStore(db_path)
    expected_indexes = {
        "idx_handoffs_created",
        "idx_copilot_proposals_created",
        "idx_bead_leases_status_updated",
        "idx_merge_queue_updated",
        "idx_runbook_runs_created",
    }
    try:
        indexes = {
            str(r[0]) for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert expected_indexes.issubset(indexes)

        queries = [
            "SELECT * FROM handoffs ORDER BY created_at DESC LIMIT 200",
            "SELECT * FROM copilot_proposals ORDER BY created_at DESC LIMIT 200",
            "SELECT * FROM bead_leases WHERE status = 'active' ORDER BY updated_at DESC",
            "SELECT * FROM merge_queue ORDER BY updated_at DESC LIMIT 200",
            "SELECT * FROM runbook_runs ORDER BY created_at DESC LIMIT 100",
        ]
        for sql in queries:
            plan = store._conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            details = " ".join(str(row["detail"]) for row in plan)
            assert "USING INDEX" in details or "USING COVERING INDEX" in details, f"{sql} -> {details}"
    finally:
        store.close()

    # Verify upgrade from pre-v36 existing DB applies indexes cleanly and idempotently.
    conn = sqlite3.connect(str(db_path))
    for idx_name in expected_indexes:
        conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
    conn.execute("DELETE FROM schema_version WHERE version >= 36")
    conn.commit()
    conn.close()

    store2 = HubStore(db_path)
    try:
        indexes2 = {
            str(r[0]) for r in store2._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert expected_indexes.issubset(indexes2)
        assert migrations.run_migrations(store2._conn) == migrations.LATEST_SCHEMA_VERSION
    finally:
        store2.close()


def test_reconciler_extracted_questions_line_budget_and_single_exited_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.hub import _reconciler_questions

    reconciler_path = Path(reconciler.__file__ or "")
    assert len(reconciler_path.read_text(encoding="utf-8").splitlines()) < 600
    assert (
        reconciler._reconcile_pending_question_terminal_replies
        is _reconciler_questions._reconcile_pending_question_terminal_replies
    )

    store = HubStore(tmp_path / "rec_once.db")
    try:
        calls = 0
        orig_list = store.list_exited_unreported_runs

        def _counting_list(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            nonlocal calls
            calls += 1
            return orig_list(*args, **kwargs)

        monkeypatch.setattr(store, "list_exited_unreported_runs", _counting_list)
        reconciler.reconcile_once(store, {"local_machine": "local", "machines": [], "terminals": []})
        assert calls == 1
    finally:
        store.close()

    assert _reconciler_watchdog_silence._format_request_preview("\x1b[31m   \x1b[0m") == "(empty)"
    assert _reconciler_watchdog_silence._format_request_preview("hello  world", limit=8) == "hello..."
    assert _reconciler_watchdog_helpers._is_error_continuation_line('value"}') is True
    assert _reconciler_exit_and_lead._is_eligible_exit_status("failed", "target terminal exited") is True
    assert _reconciler_exit_and_lead._is_eligible_exit_status("failed", "transient busy") is False


def test_herdr_windows_target_cache_python_fallback_and_json_cli_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    herdr.clear_windows_target_cache()
    probe_calls = 0

    def fake_exec(script: str, args: list[str], on: str | None = None, **_: Any) -> subprocess.CompletedProcess[str]:
        nonlocal probe_calls
        del script, args
        probe_calls += 1
        return subprocess.CompletedProcess(["hc"], 0, stdout="nt\n" if on == "win-box" else "posix\n", stderr="")

    monkeypatch.setattr(herdr, "hc_exec_python_script", fake_exec)
    assert herdr.is_windows_target(on="win-box") is True
    assert herdr.is_windows_target(on="win-box") is True
    assert probe_calls == 1

    # Custom runner bypasses module cache.
    def custom_runner(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="posix\n", stderr="")

    monkeypatch.undo()
    calls_for_fallback: list[list[str]] = []

    def win_stub_runner(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls_for_fallback.append(list(cmd))
        inner = cmd[cmd.index("--") + 1 :]
        if inner[0] == "python3":
            return subprocess.CompletedProcess(
                cmd,
                9009,
                stdout="",
                stderr="Python was not found; run without arguments to install from the Microsoft Store",
            )
        assert inner[0] == "python"
        return subprocess.CompletedProcess(cmd, 0, stdout="nt\n", stderr="")

    proc = herdr.hc_exec_python_script("import os; print(os.name)", [], on="win-box", runner=win_stub_runner)
    assert proc.returncode == 0
    assert proc.stdout.strip() == "nt"
    assert len(calls_for_fallback) == 2

    # Custom runner on is_windows_target does not read/pollute default cache.
    assert herdr.is_windows_target(on="win-box", runner=custom_runner) is False
    herdr.clear_windows_target_cache()

    # Shared JSON CLI runner handles success, non-zero exit, and timeout.
    assert inspect.isfunction(herdr._run_json_cli)

    def ok_subproc(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True}), stderr="")

    monkeypatch.setattr(subprocess, "run", ok_subproc)
    assert herdr.default_json_hc_runner(["ls", "--json"]) == {"ok": True}
    assert herdr.default_json_team_cli_runner(["status", "--json"]) == {"ok": True}

    def timeout_subproc(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 15.0))

    monkeypatch.setattr(subprocess, "run", timeout_subproc)
    with pytest.raises(HubError) as exc_info:
        herdr.default_json_hc_runner(["ls", "--json"])
    assert exc_info.value.status_code == 504
