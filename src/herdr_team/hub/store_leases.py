"""Bead ownership leases and breaker escalation repository."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.store_messages import MessagesRepo
from herdr_team.hub.store_runs import row_to_run
from herdr_team.identity import validate_run_identity

_VALID_LEASE_STATUSES = frozenset({"active", "expired", "released"})
_VALID_ESCALATION_STAGES = frozenset({"none", "notified", "interrupted", "released"})


def _normalize_dt(now_ts: datetime | None = None) -> datetime:
    dt = now_ts if now_ts is not None else _utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_lease_expired(expires_at: Any, now_dt: datetime) -> bool:
    raw = str(expires_at or "").strip()
    if not raw:
        return False
    try:
        return _parse_iso(raw).astimezone(UTC) <= now_dt
    except (TypeError, ValueError):
        return False


def _has_bead_leases_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bead_leases'").fetchone()
    return row is not None


class LeasesRepo:
    """Composed repository for bead ownership leases, heartbeat renewal, expiry, and breaker escalation."""

    def __init__(
        self,
        db: HubDatabase,
        *,
        messages: MessagesRepo,
        post_message_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.db = db
        self.messages = messages
        self._post_message_fn = post_message_fn

    @staticmethod
    def row_to_lease(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["lease_sec"] = float(d.get("lease_sec") or 0.0)
        d.setdefault("status", "active")
        d.setdefault("escalation_stage", "none")
        d.setdefault("breaker_reason", "")
        d.setdefault("release_reason", "")
        return d

    def _effective_lease_sec(self, lease_sec: float | None) -> float:
        if lease_sec is None:
            configured = self.db.read_runtime_settings_locked().bead_lease_sec
            if configured <= 0:
                return 0.0
            return float(configured)
        val = float(lease_sec)
        if val <= 0:
            return 0.0
        return max(0.01, min(86400.0, val))

    @staticmethod
    def _compute_expires_at(now_dt: datetime, eff_lease_sec: float) -> str:
        if eff_lease_sec <= 0:
            return ""
        return _utc_iso(now_dt + timedelta(seconds=eff_lease_sec))

    @staticmethod
    def _existing_lease_blocks_acquire(
        conn: sqlite3.Connection,
        existing: sqlite3.Row | None,
        *,
        run_id: str,
        now_dt: datetime,
        force: bool,
    ) -> bool:
        if existing is None or force:
            return False
        if str(existing["status"] or "") != "active":
            return False
        if _is_lease_expired(existing["expires_at"], now_dt):
            return False
        existing_run_id = str(existing["run_id"] or "").strip()
        if run_id and existing_run_id == run_id:
            return False
        if existing_run_id:
            run_row = conn.execute(
                "SELECT status, bead_id FROM runs WHERE id = ?",
                (existing_run_id,),
            ).fetchone()
            if run_row is not None and str(run_row["status"] or "") not in ("starting", "running"):
                return False
        return True

    def acquire_bead_lease_conn(
        self,
        conn: sqlite3.Connection,
        *,
        bead_id: str,
        agent: str,
        run_id: str = "",
        machine: str = "",
        terminal: str = "",
        lease_sec: float | None = None,
        force: bool = False,
        now_dt: datetime | None = None,
    ) -> tuple[int, dict[str, Any]]:
        clean_bead = (bead_id or "").strip()
        clean_agent = (agent or "").strip()
        if not clean_bead:
            raise _BadRequest("bead_id_required")
        if not clean_agent:
            raise _BadRequest("agent_required")
        clean_run = (run_id or "").strip()
        clean_mach = (machine or "").strip()
        clean_term = (terminal or "").strip()
        if self.db.strict_identity and (clean_mach or clean_term):
            validate_run_identity(clean_mach, clean_term, "")

        ref_dt = _normalize_dt(now_dt)
        now_iso = _utc_iso(ref_dt)
        if not _has_bead_leases_table(conn):
            return 200, {
                "bead_id": clean_bead,
                "agent": clean_agent,
                "run_id": clean_run,
                "machine": clean_mach,
                "terminal": clean_term,
                "status": "active",
                "heartbeat": now_iso,
                "expires_at": "",
            }
        eff_sec = self._effective_lease_sec(lease_sec)
        exp_iso = self._compute_expires_at(ref_dt, eff_sec)

        existing = conn.execute(
            "SELECT * FROM bead_leases WHERE bead_id = ?",
            (clean_bead,),
        ).fetchone()
        if self._existing_lease_blocks_acquire(conn, existing, run_id=clean_run, now_dt=ref_dt, force=force):
            assert existing is not None
            return 409, {
                "detail": "bead_lease_held",
                "bead_id": clean_bead,
                "lease": self.row_to_lease(existing),
            }

        prev_run_id = str(existing["run_id"] or "").strip() if existing is not None else ""
        if force and prev_run_id and prev_run_id != clean_run:
            prev_run = conn.execute(
                "SELECT id, is_temp, status, bead_id FROM runs WHERE id = ?",
                (prev_run_id,),
            ).fetchone()
            if prev_run is not None and str(prev_run["bead_id"] or "").strip() == clean_bead:
                if not bool(prev_run["is_temp"]):
                    conn.execute(
                        """
                        UPDATE runs
                        SET bead_id = '',
                            idle_since = NULL,
                            notified_idle_turn = -1,
                            working_since = NULL,
                            working_notified = 0,
                            last_screen_sig = '',
                            screen_sig_streak = 0,
                            loop_notified = 0,
                            stall_reason = '',
                            stall_detail = '',
                            stall_since = NULL,
                            turn_progressed_at = NULL,
                            stall_notified = 0,
                            stall_auto_interrupted = 0,
                            stall_dismissed = 0,
                            updated_at = ?
                        WHERE id = ? AND bead_id = ?
                        """,
                        (now_iso, prev_run_id, clean_bead),
                    )
                elif str(prev_run["status"] or "") in ("starting", "running"):
                    conn.execute(
                        """
                        UPDATE runs
                        SET status = 'aborted',
                            outcome = 'reassigned',
                            ended_at = COALESCE(ended_at, ?),
                            updated_at = ?
                        WHERE id = ? AND bead_id = ? AND status IN ('starting', 'running')
                        """,
                        (now_iso, now_iso, prev_run_id, clean_bead),
                    )

        same_active_run = (
            existing is not None
            and str(existing["status"] or "") == "active"
            and bool(clean_run)
            and str(existing["run_id"] or "") == clean_run
        )
        acquired_at = (
            str(existing["acquired_at"])
            if same_active_run and existing is not None and existing["acquired_at"]
            else now_iso
        )
        conn.execute(
            """
            INSERT INTO bead_leases (
                bead_id, agent, run_id, machine, terminal, lease_sec,
                status, escalation_stage, breaker_reason,
                escalated_at, interrupt_sent_at, released_at, release_reason,
                heartbeat, expires_at, acquired_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', 'none', '', NULL, NULL, NULL, '', ?, ?, ?, ?)
            ON CONFLICT(bead_id) DO UPDATE SET
                agent = excluded.agent,
                run_id = excluded.run_id,
                machine = CASE WHEN excluded.machine != '' THEN excluded.machine ELSE bead_leases.machine END,
                terminal = CASE WHEN excluded.terminal != '' THEN excluded.terminal ELSE bead_leases.terminal END,
                lease_sec = excluded.lease_sec,
                status = 'active',
                escalation_stage = 'none',
                breaker_reason = '',
                escalated_at = NULL,
                interrupt_sent_at = NULL,
                released_at = NULL,
                release_reason = '',
                heartbeat = excluded.heartbeat,
                expires_at = excluded.expires_at,
                acquired_at = excluded.acquired_at,
                updated_at = excluded.updated_at
            """,
            (
                clean_bead,
                clean_agent,
                clean_run,
                clean_mach,
                clean_term,
                eff_sec,
                now_iso,
                exp_iso,
                acquired_at,
                now_iso,
            ),
        )
        saved = conn.execute(
            "SELECT * FROM bead_leases WHERE bead_id = ?",
            (clean_bead,),
        ).fetchone()
        assert saved is not None
        return 200, self.row_to_lease(saved)

    def acquire_bead_lease(
        self,
        bead_id: str,
        *,
        agent: str,
        run_id: str = "",
        machine: str = "",
        terminal: str = "",
        lease_sec: float | None = None,
        force: bool = False,
        now_ts: datetime | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Acquire or renew an ownership lease for `bead_id`."""
        with self.db.tx(bump_revision=False) as conn:
            code, payload = self.acquire_bead_lease_conn(
                conn,
                bead_id=bead_id,
                agent=agent,
                run_id=run_id,
                machine=machine,
                terminal=terminal,
                lease_sec=lease_sec,
                force=force,
                now_dt=now_ts,
            )
            if code != 200:
                conn.execute("ROLLBACK")
                return code, payload
            self.db.advance_revision_locked()
            return code, payload

    def release_bead_lease_conn(
        self,
        conn: sqlite3.Connection,
        bead_id: str,
        *,
        run_id: str = "",
        status: str = "released",
        reason: str = "released",
        now_dt: datetime | None = None,
    ) -> dict[str, Any] | None:
        clean_bead = (bead_id or "").strip()
        if not clean_bead:
            return None
        if status not in ("released", "expired"):
            raise _BadRequest(f"invalid_lease_status: {status}")
        if not _has_bead_leases_table(conn):
            return None
        existing = conn.execute(
            "SELECT * FROM bead_leases WHERE bead_id = ?",
            (clean_bead,),
        ).fetchone()
        if existing is None or str(existing["status"] or "") != "active":
            return None
        clean_run = (run_id or "").strip()
        if clean_run and str(existing["run_id"] or "").strip() != clean_run:
            return None

        now_iso = _utc_iso(_normalize_dt(now_dt))
        next_stage = (
            "released"
            if status == "released" and str(reason or "").startswith("breaker:")
            else str(existing["escalation_stage"] or "none")
        )
        conn.execute(
            """
            UPDATE bead_leases
            SET status = ?,
                escalation_stage = ?,
                released_at = ?,
                release_reason = ?,
                updated_at = ?
            WHERE bead_id = ? AND status = 'active'
            """,
            (status, next_stage, now_iso, str(reason or status), now_iso, clean_bead),
        )
        saved = conn.execute(
            "SELECT * FROM bead_leases WHERE bead_id = ?",
            (clean_bead,),
        ).fetchone()
        return self.row_to_lease(saved) if saved is not None else None

    def release_bead_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        status: str = "released",
        reason: str = "released",
        now_ts: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Release an active bead lease."""
        with self.db.tx(bump_revision=False) as conn:
            released = self.release_bead_lease_conn(
                conn,
                bead_id,
                run_id=run_id,
                status=status,
                reason=reason,
                now_dt=now_ts,
            )
            if released is None:
                conn.execute("ROLLBACK")
                return None
            self.db.advance_revision_locked()
            return released

    def renew_bead_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        agent: str = "",
        machine: str = "",
        terminal: str = "",
        lease_sec: float | None = None,
        create_missing: bool = False,
        now_ts: datetime | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Renew lease heartbeat (and expires_at unless currently escalated)."""
        clean_bead = (bead_id or "").strip()
        if not clean_bead:
            raise _BadRequest("bead_id_required")
        clean_run = (run_id or "").strip()
        clean_agent = (agent or "").strip()
        clean_mach = (machine or "").strip()
        clean_term = (terminal or "").strip()

        ref_dt = _normalize_dt(now_ts)
        now_iso = _utc_iso(ref_dt)

        with self.db.tx(bump_revision=False) as conn:
            existing = conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            if existing is None or str(existing["status"] or "") != "active":
                if create_missing and clean_agent:
                    if self.db.strict_identity and (clean_mach or clean_term):
                        validate_run_identity(clean_mach, clean_term, "")
                    code, payload = self.acquire_bead_lease_conn(
                        conn,
                        bead_id=clean_bead,
                        agent=clean_agent,
                        run_id=clean_run,
                        machine=clean_mach,
                        terminal=clean_term,
                        lease_sec=lease_sec,
                        force=False,
                        now_dt=ref_dt,
                    )
                    if code == 200:
                        self.db.advance_revision_locked()
                    else:
                        conn.execute("ROLLBACK")
                    return code, payload
                conn.execute("ROLLBACK")
                return 404, {"detail": "lease_not_found"}

            eff_mach = clean_mach or str(existing["machine"] or "").strip()
            if self.db.strict_identity and (clean_mach or clean_term):
                validate_run_identity(eff_mach, clean_term, "")

            existing_run = str(existing["run_id"] or "").strip()
            if clean_run and existing_run and existing_run != clean_run:
                conn.execute("ROLLBACK")
                return 409, {
                    "detail": "bead_lease_held",
                    "bead_id": clean_bead,
                    "lease": self.row_to_lease(existing),
                }

            eff_sec = (
                self._effective_lease_sec(lease_sec)
                if lease_sec is not None
                else self._effective_lease_sec(
                    float(existing["lease_sec"]) if float(existing["lease_sec"] or 0.0) > 0 else None,
                )
            )
            exp_iso = self._compute_expires_at(ref_dt, eff_sec)
            conn.execute(
                """
                UPDATE bead_leases
                SET agent = CASE WHEN ? != '' THEN ? ELSE agent END,
                    machine = CASE WHEN ? != '' THEN ? ELSE machine END,
                    terminal = CASE WHEN ? != '' THEN ? ELSE terminal END,
                    lease_sec = ?,
                    heartbeat = ?,
                    expires_at = ?,
                    updated_at = ?
                WHERE bead_id = ? AND status = 'active'
                """,
                (
                    clean_agent,
                    clean_agent,
                    clean_mach,
                    clean_mach,
                    clean_term,
                    clean_term,
                    eff_sec,
                    now_iso,
                    exp_iso,
                    now_iso,
                    clean_bead,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            assert saved is not None
            return 200, self.row_to_lease(saved)

    def get_bead_lease(self, bead_id: str) -> dict[str, Any] | None:
        clean_bead = (bead_id or "").strip()
        if not clean_bead:
            return None
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            return self.row_to_lease(row) if row is not None else None

    def list_bead_leases_locked(
        self,
        *,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            if status not in _VALID_LEASE_STATUSES:
                raise _BadRequest(f"invalid_lease_status: {status}")
            clauses.append("status = ?")
            params.append(status)
        if bead_id:
            clauses.append("bead_id = ?")
            params.append(bead_id.strip())
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(
            f"SELECT * FROM bead_leases {where} ORDER BY updated_at DESC LIMIT ?",  # nosec B608  # where built from hardcoded predicates
            params,
        ).fetchall()
        return [self.row_to_lease(r) for r in rows]

    def list_snapshot_leases_locked(self, limit: int = 200) -> list[dict[str, Any]]:
        active_rows = self.db.conn.execute(
            "SELECT * FROM bead_leases WHERE status = 'active' ORDER BY updated_at DESC"
        ).fetchall()
        recent_rows = self.db.conn.execute(
            "SELECT * FROM bead_leases WHERE status != 'active' ORDER BY updated_at DESC LIMIT ?",
            (_clamp_limit(limit),),
        ).fetchall()
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for row in (*active_rows, *recent_rows):
            bid = str(row["bead_id"])
            if bid in seen:
                continue
            seen.add(bid)
            out.append(self.row_to_lease(row))
        return out

    def list_bead_leases(
        self,
        *,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_bead_leases_locked(
                status=status,
                bead_id=bead_id,
                run_id=run_id,
                limit=limit,
            )

    def list_expired_bead_leases(self, *, now_ts: datetime | None = None) -> list[dict[str, Any]]:
        """Return active leases whose `expires_at` is non-empty and <= now."""
        ref_dt = _normalize_dt(now_ts)
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM bead_leases WHERE status = 'active' AND expires_at != '' ORDER BY expires_at ASC"
            ).fetchall()
        return [self.row_to_lease(row) for row in rows if _is_lease_expired(row["expires_at"], ref_dt)]

    def _post_notice(self, conn: sqlite3.Connection, notice_message: dict[str, Any] | None) -> dict[str, Any] | None:
        if notice_message is None:
            return None
        if self._post_message_fn is not None:
            return self._post_message_fn(**notice_message)
        return self.messages.post_message_conn(conn, **notice_message)

    def escalate_bead_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        stage: str,
        breaker_reason: str = "",
        notice_message: dict[str, Any] | None = None,
        now_ts: datetime | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        """Advance or reset breaker escalation stage on an active lease atomically."""
        clean_bead = (bead_id or "").strip()
        if not clean_bead:
            return None
        if stage not in ("none", "notified", "interrupted"):
            raise ValueError(f"invalid escalation stage: {stage}")
        clean_run = (run_id or "").strip()
        now_iso = _utc_iso(_normalize_dt(now_ts))

        with self.db.tx(bump_revision=False) as conn:
            existing = conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            if existing is None or str(existing["status"] or "") != "active":
                conn.execute("ROLLBACK")
                return None
            if clean_run and str(existing["run_id"] or "").strip() != clean_run:
                conn.execute("ROLLBACK")
                return None

            curr_stage = str(existing["escalation_stage"] or "none")
            if stage == "none":
                if curr_stage == "none":
                    conn.execute("ROLLBACK")
                    return None
                conn.execute(
                    """
                    UPDATE bead_leases
                    SET escalation_stage = 'none',
                        breaker_reason = '',
                        escalated_at = NULL,
                        interrupt_sent_at = NULL,
                        updated_at = ?
                    WHERE bead_id = ? AND status = 'active'
                    """,
                    (now_iso, clean_bead),
                )
            elif stage == "notified":
                if curr_stage != "none":
                    conn.execute("ROLLBACK")
                    return None
                conn.execute(
                    """
                    UPDATE bead_leases
                    SET escalation_stage = 'notified',
                        breaker_reason = ?,
                        escalated_at = ?,
                        heartbeat = ?,
                        updated_at = ?
                    WHERE bead_id = ? AND status = 'active' AND escalation_stage = 'none'
                    """,
                    (str(breaker_reason or "breaker"), now_iso, now_iso, now_iso, clean_bead),
                )
            elif stage == "interrupted":
                if curr_stage != "notified":
                    conn.execute("ROLLBACK")
                    return None
                conn.execute(
                    """
                    UPDATE bead_leases
                    SET escalation_stage = 'interrupted',
                        interrupt_sent_at = ?,
                        heartbeat = ?,
                        updated_at = ?
                    WHERE bead_id = ? AND status = 'active' AND escalation_stage = 'notified'
                    """,
                    (now_iso, now_iso, now_iso, clean_bead),
                )

            msg = self._post_notice(conn, notice_message)

            self.db.advance_revision_locked()
            saved = conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            assert saved is not None
            return self.row_to_lease(saved), msg

    def release_expired_or_breaker_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        status: str,
        reason: str,
        expected_stage: str | None = None,
        notice_message: dict[str, Any] | None = None,
        now_ts: datetime | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None] | None:
        """Atomically expire/release a lease, free its bound run, cancel dispatches, and queue notice."""
        clean_bead = (bead_id or "").strip()
        if not clean_bead or status not in ("expired", "released"):
            return None
        clean_run = (run_id or "").strip()
        now_iso = _utc_iso(_normalize_dt(now_ts))

        with self.db.tx(bump_revision=False) as conn:
            existing = conn.execute(
                "SELECT * FROM bead_leases WHERE bead_id = ?",
                (clean_bead,),
            ).fetchone()
            if existing is None or str(existing["status"] or "") != "active":
                conn.execute("ROLLBACK")
                return None
            eff_run_id = clean_run or str(existing["run_id"] or "").strip()
            if clean_run and str(existing["run_id"] or "").strip() != clean_run:
                conn.execute("ROLLBACK")
                return None
            if expected_stage is not None and str(existing["escalation_stage"] or "none") != expected_stage:
                conn.execute("ROLLBACK")
                return None

            released = self.release_bead_lease_conn(
                conn,
                clean_bead,
                run_id=eff_run_id,
                status=status,
                reason=reason,
                now_dt=now_ts,
            )
            if released is None:
                conn.execute("ROLLBACK")
                return None

            freed_run: dict[str, Any] | None = None
            if eff_run_id:
                run_row = conn.execute(
                    "SELECT * FROM runs WHERE id = ?",
                    (eff_run_id,),
                ).fetchone()
                if run_row is not None and str(run_row["bead_id"] or "").strip() == clean_bead:
                    if not bool(run_row["is_temp"]):
                        conn.execute(
                            """
                            UPDATE runs
                            SET bead_id = '',
                                idle_since = NULL,
                                notified_idle_turn = -1,
                                working_since = NULL,
                                working_notified = 0,
                                last_screen_sig = '',
                                screen_sig_streak = 0,
                                loop_notified = 0,
                                stall_reason = '',
                                stall_detail = '',
                                stall_since = NULL,
                                turn_progressed_at = NULL,
                                stall_notified = 0,
                                stall_auto_interrupted = 0,
                                stall_dismissed = 0,
                                updated_at = ?
                            WHERE id = ? AND bead_id = ?
                            """,
                            (now_iso, eff_run_id, clean_bead),
                        )
                    elif str(run_row["status"] or "") in (
                        "starting",
                        "running",
                        "exited_unreported",
                        "launch_stalled",
                    ):
                        outcome = "lease_expired" if status == "expired" else "breaker_released"
                        conn.execute(
                            """
                            UPDATE runs
                            SET status = 'aborted',
                                outcome = ?,
                                ended_at = COALESCE(ended_at, ?),
                                updated_at = ?
                            WHERE id = ? AND bead_id = ?
                            """,
                            (outcome, now_iso, now_iso, eff_run_id, clean_bead),
                        )
                    updated_run = conn.execute(
                        "SELECT * FROM runs WHERE id = ?",
                        (eff_run_id,),
                    ).fetchone()
                    if updated_run is not None:
                        freed_run = row_to_run(updated_run)

                conn.execute(
                    """
                    UPDATE messages
                    SET status = 'failed',
                        last_error = ?
                    WHERE bead_id = ? AND kind = 'dispatch' AND status IN ('queued', 'delivering')
                      AND (run_id = ? OR run_id = '')
                    """,
                    (str(reason or status), clean_bead, eff_run_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE messages
                    SET status = 'failed',
                        last_error = ?
                    WHERE bead_id = ? AND kind = 'dispatch' AND status IN ('queued', 'delivering')
                    """,
                    (str(reason or status), clean_bead),
                )

            msg = self._post_notice(conn, notice_message)

            self.db.advance_revision_locked()
            return released, freed_run, msg
