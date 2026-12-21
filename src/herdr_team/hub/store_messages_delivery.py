"""Message delivery acknowledgement, lease reclamation, updates, and deletion helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from herdr_team.core.errors import _BadRequest, _Conflict, _parse_int
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityUnresolvedError,
    InvalidIdentityError,
    is_canonical_terminal,
    parse_canonical_terminal,
    validate_durable_machine,
    validate_message_identity,
    validate_question_identity,
)
from herdr_team.terminals import TerminalIndex

_MESSAGE_STATUSES = frozenset({"queued", "delivering", "delivered", "failed"})


def expand_terminal_variants(from_terminals: Iterable[str] | str) -> set[str]:
    """Expand terminal identifiers into canonical and raw matching variants."""
    raw_items = [from_terminals] if isinstance(from_terminals, str) else list(from_terminals or ())
    variants: set[str] = set()
    for raw in raw_items:
        clean = str(raw or "").strip()
        if not clean or clean == HUMAN_SENTINEL:
            continue
        variants.add(clean)
        if "/" in clean:
            _, bare = clean.split("/", 1)
            if bare and bare != HUMAN_SENTINEL:
                variants.add(bare)
        else:
            variants.add(f"local/{clean}")
    return variants


def cancel_dispatches_for_lease_conn(
    conn: sqlite3.Connection,
    *,
    bead_id: str,
    run_id: str = "",
    last_error: str,
) -> int:
    """Fail active dispatches for a released lease and clear all delivery lease fields."""
    if run_id:
        cur = conn.execute(
            """
            UPDATE messages
            SET status = 'failed',
                last_error = ?,
                delivery_owner = '',
                claim_token = '',
                lease_expires_at = NULL,
                next_retry_at = NULL
            WHERE bead_id = ? AND kind = 'dispatch' AND status IN ('queued', 'delivering')
              AND (run_id = ? OR run_id = '')
            """,
            (last_error, bead_id, run_id),
        )
    else:
        cur = conn.execute(
            """
            UPDATE messages
            SET status = 'failed',
                last_error = ?,
                delivery_owner = '',
                claim_token = '',
                lease_expires_at = NULL,
                next_retry_at = NULL
            WHERE bead_id = ? AND kind = 'dispatch' AND status IN ('queued', 'delivering')
            """,
            (last_error, bead_id),
        )
    return cur.rowcount


def check_claim_fence_and_fifo_conn(
    conn: sqlite3.Connection,
    *,
    msg_id: str,
    row: sqlite3.Row,
    require_fifo: bool,
    target_aliases: Iterable[str] | None,
    expected_to_addrs: Iterable[str] | None,
) -> dict[str, Any] | None:
    """Return a 409 error payload when destination fence or strict FIFO rejects claiming."""
    row_to = str(row["to_addr"] or "").strip()
    raw_aliases = {str(a).strip() for a in (target_aliases or ()) if str(a).strip()}
    expected_set = (
        {str(a).strip() for a in expected_to_addrs if str(a).strip()} if expected_to_addrs is not None else None
    )
    fence = expected_set if expected_set is not None else (raw_aliases or None)
    if fence is not None and row_to not in fence:
        return {
            "detail": "target_retargeted",
            "to_addr": row_to,
            "expected_to_addrs": sorted(fence),
            "message": dict(row),
        }
    if not require_fifo:
        return None
    aliases = raw_aliases | (expected_set or set())
    if not aliases:
        aliases = {row_to}
    slots = ", ".join("?" for _ in aliases)
    alias_params = tuple(sorted(aliases))
    in_flight = conn.execute(
        f"SELECT id FROM messages WHERE status = 'delivering' AND to_addr IN ({slots}) LIMIT 1",  # nosec B608  # slots is '?' placeholders
        alias_params,
    ).fetchone()
    if in_flight is not None:
        return {
            "detail": "target_delivery_in_progress",
            "blocking_message_id": str(in_flight["id"]),
            "message": dict(row),
        }
    pos_row = conn.execute("SELECT rowid FROM messages WHERE id = ?", (msg_id,)).fetchone()
    assert pos_row is not None
    target_created = str(row["created_at"] or "")
    target_rowid = int(pos_row["rowid"])
    earlier = conn.execute(
        f"""
        SELECT id FROM messages
        WHERE status = 'queued'
          AND identity_state = 'canonical'
          AND to_addr IN ({slots})
          AND id != ?
          AND (created_at < ? OR (created_at = ? AND rowid < ?))
        ORDER BY created_at ASC, rowid ASC
        LIMIT 1
        """,  # nosec B608  # slots is '?' placeholders
        (*alias_params, msg_id, target_created, target_created, target_rowid),
    ).fetchone()
    if earlier is not None:
        return {
            "detail": "earlier_queued_message_exists",
            "blocking_message_id": str(earlier["id"]),
            "message": dict(row),
        }
    return None


def resolve_replacement_run_id_conn(
    conn: sqlite3.Connection,
    *,
    old_run_id: str,
    eff_terminal: str,
    eff_machine: str,
    row_project: str,
) -> str:
    """Relink a retargeted dispatch off a terminal source run when a unique replacement exists."""
    if not old_run_id:
        return ""
    src = conn.execute(
        "SELECT id, status, agent, project FROM runs WHERE id = ?",
        (old_run_id,),
    ).fetchone()
    if src is not None and str(src["status"] or "") in ("starting", "running"):
        return old_run_id
    term_variants = sorted(expand_terminal_variants(eff_terminal))
    if not term_variants:
        return old_run_id
    slots = ", ".join("?" for _ in term_variants)
    clauses = [
        "status IN ('starting', 'running')",
        "is_temp = 0",
        f"terminal IN ({slots})",
    ]
    params: list[Any] = [*term_variants]
    if eff_machine:
        clauses.append("(machine = '' OR machine = ?)")
        params.append(eff_machine)
    if src is not None:
        src_agent = str(src["agent"] or "").strip()
        if src_agent:
            clauses.append("agent = ?")
            params.append(src_agent)
        src_proj = str(row_project or src["project"] or "").strip()
    else:
        src_proj = str(row_project or "").strip()
    if src_proj:
        clauses.append("project = ?")
        params.append(src_proj)
    matches = conn.execute(
        f"SELECT id FROM runs WHERE {' AND '.join(clauses)}",  # nosec B608  # clauses built from hardcoded predicates and '?' slots
        params,
    ).fetchall()
    if len(matches) == 1:
        return str(matches[0]["id"])
    return old_run_id


def _validate_non_delivered_ack(
    cur_status: str,
    status: str,
    clean_token: str,
    stored_token: str,
) -> str | None:
    if cur_status == "delivered":
        return "message_already_delivered"
    if cur_status == "delivering":
        if stored_token and clean_token and stored_token != clean_token:
            return "claim_token_mismatch"
        if stored_token and not clean_token:
            return "claim_token_required"
        return None
    if cur_status == "failed":
        if status != "failed":
            return "message_already_failed"
        if clean_token and stored_token and stored_token != clean_token:
            return "claim_token_mismatch"
        return None
    if cur_status == "queued":
        if clean_token and stored_token and stored_token != clean_token:
            return "claim_token_mismatch"
        if not clean_token and cur_status != status:
            return "message_not_delivering"
    return None


def resolve_retarget_destination(
    to_terminal: str,
    to_machine: str = "",
    *,
    strict_identity: bool = False,
) -> tuple[str, str]:
    """Resolve and validate `(to_terminal, to_machine)` for message/question retargeting."""
    clean_term = to_terminal.strip() if isinstance(to_terminal, str) else ""
    if not clean_term:
        raise _BadRequest("to_terminal is required")
    if clean_term == HUMAN_SENTINEL:
        raise _BadRequest("to_terminal_cannot_be_human")
    if to_machine is None:
        clean_mach = ""
    elif isinstance(to_machine, str):
        clean_mach = to_machine.strip()
    else:
        raise _BadRequest("to_machine_must_be_string")

    if "/" in clean_term:
        eff_terminal = clean_term
        term_mach = clean_term.split("/", 1)[0].strip()
        eff_machine = clean_mach or term_mach
    elif clean_mach:
        eff_terminal = f"{clean_mach}/{clean_term}"
        eff_machine = clean_mach
    else:
        eff_terminal = clean_term
        eff_machine = ""

    if strict_identity:
        validate_message_identity(HUMAN_SENTINEL, eff_terminal)
        validate_question_identity(eff_terminal, eff_terminal)
        if clean_mach:
            validate_durable_machine(clean_mach, field_name="to_machine")
            parsed_mach, _ = parse_canonical_terminal(eff_terminal)
            if parsed_mach != clean_mach:
                raise InvalidIdentityError(f"to_terminal '{eff_terminal}' does not match to_machine '{clean_mach}'")
        eff_machine = parse_canonical_terminal(eff_terminal)[0]
    return eff_terminal, eff_machine


def bind_dispatch_run_bead_locked(
    conn: sqlite3.Connection,
    existing: sqlite3.Row,
    *,
    recipient_addr: str | None = None,
    local_machine: str = "local",
) -> None:
    if (
        existing["status"] != "delivered"
        and existing["kind"] == "dispatch"
        and existing["run_id"]
        and existing["bead_id"].strip()
    ):
        run = conn.execute("SELECT terminal, machine FROM runs WHERE id = ?", (existing["run_id"],)).fetchone()
        recipient = existing["to_addr"] if recipient_addr is None else recipient_addr
        terminal = str(run["terminal"] or "").strip() if run else ""
        if terminal and "/" not in terminal:
            # Run rows can store a bare ID even on a different machine.
            terminal = f"{run['machine'] or 'local'}/{terminal}"
        index = TerminalIndex.from_snapshot({"local_machine": local_machine})
        if index.same_terminal(terminal, recipient):
            bead = existing["bead_id"].strip()
            conn.execute(
                """
                UPDATE runs
                SET bead_id = ?, idle_since = NULL, notified_idle_turn = -1,
                    notified_blocked_turn = -1, notified_error_turn = -1,
                    crash_notified = 0, working_since = NULL, working_notified = 0,
                    last_screen_sig = '', screen_sig_streak = 0, loop_notified = 0,
                    stall_reason = '', stall_detail = '', stall_since = NULL,
                    turn_progressed_at = NULL, stall_notified = 0,
                    stall_auto_interrupted = 0, stall_dismissed = 0,
                    updated_at = ?
                WHERE id = ? AND status IN ('starting', 'running') AND is_temp = 0 AND TRIM(bead_id) = ''
                AND NOT EXISTS (
                    SELECT 1 FROM runs WHERE bead_id = ? AND status IN ('starting', 'running')
                )
                """,
                (bead, _utc_iso(), existing["run_id"], bead),
            )


def reclaim_expired_leases_locked(
    db: HubDatabase,
    conn: sqlite3.Connection,
    now_dt: datetime | None = None,
) -> list[str]:
    ref = now_dt or _utc_now()
    rows = conn.execute(
        "SELECT id, run_id, bead_id, to_addr, lease_expires_at, last_error FROM messages WHERE status = 'delivering'"
    ).fetchall()
    reclaimed: list[str] = []
    now_ts = _utc_iso()
    for row in rows:
        raw_exp = row["lease_expires_at"]
        if not raw_exp:
            continue
        try:
            exp_dt = _parse_iso(str(raw_exp))
        except ValueError:
            continue
        if exp_dt <= ref:
            next_err = row["last_error"] or "delivery lease expired"
            cur = conn.execute(
                """
                UPDATE messages
                SET status = 'queued',
                    delivery_owner = '',
                    lease_expires_at = NULL,
                    next_retry_at = NULL,
                    last_error = ?
                WHERE id = ? AND status = 'delivering'
                """,
                (next_err, row["id"]),
            )
            if cur.rowcount > 0:
                reclaimed.append(str(row["id"]))
                db.append_run_event_locked(
                    conn,
                    run_id=str(row["run_id"] or ""),
                    kind="message.reclaimed",
                    payload={
                        "message_id": str(row["id"]),
                        "from_status": "delivering",
                        "to_status": "queued",
                        "to_addr": str(row["to_addr"] or ""),
                        "bead_id": str(row["bead_id"] or ""),
                        "last_error": str(next_err)[:240],
                    },
                    ts=now_ts,
                )
    return reclaimed


def ack_message_delivery(
    db: HubDatabase,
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
    if status not in ("delivered", "queued", "failed"):
        raise _BadRequest(f"invalid_ack_status: {status}")
    clean_to_addr: str | None = None
    if to_addr is not None:
        if not isinstance(to_addr, str) or not to_addr.strip():
            raise _BadRequest("to_addr_must_be_nonempty")
        clean_to_addr = to_addr.strip()
        if db.strict_identity:
            validate_message_identity(HUMAN_SENTINEL, clean_to_addr)
    eff_next_retry_arg: str | None = None
    if next_retry_at is not None:
        if not isinstance(next_retry_at, str) or not next_retry_at.strip():
            raise _BadRequest("invalid_next_retry_at")
        try:
            eff_next_retry_arg = _utc_iso(_parse_iso(next_retry_at.strip()))
        except ValueError as exc:
            raise _BadRequest("invalid_next_retry_at") from exc
    if (
        db.strict_identity
        and recipient_addr is not None
        and recipient_addr != ""
        and not is_canonical_terminal(recipient_addr)
    ):
        raise _BadRequest(f"invalid_identity: delivered_to '{recipient_addr}' must be canonical")
    clean_token = (claim_token or "").strip()
    with db.tx(bump_revision=False) as conn:
        existing = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if existing is None:
            conn.execute("ROLLBACK")
            return 404, {"detail": "message_not_found"}
        if row_identity_state(existing) == "unresolved" and status == "delivered":
            conn.execute("ROLLBACK")
            raise IdentityUnresolvedError(
                f"Message '{msg_id}' has unresolved identity and cannot be delivered before repair"
            )
        cur_status = str(existing["status"])
        stored_token = str(existing["claim_token"] or "")

        if status == "delivered":
            if cur_status == "delivered":
                conn.execute("ROLLBACK")
                return 200, dict(existing)
            if cur_status == "delivering":
                if stored_token and clean_token and stored_token != clean_token:
                    conn.execute("ROLLBACK")
                    return 409, {"detail": "claim_token_mismatch", "message": dict(existing)}
                if stored_token and not clean_token:
                    conn.execute("ROLLBACK")
                    return 409, {"detail": "claim_token_required", "message": dict(existing)}
            elif cur_status == "queued":
                if not (stored_token and clean_token and stored_token == clean_token):
                    conn.execute("ROLLBACK")
                    return 409, {"detail": "message_not_delivering", "message": dict(existing)}
            elif cur_status == "failed":
                conn.execute("ROLLBACK")
                return 409, {"detail": "message_already_failed", "message": dict(existing)}
            else:
                conn.execute("ROLLBACK")
                return 409, {"detail": "message_not_delivering", "message": dict(existing)}

            now = _utc_iso()
            delivered_at = existing["delivered_at"] or now
            set_parts = [
                "status = 'delivered'",
                "delivered_at = ?",
                "last_error = ''",
                "delivery_owner = ''",
                "claim_token = ''",
                "lease_expires_at = NULL",
                "next_retry_at = NULL",
                "bounced_to = ''",
            ]
            set_params: list[Any] = [delivered_at]
            if clean_to_addr is not None:
                set_parts.append("to_addr = ?")
                set_params.append(clean_to_addr)
            if to_agent is not None:
                set_parts.append("to_agent = ?")
                set_params.append(str(to_agent))
            if project is not None:
                set_parts.append("project = ?")
                set_params.append(str(project))
            set_params.append(msg_id)
            conn.execute(f"UPDATE messages SET {', '.join(set_parts)} WHERE id = ?", set_params)  # nosec B608  # set_parts are hardcoded column assignments
            bind_dispatch_run_bead_locked(
                conn,
                existing,
                recipient_addr=recipient_addr if recipient_addr is not None else clean_to_addr,
                local_machine=local_machine,
            )
            updated = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            assert updated is not None
            db.append_run_event_locked(
                conn,
                run_id=str(updated["run_id"] or ""),
                kind="message.delivered",
                payload={
                    "message_id": msg_id,
                    "from_status": cur_status,
                    "to_status": "delivered",
                    "to_addr": str(updated["to_addr"] or ""),
                    "bead_id": str(updated["bead_id"] or ""),
                    "attempts": int(updated["attempts"] or 0),
                },
                ts=now,
            )
            db.advance_revision_locked()
            return 200, dict(updated)

        ack_err = _validate_non_delivered_ack(cur_status, status, clean_token, stored_token)
        if ack_err is not None:
            conn.execute("ROLLBACK")
            return 409, {"detail": ack_err, "message": dict(existing)}

        raw_attempts = int(existing["attempts"] or 0)
        if status == "failed":
            attempts_val = raw_attempts
            final_status = "failed"
            eff_next_retry = None
        elif not consume_attempt:
            attempts_val = max(0, raw_attempts - 1) if cur_status == "delivering" else raw_attempts
            final_status = "queued"
            eff_next_retry = None
        else:
            attempts_val = raw_attempts
            final_status = "failed" if (max_attempts > 0 and attempts_val >= max_attempts) else "queued"
            eff_next_retry = None if final_status == "failed" else eff_next_retry_arg

        eff_err = str(existing["last_error"] or "") if last_error is None else str(last_error)
        set_parts = [
            "status = ?",
            "attempts = ?",
            "last_error = ?",
            "delivery_owner = ''",
            "claim_token = ''",
            "lease_expires_at = NULL",
            "next_retry_at = ?",
        ]
        set_params = [final_status, attempts_val, eff_err, eff_next_retry]
        if bounced_to is not None:
            set_parts.append("bounced_to = ?")
            set_params.append(str(bounced_to))
        elif final_status == "queued":
            set_parts.append("bounced_to = ''")
        if clean_to_addr is not None:
            set_parts.append("to_addr = ?")
            set_params.append(clean_to_addr)
        if to_agent is not None:
            set_parts.append("to_agent = ?")
            set_params.append(str(to_agent))
        if project is not None:
            set_parts.append("project = ?")
            set_params.append(str(project))
        set_params.append(msg_id)
        conn.execute(f"UPDATE messages SET {', '.join(set_parts)} WHERE id = ?", set_params)  # nosec B608  # set_parts are hardcoded column assignments
        updated = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        assert updated is not None
        ack_event_kind = "message.failed" if final_status == "failed" else "message.requeued"
        db.append_run_event_locked(
            conn,
            run_id=str(updated["run_id"] or ""),
            kind=ack_event_kind,
            payload={
                "message_id": msg_id,
                "from_status": cur_status,
                "to_status": final_status,
                "to_addr": str(updated["to_addr"] or ""),
                "bead_id": str(updated["bead_id"] or ""),
                "attempts": int(updated["attempts"] or 0),
                "last_error": eff_err[:240],
            },
        )
        db.advance_revision_locked()
        return 200, dict(updated)


def update_message(
    db: HubDatabase,
    msg_id: str,
    fields: dict[str, Any],
    *,
    only_if_queued: bool = False,
    recipient_addr: str | None = None,
    local_machine: str = "local",
) -> dict[str, Any] | None:
    allowed = {
        "status",
        "delivered_at",
        "attempts",
        "last_error",
        "from_agent",
        "to_agent",
        "project",
        "next_retry_at",
        "bounced_to",
    }
    if only_if_queued:
        allowed = allowed | {"body"}
    updates: dict[str, Any] = {}
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "status":
            if v not in _MESSAGE_STATUSES:
                raise _BadRequest(f"invalid_message_status: {v}")
            if v == "delivering":
                raise _BadRequest("cannot_set_delivering_without_claim")
            updates[k] = v
        elif k == "attempts":
            updates[k] = _parse_int(v, "attempts", minimum=0)
        elif k == "delivered_at":
            if v is not None and not isinstance(v, str):
                raise _BadRequest("delivered_at_must_be_string_or_null")
            updates[k] = v
        elif k == "next_retry_at":
            if v is None:
                updates[k] = None
            elif not isinstance(v, str) or not v.strip():
                raise _BadRequest("invalid_next_retry_at")
            else:
                try:
                    updates[k] = _utc_iso(_parse_iso(v.strip()))
                except ValueError as exc:
                    raise _BadRequest("invalid_next_retry_at") from exc
        else:
            updates[k] = "" if v is None else str(v)

    if (
        db.strict_identity
        and recipient_addr is not None
        and recipient_addr != ""
        and not is_canonical_terminal(recipient_addr)
    ):
        raise _BadRequest(f"invalid_identity: delivered_to '{recipient_addr}' must be canonical")
    claim_token = str(fields.get("claim_token") or "").strip()
    with db.tx(bump_revision=bool(updates)) as conn:
        reclaim_expired_leases_locked(db, conn)
        existing = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if existing is None or (only_if_queued and existing["status"] != "queued"):
            conn.execute("ROLLBACK")
            return None
        if row_identity_state(existing) == "unresolved" and updates.get("status") == "delivered":
            conn.execute("ROLLBACK")
            raise IdentityUnresolvedError(
                f"Message '{msg_id}' has unresolved identity and cannot be delivered before repair"
            )
        if existing["status"] == "delivering":
            stored_token = str(existing["claim_token"] or "")
            if not (stored_token and claim_token == stored_token):
                raise _Conflict("message_is_delivering")
        if updates.get("status") == "delivered" and "delivered_at" not in updates and existing["delivered_at"] is None:
            updates["delivered_at"] = _utc_iso()
        if updates.get("status") in ("queued", "delivered", "failed"):
            updates.setdefault("delivery_owner", "")
            updates.setdefault("claim_token", "")
            updates.setdefault("lease_expires_at", None)
            updates.setdefault("next_retry_at", None)
            if updates.get("status") in ("queued", "delivered"):
                updates.setdefault("bounced_to", "")
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            params = list(updates.values()) + [msg_id]
            cond = " AND status = 'queued'" if only_if_queued else ""
            cur = conn.execute(f"UPDATE messages SET {assignments} WHERE id = ?{cond}", params)  # nosec B608  # assignments keys from allowlist and cond is constant
            if only_if_queued and cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
        if updates.get("status") == "delivered":
            bind_dispatch_run_bead_locked(
                conn,
                existing,
                recipient_addr=recipient_addr,
                local_machine=local_machine,
            )
        updated = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        assert updated is not None
        if "status" in updates and str(updates["status"]) != str(existing["status"]):
            next_st = str(updated["status"])
            ev_kind = "message.requeued" if next_st == "queued" else f"message.{next_st}"
            db.append_run_event_locked(
                conn,
                run_id=str(updated["run_id"] or ""),
                kind=ev_kind,
                payload={
                    "message_id": msg_id,
                    "from_status": str(existing["status"]),
                    "to_status": next_st,
                    "to_addr": str(updated["to_addr"] or ""),
                    "bead_id": str(updated["bead_id"] or ""),
                    "attempts": int(updated["attempts"] or 0),
                    "last_error": str(updated["last_error"] or "")[:240],
                },
            )
        return dict(updated)


def delete_message(db: HubDatabase, msg_id: str) -> bool:
    with db.tx(bump_revision=False) as conn:
        reclaimed = reclaim_expired_leases_locked(db, conn)
        existing = conn.execute(
            "SELECT status, run_id, from_addr, to_addr, bead_id FROM messages WHERE id = ?",
            (msg_id,),
        ).fetchone()
        if existing is None:
            if reclaimed:
                db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return False
        if existing["status"] == "delivering":
            raise _Conflict("message_is_delivering")
        cur = conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        if cur.rowcount > 0:
            db.append_run_event_locked(
                conn,
                run_id=str(existing["run_id"] or ""),
                kind="message.deleted",
                payload={
                    "message_id": msg_id,
                    "from_status": str(existing["status"] or ""),
                    "from_addr": str(existing["from_addr"] or ""),
                    "to_addr": str(existing["to_addr"] or ""),
                    "bead_id": str(existing["bead_id"] or ""),
                },
            )
        if cur.rowcount > 0 or reclaimed:
            db.advance_revision_locked()
    return cur.rowcount > 0


def list_exit_candidates_conn(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    bare_term: str,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Return recent note/request messages that may represent an `/exit` command targeting a run."""
    eff_limit = max(1, min(1000, int(limit)))
    rows = conn.execute(
        "SELECT id, run_id, from_addr, to_addr, kind, status, last_error, body, created_at, identity_state "
        "FROM messages "
        "WHERE kind IN ('note', 'request') "
        "AND ((? != '' AND run_id = ?) OR (? != '' AND substr(to_addr, instr(to_addr, '/') + 1) = ?)) "
        "ORDER BY created_at DESC, rowid DESC "
        "LIMIT ?",
        (run_id, run_id, bare_term, bare_term, eff_limit),
    ).fetchall()
    return [dict(r) for r in rows]


