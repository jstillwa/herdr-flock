"""Core hub repository: settings, shepherd lease, identity repairs, run events, and handoffs."""

from __future__ import annotations

import json
import secrets
import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, timedelta
from typing import Any

from herdr_team.config import RuntimeSettings, shepherd_from_dict, shepherd_to_dict
from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.handoffs import VALID_HANDOFF_OUTCOMES, build_handoff_contract, enforce_verification_gate
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.identity_repairs import (
    apply_repair_plan,
    build_auto_repair_proposals,
    evaluate_repair_plan,
)
from herdr_team.identity import IdentityContext
from herdr_team.teams import validate_project_slug


class CoreRepo:
    """Composed repository for hub settings, shepherd lease, identity repairs, run events, and handoffs."""

    def __init__(
        self,
        db: HubDatabase,
        *,
        write_repo_verify_cmds: Callable[[sqlite3.Connection, dict[str, Any], str], Any] | None = None,
        write_repo_main_branches: Callable[[sqlite3.Connection, dict[str, Any], str], Any] | None = None,
    ) -> None:
        self.db = db
        self._write_repo_verify_cmds = write_repo_verify_cmds
        self._write_repo_main_branches = write_repo_main_branches

    def read_runtime_settings(self) -> RuntimeSettings:
        return self.db.read_runtime_settings()

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT value FROM hub_settings WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return default
        return str(row["value"])

    def set_setting(self, key: str, value: Any, *, bump_revision: bool = True) -> dict[str, Any]:
        now = _utc_iso()
        str_val = str(value)
        with self.db.tx(bump_revision=bump_revision) as conn:
            conn.execute(
                """
                INSERT INTO hub_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, str_val, now),
            )
            row = conn.execute(
                "SELECT key, value, updated_at FROM hub_settings WHERE key = ?",
                (key,),
            ).fetchone()
            assert row is not None
            return dict(row)

    def _validate_and_merge_shepherd_locked(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise _BadRequest("shepherd_must_be_object")
        allowed_keys = {
            "enabled",
            "harness",
            "model",
            "thinking",
            "machine",
            "bypass_permissions",
            "custom_prompt",
        }
        unknown = sorted(set(raw.keys()) - allowed_keys)
        if unknown:
            raise _BadRequest(f"unknown_shepherd_fields: {', '.join(unknown)}")
        current = shepherd_from_dict(self.db.read_runtime_settings_locked().shepherd)
        try:
            merged = shepherd_from_dict(raw, base=current)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        return shepherd_to_dict(merged)

    def set_shepherd_settings(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise _BadRequest("shepherd_must_be_object")
        now = _utc_iso()
        with self.db.tx() as conn:
            clean_dict = self._validate_and_merge_shepherd_locked(raw)
            conn.execute(
                """
                INSERT INTO hub_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                ("shepherd_json", json.dumps(clean_dict), now),
            )
            return clean_dict

    def update_settings(
        self,
        *,
        settings: dict[str, Any] | None = None,
        shepherd: dict[str, Any] | None = None,
        repo_verify_cmds: dict[str, Any] | None = None,
        repo_main_branches: dict[str, Any] | None = None,
    ) -> None:
        items = list((settings or {}).items())
        if not items and shepherd is None and repo_verify_cmds is None and repo_main_branches is None:
            return
        if shepherd is not None and not isinstance(shepherd, dict):
            raise _BadRequest("shepherd_must_be_object")
        if repo_verify_cmds is not None and not isinstance(repo_verify_cmds, dict):
            raise _BadRequest("repo_verify_cmds_must_be_object")
        if repo_main_branches is not None and not isinstance(repo_main_branches, dict):
            raise _BadRequest("repo_main_branches_must_be_object")
        now = _utc_iso()
        with self.db.tx() as conn:
            if shepherd is not None:
                clean_dict = self._validate_and_merge_shepherd_locked(shepherd)
                conn.execute(
                    """
                    INSERT INTO hub_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    ("shepherd_json", json.dumps(clean_dict), now),
                )
            if repo_verify_cmds is not None and self._write_repo_verify_cmds is not None:
                self._write_repo_verify_cmds(conn, repo_verify_cmds, now)
            if repo_main_branches is not None and self._write_repo_main_branches is not None:
                self._write_repo_main_branches(conn, repo_main_branches, now)
            for key, value in items:
                conn.execute(
                    """
                    INSERT INTO hub_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (str(key), str(value), now),
                )

    def acquire_shepherd_lease(
        self,
        *,
        owner: str = "client",
        machine: str = "",
        lease_sec: float = 60.0,
    ) -> tuple[int, dict[str, Any]]:
        clean_owner = (owner or "").strip() or "client"
        clean_machine = (machine or "").strip()
        eff_lease = max(0.01, min(600.0, float(lease_sec)))
        now_dt = _utc_now()
        now_iso = _utc_iso(now_dt)
        exp_iso = _utc_iso(now_dt + timedelta(seconds=eff_lease))
        token = uuid.uuid4().hex
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute(
                "SELECT * FROM shepherd_lease WHERE id = ?",
                ("shepherd",),
            ).fetchone()
            if row is not None and str(row["claim_token"] or "").strip():
                try:
                    existing_exp = _parse_iso(str(row["expires_at"])).astimezone(UTC)
                except (ValueError, TypeError):
                    existing_exp = now_dt
                if existing_exp > now_dt:
                    return 409, {
                        "detail": "shepherd_lease_held",
                        "acquired": False,
                        "lease": {
                            "owner": row["owner"],
                            "machine": row["machine"],
                            "terminal_addr": row["terminal_addr"],
                            "expires_at": row["expires_at"],
                            "acquired_at": row["acquired_at"],
                        },
                    }
            conn.execute(
                """
                INSERT INTO shepherd_lease (
                    id, owner, claim_token, machine, terminal_addr,
                    expires_at, acquired_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    owner = excluded.owner,
                    claim_token = excluded.claim_token,
                    machine = excluded.machine,
                    expires_at = excluded.expires_at,
                    acquired_at = excluded.acquired_at,
                    updated_at = excluded.updated_at
                """,
                ("shepherd", clean_owner, token, clean_machine, "", exp_iso, now_iso, now_iso),
            )
            saved = conn.execute(
                "SELECT owner, machine, terminal_addr, expires_at, acquired_at, updated_at FROM shepherd_lease WHERE id = ?",
                ("shepherd",),
            ).fetchone()
            return 200, {
                "acquired": True,
                "claim_token": token,
                "lease": dict(saved) if saved is not None else {},
            }

    def release_shepherd_lease(
        self,
        *,
        claim_token: str,
        terminal_addr: str = "",
        machine: str = "",
    ) -> tuple[int, dict[str, Any]]:
        clean_token = (claim_token or "").strip()
        if not clean_token:
            raise _BadRequest("claim_token_required")
        now_iso = _utc_iso()
        clean_addr = (terminal_addr or "").strip()
        clean_machine = (machine or "").strip()
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute(
                "SELECT * FROM shepherd_lease WHERE id = ?",
                ("shepherd",),
            ).fetchone()
            if row is None or str(row["claim_token"] or "") != clean_token:
                return 409, {
                    "detail": "shepherd_lease_mismatch",
                    "released": False,
                }
            conn.execute(
                """
                UPDATE shepherd_lease
                SET claim_token = '',
                    expires_at = ?,
                    terminal_addr = CASE WHEN ? != '' THEN ? ELSE terminal_addr END,
                    machine = CASE WHEN ? != '' THEN ? ELSE machine END,
                    updated_at = ?
                WHERE id = ? AND claim_token = ?
                """,
                (
                    now_iso,
                    clean_addr,
                    clean_addr,
                    clean_machine,
                    clean_machine,
                    now_iso,
                    "shepherd",
                    clean_token,
                ),
            )
            saved = conn.execute(
                "SELECT owner, machine, terminal_addr, expires_at, acquired_at, updated_at FROM shepherd_lease WHERE id = ?",
                ("shepherd",),
            ).fetchone()
            return 200, {
                "released": True,
                "lease": dict(saved) if saved is not None else {},
            }

    def list_identity_repairs(
        self,
        *,
        status: str | None = None,
        entity_type: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """List durable identity repair audit rows and counts."""
        clauses: list[str] = []
        params: list[Any] = []
        clean_status = (status or "").strip().lower()
        if clean_status and clean_status != "all":
            if clean_status not in ("unresolved", "repaired"):
                raise _BadRequest(f"invalid_repair_status: {clean_status}")
            clauses.append("status = ?")
            params.append(clean_status)
        if entity_type:
            clauses.append("entity_type = ?")
            params.append(entity_type.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.lock:
            rows = self.db.conn.execute(
                f"SELECT * FROM identity_repairs {where} ORDER BY created_at ASC, entity_type ASC, row_id ASC, field ASC LIMIT ?",  # nosec B608  # where built from constant predicates
                [*params, _clamp_limit(limit)],
            ).fetchall()
            summary_rows = self.db.conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM identity_repairs GROUP BY status"
            ).fetchall()
        summary = {"unresolved": 0, "repaired": 0}
        for sr in summary_rows:
            summary[str(sr["status"])] = int(sr["cnt"])
        return {
            "items": [dict(r) for r in rows],
            "summary": summary,
        }

    def preview_identity_repairs(
        self,
        mappings: list[dict[str, Any]] | None = None,
        *,
        auto_prove: bool = False,
        identity_ctx: IdentityContext | None = None,
        hc_runner: Any = None,
    ) -> dict[str, Any]:
        """Preview identity repair mappings read-only without mutating the database."""
        eff_mappings = list(mappings or [])
        with self.db.lock:
            if auto_prove and identity_ctx is not None and hc_runner is not None:
                eff_mappings = eff_mappings + build_auto_repair_proposals(
                    self.db.conn,
                    identity_ctx=identity_ctx,
                    hc_runner=hc_runner,
                )
            return evaluate_repair_plan(self.db.conn, eff_mappings)

    def apply_identity_repairs(
        self,
        mappings: list[dict[str, Any]] | None = None,
        *,
        auto_prove: bool = False,
        identity_ctx: IdentityContext | None = None,
        hc_runner: Any = None,
    ) -> dict[str, Any]:
        """Apply identity repair mappings in one atomic transaction with rollback on failure."""
        eff_mappings = list(mappings or [])
        with self.db.tx(bump_revision=False) as conn:
            if auto_prove and identity_ctx is not None and hc_runner is not None:
                eff_mappings = eff_mappings + build_auto_repair_proposals(
                    conn,
                    identity_ctx=identity_ctx,
                    hc_runner=hc_runner,
                )
            result = apply_repair_plan(conn, eff_mappings)
            applied = int(result.get("applied") or 0)
            if applied > 0:
                self.db.advance_revision_locked()
        return result

    def list_run_events_locked(
        self,
        *,
        run_id: str | None = None,
        bead_id: str | None = None,
        kind: str | None = None,
        since_id: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not self.db.has_run_events_table:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("e.run_id = ?")
            params.append(str(run_id))
        if bead_id is not None and str(bead_id).strip():
            clean_bead = str(bead_id).strip()
            clauses.append(
                "CASE "
                "WHEN json_valid(e.payload) AND json_type(e.payload, '$.bead_id') IS NOT NULL "
                "THEN TRIM(COALESCE(CAST(json_extract(e.payload, '$.bead_id') AS TEXT), '')) "
                "ELSE TRIM(COALESCE(r.bead_id, '')) "
                "END = ?"
            )
            params.append(clean_bead)
        if kind:
            clauses.append("e.kind = ?")
            params.append(str(kind))
        if since_id is not None:
            clauses.append("e.id > ?")
            params.append(int(since_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(
            f"""
            SELECT e.id, e.run_id, e.ts, e.kind, e.payload,
                   r.bead_id AS run_bead_id, r.agent AS run_agent,
                   r.terminal AS run_terminal, r.lead_addr AS run_lead_addr,
                   r.machine AS run_machine, r.project AS run_project
            FROM run_events e
            LEFT JOIN runs r ON r.id = e.run_id
            {where}
            ORDER BY e.id DESC
            LIMIT ?
            """,  # nosec B608  # where built from hardcoded column predicates
            params,
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            raw_row = dict(r)
            try:
                parsed = json.loads(str(raw_row.get("payload") or "{}"))
                payload_data = parsed if isinstance(parsed, dict) else {}
            except (ValueError, TypeError):
                payload_data = {}
            if "bead_id" in payload_data:
                eff_bead_id = str(payload_data["bead_id"] or "").strip()
            else:
                eff_bead_id = str(raw_row.get("run_bead_id") or "").strip()
            out.append(
                {
                    "id": int(raw_row["id"]),
                    "run_id": str(raw_row.get("run_id") or ""),
                    "ts": str(raw_row.get("ts") or ""),
                    "kind": str(raw_row.get("kind") or ""),
                    "payload": str(raw_row.get("payload") or "{}"),
                    "payload_data": payload_data,
                    "bead_id": eff_bead_id,
                    "agent": str(raw_row.get("run_agent") or payload_data.get("agent") or "").strip(),
                    "terminal": str(raw_row.get("run_terminal") or payload_data.get("terminal") or "").strip(),
                    "lead_addr": str(raw_row.get("run_lead_addr") or payload_data.get("lead_addr") or "").strip(),
                    "machine": str(raw_row.get("run_machine") or payload_data.get("machine") or "").strip(),
                    "project": str(raw_row.get("run_project") or payload_data.get("project") or "").strip(),
                }
            )
        return out

    def list_run_events(
        self,
        *,
        run_id: str | None = None,
        bead_id: str | None = None,
        kind: str | None = None,
        since_id: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not self.db.has_run_events_table:
            return []
        with self.db.lock:
            return self.list_run_events_locked(
                run_id=run_id,
                bead_id=bead_id,
                kind=kind,
                since_id=since_id,
                limit=limit,
            )

    @staticmethod
    def row_to_handoff(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            artifacts = json.loads(d.get("artifacts_json") or "[]")
            if not isinstance(artifacts, list):
                artifacts = []
        except (ValueError, TypeError):
            artifacts = []
        try:
            files = json.loads(d.get("files_json") or "[]")
            if not isinstance(files, list):
                files = []
        except (ValueError, TypeError):
            files = []
        outcome = str(d.get("outcome") or "review")
        req_outcome = str(d.get("requested_outcome") or outcome)
        return {
            "id": str(d["id"]),
            "bead_id": str(d["bead_id"]),
            "run_id": str(d.get("run_id") or ""),
            "agent": str(d.get("agent") or ""),
            "project": str(d.get("project") or ""),
            "outcome": outcome,
            "requested_outcome": req_outcome,
            "artifacts": [str(x) for x in artifacts],
            "files": [str(x) for x in files],
            "verification": {
                "cmd": str(d.get("verification_cmd") or ""),
                "exit_code": d.get("verification_exit_code"),
            },
            "next": str(d.get("next_step") or ""),
            "created_at": str(d.get("created_at") or ""),
        }

    def create_handoff(
        self,
        *,
        bead_id: str,
        run_id: str = "",
        agent: str = "",
        project: str = "",
        outcome: str = "review",
        requested_outcome: str | None = None,
        artifacts: list[str] | None = None,
        files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        next_step: str = "",
    ) -> dict[str, Any]:
        clean_bead = (bead_id or "").strip()
        if not clean_bead:
            raise _BadRequest("bead_id_required")
        try:
            clean_project = validate_project_slug(project, allow_empty=True)
            draft = build_handoff_contract(
                outcome=outcome,
                artifacts=artifacts,
                files=files,
                verification=verification,
                next_step=next_step,
            )
            eff_outcome, gate = enforce_verification_gate(
                requested_outcome=draft["outcome"],
                verification=draft["verification"],
            )
            if requested_outcome is None:
                audit_requested_outcome = draft["outcome"]
            else:
                if not isinstance(requested_outcome, str):
                    raise TypeError("requested_outcome must be a string")
                clean_req_outcome = requested_outcome.strip()
                if not clean_req_outcome:
                    audit_requested_outcome = draft["outcome"]
                elif clean_req_outcome not in VALID_HANDOFF_OUTCOMES:
                    raise ValueError(f"Invalid requested_outcome '{requested_outcome}'")
                else:
                    audit_requested_outcome = clean_req_outcome
        except (ValueError, TypeError) as exc:
            raise _BadRequest(str(exc)) from exc

        hid = secrets.token_hex(6)
        now = _utc_iso()
        clean_run_id = (run_id or "").strip()
        clean_agent = (agent or "").strip()
        ver = draft["verification"]
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO handoffs (
                    id, bead_id, run_id, agent, project, outcome, requested_outcome,
                    artifacts_json, files_json, verification_cmd, verification_exit_code,
                    next_step, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hid,
                    clean_bead,
                    clean_run_id,
                    clean_agent,
                    clean_project,
                    eff_outcome,
                    audit_requested_outcome,
                    json.dumps(draft["artifacts"]),
                    json.dumps(draft["files"]),
                    ver["cmd"],
                    ver["exit_code"],
                    draft["next"],
                    now,
                ),
            )
            self.db.append_run_event_locked(
                conn,
                run_id=clean_run_id,
                kind="handoff.created",
                payload={
                    "handoff_id": hid,
                    "bead_id": clean_bead,
                    "agent": clean_agent,
                    "project": clean_project,
                    "outcome": eff_outcome,
                    "requested_outcome": audit_requested_outcome,
                    "files": draft["files"],
                    "verification_cmd": ver["cmd"],
                    "verification_exit_code": ver["exit_code"],
                    "verification_passed": bool(ver["cmd"].strip()) and ver["exit_code"] == 0,
                    "next": draft["next"],
                },
                ts=now,
            )
            row = conn.execute("SELECT * FROM handoffs WHERE id = ?", (hid,)).fetchone()
            assert row is not None
            saved = self.row_to_handoff(row)
            saved["verification_gate"] = gate
            return saved

    def list_handoffs_locked(
        self,
        *,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (("bead_id", bead_id), ("run_id", run_id), ("project", project)):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(
            f"SELECT * FROM handoffs {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",  # nosec B608  # where built from hardcoded column predicates
            params,
        ).fetchall()
        return [self.row_to_handoff(r) for r in rows]

    def list_handoffs(
        self,
        *,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_handoffs_locked(
                bead_id=bead_id,
                run_id=run_id,
                project=project,
                limit=limit,
            )
