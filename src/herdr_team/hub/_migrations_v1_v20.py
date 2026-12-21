"""Historical SQLite schema migrations v1 through v20.

Note: `_BASE_SCHEMA_STMTS` includes columns historically back-folded from migrations
2, 8, 11, 12, 14, 18, and 24 so legacy v0/v1-era tables initialize cleanly. Fresh-vs-upgraded
schema parity (columns and indexes) is verified by `tests/test_hub_migrations.py`.
"""

from __future__ import annotations

import sqlite3

from herdr_team.hub.identity_repairs import (
    install_queue_target_triggers,
    quarantine_legacy_identities,
    rebuild_queue_targets,
)


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
    existing: set[str] | None = None,
) -> None:
    cols = existing if existing is not None else _table_columns(conn, table)
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        cols.add(column)


_BASE_SCHEMA_STMTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY,
        bead_id TEXT NOT NULL,
        agent TEXT NOT NULL,
        machine TEXT NOT NULL,
        project TEXT NOT NULL DEFAULT '',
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
        worktree_dir_kept INTEGER NOT NULL DEFAULT 1,
        branch_kept INTEGER NOT NULL DEFAULT 0,
        keep_worktree TEXT NOT NULL DEFAULT 'on_dirty',
        is_temp INTEGER NOT NULL DEFAULT 1,
        last_turn INTEGER NOT NULL DEFAULT 0,
        last_osc_status TEXT NOT NULL DEFAULT '',
        idle_since TEXT,
        notified_idle_turn INTEGER NOT NULL DEFAULT -1,
        notified_blocked_turn INTEGER NOT NULL DEFAULT -1,
        notified_error_turn INTEGER NOT NULL DEFAULT -1,
        crash_notified INTEGER NOT NULL DEFAULT 0,
        reconciler_added_failed INTEGER NOT NULL DEFAULT 0,
        last_healed_at TEXT,
        working_since TEXT,
        working_notified INTEGER NOT NULL DEFAULT 0,
        last_screen_sig TEXT NOT NULL DEFAULT '',
        screen_sig_streak INTEGER NOT NULL DEFAULT 0,
        loop_notified INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_runs_bead_status ON runs(bead_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)",
    """
    CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        from_addr TEXT NOT NULL,
        to_addr TEXT NOT NULL,
        bead_id TEXT NOT NULL DEFAULT '',
        run_id TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'request',
        mode TEXT NOT NULL DEFAULT 'send',
        body TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'delivered',
        from_agent TEXT NOT NULL DEFAULT '',
        to_agent TEXT NOT NULL DEFAULT '',
        project TEXT NOT NULL DEFAULT '',
        delivered_at TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS questions (
        id TEXT PRIMARY KEY,
        bead_id TEXT NOT NULL,
        run_id TEXT NOT NULL DEFAULT '',
        agent TEXT NOT NULL DEFAULT '',
        terminal TEXT NOT NULL DEFAULT '',
        lead_addr TEXT NOT NULL DEFAULT '',
        question TEXT NOT NULL,
        options_json TEXT NOT NULL DEFAULT '[]',
        recommended INTEGER,
        multi INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        answer TEXT,
        chosen_json TEXT,
        created_at TEXT NOT NULL,
        answered_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_questions_status ON questions(status, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS automations (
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
        kind TEXT NOT NULL DEFAULT 'schedule',
        epic_id TEXT NOT NULL DEFAULT '',
        auto_merge INTEGER NOT NULL DEFAULT 0,
        merge_into TEXT NOT NULL DEFAULT '',
        max_concurrent_runs INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS automation_runs (
        id TEXT PRIMARY KEY,
        automation_id TEXT NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
        status TEXT NOT NULL,
        run_id TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL,
        ended_at TEXT,
        trigger_source TEXT NOT NULL DEFAULT 'schedule',
        terminal TEXT NOT NULL DEFAULT '',
        bead_id TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_automation_runs_started ON automation_runs(started_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS notes (
        id TEXT PRIMARY KEY,
        agent TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'note',
        title TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL,
        bead_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS team_presets (
        slug TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        when_to_use TEXT NOT NULL DEFAULT '',
        project TEXT NOT NULL DEFAULT '',
        repo TEXT NOT NULL DEFAULT '',
        default_machine TEXT,
        launch_mode TEXT NOT NULL DEFAULT 'lead',
        lead TEXT,
        members_json TEXT NOT NULL,
        tags_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_state (
        scope TEXT NOT NULL,
        agent TEXT NOT NULL,
        handoff_md TEXT NOT NULL DEFAULT '',
        memory_md TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (scope, agent)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS hub_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS context_rules (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        scope_type TEXT NOT NULL DEFAULT 'global',
        scope_value TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 100,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_context_rules_scope ON context_rules(scope_type, scope_value)",
    """
    CREATE TABLE IF NOT EXISTS webhooks (
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        secret_hash TEXT NOT NULL,
        signing_secret TEXT NOT NULL,
        require_approval INTEGER NOT NULL DEFAULT 1,
        target_mode TEXT NOT NULL DEFAULT 'persistent',
        agent TEXT NOT NULL DEFAULT '',
        team_slug TEXT NOT NULL DEFAULT '',
        project TEXT NOT NULL DEFAULT '',
        machine TEXT NOT NULL DEFAULT '',
        repo TEXT NOT NULL DEFAULT '',
        bypass_permissions INTEGER NOT NULL DEFAULT 0,
        allow_unscoped INTEGER NOT NULL DEFAULT 0,
        prompt_template TEXT NOT NULL DEFAULT '',
        last_triggered_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS webhook_events (
        id TEXT PRIMARY KEY,
        webhook_id TEXT NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
        webhook_slug TEXT NOT NULL,
        webhook_name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'held',
        source_ip TEXT NOT NULL DEFAULT '',
        event_type TEXT NOT NULL DEFAULT '',
        headers_json TEXT NOT NULL DEFAULT '{}',
        payload_preview TEXT NOT NULL DEFAULT '',
        rendered_prompt TEXT NOT NULL DEFAULT '',
        run_id TEXT NOT NULL DEFAULT '',
        terminal TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        received_at TEXT NOT NULL,
        decided_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_webhook_events_received ON webhook_events(received_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_webhook_events_status ON webhook_events(status, received_at DESC)",
)


def _migration_1_base_schema(conn: sqlite3.Connection) -> None:
    for stmt in _BASE_SCHEMA_STMTS:
        conn.execute(stmt)


def _migration_2_runs_watchdog_columns(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "project", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "is_temp", "INTEGER NOT NULL DEFAULT 1", cols)
    _add_column_if_missing(conn, "runs", "last_turn", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "last_osc_status", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "idle_since", "TEXT", cols)
    _add_column_if_missing(conn, "runs", "notified_idle_turn", "INTEGER NOT NULL DEFAULT -1", cols)
    _add_column_if_missing(conn, "runs", "notified_blocked_turn", "INTEGER NOT NULL DEFAULT -1", cols)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_status_temp ON runs(status, is_temp)")


def _migration_3_team_presets_scope(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "team_presets")
    _add_column_if_missing(conn, "team_presets", "project", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "team_presets", "repo", "TEXT NOT NULL DEFAULT ''", cols)


def _migration_4_messages_delivery_queue(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "messages")
    _add_column_if_missing(conn, "messages", "status", "TEXT NOT NULL DEFAULT 'delivered'", cols)
    _add_column_if_missing(conn, "messages", "from_agent", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "messages", "to_agent", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "messages", "project", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "messages", "delivered_at", "TEXT", cols)
    _add_column_if_missing(conn, "messages", "attempts", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "messages", "last_error", "TEXT NOT NULL DEFAULT ''", cols)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_status_created ON messages (status, created_at ASC)")


def _migration_5_automations_v2(conn: sqlite3.Connection) -> None:
    auto_cols = _table_columns(conn, "automations")
    _add_column_if_missing(conn, "automations", "schedule_kind", "TEXT NOT NULL DEFAULT 'interval'", auto_cols)
    _add_column_if_missing(conn, "automations", "schedule_spec", "TEXT NOT NULL DEFAULT ''", auto_cols)
    _add_column_if_missing(conn, "automations", "timezone", "TEXT NOT NULL DEFAULT 'UTC'", auto_cols)
    _add_column_if_missing(conn, "automations", "target_mode", "TEXT NOT NULL DEFAULT 'temp'", auto_cols)
    _add_column_if_missing(conn, "automations", "team_slug", "TEXT NOT NULL DEFAULT ''", auto_cols)
    _add_column_if_missing(conn, "automations", "project", "TEXT NOT NULL DEFAULT ''", auto_cols)
    _add_column_if_missing(conn, "automations", "bypass_permissions", "INTEGER NOT NULL DEFAULT 0", auto_cols)

    ar_cols = _table_columns(conn, "automation_runs")
    _add_column_if_missing(conn, "automation_runs", "trigger_source", "TEXT NOT NULL DEFAULT 'schedule'", ar_cols)
    _add_column_if_missing(conn, "automation_runs", "terminal", "TEXT NOT NULL DEFAULT ''", ar_cols)
    _add_column_if_missing(conn, "automation_runs", "bead_id", "TEXT NOT NULL DEFAULT ''", ar_cols)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_runs_auto_started ON automation_runs(automation_id, started_at DESC)"
    )


def _migration_6_queue_targets(conn: sqlite3.Connection) -> None:
    # Keep per-address counts so ticks can skip entire backlogs with an index seek.
    conn.execute("CREATE TABLE IF NOT EXISTS queue_targets (to_addr TEXT PRIMARY KEY, queued_count INTEGER NOT NULL)")
    conn.execute("DELETE FROM queue_targets")
    conn.execute("""
        INSERT INTO queue_targets
        SELECT to_addr, COUNT(*) FROM messages WHERE status = 'queued' GROUP BY to_addr
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_queue_target_fifo ON messages(to_addr, created_at) WHERE status = 'queued'
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_queue_target_suffix ON queue_targets(substr(to_addr, instr(to_addr, '/') + 1))
    """)
    add = """
        INSERT INTO queue_targets VALUES (NEW.to_addr, 1)
        ON CONFLICT(to_addr) DO UPDATE SET queued_count = queued_count + 1;
    """
    remove = """
        UPDATE queue_targets SET queued_count = queued_count - 1 WHERE to_addr = OLD.to_addr;
        DELETE FROM queue_targets WHERE to_addr = OLD.to_addr AND queued_count = 0;
    """
    for name, event, condition, change in (
        ("insert", "INSERT", "NEW.status = 'queued'", add),
        ("delete", "DELETE", "OLD.status = 'queued'", remove),
        ("enqueue", "UPDATE OF status", "NEW.status = 'queued' AND OLD.status != 'queued'", add),
        ("dequeue", "UPDATE OF status", "OLD.status = 'queued' AND NEW.status != 'queued'", remove),
    ):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS queue_{name} AFTER {event} ON messages WHEN {condition} BEGIN {change} END"
        )


