"""Tests for team-hub SQLite migrations, transaction atomicity, and /snapshot ETag/304 behavior."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.hub_client import HubClient
from herdr_team.hub_server import (
    HubStore,
    create_app,
    deliver_queued_messages_once,
)
from herdr_team.teams import TeamMember, TeamPreset, parse_team_yaml, save_team
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import (
    HUB_TOKEN,
    _auth_headers,
)


def test_schema_migration_on_legacy_db_and_project_filtering(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy_hub.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            bead_id TEXT NOT NULL,
            agent TEXT NOT NULL,
            machine TEXT NOT NULL,
            repo TEXT NOT NULL DEFAULT '',
            worktree TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '',
            base_commit TEXT NOT NULL DEFAULT '',
            base_branch TEXT NOT NULL DEFAULT '',
            terminal TEXT NOT NULL DEFAULT '',
            lead_addr TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            outcome TEXT,
            exit_code INTEGER,
            hops INTEGER NOT NULL DEFAULT 0,
            max_hops INTEGER NOT NULL DEFAULT 20,
            worktree_kept INTEGER NOT NULL DEFAULT 1,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            updated_at TEXT NOT NULL
        );
        INSERT INTO runs (
            id, bead_id, agent, machine, status, started_at, updated_at
        ) VALUES (
            'legacy1', 'bd-old', 'coder', 'local', 'completed', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );

        CREATE TABLE team_presets (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            when_to_use TEXT NOT NULL DEFAULT '',
            default_machine TEXT,
            launch_mode TEXT NOT NULL DEFAULT 'lead',
            lead TEXT,
            members_json TEXT NOT NULL,
            tags_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        );
        INSERT INTO team_presets (
            slug, name, members_json, updated_at
        ) VALUES (
            'legacy-team', 'Legacy Team', '[{"agent":"coder","count":1}]', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.close()

    teams_dir = tmp_path / "teams"
    save_team(
        TeamPreset(
            slug="file-proj-team",
            name="File Proj Team",
            project="proj-a",
            repo="/srv/proj-a",
            members=[TeamMember(agent="coder")],
        ),
        teams_dir,
    )

    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            legacy_run = hub.get_run("legacy1")
            assert legacy_run["project"] == ""

            legacy_team = hub.get_team("legacy-team")
            assert legacy_team["project"] == ""
            assert legacy_team["repo"] == ""

            # Create project-scoped runs and teams
            r_a = hub.create_run_intent("bd-a", "coder", "local", project="proj-a")
            r_b = hub.create_run_intent("bd-b", "coder", "local", project="proj-b")
            assert r_a["project"] == "proj-a"
            assert [r["id"] for r in hub.list_runs(project="proj-a")] == [r_a["id"]]
            assert [r["id"] for r in hub.list_runs(project="proj-b")] == [r_b["id"]]

            saved_team = hub.save_team(
                {
                    "slug": "db-proj-team",
                    "name": "DB Proj Team",
                    "project": "proj-a",
                    "repo": "/srv/db-proj-a",
                    "members": [{"agent": "planner"}],
                }
            )
            assert saved_team["project"] == "proj-a"
            assert saved_team["repo"] == "/srv/db-proj-a"
            mirrored = parse_team_yaml((teams_dir / "db-proj-team.yaml").read_text(encoding="utf-8"))
            assert mirrored.project == "proj-a"
            assert mirrored.repo == "/srv/db-proj-a"

            proj_a_teams = [t["slug"] for t in hub.list_teams(project="proj-a")]
            assert proj_a_teams == ["db-proj-team", "file-proj-team"]
            assert [t["slug"] for t in hub.list_teams(project="proj-b")] == []

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            bad_intent = raw.post(
                "/runs/intent",
                json={"agent": "coder", "project": "Bad_Proj"},
                headers=_auth_headers(),
            )
            assert bad_intent.status_code == 400
    finally:
        app.state.store.close()


def test_messages_schema_migration_queue_filtering_and_fifo_delivery(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy_msgs.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            from_addr TEXT NOT NULL,
            to_addr TEXT NOT NULL,
            bead_id TEXT NOT NULL DEFAULT '',
            run_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'request',
            mode TEXT NOT NULL DEFAULT 'send',
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO messages (
            id, from_addr, to_addr, bead_id, run_id, kind, mode, body, created_at
        ) VALUES (
            'legacy-msg-1', 'human', 'dev-host-1/t1', 'bd-old', '', 'request', 'send', 'Old msg', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.close()

    sent_calls: list[tuple[str, str]] = []
    fail_targets: set[str] = set()

    def fake_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        if addr in fail_targets:
            return False, {"kind": "hc_error", "message": "temporary send error"}
        sent_calls.append((addr, body))
        return True, {"ok": True}

    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hc_sender=fake_sender,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    transport = SyncASGITransport(app)
    try:
        with (
            HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub,
            httpx.Client(base_url="http://testserver", transport=transport) as raw,
        ):
            # Legacy row defaults cleanly to delivered
            legacy = store.get_message("legacy-msg-1")
            assert legacy is not None
            assert legacy["status"] == "delivered"
            assert legacy["from_agent"] == ""
            assert legacy["to_agent"] == ""
            assert legacy["project"] == ""
            assert legacy["attempts"] == 0

            # Active local Mac run on bare "t5" so bare "t5" is recognized as belonging to "local"
            local_run = hub.create_run_intent("", "michael", "local", terminal="t5", is_temp=False)
            hub.update_run(local_run["id"], status="running")

            # Post queued messages across projects and targets
            q_first_bare = hub.post_message(
                "dev-host-1/t2",
                "t188",
                "First for t188",
                bead_id="bd-1",
                kind="report",
                mode="send",
                status="queued",
                from_agent="coder",
                to_agent="michael",
                project="cloaks-in-the-dark",
            )
            assert q_first_bare["status"] == "queued"
            assert q_first_bare["delivered_at"] is None

            q_second_qual = hub.post_message(
                "dev-host-1/t3",
                "dev-host-1/t188",
                "Second for t188",
                bead_id="bd-2",
                kind="report",
                mode="send",
                status="queued",
                from_agent="reviewer",
                to_agent="michael",
                project="cloaks-in-the-dark",
            )
            q_done_target = hub.post_message(
                "human",
                "dev-host-1/t190",
                "To done terminal",
                status="queued",
                from_agent="human",
                to_agent="ilsa",
                project="cloaks-in-the-dark",
            )
            q_busy_target = hub.post_message(
                "human",
                "dev-host-1/t191",
                "To working terminal",
                status="queued",
                from_agent="human",
                to_agent="liesel",
                project="cloaks-in-the-dark",
            )
            q_blocked_target = hub.post_message(
                "human",
                "dev-host-1/t192",
                "To blocked terminal",
                status="queued",
                from_agent="human",
                to_agent="greta",
                project="flatland",
            )
            q_exited_target = hub.post_message(
                "human",
                "dev-host-1/t404",
                "To missing terminal",
                status="queued",
                from_agent="human",
                to_agent="coder",
                project="cloaks-in-the-dark",
            )
            q_finished_target = hub.post_message(
                "human",
                "dev-host-1/t405",
                "To finished terminal",
                status="queued",
                from_agent="human",
                to_agent="coder",
                project="cloaks-in-the-dark",
            )
            q_local_mac = hub.post_message(
                "dev-host-1/t2",
                "local/t9",
                "To invisible local Mac",
                status="queued",
                from_agent="coder",
                to_agent="michael",
                project="cloaks-in-the-dark",
            )
            q_local_bare = hub.post_message(
                "dev-host-1/t2",
                "t5",
                "To bare t5 (resolved against observer dev-host-1, missing there)",
                status="queued",
                from_agent="coder",
                to_agent="michael",
                project="cloaks-in-the-dark",
            )

            # Query filters on GET /messages
            assert len(hub.list_messages(status="queued", project="cloaks-in-the-dark")) == 8
            assert len(hub.list_messages(status="queued", project="flatland")) == 1
            assert [m["id"] for m in hub.list_messages(to_addr="dev-host-1/t191")] == [q_busy_target["id"]]

            snapshot = realistic_snapshot(
                machines=[{"name": "local-dev", "state": "disconnected"}],
                terminals=[
                    {"address": "t188", "state": "live", "status": "idle"},
                    {"address": "t190", "state": "live", "status": "done"},
                    {"address": "t191", "state": "live", "status": "working"},
                    {"address": "t192", "state": "live", "status": "blocked"},
                    {"address": "t405", "state": "finished", "exit_code": 0},
                ],
            )

            # Tick 1: delivers first t188 + t190 (done), skips local/*, marks t404/t405 & bare t5 (observer-local) failed, leaves working/blocked & 2nd t188 queued
            tick1_resp = raw.post("/messages/deliver", json=snapshot, headers=_auth_headers())
            assert tick1_resp.status_code == 200
            tick1 = tick1_resp.json()
            assert [m["id"] for m in tick1["delivered"]] == [q_first_bare["id"], q_done_target["id"]]
            assert {m["id"] for m in tick1["failed"]} == {
                q_exited_target["id"],
                q_finished_target["id"],
                q_local_bare["id"],
            }
            assert tick1["skipped"] == 1
            assert sent_calls == [
                ("t188", "First for t188"),
                ("t190", "To done terminal"),
            ]

            assert store.get_message(q_first_bare["id"])["status"] == "delivered"
            assert store.get_message(q_first_bare["id"])["delivered_at"] is not None
            assert store.get_message(q_first_bare["id"])["attempts"] == 1
            assert store.get_message(q_second_qual["id"])["status"] == "queued"
            assert store.get_message(q_busy_target["id"])["status"] == "queued"
            assert store.get_message(q_blocked_target["id"])["status"] == "queued"
            assert store.get_message(q_exited_target["id"])["status"] == "failed"
            assert store.get_message(q_exited_target["id"])["last_error"] == "target terminal exited"
            assert store.get_message(q_finished_target["id"])["status"] == "failed"
            assert store.get_message(q_local_mac["id"])["status"] == "queued"
            assert store.get_message(q_local_bare["id"])["status"] == "failed"

            # Tick 2: delivers the 2nd FIFO message to t188 (local_send_addr stripped to "t188")
            sent_calls.clear()
            tick2_resp = raw.post("/messages/deliver", json=snapshot, headers=_auth_headers())
            assert tick2_resp.status_code == 200
            tick2 = tick2_resp.json()
            assert [m["id"] for m in tick2["delivered"]] == [q_second_qual["id"]]
            assert sent_calls == [("t188", "Second for t188")]

            # Transient send failure increments attempts with backoff and marks failed once max_attempts reached
            q_retry = hub.post_message(
                "human",
                "dev-host-1/t188",
                "Retry test",
                status="queued",
            )
            fail_targets.add("t188")
            t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
            r_fail_1 = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=fake_sender,
                hub_machine="dev-host-1",
                max_attempts=2,
                now_ts=t0,
            )
            assert len(r_fail_1["errors"]) == 1
            after_1 = store.get_message(q_retry["id"])
            assert after_1["status"] == "queued"
            assert after_1["attempts"] == 1
            assert after_1["next_retry_at"] == (t0 + timedelta(seconds=5)).isoformat()
            assert "temporary send error" in after_1["last_error"]

            # Before backoff expires, retry is deferred without consuming attempts
            r_defer = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=fake_sender,
                hub_machine="dev-host-1",
                max_attempts=2,
                now_ts=t0 + timedelta(seconds=2),
            )
            assert r_defer["errors"] == []
            assert r_defer["deferred"] >= 1
            assert store.get_message(q_retry["id"])["attempts"] == 1

            r_fail_2 = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=fake_sender,
                hub_machine="dev-host-1",
                max_attempts=2,
                now_ts=t0 + timedelta(seconds=5),
            )
            assert [m["id"] for m in r_fail_2["failed"]] == [q_retry["id"]]
            assert store.get_message(q_retry["id"])["status"] == "failed"
            assert store.get_message(q_retry["id"])["attempts"] == 2
            assert store.get_message(q_retry["id"])["next_retry_at"] is None
            fail_targets.clear()

            # Strict per-target FIFO blocking: transient failure on msg #1 must block msg #2 in the same tick
            sent_calls.clear()
            q_fifo_1 = hub.post_message(
                "human",
                "dev-host-1/t188",
                "FIFO first",
                status="queued",
            )
            q_fifo_2 = hub.post_message(
                "human",
                "dev-host-1/t188",
                "FIFO second",
                status="queued",
            )
            fail_targets.add("t188")
            r_fifo_blocked = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=fake_sender,
                hub_machine="dev-host-1",
                max_attempts=5,
                now_ts=datetime.now(UTC) - timedelta(seconds=10),
            )
            assert r_fifo_blocked["delivered"] == []
            assert r_fifo_blocked["deferred"] >= 1
            assert len(r_fifo_blocked["errors"]) == 1
            assert sent_calls == []
            assert store.get_message(q_fifo_1["id"])["status"] == "queued"
            assert store.get_message(q_fifo_1["id"])["attempts"] == 1
            assert store.get_message(q_fifo_2["id"])["status"] == "queued"
            assert store.get_message(q_fifo_2["id"])["attempts"] == 0
            fail_targets.clear()

            r_fifo_tick_a = raw.post("/messages/deliver", json=snapshot, headers=_auth_headers()).json()
            assert [m["id"] for m in r_fifo_tick_a["delivered"]] == [q_fifo_1["id"]]
            r_fifo_tick_b = raw.post("/messages/deliver", json=snapshot, headers=_auth_headers()).json()
            assert [m["id"] for m in r_fifo_tick_b["delivered"]] == [q_fifo_2["id"]]
            assert sent_calls == [("t188", "FIFO first"), ("t188", "FIFO second")]

            # Manual override POST /messages/{id}/deliver succeeds even when target is working!
            sent_calls.clear()
            override_resp = raw.post(f"/messages/{q_busy_target['id']}/deliver", json=snapshot, headers=_auth_headers())
            assert override_resp.status_code == 200
            override_res = override_resp.json()
            assert override_res["status"] == "delivered"
            assert override_res["attempts"] == 1
            assert sent_calls == [("t191", "To working terminal")]

            # Manual override on already-delivered -> 400
            already_resp = raw.post(f"/messages/{q_busy_target['id']}/deliver", json=snapshot, headers=_auth_headers())
            assert already_resp.status_code == 400

            # Manual override on invisible target -> 400
            invis_resp = raw.post(f"/messages/{q_local_mac['id']}/deliver", json=snapshot, headers=_auth_headers())
            assert invis_resp.status_code == 400

            # Manual override on missing message -> 404
            miss_resp = raw.post("/messages/no-such-msg/deliver", json=snapshot, headers=_auth_headers())
            assert miss_resp.status_code == 404

            # PATCH /messages/{id} updates status and rejects invalid status with 400
            patched = hub.update_message(q_blocked_target["id"], status="failed", last_error="manual cancel")
            assert patched["status"] == "failed"
            assert patched["last_error"] == "manual cancel"
    finally:
        app.state.store.close()


def test_existing_queue_is_indexed_on_upgrade_and_tracks_status_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from herdr_team.hub import migrations

    db = tmp_path / "pre-target-index.db"
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 5])
        store = HubStore(db)
        try:
            old = store.post_message(from_addr="human", to_addr="core:H/t1", body="older", status="queued")
            newer = store.post_message(from_addr="human", to_addr="core:H/t1", body="newer", status="queued")
        finally:
            store.close()

    store = HubStore(db)
    try:
        snap = {"terminals": [{"address": "core:H/t1", "machine": "core:H"}]}
        tick = deliver_queued_messages_once(store, snap, hc_sender=lambda *_: True, hub_machine="core:H")
        assert tick["checked"] == 2
        assert [msg["id"] for msg in tick["delivered"]] == [old["id"]]
        store.delete_message(newer["id"])
        store.update_message(old["id"], {"status": "queued"})
        tick = deliver_queued_messages_once(store, snap, hc_sender=lambda *_: True, hub_machine="core:H")
        assert tick["checked"] == 1
        assert [msg["id"] for msg in tick["delivered"]] == [old["id"]]
        assert deliver_queued_messages_once(store, snap, hub_machine="core:H")["checked"] == 0
    finally:
        store.close()
