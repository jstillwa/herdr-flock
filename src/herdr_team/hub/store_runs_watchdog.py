"""Run watchdog repository for claims, crash transitions, healing, adoption, and activity tracking."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.store_messages import MessagesRepo
from herdr_team.hub.store_runs import (
    _UNSET,
    DEFAULT_CRASH_REARM_COOLDOWN_SEC,
    _in_crash_cooldown,
    row_to_run,
)
from herdr_team.identity import validate_run_identity


class RunsWatchdogRepo:
    """Composed repository for run watchdog claims, crash transitions, heal, adopt, and activity."""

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

    def _transition_active_run_exited_conn(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        ended_at: str,
        exit_code: int | None,
        crash_rearm_cooldown_sec: float,
        now: str,
    ) -> tuple[dict[str, Any], bool] | None:
        existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if existing is None or existing["status"] not in ("starting", "running"):
            return None
        claim_notice = not bool(existing["crash_notified"])
        if claim_notice and _in_crash_cooldown(existing["last_healed_at"], ended_at, crash_rearm_cooldown_sec):
            claim_notice = False
        cur = conn.execute(
            """
            UPDATE runs
            SET status = 'exited_unreported',
                ended_at = COALESCE(ended_at, ?),
                exit_code = ?,
                crash_notified = CASE WHEN ? THEN 1 ELSE crash_notified END,
                stall_reason = '',
                stall_detail = '',
                stall_since = NULL,
                stall_notified = 0,
                stall_auto_interrupted = 0,
                stall_dismissed = 0,
                updated_at = ?
            WHERE id = ? AND status IN ('starting', 'running') AND identity_state = 'canonical'
            """,
            (ended_at, exit_code, 1 if claim_notice else 0, now, run_id),
        )
        if cur.rowcount == 0:
            return None
        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        self.db.append_run_event_locked(
            conn,
            run_id=run_id,
            kind="run.status",
            payload={
                "from_status": str(existing["status"]),
                "to_status": "exited_unreported",
                "exit_code": exit_code,
                "ended_at": ended_at,
                "bead_id": str(updated["bead_id"] or ""),
                "terminal": str(updated["terminal"] or ""),
            },
            ts=now,
        )
        if claim_notice:
            self.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="watchdog.notice",
                payload={
                    "notice_kind": "crash",
                    "exit_code": exit_code,
                    "bead_id": str(updated["bead_id"] or ""),
                    "agent": str(updated["agent"] or ""),
                    "terminal": str(updated["terminal"] or ""),
                    "deferred": False,
                },
                ts=now,
            )
        return row_to_run(updated), claim_notice

    def transition_active_run_exited_with_notice(
        self,
        run_id: str,
        *,
        ended_at: str,
        exit_code: int | None = None,
        notice_message: dict[str, Any] | None = None,
        crash_rearm_cooldown_sec: float = DEFAULT_CRASH_REARM_COOLDOWN_SEC,
    ) -> tuple[dict[str, Any], bool, dict[str, Any] | None] | None:
        """Atomically transition an active run to exited_unreported and queue its crash notice."""
        now = _utc_iso()
        with self.db.tx() as conn:
            res = self._transition_active_run_exited_conn(
                conn,
                run_id,
                ended_at=ended_at,
                exit_code=exit_code,
                crash_rearm_cooldown_sec=crash_rearm_cooldown_sec,
                now=now,
            )
            if res is None:
                conn.execute("ROLLBACK")
                return None
            updated, claim_notice = res
            msg: dict[str, Any] | None = None
            if claim_notice and notice_message is not None:
                if self._post_message_fn is not None:
                    msg = self._post_message_fn(**notice_message)
                else:
                    msg = self.messages.post_message_conn(conn, **notice_message)
            return updated, claim_notice, msg

    def transition_active_run_exited(
        self,
        run_id: str,
        *,
        ended_at: str,
        exit_code: int | None = None,
    ) -> dict[str, Any] | None:
        """Atomically transition an active run to exited_unreported; returns row iff transitioned."""
        res = self.transition_active_run_exited_with_notice(
            run_id,
            ended_at=ended_at,
            exit_code=exit_code,
            notice_message=None,
        )
        return res[0] if res is not None else None

    def _claim_deferred_crash_conn(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        now_iso: str,
        crash_rearm_cooldown_sec: float,
        now: str,
    ) -> dict[str, Any] | None:
        existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if (
            existing is None
            or existing["status"] != "exited_unreported"
            or row_identity_state(existing) == "unresolved"
            or bool(existing["crash_notified"])
            or not existing["last_healed_at"]
            or _in_crash_cooldown(existing["last_healed_at"], now_iso, crash_rearm_cooldown_sec)
        ):
            return None
        cur = conn.execute(
            """
            UPDATE runs
            SET crash_notified = 1,
                updated_at = ?
            WHERE id = ? AND status = 'exited_unreported' AND identity_state = 'canonical' AND crash_notified = 0
            """,
            (now, run_id),
        )
        if cur.rowcount == 0:
            return None
        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        self.db.append_run_event_locked(
            conn,
            run_id=run_id,
            kind="watchdog.notice",
            payload={
                "notice_kind": "crash",
                "exit_code": updated["exit_code"],
                "bead_id": str(updated["bead_id"] or ""),
                "agent": str(updated["agent"] or ""),
                "terminal": str(updated["terminal"] or ""),
                "deferred": True,
            },
            ts=now,
        )
        return row_to_run(updated)

    def claim_deferred_crash_notice(
        self,
        run_id: str,
        *,
        now_iso: str,
        notice_message: dict[str, Any] | None = None,
        crash_rearm_cooldown_sec: float = DEFAULT_CRASH_REARM_COOLDOWN_SEC,
    ) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        """Atomically claim a deferred crash notice on an exited_unreported run past heal cooldown."""
        now = _utc_iso()
        with self.db.tx() as conn:
            updated = self._claim_deferred_crash_conn(
                conn,
                run_id,
                now_iso=now_iso,
                crash_rearm_cooldown_sec=crash_rearm_cooldown_sec,
                now=now,
            )
            if updated is None:
                conn.execute("ROLLBACK")
                return None
            msg: dict[str, Any] | None = None
            if notice_message is not None:
                if self._post_message_fn is not None:
                    msg = self._post_message_fn(**notice_message)
                else:
                    msg = self.messages.post_message_conn(conn, **notice_message)
            return updated, msg

    def heal_exited_run(
        self,
        run_id: str,
        *,
        updated_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically heal an exited_unreported run back to running; returns row iff transitioned."""
        now = updated_at or _utc_iso()
        with self.db.tx() as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET status = 'running',
                    ended_at = NULL,
                    exit_code = NULL,
                    idle_since = NULL,
                    notified_idle_turn = -1,
                    notified_blocked_turn = -1,
                    notified_error_turn = -1,
                    crash_notified = 0,
                    reconciler_added_failed = 0,
                    last_healed_at = ?,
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
                WHERE id = ?
                  AND status = 'exited_unreported'
                  AND identity_state = 'canonical'
                  AND (
                      bead_id = ''
                      OR (
                          NOT EXISTS (
                              SELECT 1 FROM runs r2
                              WHERE r2.bead_id = runs.bead_id
                                AND r2.id != runs.id
                                AND r2.status IN ('starting', 'running')
                          )
                          AND NOT EXISTS (
                              SELECT 1 FROM bead_leases l
                              WHERE l.bead_id = runs.bead_id
                                AND l.status = 'active'
                                AND l.run_id != ''
                                AND l.run_id != runs.id
                          )
                      )
                  )
                """,
                (now, now, run_id),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            self.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="run.status",
                payload={
                    "from_status": "exited_unreported",
                    "to_status": "running",
                    "bead_id": str(updated["bead_id"] or ""),
                    "terminal": str(updated["terminal"] or ""),
                },
                ts=now,
            )
            return row_to_run(updated)

    def adopt_starting_run(
        self,
        run_id: str,
        *,
        terminal: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically adopt a starting run to running when a matching live terminal is observed."""
        now = updated_at or _utc_iso()
        clean_term = (terminal or "").strip()
        with self.db.tx() as conn:
            existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if existing is None or existing["status"] != "starting" or row_identity_state(existing) == "unresolved":
                conn.execute("ROLLBACK")
                return None
            eff_term = str(existing["terminal"] or "").strip() or clean_term
            if self.db.strict_identity:
                validate_run_identity(existing["machine"], eff_term, existing["lead_addr"])
            cur = conn.execute(
                """
                UPDATE runs
                SET status = 'running',
                    terminal = CASE WHEN TRIM(terminal) = '' THEN ? ELSE terminal END,
                    updated_at = ?
                WHERE id = ? AND status = 'starting' AND identity_state = 'canonical'
                """,
                (eff_term, now, run_id),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            self.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="run.status",
                payload={
                    "from_status": "starting",
                    "to_status": "running",
                    "bead_id": str(updated["bead_id"] or ""),
                    "terminal": str(updated["terminal"] or ""),
                },
                ts=now,
            )
            return row_to_run(updated)

    def update_run_activity(
        self,
        run_id: str,
        *,
        last_turn: int,
        last_osc_status: str,
        idle_since: str | None,
        notified_idle_turn: Any = _UNSET,
        notified_request_msg_id: Any = _UNSET,
        working_since: Any = _UNSET,
        working_notified: Any = _UNSET,
        last_screen_sig: Any = _UNSET,
        screen_sig_streak: Any = _UNSET,
        loop_notified: Any = _UNSET,
        turn_progressed_at: Any = _UNSET,
        stall_reason: Any = _UNSET,
        stall_detail: Any = _UNSET,
        stall_since: Any = _UNSET,
        stall_notified: Any = _UNSET,
        stall_auto_interrupted: Any = _UNSET,
        stall_dismissed: Any = _UNSET,
        stall_clear_reason: str = "recovered",
    ) -> dict[str, Any] | None:
        """Update activity tracking fields on a running run."""
        now = _utc_iso()
        set_clauses = [
            "last_turn = ?",
            "last_osc_status = ?",
            "idle_since = ?",
        ]
        params: list[Any] = [int(last_turn), str(last_osc_status or ""), idle_since]
        if notified_idle_turn is not _UNSET:
            set_clauses.append("notified_idle_turn = ?")
            params.append(max(-1, int(notified_idle_turn)))
        if notified_request_msg_id is not _UNSET:
            set_clauses.append("notified_request_msg_id = ?")
            params.append(str(notified_request_msg_id or "").strip())
        if working_since is not _UNSET:
            if working_since is None:
                set_clauses.append("working_since = NULL")
            else:
                set_clauses.append("working_since = COALESCE(working_since, ?)")
                params.append(str(working_since))
        if working_notified is not _UNSET:
            set_clauses.append("working_notified = ?")
            params.append(1 if working_notified else 0)
        if last_screen_sig is not _UNSET:
            set_clauses.append("last_screen_sig = ?")
            params.append(str(last_screen_sig or ""))
        if screen_sig_streak is not _UNSET:
            set_clauses.append("screen_sig_streak = ?")
            params.append(max(0, int(screen_sig_streak)))
        if loop_notified is not _UNSET:
            set_clauses.append("loop_notified = ?")
            params.append(1 if loop_notified else 0)
        if turn_progressed_at is not _UNSET:
            set_clauses.append(
                "turn_progressed_at = ?" if turn_progressed_at is not None else "turn_progressed_at = NULL"
            )
            if turn_progressed_at is not None:
                params.append(str(turn_progressed_at))
        if stall_reason is not _UNSET:
            set_clauses.append("stall_reason = ?")
            params.append(str(stall_reason or ""))
        if stall_detail is not _UNSET:
            set_clauses.append("stall_detail = ?")
            params.append(str(stall_detail or ""))
        if stall_since is not _UNSET:
            set_clauses.append("stall_since = ?" if stall_since is not None else "stall_since = NULL")
            if stall_since is not None:
                params.append(str(stall_since))
        if stall_notified is not _UNSET:
            set_clauses.append("stall_notified = ?")
            params.append(1 if stall_notified else 0)
        if stall_auto_interrupted is not _UNSET:
            set_clauses.append("stall_auto_interrupted = ?")
            params.append(1 if stall_auto_interrupted else 0)
        if stall_dismissed is not _UNSET:
            set_clauses.append("stall_dismissed = ?")
            params.append(1 if stall_dismissed else 0)
        set_clauses.append("updated_at = ?")
        params.extend([now, run_id])
        with self.db.tx() as conn:
            prev_row = conn.execute(
                "SELECT last_osc_status, stall_reason FROM runs WHERE id = ? AND status = 'running'",
                (run_id,),
            ).fetchone()
            if prev_row is None:
                conn.execute("ROLLBACK")
                return None
            cur = conn.execute(
                f"UPDATE runs SET {', '.join(set_clauses)} WHERE id = ? AND status = 'running'",  # nosec B608  # set_clauses are hardcoded assignments
                params,
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            prev_osc = str(prev_row["last_osc_status"] or "")
            next_osc = str(updated["last_osc_status"] or "")
            if next_osc != prev_osc:
                self.db.append_run_event_locked(
                    conn,
                    run_id=run_id,
                    kind="run.osc_status",
                    payload={
                        "from_osc_status": prev_osc,
                        "to_osc_status": next_osc,
                        "turn": int(last_turn),
                    },
                    ts=now,
                )
            prev_stall = str(prev_row["stall_reason"] or "")
            next_stall = str(updated["stall_reason"] or "")
            if not prev_stall and next_stall:
                self.db.append_run_event_locked(
                    conn,
                    run_id=run_id,
                    kind="run.stalled",
                    payload={
                        "stall_reason": next_stall,
                        "stall_detail": str(updated["stall_detail"] or ""),
                        "turn": int(last_turn),
                        "bead_id": str(updated["bead_id"] or ""),
                        "agent": str(updated["agent"] or ""),
                        "terminal": str(updated["terminal"] or ""),
                    },
                    ts=now,
                )
            elif prev_stall and not next_stall:
                self.db.append_run_event_locked(
                    conn,
                    run_id=run_id,
                    kind="run.stall_cleared",
                    payload={
                        "prev_stall_reason": prev_stall,
                        "clear_reason": str(stall_clear_reason or "recovered"),
                        "turn": int(last_turn),
                        "bead_id": str(updated["bead_id"] or ""),
                        "agent": str(updated["agent"] or ""),
                        "terminal": str(updated["terminal"] or ""),
                    },
                    ts=now,
                )
            return row_to_run(updated)

    def _claim_run_notice_conn(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        kind: str,
        turn: int,
        now: str,
        request_msg_id: str = "",
    ) -> dict[str, Any] | None:
        turn_cols = {
            "blocked": "notified_blocked_turn",
            "error": "notified_error_turn",
        }
        flag_cols = {
            "working": "working_notified",
            "loop": "loop_notified",
            "stall": "stall_notified",
        }
        if kind == "idle":
            turn_int = int(turn)
            cur = conn.execute(
                "UPDATE runs SET notified_idle_turn = ?, updated_at = ? "
                "WHERE id = ? AND status = 'running' AND identity_state = 'canonical' AND notified_idle_turn < 0",
                (turn_int, now, run_id),
            )
        elif kind == "silence":
            clean_msg_id = str(request_msg_id or "").strip()
            if not clean_msg_id:
                raise ValueError("silence watchdog notice requires request_msg_id")
            cur = conn.execute(
                "UPDATE runs SET notified_request_msg_id = ?, updated_at = ? "
                "WHERE id = ? AND status = 'running' AND identity_state = 'canonical' "
                "AND notified_request_msg_id != ?",
                (clean_msg_id, now, run_id, clean_msg_id),
            )
        elif kind in turn_cols:
            col = turn_cols[kind]
            turn_int = int(turn)
            cur = conn.execute(
                f"UPDATE runs SET {col} = ?, updated_at = ? "  # nosec B608  # col from hardcoded turn_cols map
                f"WHERE id = ? AND status = 'running' AND identity_state = 'canonical' AND {col} < ?",
                (turn_int, now, run_id, turn_int),
            )
        elif kind in flag_cols:
            col = flag_cols[kind]
            cur = conn.execute(
                f"UPDATE runs SET {col} = 1, updated_at = ? "  # nosec B608  # col from hardcoded flag_cols map
                f"WHERE id = ? AND status = 'running' AND identity_state = 'canonical' AND {col} = 0",
                (now, run_id),
            )
        else:
            raise ValueError(f"invalid watchdog notice kind: {kind}")
        if cur.rowcount == 0:
            return None
        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        notice_payload: dict[str, Any] = {
            "notice_kind": kind,
            "turn": int(turn),
            "bead_id": str(updated["bead_id"] or ""),
            "agent": str(updated["agent"] or ""),
            "terminal": str(updated["terminal"] or ""),
            "deferred": False,
        }
        if kind == "stall":
            notice_payload["stall_reason"] = str(updated["stall_reason"] or "")
            notice_payload["stall_detail"] = str(updated["stall_detail"] or "")
        elif kind == "silence":
            notice_payload["request_msg_id"] = str(request_msg_id or "").strip()
        self.db.append_run_event_locked(
            conn,
            run_id=run_id,
            kind="watchdog.notice",
            payload=notice_payload,
            ts=now,
        )
        return row_to_run(updated)

    def _claim_watchdog_notice_tx(
        self,
        run_id: str,
        *,
        kind: str,
        turn: int,
        message: dict[str, Any] | None,
        request_msg_id: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        now = _utc_iso()
        with self.db.tx() as conn:
            updated = self._claim_run_notice_conn(
                conn,
                run_id,
                kind=kind,
                turn=turn,
                now=now,
                request_msg_id=request_msg_id,
            )
            if updated is None:
                conn.execute("ROLLBACK")
                return None
            msg: dict[str, Any] | None = None
            if message is not None:
                if self._post_message_fn is not None:
                    msg = self._post_message_fn(**message)
                else:
                    msg = self.messages.post_message_conn(conn, **message)
            return updated, msg

    def claim_watchdog_batch(
        self,
        claims: list[dict[str, Any]],
        *,
        build_message: Callable[[list[dict[str, Any]]], dict[str, Any] | None],
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Atomically claim a batch of watchdog notices/exits and queue one coalesced message."""
        now = _utc_iso()
        with self.db.tx() as conn:
            results: list[dict[str, Any]] = []
            winning_notices: list[dict[str, Any]] = []
            for item in claims:
                ctype = item["claim_type"]
                run_id = item["run_id"]
                if ctype == "run_notice":
                    updated = self._claim_run_notice_conn(
                        conn,
                        run_id,
                        kind=item["kind"],
                        turn=int(item["turn"]),
                        now=now,
                        request_msg_id=str(item.get("request_msg_id") or ""),
                    )
                    if updated is None:
                        continue
                    results.append({"claim": item, "run": updated, "claim_notice": True})
                    winning_notices.append(item)
                elif ctype == "crash":
                    res = self._transition_active_run_exited_conn(
                        conn,
                        run_id,
                        ended_at=str(item["ended_at"]),
                        exit_code=item.get("exit_code"),
                        crash_rearm_cooldown_sec=float(
                            item.get("crash_rearm_cooldown_sec", DEFAULT_CRASH_REARM_COOLDOWN_SEC)
                        ),
                        now=now,
                    )
                    if res is None:
                        continue
                    updated, claim_notice = res
                    results.append({"claim": item, "run": updated, "claim_notice": claim_notice})
                    if claim_notice:
                        winning_notices.append(item)
                elif ctype == "deferred_crash":
                    updated = self._claim_deferred_crash_conn(
                        conn,
                        run_id,
                        now_iso=str(item["now_iso"]),
                        crash_rearm_cooldown_sec=float(
                            item.get("crash_rearm_cooldown_sec", DEFAULT_CRASH_REARM_COOLDOWN_SEC)
                        ),
                        now=now,
                    )
                    if updated is None:
                        continue
                    results.append({"claim": item, "run": updated, "claim_notice": True})
                    winning_notices.append(item)
                else:
                    raise ValueError(f"invalid watchdog batch claim_type: {ctype}")

            if not results:
                conn.execute("ROLLBACK")
                return [], None

            msg: dict[str, Any] | None = None
            if winning_notices:
                msg_kwargs = build_message(winning_notices)
                if msg_kwargs is not None:
                    if self._post_message_fn is not None:
                        msg = self._post_message_fn(**msg_kwargs)
                    else:
                        msg = self.messages.post_message_conn(conn, **msg_kwargs)
            return results, msg

    def claim_run_watchdog_notice(
        self,
        run_id: str,
        *,
        kind: str,
        turn: int,
        request_msg_id: str = "",
    ) -> dict[str, Any] | None:
        """Atomically claim a per-turn watchdog notice; returns row iff this caller won."""
        res = self._claim_watchdog_notice_tx(
            run_id,
            kind=kind,
            turn=turn,
            message=None,
            request_msg_id=request_msg_id,
        )
        return res[0] if res is not None else None

    def claim_watchdog_notice_with_message(
        self,
        run_id: str,
        *,
        kind: str,
        turn: int,
        message: dict[str, Any],
        request_msg_id: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Atomically claim a per-turn watchdog notice and queue its message in one transaction."""
        res = self._claim_watchdog_notice_tx(
            run_id,
            kind=kind,
            turn=turn,
            message=message,
            request_msg_id=request_msg_id,
        )
        if res is None:
            return None
        updated, msg = res
        assert msg is not None
        return updated, msg


__all__ = [
    "DEFAULT_CRASH_REARM_COOLDOWN_SEC",
    "_UNSET",
    "RunsWatchdogRepo",
    "_in_crash_cooldown",
]
