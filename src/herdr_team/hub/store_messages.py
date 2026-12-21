"""Messages repository: queueing, claim/ack delivery leases, and cancellation."""

from __future__ import annotations

import secrets
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_int
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.delivery import DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_MESSAGE_LEASE_SEC
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.hub.store_messages_delivery import (
    _MESSAGE_STATUSES,
    ack_message_delivery,
    check_claim_fence_and_fifo_conn,
    delete_message,
    expand_terminal_variants,
    find_silence_evidence_conn,
    list_exit_candidates_conn,
    reclaim_expired_leases_locked,
    resolve_replacement_run_id_conn,
    resolve_retarget_destination,
    update_message,
)
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    validate_message_identity,
)
from herdr_team.terminals import TerminalIndex

_NON_TERMINAL_TARGETS = (HUMAN_SENTINEL, *sorted(SERVICE_SENDERS))


class MessagesRepo:
    """Composed repository for queued messages and the claim/ack delivery protocol."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db
        self.delivery_lock = threading.Lock()
        self.pending_acks_lock = threading.Lock()
        self.pending_message_acks: dict[str, dict[str, Any]] = {}
        self.queue_target_cursor = ""

    @staticmethod
    def row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d.setdefault("identity_state", "canonical")
        d.setdefault("bounced_to", "")
        return d

    def list_messages_locked(
        self,
        limit: int = 200,
        q: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        project: str | None = None,
        to_addr: str | None = None,
        order: str = "desc",
    ) -> list[dict[str, Any]]:
        clean_order = str(order or "desc").strip().lower()
        if clean_order not in ("asc", "desc"):
            raise _BadRequest(f"invalid_message_order: {order}")
        order_sql = "ASC" if clean_order == "asc" else "DESC"
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (("bead_id", bead_id), ("status", status), ("project", project), ("to_addr", to_addr)):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        if q:
            like = f"%{q}%"
            clauses.append(
                "(body LIKE ? OR from_addr LIKE ? OR to_addr LIKE ? OR bead_id LIKE ? OR from_agent LIKE ? OR to_agent LIKE ?)"
            )
            params.extend([like] * 6)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(
            f"SELECT * FROM messages {where} ORDER BY created_at {order_sql}, rowid {order_sql} LIMIT ?", params
        ).fetchall()  # nosec B608  # where built from hardcoded column predicates and order_sql is ASC/DESC
        return attach_repair_metadata(self.db.conn, "messages", [self.row_to_message(r) for r in rows])

    def list_messages(
        self,
        limit: int = 200,
        q: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        project: str | None = None,
        to_addr: str | None = None,
        order: str = "desc",
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_messages_locked(
                limit=limit,
                q=q,
                bead_id=bead_id,
                status=status,
                project=project,
                to_addr=to_addr,
                order=order,
            )

    def list_pending_dispatch_beads_for_run(self, run_id: str) -> set[str]:
        """Return all bead IDs with queued or delivering dispatches for a specific run."""
        clean_run_id = str(run_id or "").strip()
        if not clean_run_id:
            return set()
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT DISTINCT TRIM(bead_id) AS bead_id
                FROM messages
                WHERE run_id = ?
                  AND kind = 'dispatch'
                  AND status IN ('queued', 'delivering')
                  AND TRIM(bead_id) != ''
                """,
                (clean_run_id,),
            ).fetchall()
        return {str(r["bead_id"]) for r in rows}

    def list_exit_candidates(self, *, run_id: str, bare_term: str, limit: int = 200) -> list[dict[str, Any]]:
        """Return recent note/request messages that may be an `/exit` command targeting a run."""
        with self.db.lock:
            return list_exit_candidates_conn(self.db.conn, run_id=run_id, bare_term=bare_term, limit=limit)

    def find_silence_evidence(
        self, *, run_id: str, bare_ids: Iterable[str]
    ) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Atomically fetch pending recipients, delivered requests, replies, and questions."""
        with self.db.lock:
            return find_silence_evidence_conn(self.db.conn, run_id=run_id, bare_ids=list(bare_ids))

    def list_queued_messages(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM messages WHERE status = 'queued' AND identity_state = 'canonical' ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (_clamp_limit(limit),),
            ).fetchall()
        return [self.row_to_message(r) for r in rows]

    def list_delivering_messages(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM messages WHERE status = 'delivering' AND identity_state = 'canonical' ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (_clamp_limit(limit),),
            ).fetchall()
        return [self.row_to_message(r) for r in rows]

    def _has_queued_delivery_targets_locked(self) -> bool:
        placeholders = ", ".join("?" for _ in _NON_TERMINAL_TARGETS)
        row = self.db.conn.execute(
            f"SELECT 1 FROM queue_targets WHERE to_addr NOT IN ({placeholders}) LIMIT 1",  # nosec B608  # placeholders is '?' placeholders
            _NON_TERMINAL_TARGETS,
        ).fetchone()
        return row is not None

    def has_queued_delivery_targets(self) -> bool:
        """Return True when at least one canonical non-sentinel terminal has queued messages."""
        with self.db.lock:
            return self._has_queued_delivery_targets_locked()

    def has_delivery_work(self) -> bool:
        """Return True when queued messages, active leases, or pending acks need a delivery tick."""
        with self.pending_acks_lock:
            if self.pending_message_acks:
                return True
        with self.db.lock:
            if self._has_queued_delivery_targets_locked():
                return True
            delivering_row = self.db.conn.execute(
                "SELECT 1 FROM messages WHERE status = 'delivering' AND identity_state = 'canonical' LIMIT 1"
            ).fetchone()
            return delivering_row is not None

    def reclaim_expired_leases_locked(
        self,
        conn: sqlite3.Connection,
        now_dt: datetime | None = None,
    ) -> list[str]:
        return reclaim_expired_leases_locked(self.db, conn, now_dt)

    def reclaim_expired_message_leases(self, now_iso: str | None = None) -> list[str]:
        ref = _parse_iso(now_iso) if now_iso else _utc_now()
        with self.db.tx(bump_revision=False) as conn:
            reclaimed = reclaim_expired_leases_locked(self.db, conn, ref)
            if reclaimed:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return reclaimed

    def queued_delivery_heads(self, index: TerminalIndex, limit: int = 200) -> list[dict[str, Any]]:
        """Capture stable FIFO head IDs for a rotating page of destinations and their aliases."""
        heads_query = """
            SELECT q.to_addr, q.queued_count, m.id, m.created_at, m.rowid AS position
            FROM queue_targets q JOIN messages m ON m.rowid = (
                SELECT rowid FROM messages
                WHERE to_addr = q.to_addr AND status = 'queued' AND identity_state = 'canonical'
                ORDER BY created_at, rowid LIMIT 1
            )
        """
        page_query = heads_query + " WHERE q.to_addr > ? ORDER BY q.to_addr LIMIT ?"
        with self.db.lock:
            cursor = self.queue_target_cursor
            page = self.db.conn.execute(page_query, (cursor, limit)).fetchall()
            if not page and cursor:
                cursor = ""
                page = self.db.conn.execute(page_query, (cursor, limit)).fetchall()
            self.queue_target_cursor = page[-1]["to_addr"] if len(page) == limit else ""
            heads = {row["to_addr"]: row for row in page}
            # A name and an address can fall on different pages. Include both
            # before ordering by enqueue time, even for a machine-qualified name.
            if cursor or len(page) == limit:

                def matched_key(addr: str) -> str | None:
                    term = index.match(addr, live_only=False)
                    if term and term.get("address"):
                        return index.queue_address_key(str(term["address"]).strip())
                    return None

                keys = {key for addr in heads if (key := matched_key(addr)) is not None}
                suffixes = set()
                for term in index.terminals:
                    address = str(term.get("address") or "").strip()
                    if address and index.queue_address_key(address) in keys:
                        suffixes.add(address.split("/", 1)[-1])
                        if term.get("name"):
                            suffixes.add(str(term["name"]).strip())
                if suffixes:
                    slots = ", ".join("?" for _ in suffixes)
                    alias_query = heads_query + f" WHERE substr(q.to_addr, instr(q.to_addr, '/') + 1) IN ({slots})"
                    for row in self.db.conn.execute(alias_query, tuple(suffixes)):
                        addr = row["to_addr"]
                        if addr not in heads and matched_key(addr) in keys:
                            heads[addr] = row
        return [dict(row) for row in sorted(heads.values(), key=lambda r: (r["created_at"], r["position"]))]

    def get_message(self, msg_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            if row is None:
                return None
            return attach_repair_metadata(self.db.conn, "messages", [self.row_to_message(row)])[0]

    def _prepare_post_message(
        self,
        *,
        from_addr: str,
        to_addr: str,
        body: str,
        bead_id: str = "",
        run_id: str = "",
        kind: str = "request",
        mode: str = "send",
        status: str = "delivered",
        from_agent: str = "",
        to_agent: str = "",
        project: str = "",
        delivered_at: str | None = None,
        attempts: int = 0,
        last_error: str = "",
        next_retry_at: str | None = None,
        bounced_to: str = "",
    ) -> tuple[list[str], list[Any], str, str]:
        if status not in _MESSAGE_STATUSES:
            raise _BadRequest(f"invalid_message_status: {status}")
        if status == "delivering":
            raise _BadRequest("cannot_set_delivering_without_claim")
        if self.db.strict_identity:
            validate_message_identity(from_addr, to_addr)
        eff_attempts = _parse_int(attempts, "attempts", default=0, minimum=0)
        eff_next_retry_at: str | None = None
        if next_retry_at is not None:
            if not isinstance(next_retry_at, str) or not next_retry_at.strip():
                raise _BadRequest("invalid_next_retry_at")
            try:
                eff_next_retry_at = _utc_iso(_parse_iso(next_retry_at.strip()))
            except ValueError as exc:
                raise _BadRequest("invalid_next_retry_at") from exc
        msg_id = secrets.token_hex(8)
        now = _utc_iso()
        eff_delivered_at = now if (delivered_at is None and status == "delivered") else delivered_at
        cols = [
            "id",
            "from_addr",
            "to_addr",
            "bead_id",
            "run_id",
            "kind",
            "mode",
            "body",
            "created_at",
            "status",
            "from_agent",
            "to_agent",
            "project",
            "delivered_at",
            "attempts",
            "last_error",
        ]
        vals: list[Any] = [
            msg_id,
            from_addr,
            to_addr,
            bead_id,
            run_id,
            kind,
            mode,
            body,
            now,
            status,
            from_agent,
            to_agent,
            project,
            eff_delivered_at,
            eff_attempts,
            last_error,
        ]
        if eff_next_retry_at is not None:
            cols.append("next_retry_at")
            vals.append(eff_next_retry_at)
        if bounced_to:
            cols.append("bounced_to")
            vals.append(bounced_to)
        return cols, vals, msg_id, now

    def post_message_conn(
        self,
        conn: sqlite3.Connection,
        *,
        from_addr: str,
        to_addr: str,
        body: str,
        bead_id: str = "",
        run_id: str = "",
        kind: str = "request",
        mode: str = "send",
        status: str = "delivered",
        from_agent: str = "",
        to_agent: str = "",
        project: str = "",
        delivered_at: str | None = None,
        attempts: int = 0,
        last_error: str = "",
        next_retry_at: str | None = None,
        bounced_to: str = "",
    ) -> dict[str, Any]:
        cols, vals, msg_id, now = self._prepare_post_message(
            from_addr=from_addr,
            to_addr=to_addr,
            body=body,
            bead_id=bead_id,
            run_id=run_id,
            kind=kind,
            mode=mode,
            status=status,
            from_agent=from_agent,
            to_agent=to_agent,
            project=project,
            delivered_at=delivered_at,
            attempts=attempts,
            last_error=last_error,
            next_retry_at=next_retry_at,
            bounced_to=bounced_to,
        )
        placeholders = ", ".join("?" for _ in cols)
        conn.execute(
            f"INSERT INTO messages ({', '.join(cols)}) VALUES ({placeholders})",  # nosec B608  # cols from hardcoded allowlist
            vals,
        )
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        assert row is not None
        self.db.append_run_event_locked(
            conn,
            run_id=str(row["run_id"] or ""),
            kind="message.posted",
            payload={
                "message_id": msg_id,
                "kind": str(row["kind"] or ""),
                "mode": str(row["mode"] or ""),
                "status": str(row["status"] or ""),
                "from_addr": str(row["from_addr"] or ""),
                "to_addr": str(row["to_addr"] or ""),
                "bead_id": str(row["bead_id"] or ""),
                "attempts": int(row["attempts"] or 0),
            },
            ts=now,
        )
        return dict(row)

    def post_message(
        self,
        *,
        from_addr: str,
        to_addr: str,
        body: str,
        bead_id: str = "",
        run_id: str = "",
        kind: str = "request",
        mode: str = "send",
        status: str = "delivered",
        from_agent: str = "",
        to_agent: str = "",
        project: str = "",
        delivered_at: str | None = None,
        attempts: int = 0,
        last_error: str = "",
        next_retry_at: str | None = None,
        bounced_to: str = "",
    ) -> dict[str, Any]:
        kwargs = {
            "from_addr": from_addr,
            "to_addr": to_addr,
            "body": body,
            "bead_id": bead_id,
            "run_id": run_id,
            "kind": kind,
            "mode": mode,
            "status": status,
            "from_agent": from_agent,
            "to_agent": to_agent,
            "project": project,
            "delivered_at": delivered_at,
            "attempts": attempts,
            "last_error": last_error,
            "next_retry_at": next_retry_at,
            "bounced_to": bounced_to,
        }
        active_conn = self.db.active_tx_conn
        if active_conn is not None:
            return self.post_message_conn(active_conn, **kwargs)
        with self.db.tx() as conn:
            return self.post_message_conn(conn, **kwargs)

    def claim_message(
        self,
        msg_id: str,
        *,
        owner: str = "hub",
        lease_sec: float = _DEFAULT_MESSAGE_LEASE_SEC,
        require_fifo: bool = False,
        target_aliases: list[str] | tuple[str, ...] | set[str] | None = None,
        expected_to_addrs: list[str] | tuple[str, ...] | set[str] | None = None,
        now_iso: str | None = None,
        force_now: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        clean_owner = (owner or "").strip() or "client"
        eff_lease = max(0.01, min(3600.0, float(lease_sec)))
        forced_ref = _parse_iso(now_iso) if (now_iso and force_now) else None
        token = secrets.token_hex(8)
        with self.db.tx(bump_revision=False) as conn:
            ref = forced_ref if forced_ref is not None else _utc_now()
            lease_until = _utc_iso(ref + timedelta(seconds=eff_lease))
            reclaimed = reclaim_expired_leases_locked(self.db, conn, ref)
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            if row is None:
                if reclaimed:
                    self.db.advance_revision_locked()
                else:
                    conn.execute("ROLLBACK")
                return 404, {"detail": "message_not_found"}
            if row_identity_state(row) == "unresolved":
                if reclaimed:
                    self.db.advance_revision_locked()
                else:
                    conn.execute("ROLLBACK")
                return 409, {
                    "detail": "identity_unresolved",
                    "error": "identity_unresolved",
                    "message": self.row_to_message(row),
                }
            status = str(row["status"])
            if status != "queued":
                detail = (
                    "message_already_delivering"
                    if status == "delivering"
                    else ("message_already_delivered" if status == "delivered" else "message_not_queued")
                )
                if reclaimed:
                    self.db.advance_revision_locked()
                else:
                    conn.execute("ROLLBACK")
                return 409, {"detail": detail, "message": dict(row)}

            fifo_err = check_claim_fence_and_fifo_conn(
                conn,
                msg_id=msg_id,
                row=row,
                require_fifo=require_fifo,
                target_aliases=target_aliases,
                expected_to_addrs=expected_to_addrs,
            )
            if fifo_err is not None:
                if reclaimed:
                    self.db.advance_revision_locked()
                else:
                    conn.execute("ROLLBACK")
                return 409, fifo_err

            new_attempts = int(row["attempts"] or 0) + 1
            cur = conn.execute(
                """
                UPDATE messages
                SET status = 'delivering',
                    delivery_owner = ?,
                    claim_token = ?,
                    lease_expires_at = ?,
                    attempts = ?
                WHERE id = ? AND status = 'queued'
                """,
                (clean_owner, token, lease_until, new_attempts, msg_id),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return 409, {"detail": "message_not_queued"}
            updated = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            assert updated is not None
            self.db.append_run_event_locked(
                conn,
                run_id=str(updated["run_id"] or ""),
                kind="message.claimed",
                payload={
                    "message_id": msg_id,
                    "from_status": "queued",
                    "to_status": "delivering",
                    "owner": clean_owner,
                    "to_addr": str(updated["to_addr"] or ""),
                    "bead_id": str(updated["bead_id"] or ""),
                    "attempts": int(updated["attempts"] or 0),
                },
            )
            self.db.advance_revision_locked()
            return 200, dict(updated)

    def ack_message_delivery(
        self,
        msg_id: str,
        *,
        status: str = "delivered",
        claim_token: str = "",
        last_error: str | None = None,
        recipient_addr: str | None = None,
        local_machine: str = "local",
        max_attempts: int = 12,
        consume_attempt: bool = True,
        next_retry_at: str | None = None,
        to_addr: str | None = None,
        to_agent: str | None = None,
        project: str | None = None,
        bounced_to: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        return ack_message_delivery(
            self.db,
            msg_id,
            status=status,
            claim_token=claim_token,
            last_error=last_error,
            recipient_addr=recipient_addr,
            local_machine=local_machine,
            max_attempts=max_attempts,
            consume_attempt=consume_attempt,
            next_retry_at=next_retry_at,
            to_addr=to_addr,
            to_agent=to_agent,
            project=project,
            bounced_to=bounced_to,
        )

    def update_message(
        self,
        msg_id: str,
        fields: dict[str, Any],
        *,
        only_if_queued: bool = False,
        recipient_addr: str | None = None,
        local_machine: str = "local",
    ) -> dict[str, Any] | None:
        return update_message(
            self.db,
            msg_id,
            fields,
            only_if_queued=only_if_queued,
            recipient_addr=recipient_addr,
            local_machine=local_machine,
        )

    def delete_message(self, msg_id: str) -> bool:
        return delete_message(self.db, msg_id)

    def retarget_messages(
        self,
        from_terminals: Iterable[str] | str,
        to_terminal: str,
        to_machine: str = "",
        *,
        to_run_id: str = "",
        project: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        return retarget_messages(
            self.db,
            from_terminals,
            to_terminal,
            to_machine,
            to_run_id=to_run_id,
            project=project,
            now_iso=now_iso,
        )


def _retarget_messages_conn(
    db: HubDatabase,
    conn: sqlite3.Connection,
    from_terminals: Iterable[str] | str,
    to_terminal: str,
    to_machine: str = "",
    *,
    to_run_id: str = "",
    project: str | None = None,
    now_iso: str | None = None,
) -> tuple[dict[str, Any], bool]:
    eff_terminal, eff_machine = resolve_retarget_destination(
        to_terminal,
        to_machine,
        strict_identity=db.strict_identity,
    )
    if to_run_id is None:
        clean_to_run_id = ""
    elif isinstance(to_run_id, str):
        clean_to_run_id = to_run_id.strip()
    else:
        raise _BadRequest("to_run_id_must_be_string")
    if clean_to_run_id:
        to_run_row = conn.execute("SELECT id, status FROM runs WHERE id = ?", (clean_to_run_id,)).fetchone()
        if to_run_row is None:
            raise _BadRequest(f"to_run_id_not_found: {clean_to_run_id}")
        if str(to_run_row["status"] or "") not in ("starting", "running"):
            raise _BadRequest(f"to_run_id_not_active: {clean_to_run_id}")
        clean_to_run_id = str(to_run_row["id"])
    variants = sorted(expand_terminal_variants(from_terminals))
    if not variants:
        return {
            "retargeted": 0,
            "message_ids": [],
            "reclaimed": 0,
            "reclaimed_ids": [],
            "to_terminal": eff_terminal,
            "to_machine": eff_machine,
            "to_run_id": clean_to_run_id,
        }, False

    ref = _parse_iso(now_iso) if now_iso else _utc_now()
    reclaimed = reclaim_expired_leases_locked(db, conn, ref)

    slots = ", ".join("?" for _ in variants)
    clauses = [
        "status = 'queued'",
        "identity_state = 'canonical'",
        f"to_addr IN ({slots})",
    ]
    params: list[Any] = [*variants]
    clean_project = project.strip() if isinstance(project, str) else ""
    if clean_project:
        clauses.append("project = ?")
        params.append(clean_project)

    rows = conn.execute(
        f"SELECT id, run_id, bead_id, to_addr, kind, project FROM messages WHERE {' AND '.join(clauses)} ORDER BY created_at ASC, rowid ASC",  # nosec B608  # clauses built from hardcoded predicates and '?' slots
        params,
    ).fetchall()

    now_ts = _utc_iso()
    retargeted_ids: list[str] = []
    for row in rows:
        msg_id = str(row["id"])
        old_to = str(row["to_addr"] or "")
        old_run_id = str(row["run_id"] or "")
        if str(row["kind"] or "") == "dispatch":
            new_run_id = clean_to_run_id or resolve_replacement_run_id_conn(
                conn,
                old_run_id=old_run_id,
                eff_terminal=eff_terminal,
                eff_machine=eff_machine,
                row_project=str(row["project"] or ""),
            )
        else:
            new_run_id = old_run_id
        cur = conn.execute(
            """
            UPDATE messages
            SET to_addr = ?,
                run_id = ?,
                next_retry_at = NULL,
                bounced_to = '',
                delivery_owner = '',
                claim_token = '',
                lease_expires_at = NULL
            WHERE id = ? AND status = 'queued'
            """,
            (eff_terminal, new_run_id, msg_id),
        )
        if cur.rowcount > 0:
            retargeted_ids.append(msg_id)
            db.append_run_event_locked(
                conn,
                run_id=new_run_id or old_run_id,
                kind="message.retargeted",
                payload={
                    "message_id": msg_id,
                    "from_addr": old_to,
                    "to_addr": eff_terminal,
                    "to_machine": eff_machine,
                    "from_run_id": old_run_id,
                    "to_run_id": new_run_id,
                    "bead_id": str(row["bead_id"] or ""),
                },
                ts=now_ts,
            )

    changed = bool(retargeted_ids or reclaimed)
    return {
        "retargeted": len(retargeted_ids),
        "message_ids": retargeted_ids,
        "reclaimed": len(reclaimed),
        "reclaimed_ids": reclaimed,
        "to_terminal": eff_terminal,
        "to_machine": eff_machine,
        "to_run_id": clean_to_run_id,
    }, changed


def retarget_messages(
    db: HubDatabase,
    from_terminals: Iterable[str] | str,
    to_terminal: str,
    to_machine: str = "",
    *,
    to_run_id: str = "",
    project: str | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Retarget queued messages (and reclaim expired leases) matching from_terminals."""
    active_conn = db.active_tx_conn
    if active_conn is not None:
        result, _ = _retarget_messages_conn(
            db,
            active_conn,
            from_terminals,
            to_terminal,
            to_machine,
            to_run_id=to_run_id,
            project=project,
            now_iso=now_iso,
        )
        return result
    with db.tx(bump_revision=False) as conn:
        result, changed = _retarget_messages_conn(
            db,
            conn,
            from_terminals,
            to_terminal,
            to_machine,
            to_run_id=to_run_id,
            project=project,
            now_iso=now_iso,
        )
        if changed:
            db.advance_revision_locked()
        else:
            conn.execute("ROLLBACK")
        return result
