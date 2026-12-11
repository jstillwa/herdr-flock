"""Hub runtime settings endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.config import validate_runtime_settings_patch
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object, _parse_lease_sec
from herdr_team.identity import IDENTITY_VERSION, IdentityUnavailableError


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/settings")
    def get_settings_endpoint() -> dict[str, Any]:
        """Return hub runtime settings.

        `hub_machine` is the hub's discovered canonical `core:<id>`,
        `hub_display_name` is display metadata, and `shepherd.machine` is
        a portable launch policy (not a runtime terminal identity).
        """
        return ctx.settings_payload()

    async def _update_settings(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        try:
            scalar_updates, object_updates = validate_runtime_settings_patch(body)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc

        def _apply_settings() -> dict[str, Any]:
            ctx.store.update_settings(
                settings=scalar_updates,
                shepherd=object_updates["shepherd"],
                repo_verify_cmds=object_updates["repo_verify_cmds"],
                repo_main_branches=object_updates["repo_main_branches"],
            )
            return ctx.settings_payload()

        return JSONResponse(status_code=200, content=await asyncio.to_thread(_apply_settings))

    @router.patch("/settings")
    async def patch_settings_endpoint(request: Request) -> JSONResponse:
        return await _update_settings(request)

    @router.post("/settings")
    async def post_settings_endpoint(request: Request) -> JSONResponse:
        return await _update_settings(request)

    @router.get("/identity/repairs")
    def list_identity_repairs_endpoint(
        status: str | None = None,
        entity_type: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        repairs = ctx.store.list_identity_repairs(
            status=status,
            entity_type=entity_type,
            limit=_clamp_limit(limit),
        )
        return {
            **repairs,
            "identity_version": IDENTITY_VERSION,
            "hub_machine": ctx.hub_machine,
        }

    def _parse_repair_request(body: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        raw_mappings = body.get("mappings")
        if raw_mappings is None:
            mappings: list[dict[str, Any]] = []
        elif isinstance(raw_mappings, list):
            mappings = raw_mappings
        else:
            raise _BadRequest("mappings_must_be_list")
        auto_prove = _parse_bool(body.get("auto_prove"), "auto_prove", default=False)
        return mappings, auto_prove

    def _resolve_repair_identity(auto_prove: bool) -> Any:
        if not auto_prove:
            return None
        id_ctx = ctx.identity_context
        if id_ctx is None:
            id_ctx = ctx.resolve_identity_context(force_refresh=True)
        if id_ctx is None:
            raise IdentityUnavailableError("Local identity context unavailable for auto_prove")
        return id_ctx

    @router.post("/identity/repairs/preview")
    async def preview_identity_repairs_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        mappings, auto_prove = _parse_repair_request(body)

        def _preview() -> dict[str, Any]:
            id_ctx = _resolve_repair_identity(auto_prove)
            return ctx.store.preview_identity_repairs(
                mappings,
                auto_prove=auto_prove,
                identity_ctx=id_ctx,
                hc_runner=ctx.hc_runner,
            )

        return JSONResponse(status_code=200, content=await asyncio.to_thread(_preview))

    @router.post("/identity/repairs/apply")
    async def apply_identity_repairs_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        mappings, auto_prove = _parse_repair_request(body)

        def _apply() -> dict[str, Any]:
            id_ctx = _resolve_repair_identity(auto_prove)
            return ctx.store.apply_identity_repairs(
                mappings,
                auto_prove=auto_prove,
                identity_ctx=id_ctx,
                hc_runner=ctx.hc_runner,
            )

        return JSONResponse(status_code=200, content=await asyncio.to_thread(_apply))

    @router.post("/shepherd/lease/acquire")
    async def acquire_shepherd_lease_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        owner = str(body.get("owner") or "").strip() or "client"
        machine = str(body.get("machine") or "").strip()
        lease_sec = _parse_lease_sec(body.get("lease_sec"), default=90.0)
        code, payload = await asyncio.to_thread(
            ctx.store.acquire_shepherd_lease,
            owner=owner,
            machine=machine,
            lease_sec=lease_sec,
        )
        return JSONResponse(status_code=code, content=payload)

    @router.post("/shepherd/lease/release")
    async def release_shepherd_lease_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        claim_token = str(body.get("claim_token") or "").strip()
        terminal_addr = str(body.get("terminal_addr") or "").strip()
        machine = str(body.get("machine") or "").strip()
        code, payload = await asyncio.to_thread(
            ctx.store.release_shepherd_lease,
            claim_token=claim_token,
            terminal_addr=terminal_addr,
            machine=machine,
        )
        return JSONResponse(status_code=code, content=payload)

    return router
