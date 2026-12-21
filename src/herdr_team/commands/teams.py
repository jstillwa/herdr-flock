"""Team preset management and launch commands (`teams list/show/save/launch/sync/delete`)."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from herdr_team._herdr_space_adopt import _space_error, verify_explicit_herdr_space
from herdr_team._runtime_fingerprint import (
    strip_bypass_and_sandbox_args,
    strip_model_args,
    strip_thinking_args,
)
from herdr_team.agents import (
    AGENT_NAME_RE,
    VALID_HARNESSES,
    VALID_THINKING_LEVELS,
    AgentProfile,
    FileParseError,
    agent_from_dict,
    agent_to_dict,
)
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands import spawn as _spawn_cmd
from herdr_team.commands._common import CliError, _resolve_machine_label, _team_search_dirs
from herdr_team.commands._spawn_prompt import _check_not_recursive_temp
from herdr_team.commands._sync import staged_sync_directory
from herdr_team.commands._teams_batches import (
    build_lead_task as _build_lead_task,
)
from herdr_team.commands._teams_batches import (
    build_planned_slots,
    compute_launch_key,
    init_or_resume_batch,
    resolve_lead_launch_target,
)
from herdr_team.commands._teams_batches import (
    notify_floor_teammates as _notify_floor_teammates,
)
from herdr_team.commands._teams_batches import (
    resolve_floor_member_machine as _resolve_floor_member_machine,
)
from herdr_team.commands._teams_batches import (
    resolve_lead_slug as _resolve_lead_slug,
)
from herdr_team.commands._teams_batches import (
    resolve_target_repo as _resolve_target_repo,
)
from herdr_team.commands._teams_cli import _parse_member_spec, register_teams_commands
from herdr_team.commands._teams_floor import _get_team_profile
from herdr_team.commands._teams_launch import (
    launch_fanout as _launch_fanout,
)
from herdr_team.commands._teams_launch import (
    launch_floor_team as _launch_floor_team,
)
from herdr_team.commands._teams_launch import (
    launch_lead_only as _launch_lead_only,
)
from herdr_team.commands.spawn import _load_agent_with_hub_fallback
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    discover_identity_context,
    resolve_observer_machine_route,
)
from herdr_team.teams import (
    TeamMember,
    TeamPreset,
    format_team_roster_prompt,
    load_team,
    team_from_dict,
    team_to_yaml,
    validate_project_slug,
    validate_team_title,
)


def _load_team_with_hub_fallback(
    slug: str,
    cfg: TeamConfig,
    *,
    team_dirs: list[str | Path] | None = None,
    hub_client: HubClient | None = None,
) -> TeamPreset:
    try:
        return load_team(slug, search_dirs=_team_search_dirs(cfg, team_dirs))
    except FileNotFoundError:
        if hub_client is not None:
            try:
                data = hub_client.get_team(slug)
                return team_from_dict(data, source_path=f"hub:{slug}")
            except HubError:
                pass
        raise


_VALID_MEMBER_OVERRIDE_KEYS = frozenset(
    {
        "harness",
        "model",
        "thinking",
        "bypass_permissions",
        "machine",
        "role",
        "prompt",
    }
)


def _validate_member_overrides(raw: str | dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise CliError(f"Invalid --member-overrides-json: {exc}") from exc
    elif isinstance(raw, dict):
        parsed = raw
    else:
        raise CliError("member_overrides must be a JSON object mapping agent slug to overrides")

    if not isinstance(parsed, dict):
        raise CliError("member_overrides must be a JSON object mapping agent slug to overrides")

    validated: dict[str, dict[str, Any]] = {}
    for slug, entry in parsed.items():
        if not isinstance(slug, str) or not AGENT_NAME_RE.fullmatch(slug):
            raise CliError(f"Invalid agent slug in member_overrides: '{slug}'")
        if not isinstance(entry, dict):
            raise CliError(f"member_overrides['{slug}'] must be an object")
        unknown = sorted(set(entry.keys()) - _VALID_MEMBER_OVERRIDE_KEYS)
        if unknown:
            raise CliError(f"Unknown override key(s) for '{slug}': {', '.join(unknown)}")

        clean: dict[str, Any] = {}
        for key, val in entry.items():
            if key == "bypass_permissions":
                if not isinstance(val, bool):
                    raise CliError(f"member_overrides['{slug}'].bypass_permissions must be a boolean")
                clean[key] = val
            else:
                if not isinstance(val, str):
                    raise CliError(f"member_overrides['{slug}'].{key} must be a string")
                norm = val.strip()
                if key == "harness":
                    if norm not in VALID_HARNESSES:
                        raise CliError(
                            f"Invalid harness '{val}' for '{slug}' (expected one of {sorted(VALID_HARNESSES)})"
                        )
                elif key == "thinking":
                    norm = norm.lower()
                    if norm not in VALID_THINKING_LEVELS:
                        raise CliError(
                            f"Invalid thinking level '{val}' for '{slug}' "
                            f"(expected one of {sorted(VALID_THINKING_LEVELS)})"
                        )
                clean[key] = norm
        if clean:
            validated[slug] = clean
    return validated


def _build_effective_team_context(
    preset: TeamPreset,
    agents_by_slug: dict[str, AgentProfile],
    validated_overrides: dict[str, dict[str, Any]],
    *,
    team_bypass_permissions: bool = False,
) -> tuple[TeamPreset, TeamPreset, dict[str, AgentProfile]]:
    effective_agents: dict[str, AgentProfile] = {}
    for agent_slug, base_prof in agents_by_slug.items():
        ov = validated_overrides.get(agent_slug) or {}
        eff_harness = ov.get("harness", base_prof.harness)
        harness_switched = eff_harness != base_prof.harness
        eff_extra = [] if harness_switched else list(base_prof.extra_args)

        if ov.get("model") and not harness_switched:
            eff_extra = strip_model_args(eff_extra)
        if "thinking" in ov and not harness_switched:
            eff_extra = strip_thinking_args(eff_extra)

        if "bypass_permissions" in ov:
            eff_bypass = bool(ov["bypass_permissions"])
            bypass_overridden = True
        elif team_bypass_permissions:
            eff_bypass = True
            bypass_overridden = not base_prof.bypass_permissions
        else:
            eff_bypass = bool(base_prof.bypass_permissions)
            bypass_overridden = False

        if bypass_overridden and not harness_switched:
            eff_extra = strip_bypass_and_sandbox_args(eff_harness, eff_extra)

        updates: dict[str, Any] = {
            "harness": eff_harness,
            "bypass_permissions": eff_bypass,
            "extra_args": eff_extra,
        }
        if ov.get("model"):
            updates["model"] = ov["model"]
        if "thinking" in ov:
            updates["thinking"] = ov["thinking"]
        if ov.get("role"):
            updates["role"] = ov["role"]
        candidate = replace(base_prof, **updates)
        try:
            agent_from_dict(
                agent_to_dict(candidate),
                source_path=str(base_prof.source_path) if base_prof.source_path else None,
            )
        except ValueError as exc:
            raise CliError(
                f"Invalid effective profile for '{agent_slug}': {exc}",
                payload={"error": "invalid_agent_profile", "agent": agent_slug, "detail": str(exc)},
            ) from exc
        effective_agents[agent_slug] = candidate

    eff_members: list[TeamMember] = []
    roster_members: list[TeamMember] = []
    for member in preset.members:
        ov = validated_overrides.get(member.agent)
        if not ov:
            eff_members.append(member)
            roster_members.append(member)
            continue
        m_updates: dict[str, Any] = {}
        if ov.get("role"):
            m_updates["role"] = ov["role"]
        if ov.get("machine") == "default":
            m_updates["machine"] = None
        elif ov.get("machine"):
            m_updates["machine"] = ov["machine"]
        eff_member = replace(member, **m_updates) if m_updates else member
        eff_members.append(eff_member)
        if ov.get("prompt"):
            merged_prompt = f"{member.prompt}\n\n{ov['prompt']}" if member.prompt.strip() else ov["prompt"]
            roster_members.append(replace(eff_member, prompt=merged_prompt))
        else:
            roster_members.append(eff_member)

    return replace(preset, members=eff_members), replace(preset, members=roster_members), effective_agents


def _load_team_agents(
    preset: TeamPreset,
    required_slugs: set[str],
    cfg: TeamConfig,
    *,
    agent_dirs: list[str | Path] | None,
    hub_client: HubClient,
) -> dict[str, AgentProfile]:
    agents_by_slug: dict[str, AgentProfile] = {}
    for req_slug in sorted(required_slugs):
        try:
            agents_by_slug[req_slug] = _load_agent_with_hub_fallback(
                req_slug,
                cfg,
                agent_dirs=agent_dirs,
                hub_client=hub_client,
            )
        except FileNotFoundError as exc:
            raise CliError(
                f"Agent profile '{req_slug}' not found for team '{preset.slug}'",
                payload={"error": "agent_not_found", "agent": req_slug, "team": preset.slug},
            ) from exc
        except (FileParseError, ValueError) as exc:
            raise CliError(
                f"Invalid agent profile '{req_slug}': {exc}",
                payload={"error": "invalid_agent_profile", "agent": req_slug, "detail": str(exc)},
            ) from exc
    return agents_by_slug


@dataclass
class _SpaceDispatchState:
    """Verified bare `--space` ID handed to the first spawned Lead only; `consumed` flips once it is used."""

    space: str | None
    consumed: bool = False


def _preflight_team_space(
    space: str,
    *,
    eff_mode: str,
    preset: TeamPreset,
    lead_slug: str,
    lead_target: tuple[bool, str | None],
    agents: dict[str, AgentProfile],
    cfg: TeamConfig,
    identity_ctx: IdentityContext,
    hc_runner: HcRunner | None,
) -> str:
    """Return the verified bare space ID, failing with exit 2 before any mutation unless a new Lead can attach."""
    spawns_lead, lead_on = lead_target
    if not spawns_lead:
        msg = f"--space needs a Lead, but team '{preset.slug}' launches no Lead in {eff_mode} mode"
        raise CliError(msg, payload={"error": "space_requires_lead", "detail": msg, "mode": eff_mode}, exit_code=2)
    profile = agents.get(lead_slug)
    raw_lead_machine = _resolve_machine_label(lead_on, profile, cfg)
    try:
        _lead_machine, lead_hc_on = resolve_observer_machine_route(raw_lead_machine, identity_ctx)
    except IdentityError as exc:
        clean_m = str(raw_lead_machine or "").strip()
        raise _space_error(
            f"Unknown machine '{clean_m}' for --space",
            "unknown_space_machine",
            machine=clean_m,
        ) from exc
    return verify_explicit_herdr_space(
        raw_space_id=space, hc_on=lead_hc_on, identity_ctx=identity_ctx, hc_runner=hc_runner
    )


def _make_team_spawn(
    *,
    validated_overrides: dict[str, dict[str, Any]],
    effective_agents: dict[str, AgentProfile],
    space_state: _SpaceDispatchState,
    **spawn_defaults: Any,
) -> Callable[..., dict[str, Any]]:
    """Build the per-member spawn callable; `space_state` hands the verified space to the first spawned Lead."""
    team_bypass = bool(spawn_defaults.pop("bypass_permissions", False))

    def _spawn(**kwargs: Any) -> dict[str, Any]:
        agent_slug = str(kwargs.get("agent") or "")
        ov = validated_overrides.get(agent_slug)
        if agent_slug in effective_agents and kwargs.get("inline_profile") is None:
            kwargs["inline_profile"] = effective_agents[agent_slug]
        eff_bypass = effective_agents[agent_slug].bypass_permissions if agent_slug in effective_agents else team_bypass
        if ov:
            ov_machine = ov.get("machine")
            if ov_machine and ov_machine != "default":
                kwargs["on"] = ov_machine
            ov_prompt = ov.get("prompt")
            if ov_prompt:
                existing_task = str(kwargs.get("task_extra") or "").strip()
                kwargs["task_extra"] = f"{existing_task}\n\n{ov_prompt}" if existing_task else ov_prompt
        if kwargs.get("is_lead") and space_state.space is not None and not space_state.consumed:
            kwargs["space"] = space_state.space
            kwargs["space_verified"] = True
            space_state.consumed = True
        return _spawn_cmd.spawn_worker(bypass_permissions=eff_bypass, **spawn_defaults, **kwargs)

    return _spawn


def launch_team(
    *,
    slug: str,
    bead_id: str | None = None,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None = None,
    on: str | None = None,
    repo: str | None = None,
    project: str | None = None,
    mode: str | None = None,
    extra_task: str = "",
    title: str | None = None,
    no_worktree: bool = False,
    bypass_permissions: bool = False,
    member_overrides: str | dict[str, dict[str, Any]] | None = None,
    batch_id: str | None = None,
    resume: bool = True,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    agent_dirs: list[str | Path] | None = None,
    team_dirs: list[str | Path] | None = None,
    identity_ctx: IdentityContext | None = None,
    space: str | None = None,
) -> dict[str, Any]:
    """Launch a saved team preset in `team`, `lead`, or `fanout` mode (bead-bound or ad-hoc)."""
    if os.environ.get("TEAM_IS_TEMP") == "1":
        raise CliError(
            "Recursive spawn blocked: TEAM_IS_TEMP=1",
            payload={"error": "recursive_spawn_blocked", "reason": "TEAM_IS_TEMP=1"},
        )
    caller_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    _check_not_recursive_temp(hc_runner=hc_runner, identity_ctx=caller_ctx)
    effective_title: str | None = None
    if title is not None:
        try:
            effective_title = validate_team_title(title)
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_title", "detail": str(exc)},
                exit_code=2,
            ) from exc
    validated_overrides = _validate_member_overrides(member_overrides)

    preset = _load_team_with_hub_fallback(
        slug,
        cfg,
        team_dirs=team_dirs,
        hub_client=hub_client,
    )
    eff_mode = mode or preset.launch_mode
    if eff_mode not in ("team", "lead", "fanout"):
        raise CliError(f"Invalid launch mode '{eff_mode}'")

    effective_project = validate_project_slug(
        project if project is not None else preset.project,
        allow_empty=True,
    )
    effective_repo = repo if repo is not None else (preset.repo or None)

    required_slugs = {m.agent for m in preset.members}
    if preset.lead:
        required_slugs.add(preset.lead)
    for ov_slug in validated_overrides:
        if ov_slug not in required_slugs:
            raise CliError(
                f"Member override targets '{ov_slug}', which is not a member of team '{preset.slug}'",
                payload={"error": "unknown_member_override", "agent": ov_slug, "team": preset.slug},
            )

    agents_by_slug = _load_team_agents(preset, required_slugs, cfg, agent_dirs=agent_dirs, hub_client=hub_client)
    effective_preset, roster_preset, effective_agents = _build_effective_team_context(
        preset,
        agents_by_slug,
        validated_overrides,
        team_bypass_permissions=bypass_permissions,
    )
    clean_bead_id = (bead_id or "").strip() or None
    lead_slug = _resolve_lead_slug(effective_preset)
    lead_target = resolve_lead_launch_target(eff_mode, effective_preset, on, validated_overrides, clean_bead_id)
    space_state = _SpaceDispatchState(space=None)
    if space is not None:
        space_state.space = _preflight_team_space(
            space,
            eff_mode=eff_mode,
            preset=effective_preset,
            lead_slug=lead_slug,
            lead_target=lead_target,
            agents=effective_agents,
            cfg=cfg,
            identity_ctx=caller_ctx,
            hc_runner=hc_runner,
        )
    parent_bead: dict[str, Any] | None = None
    if eff_mode == "fanout" and clean_bead_id:
        if bd_client is None:
            raise ValueError("bd_client is required when bead_id is provided")
        parent_bead = bd_client.get_issue(clean_bead_id, include_comments=False)

    roster_prompt = format_team_roster_prompt(roster_preset, effective_agents)
    planned_slots = build_planned_slots(effective_preset, mode=eff_mode, lead_slug=lead_slug)
    launch_key = compute_launch_key(
        team_slug=effective_preset.slug,
        mode=eff_mode,
        bead_id=clean_bead_id,
        project=effective_project,
        repo=effective_repo,
        extra_task=extra_task,
        slots=planned_slots,
    )
    batch, resumed = init_or_resume_batch(
        hub_client,
        team_slug=effective_preset.slug,
        mode=eff_mode,
        bead_id=clean_bead_id,
        project=effective_project,
        repo=effective_repo,
        launch_key=launch_key,
        planned_slots=planned_slots,
        batch_id=batch_id,
        resume=resume,
    )
    _spawn = _make_team_spawn(
        validated_overrides=validated_overrides,
        effective_agents=effective_agents,
        space_state=space_state,
        bypass_permissions=bypass_permissions,
        cfg=cfg,
        hub_client=hub_client,
        bd_client=bd_client,
        repo=effective_repo,
        project=effective_project or None,
        no_worktree=no_worktree,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        agent_dirs=agent_dirs,
        identity_ctx=caller_ctx,
    )

    if eff_mode == "team":
        res = _launch_floor_team(
            preset=effective_preset,
            clean_bead_id=clean_bead_id,
            effective_project=effective_project,
            effective_repo=effective_repo,
            extra_task=extra_task,
            title=effective_title,
            on=on,
            roster_prompt=roster_prompt,
            cfg=cfg,
            hub_client=hub_client,
            bd_client=bd_client,
            agents_by_slug=effective_agents,
            agent_dirs=agent_dirs,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            spawn=_spawn,
            validated_overrides=validated_overrides,
            identity_ctx=caller_ctx,
            batch=batch,
            resumed=resumed,
        )
    elif eff_mode == "lead":
        res = _launch_lead_only(
            preset=effective_preset,
            clean_bead_id=clean_bead_id,
            effective_project=effective_project,
            effective_machine=lead_target[1],
            extra_task=extra_task,
            title=effective_title,
            roster_prompt=roster_prompt,
            hub_client=hub_client,
            spawn=_spawn,
            batch=batch,
            resumed=resumed,
        )
    else:
        res = _launch_fanout(
            preset=effective_preset,
            clean_bead_id=clean_bead_id,
            effective_project=effective_project,
            extra_task=extra_task,
            title=effective_title,
            on=on,
            lead_on=lead_target[1],
            roster_prompt=roster_prompt,
            hub_client=hub_client,
            bd_client=bd_client,
            spawn=_spawn,
            batch=batch,
            resumed=resumed,
            parent_bead=parent_bead,
        )
    if space_state.space is not None and not space_state.consumed:
        res["space_warning"] = (
            f"--space {space} was not applied: no new Lead was spawned (a reused live Lead keeps its current space)"
        )
    return res


def sync_teams(
    cfg: TeamConfig,
    hub_client: HubClient,
    *,
    dest_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Fetch teams from team-hub and stage-mirror managed <slug>.yaml files into local teams_dir."""
    target = Path(dest_dir if dest_dir is not None else cfg.teams_dir).expanduser()
    items = hub_client.list_teams()
    if not isinstance(items, list):
        raise CliError("Hub teams response must be a list")

    staged: list[tuple[str, str, str]] = []
    seen_slugs: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise CliError(f"Hub team entry [{idx}] must be an object")
        preset = team_from_dict(item)
        if preset.slug in seen_slugs:
            raise ValueError(f"Duplicate hub team slug '{preset.slug}'")
        seen_slugs.add(preset.slug)
        staged.append((preset.slug, f"{preset.slug}.yaml", team_to_yaml(preset)))

    removed = staged_sync_directory(
        target,
        staged,
        extensions=(".yaml", ".yml"),
        legacy_cleanup_filenames=[f"{slug}.yml" for slug in seen_slugs],
    )

    return {
        "synced": sorted(seen_slugs),
        "removed": sorted(removed),
        "teams_dir": str(target),
    }


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `team teams list/show/save/launch/sync/delete`."""
    register_teams_commands(
        subparsers,
        launch_fn=launch_team,
        sync_fn=sync_teams,
    )


__all__ = [
    "_build_effective_team_context",
    "_build_lead_task",
    "_get_team_profile",
    "_launch_fanout",
    "_launch_floor_team",
    "_launch_lead_only",
    "_load_team_with_hub_fallback",
    "_notify_floor_teammates",
    "_parse_member_spec",
    "_resolve_floor_member_machine",
    "_resolve_lead_slug",
    "_resolve_target_repo",
    "_validate_member_overrides",
    "launch_team",
    "register",
    "sync_teams",
]
