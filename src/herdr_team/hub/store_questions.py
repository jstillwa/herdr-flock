"""Worker Ask-Me questions repository and answer routing."""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit, _Conflict
from herdr_team.core.time import _utc_iso, _utc_now
from herdr_team.delivery import DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_MESSAGE_LEASE_SEC
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.http import validate_chosen_json
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.hub.store_messages import MessagesRepo
from herdr_team.hub.store_messages_delivery import (
    expand_terminal_variants,
    resolve_retarget_destination,
)
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityUnresolvedError,
    validate_message_identity,
    validate_question_identity,
)


class QuestionsRepo:
    """Composed repository for worker Ask-Me questions and answer routing."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def row_to_question(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            opts = json.loads(d.get("options_json") or "[]")
            d["options"] = opts if isinstance(opts, list) else []
        except (ValueError, TypeError):
            d["options"] = []
        try:
            chosen = json.loads(d["chosen_json"]) if d.get("chosen_json") else []
            d["chosen"] = chosen if isinstance(chosen, list) else []
        except (ValueError, TypeError):
            d["chosen"] = []
        d["multi"] = bool(d["multi"])
        d.setdefault("identity_state", "canonical")
        d.setdefault("answer_source", "")
        d.setdefault("asked_turn", None)
        d.setdefault("terminal_wait_turn", None)
        return d

    def list_questions_locked(
        self,
        status: str | None = None,
        bead_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (("status", status), ("bead_id", bead_id)):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(
            f"SELECT * FROM questions {where} ORDER BY created_at DESC LIMIT ?",  # nosec B608  # where built from hardcoded column predicates
            params,
        ).fetchall()
        return attach_repair_metadata(self.db.conn, "questions", [self.row_to_question(r) for r in rows])

    def list_snapshot_questions_locked(self, recent_limit: int = 100) -> list[dict[str, Any]]:
        eff_recent = max(0, min(1000, int(recent_limit)))
        pending_rows = self.db.conn.execute(
            "SELECT * FROM questions WHERE status = 'pending' ORDER BY created_at DESC"
        ).fetchall()
        recent_rows = (
            self.db.conn.execute(
                "SELECT * FROM questions WHERE status != 'pending' ORDER BY created_at DESC LIMIT ?",
                (eff_recent,),
            ).fetchall()
            if eff_recent > 0
            else []
        )
        combined = sorted(
            (*pending_rows, *recent_rows),
            key=lambda r: str(r["created_at"] or ""),
            reverse=True,
        )
        return attach_repair_metadata(
            self.db.conn,
            "questions",
            [self.row_to_question(r) for r in combined],
        )

    def list_questions(
        self,
        status: str | None = None,
        bead_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_questions_locked(status=status, bead_id=bead_id, limit=limit)

    def get_question(self, qid: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            if row is None:
                return None
            return attach_repair_metadata(self.db.conn, "questions", [self.row_to_question(row)])[0]

    def create_question(
        self,
        *,
        bead_id: str,
        question: str,
        run_id: str = "",
        agent: str = "",
        terminal: str = "",
        lead_addr: str = "",
        options: list[str] | None = None,
        recommended: int | None = None,
        multi: bool = False,
        asked_turn: int | None = None,
    ) -> dict[str, Any]:
        if self.db.strict_identity:
            validate_question_identity(terminal, lead_addr)
        qid = secrets.token_hex(6)
        now = _utc_iso()
        opts_json = json.dumps(list(options or []))
        with self.db.tx() as conn:
            q_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(questions)").fetchall()}
            if {"answer_source", "asked_turn", "terminal_wait_turn"}.issubset(q_cols):
                conn.execute(
                    """
                    INSERT INTO questions (
                        id, bead_id, run_id, agent, terminal, lead_addr,
                        question, options_json, recommended, multi, status,
                        answer, chosen_json, answer_source, asked_turn, terminal_wait_turn,
                        created_at, answered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, '', ?, NULL, ?, NULL)
                    """,
                    (
                        qid,
                        bead_id,
                        run_id,
                        agent,
                        terminal,
                        lead_addr,
                        question,
                        opts_json,
                        recommended,
                        1 if multi else 0,
                        asked_turn,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO questions (
                        id, bead_id, run_id, agent, terminal, lead_addr,
                        question, options_json, recommended, multi, status,
                        answer, chosen_json, created_at, answered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, ?, NULL)
                    """,
                    (
                        qid,
                        bead_id,
                        run_id,
                        agent,
                        terminal,
                        lead_addr,
                        question,
                        opts_json,
                        recommended,
                        1 if multi else 0,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            assert row is not None
            return self.row_to_question(row)

    def mark_question_terminal_waiting(self, qid: str, *, wait_turn: int) -> dict[str, Any] | None:
        """Record the terminal turn at which a pending question entered waiting state."""
        with self.db.tx() as conn:
            conn.execute(
                """
                UPDATE questions
                SET terminal_wait_turn = ?
                WHERE id = ? AND status IN ('pending', 'open') AND terminal_wait_turn IS NULL
                """,
                (int(wait_turn), qid),
            )
            row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            return self.row_to_question(row) if row is not None else None

    def list_delivered_messages_for_terminal_check(self, limit: int = 500) -> list[tuple[str, str]]:
        """Return recent `(to_addr, delivered_at)` pairs for delivered messages."""
        eff_limit = max(1, min(2000, int(limit)))
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT to_addr, delivered_at
                FROM messages
                WHERE status = 'delivered' AND delivered_at IS NOT NULL AND delivered_at != ''
                ORDER BY delivered_at DESC
                LIMIT ?
                """,
                (eff_limit,),
            ).fetchall()
            return [(str(r["to_addr"] or "").strip(), str(r["delivered_at"] or "").strip()) for r in rows]

    def _insert_question_outbox_message(
        self,
        conn: sqlite3.Connection,
        *,
        to_addr: str,
        to_agent: str,
        bead_id: str,
        run_id: str,
        project: str,
        mode: str,
        body: str,
        qid: str,
        now_dt: Any,
        now: str,
        claim_owner: str,
        lease_sec: float,
        lead_notice: bool = False,
    ) -> dict[str, Any] | None:
        if self.db.strict_identity:
            validate_message_identity(HUMAN_SENTINEL, to_addr)
        msg_id = secrets.token_hex(8)
        if claim_owner:
            eff_lease = max(0.01, min(3600.0, float(lease_sec)))
            claim_token = secrets.token_hex(8)
            lease_until = _utc_iso(now_dt + timedelta(seconds=eff_lease))
            msg_status = "delivering"
            attempts = 1
        else:
            claim_token = ""
            lease_until = None
            msg_status = "queued"
            attempts = 0
        conn.execute(
            """
            INSERT INTO messages (
                id, from_addr, to_addr, bead_id, run_id, kind, mode, body, created_at,
                status, from_agent, to_agent, project, delivered_at, attempts, last_error,
                delivery_owner, claim_token, lease_expires_at
            ) VALUES (?, ?, ?, ?, ?, 'note', ?, ?, ?, ?, ?, ?, ?, NULL, ?, '', ?, ?, ?)
            """,
            (
                msg_id,
                HUMAN_SENTINEL,
                to_addr,
                bead_id,
                run_id,
                mode,
                body,
                now,
                msg_status,
                HUMAN_SENTINEL,
                to_agent,
                project,
                attempts,
                claim_owner,
                claim_token,
                lease_until,
            ),
        )
        msg_row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if msg_row is None:
            return None
        payload: dict[str, Any] = {
            "message_id": msg_id,
            "kind": "note",
            "mode": mode,
            "status": msg_status,
            "from_addr": HUMAN_SENTINEL,
            "to_addr": to_addr,
            "bead_id": bead_id,
            "question_id": qid,
        }
        if lead_notice:
            payload["lead_notice"] = True
        self.db.append_run_event_locked(
            conn,
            run_id=run_id,
            kind="message.posted",
            payload=payload,
            ts=now,
        )
        return MessagesRepo.row_to_message(msg_row)

    def answer_question(
        self,
        qid: str,
        *,
        answer: str,
        chosen_json: str | None = None,
        force: bool = False,
        answer_source: str = "",
        claim_owner: str | None = None,
        lease_sec: float = _DEFAULT_MESSAGE_LEASE_SEC,
    ) -> dict[str, Any] | None:
        eff_chosen_json = validate_chosen_json(chosen_json) if chosen_json is not None else None
        eff_source = (answer_source or "").strip() or "hub"
        now_dt = _utc_now()
        now = _utc_iso(now_dt)
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return None
            if row_identity_state(row) == "unresolved":
                conn.execute("ROLLBACK")
                raise IdentityUnresolvedError(
                    f"Question '{qid}' has unresolved identity and cannot be answered before repair"
                )
            cur_status = str(row["status"] or "").strip().lower()
            try:
                cur_source = str(row["answer_source"] or "").strip().lower()
            except IndexError:
                cur_source = ""
            allow_provisional_overwrite = (
                cur_status == "answered" and cur_source == "terminal" and eff_source != "terminal"
            )
            if cur_status not in ("pending", "open") and not force and not allow_provisional_overwrite:
                conn.execute("ROLLBACK")
                raise _Conflict(
                    f"question_already_answered: Question '{qid}' is already answered (use --force to overwrite)"
                )

            try:
                raw_options = json.loads(row["options_json"] or "[]")
                options = raw_options if isinstance(raw_options, list) else []
            except (ValueError, TypeError):
                options = []
            if eff_chosen_json is not None:
                chosen_indices = json.loads(eff_chosen_json)
                if chosen_indices and not options:
                    conn.execute("ROLLBACK")
                    raise _BadRequest(f"chosen_out_of_range: Question '{qid}' has no selectable options")
                for idx in chosen_indices:
                    if idx < 0 or idx >= len(options):
                        conn.execute("ROLLBACK")
                        opts_desc = ", ".join(f"{i + 1}: {opt}" for i, opt in enumerate(options))
                        raise _BadRequest(
                            f"chosen_out_of_range: option index {idx} out of range 0..{len(options) - 1} "
                            f"(1-based 1..{len(options)}: {opts_desc})"
                        )

            q_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(questions)").fetchall()}
            if "answer_source" in q_cols:
                conn.execute(
                    """
                    UPDATE questions
                    SET status = 'answered', answer = ?, chosen_json = ?, answer_source = ?, answered_at = ?
                    WHERE id = ?
                    """,
                    (answer, eff_chosen_json, eff_source, now, qid),
                )
            else:
                conn.execute(
                    "UPDATE questions SET status = 'answered', answer = ?, chosen_json = ?, answered_at = ? WHERE id = ?",
                    (answer, eff_chosen_json, now, qid),
                )
            run_id = str(row["run_id"] or "")
            project = ""
            run_lead = ""
            if run_id:
                conn.execute("UPDATE runs SET hops = 0, updated_at = ? WHERE id = ?", (now, run_id))
                run_row = conn.execute("SELECT project, lead_addr FROM runs WHERE id = ?", (run_id,)).fetchone()
                if run_row is not None:
                    project = str(run_row["project"] or "").strip()
                    run_lead = str(run_row["lead_addr"] or "").strip()

            q_terminal = str(row["terminal"] or "").strip()
            q_lead = str(row["lead_addr"] or "").strip() or run_lead
            has_terminal = bool(q_terminal and q_terminal != HUMAN_SENTINEL)
            has_lead = bool(q_lead and q_lead != HUMAN_SENTINEL)
            bead_id = str(row["bead_id"] or "")
            clean_owner = (claim_owner or "").strip()

            reply_msg: dict[str, Any] | None = None
            lead_msg: dict[str, Any] | None = None

            if eff_source != "terminal":
                target = q_terminal if has_terminal else (q_lead if has_lead else "")
                if target:
                    to_agent = str(row["agent"] or "").strip() if target == q_terminal else ""
                    reply_body = f"[kind=note: terminal, do not reply with ack] Answer to {qid} ({bead_id}): {answer}"
                    reply_msg = self._insert_question_outbox_message(
                        conn,
                        to_addr=target,
                        to_agent=to_agent,
                        bead_id=bead_id,
                        run_id=run_id,
                        project=project,
                        mode="steer",
                        body=reply_body,
                        qid=qid,
                        now_dt=now_dt,
                        now=now,
                        claim_owner=clean_owner,
                        lease_sec=lease_sec,
                    )

            need_lead_notice = has_lead and (
                (not has_terminal and eff_source == "terminal") or (has_terminal and q_lead != q_terminal)
            )
            if need_lead_notice:
                worker_label = str(row["agent"] or "").strip() or q_terminal or "worker"
                bead_part = f" ({bead_id})" if bead_id else ""
                lead_body = (
                    f"[kind=note: terminal, do not reply with ack] "
                    f"Question {qid}{bead_part} for {worker_label} was answered: {answer}"
                )
                lead_claim_owner = clean_owner if eff_source != "terminal" else ""
                lead_msg = self._insert_question_outbox_message(
                    conn,
                    to_addr=q_lead,
                    to_agent="",
                    bead_id=bead_id,
                    run_id=run_id,
                    project=project,
                    mode="send",
                    body=lead_body,
                    qid=qid,
                    now_dt=now_dt,
                    now=now,
                    claim_owner=lead_claim_owner,
                    lease_sec=lease_sec,
                    lead_notice=True,
                )

            updated = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            assert updated is not None
            result = self.row_to_question(updated)
            if reply_msg is not None:
                result["reply_message"] = reply_msg
            if lead_msg is not None:
                result["lead_message"] = lead_msg
            return result

    def retarget_questions(
        self,
        from_terminals: Iterable[str] | str,
        to_terminal: str,
        to_machine: str = "",
        *,
        project: str | None = None,
    ) -> dict[str, Any]:
        return retarget_questions(
            self.db,
            from_terminals,
            to_terminal,
            to_machine,
            project=project,
        )


def _retarget_questions_conn(
    db: HubDatabase,
    conn: sqlite3.Connection,
    from_terminals: Iterable[str] | str,
    to_terminal: str,
    to_machine: str = "",
    *,
    project: str | None = None,
) -> tuple[dict[str, Any], bool]:
    eff_terminal, eff_machine = resolve_retarget_destination(
        to_terminal,
        to_machine,
        strict_identity=db.strict_identity,
    )
    variants = sorted(expand_terminal_variants(from_terminals))
    if not variants:
        return {
            "retargeted": 0,
            "question_ids": [],
            "to_terminal": eff_terminal,
            "to_machine": eff_machine,
        }, False

    variant_set = set(variants)
    slots = ", ".join("?" for _ in variants)
    clauses = [
        "status IN ('pending', 'open')",
        "identity_state = 'canonical'",
        f"(terminal IN ({slots}) OR lead_addr IN ({slots}))",
    ]
    params: list[Any] = [*variants, *variants]
    clean_project = project.strip() if isinstance(project, str) else ""
    if clean_project:
        clauses.append(
            "(run_id = '' OR NOT EXISTS (SELECT 1 FROM runs r WHERE r.id = questions.run_id AND r.project != '' AND r.project != ?))"
        )
        params.append(clean_project)

    rows = conn.execute(
        f"SELECT id, run_id, bead_id, terminal, lead_addr FROM questions WHERE {' AND '.join(clauses)} ORDER BY created_at ASC, rowid ASC",  # nosec B608  # clauses built from hardcoded predicates and '?' slots
        params,
    ).fetchall()

    now_ts = _utc_iso()
    retargeted_ids: list[str] = []
    for row in rows:
        qid = str(row["id"])
        old_term = str(row["terminal"] or "")
        old_lead = str(row["lead_addr"] or "")
        new_term = eff_terminal if old_term.strip() in variant_set else old_term
        new_lead = eff_terminal if old_lead.strip() in variant_set else old_lead
        if new_term == old_term and new_lead == old_lead:
            continue
        cur = conn.execute(
            """
            UPDATE questions
            SET terminal = ?,
                lead_addr = ?
            WHERE id = ? AND status IN ('pending', 'open')
            """,
            (new_term, new_lead, qid),
        )
        if cur.rowcount > 0:
            retargeted_ids.append(qid)
            db.append_run_event_locked(
                conn,
                run_id=str(row["run_id"] or ""),
                kind="question.retargeted",
                payload={
                    "question_id": qid,
                    "from_terminal": old_term,
                    "to_terminal": new_term,
                    "from_lead_addr": old_lead,
                    "to_lead_addr": new_lead,
                    "to_machine": eff_machine,
                    "bead_id": str(row["bead_id"] or ""),
                },
                ts=now_ts,
            )

    return {
        "retargeted": len(retargeted_ids),
        "question_ids": retargeted_ids,
        "to_terminal": eff_terminal,
        "to_machine": eff_machine,
    }, bool(retargeted_ids)


def retarget_questions(
    db: HubDatabase,
    from_terminals: Iterable[str] | str,
    to_terminal: str,
    to_machine: str = "",
    *,
    project: str | None = None,
) -> dict[str, Any]:
    """Retarget pending questions' terminal and lead_addr matching from_terminals."""
    active_conn = db.active_tx_conn
    if active_conn is not None:
        result, _ = _retarget_questions_conn(
            db,
            active_conn,
            from_terminals,
            to_terminal,
            to_machine,
            project=project,
        )
        return result
    with db.tx(bump_revision=False) as conn:
        result, changed = _retarget_questions_conn(
            db,
            conn,
            from_terminals,
            to_terminal,
            to_machine,
            project=project,
        )
        if changed:
            db.advance_revision_locked()
        else:
            conn.execute("ROLLBACK")
        return result


__all__ = ["QuestionsRepo", "retarget_questions"]
