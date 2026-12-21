"""Serialized per-repo worktree merge queue repository."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from herdr_team._worktree_merge import validate_merge_branch
from herdr_team._worktree_probe import WorktreeError, normalize_worktree_path
from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase
from herdr_team.teams import validate_project_slug

_MERGE_QUEUE_STATUSES = frozenset({"queued", "processing", "merged", "bounced", "cancelled"})
_MERGE_QUEUE_PHASES = frozenset({"queued", "rebasing", "verifying", "merging", "merged", "bounced", "cancelled"})


def compute_merge_repo_key(repo: str, machine: str = "") -> str:
    """Compute a normalized per-repo serialization key."""
    norm_repo = normalize_worktree_path(repo)
    clean_mach = (machine or "").strip()
    if clean_mach and clean_mach != "local":
        return f"{clean_mach}::{norm_repo}"
    return norm_repo


class MergeQueueRepo:
    """Composed repository for FIFO worktree merge queue with per-repo serialization."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_merge_queue_item(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            conflict_files = json.loads(d.get("conflict_files_json") or "[]")
            if not isinstance(conflict_files, list):
                conflict_files = []
        except (ValueError, TypeError):
            conflict_files = []
        return {
            "id": str(d["id"]),
            "repo": str(d["repo"]),
            "repo_key": str(d["repo_key"]),
            "machine": str(d.get("machine") or ""),
            "run_id": str(d.get("run_id") or ""),
            "bead_id": str(d.get("bead_id") or ""),
            "agent": str(d.get("agent") or ""),
            "terminal": str(d.get("terminal") or ""),
            "lead_addr": str(d.get("lead_addr") or ""),
            "project": str(d.get("project") or ""),
            "branch": str(d["branch"]),
            "base_branch": str(d.get("base_branch") or "main"),
            "require_checked_out_base": bool(d.get("require_checked_out_base", 0)),
            "worktree": str(d.get("worktree") or ""),
            "verify_cmd": str(d.get("verify_cmd") or ""),
            "allow_unverified": bool(d.get("allow_unverified", 0)),
            "close_on_merge": bool(d.get("close_on_merge", 0)),
            "yes": bool(d.get("yes", 0)),
            "status": str(d.get("status") or "queued"),
            "phase": str(d.get("phase") or "queued"),
            "attempt": int(d.get("attempt") or 0),
            "max_attempts": int(d.get("max_attempts") or 3),
            "merge_commit": str(d.get("merge_commit") or ""),
            "rebased_commit": str(d.get("rebased_commit") or ""),
            "error_code": str(d.get("error_code") or ""),
            "error": str(d.get("error") or ""),
            "output_excerpt": str(d.get("output_excerpt") or ""),
            "conflict_files": [str(x) for x in conflict_files],
            "worktree_not_synced": bool(d.get("worktree_not_synced", 0)),
            "bounced_to": str(d.get("bounced_to") or ""),
            "bounced_msg_id": str(d.get("bounced_msg_id") or ""),
            "identity_state": str(d.get("identity_state") or "canonical"),
            "created_at": str(d.get("created_at") or ""),
            "updated_at": str(d.get("updated_at") or ""),
            "started_at": d.get("started_at"),
            "completed_at": d.get("completed_at"),
        }

    @staticmethod
    def _find_active_duplicate_locked(
        conn: sqlite3.Connection,
        *,
        repo_key: str,
        branch: str,
        bead_id: str,
        exclude_id: str = "",
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT * FROM merge_queue
            WHERE status IN ('queued', 'processing')
              AND (? = '' OR id != ?)
              AND (
                (repo_key = ? AND branch = ?)
                OR (? != '' AND bead_id = ?)
              )
            ORDER BY created_at ASC, rowid ASC
            LIMIT 1
            """,
            (exclude_id, exclude_id, repo_key, branch, bead_id, bead_id),
        ).fetchone()

    def enqueue_merge_queue_item(
        self,
        *,
        repo: str,
        branch: str,
        base_branch: str = "main",
        require_checked_out_base: bool = False,
        worktree: str = "",
        machine: str = "",
        run_id: str = "",
        bead_id: str = "",
        agent: str = "",
        terminal: str = "",
        lead_addr: str = "",
        project: str = "",
        verify_cmd: str = "",
        allow_unverified: bool = False,
        close_on_merge: bool = False,
        yes: bool = False,
        max_attempts: int = 3,
    ) -> tuple[int, dict[str, Any]]:
        clean_repo = (repo or "").strip()
        if not clean_repo:
            raise _BadRequest("repo_required")
        try:
            clean_branch = validate_merge_branch(branch)
            clean_base = validate_merge_branch((base_branch or "").strip() or "main")
        except WorktreeError as exc:
            raise _BadRequest(str(exc)) from exc
        try:
            clean_project = validate_project_slug(project, allow_empty=True)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc

        clean_machine = (machine or "").strip()
        repo_key = compute_merge_repo_key(clean_repo, clean_machine)
        clean_run_id = (run_id or "").strip()
        clean_bead_id = (bead_id or "").strip()
        clean_agent = (agent or "").strip()
        clean_terminal = (terminal or "").strip()
        clean_lead = (lead_addr or "").strip()
        clean_wt = (worktree or "").strip()
        clean_verify = (verify_cmd or "").strip()
        eff_max_attempts = max(1, min(10, int(max_attempts)))

        now = _utc_iso()
        item_id = secrets.token_hex(6)
        with self.db.tx(bump_revision=False) as conn:
            dup_row = self._find_active_duplicate_locked(
                conn,
                repo_key=repo_key,
                branch=clean_branch,
                bead_id=clean_bead_id,
            )
            if dup_row is not None:
                return 409, {
                    "detail": "merge_already_queued",
                    "existing": self._row_to_merge_queue_item(dup_row),
                }

            conn.execute(
                """
                INSERT INTO merge_queue (
                    id, repo, repo_key, machine, run_id, bead_id, agent, terminal,
                    lead_addr, project, branch, base_branch, require_checked_out_base, worktree, verify_cmd,
                    allow_unverified, close_on_merge, yes, status, phase, attempt, max_attempts,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_repo,
                    repo_key,
                    clean_machine,
                    clean_run_id,
                    clean_bead_id,
                    clean_agent,
                    clean_terminal,
                    clean_lead,
                    clean_project,
                    clean_branch,
                    clean_base,
                    1 if require_checked_out_base else 0,
                    clean_wt,
                    clean_verify,
                    1 if allow_unverified else 0,
                    1 if close_on_merge else 0,
                    1 if yes else 0,
                    eff_max_attempts,
                    now,
                    now,
                ),
            )
            self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            assert row is not None
            return 201, self._row_to_merge_queue_item(row)

    def get_merge_queue_item(self, item_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM merge_queue WHERE id = ?",
                (item_id,),
            ).fetchone()
        return self._row_to_merge_queue_item(row) if row is not None else None

    def list_merge_queue(
        self,
        *,
        repo: str | None = None,
        repo_key: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if repo_key:
            clauses.append("repo_key = ?")
            params.append(repo_key.strip())
        elif repo:
            norm = normalize_worktree_path(repo)
            clauses.append("(repo = ? OR repo_key = ? OR repo_key LIKE ?)")
            params.extend([repo.strip(), norm, f"%::{norm}"])
        if status:
            clean_st = status.strip().lower()
            if clean_st not in _MERGE_QUEUE_STATUSES:
                raise _BadRequest(f"invalid_merge_queue_status: {status}")
            clauses.append("status = ?")
            params.append(clean_st)
        if bead_id:
            clauses.append("bead_id = ?")
            params.append(bead_id.strip())
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(_clamp_limit(limit))
        with self.db.lock:
            rows = self.db.conn.execute(
                f"SELECT * FROM merge_queue {where} ORDER BY created_at ASC, rowid ASC LIMIT ?",  # nosec B608
                params,
            ).fetchall()
        return [self._row_to_merge_queue_item(r) for r in rows]

    def list_merge_queue_snapshot_locked(self, *, limit: int = 200) -> list[dict[str, Any]]:
        eff_limit = _clamp_limit(limit)
        active_rows = self.db.conn.execute(
            """
            SELECT * FROM merge_queue
            WHERE status IN ('queued', 'processing')
            ORDER BY created_at ASC, rowid ASC
            """
        ).fetchall()
        seen = {str(r["id"]) for r in active_rows}
        recent_rows = self.db.conn.execute(
            """
            SELECT * FROM merge_queue
            WHERE status NOT IN ('queued', 'processing')
            ORDER BY updated_at DESC, rowid DESC
            LIMIT ?
            """,
            (eff_limit,),
        ).fetchall()
        out = [self._row_to_merge_queue_item(r) for r in active_rows]
        for r in recent_rows:
            if str(r["id"]) not in seen:
                out.append(self._row_to_merge_queue_item(r))
        return out

    def has_queued_merge_work(self) -> bool:
        with self.db.lock:
            row = self.db.conn.execute("SELECT 1 FROM merge_queue WHERE status = 'queued' LIMIT 1").fetchone()
        return row is not None

    def list_ready_merge_repo_keys(self) -> list[str]:
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT DISTINCT q.repo_key
                FROM merge_queue q
                WHERE q.status = 'queued'
                  AND NOT EXISTS (
                      SELECT 1 FROM merge_queue p
                      WHERE p.repo_key = q.repo_key AND p.status = 'processing'
                  )
                ORDER BY q.created_at ASC, q.rowid ASC
                """
            ).fetchall()
        return [str(r["repo_key"]) for r in rows]

    def claim_next_merge_queue_item(
        self,
        *,
        repo_key: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically claim the next FIFO queued item whose repo has no active merge."""
        now = _utc_iso()
        claim_token = secrets.token_hex(8)
        with self.db.tx(bump_revision=False) as conn:
            if repo_key:
                busy = conn.execute(
                    "SELECT 1 FROM merge_queue WHERE repo_key = ? AND status = 'processing' LIMIT 1",
                    (repo_key,),
                ).fetchone()
                if busy is not None:
                    return "repo_busy", None
                row = conn.execute(
                    """
                    SELECT * FROM merge_queue
                    WHERE repo_key = ? AND status = 'queued'
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT 1
                    """,
                    (repo_key,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM merge_queue q
                    WHERE q.status = 'queued'
                      AND NOT EXISTS (
                          SELECT 1 FROM merge_queue p
                          WHERE p.repo_key = q.repo_key AND p.status = 'processing'
                      )
                    ORDER BY q.created_at ASC, q.rowid ASC
                    LIMIT 1
                    """
                ).fetchone()
            if row is None:
                return "empty", None

            item_id = str(row["id"])
            return self._mark_merge_queue_item_processing(conn, item_id, claim_token, now)

    def claim_specific_merge_queue_item(
        self,
        item_id: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically claim one specific queued item if its repo is idle."""
        now = _utc_iso()
        claim_token = secrets.token_hex(8)
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute(
                "SELECT * FROM merge_queue WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                return "not_found", None
            status = str(row["status"] or "")
            if status != "queued":
                return f"invalid_status:{status}", self._row_to_merge_queue_item(row)
            repo_key = str(row["repo_key"])
            busy = conn.execute(
                """
                SELECT 1 FROM merge_queue
                WHERE repo_key = ? AND status = 'processing' AND id != ?
                LIMIT 1
                """,
                (repo_key, item_id),
            ).fetchone()
            if busy is not None:
                return "repo_busy", self._row_to_merge_queue_item(row)
            return self._mark_merge_queue_item_processing(conn, item_id, claim_token, now)

    def _mark_merge_queue_item_processing(
        self, conn: sqlite3.Connection, item_id: str, claim_token: str, now: str
    ) -> tuple[str, dict[str, Any] | None]:
        cur = conn.execute(
            """
            UPDATE merge_queue
            SET status = 'processing',
                phase = 'rebasing',
                attempt = attempt + 1,
                claim_token = ?,
                claimed_at = ?,
                started_at = COALESCE(started_at, ?),
                updated_at = ?,
                error_code = '',
                error = '',
                output_excerpt = '',
                conflict_files_json = '[]',
                worktree_not_synced = 0
            WHERE id = ? AND status = 'queued'
            """,
            (claim_token, now, now, now, item_id),
        )
        if cur.rowcount == 0:
            return "busy", None
        self.db.advance_revision_locked()
        updated = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
        assert updated is not None
        item = self._row_to_merge_queue_item(updated)
        item["_claim_token"] = claim_token
        return "ok", item

    def update_merge_queue_phase(
        self,
        item_id: str,
        *,
        claim_token: str,
        phase: str,
        rebased_commit: str | None = None,
    ) -> dict[str, Any] | None:
        if phase not in _MERGE_QUEUE_PHASES:
            raise _BadRequest(f"invalid_merge_queue_phase: {phase}")
        now = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            sets = ["phase = ?", "updated_at = ?"]
            params: list[Any] = [phase, now]
            if rebased_commit is not None:
                sets.append("rebased_commit = ?")
                params.append(str(rebased_commit))
            params.extend([item_id, claim_token])
            cur = conn.execute(
                f"UPDATE merge_queue SET {', '.join(sets)} WHERE id = ? AND status = 'processing' AND claim_token = ?",  # nosec B608
                params,
            )
            if cur.rowcount == 0:
                return None
            self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_merge_queue_item(row) if row is not None else None

    def finish_merge_queue_item(
        self,
        item_id: str,
        *,
        claim_token: str,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        new_status = str(fields.get("status") or "").strip().lower()
        if new_status not in _MERGE_QUEUE_STATUSES:
            raise _BadRequest(f"invalid_merge_queue_status: {new_status}")
        new_phase = str(fields.get("phase") or new_status).strip().lower()
        if new_phase not in _MERGE_QUEUE_PHASES:
            raise _BadRequest(f"invalid_merge_queue_phase: {new_phase}")
        now = _utc_iso()
        conflict_files = fields.get("conflict_files")
        conflict_json = json.dumps(list(conflict_files) if isinstance(conflict_files, (list, tuple)) else [])
        completed_at = fields.get("completed_at")
        if completed_at is None and new_status in ("merged", "bounced", "cancelled"):
            completed_at = now
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute(
                """
                UPDATE merge_queue
                SET status = ?,
                    phase = ?,
                    merge_commit = ?,
                    rebased_commit = CASE WHEN ? != '' THEN ? ELSE rebased_commit END,
                    error_code = ?,
                    error = ?,
                    output_excerpt = ?,
                    conflict_files_json = ?,
                    worktree_not_synced = ?,
                    bounced_to = ?,
                    bounced_msg_id = ?,
                    claim_token = '',
                    claimed_at = NULL,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'processing' AND claim_token = ?
                """,
                (
                    new_status,
                    new_phase,
                    str(fields.get("merge_commit") or ""),
                    str(fields.get("rebased_commit") or ""),
                    str(fields.get("rebased_commit") or ""),
                    str(fields.get("error_code") or ""),
                    str(fields.get("error") or ""),
                    str(fields.get("output_excerpt") or ""),
                    conflict_json,
                    1 if fields.get("worktree_not_synced") else 0,
                    str(fields.get("bounced_to") or ""),
                    str(fields.get("bounced_msg_id") or ""),
                    completed_at,
                    now,
                    item_id,
                    claim_token,
                ),
            )
            if cur.rowcount == 0:
                return None
            self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_merge_queue_item(row) if row is not None else None

    def retry_merge_queue_item(
        self,
        item_id: str,
        *,
        verify_cmd: str | None = None,
        allow_unverified: bool | None = None,
    ) -> tuple[int, dict[str, Any]]:
        now = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                return 404, {"detail": "merge_queue_item_not_found"}
            cur_status = str(row["status"] or "")
            if cur_status not in ("bounced", "cancelled"):
                return 409, {
                    "detail": f"cannot_retry_status:{cur_status}",
                    "item": self._row_to_merge_queue_item(row),
                }
            dup_row = self._find_active_duplicate_locked(
                conn,
                repo_key=str(row["repo_key"]),
                branch=str(row["branch"]),
                bead_id=str(row["bead_id"] or ""),
                exclude_id=item_id,
            )
            if dup_row is not None:
                return 409, {
                    "detail": "merge_already_queued",
                    "existing": self._row_to_merge_queue_item(dup_row),
                }
            eff_verify = row["verify_cmd"] if verify_cmd is None else str(verify_cmd).strip()
            eff_allow = row["allow_unverified"] if allow_unverified is None else (1 if allow_unverified else 0)
            conn.execute(
                """
                UPDATE merge_queue
                SET status = 'queued',
                    phase = 'queued',
                    verify_cmd = ?,
                    allow_unverified = ?,
                    error_code = '',
                    error = '',
                    output_excerpt = '',
                    conflict_files_json = '[]',
                    worktree_not_synced = 0,
                    bounced_to = '',
                    bounced_msg_id = '',
                    claim_token = '',
                    claimed_at = NULL,
                    completed_at = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (eff_verify, eff_allow, now, item_id),
            )
            self.db.advance_revision_locked()
            updated = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            assert updated is not None
            return 200, self._row_to_merge_queue_item(updated)

    def cancel_merge_queue_item(self, item_id: str) -> tuple[int, dict[str, Any]]:
        now = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                return 404, {"detail": "merge_queue_item_not_found"}
            cur_status = str(row["status"] or "")
            if cur_status == "processing":
                return 409, {
                    "detail": "merge_in_progress",
                    "item": self._row_to_merge_queue_item(row),
                }
            if cur_status == "merged":
                return 409, {
                    "detail": "already_merged",
                    "item": self._row_to_merge_queue_item(row),
                }
            if cur_status == "cancelled":
                return 200, self._row_to_merge_queue_item(row)
            conn.execute(
                """
                UPDATE merge_queue
                SET status = 'cancelled',
                    phase = 'cancelled',
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, item_id),
            )
            self.db.advance_revision_locked()
            updated = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (item_id,)).fetchone()
            assert updated is not None
            return 200, self._row_to_merge_queue_item(updated)

    def recover_orphaned_merge_queue_items(self) -> list[dict[str, Any]]:
        """Reset any `processing` merge_queue rows orphaned by a hub restart back to `queued`."""
        now = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            rows = conn.execute(
                "SELECT * FROM merge_queue WHERE status = 'processing' ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
            if not rows:
                return []
            ids = [str(r["id"]) for r in rows]
            conn.execute(
                """
                UPDATE merge_queue
                SET status = 'queued',
                    phase = 'queued',
                    claim_token = '',
                    claimed_at = NULL,
                    updated_at = ?
                WHERE status = 'processing'
                """,
                (now,),
            )
            self.db.advance_revision_locked()
            recovered = conn.execute(
                f"SELECT * FROM merge_queue WHERE id IN ({','.join('?' for _ in ids)})",  # nosec B608
                ids,
            ).fetchall()
            return [self._row_to_merge_queue_item(r) for r in recovered]

    def _merge_repo_verify_cmds_locked(self, updates: dict[str, Any]) -> dict[str, str]:
        if not isinstance(updates, dict):
            raise _BadRequest("repo_verify_cmds_must_be_object")
        cur = dict(self.db.read_runtime_settings_locked().repo_verify_cmds)
        for raw_key, raw_cmd in updates.items():
            if not isinstance(raw_key, str) or not raw_key.strip():
                raise _BadRequest("repo_verify_cmds_keys_must_be_non_empty_strings")
            clean_key = raw_key.strip()
            norm_key = "default" if clean_key == "default" else normalize_worktree_path(clean_key)
            if raw_cmd is None or (isinstance(raw_cmd, str) and not raw_cmd.strip()):
                cur.pop(norm_key, None)
                cur.pop(clean_key, None)
            elif isinstance(raw_cmd, str):
                cur[norm_key] = raw_cmd.strip()
            else:
                raise _BadRequest(f"repo_verify_cmds[{clean_key}]_must_be_string_or_null")
        return cur

    def write_repo_verify_cmds_locked(
        self,
        conn: sqlite3.Connection,
        updates: dict[str, Any],
        now: str,
    ) -> dict[str, str]:
        clean = self._merge_repo_verify_cmds_locked(updates)
        conn.execute(
            """
            INSERT INTO hub_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            ("repo_verify_cmds_json", json.dumps(clean), now),
        )
        return clean

    def set_repo_verify_cmds(self, updates: dict[str, Any]) -> dict[str, str]:
        now = _utc_iso()
        with self.db.tx() as conn:
            return self.write_repo_verify_cmds_locked(conn, updates, now)

    def _merge_repo_main_branches_locked(self, updates: dict[str, Any]) -> dict[str, str]:
        if not isinstance(updates, dict):
            raise _BadRequest("repo_main_branches_must_be_object")
        cur = dict(self.db.read_runtime_settings_locked().repo_main_branches)
        for raw_key, raw_branch in updates.items():
            if not isinstance(raw_key, str) or not raw_key.strip():
                raise _BadRequest("repo_main_branches_keys_must_be_non_empty_strings")
            clean_key = raw_key.strip()
            norm_key = "default" if clean_key == "default" else normalize_worktree_path(clean_key)
            if raw_branch is None or (isinstance(raw_branch, str) and not raw_branch.strip()):
                cur.pop(norm_key, None)
                cur.pop(clean_key, None)
            elif isinstance(raw_branch, str):
                cur[norm_key] = raw_branch.strip()
            else:
                raise _BadRequest(f"repo_main_branches[{clean_key}]_must_be_string_or_null")
        return cur

    def write_repo_main_branches_locked(
        self,
        conn: sqlite3.Connection,
        updates: dict[str, Any],
        now: str,
    ) -> dict[str, str]:
        clean = self._merge_repo_main_branches_locked(updates)
        conn.execute(
            """
            INSERT INTO hub_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            ("repo_main_branches_json", json.dumps(clean), now),
        )
        return clean

    def set_repo_main_branches(self, updates: dict[str, Any]) -> dict[str, str]:
        now = _utc_iso()
        with self.db.tx() as conn:
            return self.write_repo_main_branches_locked(conn, updates, now)
