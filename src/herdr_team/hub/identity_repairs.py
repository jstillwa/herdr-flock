"""Legacy identity quarantine, audit storage, and transactional repair engine."""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from herdr_team.core.errors import _BadRequest, _Conflict
from herdr_team.core.time import _utc_iso
from herdr_team.hub._identity_repair_proposals import (
    _bare_terminal_suffix,
    _normalize_mapping_entry,
    build_auto_repair_proposals,
)
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    is_canonical_machine,
    is_canonical_terminal,
    parse_canonical_terminal,
)

# Static SQL per (entity_type, field) so user input is never interpolated into identifiers.
_SELECT_ROW_SQL: dict[str, str] = {
    "runs": "SELECT * FROM runs WHERE id = ?",
    "messages": "SELECT * FROM messages WHERE id = ?",
    "questions": "SELECT * FROM questions WHERE id = ?",
    "automations": "SELECT * FROM automations WHERE id = ?",
    "webhooks": "SELECT * FROM webhooks WHERE id = ?",
    "automation_runs": "SELECT * FROM automation_runs WHERE id = ?",
    "webhook_events": "SELECT * FROM webhook_events WHERE id = ?",
}

_UPDATE_FIELD_SQL: dict[tuple[str, str], tuple[str, bool]] = {
    ("runs", "machine"): ("UPDATE runs SET machine = ?, updated_at = ? WHERE id = ?", True),
    ("runs", "terminal"): ("UPDATE runs SET terminal = ?, updated_at = ? WHERE id = ?", True),
    ("runs", "lead_addr"): ("UPDATE runs SET lead_addr = ?, updated_at = ? WHERE id = ?", True),
    ("messages", "from_addr"): ("UPDATE messages SET from_addr = ? WHERE id = ?", False),
    ("messages", "to_addr"): ("UPDATE messages SET to_addr = ? WHERE id = ?", False),
    ("questions", "terminal"): ("UPDATE questions SET terminal = ? WHERE id = ?", False),
    ("questions", "lead_addr"): ("UPDATE questions SET lead_addr = ? WHERE id = ?", False),
    ("automations", "machine"): ("UPDATE automations SET machine = ?, updated_at = ? WHERE id = ?", True),
    ("webhooks", "machine"): ("UPDATE webhooks SET machine = ?, updated_at = ? WHERE id = ?", True),
    ("automation_runs", "terminal"): ("UPDATE automation_runs SET terminal = ? WHERE id = ?", False),
    ("webhook_events", "terminal"): ("UPDATE webhook_events SET terminal = ? WHERE id = ?", False),
}

_UPDATE_IDENTITY_STATE_SQL: dict[str, str] = {
    "runs": "UPDATE runs SET identity_state = ? WHERE id = ?",
    "messages": "UPDATE messages SET identity_state = ? WHERE id = ?",
    "questions": "UPDATE questions SET identity_state = ? WHERE id = ?",
    "automations": "UPDATE automations SET identity_state = ? WHERE id = ?",
    "webhooks": "UPDATE webhooks SET identity_state = ? WHERE id = ?",
    "automation_runs": "UPDATE automation_runs SET identity_state = ? WHERE id = ?",
    "webhook_events": "UPDATE webhook_events SET identity_state = ? WHERE id = ?",
}

_ENTITY_FIELDS: dict[str, tuple[str, ...]] = {
    "runs": ("machine", "terminal", "lead_addr"),
    "messages": ("from_addr", "to_addr"),
    "questions": ("terminal", "lead_addr"),
    "automations": ("machine",),
    "webhooks": ("machine",),
    "automation_runs": ("terminal",),
    "webhook_events": ("terminal",),
}


