"""Update-check and cached GitHub release metadata endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from herdr_team import __version__
from herdr_team.core.errors import _BadRequest
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object


def _hub_version(request: Request) -> str:
    return str(getattr(request.app, "version", "") or __version__)


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/updates")
    async def get_updates_endpoint(request: Request) -> dict[str, Any]:
        return {
            "hub_version": _hub_version(request),
            "hub_git_sha": ctx.hub_git_sha,
            "updates": ctx.updates_payload(),
        }

    @router.post("/updates/check")
    async def check_updates_endpoint(request: Request) -> dict[str, Any]:
        body = await _parse_json_object(request, allow_empty=True)
        raw_force = body.get("force", False)
        if not isinstance(raw_force, bool):
            raise _BadRequest("force_must_be_bool")
        updates = await asyncio.to_thread(ctx.refresh_updates, force=raw_force)
        return {
            "hub_version": _hub_version(request),
            "hub_git_sha": ctx.hub_git_sha,
            "updates": updates,
        }

    return router
