"""Runs repository, row mapper, and watchdog helper constants."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import TYPE_CHECKING, Any

from herdr_team.agents import VALID_KEEP_WORKTREE, validate_groups
from herdr_team.core.errors import (
    _BadRequest,
    _clamp_limit,
    _Conflict,
    _parse_bool,
    _parse_int,
    _parse_optional_int,
)
from herdr_team.core.time import _parse_iso, _utc_iso
from herdr_team.herdr import compute_effective_permissions_for_run
from herdr_team.hub import _store_runs_usage
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.identity import (
    IdentityUnresolvedError,
    validate_run_identity,
)
from herdr_team.teams import validate_project_slug

if TYPE_CHECKING:
    from herdr_team.hub.store_leases import LeasesRepo

_TERMINAL_RUN_STATUSES = frozenset({"completed", "aborted", "exited_unreported", "stopped_by_lead"})
_RUN_STATUSES = frozenset(
    {"starting", "running", "completed", "aborted", "exited_unreported", "launch_stalled", "stopped_by_lead"}
)

DEFAULT_CRASH_REARM_COOLDOWN_SEC = 120.0
_UNSET = object()

_STALL_RUN_BOOL_FIELDS = ("stall_notified", "stall_auto_interrupted", "stall_dismissed")
_STALL_RUN_STR_FIELDS = ("stall_reason", "stall_detail")
_STALL_RUN_NULLABLE_STR_FIELDS = ("stall_since", "turn_progressed_at")


def _normalize_run_stall_fields(d: dict[str, Any]) -> None:
    for k in _STALL_RUN_BOOL_FIELDS:
        d[k] = bool(d.get(k, 0))
    for k in _STALL_RUN_STR_FIELDS:
        d.setdefault(k, "")
    for k in _STALL_RUN_NULLABLE_STR_FIELDS:
        d.setdefault(k, None)


def _parse_run_stall_updates(fields: dict[str, Any], updates: dict[str, Any], *, clear_terminal: bool = False) -> None:
    for k in _STALL_RUN_BOOL_FIELDS:
        if k in fields:
            updates[k] = 1 if _parse_bool(fields[k], k) else 0
    for k in _STALL_RUN_STR_FIELDS:
        if k in fields:
            val = fields[k]
            if not isinstance(val, str):
                raise _BadRequest(f"{k}_must_be_string")
            updates[k] = val
    for k in _STALL_RUN_NULLABLE_STR_FIELDS:
        if k in fields:
            val = fields[k]
            if val is not None and not isinstance(val, str):
                raise _BadRequest(f"{k}_must_be_string_or_null")
            updates[k] = val
    if clear_terminal:
        for k in _STALL_RUN_STR_FIELDS:
            updates.setdefault(k, "")
        for k in _STALL_RUN_BOOL_FIELDS:
            updates.setdefault(k, 0)
        updates.setdefault("stall_since", None)


def _dismiss_pending_triage_conn(conn: sqlite3.Connection, run_id: str, reason: str, now: str) -> None:
    if (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'copilot_proposals'").fetchone()
        is None
    ):
        return
    note = f"Run stopped by lead: {reason}" if reason else "Run stopped by lead"
    conn.execute(
        """
        UPDATE copilot_proposals
        SET status = 'dismissed',
            decision_note = CASE WHEN decision_note = '' THEN ? ELSE decision_note END,
            decided_at = COALESCE(decided_at, ?),
            updated_at = ?
        WHERE kind = 'triage' AND run_id = ? AND status = 'pending'
        """,
        (note, now, now, run_id),
    )


def _parse_run_update_fields(fields: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "bead_id",
        "worktree",
        "branch",
        "base_commit",
        "base_branch",
        "terminal",
        "lead_addr",
        "status",
        "outcome",
        "exit_code",
        "hops",
        "max_hops",
        "worktree_kept",
        "worktree_dir_kept",
        "branch_kept",
        "keep_worktree",
        "ended_at",
        "idle_since",
        "notified_idle_turn",
        "notified_blocked_turn",
        "notified_error_turn",
        "notified_request_msg_id",
        "crash_notified",
        "reconciler_added_failed",
        "last_healed_at",
        "working_since",
        "working_notified",
        "last_screen_sig",
        "screen_sig_streak",
        "loop_notified",
        "stop_reason",
    }
    updates: dict[str, Any] = {}
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "bead_id":
            if not isinstance(v, str):
                raise _BadRequest("bead_id_must_be_string")
            updates[k] = v.strip()
        elif k == "lead_addr":
            if not isinstance(v, str):
                raise _BadRequest("lead_addr_must_be_string")
            updates[k] = v.strip()
        elif k == "status":
            if not isinstance(v, str) or v not in _RUN_STATUSES:
                raise _BadRequest(f"invalid_run_status: {v}")
            updates[k] = v
        elif k == "keep_worktree":
            if not isinstance(v, str) or v.strip() not in VALID_KEEP_WORKTREE:
                raise _BadRequest(f"invalid_keep_worktree: {v}")
            updates[k] = v.strip()
        elif k in (
            "worktree_kept",
            "worktree_dir_kept",
            "branch_kept",
            "crash_notified",
            "reconciler_added_failed",
            "working_notified",
            "loop_notified",
        ):
            updates[k] = 1 if _parse_bool(v, k) else 0
        elif k in ("hops", "max_hops", "screen_sig_streak"):
            updates[k] = _parse_int(v, k, minimum=0)
        elif k == "last_screen_sig":
            if not isinstance(v, str):
                raise _BadRequest("last_screen_sig_must_be_string")
            updates[k] = v
        elif k == "exit_code":
            updates[k] = _parse_optional_int(v, k)
        elif k in ("notified_idle_turn", "notified_blocked_turn", "notified_error_turn"):
            if isinstance(v, bool) or not isinstance(v, int):
                raise _BadRequest(f"{k}_must_be_int")
            if v < -1:
                raise _BadRequest(f"{k}_must_be_gte_-1")
            updates[k] = v
        elif k in ("idle_since", "working_since", "last_healed_at"):
            if v is not None and not isinstance(v, str):
                raise _BadRequest(f"{k}_must_be_string_or_null")
            updates[k] = v
        elif k in ("stop_reason", "notified_request_msg_id"):
            if v is not None and not isinstance(v, str):
                raise _BadRequest(f"{k}_must_be_string")
            updates[k] = "" if v is None else v.strip()
        else:
            updates[k] = v
    _parse_run_stall_updates(fields, updates)
    return updates


def _in_crash_cooldown(last_healed_at: Any, at_iso: str, cooldown_sec: float) -> bool:
    if not last_healed_at or cooldown_sec <= 0:
        return False
    try:
        elapsed = (_parse_iso(at_iso) - _parse_iso(str(last_healed_at))).total_seconds()
    except (TypeError, ValueError):
        return False
    return elapsed < cooldown_sec


def row_to_run(row: sqlite3.Row) -> dict[str, Any]:
    """Normalize a sqlite3.Row from the runs table into a JSON-ready dict."""
    d = dict(row)
    d["worktree_kept"] = bool(d["worktree_kept"])
    d["worktree_dir_kept"] = bool(d.get("worktree_dir_kept", d["worktree_kept"]))
    d["branch_kept"] = bool(d.get("branch_kept", bool(d.get("branch")) and d["worktree_kept"]))
    for k in ("is_temp",):
        d[k] = bool(d.get(k, 1))
    for k in ("crash_notified", "reconciler_added_failed", "working_notified", "loop_notified"):
        d[k] = bool(d.get(k, 0))
    d["protocol_refresh_pending"] = bool(d.get("protocol_refresh_pending", 0))
    d["screen_sig_streak"] = int(d.get("screen_sig_streak") or 0)
    for k, default in (
        ("project", ""),
        ("last_turn", 0),
        ("last_osc_status", ""),
        ("idle_since", None),
        ("notified_idle_turn", -1),
        ("notified_blocked_turn", -1),
        ("notified_error_turn", -1),
        ("notified_request_msg_id", ""),
        ("last_healed_at", None),
        ("working_since", None),
        ("last_screen_sig", ""),
        ("identity_state", "canonical"),
        ("harness", ""),
        ("model", ""),
        ("thinking", ""),
        ("stop_reason", ""),
    ):
        d.setdefault(k, default)
    raw_bp = d.get("bypass_permissions")
    d["bypass_permissions"] = None if raw_bp is None else bool(raw_bp)
    raw_eg = d.get("enforce_groups")
    d["enforce_groups"] = None if raw_eg is None else bool(raw_eg)
    raw_gj = d.pop("groups_json", None)
    if raw_gj is None:
        d["groups"] = None
    else:
        try:
            parsed_groups = json.loads(raw_gj)
            d["groups"] = parsed_groups if isinstance(parsed_groups, list) else None
        except (ValueError, TypeError):
            d["groups"] = None
    raw_kw = str(d.get("keep_worktree") or "").strip()
    d["keep_worktree"] = raw_kw if raw_kw in VALID_KEEP_WORKTREE else "on_dirty"
    _normalize_run_stall_fields(d)
    d["effective_permissions"] = compute_effective_permissions_for_run(d)
    return d


class RunsRepo:
    """Composed repository for run intents, queries, updates, and hop accounting."""

    def __init__(self, db: HubDatabase, *, leases: LeasesRepo) -> None:
        self.db = db
        self.leases = leases

    @staticmethod
    def row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        return row_to_run(row)

    @staticmethod
    def row_identity_state(row: sqlite3.Row) -> str:
        return row_identity_state(row)

    def create_run_intent(
        self,
        *,
        bead_id: str = "",
        agent: str,
        machine: str,
        project: str = "",
        repo: str = "",
        worktree: str = "",
        branch: str = "",
        base_commit: str = "",
        base_branch: str = "",
        terminal: str = "",
        lead_addr: str = "",
        max_hops: int = 20,
        max_concurrent_runs: int | None = None,
        worktree_kept: bool | int | None = None,
        worktree_dir_kept: bool | int | None = None,
        branch_kept: bool | int | None = None,
        keep_worktree: str | None = None,
        is_temp: bool = True,
        harness: str = "",
        model: str = "",
        thinking: str = "",
        bypass_permissions: bool | int | None = None,
        groups: list[Any] | None = None,
        enforce_groups: bool | int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        clean_bead = (bead_id or "").strip()
        clean_project = validate_project_slug(project, allow_empty=True)
        validated_groups = None if groups is None else validate_groups(groups, "runs.groups")
        if keep_worktree is None:
            clean_keep_worktree = "on_dirty"
        elif not isinstance(keep_worktree, str) or keep_worktree.strip() not in VALID_KEEP_WORKTREE:
            raise _BadRequest(f"invalid_keep_worktree: {keep_worktree}")
        else:
            clean_keep_worktree = keep_worktree.strip()
        if self.db.strict_identity:
            validate_run_identity(machine, terminal, lead_addr)
        kept_int = (1 if (worktree or clean_bead) else 0) if worktree_kept is None else (1 if worktree_kept else 0)
        dir_kept_int = kept_int if worktree_dir_kept is None else (1 if worktree_dir_kept else 0)
        br_kept_int = (1 if branch.strip() else 0) if branch_kept is None else (1 if branch_kept else 0)
        is_temp_int = 1 if is_temp else 0
        bp_int = None if bypass_permissions is None else (1 if bypass_permissions else 0)
        now = _utc_iso()
        run_id = secrets.token_hex(6)
        with self.db.tx() as conn:
            eff_max = (
                self.db.read_runtime_settings_locked().max_concurrent_runs
                if max_concurrent_runs is None
                else max_concurrent_runs
            )
            if clean_bead:
                dup = conn.execute(
                    "SELECT * FROM runs WHERE bead_id = ? AND status IN ('starting', 'running') LIMIT 1",
                    (clean_bead,),
                ).fetchone()
                if dup is not None:
                    conn.execute("ROLLBACK")
                    return 409, {"detail": "duplicate_active_run", "active_run": row_to_run(dup)}
            if is_temp:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM runs WHERE status IN ('starting', 'running') AND is_temp = 1"
                ).fetchone()
                running_count = int(cnt_row["cnt"]) if cnt_row is not None else 0
                if running_count >= eff_max:
                    conn.execute("ROLLBACK")
                    return 409, {"detail": "max_concurrent_runs", "limit": eff_max, "running": running_count}

            row_data: dict[str, Any] = {
                "id": run_id,
                "bead_id": clean_bead,
                "agent": agent,
                "machine": machine,
                "project": clean_project,
                "repo": repo,
                "worktree": worktree,
                "branch": branch,
                "base_commit": base_commit,
                "base_branch": base_branch,
                "terminal": terminal,
                "lead_addr": lead_addr,
                "status": "starting",
                "outcome": None,
                "exit_code": None,
                "hops": 0,
                "max_hops": max_hops,
                "worktree_kept": kept_int,
                "worktree_dir_kept": dir_kept_int,
                "branch_kept": br_kept_int,
                "keep_worktree": clean_keep_worktree,
                "is_temp": is_temp_int,
                "started_at": now,
                "ended_at": None,
                "updated_at": now,
            }
            if harness or model or thinking or bypass_permissions is not None:
                row_data.update(
                    {
                        "harness": str(harness or "").strip(),
                        "model": str(model or "").strip(),
                        "thinking": str(thinking or "").strip().lower(),
                        "bypass_permissions": bp_int,
                    }
                )
            if validated_groups is not None:
                row_data["groups_json"] = json.dumps(validated_groups)
            if enforce_groups is not None:
                row_data["enforce_groups"] = 1 if enforce_groups else 0
            cols_sql = ", ".join(row_data)
            qs_sql = ", ".join("?" for _ in row_data)
            conn.execute(f"INSERT INTO runs ({cols_sql}) VALUES ({qs_sql})", list(row_data.values()))  # nosec B608  # row_data keys are hardcoded and values are placeholders
            if clean_bead:
                lease_code, lease_payload = self.leases.acquire_bead_lease_conn(
                    conn,
                    bead_id=clean_bead,
                    agent=agent,
                    run_id=run_id,
                    machine=machine,
                    terminal=terminal,
                )
                if lease_code != 200:
                    conn.execute("ROLLBACK")
                    return lease_code, lease_payload
            self.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="run.status",
                payload={
                    "from_status": None,
                    "to_status": "starting",
                    "agent": agent,
                    "bead_id": clean_bead,
                    "machine": machine,
                    "terminal": terminal,
                    "project": clean_project,
                    "is_temp": is_temp,
                },
                ts=now,
            )
            created = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert created is not None
            return 201, row_to_run(created)

    def list_runs_locked(
        self,
        bead_id: str | None = None,
        status: str | None = None,
        machine: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (("bead_id", bead_id), ("status", status), ("machine", machine), ("project", project)):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(f"SELECT * FROM runs {where} ORDER BY started_at DESC LIMIT ?", params).fetchall()  # nosec B608  # where built from hardcoded column predicates
        return attach_repair_metadata(self.db.conn, "runs", [row_to_run(r) for r in rows])

    def list_runs(
        self,
        bead_id: str | None = None,
        status: str | None = None,
        machine: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_runs_locked(
                bead_id=bead_id,
                status=status,
                machine=machine,
                project=project,
                limit=limit,
            )

    def list_active_runs_locked(self) -> list[dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT * FROM runs WHERE status IN ('starting', 'running') ORDER BY started_at ASC"
        ).fetchall()
        return [row_to_run(r) for r in rows]

    def list_active_runs(self) -> list[dict[str, Any]]:
        """Return all runs whose status is starting or running (unbounded)."""
        with self.db.lock:
            return self.list_active_runs_locked()

    def list_exited_unreported_runs(self) -> list[dict[str, Any]]:
        """Return all runs whose status is exited_unreported (unbounded)."""
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM runs WHERE status = 'exited_unreported' ORDER BY started_at ASC"
            ).fetchall()
        return [row_to_run(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            return attach_repair_metadata(self.db.conn, "runs", [row_to_run(row)])[0]

    def update_run(self, run_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        now = _utc_iso()
        has_expected_bead = "expected_bead_id" in fields
        expected_bead_id = ""
        if has_expected_bead:
            raw_expected = fields.get("expected_bead_id")
            if raw_expected is not None:
                if not isinstance(raw_expected, str):
                    raise _BadRequest("expected_bead_id_must_be_string")
                expected_bead_id = raw_expected.strip()
        updates = _parse_run_update_fields(fields)
        with self.db.tx() as conn:
            existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            if has_expected_bead:
                actual_bead = str(existing["bead_id"] or "").strip()
                if actual_bead != expected_bead_id:
                    conn.execute("ROLLBACK")
                    raise _Conflict(f"run_bead_mismatch: expected '{expected_bead_id}', actual '{actual_bead}'")
                new_bead = str(updates.get("bead_id") or "").strip()
                if new_bead and new_bead != actual_bead:
                    if str(existing["status"] or "") not in ("starting", "running"):
                        conn.execute("ROLLBACK")
                        raise _Conflict(f"run_not_active: status '{existing['status']}'")
                    other = conn.execute(
                        "SELECT id FROM runs WHERE id != ? AND bead_id = ? AND status IN ('starting', 'running') LIMIT 1",
                        (run_id, new_bead),
                    ).fetchone()
                    if other is not None:
                        conn.execute("ROLLBACK")
                        raise _Conflict(f"bead_already_bound: '{new_bead}' on run '{other['id']}'")
            if (
                str(existing["status"] or "") in _TERMINAL_RUN_STATUSES
                and "lead_addr" in updates
                and "status" not in updates
                and updates["lead_addr"] != str(existing["lead_addr"] or "").strip()
            ):
                conn.execute("ROLLBACK")
                raise _Conflict(f"run_not_active: status '{existing['status']}'")
            if row_identity_state(existing) == "unresolved" and (
                updates.get("worktree_kept") == 0 or "terminal" in updates or "lead_addr" in updates
            ):
                conn.execute("ROLLBACK")
                raise IdentityUnresolvedError(
                    f"Run '{run_id}' has unresolved identity and cannot be modified or cleaned before repair"
                )
            if self.db.strict_identity and ("terminal" in updates or "lead_addr" in updates):
                eff_term = updates.get("terminal", existing["terminal"])
                eff_lead = updates.get("lead_addr", existing["lead_addr"])
                validate_run_identity(existing["machine"], eff_term, eff_lead)
            if "worktree" in updates and str(updates["worktree"]).strip() and "worktree_dir_kept" not in updates:
                updates["worktree_dir_kept"] = 1
            if "branch" in updates and str(updates["branch"]).strip() and "branch_kept" not in updates:
                updates["branch_kept"] = 1
            if updates.get("worktree_kept") == 0:
                if "worktree_dir_kept" not in updates:
                    updates["worktree_dir_kept"] = 0
                if "branch_kept" not in updates and not str(updates.get("branch", existing["branch"]) or "").strip():
                    updates["branch_kept"] = 0
            if "status" in updates and updates["status"] in _TERMINAL_RUN_STATUSES:
                if "ended_at" not in updates and existing["ended_at"] is None:
                    updates["ended_at"] = now
                _parse_run_stall_updates({}, updates, clear_terminal=True)
            updates["updated_at"] = now
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", list(updates.values()) + [run_id])  # nosec B608  # assignments keys from allowlist

            old_bead = str(existing["bead_id"] or "").strip()
            eff_bead = str(updates.get("bead_id", old_bead) or "").strip()
            eff_status = str(updates.get("status", existing["status"]) or "").strip()
            eff_term = str(updates.get("terminal", existing["terminal"]) or "").strip()

            if eff_status in ("completed", "aborted", "stopped_by_lead"):
                for target_bid in {b for b in (old_bead, eff_bead) if b}:
                    self.leases.release_bead_lease_conn(
                        conn,
                        target_bid,
                        run_id=run_id,
                        status="released",
                        reason=str(updates.get("stop_reason") or updates.get("outcome") or eff_status),
                    )
                if eff_status == "stopped_by_lead":
                    _dismiss_pending_triage_conn(
                        conn, run_id, str(updates.get("stop_reason") or "stopped by lead"), now
                    )
            else:
                if "bead_id" in updates and old_bead and eff_bead != old_bead:
                    self.leases.release_bead_lease_conn(
                        conn,
                        old_bead,
                        run_id=run_id,
                        status="released",
                        reason="unbound",
                    )
                if "bead_id" in updates and eff_bead and eff_bead != old_bead and eff_status in ("starting", "running"):
                    lease_code, _ = self.leases.acquire_bead_lease_conn(
                        conn,
                        bead_id=eff_bead,
                        agent=str(existing["agent"]),
                        run_id=run_id,
                        machine=str(existing["machine"]),
                        terminal=eff_term,
                    )
                    if lease_code != 200:
                        conn.execute("ROLLBACK")
                        raise _Conflict(f"bead_lease_held: '{eff_bead}'")
                elif (
                    "terminal" in updates
                    and eff_bead
                    and eff_term
                    and eff_status in ("starting", "running")
                    and conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bead_leases'"
                    ).fetchone()
                    is not None
                ):
                    conn.execute(
                        """
                        UPDATE bead_leases
                        SET terminal = ?, updated_at = ?
                        WHERE bead_id = ? AND run_id = ? AND status = 'active'
                        """,
                        (eff_term, now, eff_bead, run_id),
                    )

            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            if "status" in updates and str(updates["status"]) != str(existing["status"]):
                self.db.append_run_event_locked(
                    conn,
                    run_id=run_id,
                    kind="run.status",
                    payload={
                        "from_status": str(existing["status"]),
                        "to_status": str(updated["status"]),
                        "outcome": updated["outcome"],
                        "exit_code": updated["exit_code"],
                        "bead_id": str(updated["bead_id"] or ""),
                        "terminal": str(updated["terminal"] or ""),
                    },
                    ts=now,
                )
            return row_to_run(updated)

    def hop_run(self, run_id: str, action: str = "increment") -> tuple[int, dict[str, Any]]:
        if action not in ("increment", "reset"):
            return 400, {"detail": "invalid_action"}
        now = _utc_iso()
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return 404, {"detail": "run_not_found"}
            if row_identity_state(row) == "unresolved":
                conn.execute("ROLLBACK")
                return 409, {"detail": "identity_unresolved", "error": "identity_unresolved", "run_id": run_id}

            if action == "reset":
                new_hops = 0
            else:
                new_hops = int(row["hops"]) + 1
                max_hops = int(row["max_hops"])
                if max_hops > 0 and new_hops > max_hops:
                    conn.execute("ROLLBACK")
                    return 409, {
                        "detail": "max_hops_exceeded",
                        "run_id": run_id,
                        "hops": int(row["hops"]),
                        "max_hops": max_hops,
                    }

            conn.execute("UPDATE runs SET hops = ?, updated_at = ? WHERE id = ?", (new_hops, now, run_id))
            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            return 200, row_to_run(updated)

    def stop_run(
        self,
        run_id: str,
        *,
        reason: str = "",
        exit_code: int | None = None,
        ended_at: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Mark a run as intentionally stopped by lead (`stopped_by_lead`) with an optional reason."""
        clean_reason = (reason or "").strip()
        now = _utc_iso()
        eff_ended_at = (ended_at or "").strip() or now
        with self.db.tx() as conn:
            existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return 404, {"detail": "run_not_found"}
            prev_status = str(existing["status"] or "")
            if prev_status == "completed":
                conn.execute("ROLLBACK")
                return 409, {"detail": "run_already_completed", "run": row_to_run(existing)}
            eff_reason = clean_reason or str(existing["stop_reason"] or "").strip() or "stopped by lead"
            eff_exit_code = existing["exit_code"] if exit_code is None else exit_code
            updates: dict[str, Any] = {
                "status": "stopped_by_lead",
                "outcome": "stopped_by_lead",
                "stop_reason": eff_reason,
                "exit_code": eff_exit_code,
                "ended_at": existing["ended_at"] or eff_ended_at,
                "updated_at": now,
            }
            _parse_run_stall_updates({}, updates, clear_terminal=True)
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", list(updates.values()) + [run_id])  # nosec B608  # hardcoded keys
            bead_id = str(existing["bead_id"] or "").strip()
            if bead_id:
                self.leases.release_bead_lease_conn(
                    conn,
                    bead_id,
                    run_id=run_id,
                    status="released",
                    reason=f"stopped_by_lead:{eff_reason}" if eff_reason else "stopped_by_lead",
                )
            _dismiss_pending_triage_conn(conn, run_id, eff_reason, now)
            updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert updated is not None
            if prev_status != "stopped_by_lead":
                self.db.append_run_event_locked(
                    conn,
                    run_id=run_id,
                    kind="run.status",
                    payload={
                        "from_status": prev_status,
                        "to_status": "stopped_by_lead",
                        "outcome": "stopped_by_lead",
                        "stop_reason": eff_reason,
                        "exit_code": updated["exit_code"],
                        "bead_id": bead_id,
                        "terminal": str(updated["terminal"] or ""),
                    },
                    ts=now,
                )
            return 200, row_to_run(updated)

    def list_runs_by_terminal_suffix_conn(
        self,
        conn: sqlite3.Connection,
        addr: str,
        bare_id: str,
    ) -> list[dict[str, Any]]:
        """Return compact run records matching exact terminal or bare suffix using an open connection."""
        rows = conn.execute(
            "SELECT id, machine, terminal, status, identity_state "
            "FROM runs "
            "WHERE terminal = ? OR substr(terminal, instr(terminal, '/') + 1) = ?",
            (addr, bare_id),
        ).fetchall()
        return [
            {
                "id": str(row["id"]),
                "machine": str(row["machine"] or ""),
                "terminal": str(row["terminal"] or ""),
                "status": str(row["status"] or ""),
                "identity_state": row_identity_state(row),
            }
            for row in rows
        ]

    def list_runs_by_terminal_suffix(self, addr: str, bare_id: str) -> list[dict[str, Any]]:
        """Return compact run records matching exact terminal or bare suffix."""
        with self.db.lock:
            return self.list_runs_by_terminal_suffix_conn(self.db.conn, addr, bare_id)

    record_run_usage = _store_runs_usage.record_run_usage
    seed_resumed_run_watermarks = _store_runs_usage.seed_resumed_run_watermarks
    ack_protocol_refresh = _store_runs_usage.ack_protocol_refresh


__all__ = [
    "DEFAULT_CRASH_REARM_COOLDOWN_SEC",
    "_UNSET",
    "RunsRepo",
    "_in_crash_cooldown",
    "_normalize_run_stall_fields",
    "_parse_run_stall_updates",
    "row_identity_state",
    "row_to_run",
]
