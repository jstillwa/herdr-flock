"""Floor-team launch compatibility exports and profile helper."""

from __future__ import annotations

from pathlib import Path

from herdr_team.agents import AgentProfile
from herdr_team.commands._teams_batches import (
    build_lead_task as _build_lead_task,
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
from herdr_team.commands._teams_launch import launch_floor_team as _launch_floor_team
from herdr_team.commands.spawn import _load_agent_with_hub_fallback
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient


def _get_team_profile(
    agent_slug: str,
    agents_by_slug: dict[str, AgentProfile],
    cfg: TeamConfig,
    agent_dirs: list[str | Path] | None,
    hub_client: HubClient,
) -> AgentProfile | None:
    if agent_slug in agents_by_slug:
        return agents_by_slug[agent_slug]
    try:
        loaded = _load_agent_with_hub_fallback(
            agent_slug,
            cfg,
            agent_dirs=agent_dirs,
            hub_client=hub_client,
        )
        agents_by_slug[agent_slug] = loaded
        return loaded
    except FileNotFoundError:
        return None


__all__ = [
    "_build_lead_task",
    "_get_team_profile",
    "_launch_floor_team",
    "_notify_floor_teammates",
    "_resolve_floor_member_machine",
    "_resolve_lead_slug",
    "_resolve_target_repo",
]
