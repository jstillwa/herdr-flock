"""Bead ownership lease endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.identity import (
    InvalidIdentityError,
    is_canonical_terminal,
    validate_run_identity,
)


def _parse_optional_lease_sec(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise _BadRequest("lease_sec_must_be_number")
    val = float(raw)
    if val <= 0 or val > 86400:
        raise _BadRequest("lease_sec_out_of_range")
    return val


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/leases")
    def list_leases(
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_bead_leases(
                status=status,
                bead_id=bead_id,
                run_id=run_id,
                limit=_clamp_limit(limit),
            )
        }

    @router.get("/leases/{bead_id}")
    def get_lease(bead_id: str) -> JSONResponse:
        lease = ctx.store.get_bead_lease(bead_id)
        if lease is None:
            return JSONResponse(status_code=404, content={"detail": "lease_not_found"})
        return JSONResponse(status_code=200, content=lease)

    @router.post("/leases/acquire")
    async def acquire_lease(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        bead_id = str(body.get("bead_id") or "").strip()
        agent = str(body.get("agent") or "").strip()
        run_id = str(body.get("run_id") or "").strip()
        machine = str(body.get("machine") or "").strip()
        terminal = str(body.get("terminal") or "").strip()
        if not bead_id:
            raise _BadRequest("bead_id_required")
        if not agent:
            raise _BadRequest("agent_required")
        if ctx.strict_identity and (machine or terminal):
            validate_run_identity(machine, terminal, "")
        lease_sec = _parse_optional_lease_sec(body.get("lease_sec"))
        force = _parse_bool(body.get("force"), "force", default=False)
        code, payload = await asyncio.to_thread(
            ctx.store.acquire_bead_lease,
            bead_id,
            agent=agent,
            run_id=run_id,
            machine=machine,
            terminal=terminal,
            lease_sec=lease_sec,
            force=force,
            now_ts=ctx.now_ts,
        )
        return JSONResponse(status_code=code, content=payload)

    @router.post("/leases/{bead_id}/renew")
    async def renew_lease(bead_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        run_id = str(body.get("run_id") or "").strip()
        agent = str(body.get("agent") or "").strip()
        machine = str(body.get("machine") or "").strip()
        terminal = str(body.get("terminal") or "").strip()
        create_missing = _parse_bool(body.get("create_missing"), "create_missing", default=False)
        if ctx.strict_identity:
            if machine:
                validate_run_identity(machine, terminal, "")
            elif terminal and not is_canonical_terminal(terminal):
                raise InvalidIdentityError(f"lease terminal must be canonical 'core:<id>/<term>', got {terminal!r}")
        lease_sec = _parse_optional_lease_sec(body.get("lease_sec"))
        code, payload = await asyncio.to_thread(
            ctx.store.renew_bead_lease,
            bead_id,
            run_id=run_id,
            agent=agent,
            machine=machine,
            terminal=terminal,
            lease_sec=lease_sec,
            create_missing=create_missing,
            now_ts=ctx.now_ts,
        )
        return JSONResponse(status_code=code, content=payload)

    @router.post("/leases/{bead_id}/release")
    async def release_lease(bead_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        run_id = str(body.get("run_id") or "").strip()
        reason = str(body.get("reason") or "released").strip() or "released"
        released = await asyncio.to_thread(
            ctx.store.release_bead_lease,
            bead_id,
            run_id=run_id,
            reason=reason,
            now_ts=ctx.now_ts,
        )
        if released is None:
            return JSONResponse(status_code=404, content={"detail": "lease_not_found"})
        return JSONResponse(status_code=200, content=released)

    return router
