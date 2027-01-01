"""Tests for team-hub FastAPI server core routes, auth, CRUD, settings, and HubClient parity."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import (
    create_app,
)
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import (
    HUB_TOKEN,
    _asgi_client,
    _auth_headers,
)


def test_hub_settings_get_patch_live_concurrency_and_restart_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "settings_hub.db"

    class StubBeadsClient:
        base_url = "http://198.51.100.10:8420"

    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        bd_client=StubBeadsClient(),
        max_concurrent_runs=1,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # 1. GET /settings initial state (no secrets leaked)
            s0 = hub.get_settings()
            assert s0 == {
                "hub_machine": "dev-host-1",
                "hub_display_name": "dev-host-1",
                "identity_version": 1,
                "capabilities": [],
                "max_concurrent_runs": 1,
                "idle_watchdog_sec": 60,
                "working_watchdog_sec": 1800,
                "lead_working_watchdog_sec": 14400,
                "loop_watchdog_count": 5,
                "lead_loop_watchdog_count": 0,
                "bead_lease_sec": 300,
                "breaker_interrupt_sec": 0,
                "breaker_release_sec": 0,
                "stall_watchdog_sec": 300,
                "stall_auto_interrupt": False,
                "protocol_reinject_tokens": 250000,
                "protocol_reinject_on_compact": True,
                "batch_watchdog_reports": False,
                "lead_bead_notices": True,
                "triage_escalate_after_sec": 1800,
                "shepherd": {
                    "enabled": True,
                    "harness": "pi",
                    "model": "inception/mercury-3",
                    "thinking": "",
                    "machine": "",
                    "bypass_permissions": False,
                    "custom_prompt": "",
                },
                "repo_verify_cmds": {},
                "repo_main_branches": {},
                "active_runs": 0,
                "active_temp_runs": 0,
                "bd_url": "http://198.51.100.10:8420",
                "db_path": str(db_path),
            }
            assert HUB_TOKEN not in str(s0)

            # First run uses the 1 available slot
            r1 = hub.create_run_intent("bd-s1", "coder", "dev-host-1")
            assert r1["status"] == "starting"

            # Second run fails with 409 max_concurrent_runs (limit=1)
            with pytest.raises(HubError) as cap_err:
                hub.create_run_intent("bd-s2", "coder", "dev-host-1")
            assert cap_err.value.status_code == 409
            assert cap_err.value.detail == "max_concurrent_runs"

            # 2. PATCH /settings raises max_concurrent_runs to 3 live
            s1 = hub.update_settings(max_concurrent_runs=3)
            assert s1["max_concurrent_runs"] == 3
            assert s1["active_runs"] == 1
            assert s1["active_temp_runs"] == 1

            # Second and third runs immediately succeed without restart
            r2 = hub.create_run_intent("bd-s2", "coder", "dev-host-1")
            r3 = hub.create_run_intent("bd-s3", "planner", "dev-host-1")
            assert r2["status"] == "starting"
            assert r3["status"] == "starting"
            assert hub.get_settings()["active_runs"] == 3

            # Fourth run hits new cap of 3
            with pytest.raises(HubError) as cap_err_3:
                hub.create_run_intent("bd-s4", "reviewer", "dev-host-1")
            assert cap_err_3.value.status_code == 409
            assert cap_err_3.value.payload["limit"] == 3

        # 3. Validation errors return HTTP 400
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            assert raw.get("/settings").status_code == 401
            assert raw.patch("/settings", json={"max_concurrent_runs": 2}).status_code == 401
            for bad_val in (0, -1, 65, True, False, "abc", "4", 1.5, None):
                resp = raw.patch(
                    "/settings",
                    json={"max_concurrent_runs": bad_val},
                    headers=_auth_headers(),
                )
                assert resp.status_code == 400, f"Expected 400 for {bad_val!r}, got {resp.status_code}"
            assert raw.patch("/settings", content=b"[]", headers=_auth_headers()).status_code == 400
            assert raw.patch("/settings", content=b"{bad", headers=_auth_headers()).status_code == 400
    finally:
        app.state.store.close()

    # 4. Restart create_app with default max_concurrent_runs=1 -> SQLite hub_settings wins!
    app2 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        bd_client=StubBeadsClient(),
        max_concurrent_runs=1,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport2 = SyncASGITransport(app2)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport2) as hub2:
            persisted = hub2.get_settings()
            assert persisted["max_concurrent_runs"] == 3
            assert persisted["active_runs"] == 3
    finally:
        app2.state.store.close()


def test_persistent_runs_bypass_temp_cap_and_report_active_temp_runs(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "persistent_cap.db",
        hub_token=HUB_TOKEN,
        max_concurrent_runs=2,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Launch 5 persistent runs (is_temp=False) even though max_concurrent_runs=2
            for idx in range(5):
                p_run = hub.create_run_intent(
                    "",
                    f"agent-{idx}",
                    "local",
                    project="cloaks-in-the-dark",
                    is_temp=False,
                )
                assert p_run["is_temp"] is False
                hub.update_run(p_run["id"], status="running")

            # Duplicate active bead check STILL applies for is_temp=False when bead_id != ""
            p_bead = hub.create_run_intent("bd-pers", "michael", "local", is_temp=False)
            assert p_bead["is_temp"] is False
            with pytest.raises(HubError) as dup_err:
                hub.create_run_intent("bd-pers", "michael", "local", is_temp=False)
            assert dup_err.value.status_code == 409
            assert dup_err.value.detail == "duplicate_active_run"

            # Temp runs still get full cap (2 slots) independently of the 6 active persistent runs
            t1 = hub.create_run_intent("bd-tmp-1", "coder", "local", is_temp=True)
            t2 = hub.create_run_intent("bd-tmp-2", "reviewer", "local", is_temp=True)
            assert t1["is_temp"] is True
            assert t2["is_temp"] is True

            # 3rd temp run hits 409 max_concurrent_runs=2
            with pytest.raises(HubError) as cap_err:
                hub.create_run_intent("bd-tmp-3", "coder", "local", is_temp=True)
            assert cap_err.value.status_code == 409
            assert cap_err.value.detail == "max_concurrent_runs"
            assert cap_err.value.payload["limit"] == 2
            assert cap_err.value.payload["running"] == 2

            # GET /settings reports both active_runs (8) and active_temp_runs (2)
            settings = hub.get_settings()
            assert settings["active_runs"] == 8
            assert settings["active_temp_runs"] == 2

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            bad = raw.post(
                "/runs/intent",
                json={"agent": "coder", "is_temp": "nope"},
                headers=_auth_headers(),
            )
            assert bad.status_code == 400
    finally:
        app.state.store.close()


def test_patch_run_updates_bead_id_and_watchdog_fields_with_strict_validation(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "patch_assign.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_run = client.post(
            "/runs/intent",
            json={
                "bead_id": "",
                "agent": "hanno",
                "machine": "dev-host-1",
                "terminal": "dev-host-1/t2",
                "is_temp": False,
            },
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]

        # Valid bind to bead + reset watchdog fields
        r_bind = client.patch(
            f"/runs/{run_id}",
            json={
                "status": "running",
                "bead_id": "herdr-1",
                "notified_idle_turn": -1,
                "notified_blocked_turn": 0,
                "idle_since": "2026-04-10T12:00:00+00:00",
            },
            headers=_auth_headers(),
        )
        assert r_bind.status_code == 200
        bound = r_bind.json()
        assert bound["status"] == "running"
        assert bound["bead_id"] == "herdr-1"
        assert bound["notified_idle_turn"] == -1
        assert bound["notified_blocked_turn"] == 0
        assert bound["idle_since"] == "2026-04-10T12:00:00+00:00"

        # Valid clear back to empty string / null idle_since while staying running
        r_clear = client.patch(
            f"/runs/{run_id}",
            json={
                "bead_id": "",
                "idle_since": None,
                "notified_idle_turn": -1,
            },
            headers=_auth_headers(),
        )
        assert r_clear.status_code == 200
        cleared = r_clear.json()
        assert cleared["status"] == "running"
        assert cleared["bead_id"] == ""
        assert cleared["idle_since"] is None
        assert cleared["notified_idle_turn"] == -1

        # Reject invalid types with 400
        bad_payloads = [
            {"bead_id": 123},
            {"bead_id": None},
            {"bead_id": ["herdr-1"]},
            {"notified_idle_turn": True},
            {"notified_idle_turn": False},
            {"notified_idle_turn": "0"},
            {"notified_idle_turn": -2},
            {"notified_idle_turn": 1.5},
            {"notified_idle_turn": None},
            {"notified_blocked_turn": True},
            {"notified_blocked_turn": "1"},
            {"notified_blocked_turn": -2},
            {"idle_since": 12345},
        ]
        for bad in bad_payloads:
            resp = client.patch(f"/runs/{run_id}", json=bad, headers=_auth_headers())
            assert resp.status_code == 400, f"Expected 400 for {bad}, got {resp.status_code}"


def test_update_run_validates_status_and_parses_booleans(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "validate_update_run.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-val", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]

        # Known statuses succeed
        for valid_status in ("starting", "running", "launch_stalled", "exited_unreported", "aborted", "completed"):
            ok = client.patch(f"/runs/{run_id}", json={"status": valid_status}, headers=_auth_headers())
            assert ok.status_code == 200
            assert ok.json()["status"] == valid_status

        # Unknown / non-string statuses fail with 400
        for bad_status in ("bogus", "", None, 123, ["running"]):
            bad = client.patch(f"/runs/{run_id}", json={"status": bad_status}, headers=_auth_headers())
            assert bad.status_code == 400

        # Boolean fields parse strictly (reject "false"/"true"/strings/None, accept bool & 0/1)
        for bad_bool in ("false", "true", "0", "1", None, 2, -1):
            bad_wk = client.patch(f"/runs/{run_id}", json={"worktree_kept": bad_bool}, headers=_auth_headers())
            assert bad_wk.status_code == 400
            bad_cn = client.patch(f"/runs/{run_id}", json={"crash_notified": bad_bool}, headers=_auth_headers())
            assert bad_cn.status_code == 400

        r_false = client.patch(f"/runs/{run_id}", json={"worktree_kept": False}, headers=_auth_headers())
        assert r_false.status_code == 200 and r_false.json()["worktree_kept"] is False
        r_true = client.patch(f"/runs/{run_id}", json={"worktree_kept": 1}, headers=_auth_headers())
        assert r_true.status_code == 200 and r_true.json()["worktree_kept"] is True

        # notified_error_turn validates identically to idle/blocked
        for bad_err_turn in (True, "0", -2, None):
            bad_et = client.patch(
                f"/runs/{run_id}", json={"notified_error_turn": bad_err_turn}, headers=_auth_headers()
            )
            assert bad_et.status_code == 400
        ok_et = client.patch(f"/runs/{run_id}", json={"notified_error_turn": 3}, headers=_auth_headers())
        assert ok_et.status_code == 200 and ok_et.json()["notified_error_turn"] == 3


def test_runs_keep_worktree_persists_and_validates(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "keep_wt.db", hub_token=HUB_TOKEN, start_scheduler=False)
    with HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app)) as hub:
        try:
            default_run = hub.create_run_intent("bd-kw-1", "coder", "local")
            assert default_run["keep_worktree"] == "on_dirty"

            always_run = hub.create_run_intent("bd-kw-2", "coder", "local", keep_worktree="always")
            assert always_run["keep_worktree"] == "always"
            assert hub.get_run(always_run["id"])["keep_worktree"] == "always"

            updated = hub.update_run(default_run["id"], keep_worktree="always")
            assert updated["keep_worktree"] == "always"

            with pytest.raises(HubError) as exc_create:
                hub.create_run_intent("bd-kw-3", "coder", "local", keep_worktree="never")
            assert exc_create.value.status_code == 400

            with pytest.raises(HubError) as exc_patch:
                hub.update_run(default_run["id"], keep_worktree="never")
            assert exc_patch.value.status_code == 400
        finally:
            app.state.store.close()


def test_list_routes_clamp_limit_between_1_and_1000(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "limits.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    # Seed 1005 notes and 2+ rows in other list tables (plus 1005 messages to prove 1000 upper clamp)
    with store._tx() as conn:
        for idx in range(1005):
            ts = f"2026-01-01T00:{idx // 60:02d}:{idx % 60:02d}+00:00"
            conn.execute(
                "INSERT INTO notes (id, agent, kind, title, body, bead_id, created_at) VALUES (?, 'coder', 'note', '', ?, '', ?)",
                (f"n-{idx}", f"note {idx}", ts),
            )
            conn.execute(
                """
                INSERT INTO messages (
                    id, from_addr, to_addr, bead_id, run_id, kind, mode, body, created_at,
                    status, from_agent, to_agent, project, delivered_at, attempts, last_error
                ) VALUES (?, 'human', 'dev-host-1/t1', '', '', 'note', 'send', ?, ?, 'delivered', '', '', '', ?, 0, '')
                """,
                (f"m-{idx}", f"msg {idx}", ts, ts),
            )

    for idx in range(3):
        store.create_run_intent(bead_id=f"bd-lim-{idx}", agent="coder", machine="dev-host-1")
        store.create_question(bead_id=f"bd-q-{idx}", question=f"Q {idx}?")

    auto = store.create_automation(name="a1", agent="coder", prompt="check")
    for idx in range(3):
        store.record_automation_run(automation_id=auto["id"], status="ok")

    wh, _ = store.create_webhook(slug="lim-hook", name="Lim Hook", agent="coder")
    for idx in range(3):
        store.admit_webhook_event(
            webhook_id=wh["id"],
            webhook_slug="lim-hook",
            webhook_name="Lim Hook",
            replay_key=f"rk-lim-{idx}",
        )

    with store._tx() as conn:
        for idx in range(3):
            conn.execute(
                """
                INSERT INTO identity_repairs (
                    id, entity_type, row_id, field, old_value, reason, status, created_at
                ) VALUES (?, 'runs', ?, 'machine', 'local', 'legacy', 'unresolved', ?)
                """,
                (f"ir-{idx}", f"r-{idx}", f"2026-01-01T00:00:0{idx}+00:00"),
            )

    with _asgi_client(app) as client:
        for route in (
            "/runs",
            "/messages",
            "/questions",
            "/automation-runs",
            "/notes",
            "/webhook-events",
            "/identity/repairs",
        ):
            r_zero = client.get(f"{route}?limit=0", headers=_auth_headers())
            assert r_zero.status_code == 200
            assert len(r_zero.json()["items"]) == 1, route

            r_neg = client.get(f"{route}?limit=-25", headers=_auth_headers())
            assert r_neg.status_code == 200
            assert len(r_neg.json()["items"]) == 1, route

        for big_route in ("/notes", "/messages"):
            r_over = client.get(f"{big_route}?limit=50000", headers=_auth_headers())
            assert r_over.status_code == 200
            assert len(r_over.json()["items"]) == 1000, big_route

        # Direct store clamp verification as well
        assert len(store.list_notes(limit=9999)) == 1000
        assert len(store.list_notes(limit=-5)) == 1
        assert len(store.list_messages(limit=9999)) == 1000
        assert len(store.list_messages(limit=0)) == 1
        assert len(store.list_runs(limit=0)) == 1
        assert len(store.list_questions(limit=0)) == 1
        assert len(store.list_automation_runs(limit=0)) == 1
        assert len(store.list_webhook_events(limit=0)) == 1
        assert len(store.list_identity_repairs(limit=0)["items"]) == 1


def test_settings_update_single_transaction_and_single_revision_bump(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "settings_tx.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store = app.state.store
        rev0 = store.revision

        resp = client.patch(
            "/settings",
            json={
                "max_concurrent_runs": 12,
                "idle_watchdog_sec": 90,
                "working_watchdog_sec": 600,
                "loop_watchdog_count": 3,
                "shepherd": {"enabled": True, "harness": "codex", "model": "gpt-5.3-codex"},
            },
            headers=_auth_headers(),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["max_concurrent_runs"] == 12
        assert body["idle_watchdog_sec"] == 90
        assert body["working_watchdog_sec"] == 600
        assert body["loop_watchdog_count"] == 3
        assert body["shepherd"]["enabled"] is True
        assert body["shepherd"]["harness"] == "codex"
        assert store.revision == rev0 + 1

        # Empty settings update is a no-op with zero revision bumps
        empty_resp = client.patch("/settings", json={}, headers=_auth_headers())
        assert empty_resp.status_code == 200
        assert store.revision == rev0 + 1

        # Failure in shepherd validation rolls back the entire update without modifying scalars
        bad_resp = client.patch(
            "/settings",
            json={
                "max_concurrent_runs": 5,
                "idle_watchdog_sec": 15,
                "shepherd": {"harness": "invalid-harness"},
            },
            headers=_auth_headers(),
        )
        assert bad_resp.status_code == 400
        assert store.revision == rev0 + 1
        rt_mid = store.read_runtime_settings()
        assert rt_mid.max_concurrent_runs == 12
        assert rt_mid.idle_watchdog_sec == 90

        # Failure on revision write rolls back all updated settings together
        store._conn.execute(
            """
            CREATE TRIGGER fail_settings_rev
            BEFORE UPDATE ON hub_settings
            WHEN NEW.key = 'snapshot_boot_revision'
            BEGIN
                SELECT RAISE(ABORT, 'settings_rev_abort');
            END
            """
        )
        store._persisted_boot_revision = store._revision - 499
        with pytest.raises(Exception, match="settings_rev_abort"):
            client.post(
                "/settings",
                json={
                    "max_concurrent_runs": 3,
                    "idle_watchdog_sec": 45,
                    "shepherd": {"enabled": False},
                },
                headers=_auth_headers(),
            )
        assert store.revision == rev0 + 1
        rt_after = store.read_runtime_settings()
        assert rt_after.max_concurrent_runs == 12
        assert rt_after.idle_watchdog_sec == 90
        assert rt_after.shepherd["enabled"] is True


def test_held_store_lock_does_not_block_healthz(tmp_path: Path) -> None:
    import asyncio
    import time

    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    app = create_app(
        db_path=tmp_path / "lock_nonblock.db",
        hub_token=HUB_TOKEN,
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    store = app.state.store
    _, wh_secret = store.create_webhook(
        slug="hook-test",
        name="Hook Test",
        agent="coder",
        require_approval=True,
    )

    cases: list[tuple[str, str, dict[str, Any], dict[str, str], int]] = [
        (
            "POST",
            "/runs/intent",
            {"bead_id": "bd-lock-1", "agent": "coder", "machine": "local"},
            _auth_headers(),
            201,
        ),
        (
            "POST",
            "/messages",
            {"from_addr": "human", "to_addr": "local/t1", "body": "hello"},
            _auth_headers(),
            201,
        ),
        (
            "POST",
            "/questions",
            {"bead_id": "bd-lock-1", "question": "Continue?"},
            _auth_headers(),
            201,
        ),
        (
            "POST",
            "/automations",
            {"name": "auto-lock", "agent": "coder", "prompt": "run"},
            _auth_headers(),
            201,
        ),
        (
            "PATCH",
            "/settings",
            {"max_concurrent_runs": 4},
            _auth_headers(),
            200,
        ),
        (
            "POST",
            "/teams",
            {"slug": "team-lock", "name": "Team Lock", "members": [{"agent": "coder"}]},
            _auth_headers(),
            200,
        ),
        (
            "PUT",
            "/agents/coder",
            {
                "data": {
                    "name": "Coder",
                    "role": "Developer",
                    "harness": "claude",
                    "model": "sonnet",
                    "prompt": "hi",
                }
            },
            _auth_headers(),
            200,
        ),
        (
            "POST",
            "/webhooks",
            {"slug": "hook-two", "name": "Hook Two", "agent": "coder"},
            _auth_headers(),
            201,
        ),
        (
            "POST",
            "/hooks/hook-test",
            {"event": "ping"},
            {"x-herdr-webhook-secret": wh_secret},
            202,
        ),
    ]

    async def _run_cases() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(base_url="http://testserver", transport=transport) as client:
            for method, path, payload, headers, expected_status in cases:
                lock_acquired = threading.Event()
                release_lock = threading.Event()

                def _hold_lock(
                    acq: threading.Event = lock_acquired,
                    rel: threading.Event = release_lock,
                ) -> None:
                    with store._lock:
                        acq.set()
                        rel.wait(timeout=1.5)

                holder = threading.Thread(target=_hold_lock, daemon=True)
                holder.start()
                assert lock_acquired.wait(timeout=1.0)
                try:
                    t0 = time.monotonic()
                    req_task = asyncio.create_task(client.request(method, path, json=payload, headers=headers))
                    await asyncio.sleep(0.02)
                    hz = await asyncio.wait_for(
                        client.get("/healthz", headers=_auth_headers()),
                        timeout=0.3,
                    )
                    elapsed = time.monotonic() - t0
                    assert hz.status_code == 200
                    assert elapsed < 0.5, f"{method} {path} stalled event loop for {elapsed:.2f}s"
                    assert holder.is_alive(), f"store._lock already timed out during {method} {path}"
                finally:
                    release_lock.set()
                    holder.join(timeout=1.0)

                resp = await asyncio.wait_for(req_task, timeout=1.0)
                assert resp.status_code == expected_status, f"{method} {path} returned {resp.status_code}: {resp.text}"

    try:
        asyncio.run(_run_cases())
    finally:
        store.close()


def test_runbooks_and_copilot_reject_do_not_block_healthz(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Regression tests for C-017 and C-018: runbook and copilot reject routes keep /healthz < 200ms."""
    import asyncio
    import logging
    import time

    runbooks_dir = tmp_path / "runbooks"
    teams_dir = tmp_path / "teams"
    agents_dir = tmp_path / "agents"
    runbooks_dir.mkdir()
    teams_dir.mkdir()
    agents_dir.mkdir()

    comment_entered = threading.Event()
    comment_release = threading.Event()
    comment_calls: list[tuple[str, str]] = []
    comment_error: list[BaseException] = []

    class _SlowBdClient:
        def add_comment(self, bead_id: str, text: str) -> None:
            comment_calls.append((bead_id, text))
            comment_entered.set()
            comment_release.wait(timeout=1.5)
            if comment_error:
                raise comment_error[0]

    from herdr_team.identity import IdentityContext

    id_ctx = IdentityContext(
        own_core_id="11111111111111111111111111111111",
        own_machine="core:11111111111111111111111111111111",
        own_name="dev-host-1",
        machines_by_id={},
        alias_to_machine={},
        machine_to_alias={},
        discovered_at="2026-12-04T00:00:00Z",
    )
    app = create_app(
        db_path=tmp_path / "runbook_copilot_nonblock.db",
        hub_token=HUB_TOKEN,
        bd_client=_SlowBdClient(),
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        runbooks_dir=runbooks_dir,
        hub_machine="core:11111111111111111111111111111111",
        strict_identity=True,
        start_scheduler=False,
    )
    app.state.ctx.discover_identity = False
    app.state.ctx.identity_context = id_ctx
    store = app.state.store
    rb_payload = {
        "slug": "rb-lock-test",
        "name": "RB Lock Test",
        "description": "Lock responsiveness test",
        "team": "coding",
        "beads": [{"id": "step-1", "title": "Step 1"}],
    }
    store.upsert_runbook(rb_payload)
    prop_slow = store.create_copilot_proposal(
        kind="repo_knowledge",
        title="Update guide",
        summary="summary",
        recommended_action="create_doc",
        payload={"path": "docs/guide.md"},
        bead_id="bd-rk-1",
    )
    prop_err = store.create_copilot_proposal(
        kind="repo_knowledge",
        title="Update guide 2",
        summary="summary",
        recommended_action="create_doc",
        payload={"path": "docs/guide2.md"},
        bead_id="bd-rk-2",
    )

    id_entered = threading.Event()
    id_release = threading.Event()
    orig_refresh = app.state.ctx.refresh_identity_bindings

    def _slow_refresh() -> Any:
        id_entered.set()
        id_release.wait(timeout=1.5)
        return id_ctx

    async def _run_cases() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(base_url="http://testserver", transport=transport) as client:
            for method, path, payload, expected_status in (
                ("PUT", "/runbooks/rb-lock-test", rb_payload, 200),
                ("POST", "/runbooks/rb-lock-test/preview", {"title": "Dry run"}, 200),
                ("POST", "/runbooks/rb-lock-test/launch", {"title": "Dry run", "dry_run": True}, 200),
            ):
                lock_acquired = threading.Event()
                release_lock = threading.Event()

                def _hold_lock(
                    acq: threading.Event = lock_acquired,
                    rel: threading.Event = release_lock,
                ) -> None:
                    with store.db.lock:
                        acq.set()
                        rel.wait(timeout=1.5)

                holder = threading.Thread(target=_hold_lock, daemon=True)
                holder.start()
                assert lock_acquired.wait(timeout=1.0)
                try:
                    req_task = asyncio.create_task(client.request(method, path, json=payload, headers=_auth_headers()))
                    await asyncio.sleep(0.02)
                    t0 = time.monotonic()
                    hz = await asyncio.wait_for(client.get("/healthz", headers=_auth_headers()), timeout=0.2)
                    elapsed = time.monotonic() - t0
                    assert hz.status_code == 200
                    assert elapsed < 0.2, f"{method} {path} blocked /healthz for {elapsed:.3f}s"
                    assert holder.is_alive()
                finally:
                    release_lock.set()
                    holder.join(timeout=1.0)
                resp = await asyncio.wait_for(req_task, timeout=1.0)
                assert resp.status_code == expected_status, f"{method} {path}: {resp.status_code} {resp.text}"

            # Launch also offloads ctx.refresh_identity_bindings() when strict_identity=True.
            app.state.ctx.refresh_identity_bindings = _slow_refresh
            try:
                req_task = asyncio.create_task(
                    client.post(
                        "/runbooks/rb-lock-test/launch",
                        json={"title": "Strict run", "dry_run": True},
                        headers=_auth_headers(),
                    )
                )
                assert await asyncio.to_thread(id_entered.wait, 1.0)
                t0 = time.monotonic()
                hz = await asyncio.wait_for(client.get("/healthz", headers=_auth_headers()), timeout=0.2)
                elapsed = time.monotonic() - t0
                assert hz.status_code == 200
                assert elapsed < 0.2, f"refresh_identity_bindings blocked /healthz for {elapsed:.3f}s"
            finally:
                id_release.set()
                app.state.ctx.refresh_identity_bindings = orig_refresh
            resp = await asyncio.wait_for(req_task, timeout=1.0)
            assert resp.status_code == 200

            # Copilot reject offloads slow bd_client.add_comment() off the event loop.
            req_task = asyncio.create_task(
                client.post(
                    f"/copilot/proposals/{prop_slow['id']}/reject",
                    json={"note": "skip"},
                    headers=_auth_headers(),
                )
            )
            assert await asyncio.to_thread(comment_entered.wait, 1.0)
            try:
                t0 = time.monotonic()
                hz = await asyncio.wait_for(client.get("/healthz", headers=_auth_headers()), timeout=0.2)
                elapsed = time.monotonic() - t0
                assert hz.status_code == 200
                assert elapsed < 0.2, f"copilot reject blocked /healthz for {elapsed:.3f}s"
            finally:
                comment_release.set()
            resp = await asyncio.wait_for(req_task, timeout=1.0)
            assert resp.status_code == 200
            assert comment_calls and comment_calls[0][0] == "bd-rk-1"

            # Failures in bd_client.add_comment log structured diag warning instead of silent pass.
            comment_error.append(RuntimeError("bd offline"))
            comment_release.set()
            with caplog.at_level(logging.WARNING, logger="herdr_team.hub_server"):
                err_resp = await asyncio.wait_for(
                    client.post(
                        f"/copilot/proposals/{prop_err['id']}/reject",
                        json={"note": "skip"},
                        headers=_auth_headers(),
                    ),
                    timeout=1.0,
                )
            assert err_resp.status_code == 200
            diag_records = [
                rec.diag
                for rec in caplog.records
                if hasattr(rec, "diag") and rec.diag.get("event") == "copilot_reject_bd_comment_error"
            ]
            assert len(diag_records) == 1
            assert diag_records[0]["target"] == "bd-rk-2"
            assert diag_records[0]["error"] == "RuntimeError"
            assert "bd offline" in diag_records[0]["detail"]

    try:
        asyncio.run(_run_cases())
    finally:
        store.close()


