"""Notes, team presets, launch batches, and global role memory repository."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, validate_agent_slug
from herdr_team.core.errors import _BadRequest, _clamp_limit, _Conflict, _parse_bool
from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase
from herdr_team.teams import TEAM_SLUG_RE, VALID_LAUNCH_MODES, team_from_dict, team_to_dict, validate_project_slug

_LAUNCH_BATCH_STATUSES = frozenset({"in_progress", "failed", "completed"})


class StateRepo:
    """Composed repository for notes, team presets, launch batches, and global role memory."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_team(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        return {
            "slug": d["slug"],
            "name": d["name"],
            "description": d["description"],
            "when_to_use": d["when_to_use"],
            "project": d.get("project", ""),
            "repo": d.get("repo", ""),
            "default_machine": d["default_machine"],
            "launch_mode": d["launch_mode"],
            "lead": d["lead"],
            "members": json.loads(d["members_json"] or "[]"),
            "tags": json.loads(d["tags_json"] or "[]"),
            "updated_at": d["updated_at"],
            "source": "db",
        }

    @staticmethod
    def _row_to_note(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        raw_sources = d.pop("untrusted_sources_json", "[]")
        try:
            parsed_sources = json.loads(str(raw_sources or "[]"))
            sources = [str(s) for s in parsed_sources if str(s).strip()] if isinstance(parsed_sources, list) else []
        except (ValueError, TypeError):
            sources = []
        d["contains_untrusted"] = bool(d.get("contains_untrusted"))
        d["untrusted_sources"] = sources
        return d

    def list_notes_locked(
        self,
        agent: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if agent:
            clauses.append("agent = ?")
            params.append(agent)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if q:
            like = f"%{q}%"
            clauses.append("(title LIKE ? OR body LIKE ? OR agent LIKE ? OR bead_id LIKE ?)")
            params.extend([like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM notes {where} ORDER BY created_at DESC LIMIT ?"  # nosec B608  # where built from constant predicates
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_note(r) for r in rows]

    def list_notes(
        self,
        agent: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_notes_locked(agent=agent, kind=kind, q=q, limit=limit)

    def create_note(
        self,
        *,
        body: str,
        agent: str = "",
        kind: str = "note",
        title: str = "",
        bead_id: str = "",
        contains_untrusted: bool = False,
        untrusted_sources: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        nid = secrets.token_hex(6)
        now = _utc_iso()
        sources = sorted({str(s).strip() for s in (untrusted_sources or ()) if str(s).strip()})
        eff_untrusted = bool(contains_untrusted or sources)
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO notes (
                    id, agent, kind, title, body, bead_id,
                    contains_untrusted, untrusted_sources_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    nid,
                    agent,
                    kind,
                    title,
                    body,
                    bead_id,
                    1 if eff_untrusted else 0,
                    json.dumps(sources),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (nid,)).fetchone()
            assert row is not None
            return self._row_to_note(row)

    def delete_note(self, nid: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (nid,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    def list_teams_locked(self, project: str | None = None) -> list[dict[str, Any]]:
        if project:
            sql = "SELECT * FROM team_presets WHERE project = ? ORDER BY slug ASC"
            params: tuple[Any, ...] = (project,)
        else:
            sql = "SELECT * FROM team_presets ORDER BY slug ASC"
            params = ()
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_team(r) for r in rows]

    def list_teams(self, project: str | None = None) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_teams_locked(project=project)

    def get_team(self, slug: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM team_presets WHERE slug = ?", (slug,)).fetchone()
        return self._row_to_team(row) if row is not None else None

    def upsert_team(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist a portable team preset (`default_machine` and member `machine` remain launch-time input policy)."""
        try:
            preset = team_from_dict(payload)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc

        serialized = team_to_dict(preset)
        members_json = json.dumps(serialized["members"])
        tags_json = json.dumps(serialized["tags"])
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO team_presets (
                    slug, name, description, when_to_use, project, repo, default_machine,
                    launch_mode, lead, members_json, tags_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    when_to_use = excluded.when_to_use,
                    project = excluded.project,
                    repo = excluded.repo,
                    default_machine = excluded.default_machine,
                    launch_mode = excluded.launch_mode,
                    lead = excluded.lead,
                    members_json = excluded.members_json,
                    tags_json = excluded.tags_json,
                    updated_at = excluded.updated_at
                """,
                (
                    preset.slug,
                    preset.name,
                    preset.description,
                    preset.when_to_use,
                    preset.project,
                    preset.repo,
                    preset.default_machine,
                    preset.launch_mode,
                    preset.lead,
                    members_json,
                    tags_json,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM team_presets WHERE slug = ?", (preset.slug,)).fetchone()
            assert row is not None
            return self._row_to_team(row)

    def delete_team(self, slug: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM team_presets WHERE slug = ?", (slug,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    @staticmethod
    def _summarize_state_text(raw: str, *, max_chars: int = 240) -> tuple[str, bool]:
        clean = (raw or "").strip()
        if not clean:
            return "", False
        if len(clean) > max_chars:
            return clean[:max_chars] + "...", True
        return clean, True

    def list_agent_state_summary_locked(
        self,
        *,
        limit: int = 500,
        preview_chars: int = 240,
    ) -> list[dict[str, Any]]:
        eff_preview = max(40, min(1000, int(preview_chars)))
        eff_limit = _clamp_limit(limit)
        sql = (
            "SELECT scope, agent, "
            "SUBSTR(TRIM(memory_md, ' ' || char(9) || char(10) || char(13)), 1, ?) AS memory_head, "
            "LENGTH(memory_md) AS memory_chars, "
            "updated_at "
            "FROM agent_state "
            "WHERE scope = 'global' "
            "ORDER BY updated_at DESC, agent ASC "
            "LIMIT ?"
        )
        rows = self.db.conn.execute(sql, (eff_preview + 1, eff_limit)).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            memory_preview, has_memory = self._summarize_state_text(
                str(r["memory_head"] or ""),
                max_chars=eff_preview,
            )
            items.append(
                {
                    "scope": "global",
                    "agent": str(r["agent"]),
                    "updated_at": str(r["updated_at"] or ""),
                    "summarized": True,
                    "has_memory": has_memory,
                    "memory_chars": int(r["memory_chars"] or 0),
                    "memory_preview": memory_preview,
                }
            )
        return items

    @staticmethod
    def _validate_global_memory_scope(scope: str | None) -> str:
        clean_scope = validate_project_slug((scope or "global").strip() or "global")
        if clean_scope != "global":
            raise _BadRequest("role_memory_global_only: only 'global' scope is supported for role memory")
        return clean_scope

    def list_agent_state_locked(
        self,
        *,
        project: str | None = None,
        agent: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["scope = 'global'"]
        params: list[Any] = []
        if project:
            self._validate_global_memory_scope(project)
        if agent:
            clean_agent = validate_agent_slug(agent)
            clauses.append("agent = ?")
            params.append(clean_agent)
        where = f"WHERE {' AND '.join(clauses)}"
        sql = (
            f"SELECT scope, agent, memory_md, updated_at "  # nosec B608  # where built from constant predicates
            f"FROM agent_state {where} ORDER BY agent ASC LIMIT ?"
        )
        params.append(_clamp_limit(limit))
        rows = self.db.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def list_agent_state(
        self,
        *,
        project: str | None = None,
        agent: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_agent_state_locked(project=project, agent=agent, limit=limit)

    def get_agent_state(self, agent: str, *, scope: str = "global") -> dict[str, Any]:
        clean_agent = validate_agent_slug(agent)
        self._validate_global_memory_scope(scope)
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT scope, agent, memory_md, updated_at FROM agent_state WHERE scope = 'global' AND agent = ?",
                (clean_agent,),
            ).fetchone()
        if row is not None:
            return dict(row)
        return {
            "scope": "global",
            "agent": clean_agent,
            "memory_md": "",
            "updated_at": "",
        }

    def upsert_agent_state(
        self,
        agent: str,
        *,
        scope: str = "global",
        memory_md: str = "",
        expected_memory_md: str | None = None,
    ) -> dict[str, Any]:
        clean_agent = validate_agent_slug(agent)
        self._validate_global_memory_scope(scope)
        if not isinstance(memory_md, str):
            raise _BadRequest("memory_md_must_be_string")
        if expected_memory_md is not None and not isinstance(expected_memory_md, str):
            raise _BadRequest("expected_memory_md_must_be_string")
        if len(memory_md) > ROLE_MEMORY_CHAR_LIMIT:
            raise _BadRequest(
                f"role_memory_too_large: {len(memory_md)} chars exceeds budget of {ROLE_MEMORY_CHAR_LIMIT} chars; "
                "rewrite tighter instead of appending"
            )
        now = _utc_iso()
        with self.db.tx() as conn:
            if expected_memory_md is not None:
                cur_row = conn.execute(
                    "SELECT memory_md FROM agent_state WHERE scope = 'global' AND agent = ?",
                    (clean_agent,),
                ).fetchone()
                cur_md = str(cur_row["memory_md"] or "") if cur_row is not None else ""
                if cur_md != expected_memory_md:
                    raise _Conflict(f"role_memory_modified_since_proposal: {clean_agent}")
            conn.execute(
                """
                INSERT INTO agent_state (scope, agent, memory_md, updated_at)
                VALUES ('global', ?, ?, ?)
                ON CONFLICT(scope, agent) DO UPDATE SET
                    memory_md = excluded.memory_md,
                    updated_at = excluded.updated_at
                """,
                (clean_agent, memory_md, now),
            )
            row = conn.execute(
                "SELECT scope, agent, memory_md, updated_at FROM agent_state WHERE scope = 'global' AND agent = ?",
                (clean_agent,),
            ).fetchone()
            assert row is not None
            return dict(row)

    @staticmethod
    def _row_to_launch_batch(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["members"] = json.loads(d.pop("members_json", "[]") or "[]")
        d["lead_was_started"] = bool(d.get("lead_was_started", 0))
        d["lead_dispatched"] = bool(d.get("lead_dispatched", 0))
        return d

    def create_team_launch_batch(
        self,
        *,
        team_slug: str,
        mode: str,
        launch_key: str,
        bead_id: str = "",
        project: str = "",
        repo: str = "",
        lead_terminal: str = "",
        lead_was_started: bool = False,
        lead_dispatched: bool = False,
        members: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_slug = str(team_slug or "").strip()
        if not TEAM_SLUG_RE.fullmatch(clean_slug):
            raise _BadRequest(f"invalid team slug '{team_slug}'")
        clean_mode = str(mode or "").strip()
        if clean_mode not in VALID_LAUNCH_MODES:
            raise _BadRequest(f"invalid launch mode '{mode}'")
        clean_key = str(launch_key or "").strip()
        if not clean_key:
            raise _BadRequest("launch_key is required")
        clean_project = validate_project_slug(project, allow_empty=True)
        bid = secrets.token_hex(6)
        now = _utc_iso()
        members_json = json.dumps(list(members or []))
        with self.db.tx(bump_revision=False) as conn:
            conn.execute(
                """
                INSERT INTO team_launch_batches (
                    id, team_slug, mode, bead_id, project, repo, launch_key,
                    status, lead_terminal, lead_was_started, lead_dispatched,
                    members_json, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, ?, '', ?, ?)
                """,
                (
                    bid,
                    clean_slug,
                    clean_mode,
                    (bead_id or "").strip(),
                    clean_project,
                    str(repo or ""),
                    clean_key,
                    str(lead_terminal or "").strip(),
                    1 if lead_was_started else 0,
                    1 if lead_dispatched else 0,
                    members_json,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM team_launch_batches WHERE id = ?", (bid,)).fetchone()
            assert row is not None
            return self._row_to_launch_batch(row)

    def get_team_launch_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM team_launch_batches WHERE id = ?",
                (str(batch_id or "").strip(),),
            ).fetchone()
        return self._row_to_launch_batch(row) if row is not None else None

    def find_resumable_team_launch_batch(self, launch_key: str) -> dict[str, Any] | None:
        clean_key = str(launch_key or "").strip()
        if not clean_key:
            return None
        with self.db.lock:
            row = self.db.conn.execute(
                """
                SELECT * FROM team_launch_batches
                WHERE launch_key = ? AND status IN ('in_progress', 'failed')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (clean_key,),
            ).fetchone()
        return self._row_to_launch_batch(row) if row is not None else None

    def update_team_launch_batch(self, batch_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        if "status" in fields:
            st = str(fields["status"] or "").strip()
            if st not in _LAUNCH_BATCH_STATUSES:
                raise _BadRequest(f"invalid launch batch status '{st}'")
            updates["status"] = st
        if "lead_terminal" in fields:
            updates["lead_terminal"] = str(fields["lead_terminal"] or "").strip()
        if "lead_was_started" in fields:
            updates["lead_was_started"] = 1 if _parse_bool(fields["lead_was_started"], "lead_was_started") else 0
        if "lead_dispatched" in fields:
            updates["lead_dispatched"] = 1 if _parse_bool(fields["lead_dispatched"], "lead_dispatched") else 0
        if "members" in fields:
            raw_m = fields["members"]
            if not isinstance(raw_m, list):
                raise _BadRequest("members_must_be_list")
            updates["members_json"] = json.dumps(raw_m)
        if "last_error" in fields:
            updates["last_error"] = str(fields["last_error"] or "")
        updates["updated_at"] = _utc_iso()
        with self.db.tx(bump_revision=False) as conn:
            existing = conn.execute(
                "SELECT id FROM team_launch_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE team_launch_batches SET {assignments} WHERE id = ?",  # nosec B608  # assignments from hardcoded column keys
                list(updates.values()) + [batch_id],
            )
            row = conn.execute("SELECT * FROM team_launch_batches WHERE id = ?", (batch_id,)).fetchone()
            assert row is not None
            return self._row_to_launch_batch(row)
