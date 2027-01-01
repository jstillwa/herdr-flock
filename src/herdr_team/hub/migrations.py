"""Ordered, idempotent SQLite schema migrations tracked via schema_version."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from herdr_team.core.time import _utc_iso
from herdr_team.hub._migrations_v1_v20 import (
    _BASE_SCHEMA_STMTS,
    _add_column_if_missing,
    _migration_1_base_schema,
    _migration_2_runs_watchdog_columns,
    _migration_3_team_presets_scope,
    _migration_4_messages_delivery_queue,
    _migration_5_automations_v2,
    _migration_6_queue_targets,
    _migration_7_dispatch_allow_unscoped,
    _migration_8_runs_crash_and_error_tracking,
    _migration_9_message_delivery_lease,
    _migration_10_automation_claim_lease,
    _migration_11_runs_working_loop_watchdog,
    _migration_12_runs_last_healed_at,
    _migration_13_message_next_retry,
    _migration_14_runs_separate_cleanup_retention,
    _migration_15_absolute_machine_identity,
    _migration_16_webhook_replay_keys,
    _migration_17_run_runtime_and_launch_batches,
    _migration_18_run_keep_worktree,
    _migration_19_hot_query_indexes,
    _migration_20_shepherd_lease,
    _table_columns,
)


def _migration_21_handoffs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS handoffs (
            id TEXT PRIMARY KEY,
            bead_id TEXT NOT NULL,
            run_id TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL,
            requested_outcome TEXT NOT NULL DEFAULT '',
            artifacts_json TEXT NOT NULL DEFAULT '[]',
            files_json TEXT NOT NULL DEFAULT '[]',
            verification_cmd TEXT NOT NULL DEFAULT '',
            verification_exit_code INTEGER,
            next_step TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_handoffs_bead_created ON handoffs(bead_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_handoffs_run_created ON handoffs(run_id, created_at DESC)")


def _migration_22_bead_leases(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bead_leases (
            bead_id TEXT PRIMARY KEY,
            agent TEXT NOT NULL,
            run_id TEXT NOT NULL DEFAULT '',
            machine TEXT NOT NULL DEFAULT '',
            terminal TEXT NOT NULL DEFAULT '',
            lease_sec REAL NOT NULL DEFAULT 300.0,
            status TEXT NOT NULL DEFAULT 'active',
            escalation_stage TEXT NOT NULL DEFAULT 'none',
            breaker_reason TEXT NOT NULL DEFAULT '',
            escalated_at TEXT,
            interrupt_sent_at TEXT,
            released_at TEXT,
            release_reason TEXT NOT NULL DEFAULT '',
            heartbeat TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bead_leases_status_expires ON bead_leases(status, expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bead_leases_run ON bead_leases(run_id, status)")


def _migration_23_ci_loops_and_chains(conn: sqlite3.Connection) -> None:
    wh_cols = _table_columns(conn, "webhooks")
    _add_column_if_missing(conn, "webhooks", "ci_loop", "INTEGER NOT NULL DEFAULT 0", wh_cols)
    _add_column_if_missing(conn, "webhooks", "ci_max_retries", "INTEGER NOT NULL DEFAULT 3", wh_cols)
    _add_column_if_missing(conn, "webhooks", "payload_filter_json", "TEXT NOT NULL DEFAULT '{}'", wh_cols)

    we_cols = _table_columns(conn, "webhook_events")
    _add_column_if_missing(conn, "webhook_events", "bead_id", "TEXT NOT NULL DEFAULT ''", we_cols)
    _add_column_if_missing(conn, "webhook_events", "branch", "TEXT NOT NULL DEFAULT ''", we_cols)
    _add_column_if_missing(conn, "webhook_events", "retry_count", "INTEGER NOT NULL DEFAULT 0", we_cols)
    _add_column_if_missing(conn, "webhook_events", "escalated", "INTEGER NOT NULL DEFAULT 0", we_cols)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_ci_state (
            webhook_id TEXT NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
            match_key TEXT NOT NULL,
            bead_id TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '',
            run_id TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL DEFAULT '',
            terminal TEXT NOT NULL DEFAULT '',
            retries INTEGER NOT NULL DEFAULT 0,
            escalated INTEGER NOT NULL DEFAULT 0,
            last_check_name TEXT NOT NULL DEFAULT '',
            last_conclusion TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (webhook_id, match_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chains (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            trigger_event TEXT NOT NULL DEFAULT 'bead.review',
            project TEXT NOT NULL DEFAULT '',
            machine TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            max_hops INTEGER NOT NULL DEFAULT 5,
            max_cycles INTEGER NOT NULL DEFAULT 2,
            steps_json TEXT NOT NULL DEFAULT '[]',
            identity_state TEXT NOT NULL DEFAULT 'canonical',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chain_runs (
            id TEXT PRIMARY KEY,
            chain_id TEXT NOT NULL REFERENCES chains(id) ON DELETE CASCADE,
            chain_name TEXT NOT NULL DEFAULT '',
            bead_id TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'running',
            current_step_id TEXT NOT NULL DEFAULT '',
            current_run_id TEXT NOT NULL DEFAULT '',
            hops INTEGER NOT NULL DEFAULT 0,
            max_hops INTEGER NOT NULL DEFAULT 5,
            max_cycles INTEGER NOT NULL DEFAULT 2,
            step_visits_json TEXT NOT NULL DEFAULT '{}',
            history_json TEXT NOT NULL DEFAULT '[]',
            error TEXT NOT NULL DEFAULT '',
            identity_state TEXT NOT NULL DEFAULT 'canonical',
            started_at TEXT NOT NULL,
            ended_at TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chain_runs_bead_status ON chain_runs(bead_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chain_runs_started ON chain_runs(started_at DESC)")


def _migration_24_wave_automations(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "automations")
    _add_column_if_missing(conn, "automations", "kind", "TEXT NOT NULL DEFAULT 'schedule'", cols)
    _add_column_if_missing(conn, "automations", "epic_id", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "automations", "auto_merge", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "automations", "merge_into", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "automations", "max_concurrent_runs", "INTEGER", cols)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_automations_kind_enabled ON automations(kind, enabled)")


def _migration_25_run_events(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}')"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_events_run_id ON run_events(run_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_events_ts ON run_events(ts DESC)")


def _migration_27_merge_queue(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS merge_queue ("
        "id TEXT PRIMARY KEY, repo TEXT NOT NULL, repo_key TEXT NOT NULL, "
        "machine TEXT NOT NULL DEFAULT '', run_id TEXT NOT NULL DEFAULT '', "
        "bead_id TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '', "
        "terminal TEXT NOT NULL DEFAULT '', lead_addr TEXT NOT NULL DEFAULT '', "
        "project TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL, "
        "base_branch TEXT NOT NULL DEFAULT 'main', worktree TEXT NOT NULL DEFAULT '', "
        "verify_cmd TEXT NOT NULL DEFAULT '', allow_unverified INTEGER NOT NULL DEFAULT 0, "
        "close_on_merge INTEGER NOT NULL DEFAULT 0, yes INTEGER NOT NULL DEFAULT 0, "
        "status TEXT NOT NULL DEFAULT 'queued', phase TEXT NOT NULL DEFAULT 'queued', "
        "attempt INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, "
        "merge_commit TEXT NOT NULL DEFAULT '', rebased_commit TEXT NOT NULL DEFAULT '', "
        "error_code TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', "
        "output_excerpt TEXT NOT NULL DEFAULT '', conflict_files_json TEXT NOT NULL DEFAULT '[]', "
        "worktree_not_synced INTEGER NOT NULL DEFAULT 0, "
        "bounced_to TEXT NOT NULL DEFAULT '', bounced_msg_id TEXT NOT NULL DEFAULT '', "
        "claim_token TEXT NOT NULL DEFAULT '', claimed_at TEXT, "
        "identity_state TEXT NOT NULL DEFAULT 'canonical', created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, started_at TEXT, completed_at TEXT)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_merge_queue_repo_status_created ON merge_queue(repo_key, status, created_at ASC)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_merge_queue_bead_status ON merge_queue(bead_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_merge_queue_created ON merge_queue(created_at DESC)")


def _migration_26_run_groups(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "groups_json", "TEXT", cols)
    _add_column_if_missing(conn, "runs", "enforce_groups", "INTEGER", cols)


def _migration_28_shepherd_copilot(conn: sqlite3.Connection) -> None:
    note_cols = _table_columns(conn, "notes")
    _add_column_if_missing(conn, "notes", "contains_untrusted", "INTEGER NOT NULL DEFAULT 0", note_cols)
    _add_column_if_missing(conn, "notes", "untrusted_sources_json", "TEXT NOT NULL DEFAULT '[]'", note_cols)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS copilot_proposals (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            project TEXT NOT NULL DEFAULT '',
            bead_id TEXT NOT NULL DEFAULT '',
            run_id TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            recommended_action TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            log_excerpt TEXT NOT NULL DEFAULT '',
            untrusted_sources_json TEXT NOT NULL DEFAULT '[]',
            contains_untrusted INTEGER NOT NULL DEFAULT 0,
            decision_note TEXT NOT NULL DEFAULT '',
            executed_result_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_copilot_proposals_status_created ON copilot_proposals(status, created_at DESC)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_copilot_proposals_run_kind ON copilot_proposals(run_id, kind, status)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_copilot_proposals_bead_kind ON copilot_proposals(bead_id, kind, status)"
    )


def _migration_29_runbooks(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS runbooks (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            when_to_use TEXT NOT NULL DEFAULT '',
            team_slug TEXT NOT NULL DEFAULT 'coding',
            project TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            default_machine TEXT,
            launch_mode TEXT NOT NULL DEFAULT 'wave',
            merge_into TEXT NOT NULL DEFAULT 'main',
            auto_merge INTEGER NOT NULL DEFAULT 0,
            max_concurrent_runs INTEGER,
            phases_json TEXT NOT NULL DEFAULT '[]',
            gates_json TEXT NOT NULL DEFAULT '[]',
            exit_criteria_json TEXT NOT NULL DEFAULT '[]',
            epic_json TEXT NOT NULL DEFAULT '{}',
            beads_json TEXT NOT NULL DEFAULT '[]',
            tags_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS runbook_runs (
            id TEXT PRIMARY KEY,
            runbook_slug TEXT NOT NULL,
            epic_id TEXT NOT NULL,
            team_slug TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT 'wave',
            automation_id TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            merge_into TEXT NOT NULL DEFAULT 'main',
            phases_json TEXT NOT NULL DEFAULT '[]',
            gates_json TEXT NOT NULL DEFAULT '[]',
            exit_criteria_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runbook_runs_epic ON runbook_runs(epic_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runbook_runs_slug ON runbook_runs(runbook_slug, created_at DESC)")


def _migration_30_run_stall_tracking(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "stall_reason", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "stall_detail", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "stall_since", "TEXT", cols)
    _add_column_if_missing(conn, "runs", "turn_progressed_at", "TEXT", cols)
    _add_column_if_missing(conn, "runs", "stall_notified", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "stall_auto_interrupted", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "stall_dismissed", "INTEGER NOT NULL DEFAULT 0", cols)


def _migration_31_messages_bounced_to(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "messages")
    _add_column_if_missing(conn, "messages", "bounced_to", "TEXT NOT NULL DEFAULT ''", cols)


def _migration_32_question_answer_tracking(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "questions")
    _add_column_if_missing(conn, "questions", "answer_source", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "questions", "asked_turn", "INTEGER", cols)
    _add_column_if_missing(conn, "questions", "terminal_wait_turn", "INTEGER", cols)


def _migration_33_bead_watch_state(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bead_watch_cursor (
            feed_key TEXT PRIMARY KEY,
            initialized INTEGER NOT NULL DEFAULT 0,
            cursor_updated_at TEXT NOT NULL DEFAULT '',
            last_polled_at TEXT NOT NULL DEFAULT '',
            last_event_seq INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bead_fingerprints (
            bead_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            labels_json TEXT NOT NULL DEFAULT '[]',
            assignee TEXT NOT NULL DEFAULT '',
            priority INTEGER,
            project TEXT NOT NULL DEFAULT '',
            parent_id TEXT NOT NULL DEFAULT '',
            comment_count INTEGER NOT NULL DEFAULT 0,
            last_comment_id TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            synced_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bead_fingerprints_project ON bead_fingerprints(project)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lead_bead_notice_batches (
            lead_addr TEXT NOT NULL,
            bead_id TEXT NOT NULL,
            to_agent TEXT NOT NULL DEFAULT '',
            bead_title TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            events_json TEXT NOT NULL DEFAULT '[]',
            first_event_at TEXT NOT NULL,
            last_event_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (lead_addr, bead_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lead_bead_notice_batches_first ON lead_bead_notice_batches(first_event_at)"
    )


def _migration_34_lead_triage_and_stop_reason(conn: sqlite3.Connection) -> None:
    run_cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "stop_reason", "TEXT NOT NULL DEFAULT ''", run_cols)

    cop_cols = _table_columns(conn, "copilot_proposals")
    _add_column_if_missing(conn, "copilot_proposals", "target_audience", "TEXT NOT NULL DEFAULT 'operator'", cop_cols)
    _add_column_if_missing(conn, "copilot_proposals", "lead_addr", "TEXT NOT NULL DEFAULT ''", cop_cols)
    _add_column_if_missing(conn, "copilot_proposals", "lead_delivered_at", "TEXT", cop_cols)
    _add_column_if_missing(conn, "copilot_proposals", "lead_question", "TEXT NOT NULL DEFAULT ''", cop_cols)
    _add_column_if_missing(conn, "copilot_proposals", "escalated_at", "TEXT", cop_cols)
    _add_column_if_missing(conn, "copilot_proposals", "escalation_note", "TEXT NOT NULL DEFAULT ''", cop_cols)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_copilot_proposals_audience_status ON copilot_proposals(target_audience, status, created_at DESC)"
    )


def _migration_35_run_notified_request_msg_id(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "notified_request_msg_id", "TEXT NOT NULL DEFAULT ''", cols)


def _migration_36_snapshot_query_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_handoffs_created ON handoffs(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_copilot_proposals_created ON copilot_proposals(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bead_leases_status_updated ON bead_leases(status, updated_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_merge_queue_updated ON merge_queue(updated_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runbook_runs_created ON runbook_runs(created_at DESC)")


def _dedupe_active_runs(conn: sqlite3.Connection, now: str) -> None:
    dup_beads = conn.execute(
        """
        SELECT bead_id
        FROM runs
        WHERE status IN ('starting', 'running') AND bead_id != ''
        GROUP BY bead_id
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for row in dup_beads:
        active_rows = conn.execute(
            """
            SELECT id
            FROM runs
            WHERE bead_id = ? AND status IN ('starting', 'running')
            ORDER BY
                CASE status WHEN 'running' THEN 0 ELSE 1 END,
                updated_at DESC,
                started_at DESC,
                rowid DESC
            """,
            (str(row[0]),),
        ).fetchall()
        for stale in active_rows[1:]:
            conn.execute(
                """
                UPDATE runs
                SET status = 'aborted',
                    outcome = COALESCE(outcome, 'superseded_by_migration_v37'),
                    ended_at = COALESCE(ended_at, ?),
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, str(stale[0])),
            )


def _cancel_duplicate_merge_rows(conn: sqlite3.Connection, stale_ids: list[str], now: str) -> None:
    for item_id in stale_ids:
        conn.execute(
            """
            UPDATE merge_queue
            SET status = 'cancelled',
                phase = 'cancelled',
                claim_token = '',
                claimed_at = NULL,
                error_code = CASE WHEN error_code = '' THEN 'superseded_duplicate' ELSE error_code END,
                error = CASE
                    WHEN error = '' THEN 'Cancelled duplicate active entry during schema migration v37'
                    ELSE error
                END,
                completed_at = COALESCE(completed_at, ?),
                updated_at = ?
            WHERE id = ?
            """,
            (now, now, item_id),
        )


def _dedupe_active_merge_queue(conn: sqlite3.Connection, now: str) -> None:
    dup_branches = conn.execute(
        """
        SELECT repo_key, branch
        FROM merge_queue
        WHERE status IN ('queued', 'processing')
        GROUP BY repo_key, branch
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for row in dup_branches:
        rows = conn.execute(
            """
            SELECT id
            FROM merge_queue
            WHERE repo_key = ? AND branch = ? AND status IN ('queued', 'processing')
            ORDER BY
                CASE status WHEN 'processing' THEN 0 ELSE 1 END,
                updated_at DESC,
                COALESCE(claimed_at, '') DESC,
                created_at ASC,
                rowid DESC
            """,
            (str(row[0]), str(row[1])),
        ).fetchall()
        _cancel_duplicate_merge_rows(conn, [str(r[0]) for r in rows[1:]], now)

    dup_beads = conn.execute(
        """
        SELECT bead_id
        FROM merge_queue
        WHERE status IN ('queued', 'processing') AND bead_id != ''
        GROUP BY bead_id
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for row in dup_beads:
        rows = conn.execute(
            """
            SELECT id
            FROM merge_queue
            WHERE bead_id = ? AND status IN ('queued', 'processing')
            ORDER BY
                CASE status WHEN 'processing' THEN 0 ELSE 1 END,
                updated_at DESC,
                COALESCE(claimed_at, '') DESC,
                created_at ASC,
                rowid DESC
            """,
            (str(row[0]),),
        ).fetchall()
        _cancel_duplicate_merge_rows(conn, [str(r[0]) for r in rows[1:]], now)


def _migration_37_active_uniques_and_wave_columns(conn: sqlite3.Connection) -> None:
    now = _utc_iso()
    auto_cols = _table_columns(conn, "automations")
    _add_column_if_missing(conn, "automations", "no_worktree", "INTEGER NOT NULL DEFAULT 0", auto_cols)

    we_cols = _table_columns(conn, "webhook_events")
    _add_column_if_missing(conn, "webhook_events", "ci_info_json", "TEXT NOT NULL DEFAULT ''", we_cols)

    mq_cols = _table_columns(conn, "merge_queue")
    _add_column_if_missing(conn, "merge_queue", "require_checked_out_base", "INTEGER NOT NULL DEFAULT 0", mq_cols)

    _dedupe_active_runs(conn, now)
    _dedupe_active_merge_queue(conn, now)

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_active_bead
        ON runs(bead_id)
        WHERE status IN ('starting', 'running') AND bead_id != ''
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_merge_queue_active_branch
        ON merge_queue(repo_key, branch)
        WHERE status IN ('queued', 'processing')
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_merge_queue_active_bead
        ON merge_queue(bead_id)
        WHERE status IN ('queued', 'processing') AND bead_id != ''
        """
    )


def _migration_38_run_protocol_refresh(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "runs")
    _add_column_if_missing(conn, "runs", "session_new_tokens", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "session_total_tokens", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "session_context_tokens", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "session_context_window", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "session_compactions", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "last_reinject_tokens", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "last_reinject_compactions", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "protocol_refresh_pending", "INTEGER NOT NULL DEFAULT 0", cols)
    _add_column_if_missing(conn, "runs", "protocol_refresh_reason", "TEXT NOT NULL DEFAULT ''", cols)
    _add_column_if_missing(conn, "runs", "last_reinject_at", "TEXT", cols)


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migration_1_base_schema),
    (2, _migration_2_runs_watchdog_columns),
    (3, _migration_3_team_presets_scope),
    (4, _migration_4_messages_delivery_queue),
    (5, _migration_5_automations_v2),
    (6, _migration_6_queue_targets),
    (7, _migration_7_dispatch_allow_unscoped),
    (8, _migration_8_runs_crash_and_error_tracking),
    (9, _migration_9_message_delivery_lease),
    (10, _migration_10_automation_claim_lease),
    (11, _migration_11_runs_working_loop_watchdog),
    (12, _migration_12_runs_last_healed_at),
    (13, _migration_13_message_next_retry),
    (14, _migration_14_runs_separate_cleanup_retention),
    (15, _migration_15_absolute_machine_identity),
    (16, _migration_16_webhook_replay_keys),
    (17, _migration_17_run_runtime_and_launch_batches),
    (18, _migration_18_run_keep_worktree),
    (19, _migration_19_hot_query_indexes),
    (20, _migration_20_shepherd_lease),
    (21, _migration_21_handoffs),
    (22, _migration_22_bead_leases),
    (23, _migration_23_ci_loops_and_chains),
    (24, _migration_24_wave_automations),
    (25, _migration_25_run_events),
    (26, _migration_26_run_groups),
    (27, _migration_27_merge_queue),
    (28, _migration_28_shepherd_copilot),
    (29, _migration_29_runbooks),
    (30, _migration_30_run_stall_tracking),
    (31, _migration_31_messages_bounced_to),
    (32, _migration_32_question_answer_tracking),
    (33, _migration_33_bead_watch_state),
    (34, _migration_34_lead_triage_and_stop_reason),
    (35, _migration_35_run_notified_request_msg_id),
    (36, _migration_36_snapshot_query_indexes),
    (37, _migration_37_active_uniques_and_wave_columns),
    (38, _migration_38_run_protocol_refresh),
]