def _check_field_validity(
    entity_type: str,
    field: str,
    value: str,
    *,
    run_machine: str = "",
) -> tuple[bool, str]:
    """Return (is_valid, reason_if_invalid) for a stored field value."""
    if entity_type == "runs":
        if field == "machine":
            if is_canonical_machine(value):
                return True, ""
            return False, "missing_machine" if not value else "noncanonical_machine"
        if field == "terminal":
            if value == "":
                return True, ""
            if not is_canonical_terminal(value):
                return False, "noncanonical_terminal"
            if run_machine and is_canonical_machine(run_machine):
                t_mach, _ = parse_canonical_terminal(value)
                if t_mach != run_machine:
                    return False, "inconsistent_machine_prefix"
            return True, ""
        if field == "lead_addr":
            if value == "" or value == HUMAN_SENTINEL or is_canonical_terminal(value):
                return True, ""
            return False, "noncanonical_lead_addr"

    elif entity_type == "messages":
        if field == "from_addr":
            if value == HUMAN_SENTINEL or value in SERVICE_SENDERS or is_canonical_terminal(value):
                return True, ""
            return False, "missing_sender" if not value else "noncanonical_sender"
        if field == "to_addr":
            if value == HUMAN_SENTINEL or is_canonical_terminal(value):
                return True, ""
            return False, "missing_recipient" if not value else "noncanonical_recipient"

    elif entity_type == "questions":
        if field == "terminal":
            if value == "" or is_canonical_terminal(value):
                return True, ""
            return False, "noncanonical_terminal"
        if field == "lead_addr":
            if value == "" or value == HUMAN_SENTINEL or is_canonical_terminal(value):
                return True, ""
            return False, "noncanonical_lead_addr"

    elif entity_type in ("automations", "webhooks"):
        if field == "machine":
            if value == "" or is_canonical_machine(value):
                return True, ""
            return False, "noncanonical_machine"

    elif entity_type in ("automation_runs", "webhook_events"):
        if field == "terminal":
            if value == "" or is_canonical_terminal(value):
                return True, ""
            return False, "noncanonical_terminal"

    return False, "unknown_entity_or_field"


def _validate_repair_replacement(
    entity_type: str,
    field: str,
    replacement: str,
    *,
    run_machine: str = "",
) -> tuple[bool, str]:
    """Validate a proposed replacement value (must be an explicit canonical or allowed sentinel)."""
    if (entity_type, field) not in _UPDATE_FIELD_SQL:
        return False, f"unknown entity/field {entity_type}.{field}"
    if not isinstance(replacement, str):
        return False, "replacement must be a string"

    if entity_type in ("runs", "automations", "webhooks") and field == "machine":
        if not is_canonical_machine(replacement):
            return False, f"{entity_type}.machine replacement must be canonical 'core:<id>'"
        return True, ""

    if entity_type == "runs" and field == "terminal":
        if not is_canonical_terminal(replacement):
            return False, "runs.terminal replacement must be canonical 'core:<id>/<terminal-id>'"
        if not is_canonical_machine(run_machine):
            return False, "runs.machine must be canonical before or alongside repairing runs.terminal"
        t_mach, _ = parse_canonical_terminal(replacement)
        if t_mach != run_machine:
            return False, f"runs.terminal '{replacement}' does not match runs.machine '{run_machine}'"
        return True, ""

    if field == "lead_addr":
        if replacement != HUMAN_SENTINEL and not is_canonical_terminal(replacement):
            return False, f"{entity_type}.lead_addr replacement must be 'human' or canonical terminal"
        return True, ""

    if entity_type == "messages" and field == "from_addr":
        if (
            replacement != HUMAN_SENTINEL
            and replacement not in SERVICE_SENDERS
            and not is_canonical_terminal(replacement)
        ):
            return False, "messages.from_addr replacement must be sentinel or canonical terminal"
        return True, ""

    if entity_type == "messages" and field == "to_addr":
        if replacement != HUMAN_SENTINEL and not is_canonical_terminal(replacement):
            return False, "messages.to_addr replacement must be 'human' or canonical terminal"
        return True, ""

    if field == "terminal":
        if not is_canonical_terminal(replacement):
            return False, f"{entity_type}.terminal replacement must be canonical 'core:<id>/<terminal-id>'"
        return True, ""

    return False, "unsupported_repair_field"


def rebuild_queue_targets(conn: sqlite3.Connection) -> None:
    """Atomically rebuild queue_targets excluding unresolved or empty recipients."""
    conn.execute("DELETE FROM queue_targets")
    conn.execute(
        """
        INSERT INTO queue_targets (to_addr, queued_count)
        SELECT to_addr, COUNT(*) FROM messages
        WHERE status = 'queued' AND identity_state = 'canonical' AND to_addr != ''
        GROUP BY to_addr
        """
    )


