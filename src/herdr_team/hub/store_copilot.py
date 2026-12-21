"""Shepherd copilot triage, context rule, and memory upkeep proposals repository."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.delivery import DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_MESSAGE_LEASE_SEC
from herdr_team.hub.core_repo import CoreRepo
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.store_messages import MessagesRepo

VALID_COPILOT_KINDS = frozenset({"triage", "context_rule", "memory_upkeep", "repo_knowledge"})
VALID_COPILOT_STATUSES = frozenset({"pending", "approved", "rejected", "dismissed", "failed"})
VALID_TRIAGE_ACTIONS = frozenset({"retry", "reassign", "split", "info"})
VALID_COPILOT_AUDIENCES = frozenset({"lead", "operator"})


def _json_loads_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw or "{}"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _json_loads_str_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw or "[]"))
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _find_pending_proposal_conn(
    conn: sqlite3.Connection,
    *,
    clean_kind: str,
    clean_run: str,
    clean_bead: str,
    clean_proj: str,
    clean_title: str,
) -> sqlite3.Row | None:
    if clean_kind == "triage" and clean_run:
        return conn.execute(
            "SELECT * FROM copilot_proposals WHERE kind = 'triage' AND run_id = ? AND status = 'pending' LIMIT 1",
            (clean_run,),
        ).fetchone()
    if clean_kind in ("context_rule", "repo_knowledge") and clean_bead:
        return conn.execute(
            "SELECT * FROM copilot_proposals WHERE kind = ? AND bead_id = ? AND title = ? AND status = 'pending' LIMIT 1",
            (clean_kind, clean_bead, clean_title),
        ).fetchone()
    return None


def _supersede_pending_memory_upkeep_conn(
    conn: sqlite3.Connection,
    *,
    clean_proj: str,
    new_pid: str,
    now: str,
) -> None:
    conn.execute(
        """
        UPDATE copilot_proposals
        SET status = 'dismissed',
            decision_note = ?,
            decided_at = ?,
            updated_at = ?
        WHERE kind = 'memory_upkeep' AND project = ? AND status = 'pending'
        """,
        (f"superseded by {new_pid}", now, now, clean_proj),
    )


class CopilotRepo:
    """Composed repository for Shepherd copilot proposals, report batching, and memory upkeep."""

    def __init__(self, db: HubDatabase, *, messages: MessagesRepo, core: CoreRepo) -> None:
        self.db = db
        self.messages = messages
        self.core = core

    @staticmethod
    def _row_to_copilot_proposal(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        return {
            "id": str(d["id"]),
            "kind": str(d["kind"]),
            "status": str(d["status"]),
            "project": str(d.get("project") or ""),
            "bead_id": str(d.get("bead_id") or ""),
            "run_id": str(d.get("run_id") or ""),
            "agent": str(d.get("agent") or ""),
            "title": str(d.get("title") or ""),
            "summary": str(d.get("summary") or ""),
            "recommended_action": str(d.get("recommended_action") or ""),
            "payload": _json_loads_dict(d.get("payload_json")),
            "log_excerpt": str(d.get("log_excerpt") or ""),
            "untrusted_sources": _json_loads_str_list(d.get("untrusted_sources_json")),
            "contains_untrusted": bool(d.get("contains_untrusted")),
            "decision_note": str(d.get("decision_note") or ""),
            "executed_result": _json_loads_dict(d.get("executed_result_json")),
            "target_audience": str(d.get("target_audience") or "operator"),
            "lead_addr": str(d.get("lead_addr") or ""),
            "lead_delivered_at": d.get("lead_delivered_at"),
            "lead_question": str(d.get("lead_question") or ""),
            "escalated_at": d.get("escalated_at"),
            "escalation_note": str(d.get("escalation_note") or ""),
            "created_at": str(d.get("created_at") or ""),
            "decided_at": d.get("decided_at"),
            "updated_at": str(d.get("updated_at") or ""),
        }

    def list_copilot_proposals_locked(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        target_audience: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (
            ("kind", kind),
            ("status", status),
            ("bead_id", bead_id),
            ("run_id", run_id),
            ("project", project),
            ("target_audience", target_audience),
        ):
            if val is not None and str(val).strip():
                clauses.append(f"{col} = ?")
                params.append(str(val).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM copilot_proposals {where} ORDER BY created_at DESC LIMIT ?"  # nosec B608  # where built from hardcoded column predicates
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_copilot_proposal(r) for r in rows]

    def list_copilot_proposals(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        target_audience: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if kind is not None and kind.strip() and kind.strip() not in VALID_COPILOT_KINDS:
            raise _BadRequest(f"invalid_copilot_kind: {kind}")
        if status is not None and status.strip() and status.strip() not in VALID_COPILOT_STATUSES:
            raise _BadRequest(f"invalid_copilot_status: {status}")
        if (
            target_audience is not None
            and target_audience.strip()
            and target_audience.strip() not in VALID_COPILOT_AUDIENCES
        ):
            raise _BadRequest(f"invalid_target_audience: {target_audience}")
        with self.db.lock:
            return self.list_copilot_proposals_locked(
                kind=kind,
                status=status,
                bead_id=bead_id,
                run_id=run_id,
                project=project,
                target_audience=target_audience,
                limit=limit,
            )

    def get_copilot_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM copilot_proposals WHERE id = ?",
                (proposal_id,),
            ).fetchone()
            return self._row_to_copilot_proposal(row) if row is not None else None

    def create_copilot_proposal(
        self,
        *,
        kind: str,
        title: str,
        summary: str = "",
        recommended_action: str = "",
        payload: dict[str, Any] | None = None,
        project: str = "",
        bead_id: str = "",
        run_id: str = "",
        agent: str = "",
        log_excerpt: str = "",
        untrusted_sources: list[str] | tuple[str, ...] | None = None,
        contains_untrusted: bool | None = None,
        target_audience: str = "operator",
        lead_addr: str = "",
        lead_delivered_at: str | None = None,
        lead_question: str = "",
        escalated_at: str | None = None,
        escalation_note: str = "",
    ) -> dict[str, Any]:
        clean_kind = (kind or "").strip()
        if clean_kind not in VALID_COPILOT_KINDS:
            raise _BadRequest(f"invalid_copilot_kind: {kind}")
        clean_audience = (target_audience or "operator").strip().lower()
        if clean_audience not in VALID_COPILOT_AUDIENCES:
            raise _BadRequest(f"invalid_target_audience: {target_audience}")
        clean_title = (title or "").strip()
        if not clean_title:
            raise _BadRequest("proposal title is required")
        clean_action = (recommended_action or "").strip()
        if clean_kind == "triage":
            if not clean_action:
                clean_action = "retry"
            if clean_action not in VALID_TRIAGE_ACTIONS:
                raise _BadRequest(f"invalid_triage_action: {clean_action}")
        elif clean_kind == "repo_knowledge":
            if not clean_action:
                clean_action = "apply_repo_knowledge"
        elif not clean_action:
            clean_action = "create_rule"

        clean_sources = sorted({str(s).strip() for s in (untrusted_sources or ()) if str(s).strip()})
        eff_untrusted = (
            bool(contains_untrusted) if contains_untrusted is not None else bool(clean_sources or log_excerpt.strip())
        )
        payload_json = json.dumps(dict(payload or {}))
        sources_json = json.dumps(clean_sources)
        clean_run = (run_id or "").strip()
        clean_bead = (bead_id or "").strip()
        clean_proj = (project or "").strip()
        clean_agent = (agent or "").strip()
        clean_lead = (lead_addr or "").strip()
        clean_lead_q = str(lead_question or "").strip()
        clean_esc_note = str(escalation_note or "").strip()
        now = _utc_iso()

        with self.db.tx() as conn:
            existing = _find_pending_proposal_conn(
                conn,
                clean_kind=clean_kind,
                clean_run=clean_run,
                clean_bead=clean_bead,
                clean_proj=clean_proj,
                clean_title=clean_title,
            )

            if existing is not None:
                pid = str(existing["id"])
                conn.execute(
                    """
                    UPDATE copilot_proposals
                    SET project = ?, bead_id = ?, agent = ?, title = ?, summary = ?,
                        recommended_action = ?, payload_json = ?, log_excerpt = ?,
                        untrusted_sources_json = ?, contains_untrusted = ?,
                        target_audience = CASE WHEN escalated_at IS NOT NULL THEN target_audience ELSE ? END,
                        lead_addr = CASE WHEN ? != '' THEN ? ELSE lead_addr END,
                        lead_delivered_at = COALESCE(lead_delivered_at, ?),
                        lead_question = CASE WHEN ? != '' THEN ? ELSE lead_question END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_proj,
                        clean_bead,
                        clean_agent,
                        clean_title,
                        str(summary or ""),
                        clean_action,
                        payload_json,
                        str(log_excerpt or ""),
                        sources_json,
                        1 if eff_untrusted else 0,
                        clean_audience,
                        clean_lead,
                        clean_lead,
                        lead_delivered_at,
                        clean_lead_q,
                        clean_lead_q,
                        now,
                        pid,
                    ),
                )
            else:
                pid = f"cop-{secrets.token_hex(6)}"
                if clean_kind == "memory_upkeep":
                    _supersede_pending_memory_upkeep_conn(conn, clean_proj=clean_proj, new_pid=pid, now=now)
                conn.execute(
                    """
                    INSERT INTO copilot_proposals (
                        id, kind, status, project, bead_id, run_id, agent,
                        title, summary, recommended_action, payload_json, log_excerpt,
                        untrusted_sources_json, contains_untrusted, decision_note,
                        executed_result_json, target_audience, lead_addr, lead_delivered_at,
                        lead_question, escalated_at, escalation_note,
                        created_at, decided_at, updated_at
                    ) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '{}', ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        pid,
                        clean_kind,
                        clean_proj,
                        clean_bead,
                        clean_run,
                        clean_agent,
                        clean_title,
                        str(summary or ""),
                        clean_action,
                        payload_json,
                        str(log_excerpt or ""),
                        sources_json,
                        1 if eff_untrusted else 0,
                        clean_audience,
                        clean_lead,
                        lead_delivered_at,
                        clean_lead_q,
                        escalated_at,
                        clean_esc_note,
                        now,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (pid,)).fetchone()
            assert row is not None
            return self._row_to_copilot_proposal(row)

    def claim_copilot_proposal(
        self,
        proposal_id: str,
        *,
        new_status: str,
        decision_note: str = "",
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically transition a pending proposal to `new_status`."""
        if new_status not in ("approved", "rejected", "dismissed"):
            raise _BadRequest(f"invalid_proposal_decision: {new_status}")
        now = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute(
                "SELECT * FROM copilot_proposals WHERE id = ?",
                (proposal_id,),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return "not_found", None
            if str(row["status"]) != "pending":
                conn.execute("ROLLBACK")
                return "not_pending", self._row_to_copilot_proposal(row)
            cur = conn.execute(
                """
                UPDATE copilot_proposals
                SET status = ?, decision_note = ?, decided_at = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (new_status, str(decision_note or ""), now, now, proposal_id),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                latest = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
                return "not_pending", (self._row_to_copilot_proposal(latest) if latest is not None else None)
            self.db.advance_revision_locked()
            updated = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            assert updated is not None
            return "ok", self._row_to_copilot_proposal(updated)

    def update_copilot_proposal(
        self,
        proposal_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {
            "status",
            "decision_note",
            "executed_result",
            "recommended_action",
            "lead_question",
            "lead_delivered_at",
        }
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "status":
                clean_s = str(v or "").strip()
                if clean_s not in VALID_COPILOT_STATUSES:
                    raise _BadRequest(f"invalid_copilot_status: {v}")
                updates["status"] = clean_s
            elif k == "executed_result":
                updates["executed_result_json"] = json.dumps(dict(v or {}))
            elif k == "decision_note":
                updates["decision_note"] = "" if v is None else str(v)
            elif k == "recommended_action":
                updates["recommended_action"] = "" if v is None else str(v).strip()
            elif k == "lead_question":
                updates["lead_question"] = "" if v is None else str(v).strip()
            elif k == "lead_delivered_at":
                updates["lead_delivered_at"] = None if v is None else str(v)
        if not updates:
            return self.get_copilot_proposal(proposal_id)
        updates["updated_at"] = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            existing = conn.execute("SELECT id FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            assignments = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE copilot_proposals SET {assignments} WHERE id = ?",  # nosec B608  # assignments built from allowlisted column names
                [*updates.values(), proposal_id],
            )
            self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            assert row is not None
            return self._row_to_copilot_proposal(row)

    def escalate_copilot_proposal(
        self,
        proposal_id: str,
        *,
        escalation_note: str = "",
        escalated_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically escalate a pending lead-targeted proposal to the operator Inbox."""
        now = _utc_iso()
        eff_escalated_at = (escalated_at or "").strip() or now
        clean_note = str(escalation_note or "").strip()
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute(
                """
                UPDATE copilot_proposals
                SET target_audience = 'operator',
                    escalated_at = ?,
                    escalation_note = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'pending' AND target_audience = 'lead'
                """,
                (eff_escalated_at, clean_note, now, proposal_id),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
            self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            assert row is not None
            return self._row_to_copilot_proposal(row)

    def set_batch_watchdog_reports(self, enabled: bool) -> bool:
        val = bool(enabled)
        self.core.set_setting("batch_watchdog_reports", "1" if val else "0")
        return val

    def list_contiguous_queued_reports(
        self,
        target_aliases: list[str] | tuple[str, ...] | set[str],
        *,
        now_iso: str,
        max_attempts: int = 12,
        max_batch: int = 10,
        max_bytes: int = 16384,
    ) -> list[dict[str, Any]]:
        """Return contiguous FIFO head watchdog `kind='report'` messages within `max_bytes`."""
        aliases = sorted({str(a).strip() for a in target_aliases if str(a).strip()})
        if not aliases:
            return []
        slots = ", ".join("?" for _ in aliases)
        limit = max(1, min(50, int(max_batch)))
        byte_budget = max(1, int(max_bytes))
        now_dt = _parse_iso(now_iso)
        with self.db.lock:
            rows = self.db.conn.execute(
                f"SELECT * FROM messages WHERE status = 'queued' AND identity_state = 'canonical' AND to_addr IN ({slots}) ORDER BY created_at ASC, rowid ASC LIMIT ?",  # nosec B608  # slots is '?' placeholders
                [*aliases, limit],
            ).fetchall()
        out: list[dict[str, Any]] = []
        total_bytes = 128
        for row in rows:
            if str(row["kind"] or "") != "report":
                break
            from_addr_l = str(row["from_addr"] or "").strip().lower()
            from_agent_l = str(row["from_agent"] or "").strip().lower()
            body_str = str(row["body"] or "")
            is_watchdog = (
                from_addr_l == "watchdog"
                or from_agent_l == "watchdog"
                or "Watchdog:" in body_str
                or "Watchdog (" in body_str
            )
            if not is_watchdog:
                break
            raw_next = row["next_retry_at"]
            if raw_next:
                try:
                    if _parse_iso(str(raw_next)) > now_dt:
                        break
                except ValueError:
                    pass
            if max_attempts > 0 and int(row["attempts"] or 0) >= max_attempts:
                break
            item_bytes = len(body_str.encode("utf-8")) + 96
            if out and (total_bytes + item_bytes > byte_budget):
                break
            total_bytes += item_bytes
            out.append(self.messages.row_to_message(row))
        return out

    def claim_message_batch(
        self,
        msg_ids: list[str],
        *,
        owner: str = "hub",
        lease_sec: float = _DEFAULT_MESSAGE_LEASE_SEC,
        target_aliases: list[str] | tuple[str, ...] | set[str] | None = None,
        expected_to_addrs: list[str] | tuple[str, ...] | set[str] | None = None,
        now_iso: str | None = None,
        force_now: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        """Claim multiple queued messages for the same target under one shared claim token."""
        clean_ids = [str(mid).strip() for mid in msg_ids if str(mid).strip()]
        if not clean_ids:
            return 400, {"detail": "msg_ids_required"}
        clean_owner = (owner or "").strip() or "client"
        eff_lease = max(0.01, min(3600.0, float(lease_sec)))
        forced_ref = _parse_iso(now_iso) if (now_iso and force_now) else None
        token = secrets.token_hex(8)
        with self.db.tx(bump_revision=False) as conn:
            ref = forced_ref if forced_ref is not None else _utc_now()
            lease_until = _utc_iso(ref + timedelta(seconds=eff_lease))
            reclaimed = self.messages.reclaim_expired_leases_locked(conn, ref)
            aliases = {str(a).strip() for a in (target_aliases or ()) if str(a).strip()}
            expected_set = (
                {str(a).strip() for a in expected_to_addrs if str(a).strip()} if expected_to_addrs is not None else None
            )
            fence = expected_set if expected_set is not None else (aliases or None)
            in_flight_aliases = aliases | (expected_set or set())
            if in_flight_aliases:
                alias_slots = ", ".join("?" for _ in in_flight_aliases)
                in_flight = conn.execute(
                    f"SELECT id FROM messages WHERE status = 'delivering' AND to_addr IN ({alias_slots}) LIMIT 1",  # nosec B608  # slots is '?' placeholders
                    tuple(sorted(in_flight_aliases)),
                ).fetchone()
                if in_flight is not None:
                    if reclaimed:
                        self.db.advance_revision_locked()
                    else:
                        conn.execute("ROLLBACK")
                    return 409, {"detail": "target_delivery_in_progress"}

            claimed: list[dict[str, Any]] = []
            retargeted_row: sqlite3.Row | None = None
            for mid in clean_ids:
                row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
                if row is None or row_identity_state(row) != "canonical" or str(row["status"]) != "queued":
                    continue
                if fence is not None and str(row["to_addr"] or "").strip() not in fence:
                    retargeted_row = row
                    break
                new_attempts = int(row["attempts"] or 0) + 1
                cur = conn.execute(
                    """
                    UPDATE messages
                    SET status = 'delivering',
                        delivery_owner = ?,
                        claim_token = ?,
                        lease_expires_at = ?,
                        attempts = ?
                    WHERE id = ? AND status = 'queued' AND identity_state = 'canonical'
                    """,
                    (clean_owner, token, lease_until, new_attempts, mid),
                )
                if cur.rowcount > 0:
                    upd = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
                    if upd is not None:
                        claimed.append(dict(upd))
            if not claimed:
                if reclaimed:
                    self.db.advance_revision_locked()
                else:
                    conn.execute("ROLLBACK")
                if retargeted_row is not None:
                    return 409, {
                        "detail": "target_retargeted",
                        "to_addr": str(retargeted_row["to_addr"] or "").strip(),
                        "expected_to_addrs": sorted(fence or ()),
                    }
                return 409, {"detail": "message_not_queued"}
            self.db.advance_revision_locked()
            return 200, {"claim_token": token, "messages": claimed}

    def claim_memory_upkeep_item(
        self,
        proposal_id: str,
        *,
        item_type: str,
        key: str,
        action: str,
        decision_note: str = "",
    ) -> tuple[str, dict[str, Any]]:
        """Atomically claim or skip one role or doc item inside a pending memory_upkeep proposal."""
        now = _utc_iso()
        list_key = "roles" if item_type == "role" else "doc_rewrites"
        id_field = "agent" if item_type == "role" else "id"
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return "not_found", {}
            if str(row["kind"]) != "memory_upkeep" or str(row["status"]) != "pending":
                conn.execute("ROLLBACK")
                return "not_pending", {"proposal": self._row_to_copilot_proposal(row)}

            payload = _json_loads_dict(row["payload_json"])
            entries = list(payload.get(list_key) or [])
            target_idx = -1
            for idx, entry in enumerate(entries):
                if isinstance(entry, dict) and str(entry.get(id_field) or "") == key:
                    target_idx = idx
                    break
            if target_idx < 0:
                conn.execute("ROLLBACK")
                return "item_not_found", {"proposal": self._row_to_copilot_proposal(row)}

            item = dict(entries[target_idx])
            if str(item.get("status") or "pending") not in ("pending", "held"):
                conn.execute("ROLLBACK")
                return "item_not_pending", {
                    "proposal": self._row_to_copilot_proposal(row),
                    "item": item,
                }

            if action == "skip":
                item["status"] = "skipped"
                item["skipped_at"] = now
            else:
                item["status"] = "applying"
            entries[target_idx] = item
            payload[list_key] = entries

            all_items = [
                x for x in [*(payload.get("roles") or ()), *(payload.get("doc_rewrites") or ())] if isinstance(x, dict)
            ]
            remaining = [x for x in all_items if str(x.get("status") or "pending") in ("pending", "applying", "held")]
            new_prop_status = "pending"
            decided_at = row["decided_at"]
            if action == "skip" and not remaining:
                any_applied = any(str(x.get("status") or "") == "applied" for x in all_items)
                new_prop_status = "approved" if any_applied else "dismissed"
                decided_at = now

            conn.execute(
                """
                UPDATE copilot_proposals
                SET payload_json = ?, status = ?, decision_note = COALESCE(NULLIF(?, ''), decision_note),
                    decided_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(payload), new_prop_status, str(decision_note or ""), decided_at, now, proposal_id),
            )
            self.db.advance_revision_locked()
            updated = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            assert updated is not None
            return "ok", {"proposal": self._row_to_copilot_proposal(updated), "item": item}

    def finish_memory_upkeep_item(
        self,
        proposal_id: str,
        *,
        item_type: str,
        key: str,
        item_status: str,
        updates: dict[str, Any] | None = None,
        decision_note: str = "",
    ) -> dict[str, Any] | None:
        """Finalize an applied/failed role or doc item inside a memory_upkeep proposal."""
        now = _utc_iso()
        list_key = "roles" if item_type == "role" else "doc_rewrites"
        id_field = "agent" if item_type == "role" else "id"
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return None
            payload = _json_loads_dict(row["payload_json"])
            entries = list(payload.get(list_key) or [])
            updated_item: dict[str, Any] | None = None
            for idx, entry in enumerate(entries):
                if isinstance(entry, dict) and str(entry.get(id_field) or "") == key:
                    merged = dict(entry)
                    merged["status"] = item_status
                    if updates:
                        merged.update(updates)
                    entries[idx] = merged
                    updated_item = merged
                    break
            payload[list_key] = entries

            all_items = [
                x for x in [*(payload.get("roles") or ()), *(payload.get("doc_rewrites") or ())] if isinstance(x, dict)
            ]
            remaining = [x for x in all_items if str(x.get("status") or "pending") in ("pending", "applying", "held")]
            new_prop_status = str(row["status"])
            decided_at = row["decided_at"]
            if not remaining and new_prop_status == "pending":
                any_applied = any(str(x.get("status") or "") == "applied" for x in all_items)
                new_prop_status = "approved" if any_applied else "dismissed"
                decided_at = now

            exec_res = _json_loads_dict(row["executed_result_json"])
            if updated_item is not None:
                applied_roles = [
                    str(x.get("agent") or "")
                    for x in (payload.get("roles") or ())
                    if isinstance(x, dict) and x.get("status") == "applied"
                ]
                applied_docs = [
                    str(x.get("path") or "")
                    for x in (payload.get("doc_rewrites") or ())
                    if isinstance(x, dict) and x.get("status") == "applied"
                ]
                exec_res = {"applied_roles": applied_roles, "applied_docs": applied_docs}

            conn.execute(
                """
                UPDATE copilot_proposals
                SET payload_json = ?, status = ?, executed_result_json = ?,
                    decision_note = COALESCE(NULLIF(?, ''), decision_note),
                    decided_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload),
                    new_prop_status,
                    json.dumps(exec_res),
                    str(decision_note or ""),
                    decided_at,
                    now,
                    proposal_id,
                ),
            )
            self.db.advance_revision_locked()
            updated = conn.execute("SELECT * FROM copilot_proposals WHERE id = ?", (proposal_id,)).fetchone()
            assert updated is not None
            return {"proposal": self._row_to_copilot_proposal(updated), "item": updated_item}
