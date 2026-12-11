"""Team runbook templates and runbook runs repository."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase
from herdr_team.runbooks import RUNBOOK_SLUG_RE, runbook_from_dict, runbook_to_dict


class RunbooksRepo:
    """Composed repository for runbook templates and runbook execution history."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_runbook(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        return {
            "slug": d["slug"],
            "name": d["name"],
            "description": d["description"],
            "when_to_use": d["when_to_use"],
            "team": d["team_slug"],
            "project": d["project"],
            "repo": d["repo"],
            "default_machine": d["default_machine"],
            "launch_mode": d["launch_mode"],
            "merge_into": d["merge_into"],
            "auto_merge": bool(d["auto_merge"]),
            "max_concurrent_runs": d["max_concurrent_runs"],
            "phases": json.loads(d["phases_json"] or "[]"),
            "gates": json.loads(d["gates_json"] or "[]"),
            "exit_criteria": json.loads(d["exit_criteria_json"] or "[]"),
            "epic": json.loads(d["epic_json"] or "{}"),
            "beads": json.loads(d["beads_json"] or "[]"),
            "tags": json.loads(d["tags_json"] or "[]"),
            "updated_at": d["updated_at"],
            "source": "db",
            "source_path": None,
        }

    @staticmethod
    def _row_to_runbook_run(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        return {
            "id": d["id"],
            "runbook_slug": d["runbook_slug"],
            "epic_id": d["epic_id"],
            "team_slug": d["team_slug"],
            "mode": d["mode"],
            "automation_id": d["automation_id"],
            "project": d["project"],
            "repo": d["repo"],
            "merge_into": d["merge_into"],
            "phases": json.loads(d["phases_json"] or "[]"),
            "gates": json.loads(d["gates_json"] or "[]"),
            "exit_criteria": json.loads(d["exit_criteria_json"] or "[]"),
            "status": d["status"],
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }

    def list_runbooks_locked(self, project: str | None = None) -> list[dict[str, Any]]:
        if project:
            rows = self.db.conn.execute(
                "SELECT * FROM runbooks WHERE project = ? ORDER BY slug ASC",
                (project,),
            ).fetchall()
        else:
            rows = self.db.conn.execute("SELECT * FROM runbooks ORDER BY slug ASC").fetchall()
        return [self._row_to_runbook(r) for r in rows]

    def list_runbooks(self, project: str | None = None) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_runbooks_locked(project=project)

    def get_runbook(self, slug: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM runbooks WHERE slug = ?", (slug,)).fetchone()
        return self._row_to_runbook(row) if row is not None else None

    def upsert_runbook(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            rb = runbook_from_dict(payload)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        data = runbook_to_dict(rb)
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO runbooks (
                    slug, name, description, when_to_use, team_slug, project, repo,
                    default_machine, launch_mode, merge_into, auto_merge, max_concurrent_runs,
                    phases_json, gates_json, exit_criteria_json, epic_json, beads_json,
                    tags_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    when_to_use = excluded.when_to_use,
                    team_slug = excluded.team_slug,
                    project = excluded.project,
                    repo = excluded.repo,
                    default_machine = excluded.default_machine,
                    launch_mode = excluded.launch_mode,
                    merge_into = excluded.merge_into,
                    auto_merge = excluded.auto_merge,
                    max_concurrent_runs = excluded.max_concurrent_runs,
                    phases_json = excluded.phases_json,
                    gates_json = excluded.gates_json,
                    exit_criteria_json = excluded.exit_criteria_json,
                    epic_json = excluded.epic_json,
                    beads_json = excluded.beads_json,
                    tags_json = excluded.tags_json,
                    updated_at = excluded.updated_at
                """,
                (
                    rb.slug,
                    rb.name,
                    rb.description,
                    rb.when_to_use,
                    rb.team,
                    rb.project,
                    rb.repo,
                    rb.default_machine,
                    rb.launch_mode,
                    rb.merge_into,
                    1 if rb.auto_merge else 0,
                    rb.max_concurrent_runs,
                    json.dumps(data["phases"]),
                    json.dumps(data["gates"]),
                    json.dumps(data["exit_criteria"]),
                    json.dumps(data["epic"]),
                    json.dumps(data["beads"]),
                    json.dumps(data["tags"]),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM runbooks WHERE slug = ?", (rb.slug,)).fetchone()
            assert row is not None
            return self._row_to_runbook(row)

    def update_runbook(self, slug: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not RUNBOOK_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid runbook slug '{slug}'")
        if "slug" in payload and payload["slug"] is not None:
            raw_slug = payload["slug"]
            if not isinstance(raw_slug, str) or raw_slug.strip() != slug:
                raise _BadRequest(f"runbook slug '{raw_slug}' does not match '{slug}'")
        if self.get_runbook(slug) is None:
            return None
        return self.upsert_runbook({**payload, "slug": slug})

    def delete_runbook(self, slug: str) -> bool:
        if not RUNBOOK_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid runbook slug '{slug}'")
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM runbooks WHERE slug = ?", (slug,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    def list_runbook_runs_locked(
        self,
        *,
        epic_id: str | None = None,
        runbook_slug: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if epic_id:
            clauses.append("epic_id = ?")
            params.append(epic_id)
        if runbook_slug:
            clauses.append("runbook_slug = ?")
            params.append(runbook_slug)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM runbook_runs {where} ORDER BY created_at DESC LIMIT ?"  # nosec B608
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_runbook_run(r) for r in rows]

    def list_runbook_runs(
        self,
        *,
        epic_id: str | None = None,
        runbook_slug: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_runbook_runs_locked(
                epic_id=epic_id,
                runbook_slug=runbook_slug,
                limit=limit,
            )

    def create_runbook_run(
        self,
        *,
        runbook_slug: str,
        epic_id: str,
        team_slug: str = "",
        mode: str = "wave",
        automation_id: str = "",
        project: str = "",
        repo: str = "",
        merge_into: str = "main",
        phases: list[dict[str, Any]] | None = None,
        gates: list[dict[str, Any]] | None = None,
        exit_criteria: list[str] | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        if not runbook_slug or not epic_id:
            raise _BadRequest("runbook_slug and epic_id are required")
        rid = f"rbr-{secrets.token_hex(6)}"
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO runbook_runs (
                    id, runbook_slug, epic_id, team_slug, mode, automation_id,
                    project, repo, merge_into, phases_json, gates_json, exit_criteria_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    runbook_slug,
                    epic_id,
                    team_slug,
                    mode,
                    automation_id,
                    project,
                    repo,
                    merge_into,
                    json.dumps(list(phases or [])),
                    json.dumps(list(gates or [])),
                    json.dumps(list(exit_criteria or [])),
                    status,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM runbook_runs WHERE id = ?", (rid,)).fetchone()
            assert row is not None
            return self._row_to_runbook_run(row)
