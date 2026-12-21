"""Inbound webhook definitions and CI retry state repository."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from typing import Any

from herdr_team.ci_loop import normalize_payload_filter
from herdr_team.core.errors import _BadRequest, _Conflict, _parse_bool, _parse_int
from herdr_team.core.time import _utc_iso
from herdr_team.dispatch import validate_dispatch_target
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.hub.webhook_catalog import _WEBHOOK_PUBLIC_COLS, _WEBHOOK_SLUG_RE
from herdr_team.identity import (
    IdentityUnresolvedError,
    validate_durable_machine,
)


class WebhooksRepo:
    """Composed repository for inbound webhook definitions and CI retry state."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _webhook_cols(conn: sqlite3.Connection) -> str:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(webhooks)").fetchall()}
        select_cols = _WEBHOOK_PUBLIC_COLS
        if "ci_loop" in cols:
            select_cols += ", ci_loop, ci_max_retries, payload_filter_json"
        if "identity_state" in cols:
            select_cols += ", identity_state"
        return select_cols

    @staticmethod
    def _serialize_webhook(
        row: sqlite3.Row | dict[str, Any],
        *,
        held_count: int = 0,
    ) -> dict[str, Any]:
        d = dict(row)
        if "has_secret" in d:
            has_secret = bool(d["has_secret"])
        else:
            has_secret = bool(d.get("secret_hash") and d.get("signing_secret"))
        slug = str(d.get("slug") or "")
        try:
            payload_filter = json.loads(d.get("payload_filter_json") or "{}")
            if not isinstance(payload_filter, dict):
                payload_filter = {}
        except ValueError:
            payload_filter = {}
        return {
            "id": str(d["id"]),
            "slug": slug,
            "name": str(d["name"]),
            "enabled": bool(d["enabled"]),
            "has_secret": has_secret,
            "secret_configured": has_secret,
            "require_approval": bool(d.get("require_approval", 1)),
            "target_mode": str(d.get("target_mode") or "persistent"),
            "agent": str(d.get("agent") or ""),
            "team_slug": str(d.get("team_slug") or ""),
            "project": str(d.get("project") or ""),
            "machine": str(d.get("machine") or ""),
            "repo": str(d.get("repo") or ""),
            "bypass_permissions": bool(d.get("bypass_permissions", 0)),
            "allow_unscoped": bool(d.get("allow_unscoped", 0)),
            "ci_loop": bool(d.get("ci_loop", 0)),
            "ci_max_retries": int(d.get("ci_max_retries") if d.get("ci_max_retries") is not None else 3),
            "payload_filter": payload_filter,
            "prompt_template": str(d.get("prompt_template") or ""),
            "last_triggered_at": d.get("last_triggered_at"),
            "created_at": str(d["created_at"]),
            "updated_at": str(d["updated_at"]),
            "held_count": int(held_count),
            "hook_path": f"/hooks/{slug}",
            "identity_state": str(d.get("identity_state") or "canonical"),
        }

    def _held_counts_by_webhook_locked(self) -> dict[str, int]:
        rows = self.db.conn.execute(
            "SELECT webhook_id, COUNT(*) AS cnt FROM webhook_events WHERE status = 'held' GROUP BY webhook_id"
        ).fetchall()
        return {str(r["webhook_id"]): int(r["cnt"]) for r in rows}

    def list_webhooks_locked(self) -> list[dict[str, Any]]:
        cols = self._webhook_cols(self.db.conn)
        rows = self.db.conn.execute(
            f"SELECT {cols} FROM webhooks ORDER BY created_at DESC"  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
        ).fetchall()
        counts = self._held_counts_by_webhook_locked()
        return attach_repair_metadata(
            self.db.conn,
            "webhooks",
            [self._serialize_webhook(r, held_count=counts.get(str(r["id"]), 0)) for r in rows],
        )

    def list_webhooks(self) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_webhooks_locked()

    def get_webhook(self, wid: str) -> dict[str, Any] | None:
        with self.db.lock:
            cols = self._webhook_cols(self.db.conn)
            row = self.db.conn.execute(
                f"SELECT {cols} FROM webhooks WHERE id = ?",  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
                (wid,),
            ).fetchone()
            if row is None:
                return None
            cnt_row = self.db.conn.execute(
                "SELECT COUNT(*) AS cnt FROM webhook_events WHERE webhook_id = ? AND status = 'held'",
                (wid,),
            ).fetchone()
            cnt = int(cnt_row["cnt"]) if cnt_row is not None else 0
            return attach_repair_metadata(
                self.db.conn,
                "webhooks",
                [self._serialize_webhook(row, held_count=cnt)],
            )[0]

    def verify_webhook_request(
        self,
        slug: str,
        *,
        presented_secrets: tuple[str, ...] = (),
        signature_header: str = "",
        raw_body: bytes = b"",
    ) -> tuple[str, dict[str, Any] | None, str]:
        with self.db.lock:
            cols = {str(r[1]) for r in self.db.conn.execute("PRAGMA table_info(webhooks)").fetchall()}
            id_col = ", identity_state" if "identity_state" in cols else ""
            row = self.db.conn.execute(
                f"""
                SELECT id, slug, name, enabled, secret_hash, signing_secret,
                       require_approval, target_mode, agent, team_slug, project,
                       machine, repo, bypass_permissions, allow_unscoped,
                       ci_loop, ci_max_retries, payload_filter_json, prompt_template,
                       last_triggered_at, created_at, updated_at{id_col}
                FROM webhooks WHERE slug = ?
                """,  # nosec B608  # id_col is constant or empty
                (slug,),
            ).fetchone()
        if row is None:
            return "not_found", None, ""
        if not bool(row["enabled"]):
            return "disabled", self._serialize_webhook(row), ""

        stored_hash = str(row["secret_hash"] or "")
        signing_secret = str(row["signing_secret"] or "")
        body_digest = hashlib.sha256(raw_body).hexdigest()

        sig_norm = signature_header.strip() if signature_header else ""
        if sig_norm:
            if not signing_secret or not sig_norm.lower().startswith("sha256="):
                return "invalid_secret", None, ""
            provided_hex = sig_norm[7:].strip().lower()
            expected_hex = hmac.new(
                signing_secret.encode("utf-8"),
                raw_body,
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(provided_hex, expected_hex):
                return "invalid_secret", None, ""
            replay_key = hashlib.sha256(f"hmac-sha256:{body_digest}:{expected_hex}".encode()).hexdigest()
            return "ok", self._serialize_webhook(row), replay_key

        for candidate in presented_secrets:
            if candidate and stored_hash:
                cand_hash = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
                if hmac.compare_digest(cand_hash, stored_hash):
                    replay_key = hashlib.sha256(f"secret-sha256:{stored_hash}:{body_digest}".encode()).hexdigest()
                    return "ok", self._serialize_webhook(row), replay_key

        return "invalid_secret", None, ""

    def create_webhook(
        self,
        *,
        slug: str,
        name: str,
        target_mode: str = "persistent",
        agent: str = "",
        team_slug: str = "",
        project: str = "",
        machine: str = "",
        repo: str = "",
        bypass_permissions: bool = False,
        allow_unscoped: bool = False,
        ci_loop: bool = False,
        ci_max_retries: int = 3,
        payload_filter: dict[str, Any] | str | None = None,
        require_approval: bool = True,
        enabled: bool = True,
        prompt_template: str = "",
    ) -> tuple[dict[str, Any], str]:
        clean_slug = (slug or "").strip()
        if not _WEBHOOK_SLUG_RE.fullmatch(clean_slug):
            raise _BadRequest(f"invalid_webhook_slug: '{clean_slug}'")
        clean_name = (name or "").strip()
        if not clean_name:
            raise _BadRequest("name is required")
        clean_mode, clean_agent, clean_team, clean_project = validate_dispatch_target(
            target_mode,
            agent,
            team_slug,
            project,
            default_mode="persistent",
            allow_default=False,
        )
        clean_machine = (machine or "").strip()
        if self.db.strict_identity:
            clean_machine = validate_durable_machine(clean_machine, field_name="webhooks.machine")
        eff_enabled = _parse_bool(enabled, "enabled", default=True)
        eff_approval = _parse_bool(require_approval, "require_approval", default=True)
        eff_bypass = _parse_bool(bypass_permissions, "bypass_permissions", default=False)
        if eff_bypass and not eff_approval:
            raise _BadRequest("bypass_permissions_requires_approval")
        eff_allow_unscoped = _parse_bool(allow_unscoped, "allow_unscoped", default=False)
        eff_ci_loop = _parse_bool(ci_loop, "ci_loop", default=False)
        eff_ci_max_retries = _parse_int(ci_max_retries, "ci_max_retries", default=3, minimum=0)
        if eff_ci_max_retries > 100:
            raise _BadRequest("ci_max_retries_must_be_lte_100")
        norm_filter = normalize_payload_filter(payload_filter)

        wid = secrets.token_hex(6)
        raw_secret = f"whsec_{secrets.token_urlsafe(32)}"
        secret_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
        now = _utc_iso()

        with self.db.tx() as conn:
            tbl_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(webhooks)").fetchall()}
            row_data: dict[str, Any] = {
                "id": wid,
                "slug": clean_slug,
                "name": clean_name,
                "enabled": 1 if eff_enabled else 0,
                "secret_hash": secret_hash,
                "signing_secret": raw_secret,
                "require_approval": 1 if eff_approval else 0,
                "target_mode": clean_mode,
                "agent": clean_agent,
                "team_slug": clean_team,
                "project": clean_project,
                "machine": clean_machine,
                "repo": (repo or "").strip(),
                "bypass_permissions": 1 if eff_bypass else 0,
                "allow_unscoped": 1 if eff_allow_unscoped else 0,
                "prompt_template": str(prompt_template or ""),
                "last_triggered_at": None,
                "created_at": now,
                "updated_at": now,
            }
            if "ci_loop" in tbl_cols:
                row_data.update(
                    {
                        "ci_loop": 1 if eff_ci_loop else 0,
                        "ci_max_retries": eff_ci_max_retries,
                        "payload_filter_json": json.dumps(norm_filter, allow_nan=False),
                    }
                )
            cols_sql = ", ".join(row_data)
            qs_sql = ", ".join("?" for _ in row_data)
            try:
                conn.execute(
                    f"INSERT INTO webhooks ({cols_sql}) VALUES ({qs_sql})",  # nosec B608  # row_data keys are hardcoded
                    list(row_data.values()),
                )
            except sqlite3.IntegrityError as exc:
                raise _Conflict("duplicate_webhook_slug") from exc
            cols = self._webhook_cols(conn)
            row = conn.execute(
                f"SELECT {cols} FROM webhooks WHERE id = ?",  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
                (wid,),
            ).fetchone()
            assert row is not None
            return self._serialize_webhook(row, held_count=0), raw_secret

    def update_webhook(self, wid: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name",
            "enabled",
            "require_approval",
            "target_mode",
            "agent",
            "team_slug",
            "project",
            "machine",
            "repo",
            "bypass_permissions",
            "allow_unscoped",
            "ci_loop",
            "ci_max_retries",
            "payload_filter",
            "prompt_template",
        }
        raw_updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k in ("enabled", "require_approval", "bypass_permissions", "allow_unscoped", "ci_loop"):
                raw_updates[k] = 1 if _parse_bool(v, k) else 0
            elif k == "ci_max_retries":
                val = _parse_int(v, "ci_max_retries", minimum=0)
                if val > 100:
                    raise _BadRequest("ci_max_retries_must_be_lte_100")
                raw_updates[k] = val
            elif k == "payload_filter":
                raw_updates["payload_filter_json"] = json.dumps(normalize_payload_filter(v), allow_nan=False)
            elif k == "prompt_template":
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest("prompt_template_must_be_string")
                else:
                    raw_updates[k] = v
            else:
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest(f"{k}_must_be_string")
                else:
                    raw_updates[k] = v.strip()

        if self.db.strict_identity and "machine" in raw_updates:
            raw_updates["machine"] = validate_durable_machine(
                raw_updates["machine"],
                field_name="webhooks.machine",
            )

        now = _utc_iso()
        with self.db.tx() as conn:
            cols = self._webhook_cols(conn)
            existing = conn.execute(
                f"SELECT {cols} FROM webhooks WHERE id = ?",  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
                (wid,),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None
            ex = dict(existing)
            if str(ex.get("identity_state") or "canonical") == "unresolved" and "machine" in raw_updates:
                conn.execute("ROLLBACK")
                raise IdentityUnresolvedError(
                    f"Webhook '{wid}' has unresolved identity and must be repaired before modifying machine"
                )
            merged_name = str(raw_updates.get("name", ex["name"])).strip()
            if not merged_name:
                raise _BadRequest("name must be non-empty")
            merged_bypass = bool(raw_updates.get("bypass_permissions", ex.get("bypass_permissions", 0)))
            merged_approval = bool(raw_updates.get("require_approval", ex.get("require_approval", 1)))
            if merged_bypass and not merged_approval:
                conn.execute("ROLLBACK")
                raise _BadRequest("bypass_permissions_requires_approval")

            clean_mode, clean_agent, clean_team, clean_project = validate_dispatch_target(
                raw_updates["target_mode"] if "target_mode" in raw_updates else ex["target_mode"],
                str(raw_updates.get("agent", ex["agent"])),
                str(raw_updates.get("team_slug", ex["team_slug"])),
                str(raw_updates.get("project", ex["project"])),
                default_mode="persistent",
                allow_default=("target_mode" not in raw_updates),
            )
            updates = dict(raw_updates)
            if "name" in updates:
                updates["name"] = merged_name
            if "target_mode" in updates:
                updates["target_mode"] = clean_mode
            if "agent" in updates:
                updates["agent"] = clean_agent
            if "team_slug" in updates:
                updates["team_slug"] = clean_team
            if "project" in updates:
                updates["project"] = clean_project
            updates["updated_at"] = now

            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE webhooks SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [wid],
            )
            updated = conn.execute(
                f"SELECT {cols} FROM webhooks WHERE id = ?",  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
                (wid,),
            ).fetchone()
            cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM webhook_events WHERE webhook_id = ? AND status = 'held'",
                (wid,),
            ).fetchone()
            cnt = int(cnt_row["cnt"]) if cnt_row is not None else 0
            assert updated is not None
            return self._serialize_webhook(updated, held_count=cnt)

    def rotate_webhook_secret(self, wid: str) -> tuple[dict[str, Any], str] | None:
        raw_secret = f"whsec_{secrets.token_urlsafe(32)}"
        secret_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
        now = _utc_iso()
        with self.db.tx() as conn:
            cols = self._webhook_cols(conn)
            cur = conn.execute(
                "UPDATE webhooks SET secret_hash = ?, signing_secret = ?, updated_at = ? WHERE id = ?",
                (secret_hash, raw_secret, now, wid),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return None
            updated = conn.execute(
                f"SELECT {cols} FROM webhooks WHERE id = ?",  # nosec B608  # cols from constant _WEBHOOK_PUBLIC_COLS
                (wid,),
            ).fetchone()
            cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM webhook_events WHERE webhook_id = ? AND status = 'held'",
                (wid,),
            ).fetchone()
            cnt = int(cnt_row["cnt"]) if cnt_row is not None else 0
            assert updated is not None
            return self._serialize_webhook(updated, held_count=cnt), raw_secret

    def delete_webhook(self, wid: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM webhooks WHERE id = ?", (wid,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    def record_ci_webhook_attempt(
        self,
        *,
        webhook_id: str,
        match_key: str,
        bead_id: str = "",
        branch: str = "",
        run_id: str = "",
        agent: str = "",
        terminal: str = "",
        check_name: str = "",
        conclusion: str = "failure",
    ) -> dict[str, Any]:
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO webhook_ci_state (
                    webhook_id, match_key, bead_id, branch, run_id, agent, terminal,
                    retries, escalated, last_check_name, last_conclusion, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?)
                ON CONFLICT(webhook_id, match_key) DO UPDATE SET
                    bead_id = CASE WHEN excluded.bead_id != '' THEN excluded.bead_id ELSE webhook_ci_state.bead_id END,
                    branch = CASE WHEN excluded.branch != '' THEN excluded.branch ELSE webhook_ci_state.branch END,
                    run_id = CASE WHEN excluded.run_id != '' THEN excluded.run_id ELSE webhook_ci_state.run_id END,
                    agent = CASE WHEN excluded.agent != '' THEN excluded.agent ELSE webhook_ci_state.agent END,
                    terminal = CASE WHEN excluded.terminal != '' THEN excluded.terminal ELSE webhook_ci_state.terminal END,
                    retries = webhook_ci_state.retries + 1,
                    last_check_name = excluded.last_check_name,
                    last_conclusion = excluded.last_conclusion,
                    updated_at = excluded.updated_at
                """,
                (webhook_id, match_key, bead_id, branch, run_id, agent, terminal, check_name, conclusion, now),
            )
            row = conn.execute(
                "SELECT * FROM webhook_ci_state WHERE webhook_id = ? AND match_key = ?",
                (webhook_id, match_key),
            ).fetchone()
            assert row is not None
            return dict(row)

    def mark_ci_webhook_escalated(self, *, webhook_id: str, match_key: str) -> None:
        now = _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE webhook_ci_state SET escalated = 1, updated_at = ? WHERE webhook_id = ? AND match_key = ?",
                (now, webhook_id, match_key),
            )

    def reset_webhook_ci_state(
        self,
        *,
        webhook_id: str,
        match_keys: tuple[str, ...],
        branch: str = "",
        check_name: str = "",
    ) -> None:
        keys = list(dict.fromkeys(k for k in match_keys if k))
        clean_branch = (branch or "").strip().removeprefix("refs/heads/")
        if not keys and not clean_branch:
            return
        now = _utc_iso()
        with self.db.tx() as conn:
            clauses: list[str] = []
            params: list[Any] = [check_name, now, webhook_id]
            if keys:
                placeholders = ", ".join("?" for _ in keys)
                clauses.append(f"match_key IN ({placeholders})")
                params.extend(keys)
            if clean_branch:
                clauses.append("branch = ?")
                params.append(clean_branch)
            where_match = " OR ".join(clauses)
            conn.execute(
                f"""
                UPDATE webhook_ci_state
                SET retries = 0, escalated = 0, last_check_name = ?, last_conclusion = 'success', updated_at = ?
                WHERE webhook_id = ? AND ({where_match})
                """,  # nosec B608  # where_match built from constant predicates and '?' placeholders
                params,
            )

    def get_webhook_ci_state(self, webhook_id: str, match_key: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM webhook_ci_state WHERE webhook_id = ? AND match_key = ?",
                (webhook_id, match_key),
            ).fetchone()
        return dict(row) if row is not None else None
