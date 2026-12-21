"""Conditional workflow chains and chain_runs repository."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from herdr_team.chains import (
    resolve_next_chain_step,
    validate_chain_steps,
    validate_trigger_event,
)
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase
from herdr_team.identity import IdentityUnresolvedError, validate_durable_machine
from herdr_team.teams import validate_project_slug

_CHAIN_RUN_STATUSES = frozenset({"running", "completed", "escalated", "halted", "failed", "stopped"})


class ChainsRepo:
    """Composed repository for conditional workflow chains and chain run execution state."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_chain(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            steps = json.loads(d.pop("steps_json", "[]") or "[]")
            if not isinstance(steps, list):
                steps = []
        except ValueError:
            steps = []
        return {
            "id": str(d["id"]),
            "name": str(d["name"]),
            "enabled": bool(d.get("enabled", 1)),
            "trigger_event": str(d.get("trigger_event") or "bead.review"),
            "project": str(d.get("project") or ""),
            "machine": str(d.get("machine") or ""),
            "repo": str(d.get("repo") or ""),
            "max_hops": int(d.get("max_hops") or 5),
            "max_cycles": int(d.get("max_cycles") or 2),
            "steps": steps,
            "identity_state": str(d.get("identity_state") or "canonical"),
            "created_at": str(d["created_at"]),
            "updated_at": str(d["updated_at"]),
        }

    @staticmethod
    def _row_to_chain_run(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            visits = json.loads(d.pop("step_visits_json", "{}") or "{}")
            if not isinstance(visits, dict):
                visits = {}
        except ValueError:
            visits = {}
        try:
            history = json.loads(d.pop("history_json", "[]") or "[]")
            if not isinstance(history, list):
                history = []
        except ValueError:
            history = []
        return {
            "id": str(d["id"]),
            "chain_id": str(d["chain_id"]),
            "chain_name": str(d.get("chain_name") or ""),
            "bead_id": str(d.get("bead_id") or ""),
            "project": str(d.get("project") or ""),
            "branch": str(d.get("branch") or ""),
            "repo": str(d.get("repo") or ""),
            "status": str(d.get("status") or "running"),
            "current_step_id": str(d.get("current_step_id") or ""),
            "current_run_id": str(d.get("current_run_id") or ""),
            "hops": int(d.get("hops") or 0),
            "max_hops": int(d.get("max_hops") or 5),
            "max_cycles": int(d.get("max_cycles") or 2),
            "step_visits": visits,
            "history": history,
            "error": str(d.get("error") or ""),
            "identity_state": str(d.get("identity_state") or "canonical"),
            "started_at": str(d["started_at"]),
            "ended_at": d.get("ended_at"),
            "updated_at": str(d["updated_at"]),
        }

    def list_chains_locked(self) -> list[dict[str, Any]]:
        has_tbl = self.db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chains'").fetchone()
        if has_tbl is None:
            return []
        rows = self.db.conn.execute("SELECT * FROM chains ORDER BY created_at DESC").fetchall()
        return [self._row_to_chain(r) for r in rows]

    def list_chains(self) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_chains_locked()

    def get_chain(self, cid: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM chains WHERE id = ?", (cid,)).fetchone()
        return self._row_to_chain(row) if row is not None else None

    def create_chain(
        self,
        *,
        name: str,
        steps: Any,
        trigger_event: str = "bead.review",
        project: str = "",
        machine: str = "",
        repo: str = "",
        max_hops: int = 5,
        max_cycles: int = 2,
        enabled: bool = True,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise _BadRequest("name is required")
        clean_trigger = validate_trigger_event(trigger_event)
        try:
            clean_project = validate_project_slug(project or "", allow_empty=True)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        clean_machine = (machine or "").strip()
        strict = bool(self.db.strict_identity)
        if strict and clean_machine:
            clean_machine = validate_durable_machine(clean_machine, field_name="chains.machine")
        eff_hops = _parse_int(max_hops, "max_hops", default=5, minimum=1)
        if eff_hops > 50:
            raise _BadRequest("max_hops_must_be_lte_50")
        eff_cycles = _parse_int(max_cycles, "max_cycles", default=2, minimum=1)
        if eff_cycles > 20:
            raise _BadRequest("max_cycles_must_be_lte_20")
        eff_enabled = _parse_bool(enabled, "enabled", default=True)
        norm_steps = validate_chain_steps(steps, strict_identity=strict)

        cid = secrets.token_hex(6)
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO chains (
                    id, name, enabled, trigger_event, project, machine, repo,
                    max_hops, max_cycles, steps_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    clean_name,
                    1 if eff_enabled else 0,
                    clean_trigger,
                    clean_project,
                    clean_machine,
                    (repo or "").strip(),
                    eff_hops,
                    eff_cycles,
                    json.dumps(norm_steps),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM chains WHERE id = ?", (cid,)).fetchone()
            assert row is not None
            return self._row_to_chain(row)

    def update_chain(self, cid: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name",
            "enabled",
            "trigger_event",
            "project",
            "machine",
            "repo",
            "max_hops",
            "max_cycles",
            "steps",
        }
        strict = bool(self.db.strict_identity)
        raw_updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "enabled":
                raw_updates[k] = 1 if _parse_bool(v, "enabled") else 0
            elif k == "max_hops":
                val = _parse_int(v, "max_hops", minimum=1)
                if val > 50:
                    raise _BadRequest("max_hops_must_be_lte_50")
                raw_updates[k] = val
            elif k == "max_cycles":
                val = _parse_int(v, "max_cycles", minimum=1)
                if val > 20:
                    raise _BadRequest("max_cycles_must_be_lte_20")
                raw_updates[k] = val
            elif k == "trigger_event":
                raw_updates[k] = validate_trigger_event(v)
            elif k == "steps":
                raw_updates["steps_json"] = json.dumps(validate_chain_steps(v, strict_identity=strict))
            elif k == "project":
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest("project_must_be_string")
                else:
                    try:
                        raw_updates[k] = validate_project_slug(v, allow_empty=True)
                    except ValueError as exc:
                        raise _BadRequest(str(exc)) from exc
            else:
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest(f"{k}_must_be_string")
                else:
                    raw_updates[k] = v.strip()

        if strict and "machine" in raw_updates and raw_updates["machine"]:
            raw_updates["machine"] = validate_durable_machine(
                raw_updates["machine"],
                field_name="chains.machine",
            )

        now = _utc_iso()
        with self.db.tx() as conn:
            existing = conn.execute("SELECT * FROM chains WHERE id = ?", (cid,)).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            ex = dict(existing)
            if str(ex.get("identity_state") or "canonical") == "unresolved" and "machine" in raw_updates:
                conn.execute("ROLLBACK")
                raise IdentityUnresolvedError(
                    f"Chain '{cid}' has unresolved identity and must be repaired before modifying machine"
                )
            if "name" in raw_updates and not str(raw_updates["name"]).strip():
                raise _BadRequest("name must be non-empty")
            updates = dict(raw_updates)
            updates["updated_at"] = now
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE chains SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [cid],
            )
            updated = conn.execute("SELECT * FROM chains WHERE id = ?", (cid,)).fetchone()
            assert updated is not None
            return self._row_to_chain(updated)

    def delete_chain(self, cid: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM chains WHERE id = ?", (cid,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    def list_matching_chains(
        self,
        *,
        trigger_event: str,
        project: str = "",
    ) -> list[dict[str, Any]]:
        clean_proj = (project or "").strip()
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT * FROM chains
                WHERE enabled = 1
                  AND identity_state = 'canonical'
                  AND trigger_event = ?
                ORDER BY created_at ASC
                """,
                (trigger_event,),
            ).fetchall()
        matched: list[dict[str, Any]] = []
        for row in rows:
            chain = self._row_to_chain(row)
            c_proj = str(chain.get("project") or "").strip()
            if c_proj and c_proj != clean_proj:
                continue
            matched.append(chain)
        return matched

    def list_chain_runs_locked(
        self,
        *,
        chain_id: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        has_tbl = self.db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chain_runs'"
        ).fetchone()
        if has_tbl is None:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if chain_id:
            clauses.append("chain_id = ?")
            params.append(chain_id)
        if bead_id:
            clauses.append("bead_id = ?")
            params.append(bead_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM chain_runs {where} ORDER BY started_at DESC LIMIT ?"  # nosec B608  # where built from constant predicates
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_chain_run(r) for r in rows]

    def list_chain_runs(
        self,
        *,
        chain_id: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_chain_runs_locked(
                chain_id=chain_id,
                bead_id=bead_id,
                status=status,
                limit=limit,
            )

    def get_chain_run(self, cr_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone()
        return self._row_to_chain_run(row) if row is not None else None

    def list_active_chain_runs_for_bead(self, bead_id: str) -> list[dict[str, Any]]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM chain_runs WHERE bead_id = ? AND status = 'running' ORDER BY started_at ASC",
                (bead_id,),
            ).fetchall()
        return [self._row_to_chain_run(r) for r in rows]

    def chain_run_seen_source_run(self, chain_id: str, bead_id: str, run_id: str) -> bool:
        if not run_id:
            return False
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT history_json FROM chain_runs WHERE chain_id = ? AND bead_id = ?",
                (chain_id, bead_id),
            ).fetchall()
        for r in rows:
            try:
                hist = json.loads(r["history_json"] or "[]")
            except ValueError:
                continue
            for item in hist:
                if isinstance(item, dict) and str(item.get("run_id") or "") == run_id:
                    return True
        return False

    def start_chain_run(
        self,
        chain_id: str,
        *,
        bead_id: str = "",
        project: str = "",
        branch: str = "",
        repo: str = "",
        source_run_id: str = "",
        outcome: str = "",
    ) -> dict[str, Any] | None:
        now = _utc_iso()
        cr_id = secrets.token_hex(6)
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return None
            chain = self._row_to_chain(row)
            steps = chain.get("steps") or []
            if not steps:
                conn.execute("ROLLBACK")
                return None
            first_step_id = str(steps[0]["id"])
            visits = {first_step_id: 1}
            history = [
                {
                    "step_id": "(trigger)",
                    "verdict": "trigger",
                    "outcome": outcome,
                    "run_id": source_run_id,
                    "next": first_step_id,
                    "ts": now,
                }
            ]
            eff_project = (project or "").strip() or str(chain.get("project") or "")
            eff_repo = (repo or "").strip() or str(chain.get("repo") or "")
            conn.execute(
                """
                INSERT INTO chain_runs (
                    id, chain_id, chain_name, bead_id, project, branch, repo,
                    status, current_step_id, current_run_id, hops, max_hops, max_cycles,
                    step_visits_json, history_json, error, started_at, ended_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, '', 0, ?, ?, ?, ?, '', ?, NULL, ?)
                """,
                (
                    cr_id,
                    chain_id,
                    chain["name"],
                    (bead_id or "").strip(),
                    eff_project,
                    (branch or "").strip(),
                    eff_repo,
                    first_step_id,
                    int(chain["max_hops"]),
                    int(chain["max_cycles"]),
                    json.dumps(visits),
                    json.dumps(history),
                    now,
                    now,
                ),
            )
            created = conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone()
            assert created is not None
            return self._row_to_chain_run(created)

    def transition_chain_run_step(
        self,
        cr_id: str,
        *,
        verdict: str,
        outcome: str = "",
        run_id: str = "",
        note: str = "",
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically evaluate hop/cycle limits and transition a running chain_run."""
        now = _utc_iso()
        with self.db.tx() as conn:
            cr_row = conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone()
            if cr_row is None:
                conn.execute("ROLLBACK")
                return "not_found", None
            cr = self._row_to_chain_run(cr_row)
            if cr["status"] != "running":
                conn.execute("ROLLBACK")
                return "not_running", {"chain_run": cr, "chain": {}, "next_step": None}

            ch_row = conn.execute("SELECT * FROM chains WHERE id = ?", (cr["chain_id"],)).fetchone()
            if ch_row is None:
                conn.execute(
                    "UPDATE chain_runs SET status = 'failed', error = 'chain_deleted', ended_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, cr_id),
                )
                updated_row = conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone()
                return "failed", {"chain_run": self._row_to_chain_run(updated_row), "chain": {}, "next_step": None}

            chain = self._row_to_chain(ch_row)
            steps = chain.get("steps") or []
            cur_step_id = str(cr["current_step_id"] or "")
            _, next_target = resolve_next_chain_step(steps, cur_step_id, verdict)

            visits: dict[str, int] = {str(k): int(v) for k, v in (cr.get("step_visits") or {}).items()}
            history: list[dict[str, Any]] = list(cr.get("history") or [])
            history.append(
                {
                    "step_id": cur_step_id,
                    "verdict": verdict,
                    "outcome": outcome,
                    "run_id": run_id or cr.get("current_run_id") or "",
                    "next": next_target,
                    "note": note,
                    "ts": now,
                }
            )

            if next_target == "complete":
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'completed', current_run_id = '', history_json = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "completed", {"chain_run": upd, "chain": chain, "next_step": None}

            if next_target == "stop":
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'stopped', current_run_id = '', history_json = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "stopped", {"chain_run": upd, "chain": chain, "next_step": None}

            if next_target == "escalate":
                err = f"step '{cur_step_id}' failed ({outcome or verdict}); escalated"
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'escalated', current_run_id = '', history_json = ?, error = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), err, now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "escalated", {"chain_run": upd, "chain": chain, "next_step": None}

            next_step = next((s for s in steps if s.get("id") == next_target), None)
            if next_step is None:
                err = f"unknown step '{next_target}'"
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'failed', current_run_id = '', history_json = ?, error = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), err, now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "failed", {"chain_run": upd, "chain": chain, "next_step": None}

            new_hops = int(cr["hops"]) + 1
            max_hops = int(cr["max_hops"])
            if new_hops > max_hops:
                err = f"max_hops_exceeded: {cr['hops']}/{max_hops} hops used before '{next_target}'"
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'halted', current_run_id = '', history_json = ?, error = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), err, now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "halted", {"chain_run": upd, "chain": chain, "next_step": None}

            next_visits = visits.get(next_target, 0) + 1
            max_cycles = int(cr["max_cycles"])
            if next_visits > max_cycles:
                err = (
                    f"max_cycles_exceeded: step '{next_target}' visited {visits.get(next_target, 0)}/{max_cycles} times"
                )
                conn.execute(
                    """
                    UPDATE chain_runs
                    SET status = 'halted', current_run_id = '', history_json = ?, error = ?, ended_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(history), err, now, now, cr_id),
                )
                upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
                return "halted", {"chain_run": upd, "chain": chain, "next_step": None}

            visits[next_target] = next_visits
            conn.execute(
                """
                UPDATE chain_runs
                SET current_step_id = ?, current_run_id = '', hops = ?,
                    step_visits_json = ?, history_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_target, new_hops, json.dumps(visits), json.dumps(history), now, cr_id),
            )
            upd = self._row_to_chain_run(conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone())
            return "next_step", {
                "chain_run": upd,
                "chain": chain,
                "next_step": next_step,
                "prev_step_id": cur_step_id,
            }

    def update_chain_run(
        self,
        cr_id: str,
        fields: dict[str, Any],
        *,
        expected_step_id: str | None = None,
        expected_hops: int | None = None,
        expected_status: str | None = None,
    ) -> dict[str, Any] | None:
        allowed = {"status", "current_step_id", "current_run_id", "error", "ended_at"}
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "status":
                if v not in _CHAIN_RUN_STATUSES:
                    raise _BadRequest(f"invalid_chain_run_status: {v}")
                updates[k] = v
            else:
                updates[k] = v
        if not updates:
            return self.get_chain_run(cr_id)
        updates["updated_at"] = _utc_iso()
        where_clauses = ["id = ?"]
        where_params: list[Any] = [cr_id]
        if expected_status is not None:
            where_clauses.append("status = ?")
            where_params.append(expected_status)
        if expected_step_id is not None:
            where_clauses.append("current_step_id = ?")
            where_params.append(expected_step_id)
        if expected_hops is not None:
            where_clauses.append("hops = ?")
            where_params.append(int(expected_hops))
        where_sql = " AND ".join(where_clauses)
        with self.db.tx(bump_revision=False) as conn:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            cur = conn.execute(
                f"UPDATE chain_runs SET {assignments} WHERE {where_sql}",  # nosec B608  # assignments and where_sql use allowlist/constants
                list(updates.values()) + where_params,
            )
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
                row = conn.execute("SELECT * FROM chain_runs WHERE id = ?", (cr_id,)).fetchone()
                return self._row_to_chain_run(row) if row is not None else None
            conn.execute("ROLLBACK")
            return None