def _migration_7_dispatch_allow_unscoped(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(conn, "automations", "allow_unscoped", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "webhooks", "allow_unscoped", "INTEGER NOT NULL DEFAULT 0")


def _migration_8_runs_crash_and_error_tracking(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "notified_error_turn", "INTEGER NOT NULL DEFAULT -1", cols)
    _add_column_if_missing(conn, "runs", "crash_notified", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "reconciler_added_failed", "INTEGER NOT NULL DEFAULT 0", cols)


def _migration_9_message_delivery_lease(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "messages")
    _add_column_if_missing(conn, "messages", "delivery_owner", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "messages", "claim_token", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "messages", "lease_expires_at", "TEXT", cols)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_delivering_lease "
        "ON messages(status, lease_expires_at) WHERE status = 'delivering'"
    )


def _migration_10_automation_claim_lease(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "automations")
    _add_column_if_missing(conn, "automations", "claim_token", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "automations", "claim_expires_at", "TEXT", cols)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_automations_enabled_next ON automations(enabled, next_run_at)")


def _migration_11_runs_working_loop_watchdog(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "working_since", "TEXT", cols)
    _add_column_if_missing(conn, "runs", "working_notified", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "last_screen_sig", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "screen_sig_streak", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "loop_notified", "INTEGER NOT NULL DEFAULT 0", cols)


