"""Tests for team-hub SQLite migrations, transaction atomicity, and /snapshot ETag/304 behavior."""

from __future__ import annotations

from pathlib import Path

import pytest

from herdr_team.hub_server import (
    HubStore,
)


def test_schema_version_fresh_db_and_reopen_idempotent(tmp_path: Path) -> None:
    from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS, run_migrations

    db_path = tmp_path / "fresh_schema.db"
    store = HubStore(db_path)
    try:
        rows = store._conn.execute("SELECT version, applied_at FROM schema_version ORDER BY version ASC").fetchall()
        expected_versions = [v for v, _ in MIGRATIONS]
        assert [int(r["version"]) for r in rows] == expected_versions
        assert expected_versions[-1] == LATEST_SCHEMA_VERSION
        first_applied = {int(r["version"]): str(r["applied_at"]) for r in rows}
        assert all(ts for ts in first_applied.values())

        # Re-running migrations directly on the open connection is a no-op
        assert run_migrations(store._conn) == LATEST_SCHEMA_VERSION
    finally:
        store.close()

    # Reopening HubStore on the same DB preserves schema_version rows unchanged
    store2 = HubStore(db_path)
    try:
        rows2 = store2._conn.execute("SELECT version, applied_at FROM schema_version ORDER BY version ASC").fetchall()
        second_applied = {int(r["version"]): str(r["applied_at"]) for r in rows2}
        assert second_applied == first_applied

        tables = {
            str(r[0]) for r in store2._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {
            "schema_version",
            "runs",
            "messages",
            "questions",
            "automations",
            "automation_runs",
            "notes",
            "team_presets",
            "agent_state",
            "hub_settings",
            "context_rules",
            "webhooks",
            "webhook_events",
        }.issubset(tables)
    finally:
        store2.close()


def test_schema_version_legacy_v0_db_migrates_without_data_loss(tmp_path: Path) -> None:
    import sqlite3

    from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS

    db_path = tmp_path / "legacy_v0_full.db"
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
            id, bead_id, agent, machine, terminal, status, started_at, updated_at
        ) VALUES (
            'v0-run-1', 'bd-v0', 'coder', 'dev-host-1', 'dev-host-1/t1',
            'completed', '2026-01-01T00:00:00+00:00', '2026-01-01T00:05:00+00:00'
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
            'v0-team', 'Legacy V0 Team', '[{"agent":"coder","count":1}]', '2026-01-01T00:00:00+00:00'
        );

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
            id, from_addr, to_addr, bead_id, body, created_at
        ) VALUES (
            'v0-msg-1', 'human', 'dev-host-1/t1', 'bd-v0', 'legacy body', '2026-01-01T00:00:00+00:00'
        );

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
            updated_at TEXT NOT NULL
        );
        INSERT INTO automations (
            id, name, agent, prompt, interval_sec, enabled, next_run_at, created_at, updated_at
        ) VALUES (
            'v0-auto-1', 'v0-auto', 'planner', 'Triage', 900, 1,
            '2026-01-01T00:15:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );

        CREATE TABLE automation_runs (
            id TEXT PRIMARY KEY,
            automation_id TEXT NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            run_id TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            ended_at TEXT
        );
        INSERT INTO automation_runs (
            id, automation_id, status, started_at
        ) VALUES (
            'v0-ar-1', 'v0-auto-1', 'succeeded', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.close()

    store = HubStore(db_path)
    try:
        version_rows = store._conn.execute("SELECT version FROM schema_version ORDER BY version ASC").fetchall()
        assert [int(r["version"]) for r in version_rows] == [v for v, _ in MIGRATIONS]
        assert int(version_rows[-1]["version"]) == LATEST_SCHEMA_VERSION

        run = store.get_run("v0-run-1")
        assert run is not None
        assert run["bead_id"] == "bd-v0"
        assert run["keep_worktree"] == "on_dirty"
        assert run["project"] == ""
        assert run["is_temp"] is True
        assert run["last_turn"] == 0
        assert run["last_osc_status"] == ""
        assert run["idle_since"] is None
        assert run["notified_idle_turn"] == -1
        assert run["notified_blocked_turn"] == -1
        assert run["notified_error_turn"] == -1
        assert run["crash_notified"] is False
        assert run["reconciler_added_failed"] is False
        assert run["last_healed_at"] is None

        team = store.get_team("v0-team")
        assert team is not None
        assert team["project"] == ""
        assert team["repo"] == ""

        msg = store.get_message("v0-msg-1")
        assert msg is not None
        assert msg["body"] == "legacy body"
        assert msg["status"] == "delivered"
        assert msg["from_agent"] == ""
        assert msg["to_agent"] == ""
        assert msg["project"] == ""
        assert msg["attempts"] == 0
        assert msg["last_error"] == ""

        auto = store.get_automation("v0-auto-1")
        assert auto is not None
        assert auto["schedule_kind"] == "interval"
        assert auto["schedule_spec"] == ""
        assert auto["timezone"] == "UTC"
        assert auto["target_mode"] == "temp"
        assert auto["team_slug"] == ""
        assert auto["project"] == ""
        assert auto["bypass_permissions"] is False

        ar_rows = store.list_automation_runs(automation_id="v0-auto-1")
        assert len(ar_rows) == 1
        assert ar_rows[0]["trigger_source"] == "schedule"
        assert ar_rows[0]["terminal"] == ""
        assert ar_rows[0]["bead_id"] == ""

        # Newly created tables (e.g. webhooks, context_rules) are operational post-migration
        wh, secret = store.create_webhook(
            slug="v0-migrated-hook",
            name="V0 Migrated Hook",
            agent="coder",
        )
        assert wh["slug"] == "v0-migrated-hook"
        assert secret.startswith("whsec_")
    finally:
        store.close()


@pytest.mark.parametrize("iso_level", [None, ""])
def test_schema_version_migration_atomicity_rolls_back_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, iso_level: str | None
) -> None:
    import sqlite3

    from herdr_team.hub import migrations

    db_path = tmp_path / f"atomic_{'none' if iso_level is None else 'default'}.db"
    conn = sqlite3.connect(str(db_path), isolation_level=iso_level)
    try:
        assert migrations.run_migrations(conn) == migrations.LATEST_SCHEMA_VERSION

        failing_version = migrations.LATEST_SCHEMA_VERSION + 1

        def _failing_migration(c: sqlite3.Connection) -> None:
            c.execute("CREATE TABLE partial_migration_artifact (id INTEGER PRIMARY KEY)")
            raise RuntimeError("boom during migration")

        monkeypatch.setattr(
            migrations,
            "MIGRATIONS",
            [*migrations.MIGRATIONS, (failing_version, _failing_migration)],
        )

        with pytest.raises(RuntimeError, match="boom during migration"):
            migrations.run_migrations(conn)

        assert not conn.in_transaction
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        assert "partial_migration_artifact" not in tables
        versions = [
            int(r[0]) for r in conn.execute("SELECT version FROM schema_version ORDER BY version ASC").fetchall()
        ]
        assert failing_version not in versions
        assert versions[-1] == migrations.LATEST_SCHEMA_VERSION
    finally:
        conn.close()


def test_store_tx_rolls_back_without_advancing_revision_on_failure(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "tx_rollback.db")
    try:
        rev_before = store.revision
        with pytest.raises(RuntimeError, match="boom"), store._tx() as conn:
            conn.execute(
                "INSERT INTO hub_settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("tx_probe", "should_rollback", "2026-01-01T00:00:00Z"),
            )
            raise RuntimeError("boom")

        assert store.revision == rev_before
        assert store.get_setting("tx_probe") is None
        assert not store._conn.in_transaction

        # Explicit ROLLBACK inside _tx (early non-error exit) also avoids commit & revision bump
        with store._tx() as conn:
            conn.execute(
                "INSERT INTO hub_settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("tx_probe_2", "rolled_back", "2026-01-01T00:00:00Z"),
            )
            conn.execute("ROLLBACK")

        assert store.revision == rev_before
        assert store.get_setting("tx_probe_2") is None
        assert not store._conn.in_transaction

        # bump_revision=False commits cleanly without advancing revision
        with store._tx(bump_revision=False) as conn:
            conn.execute(
                "INSERT INTO hub_settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("tx_probe_3", "no_bump", "2026-01-01T00:00:00Z"),
            )
        assert store.revision == rev_before
        assert store.get_setting("tx_probe_3") == "no_bump"

        # Default commit advances revision by 1
        with store._tx() as conn:
            conn.execute(
                "INSERT INTO hub_settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("tx_probe_4", "committed", "2026-01-01T00:00:00Z"),
            )
        assert store.revision == rev_before + 1
        assert store.get_setting("tx_probe_4") == "committed"
    finally:
        store.close()


def test_store_revision_write_failure_rolls_back_mutation(tmp_path: Path) -> None:
    import sqlite3

    store = HubStore(tmp_path / "rev_rollback.db")
    try:
        # Install a real SQLite trigger that aborts when snapshot_boot_revision is persisted
        store._conn.execute(
            """
            CREATE TRIGGER fail_boot_rev_write
            BEFORE UPDATE ON hub_settings
            WHEN NEW.key = 'snapshot_boot_revision'
            BEGIN
                SELECT RAISE(ABORT, 'injected_revision_write_failure');
            END
            """
        )

        # Arm every write so _advance_revision_locked hits the 500-tick persistence threshold
        def _arm_threshold() -> None:
            store._persisted_boot_revision = store._revision - 499

        rev_before = store.revision
        boot_before = store._persisted_boot_revision

        # Seed a repairable row and an automation before arming the trigger
        with store._tx(bump_revision=False) as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    id, bead_id, agent, machine, terminal, lead_addr,
                    status, hops, max_hops, worktree_kept, is_temp,
                    started_at, updated_at, identity_state
                ) VALUES ('run-rep-1', '', 'coder', 'local', '', '',
                    'completed', 0, 20, 0, 1,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'unresolved')
                """
            )
            conn.execute(
                """
                INSERT INTO identity_repairs (
                    id, entity_type, row_id, field, old_value, reason, status, created_at
                ) VALUES ('rep-1', 'runs', 'run-rep-1', 'machine', 'local', 'legacy', 'unresolved',
                    '2026-01-01T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO automations (
                    id, name, agent, machine, repo, prompt, interval_sec,
                    enabled, next_run_at, last_run_at, created_at, updated_at
                ) VALUES ('auto-seed', 'seed', 'coder', '', '', 'run', 3600,
                    1, '2099-01-01T00:00:00Z', NULL,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """
            )
        store._persisted_boot_revision = boot_before

        mutations = [
            lambda: store.set_setting("k_fail", "v_fail"),
            lambda: store.create_note(body="note should rollback", agent="coder"),
            lambda: store.create_question(bead_id="bd-fail", question="Will rollback?"),
            lambda: store.upsert_team({"slug": "fail-team", "name": "Fail Team", "members": [{"agent": "coder"}]}),
            lambda: store.create_automation(name="fail-auto", agent="coder", prompt="run"),
            lambda: store.record_automation_run(automation_id="auto-seed", status="failed"),
            lambda: store.create_context_rule(name="fail-rule", body="Always check."),
            lambda: store.create_webhook(slug="fail-hook", name="Fail Hook", agent="coder"),
            lambda: store.apply_identity_repairs(
                [
                    {
                        "entity_type": "runs",
                        "row_id": "run-rep-1",
                        "field": "machine",
                        "expected_old_value": "local",
                        "replacement": "core:0123456789abcdef0123456789abcdef",
                        "evidence": "test",
                    }
                ]
            ),
        ]

        for mutate in mutations:
            _arm_threshold()
            armed_boot = store._persisted_boot_revision
            with pytest.raises(sqlite3.IntegrityError, match="injected_revision_write_failure"):
                mutate()
            assert not store._conn.in_transaction
            assert store.revision == rev_before
            assert store._persisted_boot_revision == armed_boot
        store._persisted_boot_revision = boot_before

        assert store.get_setting("k_fail") is None
        assert store.list_notes() == []
        assert store.list_questions() == []
        assert store.list_teams() == []
        assert [a["id"] for a in store.list_automations()] == ["auto-seed"]
        assert store.list_automation_runs() == []
        assert store.list_context_rules() == []
        assert store.list_webhooks() == []
        rep_row = store.get_run("run-rep-1")
        assert rep_row is not None and rep_row["machine"] == "local"
        assert rep_row["identity_state"] == "unresolved"
    finally:
        store.close()


def test_v14_migration_backfills_worktree_dir_kept_and_branch_kept(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy_v13.db"
    store = HubStore(db_path)
    _, r_kept_with_br = store.create_run_intent(
        bead_id="bd-v12-1",
        agent="coder",
        machine="local",
        worktree="/tmp/wt1",
        branch="bead/bd-1",
    )
    _, r_kept_no_br = store.create_run_intent(
        bead_id="bd-v12-2",
        agent="coder",
        machine="local",
        worktree="/tmp/wt2",
        branch="",
    )
    _, r_cleaned = store.create_run_intent(
        bead_id="bd-v12-3",
        agent="coder",
        machine="local",
        worktree="/tmp/wt3",
        branch="bead/bd-3",
    )
    store.update_run(r_cleaned["id"], {"worktree_kept": False})
    store.close()

    # Simulate a pre-v14 DB lacking worktree_dir_kept / branch_kept columns
    conn = sqlite3.connect(str(db_path))
    conn.execute("ALTER TABLE runs DROP COLUMN worktree_dir_kept")
    conn.execute("ALTER TABLE runs DROP COLUMN branch_kept")
    conn.execute("DELETE FROM schema_version WHERE version >= 14")
    conn.commit()
    conn.close()

    store2 = HubStore(db_path)
    try:
        got1 = store2.get_run(r_kept_with_br["id"])
        got2 = store2.get_run(r_kept_no_br["id"])
        got3 = store2.get_run(r_cleaned["id"])
        assert got1 is not None and got1["worktree_dir_kept"] is True and got1["branch_kept"] is True
        assert got2 is not None and got2["worktree_dir_kept"] is True and got2["branch_kept"] is False
        assert got3 is not None and got3["worktree_dir_kept"] is False and got3["branch_kept"] is False
    finally:
        store2.close()


def test_migration_v19_indexes_present_and_used(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "idx.db")
    try:
        indexes = {
            str(r[0]) for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        expected_indexes = {
            "idx_runs_started",
            "idx_automations_enabled_next",
            "idx_webhook_events_webhook_status",
            "idx_messages_bead",
            "idx_messages_project",
            "idx_messages_to_created",
            "idx_questions_created",
        }
        assert expected_indexes.issubset(indexes)

        plans = [
            store._conn.execute("EXPLAIN QUERY PLAN SELECT * FROM runs ORDER BY started_at DESC LIMIT 200").fetchall(),
            store._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM webhook_events WHERE webhook_id = 'w1' AND status = 'held'"
            ).fetchall(),
            store._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM messages WHERE bead_id = 'b1' ORDER BY created_at DESC LIMIT 50"
            ).fetchall(),
            store._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM messages WHERE project = 'p1' ORDER BY created_at DESC LIMIT 50"
            ).fetchall(),
            store._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM messages WHERE to_addr = 'a/t1' ORDER BY created_at DESC LIMIT 50"
            ).fetchall(),
            store._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM questions WHERE status != 'pending' ORDER BY created_at DESC LIMIT 100"
            ).fetchall(),
        ]
        for plan in plans:
            details = " ".join(str(row["detail"]) for row in plan)
            assert "USING INDEX" in details or "USING COVERING INDEX" in details, details
    finally:
        store.close()


def test_store_runs_module_reexports_and_line_budget() -> None:
    from herdr_team.hub import store_core as store_core_mod
    from herdr_team.hub import store_runs as store_runs_mod
    from herdr_team.hub import store_runs_watchdog as watchdog_mod

    for attr in (
        "RunsRepo",
        "DEFAULT_CRASH_REARM_COOLDOWN_SEC",
        "_UNSET",
        "_in_crash_cooldown",
        "row_to_run",
    ):
        assert hasattr(store_runs_mod, attr), f"Missing expected store_runs attribute: {attr}"
    assert hasattr(watchdog_mod, "RunsWatchdogRepo")

    for method in (
        "transition_active_run_exited_with_notice",
        "transition_active_run_exited",
        "claim_deferred_crash_notice",
        "heal_exited_run",
        "adopt_starting_run",
        "update_run_activity",
        "claim_watchdog_batch",
        "claim_run_watchdog_notice",
        "claim_watchdog_notice_with_message",
    ):
        assert hasattr(watchdog_mod.RunsWatchdogRepo, method), f"Missing RunsWatchdogRepo method: {method}"
        assert hasattr(store_core_mod.HubStore, method), f"Missing HubStore method: {method}"

    for mod in (store_runs_mod, watchdog_mod):
        mod_path = Path(mod.__file__ or "")
        assert len(mod_path.read_text(encoding="utf-8").splitlines()) <= 800


def test_hub_database_and_composed_repositories(tmp_path: Path) -> None:
    from herdr_team.hub.core_repo import CoreRepo
    from herdr_team.hub.db import HubDatabase
    from herdr_team.hub.store_leases import LeasesRepo
    from herdr_team.hub.store_messages import MessagesRepo
    from herdr_team.hub.store_questions import QuestionsRepo
    from herdr_team.hub.store_runs import RunsRepo
    from herdr_team.hub.store_runs_watchdog import RunsWatchdogRepo

    db = HubDatabase(tmp_path / "standalone_db.db")
    try:
        rev0 = db.revision
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO hub_settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("custom_key", "val", "2026-01-01T00:00:00Z"),
            )
        assert db.revision == rev0 + 1
        assert db.bump_revision() == rev0 + 2
        core = CoreRepo(db)
        assert core.get_setting("custom_key") == "val"
    finally:
        db.close()
    assert db.is_closed

    store = HubStore(tmp_path / "composed.db")
    try:
        assert isinstance(store.db, HubDatabase)
        assert isinstance(store.core, CoreRepo)
        assert isinstance(store.runs, RunsRepo)
        assert isinstance(store.watchdog, RunsWatchdogRepo)
        assert isinstance(store.questions, QuestionsRepo)
        assert isinstance(store.leases, LeasesRepo)
        assert isinstance(store.messages, MessagesRepo)
        assert store._conn is store.db.conn
        assert store._lock is store.db.lock
        assert store._delivery_lock is store.messages.delivery_lock
        assert store._pending_message_acks is store.messages.pending_message_acks

        code, run = store.runs.create_run_intent(
            bead_id="bd-comp-1",
            agent="coder",
            machine="local",
            terminal="local/t1",
        )
        assert code == 201
        lease = store.leases.get_bead_lease("bd-comp-1")
        assert lease is not None and lease["run_id"] == run["id"]
        msg = store.messages.post_message(from_addr="local/t0", to_addr="local/t1", body="hi", status="queued")
        assert store.messages.get_message(msg["id"]) is not None
    finally:
        store.close()


def test_hub_store_remaining_composed_repositories(tmp_path: Path) -> None:
    import inspect

    from herdr_team.hub.store_automations import AutomationsRepo
    from herdr_team.hub.store_bead_watch import BeadWatchRepo
    from herdr_team.hub.store_chains import ChainsRepo
    from herdr_team.hub.store_context_rules import ContextRulesRepo
    from herdr_team.hub.store_copilot import CopilotRepo
    from herdr_team.hub.store_merge_queue import MergeQueueRepo
    from herdr_team.hub.store_runbooks import RunbooksRepo
    from herdr_team.hub.store_state import StateRepo
    from herdr_team.hub.store_webhook_events import WebhookEventsRepo
    from herdr_team.hub.store_webhooks import WebhooksRepo

    assert HubStore.__mro__ == (HubStore, object)
    store = HubStore(tmp_path / "composed_b.db")
    try:
        assert isinstance(store.automations, AutomationsRepo)
        assert isinstance(store.context_rules, ContextRulesRepo)
        assert isinstance(store.webhooks, WebhooksRepo)
        assert isinstance(store.webhook_events, WebhookEventsRepo)
        assert isinstance(store.chains, ChainsRepo)
        assert isinstance(store.merge_queue, MergeQueueRepo)
        assert isinstance(store.copilot, CopilotRepo)
        assert isinstance(store.runbooks, RunbooksRepo)
        assert isinstance(store.state, StateRepo)
        assert isinstance(store.bead_watch, BeadWatchRepo)

        # Signature preservation through HubStore facade delegators
        assert inspect.signature(store.create_automation) == inspect.signature(store.automations.create_automation)
        assert inspect.signature(store.create_webhook) == inspect.signature(store.webhooks.create_webhook)

        # AutomationsRepo handles wave and copilot schedule modes directly without MRO override
        digest_auto = store.automations.create_automation(
            name="digest",
            prompt="summarize fleet",
            target_mode="shepherd_digest",
        )
        assert digest_auto["target_mode"] == "shepherd_digest"
        assert digest_auto["agent"] == "shepherd"

        wave_auto = store.automations.create_automation(
            name="wave",
            kind="wave",
            epic_id="bd-epic-1",
            merge_into="main",
        )
        assert any(a["id"] == wave_auto["id"] for a in store.list_enabled_wave_automations())

        # ContextRulesRepo
        rule = store.context_rules.create_context_rule(name="always-test", body="Run pytest.")
        assert [r["id"] for r in store.list_context_rules()] == [rule["id"]]

        # WebhooksRepo (including CI loop state) & WebhookEventsRepo
        wh, _secret = store.webhooks.create_webhook(slug="ci-hook", name="CI Hook", agent="coder")
        ci_row = store.webhooks.record_ci_webhook_attempt(
            webhook_id=wh["id"],
            match_key="pr-1",
            check_name="lint",
        )
        assert ci_row["retries"] == 1
        assert store.get_webhook_ci_state(wh["id"], "pr-1")["retries"] == 1
        status, ev, _ = store.webhook_events.admit_webhook_event(
            webhook_id=wh["id"],
            webhook_slug=wh["slug"],
            webhook_name=wh["name"],
            replay_key="rk-1",
        )
        assert status == "created"
        assert ev is not None and store.get_webhook_event(ev["id"]) is not None

        # ChainsRepo
        chain = store.chains.create_chain(
            name="review-loop",
            steps=[{"id": "review", "agent": "reviewer", "on_pass": "complete", "on_fail": "escalate"}],
        )
        assert store.get_chain(chain["id"]) is not None

        # MergeQueueRepo & CoreRepo verify-cmd callback wiring
        store.core.update_settings(repo_verify_cmds={"default": "pytest -q"})
        assert store.read_runtime_settings().repo_verify_cmds["default"] == "pytest -q"
        code, mq_item = store.merge_queue.enqueue_merge_queue_item(repo=str(tmp_path), branch="bead/test-1")
        assert code == 201
        assert store.get_merge_queue_item(mq_item["id"]) is not None

        # CopilotRepo (with explicit messages & core dependencies)
        assert store.copilot.set_batch_watchdog_reports(True) is True
        prop = store.copilot.create_copilot_proposal(kind="triage", title="Retry run", run_id="run-1")
        assert store.get_copilot_proposal(prop["id"]) is not None

        # RunbooksRepo
        rb = store.runbooks.upsert_runbook(
            {
                "slug": "ship-feature",
                "name": "Ship Feature",
                "team": "core",
                "phases": [{"id": "build", "label": "Build"}],
                "beads": [{"id": "b1", "title": "Implement"}],
            }
        )
        assert store.get_runbook(rb["slug"]) is not None

        # StateRepo (notes, teams, role memory, launch batches)
        note = store.state.create_note(body="note-1", agent="coder")
        batch = store.state.create_team_launch_batch(team_slug="core", mode="lead", launch_key="lk-1")
        assert store.get_team_launch_batch(batch["id"]) is not None
        assert any(n["id"] == note["id"] for n in store.list_notes())

        snap = store.snapshot_state()
        assert len(snap["automations"]) == 2
        assert len(snap["context_rules"]) == 1
        assert len(snap["webhooks"]) == 1
        assert len(snap["webhook_events"]) == 1
        assert len(snap["chains"]) == 1
        assert len(snap["merge_queue"]) == 1
        assert len(snap["copilot_proposals"]) == 1
        assert len(snap["runbooks"]) == 1
        assert len(snap["notes"]) == 1
    finally:
        store.close()


def _schema_fingerprint(conn) -> dict[str, dict[str, object]]:
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    out: dict[str, dict[str, object]] = {}
    for tbl in tables:
        cols = [
            (str(r[1]), str(r[2]), int(r[3]), r[4], int(r[5]))
            for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
        ]
        idxs: dict[str, tuple[int, tuple[str, ...]]] = {}
        for idx_row in conn.execute(f"PRAGMA index_list({tbl})").fetchall():
            idx_name = str(idx_row[1])
            if idx_name.startswith("sqlite_autoindex_"):
                continue
            idx_cols = tuple(str(c[2]) for c in conn.execute(f"PRAGMA index_info({idx_name})").fetchall())
            idxs[idx_name] = (int(idx_row[2]), idx_cols)
        out[tbl] = {"cols": cols, "indexes": idxs}
    return out


def test_fresh_vs_upgraded_v0_and_v14_schema_parity(tmp_path: Path) -> None:
    import sqlite3

    from tests._hub_fixtures import seed_legacy_v14_db

    fresh_db = tmp_path / "fresh.db"
    v14_db = tmp_path / "upgraded_v14.db"
    v0_db = tmp_path / "upgraded_v0.db"

    seed_legacy_v14_db(v14_db)
    conn_v0 = sqlite3.connect(str(v0_db))
    conn_v0.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, bead_id TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT NOT NULL,
            repo TEXT NOT NULL DEFAULT '', worktree TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
            base_commit TEXT NOT NULL DEFAULT '', base_branch TEXT NOT NULL DEFAULT '',
            terminal TEXT NOT NULL DEFAULT '', lead_addr TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
            outcome TEXT, exit_code INTEGER, hops INTEGER NOT NULL DEFAULT 0,
            max_hops INTEGER NOT NULL DEFAULT 20, worktree_kept INTEGER NOT NULL DEFAULT 1,
            started_at TEXT NOT NULL, ended_at TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id TEXT PRIMARY KEY, from_addr TEXT NOT NULL, to_addr TEXT NOT NULL,
            bead_id TEXT NOT NULL DEFAULT '', run_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'request', mode TEXT NOT NULL DEFAULT 'send',
            body TEXT NOT NULL, created_at TEXT NOT NULL
        );
        """
    )
    conn_v0.close()

    fresh = HubStore(fresh_db)
    up14 = HubStore(v14_db)
    up0 = HubStore(v0_db)
    try:
        fp_fresh = _schema_fingerprint(fresh._conn)
        fp_up14 = _schema_fingerprint(up14._conn)
        fp_up0 = _schema_fingerprint(up0._conn)

        assert set(fp_fresh.keys()) == set(fp_up14.keys()) == set(fp_up0.keys())
        for tbl in sorted(fp_fresh):
            assert fp_fresh[tbl]["indexes"] == fp_up14[tbl]["indexes"], f"v14 index drift on {tbl}"
            assert fp_fresh[tbl]["indexes"] == fp_up0[tbl]["indexes"], f"v0 index drift on {tbl}"
            fresh_cols = {c[0]: c for c in fp_fresh[tbl]["cols"]}  # type: ignore[index]
            up14_cols = {c[0]: c for c in fp_up14[tbl]["cols"]}  # type: ignore[index]
            up0_cols = {c[0]: c for c in fp_up0[tbl]["cols"]}  # type: ignore[index]
            assert set(fresh_cols) == set(up14_cols), f"v14 column drift on {tbl}"
            assert set(fresh_cols) == set(up0_cols), f"v0 column drift on {tbl}"
            for col_name, spec in fresh_cols.items():
                assert spec[1] == up14_cols[col_name][1], f"v14 type drift on {tbl}.{col_name}"
                assert spec[1] == up0_cols[col_name][1], f"v0 type drift on {tbl}.{col_name}"
    finally:
        fresh.close()
        up14.close()
        up0.close()
