"""Automations, wave queries, and automation execution history repository."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.dispatch import validate_dispatch_target
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.hub.store_wave import (
    apply_wave_row_fields,
    apply_wave_update_validation,
    prepare_wave_create_fields,
    validate_wave_max_concurrent_runs,
)
from herdr_team.identity import (
    IdentityUnresolvedError,
    InvalidIdentityError,
    is_canonical_terminal,
    validate_durable_machine,
)
from herdr_team.schedules import (
    compute_next_run_at,
    describe_schedule,
    validate_schedule,
)

_COPILOT_SCHEDULE_MODES = frozenset({"shepherd_digest", "shepherd_memory_upkeep"})
_AUTOMATION_UPDATE_FIELDS = frozenset(
    {
        "name",
        "agent",
        "machine",
        "repo",
        "prompt",
        "interval_sec",
        "enabled",
        "next_run_at",
        "last_run_at",
        "schedule_kind",
        "schedule_spec",
        "timezone",
        "target_mode",
        "team_slug",
        "project",
        "bypass_permissions",
        "allow_unscoped",
        "no_worktree",
        "kind",
        "epic_id",
        "auto_merge",
        "merge_into",
        "max_concurrent_runs",
    }
)


def _normalize_utc_iso(value: Any, field_name: str = "next_run_at") -> str:
    if not isinstance(value, str):
        raise _BadRequest(f"{field_name}_must_be_string")
    clean = value.strip()
    if not clean:
        raise _BadRequest(f"invalid_{field_name}")
    try:
        parsed = _parse_iso(clean)
    except ValueError as exc:
        raise _BadRequest(f"invalid_{field_name}: {exc}") from exc
    return _utc_iso(parsed.astimezone(UTC))


class AutomationsRepo:
    """Composed repository for automations, wave automation queries, and execution history."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_automation(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d.pop("claim_token", None)
        d.pop("claim_expires_at", None)
        d["enabled"] = bool(d["enabled"])
        d["bypass_permissions"] = bool(d.get("bypass_permissions", 0))
        d["allow_unscoped"] = bool(d.get("allow_unscoped", 0))
        d["no_worktree"] = bool(d.get("no_worktree", 0))
        d.setdefault("schedule_kind", "interval")
        d.setdefault("schedule_spec", "")
        d.setdefault("timezone", "UTC")
        d.setdefault("target_mode", "temp")
        d.setdefault("team_slug", "")
        d.setdefault("project", "")
        d.setdefault("identity_state", "canonical")
        d["schedule_label"] = describe_schedule(
            str(d.get("schedule_kind") or "interval"),
            str(d.get("schedule_spec") or ""),
            int(d.get("interval_sec") or 3600),
            str(d.get("timezone") or "UTC"),
        )
        apply_wave_row_fields(d)
        return d

    def list_automations_locked(self) -> list[dict[str, Any]]:
        rows = self.db.conn.execute("SELECT * FROM automations ORDER BY created_at DESC").fetchall()
        return attach_repair_metadata(
            self.db.conn,
            "automations",
            [self._row_to_automation(r) for r in rows],
        )

    def list_automations(self) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_automations_locked()

    def get_automation(self, aid: str) -> dict[str, Any] | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            if row is None:
                return None
            return attach_repair_metadata(
                self.db.conn,
                "automations",
                [self._row_to_automation(row)],
            )[0]

    def create_automation(
        self,
        *,
        name: str,
        agent: str = "",
        prompt: str = "",
        machine: str = "",
        repo: str = "",
        interval_sec: int = 3600,
        enabled: bool = True,
        next_run_at: str | None = None,
        schedule_kind: str = "interval",
        schedule_spec: str = "",
        timezone: str = "UTC",
        target_mode: str = "temp",
        team_slug: str = "",
        project: str = "",
        bypass_permissions: bool = False,
        allow_unscoped: bool = False,
        no_worktree: bool = False,
        kind: str = "schedule",
        epic_id: str = "",
        merge_into: str = "",
        auto_merge: bool | None = None,
        max_concurrent_runs: int | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise _BadRequest("name is required")
        wf = prepare_wave_create_fields(
            kind=kind,
            epic_id=epic_id,
            merge_into=merge_into,
            auto_merge=auto_merge,
            max_concurrent_runs=max_concurrent_runs,
            prompt=prompt,
        )
        clean_kind, clean_epic, clean_merge_into = wf["kind"], wf["epic_id"], wf["merge_into"]
        eff_auto_merge, eff_max_runs, clean_prompt = wf["auto_merge"], wf["max_concurrent_runs"], wf["prompt"]

        clean_mode, clean_agent, clean_team, clean_project = validate_dispatch_target(
            target_mode,
            agent,
            team_slug,
            project,
            default_mode="temp",
            allow_default=False,
            allow_empty_agent=(clean_kind == "wave"),
            allow_shepherd_digest=True,
        )
        clean_machine = (machine or "").strip()
        if self.db.strict_identity:
            clean_machine = validate_durable_machine(clean_machine, field_name="automations.machine")
        eff_bypass = _parse_bool(bypass_permissions, "bypass_permissions", default=False)
        eff_allow_unscoped = _parse_bool(allow_unscoped, "allow_unscoped", default=False)
        eff_no_worktree = _parse_bool(no_worktree, "no_worktree", default=False)
        try:
            norm_kind, norm_spec, norm_interval, norm_tz = validate_schedule(
                schedule_kind,
                schedule_spec,
                interval_sec,
                timezone,
            )
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc

        aid = secrets.token_hex(6)
        now_dt = _utc_now()
        now = _utc_iso(now_dt)
        if next_run_at is not None:
            next_at = _normalize_utc_iso(next_run_at, "next_run_at")
        elif clean_kind == "wave":
            next_at = now
        else:
            try:
                next_at = compute_next_run_at(
                    norm_kind,
                    norm_spec,
                    interval_sec=norm_interval,
                    timezone=norm_tz,
                    after_dt=now_dt,
                )
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc

        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO automations (
                    id, name, agent, machine, repo, prompt, interval_sec,
                    enabled, next_run_at, last_run_at, created_at, updated_at,
                    schedule_kind, schedule_spec, timezone, target_mode,
                    team_slug, project, bypass_permissions, allow_unscoped,
                    kind, epic_id, auto_merge, merge_into, max_concurrent_runs, no_worktree
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    clean_name,
                    clean_agent,
                    clean_machine,
                    (repo or "").strip(),
                    clean_prompt,
                    norm_interval,
                    1 if enabled else 0,
                    next_at,
                    now,
                    now,
                    norm_kind,
                    norm_spec,
                    norm_tz,
                    clean_mode,
                    clean_team,
                    clean_project,
                    1 if eff_bypass else 0,
                    1 if eff_allow_unscoped else 0,
                    clean_kind,
                    clean_epic,
                    1 if eff_auto_merge else 0,
                    clean_merge_into,
                    eff_max_runs,
                    1 if eff_no_worktree else 0,
                ),
            )
            row = conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            assert row is not None
            return self._row_to_automation(row)

    def update_automation(self, aid: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        now_dt = _utc_now()
        now = _utc_iso(now_dt)
        raw_updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in _AUTOMATION_UPDATE_FIELDS:
                continue
            if k == "enabled":
                raw_updates[k] = 1 if _parse_bool(v, "enabled") else 0
            elif k in ("bypass_permissions", "allow_unscoped", "auto_merge", "no_worktree"):
                raw_updates[k] = 1 if _parse_bool(v, k) else 0
            elif k == "interval_sec":
                raw_updates[k] = _parse_int(v, "interval_sec", minimum=1)
            elif k == "max_concurrent_runs":
                raw_updates[k] = validate_wave_max_concurrent_runs(v)
            elif k == "next_run_at":
                raw_updates[k] = _normalize_utc_iso(v, "next_run_at")
            elif k == "last_run_at":
                raw_updates[k] = None if v is None else _normalize_utc_iso(v, "last_run_at")
            elif k in (
                "name",
                "agent",
                "machine",
                "repo",
                "prompt",
                "schedule_kind",
                "schedule_spec",
                "timezone",
                "target_mode",
                "team_slug",
                "project",
                "kind",
                "epic_id",
                "merge_into",
            ):
                if v is None:
                    raw_updates[k] = ""
                elif not isinstance(v, str):
                    raise _BadRequest(f"{k}_must_be_string")
                else:
                    raw_updates[k] = v.strip()
            else:
                raw_updates[k] = v

        if self.db.strict_identity and "machine" in raw_updates:
            raw_updates["machine"] = validate_durable_machine(
                raw_updates["machine"],
                field_name="automations.machine",
            )

        with self.db.tx() as conn:
            existing = conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                return None

            ex = dict(existing)
            if str(ex.get("identity_state") or "canonical") == "unresolved" and "machine" in raw_updates:
                conn.execute("ROLLBACK")
                raise IdentityUnresolvedError(
                    f"Automation '{aid}' has unresolved identity and must be repaired before modifying machine"
                )
            merged_name = raw_updates.get("name", ex["name"])
            if not str(merged_name).strip():
                raise _BadRequest("name must be non-empty")
            merged_kind = apply_wave_update_validation(ex, raw_updates)
            merged_prompt = raw_updates.get("prompt", ex["prompt"])

            merged_mode, merged_agent, merged_team, clean_project = validate_dispatch_target(
                raw_updates["target_mode"] if "target_mode" in raw_updates else ex.get("target_mode"),
                str(raw_updates.get("agent", ex["agent"])),
                str(raw_updates.get("team_slug", ex.get("team_slug") or "")),
                str(raw_updates.get("project", ex.get("project") or "")),
                default_mode="temp",
                allow_default=("target_mode" not in raw_updates),
                allow_empty_agent=(merged_kind == "wave"),
                allow_shepherd_digest=True,
            )

            old_kind = str(ex.get("schedule_kind") or "interval").strip().lower()
            old_spec = str(ex.get("schedule_spec") or "")
            old_interval = int(ex.get("interval_sec") or 3600)
            old_tz = str(ex.get("timezone") or "UTC")

            cand_kind = str(raw_updates.get("schedule_kind", old_kind)).strip().lower()
            cand_spec = str(raw_updates.get("schedule_spec", old_spec))
            cand_interval = int(raw_updates.get("interval_sec", old_interval))
            cand_tz = str(raw_updates.get("timezone", old_tz))

            try:
                norm_kind, norm_spec, norm_interval, norm_tz = validate_schedule(
                    cand_kind,
                    cand_spec,
                    cand_interval,
                    cand_tz,
                )
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc

            updates = dict(raw_updates)
            if "name" in updates:
                updates["name"] = str(merged_name).strip()
            if "kind" in updates:
                updates["kind"] = merged_kind
            if "prompt" in updates:
                updates["prompt"] = str(merged_prompt).strip()
            if "target_mode" in updates:
                updates["target_mode"] = merged_mode
            if "agent" in updates or (
                merged_mode in _COPILOT_SCHEDULE_MODES and not str(ex.get("agent") or "").strip()
            ):
                updates["agent"] = merged_agent
            if "team_slug" in updates:
                updates["team_slug"] = merged_team
            if "project" in updates:
                updates["project"] = clean_project
            if any(k in raw_updates for k in ("schedule_kind", "schedule_spec", "interval_sec", "timezone")):
                updates["schedule_kind"] = norm_kind
                updates["schedule_spec"] = norm_spec
                updates["interval_sec"] = norm_interval
                updates["timezone"] = norm_tz

            old_enabled = bool(ex.get("enabled", 1))
            new_enabled = bool(updates.get("enabled", old_enabled))
            calendar_changed = norm_kind != old_kind or norm_spec != old_spec or norm_tz != old_tz
            try:
                ex_next_is_future = _parse_iso(str(ex.get("next_run_at") or "")).astimezone(UTC) > now_dt
            except ValueError:
                ex_next_is_future = str(ex.get("next_run_at") or "") > now
            interval_changed_while_future = norm_interval != old_interval and ex_next_is_future
            re_enabled = (not old_enabled) and new_enabled
            if "next_run_at" not in raw_updates and (calendar_changed or interval_changed_while_future or re_enabled):
                if merged_kind == "wave":
                    updates["next_run_at"] = now
                else:
                    try:
                        updates["next_run_at"] = compute_next_run_at(
                            norm_kind,
                            norm_spec,
                            interval_sec=norm_interval,
                            timezone=norm_tz,
                            after_dt=now_dt,
                        )
                    except ValueError as exc:
                        raise _BadRequest(str(exc)) from exc

            updates["updated_at"] = now
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE automations SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [aid],
            )
            updated = conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            assert updated is not None
            return self._row_to_automation(updated)

    def delete_automation(self, aid: str) -> bool:
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute("DELETE FROM automations WHERE id = ?", (aid,))
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
            return cur.rowcount > 0

    def list_due_automations(self, now_iso: str) -> list[dict[str, Any]]:
        now_utc = _normalize_utc_iso(now_iso, "now_iso")
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT * FROM automations
                WHERE enabled = 1
                  AND identity_state = 'canonical'
                  AND next_run_at <= ?
                  AND (claim_token = '' OR claim_expires_at IS NULL OR claim_expires_at <= ?)
                ORDER BY next_run_at ASC
                """,
                (now_utc, now_utc),
            ).fetchall()
        return [self._row_to_automation(r) for r in rows]

    def list_enabled_wave_automations(self, now_iso: str | None = None) -> list[dict[str, Any]]:
        if now_iso is None:
            now_utc = _utc_iso()
        else:
            try:
                now_utc = _utc_iso(_parse_iso(now_iso))
            except ValueError as exc:
                raise _BadRequest(f"invalid_now_iso: {exc}") from exc
        with self.db.lock:
            rows = self.db.conn.execute(
                """
                SELECT * FROM automations
                WHERE enabled = 1
                  AND kind = 'wave'
                  AND identity_state = 'canonical'
                  AND (claim_token = '' OR claim_expires_at IS NULL OR claim_expires_at <= ?)
                ORDER BY created_at ASC
                """,
                (now_utc,),
            ).fetchall()
        return [self._row_to_automation(r) for r in rows]

    def claim_automation_run(
        self,
        aid: str,
        *,
        trigger_source: str = "schedule",
        now_dt: datetime | None = None,
        lease_sec: float = 300.0,
    ) -> tuple[str, dict[str, Any] | None]:
        ref_dt = (now_dt or _utc_now()).astimezone(UTC)
        now_iso = _utc_iso(ref_dt)
        claim_token = secrets.token_hex(8)
        lease_until = _utc_iso(ref_dt + timedelta(seconds=max(1.0, float(lease_sec))))

        with self.db.tx(bump_revision=False) as conn:
            row = conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return "not_found", None

            auto = self._row_to_automation(row)
            if auto.get("identity_state") == "unresolved":
                conn.execute("ROLLBACK")
                return "identity_unresolved", auto
            existing_token = str(row["claim_token"] or "")
            existing_exp_raw = str(row["claim_expires_at"] or "")
            if existing_token:
                lease_active = False
                if existing_exp_raw:
                    try:
                        lease_active = _parse_iso(existing_exp_raw).astimezone(UTC) > ref_dt
                    except ValueError:
                        lease_active = False
                if lease_active:
                    conn.execute("ROLLBACK")
                    return "already_running", auto

            if trigger_source == "wave" and (not auto["enabled"] or auto.get("kind") != "wave"):
                conn.execute("ROLLBACK")
                return "not_due", auto

            if trigger_source == "schedule":
                if not auto["enabled"]:
                    conn.execute("ROLLBACK")
                    return "not_due", auto
                due = False
                raw_next = str(row["next_run_at"] or "").strip()
                if raw_next:
                    try:
                        due = _parse_iso(raw_next).astimezone(UTC) <= ref_dt
                    except ValueError:
                        due = raw_next <= now_iso
                if not due:
                    conn.execute("ROLLBACK")
                    return "not_due", auto

            try:
                next_iso = compute_next_run_at(
                    str(auto.get("schedule_kind") or "interval"),
                    str(auto.get("schedule_spec") or ""),
                    interval_sec=max(1, int(auto.get("interval_sec") or 3600)),
                    timezone=str(auto.get("timezone") or "UTC"),
                    after_dt=ref_dt,
                )
            except Exception as exc:
                ar_id = secrets.token_hex(6)
                conn.execute(
                    """
                    INSERT INTO automation_runs (
                        id, automation_id, status, run_id, summary, error,
                        started_at, ended_at, trigger_source, terminal, bead_id
                    ) VALUES (?, ?, 'failed', '', '', ?, ?, ?, ?, '', '')
                    """,
                    (ar_id, aid, f"invalid_schedule: {exc}", now_iso, now_iso, trigger_source),
                )
                if trigger_source == "schedule":
                    fallback_sec = max(1, int(auto.get("interval_sec") or 3600))
                    fallback_next = _utc_iso(ref_dt + timedelta(seconds=fallback_sec))
                    conn.execute(
                        "UPDATE automations SET last_run_at = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                        (now_iso, fallback_next, now_iso, aid),
                    )
                ar_row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (ar_id,)).fetchone()
                self.db.advance_revision_locked()
                return "invalid_schedule", dict(ar_row) if ar_row is not None else None

            if trigger_source == "schedule":
                cur = conn.execute(
                    """
                    UPDATE automations
                    SET last_run_at = ?,
                        next_run_at = ?,
                        claim_token = ?,
                        claim_expires_at = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND enabled = 1
                      AND (claim_token = '' OR claim_expires_at IS NULL OR claim_expires_at <= ?)
                    """,
                    (now_iso, next_iso, claim_token, lease_until, now_iso, aid, now_iso),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE automations
                    SET last_run_at = ?,
                        next_run_at = ?,
                        claim_token = ?,
                        claim_expires_at = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND (claim_token = '' OR claim_expires_at IS NULL OR claim_expires_at <= ?)
                    """,
                    (now_iso, next_iso, claim_token, lease_until, now_iso, aid, now_iso),
                )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return "already_running", None

            ar_id = secrets.token_hex(6)
            conn.execute(
                """
                INSERT INTO automation_runs (
                    id, automation_id, status, run_id, summary, error,
                    started_at, ended_at, trigger_source, terminal, bead_id
                ) VALUES (?, ?, 'triggered', '', '', '', ?, NULL, ?, '', '')
                """,
                (ar_id, aid, now_iso, trigger_source),
            )
            updated_auto = conn.execute("SELECT * FROM automations WHERE id = ?", (aid,)).fetchone()
            ar_row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (ar_id,)).fetchone()
            assert updated_auto is not None and ar_row is not None
            self.db.advance_revision_locked()
            return "ok", {
                "automation": self._row_to_automation(updated_auto),
                "automation_run": dict(ar_row),
                "claim_token": claim_token,
            }

    def renew_automation_claim(
        self,
        aid: str,
        claim_token: str,
        *,
        now_dt: datetime | None = None,
        lease_sec: float = 300.0,
    ) -> bool:
        """Extend claim_expires_at while the claiming worker is still executing."""
        if not aid or not claim_token:
            return False
        ref_dt = (now_dt or _utc_now()).astimezone(UTC)
        lease_until = _utc_iso(ref_dt + timedelta(seconds=max(1.0, float(lease_sec))))
        with self.db.tx(bump_revision=False) as conn:
            cur = conn.execute(
                "UPDATE automations SET claim_expires_at = ? WHERE id = ? AND claim_token = ?",
                (lease_until, aid, claim_token),
            )
            if cur.rowcount == 0:
                conn.execute("ROLLBACK")
                return False
            return True

    def finish_automation_run(
        self,
        aid: str,
        ar_id: str,
        *,
        claim_token: str,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {"status", "run_id", "summary", "error", "ended_at", "trigger_source", "terminal", "bead_id"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if self.db.strict_identity and updates.get("terminal"):
            term_val = str(updates["terminal"]).strip()
            if not is_canonical_terminal(term_val):
                raise InvalidIdentityError(
                    f"automation_runs.terminal must be empty or 'core:<id>/<terminal-id>', got {term_val!r}"
                )
            updates["terminal"] = term_val
        with self.db.tx(bump_revision=False) as conn:
            changed = False
            if updates:
                assignments = ", ".join(f"{k} = ?" for k in updates)
                cur = conn.execute(
                    f"UPDATE automation_runs SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                    list(updates.values()) + [ar_id],
                )
                changed = changed or cur.rowcount > 0
            cur_claim = conn.execute(
                """
                UPDATE automations
                SET claim_token = '', claim_expires_at = NULL
                WHERE id = ? AND claim_token = ?
                """,
                (aid, claim_token),
            )
            changed = changed or cur_claim.rowcount > 0
            if changed:
                self.db.advance_revision_locked()
            row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (ar_id,)).fetchone()
        return dict(row) if row is not None else None

    def record_automation_run(
        self,
        *,
        automation_id: str,
        status: str,
        run_id: str = "",
        summary: str = "",
        error: str = "",
        started_at: str | None = None,
        ended_at: str | None = None,
        trigger_source: str = "schedule",
        terminal: str = "",
        bead_id: str = "",
    ) -> dict[str, Any]:
        clean_term = (terminal or "").strip()
        if self.db.strict_identity and clean_term and not is_canonical_terminal(clean_term):
            raise InvalidIdentityError(
                f"automation_runs.terminal must be empty or 'core:<id>/<terminal-id>', got {clean_term!r}"
            )
        ar_id = secrets.token_hex(6)
        now = started_at or _utc_iso()
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO automation_runs (
                    id, automation_id, status, run_id, summary, error,
                    started_at, ended_at, trigger_source, terminal, bead_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ar_id,
                    automation_id,
                    status,
                    run_id,
                    summary,
                    error,
                    now,
                    ended_at,
                    trigger_source,
                    clean_term,
                    bead_id,
                ),
            )
            row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (ar_id,)).fetchone()
            assert row is not None
            return dict(row)

    def update_automation_run(self, ar_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"status", "run_id", "summary", "error", "ended_at", "trigger_source", "terminal", "bead_id"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return None
        if self.db.strict_identity and updates.get("terminal"):
            term_val = str(updates["terminal"]).strip()
            if not is_canonical_terminal(term_val):
                raise InvalidIdentityError(
                    f"automation_runs.terminal must be empty or 'core:<id>/<terminal-id>', got {term_val!r}"
                )
            updates["terminal"] = term_val
        with self.db.tx(bump_revision=False) as conn:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            cur = conn.execute(
                f"UPDATE automation_runs SET {assignments} WHERE id = ?",  # nosec B608  # assignments keys from allowlist
                list(updates.values()) + [ar_id],
            )
            if cur.rowcount > 0:
                self.db.advance_revision_locked()
                row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (ar_id,)).fetchone()
                return dict(row) if row is not None else None
            conn.execute("ROLLBACK")
            return None

    def list_automation_runs_locked(
        self,
        automation_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        eff_limit = _clamp_limit(limit)
        if automation_id:
            sql = "SELECT * FROM automation_runs WHERE automation_id = ? ORDER BY started_at DESC LIMIT ?"
            params: list[Any] = [automation_id, eff_limit]
        else:
            sql = "SELECT * FROM automation_runs ORDER BY started_at DESC LIMIT ?"
            params = [eff_limit]
        rows = self.db.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def list_automation_runs(
        self,
        automation_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.db.lock:
            return self.list_automation_runs_locked(automation_id=automation_id, limit=limit)