LATEST_SCHEMA_VERSION: int = MIGRATIONS[-1][0]


def run_migrations(conn: sqlite3.Connection) -> int:
    """Apply all unapplied schema migrations in order and return the current version."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied = {int(row[0]) for row in conn.execute("SELECT version FROM schema_version").fetchall()}
    for version, migrate_fn in MIGRATIONS:
        if version in applied:
            continue
        if conn.isolation_level is None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                migrate_fn(conn)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                    (version, _utc_iso()),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        else:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            try:
                migrate_fn(conn)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                    (version, _utc_iso()),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return int(row[0]) if row is not None else 0


__all__ = [
    "LATEST_SCHEMA_VERSION",
    "MIGRATIONS",
    "_BASE_SCHEMA_STMTS",
    "_add_column_if_missing",
    "_migration_1_base_schema",
    "_migration_2_runs_watchdog_columns",
    "_migration_3_team_presets_scope",
    "_migration_4_messages_delivery_queue",
    "_migration_5_automations_v2",
    "_migration_6_queue_targets",
    "_migration_7_dispatch_allow_unscoped",
    "_migration_8_runs_crash_and_error_tracking",
    "_migration_9_message_delivery_lease",
    "_migration_10_automation_claim_lease",
    "_migration_11_runs_working_loop_watchdog",
    "_migration_12_runs_last_healed_at",
    "_migration_13_message_next_retry",
    "_migration_14_runs_separate_cleanup_retention",
    "_migration_15_absolute_machine_identity",
    "_migration_16_webhook_replay_keys",
    "_migration_17_run_runtime_and_launch_batches",
    "_migration_18_run_keep_worktree",
    "_migration_19_hot_query_indexes",
    "_migration_20_shepherd_lease",
    "_migration_21_handoffs",
    "_migration_22_bead_leases",
    "_migration_23_ci_loops_and_chains",
    "_migration_24_wave_automations",
    "_migration_25_run_events",
    "_migration_26_run_groups",
    "_migration_27_merge_queue",
    "_migration_28_shepherd_copilot",
    "_migration_29_runbooks",
    "_migration_30_run_stall_tracking",
    "_migration_31_messages_bounced_to",
    "_migration_32_question_answer_tracking",
    "_migration_33_bead_watch_state",
    "_migration_34_lead_triage_and_stop_reason",
    "_migration_35_run_notified_request_msg_id",
    "_migration_36_snapshot_query_indexes",
    "_migration_37_active_uniques_and_wave_columns",
    "_migration_38_run_protocol_refresh",
    "_table_columns",
    "run_migrations",
]
