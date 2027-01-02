"""SQLite connection, lock, transaction, revision, and event ledger primitive."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import TracebackType
from typing import Any

from herdr_team.config import RuntimeSettings, parse_runtime_settings_rows
from herdr_team.core.time import _utc_iso
from herdr_team.hub.migrations import run_migrations
from herdr_team.hub.webhook_catalog import (
    _DEFAULT_WEBHOOK_ADMISSION_LIMIT,
    _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC,
    _DEFAULT_WEBHOOK_REPLAY_TTL_SEC,
)

_UMASK_LOCK = threading.Lock()


def row_identity_state(row: sqlite3.Row) -> str:
    """Return the identity_state column on a row, defaulting to canonical."""
    try:
        return str(row["identity_state"])
    except IndexError:
        return "canonical"


@contextmanager
def _umask_guard(mask: int = 0o077) -> Iterator[None]:
    """Temporarily apply a restrictive process umask across SQLite open/init."""
    if not hasattr(os, "umask"):
        yield
        return
    with _UMASK_LOCK:
        prev = os.umask(mask)
        try:
            yield
        finally:
            os.umask(prev)


def _check_owner(st: os.stat_result, path: Path) -> None:
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise PermissionError(f"Refusing path not owned by current user: {path}")


def _ensure_private_dir(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        with _umask_guard(0o077):
            os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise PermissionError(f"Refusing symlink for hub state directory: {path}")
    if not stat.S_ISDIR(st.st_mode):
        raise PermissionError(f"Hub state path is not a directory: {path}")
    _check_owner(st, path)
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(path, 0o700)
        if os.name != "nt":
            verified = os.lstat(path)
            if (verified.st_mode & 0o777) != 0o700:
                raise PermissionError(f"Failed to enforce 0700 mode on hub state directory: {path}")


def _sqlite_sidecar_paths(db_path: Path) -> tuple[Path, ...]:
    raw = str(db_path)
    return (
        db_path,
        Path(f"{raw}-wal"),
        Path(f"{raw}-shm"),
        Path(f"{raw}-journal"),
    )


def _ensure_private_sqlite_files(db_path: Path) -> None:
    for path in _sqlite_sidecar_paths(db_path):
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise PermissionError(f"Refusing symlink for hub database file: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"Hub database path is not a regular file: {path}")
        _check_owner(st, path)
        if (st.st_mode & 0o777) != 0o600:
            os.chmod(path, 0o600)
            if os.name != "nt":
                verified = os.lstat(path)
                if (verified.st_mode & 0o777) != 0o600:
                    raise PermissionError(f"Failed to enforce 0600 mode on hub database file: {path}")


class _TxGuardedLock:
    """Wrapper over a non-reentrant threading.Lock that fails fast on same-thread tx() re-entry."""

    def __init__(self, db: HubDatabase, raw_lock: threading.Lock) -> None:
        self._db = db
        self._raw_lock = raw_lock

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if blocking:
            self._db._assert_not_in_tx("lock")
        return self._raw_lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._raw_lock.release()

    def locked(self) -> bool:
        return self._raw_lock.locked()

    def __enter__(self) -> bool:
        self._db._assert_not_in_tx("lock")
        return self._raw_lock.__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._raw_lock.__exit__(exc_type, exc_val, exc_tb)


class HubDatabase:
    """Thread-safe SQLite WAL connection, locking, transactions, and revision tracking."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_concurrent_runs: int = 8,
        strict_identity: bool = False,
        webhook_replay_ttl_sec: float = _DEFAULT_WEBHOOK_REPLAY_TTL_SEC,
        webhook_admission_limit: int = _DEFAULT_WEBHOOK_ADMISSION_LIMIT,
        webhook_admission_window_sec: float = _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC,
    ) -> None:
        raw = str(db_path)
        expanded: Path | None = None
        if raw != ":memory:":
            expanded = Path(raw).expanduser()
            _ensure_private_dir(expanded.parent)
            _ensure_private_sqlite_files(expanded)
            raw = str(expanded)
        self.db_path = raw
        self.max_concurrent_runs = max(1, int(max_concurrent_runs))
        self.strict_identity = bool(strict_identity)
        self.webhook_replay_ttl_sec = max(0.0, float(webhook_replay_ttl_sec))
        self.webhook_admission_limit = max(0, int(webhook_admission_limit))
        self.webhook_admission_window_sec = max(0.0, float(webhook_admission_window_sec))
        self._lock = threading.Lock()
        self._guarded_lock = _TxGuardedLock(self, self._lock)
        self._revision = 0
        self._usage_write_seq: int = 0
        self._persisted_boot_revision = 0
        self._closed = False
        self._revision_listeners_lock = threading.Lock()
        self._revision_listeners: set[tuple[Any, Any]] = set()
        self._has_run_events_table = False
        self._tx_conn: sqlite3.Connection | None = None
        self._tx_tid: int = 0
        with _umask_guard(0o077) if expanded is not None else nullcontext():
            self._conn = sqlite3.connect(raw, check_same_thread=False, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            try:
                self._init_db()
                if expanded is not None:
                    _ensure_private_dir(expanded.parent)
                    _ensure_private_sqlite_files(expanded)
            except BaseException:
                self._conn.close()
                raise

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def lock(self) -> _TxGuardedLock:
        return self._guarded_lock

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def revision(self) -> int:
        # Python int attribute reads are atomic; writes still occur under self._lock.
        return self._revision

    @property
    def usage_write_seq(self) -> int:
        """Return the monotonic in-memory counter of direct usage writes."""
        with self.lock:
            return self._usage_write_seq

    def bump_usage_write_seq_locked(self) -> int:
        """Increment the in-memory usage write counter while caller holds self.lock."""
        self._usage_write_seq += 1
        return self._usage_write_seq

    @property
    def has_run_events_table(self) -> bool:
        return self._has_run_events_table

    @property
    def active_tx_conn(self) -> sqlite3.Connection | None:
        if self._tx_tid == threading.get_ident():
            return self._tx_conn
        return None

    def _assert_not_in_tx(self, op: str) -> None:
        if self._tx_tid == threading.get_ident():
            raise RuntimeError(f"Re-entrant HubDatabase.{op}() detected on thread already inside tx()")

    def close(self) -> None:
        self._assert_not_in_tx("close")
        with self._lock:
            self._closed = True
            self._conn.close()
        self.notify_revision_listeners()

    def register_revision_listener(self, listener: tuple[Any, Any]) -> None:
        with self._revision_listeners_lock:
            self._revision_listeners.add(listener)

    def unregister_revision_listener(self, listener: tuple[Any, Any]) -> None:
        with self._revision_listeners_lock:
            self._revision_listeners.discard(listener)

    def notify_revision_listeners(self) -> None:
        with self._revision_listeners_lock:
            listeners = list(self._revision_listeners)
        for loop, ev in listeners:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def persist_boot_revision_locked(self, rev: int) -> None:
        now = _utc_iso()
        self._conn.execute(
            """
            INSERT INTO hub_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            ("snapshot_boot_revision", str(rev), now),
        )
        self._persisted_boot_revision = rev

    def advance_revision_locked(self) -> int:
        self._revision += 1
        if self._revision - self._persisted_boot_revision >= 500:
            self.persist_boot_revision_locked(self._revision)
        return self._revision

    def bump_revision(self) -> int:
        self._assert_not_in_tx("bump_revision")
        with self._lock:
            prev_revision = self._revision
            prev_boot_revision = self._persisted_boot_revision
            try:
                rev = self.advance_revision_locked()
            except BaseException:
                self._revision = prev_revision
                self._persisted_boot_revision = prev_boot_revision
                raise
        self.notify_revision_listeners()
        return rev

    @contextmanager
    def tx(self, *, bump_revision: bool = True) -> Iterator[sqlite3.Connection]:
        self._assert_not_in_tx("tx")
        notify = False
        with self._lock:
            prev_revision = self._revision
            prev_boot_revision = self._persisted_boot_revision
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_conn = self._conn
            self._tx_tid = threading.get_ident()
            try:
                yield self._conn
                if self._conn.in_transaction:
                    if bump_revision:
                        self.advance_revision_locked()
                    self._conn.execute("COMMIT")
                    notify = self._revision != prev_revision
                else:
                    self._revision = prev_revision
                    self._persisted_boot_revision = prev_boot_revision
            except BaseException:
                self._revision = prev_revision
                self._persisted_boot_revision = prev_boot_revision
                if self._conn.in_transaction:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            finally:
                self._tx_conn = None
                self._tx_tid = 0
        if notify:
            self.notify_revision_listeners()

    def _refresh_run_events_presence_locked(self) -> None:
        self._has_run_events_table = (
            self._conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'run_events'").fetchone()
            is not None
        )

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            run_migrations(self._conn)
            boot_row = self._conn.execute(
                "SELECT value FROM hub_settings WHERE key = ?",
                ("snapshot_boot_revision",),
            ).fetchone()
            prior_boot = 0
            if boot_row is not None:
                try:
                    prior_boot = max(0, int(str(boot_row["value"]).strip()))
                except ValueError:
                    prior_boot = 0
            now_ms = int(time.time() * 1000)
            self._revision = max(prior_boot + 1000, now_ms)
            self.persist_boot_revision_locked(self._revision)
            self._refresh_run_events_presence_locked()

    def append_run_event_locked(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        ts: str | None = None,
    ) -> int:
        if not self._has_run_events_table:
            return 0
        eff_ts = ts or _utc_iso()
        clean_run_id = str(run_id or "")
        payload_dict = dict(payload) if payload is not None else {}
        if clean_run_id and "bead_id" not in payload_dict:
            run_row = conn.execute(
                "SELECT bead_id FROM runs WHERE id = ?",
                (clean_run_id,),
            ).fetchone()
            if run_row is not None:
                payload_dict["bead_id"] = str(run_row["bead_id"] or "")
        eff_payload = json.dumps(payload_dict, sort_keys=True)
        cur = conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
            (clean_run_id, eff_ts, str(kind), eff_payload),
        )
        return int(cur.lastrowid or 0)

    def read_runtime_settings_locked(self) -> RuntimeSettings:
        rows = {
            str(r["key"]): str(r["value"]) for r in self._conn.execute("SELECT key, value FROM hub_settings").fetchall()
        }
        return parse_runtime_settings_rows(rows, max_concurrent_runs_default=self.max_concurrent_runs)

    def read_runtime_settings(self) -> RuntimeSettings:
        self._assert_not_in_tx("read_runtime_settings")
        with self._lock:
            return self.read_runtime_settings_locked()