def find_silence_evidence_conn(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    bare_ids: list[str],
    req_limit: int = 100,
    reply_limit: int = 100,
    q_limit: int = 50,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch pending recipients, delivered requests, outbound replies, and questions atomically."""
    if not bare_ids:
        return [], [], [], []
    slots = ", ".join("?" for _ in bare_ids)
    pending_rows = conn.execute(
        f"SELECT DISTINCT to_addr FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE status IN ('queued', 'delivering') AND identity_state != 'unresolved' "
        f"AND substr(to_addr, instr(to_addr, '/') + 1) IN ({slots})",
        bare_ids,
    ).fetchall()
    req_rows = conn.execute(
        f"SELECT id, from_addr, to_addr, body, delivered_at, created_at FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE status = 'delivered' AND kind = 'request' "
        f"AND delivered_at IS NOT NULL AND delivered_at != '' "
        f"AND identity_state != 'unresolved' "
        f"AND substr(to_addr, instr(to_addr, '/') + 1) IN ({slots}) "
        f"ORDER BY delivered_at DESC, created_at DESC, rowid DESC LIMIT ?",
        [*bare_ids, max(1, int(req_limit))],
    ).fetchall()
    reply_rows = conn.execute(
        f"SELECT from_addr, kind, body, created_at FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE identity_state != 'unresolved' "
        f"AND substr(from_addr, instr(from_addr, '/') + 1) IN ({slots}) "
        f"ORDER BY created_at DESC, rowid DESC LIMIT ?",
        [*bare_ids, max(1, int(reply_limit))],
    ).fetchall()
    q_rows = conn.execute(
        f"SELECT terminal, run_id, created_at FROM questions "  # nosec B608  # slots is '?' placeholders
        f"WHERE identity_state != 'unresolved' "
        f"AND (run_id = ? OR substr(terminal, instr(terminal, '/') + 1) IN ({slots})) "
        f"ORDER BY created_at DESC, rowid DESC LIMIT ?",
        [run_id, *bare_ids, max(1, int(q_limit))],
    ).fetchall()
    return (
        [str(r["to_addr"] or "") for r in pending_rows],
        [dict(r) for r in req_rows],
        [dict(r) for r in reply_rows],
        [dict(r) for r in q_rows],
    )
