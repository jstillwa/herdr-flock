"""Roster import command (`import-roster`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, FileParseError, agent_to_markdown
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.commands._sync import stage_write_files, update_sync_manifest
from herdr_team.commands.agents import sync_agents
from herdr_team.commands.teams import sync_teams
from herdr_team.importer import import_roster
from herdr_team.teams import load_team, team_to_dict, team_to_yaml


def _check_team_collisions(
    teams: list[Any],
    *,
    teams_dest: Path,
    hub_teams: list[dict[str, Any]] | None = None,
) -> None:
    if teams_dest.is_dir():
        for preset in teams:
            has_local = any((teams_dest / f"{preset.slug}{ext}").is_file() for ext in (".yaml", ".yml"))
            if not has_local:
                continue
            try:
                existing = load_team(preset.slug, search_dirs=[teams_dest])
            except (FileParseError, ValueError) as exc:
                raise CliError(
                    f"Existing local team '{preset.slug}' could not be read before import: {exc}",
                    payload={"error": "slug_collision", "kind": "team", "slug": preset.slug, "project": preset.project},
                ) from exc
            if existing.project != preset.project:
                raise CliError(
                    f"Team slug '{preset.slug}' for project '{preset.project}' collides with existing "
                    f"local team for project '{existing.project or '(none)'}'",
                    payload={
                        "error": "slug_collision",
                        "kind": "team",
                        "slug": preset.slug,
                        "project": preset.project,
                        "existing_project": existing.project,
                    },
                )

    if hub_teams is not None:
        hub_projects: dict[str, str] = {}
        for item in hub_teams:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip()
            if slug:
                hub_projects[slug] = str(item.get("project") or "").strip()
        for preset in teams:
            if preset.slug in hub_projects and hub_projects[preset.slug] != preset.project:
                existing_proj = hub_projects[preset.slug]
                raise CliError(
                    f"Team slug '{preset.slug}' for project '{preset.project}' collides with existing "
                    f"hub team for project '{existing_proj or '(none)'}'",
                    payload={
                        "error": "slug_collision",
                        "kind": "team",
                        "slug": preset.slug,
                        "project": preset.project,
                        "existing_project": existing_proj,
                    },
                )


def _prepare_import_payloads(
    imported: dict[str, Any],
) -> tuple[list[tuple[Any, str]], list[tuple[Any, dict[str, Any], str]]]:
    seen_agents: set[str] = set()
    rendered_agents: list[tuple[Any, str]] = []
    for profile in imported["agents"]:
        if profile.slug in seen_agents:
            raise CliError(
                f"Duplicate agent slug '{profile.slug}' in import batch",
                payload={"error": "slug_collision", "kind": "agent", "slug": profile.slug},
            )
        seen_agents.add(profile.slug)
        rendered_agents.append((profile, agent_to_markdown(profile)))

    seen_teams: set[str] = set()
    rendered_teams: list[tuple[Any, dict[str, Any], str]] = []
    for preset in imported["teams"]:
        if preset.slug in seen_teams:
            raise CliError(
                f"Duplicate team slug '{preset.slug}' in import batch",
                payload={"error": "slug_collision", "kind": "team", "slug": preset.slug, "project": preset.project},
            )
        seen_teams.add(preset.slug)
        rendered_teams.append((preset, team_to_dict(preset), team_to_yaml(preset)))

    return rendered_agents, rendered_teams


def _cmd_import_roster(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    imported = import_roster(
        args.source_dir,
        projects=args.projects,
        default_machine=args.machine,
        include_orchestrator=args.include_orchestrator,
    )
    rendered_agents, rendered_teams = _prepare_import_payloads(imported)
    agents_dest = Path(ctx.cfg.agents_dir).expanduser()
    teams_dest = Path(ctx.cfg.teams_dir).expanduser()

    if not args.sync_hub:
        _check_team_collisions(imported["teams"], teams_dest=teams_dest)
        saved_agents = stage_write_files(
            agents_dest,
            [(f"{p.slug}.md", md) for p, md in rendered_agents],
        )
        saved_teams = stage_write_files(
            teams_dest,
            [(f"{t.slug}.yaml", yml) for t, _, yml in rendered_teams],
        )
        update_sync_manifest(
            agents_dest,
            extensions=(".md",),
            remove=[f"{p.slug}.md" for p, _ in rendered_agents],
        )
        update_sync_manifest(
            teams_dest,
            extensions=(".yaml", ".yml"),
            remove=[f"{t.slug}{ext}" for t, _, _ in rendered_teams for ext in (".yaml", ".yml")],
        )
        pending_states = [
            {"scope": "global", "agent": st["agent"]}
            for st in imported["agent_states"]
            if str(st.get("memory_md") or "").strip()
        ]
        _print_output(
            {
                "synced_hub": False,
                "agents": [p.slug for p in imported["agents"]],
                "teams": [t.slug for t in imported["teams"]],
                "agent_states": 0,
                "pending_agent_states": len(pending_states),
                "pending_states": pending_states,
                "states_persisted": False,
                "saved_agent_files": saved_agents,
                "saved_team_files": saved_teams,
                "skipped": imported["skipped"],
            },
            as_json,
        )
        return 0

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        _check_team_collisions(
            imported["teams"],
            teams_dest=teams_dest,
            hub_teams=eff_hub.list_teams(),
        )
        pushed_agents: list[str] = []
        for p, md in rendered_agents:
            eff_hub.save_agent(p.slug, markdown=md)
            pushed_agents.append(p.slug)
        pushed_teams: list[str] = []
        for t, t_dict, _ in rendered_teams:
            eff_hub.save_team(t_dict)
            pushed_teams.append(t.slug)
        pushed_states: list[dict[str, str]] = []
        for st in imported["agent_states"]:
            memory_val = str(st.get("memory_md") or "")
            if not memory_val.strip():
                continue
            if len(memory_val) > ROLE_MEMORY_CHAR_LIMIT:
                memory_val = memory_val[:ROLE_MEMORY_CHAR_LIMIT].rstrip()
            existing_state = eff_hub.get_agent_state(st["agent"], project="global")
            if str(existing_state.get("memory_md") or "").strip():
                continue
            eff_hub.update_agent_state(
                st["agent"],
                project="global",
                memory_md=memory_val,
            )
            pushed_states.append({"scope": "global", "agent": st["agent"]})
        agents_sync = sync_agents(ctx.cfg, eff_hub)
        teams_sync = sync_teams(ctx.cfg, eff_hub)
        _print_output(
            {
                "synced_hub": True,
                "pushed_agents": pushed_agents,
                "pushed_teams": pushed_teams,
                "pushed_states": pushed_states,
                "local_agents_sync": agents_sync,
                "local_teams_sync": teams_sync,
                "skipped": imported["skipped"],
            },
            as_json,
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_imp_roster = subparsers.add_parser(
        "import-roster", help="Import agents, teams, and state from a roster directory"
    )
    p_imp_roster.add_argument("source_dir")
    p_imp_roster.add_argument("--projects", default=None, help="Comma-separated project slugs to import")
    p_imp_roster.add_argument("--machine", default="local")
    p_imp_roster.add_argument(
        "--no-orchestrator",
        action="store_false",
        dest="include_orchestrator",
        default=True,
        help="Skip importing the isGod/orchestrator agent as floor lead",
    )
    p_imp_roster.add_argument("--sync-hub", action="store_true")
    p_imp_roster.add_argument("--json", action="store_true")
    p_imp_roster.set_defaults(func=_cmd_import_roster)
