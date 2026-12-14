"""Router registry for the team-hub FastAPI application."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter

from herdr_team.hub.context import HubContext
from herdr_team.hub.routes import (
    agents,
    automations,
    chains,
    copilot,
    events,
    leases,
    merge_queue,
    messages,
    questions,
    runbooks,
    runs,
    settings,
    snapshot,
    teams,
    updates,
    webhooks,
)

ROUTE_BUILDERS: tuple[Callable[[HubContext], APIRouter], ...] = (
    snapshot.build_router,
    events.build_router,
    settings.build_router,
    runs.build_router,
    leases.build_router,
    merge_queue.build_router,
    messages.build_router,
    questions.build_router,
    automations.build_router,
    chains.build_router,
    webhooks.build_router,
    copilot.build_router,
    agents.build_router,
    teams.build_router,
    runbooks.build_router,
    updates.build_router,
)

__all__ = ["ROUTE_BUILDERS"]
