"""Tests for schema migration v35 (`runs.notified_request_msg_id`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from herdr_team.hub.migrations import (
    LATEST_SCHEMA_VERSION,
    MIGRATIONS,
    _migration_35_run_notified_request_msg_id,
    run_migrations,
)
from herdr_team.hub_server import HubStore


def test_migration_v35_fresh_and_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "m35_fresh.db"
    store = HubStore(db_path)
    try:
        cols = {str(r[1]) for r in store._conn.execute("PRAGMA table_info(runs)").fetchall()}
        assert "notified_request_msg_id" in cols
        assert LATEST_SCHEMA_VERSION >= 35
        assert any(v == 35 for v, _ in MIGRATIONS)

        # Running migration 35 and full run_migrations again is strictly idempotent
        _migration_35_run_notified_request_msg_id(store._conn)
        assert run_migrations(store._conn) == LATEST_SCHEMA_VERSION

        _, run = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            is_temp=False,
        )
        assert run["notified_request_msg_id"] == ""
    finally:
        store.close()


def test_migration_v35_upgrades_pre_v35_db_without_data_loss(tmp_path: Path) -> None:
    db_path = tmp_path / "m35_upgrade.db"
    store = HubStore(db_path)
    _, run = store.create_run_intent(
        bead_id="bd-m35",
        agent="coder",
        machine="dev-host-1",
        terminal="dev-host-1/t1",
    )
    store.update_run(run["id"], {"status": "running", "notified_request_msg_id": "req-abc"})
    store.close()

    # Simulate a pre-v35 DB lacking notified_request_msg_id and version 35 marker
    conn = sqlite3.connect(str(db_path))
    conn.execute("ALTER TABLE runs DROP COLUMN notified_request_msg_id")
    conn.execute("DELETE FROM schema_version WHERE version >= 35")
    conn.commit()
    conn.close()

    store2 = HubStore(db_path)
    try:
        cols = {str(r[1]) for r in store2._conn.execute("PRAGMA table_info(runs)").fetchall()}
        assert "notified_request_msg_id" in cols
        migrated = store2.get_run(run["id"])
        assert migrated is not None
        assert migrated["bead_id"] == "bd-m35"
        assert migrated["status"] == "running"
        assert migrated["notified_request_msg_id"] == ""

        # Re-open is also idempotent
        assert run_migrations(store2._conn) == LATEST_SCHEMA_VERSION
    finally:
        store2.close()