def _migration_12_runs_last_healed_at(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "last_healed_at", "TEXT", cols)


def _migration_13_message_next_retry(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "messages")
    _add_column_if_missing(conn, "messages", "next_retry_at", "TEXT", cols)


def _migration_14_runs_separate_cleanup_retention(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    had_dir = "worktree_dir_kept" in cols
    had_branch = "branch_kept" in cols
    _add_column_if_missing(conn, "runs", "worktree_dir_kept", "INTEGER NOT NULL DEFAULT 1", cols)
    _add_column_if_missing(conn, "runs", "branch_kept", "INTEGER NOT NULL DEFAULT 0", cols)
    if not had_dir:
        conn.execute("UPDATE runs SET worktree_dir_kept = COALESCE(worktree_kept, 1)")
    if not had_branch:
        conn.execute(
            "UPDATE runs SET branch_kept = CASE WHEN branch != '' AND COALESCE(worktree_kept, 1) = 1 THEN 1 ELSE 0 END"
        )


def _migration_15_absolute_machine_identity(conn: sqlite3.Connection) -> None:
    for table in (
        "runs",
        "messages",
        "questions",
        "automations",
        "webhooks",
        "automation_runs",
        "webhook_events",
    ):
        _add_column_if_missing(
            conn,
            table,
            "identity_state",
            "TEXT NOT NULL DEFAULT 'canonical'",
        )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS identity_repairs (
            id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            row_id TEXT NOT NULL,
            field TEXT NOT NULL,
            old_value TEXT NOT NULL,
            reason TEXT NOT NULL,
            proposed_value TEXT NOT NULL DEFAULT '',
            replacement_value TEXT NOT NULL DEFAULT '',
            evidence TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'unresolved',
            repaired_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(entity_type, row_id, field)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_identity_repairs_status ON identity_repairs(status, entity_type, row_id)"
    )

    quarantine_legacy_identities(conn)
    install_queue_target_triggers(conn)
    rebuild_queue_targets(conn)


def _migration_16_webhook_replay_keys(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_replay_keys (
            webhook_id TEXT NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
            replay_key TEXT NOT NULL,
            event_id TEXT NOT NULL REFERENCES webhook_events(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            PRIMARY KEY (webhook_id, replay_key)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_webhook_replay_keys_expires ON webhook_replay_keys(expires_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_webhook_events_webhook_received ON webhook_events(webhook_id, received_at DESC)"
    )


def _migration_17_run_runtime_and_launch_batches(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "harness", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "model", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "thinking", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "bypass_permissions", "INTEGER", cols)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS team_launch_batches (
            id TEXT PRIMARY KEY,
            team_slug TEXT NOT NULL,
            mode TEXT NOT NULL,
            bead_id TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            launch_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_progress',
            lead_terminal TEXT NOT NULL DEFAULT '',
            lead_was_started INTEGER NOT NULL DEFAULT 0,
            lead_dispatched INTEGER NOT NULL DEFAULT 0,
            members_json TEXT NOT NULL DEFAULT '[]',
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_team_launch_batches_key_status "
        "ON team_launch_batches(launch_key, status, updated_at DESC)"
    )


def _migration_18_run_keep_worktree(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(
        conn,
        "runs",
        "keep_worktree",
        "TEXT NOT NULL DEFAULT 'on_dirty'",
    )


def _migration_19_hot_query_indexes(conn: sqlite3.Connection) -> None:
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_automations_enabled_next ON automations(enabled, next_run_at)",
        "CREATE INDEX IF NOT EXISTS idx_webhook_events_webhook_status ON webhook_events(webhook_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_messages_bead ON messages(bead_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_project ON messages(project)",
        "CREATE INDEX IF NOT EXISTS idx_messages_to_created ON messages(to_addr, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_questions_created ON questions(created_at DESC)",
    ):
        conn.execute(stmt)


def _migration_20_shepherd_lease(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shepherd_lease (
            id TEXT PRIMARY KEY,
            owner TEXT NOT NULL DEFAULT '',
            claim_token TEXT NOT NULL DEFAULT '',
            machine TEXT NOT NULL DEFAULT '',
            terminal_addr TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
