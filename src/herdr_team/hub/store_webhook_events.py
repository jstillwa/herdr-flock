"""Inbound webhook event queue repository."""

from __future__ import annotations

import json
import math
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.webhook_catalog import _WEBHOOK_EVENT_STATUSES
from herdr_team.identity import InvalidIdentityError, is_canonical_terminal


class WebhookEventsRepo:
    """Composed repository for inbound webhook event queue and replay admission."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_webhook_event(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            headers = json.loads(d.get("headers_json") or "{}")
            if not isinstance(headers, dict):
                headers = {}
        except ValueError:
            headers = {}
        d["headers"] = headers
        d["bead_id"] = str(d.get("bead_id") or "")
        d["branch"] = str(d.get("branch") or "")
        d["ci_info_json"] = str(d.get("ci_info_json") or "")
        d["retry_count"] = int(d.get("retry_count") or 0)
        d["escalated"] = bool(d.get("escalated", 0))
        return d

    def _check_admission_rate_limit_locked(
        self,
        conn: sqlite3.Connection,
        webhook_id: str,
        ref_dt: datetime,
    ) -> int | None:
        if self.db.webhook_admission_limit <= 0 or self.db.webhook_admission_window_sec <= 0:
            return None
        window_start = ref_dt - timedelta(seconds=self.db.webhook_admission_window_sec)
        recent_rows = conn.execute(
            "SELECT received_at FROM webhook_events WHERE webhook_id = ? ORDER BY received_at DESC LIMIT ?",
            (webhook_id, self.db.webhook_admission_limit),
        ).fetchall()
        in_window: list[datetime] = []
        for r in recent_rows:
            try:
                ts = _parse_iso(str(r["received_at"]))
            except ValueError:
                continue
            if ts > window_start:
                in_window.append(ts)
        if len(in_window) < self.db.webhook_admission_limit:
            return None
        oldest = min(in_window)
        return max(
            1,
            math.ceil((oldest + timedelta(seconds=self.db.webhook_admission_window_sec) - ref_dt).total_seconds()),
        )

    def _lookup_replay_duplicate_locked(
        self,
        conn: sqlite3.Connection,
        webhook_id: str,
        replay_key: str,
    ) -> dict[str, Any] | None:
        dup_row = conn.execute(
            "SELECT event_id FROM webhook_replay_keys WHERE webhook_id = ? AND replay_key = ?",
            (webhook_id, replay_key),
        ).fetchone()
        if dup_row is None:
            return None
        existing_row = conn.execute("SELECT * FROM webhook_events WHERE id = ?", (dup_row["event_id"],)).fetchone()
        return self._row_to_webhook_event(existing_row) if existing_row is not None else None

    def admit_webhook_event(
        self,
        *,
        webhook_id: str,
        webhook_slug: str,
        webhook_name: str,
        replay_key: str,
        status: str = "held",
        source_ip: str = "",
        event_type: str = "",
        headers: dict[str, str] | None = None,
        payload_preview: str = "",
        rendered_prompt: str = "",
        bead_id: str = "",
        branch: str = "",
        summary: str = "",
        ci_info_json: str = "",
        expected_updated_at: str | None = None,
        now_ts: datetime | None = None,
    ) -> tuple[str, dict[str, Any] | None, Any]:
        if status not in _WEBHOOK_EVENT_STATUSES:
            raise _BadRequest(f"invalid_webhook_event_status: {status}")
        clean_replay_key = (replay_key or "").strip()
        if not clean_replay_key:
            raise _BadRequest("replay_key is required")

        ref_dt = (now_ts or _utc_now()).astimezone(UTC)
        now_iso = _utc_iso(ref_dt)
        now_key_iso = ref_dt.isoformat(timespec="microseconds")
        expires_key_iso = (ref_dt + timedelta(seconds=self.db.webhook_replay_ttl_sec)).isoformat(
            timespec="microseconds"
        )
        eid = secrets.token_hex(6)
        headers_json = json.dumps(dict(headers or {}))

        with self.db.tx() as conn:
            wh_row = conn.execute(
                "SELECT enabled, require_approval, updated_at FROM webhooks WHERE id = ?",
                (webhook_id,),
            ).fetchone()
            if wh_row is None:
                conn.execute("ROLLBACK")
                return "not_found", None, None
            if not bool(wh_row["enabled"]):
                conn.execute("ROLLBACK")
                return "disabled", None, None

            eff_status = status
            eff_summary = summary
            if eff_status == "approved":
                policy_changed = (
                    expected_updated_at is not None and str(wh_row["updated_at"] or "") != expected_updated_at
                )
                if bool(wh_row["require_approval"]):
                    eff_status = "held"
                    eff_summary = eff_summary or "Held: webhook requires approval"
                elif policy_changed:
                    eff_status = "held"
                    eff_summary = eff_summary or "Held: webhook policy changed during admission"

            conn.execute("DELETE FROM webhook_replay_keys WHERE expires_at <= ?", (now_key_iso,))
            dup_ev = self._lookup_replay_duplicate_locked(conn, webhook_id, clean_replay_key)
            if dup_ev is not None:
                conn.execute("ROLLBACK")
                return "duplicate", dup_ev, None

            retry_after = self._check_admission_rate_limit_locked(conn, webhook_id, ref_dt)
            if retry_after is not None:
                conn.execute("ROLLBACK")
                return "rate_limited", None, retry_after

            try:
                conn.execute(
                    """
                    INSERT INTO webhook_events (
                        id, webhook_id, webhook_slug, webhook_name, status,
                        source_ip, event_type, headers_json, payload_preview,
                        rendered_prompt, run_id, terminal, summary, error,
                        bead_id, branch, retry_count, escalated, ci_info_json,
                        received_at, decided_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, '', ?, ?, 0, 0, ?, ?, NULL)
                    """,
                    (
                        eid,
                        webhook_id,
                        webhook_slug,
                        webhook_name,
                        eff_status,
                        source_ip,
                        event_type,
                        headers_json,
                        payload_preview,
                        rendered_prompt,
                        eff_summary,
                        bead_id,
                        branch,
                        ci_info_json,
                        now_iso,
                    ),
                )
                conn.execute(
                    "INSERT INTO webhook_replay_keys (webhook_id, replay_key, event_id, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (webhook_id, clean_replay_key, eid, now_key_iso, expires_key_iso),
                )
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
                dup_ev = self._lookup_replay_duplicate_locked(conn, webhook_id, clean_replay_key)
                if dup_ev is not None:
                    return "duplicate", dup_ev, None
                raise

            conn.execute("UPDATE webhooks SET last_triggered_at = ? WHERE id = ?", (now_iso, webhook_id))
            row = conn.execute("SELECT * FROM webhook_events WHERE id = ?", (eid,)).fetchone()
            assert row is not None
            return "created", self._row_to_webhook_event(row), None

    def create_webhook_event(
        self,
        *,
        webhook_id: str,
        webhook_slug: str,
        webhook_name: str,
        status: str = "held",
        source_ip: str = "",
        event_type: str = "",
        headers: dict[str, str] | None = None,
        payload_preview: str = "",
        rendered_prompt: str = "",
    ) -> dict[str, Any]:
        if status not in _WEBHOOK_EVENT_STATUSES:
            raise _BadRequest(f"invalid_webhook_event_status: {status}")
        eid = secrets.token_hex(6)
        now = _utc_iso()
        headers_json = json.dumps(dict(headers or {}))
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO webhook_events (
                    id, webhook_id, webhook_slug, webhook_name, status,
                    source_ip, event_type, headers_json, payload_preview,
                    rendered_prompt, run_id, terminal, summary, error,
                    received_at, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', ?, NULL)
                """,
                (
                    eid,
                    webhook_id,
                    webhook_slug,
                    webhook_name,
                    status,
                    source_ip,
                    event_type,
                    headers_json,
                    payload_preview,
                    rendered_prompt,
                    now,
                ),
            )
            conn.execute(
                "UPDATE webhooks SET last_triggered_at = ? WHERE id = ?",
                (now, webhook_id),
            )
            row = conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
            assert row is not None
            return self._row_to_webhook_event(row)

    def list_webhook_events_locked(
        self,
        *,
        webhook_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if webhook_id:
            clauses.append("webhook_id = ?")
            params.append(webhook_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM webhook_events {where} ORDER BY received_at DESC LIMIT ?"  # nosec B608  # where built from constant predicates
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_webhook_event(r) for r in rows]

    def list_webhook_events(
        self,
        *,
        webhook_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_webhook_events_locked(
                webhook_id=webhook_id,
                status=status,
                limit=limit,
            )

    def get_webhook_event(self, eid: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
        return self._row_to_webhook_event(row) if row is not None else None

    def claim_held_webhook_event(
        self,
        eid: str,
        *,
        new_status: str,
    ) -> tuple[str, dict[str, Any] | None]:
        if new_status not in _WEBHOOK_EVENT_STATUSES:
            raise ValueError(f"invalid webhook event status: {new_status}")
        now = _utc_iso()
        with self.db.tx() as conn:
            existing = conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return "not_found", None
            if existing["status"] != "held":
                conn.execute("ROLLBACK")
                return "not_held", self._row_to_webhook_event(existing)
            conn.execute(
                "UPDATE webhook_events SET status = ?, decided_at = ? WHERE id = ? AND status = 'held'",
                (new_status, now, eid),
            )
            updated = conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
            assert updated is not None
            return "ok", self._row_to_webhook_event(updated)

    def claim_webhook_event_for_dispatch(
        self,
        eid: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically transition an 'approved' webhook event to 'dispatching'."""
        with self.db.tx() as conn:
            existing = conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return "not_found", None
            if existing["status"] != "approved":
                conn.execute("ROLLBACK")
                return "not_approved", self._row_to_webhook_event(existing)
            conn.execute(
                "UPDATE webhook_events SET status = 'dispatching' WHERE id = ? AND status = 'approved'",
                (eid,),
            )
            updated = conn.execute(
                "SELECT * FROM webhook_events WHERE id = ?",
                (eid,),
            ).fetchone()
            assert updated is not None
            return "ok", self._row_to_webhook_event(updated)

    def recover_orphaned_webhook_events(
        self,
        *,
        now_iso: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Recover webhook events left in 'dispatching' or 'approved' across a restart."""
        eff_now = now_iso or _utc_iso()
        interrupted: list[dict[str, Any]] = []
        with self.db.tx(bump_revision=False) as conn:
            dispatching_rows = conn.execute(
                "SELECT * FROM webhook_events WHERE status = 'dispatching' ORDER BY received_at ASC, rowid ASC"
            ).fetchall()
            if dispatching_rows:
                conn.execute(
                    """
                    UPDATE webhook_events
                    SET status = 'failed',
                        error = CASE
                            WHEN error = '' THEN 'dispatch_interrupted: hub restarted during dispatch'
                            ELSE error
                        END,
                        decided_at = COALESCE(decided_at, ?)
                    WHERE status = 'dispatching'
                    """,
                    (eff_now,),
                )
                ids = [str(r["id"]) for r in dispatching_rows]
                placeholders = ", ".join("?" for _ in ids)
                updated_rows = conn.execute(
                    f"SELECT * FROM webhook_events WHERE id IN ({placeholders}) ORDER BY received_at ASC, rowid ASC",  # nosec B608  # placeholders is '?' placeholders
                    ids,
                ).fetchall()
                interrupted = [self._row_to_webhook_event(r) for r in updated_rows]

            approved_rows = conn.execute(
                "SELECT * FROM webhook_events WHERE status = 'approved' ORDER BY received_at ASC, rowid ASC"
            ).fetchall()
            orphaned_approved = [self._row_to_webhook_event(r) for r in approved_rows]
        if interrupted:
            self.db.bump_revision()
        return interrupted, orphaned_approved

    def update_webhook_event(self, eid: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "status",
            "run_id",
            "terminal",
            "summary",
            "error",
            "decided_at",
            "bead_id",
            "branch",
            "retry_count",
            "escalated",
        }
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "status":
                if v not in _WEBHOOK_EVENT_STATUSES:
                    raise ValueError(f"invalid webhook event status: {v}")
                updates[k] = v
            elif k == "escalated":
                updates[k] = 1 if _parse_bool(v, "escalated") else 0
            elif k == "retry_count":
                updates[k] = _parse_int(v, "retry_count", minimum=0)
            elif k == "terminal":
                term_val = str(v or "").strip()
                if self.db.strict_identity and term_val and not is_canonical_terminal(term_val):
                    raise InvalidIdentityError(
                        f"webhook_events.terminal must be empty or 'core:<id>/<terminal-id>', got {term_val!r}"
                    )
                updates[k] = term_val
            else:
                updates[k] = v
        if not updates:
            return self.get_webhook_event(eid)
        with self.db.tx(bump_revision=False) as conn:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            cur = conn.execute(
                f"UPDATE webhook_events SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [eid],
            )
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
                row = conn.execute(
                    "SELECT * FROM webhook_events WHERE id = ?",
                    (eid,),
                ).fetchone()
                return self._row_to_webhook_event(row) if row is not None else None
            conn.execute("ROLLBACK")
            return None
