"""Context rules repository."""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from herdr_team.core.errors import _BadRequest, _parse_bool, _parse_int
from herdr_team.core.time import _utc_iso
from herdr_team.hub.db import HubDatabase

_CONTEXT_RULE_SCOPES = frozenset({"global", "project", "folder", "agent"})


class ContextRulesRepo:
    """Composed repository for context rules."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_context_rule(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["priority"] = int(d["priority"])
        return d

    def list_context_rules_locked(
        self,
        *,
        enabled: bool | None = None,
        project: str | None = None,
        folder: str | None = None,
        agent: str | None = None,
        match: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        clean_proj = (project or "").strip()
        clean_folder = (folder or "").strip()
        clean_agent = (agent or "").strip()
        if match or clean_proj or clean_folder or clean_agent:
            match_parts = ["scope_type = 'global'"]
            if clean_proj:
                match_parts.append("(scope_type = 'project' AND scope_value = ?)")
                params.append(clean_proj)
            if clean_folder:
                match_parts.append("(scope_type = 'folder' AND scope_value = ?)")
                params.append(clean_folder)
            if clean_agent:
                match_parts.append("(scope_type = 'agent' AND scope_value = ?)")
                params.append(clean_agent)
            clauses.append(f"({' OR '.join(match_parts)})")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM context_rules {where} ORDER BY priority ASC, name ASC, created_at ASC"  # nosec B608  # where built from constant predicates
        rows = self.db.conn.execute(sql, params).fetchall()
        return [self._row_to_context_rule(r) for r in rows]

    def list_context_rules(
        self,
        *,
        enabled: bool | None = None,
        project: str | None = None,
        folder: str | None = None,
        agent: str | None = None,
        match: bool = False,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_context_rules_locked(
                enabled=enabled,
                project=project,
                folder=folder,
                agent=agent,
                match=match,
            )

    def create_context_rule(
        self,
        *,
        name: str,
        body: str,
        scope_type: str = "global",
        scope_value: str = "",
        priority: int = 100,
        enabled: bool = True,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        clean_body = (body or "").strip()
        if not clean_name or not clean_body:
            raise _BadRequest("name and body are required")
        clean_scope_type = (scope_type or "global").strip().lower()
        if clean_scope_type not in _CONTEXT_RULE_SCOPES:
            raise _BadRequest(f"invalid_scope_type: {clean_scope_type}")
        if clean_scope_type == "global":
            clean_scope_value = ""
        else:
            clean_scope_value = (scope_value or "").strip()
            if not clean_scope_value:
                raise _BadRequest(f"scope_value is required when scope_type is '{clean_scope_type}'")
        eff_priority = _parse_int(priority, "priority", default=100)
        eff_enabled = _parse_bool(enabled, "enabled", default=True)
        rule_id = secrets.token_hex(6)
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO context_rules (
                    id, name, enabled, scope_type, scope_value, body, priority, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    clean_name,
                    1 if eff_enabled else 0,
                    clean_scope_type,
                    clean_scope_value,
                    clean_body,
                    eff_priority,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM context_rules WHERE id = ?", (rule_id,)).fetchone()
            assert row is not None
            return self._row_to_context_rule(row)

    def update_context_rule(self, rule_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"name", "enabled", "scope_type", "scope_value", "body", "priority"}
        raw_updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "enabled":
                raw_updates[k] = 1 if _parse_bool(v, "enabled") else 0
            elif k == "priority":
                raw_updates[k] = _parse_int(v, "priority")
            else:
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest(f"{k}_must_be_string")
                else:
                    raw_updates[k] = v.strip()

        now = _utc_iso()
        with self.db.tx() as conn:
            existing = conn.execute(
                "SELECT * FROM context_rules WHERE id = ?",
                (rule_id,),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            ex = dict(existing)
            merged_name = str(raw_updates.get("name", ex["name"])).strip()
            merged_body = str(raw_updates.get("body", ex["body"])).strip()
            if not merged_name or not merged_body:
                raise _BadRequest("name and body must be non-empty")

            merged_scope_type = str(raw_updates.get("scope_type", ex["scope_type"])).strip().lower()
            if merged_scope_type not in _CONTEXT_RULE_SCOPES:
                raise _BadRequest(f"invalid_scope_type: {merged_scope_type}")
            if merged_scope_type == "global":
                merged_scope_value = ""
            else:
                merged_scope_value = str(raw_updates.get("scope_value", ex["scope_value"])).strip()
                if not merged_scope_value:
                    raise _BadRequest(f"scope_value is required when scope_type is '{merged_scope_type}'")

            updates = dict(raw_updates)
            if "name" in updates:
                updates["name"] = merged_name
            if "body" in updates:
                updates["body"] = merged_body
            if "scope_type" in updates or "scope_value" in updates:
                updates["scope_type"] = merged_scope_type
                updates["scope_value"] = merged_scope_value
            updates["updated_at"] = now

            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE context_rules SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [rule_id],
            )
            updated = conn.execute(
                "SELECT * FROM context_rules WHERE id = ?",
                (rule_id,),
            ).fetchone()
            assert updated is not None
            return self._row_to_context_rule(updated)

    def delete_context_rule(self, rule_id: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM context_rules WHERE id = ?", (rule_id,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0
