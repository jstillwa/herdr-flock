"""Batch persistence, slot planning, runtime enrichment, and reused-lead dispatch."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from herdr_team._runtime_fingerprint import extract_runtime_from_terminal
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands import assign as _assign_cmd
from herdr_team.commands._common import CliError
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_send
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, InvalidIdentityError
from herdr_team.teams import TeamMember, TeamPreset
from herdr_team.terminals import normalize_repo_path


def resolve_lead_slug(preset: TeamPreset) -> str:
    if preset.lead:
        return preset.lead
    for member in preset.members:
        if member.role.strip().lower() == "orchestrator" or member.agent == "orchestrator":
            return member.agent
    return preset.members[0].agent


def build_lead_task(preset_slug: str, clean_bead_id: str | None, extra_task: str) -> str | None:
    parts: list[str] = []
    if clean_bead_id:
        parts.append(f"Lead team '{preset_slug}' using the team roster above.")
    if extra_task and extra_task.strip():
        parts.append(extra_task.strip())
    return "\n\n".join(parts) if parts else None


def notify_floor_teammates(
    lead_terminal: str,
    preset_slug: str,
    live_teammates: list[dict[str, str]],
    hc_runner: HcRunner | None,
    *,
    identity_ctx: IdentityContext | None = None,
) -> None:
    if not (lead_terminal and live_teammates):
        return
    note_lines = [f"[kind=note: terminal, do not reply with ack] Floor team '{preset_slug}' is live. Active teammates:"]
    for tm in live_teammates:
        role_part = f" ({tm['role']})" if tm["role"] else ""
        note_lines.append(f"- {tm['agent']} -> {tm['terminal']}{role_part}")
    try:
        send_target = identity_ctx.route_for_terminal(lead_terminal) if identity_ctx is not None else lead_terminal
        hc_send(send_target, "\n".join(note_lines), runner=hc_runner)
    except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError):
        return


def resolve_floor_member_machine(
    ov: dict[str, Any] | None,
    *,
    on: str | None,
    member: TeamMember | None,
    preset: TeamPreset,
) -> str | None:
    ov_machine = (ov or {}).get("machine")
    if ov_machine == "default":
        return on or preset.default_machine
    if ov_machine:
        return ov_machine
    return on or (member.machine if member else None) or preset.default_machine


def resolve_lead_launch_target(
    eff_mode: str,
    preset: TeamPreset,
    on: str | None,
    overrides: dict[str, dict[str, Any]],
    bead_id: str | None,
) -> tuple[bool, str | None]:
    """Return `(spawns_lead, raw_on)` for the Lead that launch mode `eff_mode` spawns (single source for all modes)."""
    if eff_mode == "fanout":
        selected = [m for m in preset.members if m.auto_spawn] or list(preset.members)
        lead_member = next((m for m in selected if preset.lead and m.agent == preset.lead), None)
        if bead_id or lead_member is None:
            return False, None
        base_on = on or lead_member.machine or preset.default_machine
    elif eff_mode == "team":
        lead_slug = resolve_lead_slug(preset)
        member = next((m for m in preset.members if m.agent == lead_slug), None)
        return True, resolve_floor_member_machine(overrides.get(lead_slug), on=on, member=member, preset=preset)
    else:
        base_on = on or preset.default_machine
    ov_machine = (overrides.get(resolve_lead_slug(preset)) or {}).get("machine")
    return True, (ov_machine if ov_machine and ov_machine != "default" else base_on)


def resolve_target_repo(
    cfg: TeamConfig,
    repo: str | None,
    canonical_machine: str,
    identity_ctx: IdentityContext,
) -> str:
    alias = identity_ctx.machine_to_alias.get(canonical_machine, "")
    is_local = canonical_machine == identity_ctx.own_machine
    cfg_aliases = ("local",) if is_local else ((alias,) if alias else ())
    raw = cfg.resolve_repo(repo, canonical_machine, aliases=cfg_aliases)
    if is_local and raw.startswith("~"):
        raw = str(Path(raw).expanduser())
    return normalize_repo_path(raw)


def build_planned_slots(
    preset: TeamPreset,
    *,
    mode: str,
    lead_slug: str,
) -> list[dict[str, Any]]:
    """Expand a team preset into ordered per-instance launch slots."""
    slots: list[dict[str, Any]] = []
    if mode == "team":
        slots.append(
            {
                "slot": 0,
                "agent": lead_slug,
                "instance": 0,
                "is_lead": True,
                "child_bead_id": "",
                "run_id": "",
                "terminal": "",
                "reused": False,
                "status": "pending",
            }
        )
        for member in preset.members:
            if member.agent == lead_slug:
                continue
            for idx in range(member.count):
                slots.append(
                    {
                        "slot": len(slots),
                        "agent": member.agent,
                        "instance": idx,
                        "is_lead": False,
                        "child_bead_id": "",
                        "run_id": "",
                        "terminal": "",
                        "reused": False,
                        "status": "pending",
                    }
                )
        return slots

    if mode == "lead":
        slots.append(
            {
                "slot": 0,
                "agent": lead_slug,
                "instance": 0,
                "is_lead": True,
                "child_bead_id": "",
                "run_id": "",
                "terminal": "",
                "reused": False,
                "status": "pending",
            }
        )
        return slots

    selected = [m for m in preset.members if m.auto_spawn] or list(preset.members)
    for member in selected:
        is_lead = bool(preset.lead and member.agent == preset.lead)
        for idx in range(member.count):
            slots.append(
                {
                    "slot": len(slots),
                    "agent": member.agent,
                    "instance": idx,
                    "is_lead": is_lead,
                    "child_bead_id": "",
                    "run_id": "",
                    "terminal": "",
                    "reused": False,
                    "status": "pending",
                }
            )
    return slots


def compute_launch_key(
    *,
    team_slug: str,
    mode: str,
    bead_id: str | None,
    project: str,
    repo: str | None,
    extra_task: str,
    slots: list[dict[str, Any]],
) -> str:
    """Compute a deterministic key identifying a resumable team launch batch."""
    clean_bead = (bead_id or "").strip()
    if clean_bead:
        basis: dict[str, Any] = {
            "team": team_slug,
            "mode": mode,
            "bead_id": clean_bead,
            "project": project,
        }
    else:
        basis = {
            "team": team_slug,
            "mode": mode,
            "bead_id": "",
            "project": project,
            "repo": (repo or "").strip(),
            "task": (extra_task or "").strip(),
            "agents": [str(s["agent"]) for s in slots],
        }
    encoded = json.dumps(basis, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def init_or_resume_batch(
    hub_client: HubClient,
    *,
    team_slug: str,
    mode: str,
    bead_id: str | None,
    project: str,
    repo: str | None,
    launch_key: str,
    planned_slots: list[dict[str, Any]],
    batch_id: str | None = None,
    resume: bool = True,
) -> tuple[dict[str, Any], bool]:
    """Load an explicit/resumable batch or create a new persisted launch batch."""
    planned_agents = [str(s["agent"]) for s in planned_slots]
    if batch_id:
        try:
            existing = hub_client.get_team_launch_batch(batch_id)
        except HubError as exc:
            if exc.status_code == 404:
                raise CliError(
                    f"Launch batch '{batch_id}' not found",
                    payload={"error": "launch_batch_not_found", "batch_id": batch_id},
                ) from exc
            raise
        if existing.get("team_slug") != team_slug or existing.get("mode") != mode:
            raise CliError(
                f"Launch batch '{batch_id}' belongs to {existing.get('team_slug')} ({existing.get('mode')}), "
                f"not {team_slug} ({mode})",
                payload={"error": "launch_batch_mismatch", "batch_id": batch_id},
            )
        clean_bead = (bead_id or "").strip()
        existing_bead = str(existing.get("bead_id") or "").strip()
        existing_project = str(existing.get("project") or "").strip()
        existing_key = str(existing.get("launch_key") or "").strip()
        if existing_bead != clean_bead or existing_project != project or (existing_key and existing_key != launch_key):
            raise CliError(
                f"Launch batch '{batch_id}' scope (bead='{existing_bead}', project='{existing_project}') "
                f"does not match requested scope (bead='{clean_bead}', project='{project}')",
                payload={"error": "launch_batch_mismatch", "batch_id": batch_id},
            )
        if existing.get("status") == "completed":
            raise CliError(
                f"Launch batch '{batch_id}' is already completed",
                payload={"error": "launch_batch_completed", "batch_id": batch_id},
            )
        batch_agents = [str(m.get("agent") or "") for m in (existing.get("members") or [])]
        if batch_agents != planned_agents:
            raise CliError(
                f"Launch batch '{batch_id}' member slots no longer match preset '{team_slug}'",
                payload={"error": "launch_batch_mismatch", "batch_id": batch_id},
            )
        updated = hub_client.update_team_launch_batch(batch_id, status="in_progress", last_error="")
        updated["_persisted"] = True
        return updated, True

    if resume:
        try:
            existing = hub_client.find_resumable_team_launch_batch(launch_key)
        except HubError as exc:
            if exc.status_code == 404:
                existing = None
            else:
                raise
        if existing is not None:
            batch_agents = [str(m.get("agent") or "") for m in (existing.get("members") or [])]
            if batch_agents == planned_agents:
                updated = hub_client.update_team_launch_batch(str(existing["id"]), status="in_progress", last_error="")
                updated["_persisted"] = True
                return updated, True

    try:
        created = hub_client.create_team_launch_batch(
            {
                "team_slug": team_slug,
                "mode": mode,
                "bead_id": (bead_id or "").strip(),
                "project": project,
                "repo": (repo or "").strip(),
                "launch_key": launch_key,
                "members": planned_slots,
            }
        )
        created["_persisted"] = True
        return created, False
    except HubError as exc:
        if exc.status_code == 404:
            return {
                "id": "",
                "team_slug": team_slug,
                "mode": mode,
                "bead_id": (bead_id or "").strip(),
                "project": project,
                "repo": (repo or "").strip(),
                "launch_key": launch_key,
                "status": "in_progress",
                "lead_terminal": "",
                "lead_was_started": False,
                "lead_dispatched": False,
                "members": [dict(s) for s in planned_slots],
                "last_error": "",
                "_persisted": False,
            }, False
        raise


def persist_batch(hub_client: HubClient, batch: dict[str, Any], **updates: Any) -> None:
    """Update in-memory batch state and persist to team-hub when supported."""
    for key, val in updates.items():
        batch[key] = val
    bid = str(batch.get("id") or "").strip()
    if not bid or batch.get("_persisted") is False:
        return
    try:
        hub_client.update_team_launch_batch(bid, **updates)
    except HubError as exc:
        if exc.status_code != 404:
            raise


def raise_partial_launch_error(
    exc: Exception,
    *,
    batch: dict[str, Any],
    team_slug: str,
    mode: str,
    parent_bead: str | None = None,
    lead_terminal: str = "",
    runs: list[dict[str, Any]] | None = None,
    reused: list[dict[str, Any]] | None = None,
    mismatches: list[dict[str, Any]] | None = None,
    failed_member: dict[str, Any] | None = None,
) -> NoReturn:
    """Wrap a mid-launch error with resumable batch state and partial resource context."""
    cause_payload = (
        dict(exc.payload)
        if isinstance(exc, CliError) and isinstance(exc.payload, dict)
        else {"error": type(exc).__name__, "detail": str(exc)}
    )
    child_beads = [str(m["child_bead_id"]) for m in (batch.get("members") or []) if m.get("child_bead_id")]
    has_partial_state = bool(runs or reused or child_beads)
    err_code = "partial_team_launch" if has_partial_state else str(cause_payload.get("error") or "team_launch_failed")
    payload: dict[str, Any] = {
        "error": err_code,
        "detail": str(exc),
        "batch_id": str(batch.get("id") or ""),
        "team": team_slug,
        "mode": mode,
        "resumable": bool(batch.get("id")),
        "runs": list(runs or ()),
        "reused": list(reused or ()),
        "child_beads": child_beads,
        "cause": cause_payload,
    }
    if parent_bead:
        payload["parent_bead"] = parent_bead
    if lead_terminal:
        payload["lead_terminal"] = lead_terminal
    if mismatches:
        payload["mismatches"] = list(mismatches)
    if failed_member is not None:
        payload["failed_member"] = failed_member
    raise CliError(str(exc), payload=payload) from exc


def make_runtime_enricher(
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext,
) -> Callable[[dict[str, Any]], None]:
    """Return a lazy candidate enricher that inspects `hc get` when runtime metadata is missing."""
    cache: dict[str, dict[str, Any]] = {}

    def _enrich(item: dict[str, Any]) -> None:
        addr = str(item.get("terminal") or "").strip()
        if not addr:
            return
        if addr not in cache:
            try:
                route_addr = identity_ctx.route_for_terminal(addr)
                detail = hc_get(route_addr, runner=hc_runner)
                cache[addr] = extract_runtime_from_terminal(detail) if isinstance(detail, dict) else {}
            except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError):
                cache[addr] = {}
        info = cache[addr]
        if info.get("harness"):
            item["harness"] = info["harness"]
        if info.get("model"):
            item["model"] = info["model"]
        if info.get("thinking_known"):
            item["thinking"] = info.get("thinking", "")
            item["thinking_known"] = True
        if info.get("bypass_permissions") is not None:
            item["bypass_permissions"] = info["bypass_permissions"]

    return _enrich


def dispatch_reused_lead(
    *,
    matched_lead: dict[str, Any],
    preset_slug: str,
    lead_slug: str,
    clean_bead_id: str | None,
    extra_task: str,
    lead_ov_prompt: str,
    live_teammates: list[dict[str, str]],
    effective_project: str,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    agent_dirs: list[Any] | None,
    identity_ctx: IdentityContext,
    snapshot: dict[str, Any],
    all_runs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Dispatch a bead and/or ad-hoc task to a reused persistent floor lead via assign."""
    lead_extra_parts = [p for p in (extra_task.strip(), lead_ov_prompt.strip()) if p]
    lead_extra_task = "\n\n".join(lead_extra_parts)
    teammate_lines = [
        f"- {tm['agent']} -> {tm['terminal']}" + (f" ({tm['role']})" if tm["role"] else "") for tm in live_teammates
    ]
    if clean_bead_id:
        if bd_client is None:
            raise ValueError("bd_client is required when bead_id is provided")
        note_parts = [f"Lead team '{preset_slug}'."]
        if lead_extra_task:
            note_parts.append(lead_extra_task)
        if teammate_lines:
            note_parts.append("Active teammates:\n" + "\n".join(teammate_lines))
        return _assign_cmd.assign_bead(
            agent_name=lead_slug,
            bead_id=clean_bead_id,
            cfg=cfg,
            bd_client=bd_client,
            hub_client=hub_client,
            project=effective_project or None,
            note="\n\n".join(note_parts),
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            agents_dirs=agent_dirs,
            identity_ctx=identity_ctx,
            matched_target=matched_lead,
            snapshot=snapshot,
            active_runs=all_runs,
        )
    if lead_extra_task:
        task_parts = [f"Lead team '{preset_slug}' task:", lead_extra_task]
        if teammate_lines:
            task_parts.append("Active teammates:\n" + "\n".join(teammate_lines))
        return _assign_cmd.assign_task(
            agent_name=lead_slug,
            task="\n\n".join(task_parts),
            cfg=cfg,
            hub_client=hub_client,
            bd_client=bd_client,
            project=effective_project or None,
            hc_runner=hc_runner,
            identity_ctx=identity_ctx,
            matched_target=matched_lead,
            snapshot=snapshot,
            active_runs=all_runs,
        )
    return None
