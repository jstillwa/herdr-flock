"""CLI argument parsing and handlers for `team teams list/show/save/launch/sync/delete`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    _team_search_dirs,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._sync import update_sync_manifest
from herdr_team.teams import (
    TEAM_SLUG_RE,
    TeamMember,
    TeamPreset,
    delete_team_file,
    list_teams,
    load_team,
    save_team,
    team_to_dict,
    validate_team_preset,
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


def _cmd_teams_launch(
    args: argparse.Namespace,
    ctx: CliContext,
    *,
    launch_fn: Callable[..., dict[str, Any]],
) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = launch_fn(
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
            member_overrides=getattr(args, "member_overrides_json", None),
            batch_id=getattr(args, "batch_id", None),
            resume=not bool(getattr(args, "no_resume", False)),
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            agent_dirs=ctx.agent_dirs,
            team_dirs=ctx.team_dirs,
            space=args.space,
        )
        _print_output(res, as_json, _format_launch_text)
        return 0


def _cmd_teams_sync(
    args: argparse.Namespace,
    ctx: CliContext,
    *,
    sync_fn: Callable[..., dict[str, Any]],
) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = sync_fn(ctx.cfg, eff_hub)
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


def register_teams_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    launch_fn: Callable[..., dict[str, Any]],
    sync_fn: Callable[..., dict[str, Any]],
) -> None:
    """Register `team teams` subcommands, dispatching launch/sync to the injected callables."""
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
    p_tlaunch.add_argument(
        "--space",
        default=None,
        help="Attach the newly spawned Lead to an open Herdr Space ([MACHINE/]SPACE_ID)",
    )
    p_tlaunch.add_argument("--json", action="store_true")
    p_tlaunch.set_defaults(func=lambda args, ctx: _cmd_teams_launch(args, ctx, launch_fn=launch_fn))

    p_tsync = teams_sub.add_parser("sync", help="Sync team presets from team-hub into local teams_dir")
    p_tsync.add_argument("--json", action="store_true")
    p_tsync.set_defaults(func=lambda args, ctx: _cmd_teams_sync(args, ctx, sync_fn=sync_fn))

    p_tdel = teams_sub.add_parser("delete", help="Delete a team preset on team-hub and locally")
    p_tdel.add_argument("slug")
    p_tdel.add_argument("--json", action="store_true")
    p_tdel.set_defaults(func=_cmd_teams_delete)