def test_runtime_settings_single_query_and_schema_validation(tmp_path: Path) -> None:
    from herdr_team.config import (
        RUNTIME_SETTINGS_SCHEMA,
        BoolSettingSpec,
        IntSettingSpec,
        JsonObjectSettingSpec,
        RuntimeSettings,
    )
    from herdr_team.hub.reconciler import reconcile_once

    db_path = tmp_path / "single_query_settings.db"
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        max_concurrent_runs=5,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    transport = SyncASGITransport(app)
    queries: list[str] = []

    def _trace(sql: str) -> None:
        if "hub_settings" in sql.lower() and sql.lstrip().upper().startswith("SELECT"):
            queries.append(sql)

    try:
        store._conn.set_trace_callback(_trace)

        queries.clear()
        rt = store.read_runtime_settings()
        assert isinstance(rt, RuntimeSettings)
        assert rt.max_concurrent_runs == 5
        assert len(queries) == 1

        queries.clear()
        snap = store.snapshot_state()
        assert len(queries) == 1
        assert snap["max_concurrent_runs"] == 5

        queries.clear()
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            get_resp = raw.get("/settings", headers=_auth_headers())
        assert get_resp.status_code == 200
        assert len(queries) == 1

        queries.clear()
        reconcile_once(
            store,
            {"machines": [{"name": "dev-host-1", "state": "connected"}], "terminals": []},
            hub_machine="dev-host-1",
        )
        assert len(queries) == 1

        # Schema has unique names, includes the newer settings, and drives generic PATCH /settings validation
        schema_keys = {spec.name for spec in RUNTIME_SETTINGS_SCHEMA}
        assert {"lead_bead_notices", "lead_working_watchdog_sec", "working_watchdog_sec"} <= schema_keys
        assert len(schema_keys) == len(RUNTIME_SETTINGS_SCHEMA)
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            for spec in RUNTIME_SETTINGS_SCHEMA:
                if isinstance(spec, IntSettingSpec):
                    bad_type = raw.patch("/settings", json={spec.name: True}, headers=_auth_headers())
                    assert bad_type.status_code == 400
                    assert bad_type.json()["detail"] == f"{spec.name}_must_be_int"

                    too_high = raw.patch("/settings", json={spec.name: spec.max_value + 1}, headers=_auth_headers())
                    assert too_high.status_code == 400
                    expected_range_err = (
                        f"{spec.name}_must_be_0_or_between_{spec.min_value}_and_{spec.max_value}"
                        if spec.allow_zero and spec.min_value > 0
                        else f"{spec.name}_must_be_between_{spec.min_value}_and_{spec.max_value}"
                    )
                    assert too_high.json()["detail"] == expected_range_err

                    ok_resp = raw.patch("/settings", json={spec.name: spec.max_value}, headers=_auth_headers())
                    assert ok_resp.status_code == 200
                    assert ok_resp.json()[spec.name] == spec.max_value
                elif isinstance(spec, BoolSettingSpec):
                    bad_bool = raw.patch("/settings", json={spec.name: "yes"}, headers=_auth_headers())
                    assert bad_bool.status_code == 400
                    assert bad_bool.json()["detail"] == f"{spec.name}_must_be_bool"

                    ok_resp = raw.patch("/settings", json={spec.name: True}, headers=_auth_headers())
                    assert ok_resp.status_code == 200
                    assert ok_resp.json()[spec.name] is True
                elif isinstance(spec, JsonObjectSettingSpec):
                    bad_obj = raw.patch("/settings", json={spec.name: "bad"}, headers=_auth_headers())
                    assert bad_obj.status_code == 400
                    assert bad_obj.json()["detail"] == f"{spec.name}_must_be_object"
    finally:
        store._conn.set_trace_callback(None)
        store.close()
