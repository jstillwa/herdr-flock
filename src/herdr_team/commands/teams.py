"""Team preset management and launch commands (`teams list/show/save/launch/sync/delete`)."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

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
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    _team_search_dirs,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._spawn_prompt import _check_not_recursive_temp
from herdr_team.commands._sync import staged_sync_directory, update_sync_manifest
from herdr_team.commands._teams_batches import (
    build_lead_task as _build_lead_task,
)
from herdr_team.commands._teams_batches import (
    build_planned_slots,
    compute_launch_key,
    init_or_resume_batch,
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
from herdr_team.identity import IdentityContext, discover_identity_context
from herdr_team.teams import (
    TEAM_SLUG_RE,
    TeamMember,
    TeamPreset,
    delete_team_file,
    format_team_roster_prompt,
    list_teams,
    load_team,
    save_team,
    team_from_dict,
    team_to_dict,
    team_to_yaml,
    validate_project_slug,
    validate_team_preset,
    validate_team_title,
)


def _parse_member_spec(raw: str) -> list[TeamMember]:
    members: list[TeamMember] = []
    for chunk in raw.split(","):
        item = chunk.strip()
        if not item:
            continue
        parts = item.split(":")
        if len(parts) > 4:
            raise CliError(f"Invalid member spec '{item}' (expected agent[:role[:count[:auto]]])")
        agent = parts[0].strip()
        role = parts[1].strip() if len(parts) >= 2 else ""
        count = 1
        if len(parts) >= 3 and parts[2].strip():
            try:
                count = int(parts[2].strip())
            except ValueError as exc:
                raise CliError(f"Invalid count in member spec '{item}'") from exc
        auto_spawn = False
        if len(parts) >= 4 and parts[3].strip():
            flag = parts[3].strip().lower()
            if flag in ("1", "true", "yes", "auto"):
                auto_spawn = True
            elif flag in ("0", "false", "no"):
                auto_spawn = False
            else:
                raise CliError(f"Invalid auto_spawn flag '{parts[3]}' in '{item}'")
        members.append(TeamMember(agent=agent, role=role, count=count, auto_spawn=auto_spawn))
    if not members:
        raise CliError("At least one member is required")
    return members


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
    member_overrides: dict[str, dict[str, Any]] | None = None,
    batch_id: str | None = None,
    resume: bool = True,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    agent_dirs: list[str | Path] | None = None,
    team_dirs: list[str | Path] | None = None,
    identity_ctx: IdentityContext | None = None,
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
    effective_machine = on or preset.default_machine

    required_slugs = {m.agent for m in preset.members}
    if preset.lead:
        required_slugs.add(preset.lead)
    for ov_slug in validated_overrides:
        if ov_slug not in required_slugs:
            raise CliError(
                f"Member override targets '{ov_slug}', which is not a member of team '{preset.slug}'",
                payload={"error": "unknown_member_override", "agent": ov_slug, "team": preset.slug},
            )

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

    effective_preset, roster_preset, effective_agents = _build_effective_team_context(
        preset,
        agents_by_slug,
        validated_overrides,
        team_bypass_permissions=bypass_permissions,
    )
    clean_bead_id = (bead_id or "").strip() or None
    parent_bead: dict[str, Any] | None = None
    if eff_mode == "fanout" and clean_bead_id:
        if bd_client is None:
            raise ValueError("bd_client is required when bead_id is provided")
        parent_bead = bd_client.get_issue(clean_bead_id, include_comments=False)

    roster_prompt = format_team_roster_prompt(roster_preset, effective_agents)
    lead_slug = _resolve_lead_slug(effective_preset)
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

    def _spawn(**kwargs: Any) -> dict[str, Any]:
        agent_slug = str(kwargs.get("agent") or "")
        ov = validated_overrides.get(agent_slug)
        if agent_slug in effective_agents and kwargs.get("inline_profile") is None:
            kwargs["inline_profile"] = effective_agents[agent_slug]
        eff_bypass = (
            effective_agents[agent_slug].bypass_permissions if agent_slug in effective_agents else bypass_permissions
        )
        if ov:
            ov_machine = ov.get("machine")
            if ov_machine and ov_machine != "default":
                kwargs["on"] = ov_machine
            ov_prompt = ov.get("prompt")
            if ov_prompt:
                existing_task = str(kwargs.get("task_extra") or "").strip()
                kwargs["task_extra"] = f"{existing_task}\n\n{ov_prompt}" if existing_task else ov_prompt
        return _spawn_cmd.spawn_worker(
            cfg=cfg,
            hub_client=hub_client,
            bd_client=bd_client,
            repo=effective_repo,
            project=effective_project or None,
            no_worktree=no_worktree,
            bypass_permissions=eff_bypass,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            agent_dirs=agent_dirs,
            identity_ctx=caller_ctx,
            **kwargs,
        )

    if eff_mode == "team":
        return _launch_floor_team(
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
    if eff_mode == "lead":
        return _launch_lead_only(
            preset=effective_preset,
            clean_bead_id=clean_bead_id,
            effective_project=effective_project,
            effective_machine=effective_machine,
            extra_task=extra_task,
            title=effective_title,
            roster_prompt=roster_prompt,
            hub_client=hub_client,
            spawn=_spawn,
            batch=batch,
            resumed=resumed,
        )
    return _launch_fanout(
        preset=effective_preset,
        clean_bead_id=clean_bead_id,
        effective_project=effective_project,
        extra_task=extra_task,
        title=effective_title,
        on=on,
        roster_prompt=roster_prompt,
        hub_client=hub_client,
        bd_client=bd_client,
        spawn=_spawn,
        batch=batch,
        resumed=resumed,
        parent_bead=parent_bead,
    )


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


def _cmd_teams_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    tdirs = _team_search_dirs(ctx.cfg, ctx.team_dirs)
    presets = list_teams(search_dirs=tdirs)
    payload = [team_to_dict(t) for t in presets]
    _print_output(
        payload,
        as_json,
        lambda items: "\n".join(f"{i['slug']}\t{i['launch_mode']}\t{i['name']}" for i in items),
    )
    return 0


def _cmd_teams_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    tdirs = _team_search_dirs(ctx.cfg, ctx.team_dirs)
    preset = load_team(args.slug, search_dirs=tdirs)
    _print_output(team_to_dict(preset), as_json)
    return 0


def _cmd_teams_save(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    members = _parse_member_spec(args.members)
    preset = validate_team_preset(
        TeamPreset(
            slug=args.slug,
            name=args.name,
            description=args.description,
            when_to_use=args.when_to_use,
            project=args.project,
            repo=args.repo,
            default_machine=args.machine,
            launch_mode=args.mode,
            lead=args.lead,
            members=members,
        )
    )
    hub_team_res: dict[str, Any] | None = None
    if not args.local_only:
        with open_hub_client(ctx.cfg, ctx.hub_client) as save_hub:
            hub_team_res = save_hub.save_team(team_to_dict(preset))

    dest = Path(args.target_dir).expanduser() if args.target_dir else Path(ctx.cfg.teams_dir).expanduser()
    out_path = save_team(preset, dest)
    if args.local_only:
        update_sync_manifest(
            dest,
            extensions=(".yaml", ".yml"),
            remove=[f"{preset.slug}.yaml", f"{preset.slug}.yml"],
        )
    else:
        update_sync_manifest(
            dest,
            extensions=(".yaml", ".yml"),
            add=[f"{preset.slug}.yaml"],
            remove=[f"{preset.slug}.yml"],
        )
    team_payload: dict[str, Any] = {
        "saved": str(out_path),
        "team": team_to_dict(preset),
        "hub_synced": not args.local_only,
    }
    if hub_team_res is not None:
        team_payload["hub"] = hub_team_res
    _print_output(
        team_payload,
        as_json,
        lambda r: (
            f"Saved team {r['team']['slug']} to {r['saved']}"
            + (" (synced to hub)" if r.get("hub_synced") else " (local only)")
        ),
    )
    return 0


def _format_launch_text(res: dict[str, Any]) -> str:
    lines = [
        (
            f"Team {res['team']} ({res['mode']}) batch={res.get('batch_id') or '-'} "
            f"runs={len(res.get('runs') or ())} reused={len(res.get('reused') or ())}"
        )
    ]
    for mm in res.get("mismatches") or ():
        diffs = ", ".join(
            f"{k}: live={v.get('live')!r} requested={v.get('requested')!r}"
            for k, v in (mm.get("mismatches") or {}).items()
        )
        lines.append(f"Runtime mismatch (not reused): {mm.get('agent')} {mm.get('terminal')} ({diffs})")
    return "\n".join(lines)


def _cmd_teams_launch(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    member_overrides = _validate_member_overrides(getattr(args, "member_overrides_json", None))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = launch_team(
            slug=args.slug,
            bead_id=args.bead_id,
            cfg=ctx.cfg,
            hub_client=eff_hub,
            bd_client=eff_bd,
            on=args.machine,
            repo=args.repo,
            project=args.project,
            mode=args.mode,
            extra_task=args.task,
            title=args.title,
            no_worktree=args.no_worktree,
            bypass_permissions=args.bypass_permissions,
            member_overrides=member_overrides,
            batch_id=getattr(args, "batch_id", None),
            resume=not bool(getattr(args, "no_resume", False)),
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            agent_dirs=ctx.agent_dirs,
            team_dirs=ctx.team_dirs,
        )
        _print_output(res, as_json, _format_launch_text)
        return 0


def _cmd_teams_sync(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = sync_teams(ctx.cfg, eff_hub)
        _print_output(res, as_json)
        return 0


def _cmd_teams_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if not TEAM_SLUG_RE.fullmatch(args.slug):
        raise ValueError(f"Invalid team slug '{args.slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        hub_res = eff_hub.delete_team(args.slug)
        local_deleted = delete_team_file(args.slug, ctx.cfg.teams_dir)
        update_sync_manifest(
            ctx.cfg.teams_dir,
            extensions=(".yaml", ".yml"),
            remove=[f"{args.slug}.yaml", f"{args.slug}.yml"],
        )
        _print_output(
            {
                "deleted": True,
                "slug": args.slug,
                "local_deleted": local_deleted,
                "hub": hub_res,
            },
            as_json,
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_teams = subparsers.add_parser("teams", help="Manage and launch saved team presets")
    teams_sub = p_teams.add_subparsers(dest="teams_command", required=True)

    p_tl = teams_sub.add_parser("list", help="List saved team presets")
    p_tl.add_argument("--json", action="store_true")
    p_tl.set_defaults(func=_cmd_teams_list)

    p_ts = teams_sub.add_parser("show", help="Show a saved team preset")
    p_ts.add_argument("slug")
    p_ts.add_argument("--json", action="store_true")
    p_ts.set_defaults(func=_cmd_teams_show)

    p_tsave = teams_sub.add_parser("save", help="Save a team preset YAML file")
    p_tsave.add_argument("slug")
    p_tsave.add_argument("--name", required=True)
    p_tsave.add_argument("--members", required=True, help="Comma-separated agent[:role[:count[:auto]]]")
    p_tsave.add_argument("--mode", choices=["team", "lead", "fanout"], default="lead")
    p_tsave.add_argument("--lead", default=None)
    p_tsave.add_argument("--description", default="")
    p_tsave.add_argument("--when-to-use", default="")
    p_tsave.add_argument("--project", default="")
    p_tsave.add_argument("--repo", default="")
    p_tsave.add_argument("--machine", default=None)
    p_tsave.add_argument("--dir", dest="target_dir", default=None)
    p_tsave.add_argument("--local-only", action="store_true")
    p_tsave.add_argument("--json", action="store_true")
    p_tsave.set_defaults(func=_cmd_teams_save)

    p_tlaunch = teams_sub.add_parser("launch", help="Launch a saved team preset (bead-bound or ad-hoc)")
    p_tlaunch.add_argument("slug")
    p_tlaunch.add_argument("bead_id", nargs="?", default=None)
    p_tlaunch.add_argument("--on", dest="machine", default=None)
    p_tlaunch.add_argument("--repo", default=None)
    p_tlaunch.add_argument("--project", default=None)
    p_tlaunch.add_argument("--mode", choices=["team", "lead", "fanout"], default=None)
    p_tlaunch.add_argument("--task", default="")
    p_tlaunch.add_argument("--title", "--name", dest="title", default=None)
    p_tlaunch.add_argument("--no-worktree", action="store_true")
    p_tlaunch.add_argument("--bypass-permissions", action="store_true")
    p_tlaunch.add_argument("--member-overrides-json", default=None)
    p_tlaunch.add_argument("--batch-id", default=None)
    p_tlaunch.add_argument("--no-resume", action="store_true")
    p_tlaunch.add_argument("--json", action="store_true")
    p_tlaunch.set_defaults(func=_cmd_teams_launch)

    p_tsync = teams_sub.add_parser("sync", help="Sync team presets from team-hub into local teams_dir")
    p_tsync.add_argument("--json", action="store_true")
    p_tsync.set_defaults(func=_cmd_teams_sync)

    p_tdel = teams_sub.add_parser("delete", help="Delete a team preset on team-hub and locally")
    p_tdel.add_argument("slug")
    p_tdel.add_argument("--json", action="store_true")
    p_tdel.set_defaults(func=_cmd_teams_delete)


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