def install_queue_target_triggers(conn: sqlite3.Connection) -> None:
    """Install v8 queue_targets index and triggers covering status, to_addr, and identity_state."""
    for name in (
        "queue_insert",
        "queue_delete",
        "queue_enqueue",
        "queue_dequeue",
        "queue_update_remove",
        "queue_update_add",
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    conn.execute("DROP INDEX IF EXISTS idx_queue_target_fifo")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_queue_target_fifo
        ON messages(to_addr, created_at)
        WHERE status = 'queued' AND identity_state = 'canonical'
        """
    )

    add_sql = """
        INSERT INTO queue_targets VALUES (NEW.to_addr, 1)
        ON CONFLICT(to_addr) DO UPDATE SET queued_count = queued_count + 1;
    """
    remove_sql = """
        UPDATE queue_targets SET queued_count = queued_count - 1 WHERE to_addr = OLD.to_addr;
        DELETE FROM queue_targets WHERE to_addr = OLD.to_addr AND queued_count <= 0;
    """
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS queue_insert AFTER INSERT ON messages
        WHEN NEW.status = 'queued' AND NEW.identity_state = 'canonical' AND NEW.to_addr != ''
        BEGIN {add_sql} END
        """
    )
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS queue_delete AFTER DELETE ON messages
        WHEN OLD.status = 'queued' AND OLD.identity_state = 'canonical' AND OLD.to_addr != ''
        BEGIN {remove_sql} END
        """
    )
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS queue_update_remove
        AFTER UPDATE OF status, to_addr, identity_state ON messages
        WHEN OLD.status = 'queued' AND OLD.identity_state = 'canonical' AND OLD.to_addr != ''
         AND (NEW.status != 'queued' OR NEW.identity_state != 'canonical' OR NEW.to_addr != OLD.to_addr)
        BEGIN {remove_sql} END
        """
    )
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS queue_update_add
        AFTER UPDATE OF status, to_addr, identity_state ON messages
        WHEN NEW.status = 'queued' AND NEW.identity_state = 'canonical' AND NEW.to_addr != ''
         AND (OLD.status != 'queued' OR OLD.identity_state != 'canonical' OR NEW.to_addr != OLD.to_addr)
        BEGIN {add_sql} END
        """
    )


def quarantine_legacy_identities(conn: sqlite3.Connection) -> None:
    """Copy noncanonical legacy routing fields to identity_repairs, clear unsafe values, and mark unresolved."""
    now = _utc_iso()
    for entity_type, select_sql in (
        ("runs", "SELECT id, machine, terminal, lead_addr FROM runs"),
        ("messages", "SELECT id, from_addr, to_addr FROM messages"),
        ("questions", "SELECT id, terminal, lead_addr FROM questions"),
        ("automations", "SELECT id, machine FROM automations"),
        ("webhooks", "SELECT id, machine FROM webhooks"),
        ("automation_runs", "SELECT id, terminal FROM automation_runs"),
        ("webhook_events", "SELECT id, terminal FROM webhook_events"),
    ):
        rows = conn.execute(select_sql).fetchall()
        for row in rows:
            row_id = str(row["id"])
            row_machine = str(row["machine"]) if entity_type == "runs" else ""
            bad_fields: list[tuple[str, str, str]] = []
            for field in _ENTITY_FIELDS[entity_type]:
                val = str(row[field] or "")
                eff_machine = row_machine if entity_type == "runs" else ""
                ok, reason = _check_field_validity(
                    entity_type,
                    field,
                    val,
                    run_machine=eff_machine,
                )
                if not ok:
                    bad_fields.append((field, val, reason))
                    if entity_type == "runs" and field == "machine":
                        row_machine = ""
            if not bad_fields:
                continue
            for field, old_val, reason in bad_fields:
                conn.execute(
                    """
                    INSERT INTO identity_repairs (
                        id, entity_type, row_id, field, old_value, reason,
                        proposed_value, replacement_value, evidence, status,
                        repaired_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', '', '', 'unresolved', NULL, ?)
                    ON CONFLICT(entity_type, row_id, field) DO NOTHING
                    """,
                    (secrets.token_hex(6), entity_type, row_id, field, old_val, reason, now),
                )
                upd_sql, has_updated_at = _UPDATE_FIELD_SQL[(entity_type, field)]
                if has_updated_at:
                    conn.execute(upd_sql, ("", now, row_id))
                else:
                    conn.execute(upd_sql, ("", row_id))
            conn.execute(_UPDATE_IDENTITY_STATE_SQL[entity_type], ("unresolved", row_id))


def fetch_repairs_for_rows(
    conn: sqlite3.Connection,
    entity_type: str,
    row_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Load repair audit entries grouped by row_id for a set of entity rows."""
    if not row_ids:
        return {}
    placeholders = ", ".join("?" for _ in row_ids)
    rows = conn.execute(
        f"""
        SELECT id, entity_type, row_id, field, old_value, reason,
               proposed_value, replacement_value, evidence, status,
               repaired_at, created_at
        FROM identity_repairs
        WHERE entity_type = ? AND row_id IN ({placeholders})
        ORDER BY created_at ASC, field ASC
        """,
        [entity_type, *row_ids],
    ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        d = dict(r)
        grouped.setdefault(str(d["row_id"]), []).append(d)
    return grouped


def attach_repair_metadata(
    conn: sqlite3.Connection,
    entity_type: str,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach `repair_reasons` and `identity_repairs` on unresolved rows."""
    unresolved_ids = [
        str(item["id"]) for item in items if item.get("identity_state") == "unresolved" and item.get("id")
    ]
    if not unresolved_ids:
        return items
    by_row = fetch_repairs_for_rows(conn, entity_type, unresolved_ids)
    for item in items:
        if item.get("identity_state") == "unresolved":
            repairs = by_row.get(str(item.get("id") or ""), [])
            item["identity_repairs"] = repairs
            item["repair_reasons"] = [f"{r['field']}:{r['reason']}" for r in repairs if r.get("status") == "unresolved"]
    return items


def evaluate_repair_plan(
    conn: sqlite3.Connection,
    mappings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate a repair batch read-only without mutating the database."""
    normalized = [_normalize_mapping_entry(m, idx) for idx, m in enumerate(mappings)]
    projected_run_machines: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    counts = {
        "would_apply": 0,
        "already_applied": 0,
        "conflict": 0,
        "invalid": 0,
        "not_found": 0,
    }

    for entry in normalized:
        entity_type = entry["entity_type"]
        row_id = entry["row_id"]
        field = entry["field"]
        expected_old = entry["expected_old_value"]
        replacement = entry["replacement"]

        if entity_type not in _SELECT_ROW_SQL or (entity_type, field) not in _UPDATE_FIELD_SQL:
            counts["invalid"] += 1
            results.append(
                {
                    **entry,
                    "status": "invalid",
                    "reason": f"unknown entity/field '{entity_type}.{field}'",
                }
            )
            continue

        row = conn.execute(_SELECT_ROW_SQL[entity_type], (row_id,)).fetchone()
        if row is None:
            counts["not_found"] += 1
            results.append(
                {
                    **entry,
                    "status": "not_found",
                    "reason": f"{entity_type} row '{row_id}' not found",
                }
            )
            continue

        current_val = str(row[field] or "")
        audit = conn.execute(
            """
            SELECT * FROM identity_repairs
            WHERE entity_type = ? AND row_id = ? AND field = ?
            """,
            (entity_type, row_id, field),
        ).fetchone()

        eff_run_machine = ""
        if entity_type == "runs":
            eff_run_machine = projected_run_machines.get(row_id, str(row["machine"] or ""))

        if (
            audit is not None
            and audit["status"] == "repaired"
            and str(audit["old_value"]) == expected_old
            and str(audit["replacement_value"]) == replacement
            and current_val == replacement
        ):
            counts["already_applied"] += 1
            if entity_type == "runs" and field == "machine":
                projected_run_machines[row_id] = replacement
            results.append(
                {
                    **entry,
                    "current_value": current_val,
                    "status": "already_applied",
                    "reason": "already repaired to target value",
                }
            )
            continue

        if audit is not None:
            if audit["status"] == "unresolved":
                actual_old = str(audit["old_value"])
            else:
                # Already repaired to a different value -> conflict.
                counts["conflict"] += 1
                results.append(
                    {
                        **entry,
                        "current_value": current_val,
                        "recorded_old_value": str(audit["old_value"]),
                        "status": "conflict",
                        "reason": (
                            f"row already repaired to '{current_val}'; "
                            f"expected_old_value='{expected_old}', replacement='{replacement}'"
                        ),
                    }
                )
                continue
        else:
            actual_old = current_val

        if actual_old != expected_old:
            counts["conflict"] += 1
            results.append(
                {
                    **entry,
                    "current_value": current_val,
                    "recorded_old_value": actual_old,
                    "status": "conflict",
                    "reason": f"expected_old_value '{expected_old}' != recorded value '{actual_old}'",
                }
            )
            continue

        ok_rep, rep_reason = _validate_repair_replacement(
            entity_type,
            field,
            replacement,
            run_machine=eff_run_machine,
        )
        if not ok_rep:
            counts["invalid"] += 1
            results.append(
                {
                    **entry,
                    "current_value": current_val,
                    "status": "invalid",
                    "reason": rep_reason,
                }
            )
            continue

        if entity_type == "runs" and field == "machine":
            projected_run_machines[row_id] = replacement

        counts["would_apply"] += 1
        results.append(
            {
                **entry,
                "current_value": current_val,
                "status": "would_apply",
                "reason": "",
            }
        )

    return {
        "dry_run": True,
        "changes": results,
        **counts,
    }


def apply_repair_plan(
    conn: sqlite3.Connection,
    mappings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Apply validated repair mappings inside an active transaction."""
    plan = evaluate_repair_plan(conn, mappings)
    if plan["conflict"] > 0 or plan["not_found"] > 0:
        conflict_msgs = [c["reason"] for c in plan["changes"] if c["status"] in ("conflict", "not_found")]
        raise _Conflict(f"repair_conflict: {'; '.join(conflict_msgs)}")
    if plan["invalid"] > 0:
        invalid_msgs = [c["reason"] for c in plan["changes"] if c["status"] == "invalid"]
        raise _BadRequest(f"invalid_identity: {'; '.join(invalid_msgs)}")

    now = _utc_iso()
    touched_rows: set[tuple[str, str]] = set()
    applied_changes: list[dict[str, Any]] = []
    skipped_changes: list[dict[str, Any]] = []

    for item in plan["changes"]:
        if item["status"] == "already_applied":
            skipped_changes.append(item)
            continue

        entity_type = item["entity_type"]
        row_id = item["row_id"]
        field = item["field"]
        expected_old = item["expected_old_value"]
        replacement = item["replacement"]
        evidence = item["evidence"]

        upd_sql, has_updated_at = _UPDATE_FIELD_SQL[(entity_type, field)]
        if has_updated_at:
            conn.execute(upd_sql, (replacement, now, row_id))
        else:
            conn.execute(upd_sql, (replacement, row_id))

        existing_audit = conn.execute(
            "SELECT id FROM identity_repairs WHERE entity_type = ? AND row_id = ? AND field = ?",
            (entity_type, row_id, field),
        ).fetchone()
        if existing_audit is not None:
            conn.execute(
                """
                UPDATE identity_repairs
                SET proposed_value = ?,
                    replacement_value = ?,
                    evidence = ?,
                    status = 'repaired',
                    repaired_at = ?
                WHERE id = ?
                """,
                (replacement, replacement, evidence, now, existing_audit["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO identity_repairs (
                    id, entity_type, row_id, field, old_value, reason,
                    proposed_value, replacement_value, evidence, status,
                    repaired_at, created_at
                ) VALUES (?, ?, ?, ?, ?, 'operator_repair', ?, ?, ?, 'repaired', ?, ?)
                """,
                (
                    secrets.token_hex(6),
                    entity_type,
                    row_id,
                    field,
                    expected_old,
                    replacement,
                    replacement,
                    evidence,
                    now,
                    now,
                ),
            )
        touched_rows.add((entity_type, row_id))
        applied_changes.append({**item, "status": "applied", "repaired_at": now})

    resolved_rows: list[dict[str, str]] = []
    for entity_type, row_id in sorted(touched_rows):
        row = conn.execute(_SELECT_ROW_SQL[entity_type], (row_id,)).fetchone()
        assert row is not None
        unresolved_cnt_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM identity_repairs
            WHERE entity_type = ? AND row_id = ? AND status = 'unresolved'
            """,
            (entity_type, row_id),
        ).fetchone()
        has_unresolved_audit = int(unresolved_cnt_row["cnt"]) > 0 if unresolved_cnt_row else False

        eff_machine = str(row["machine"]) if entity_type == "runs" else ""
        all_fields_ok = all(
            _check_field_validity(
                entity_type,
                f,
                str(row[f] or ""),
                run_machine=eff_machine,
            )[0]
            for f in _ENTITY_FIELDS[entity_type]
        )
        new_state = "canonical" if (all_fields_ok and not has_unresolved_audit) else "unresolved"
        conn.execute(_UPDATE_IDENTITY_STATE_SQL[entity_type], (new_state, row_id))
        resolved_rows.append(
            {
                "entity_type": entity_type,
                "row_id": row_id,
                "identity_state": new_state,
            }
        )

    if applied_changes:
        rebuild_queue_targets(conn)

    return {
        "dry_run": False,
        "applied": len(applied_changes),
        "already_applied": len(skipped_changes),
        "changes": applied_changes + skipped_changes,
        "resolved_rows": resolved_rows,
    }


__all__ = [
    "_bare_terminal_suffix",
    "_check_field_validity",
    "_normalize_mapping_entry",
    "_validate_repair_replacement",
    "apply_repair_plan",
    "attach_repair_metadata",
    "build_auto_repair_proposals",
    "evaluate_repair_plan",
    "fetch_repairs_for_rows",
    "install_queue_target_triggers",
    "quarantine_legacy_identities",
    "rebuild_queue_targets",
]
