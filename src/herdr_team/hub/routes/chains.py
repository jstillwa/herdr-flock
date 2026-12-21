"""Conditional workflow chains and chain run execution endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.chains import advance_chain_run
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.core.time import _utc_iso
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.hub.store_chains import _CHAIN_RUN_STATUSES
from herdr_team.identity import validate_durable_machine


def _initial_step_ctx(chain: dict[str, Any], step: dict[str, Any], cr: dict[str, Any], outcome: str) -> dict[str, Any]:
    return {
        "chain": chain,
        "step": step,
        "outcome": outcome,
        "prev_step": "(manual)",
        "verdict": "trigger",
        "expected_step_id": str(cr.get("current_step_id") or ""),
        "expected_hops": int(cr.get("hops") or 0),
    }


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/chains")
    def list_chains_endpoint() -> dict[str, Any]:
        return {"items": ctx.store.list_chains()}

    @router.post("/chains")
    async def create_chain_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _BadRequest("name must be a non-empty string")
        for opt_str in ("trigger_event", "project", "machine", "repo"):
            if opt_str in body and body[opt_str] is not None and not isinstance(body[opt_str], str):
                raise _BadRequest(f"{opt_str}_must_be_string")
        enabled = _parse_bool(body.get("enabled"), "enabled", default=True)
        max_hops = _parse_int(body.get("max_hops"), "max_hops", default=5, minimum=1)
        max_cycles = _parse_int(body.get("max_cycles"), "max_cycles", default=2, minimum=1)
        machine = str(body.get("machine") or "").strip()
        if ctx.strict_identity and machine:
            machine = validate_durable_machine(machine, field_name="chains.machine")
        created = await asyncio.to_thread(
            ctx.store.create_chain,
            name=name,
            steps=body.get("steps"),
            trigger_event=str(body.get("trigger_event") or "bead.review"),
            project=str(body.get("project") or ""),
            machine=machine,
            repo=str(body.get("repo") or ""),
            max_hops=max_hops,
            max_cycles=max_cycles,
            enabled=enabled,
        )
        return JSONResponse(status_code=201, content=created)

    @router.patch("/chains/{cid}")
    async def patch_chain_endpoint(cid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        if ctx.strict_identity and "machine" in body and body["machine"]:
            validate_durable_machine(body["machine"], field_name="chains.machine")
        updated = await asyncio.to_thread(ctx.store.update_chain, cid, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "chain_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.delete("/chains/{cid}")
    def delete_chain_endpoint(cid: str) -> JSONResponse:
        if not ctx.store.delete_chain(cid):
            return JSONResponse(status_code=404, content={"detail": "chain_not_found"})
        return JSONResponse(status_code=200, content={"deleted": True, "id": cid})

    @router.post("/chains/{cid}/trigger")
    async def trigger_chain_endpoint(cid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        chain = await asyncio.to_thread(ctx.store.get_chain, cid)
        if chain is None:
            return JSONResponse(status_code=404, content={"detail": "chain_not_found"})
        if not chain.get("enabled"):
            return JSONResponse(status_code=409, content={"detail": "chain_disabled"})
        bead_id = str(body.get("bead_id") or "").strip()
        branch = str(body.get("branch") or "").strip()
        repo = str(body.get("repo") or "").strip()
        project = str(body.get("project") or "").strip()
        outcome = str(body.get("outcome") or "review").strip()
        cr = await asyncio.to_thread(
            ctx.store.start_chain_run,
            cid,
            bead_id=bead_id,
            project=project,
            branch=branch,
            repo=repo,
            outcome=outcome,
        )
        if cr is None:
            return JSONResponse(status_code=404, content={"detail": "chain_not_found"})
        steps = chain.get("steps") or []
        if steps:
            ctx.dispatch_chain_async(str(cr["id"]), _initial_step_ctx(chain, steps[0], cr, outcome))
        return JSONResponse(status_code=202, content=cr)

    @router.get("/chain-runs")
    def list_chain_runs_endpoint(
        chain_id: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        if status is not None and status.strip() and status.strip() not in _CHAIN_RUN_STATUSES:
            raise _BadRequest(f"invalid_chain_run_status: {status}")
        return {
            "items": ctx.store.list_chain_runs(
                chain_id=chain_id,
                bead_id=bead_id,
                status=(status.strip() if status else None),
                limit=_clamp_limit(limit),
            )
        }

    @router.post("/chain-runs/{cr_id}/advance")
    async def advance_chain_run_endpoint(cr_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        verdict = str(body.get("verdict") or "").strip().lower()
        if verdict not in ("pass", "fail"):
            raise _BadRequest("verdict must be 'pass' or 'fail'")
        outcome = str(body.get("outcome") or ("review" if verdict == "pass" else "failed")).strip()
        note = str(body.get("note") or "").strip()
        existing = await asyncio.to_thread(ctx.store.get_chain_run, cr_id)
        if existing is None:
            return JSONResponse(status_code=404, content={"detail": "chain_run_not_found"})
        if existing["status"] != "running":
            return JSONResponse(
                status_code=409,
                content={"detail": "chain_run_not_running", "status": existing["status"]},
            )
        id_ctx = await asyncio.to_thread(ctx.refresh_identity_bindings) if ctx.strict_identity else ctx.identity_context
        pending_dispatches: list[tuple[str, dict[str, Any]]] = []
        updated = await asyncio.to_thread(
            advance_chain_run,
            ctx.store,
            cr_id,
            verdict=verdict,
            outcome=outcome,
            note=note,
            hc_runner=ctx.hc_runner,
            hc_sender=ctx.hc_sender,
            team_cli_runner=ctx.team_cli_runner,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            bd_client=ctx.bd_client,
            async_dispatcher=lambda d_cr_id, d_step_ctx: pending_dispatches.append((d_cr_id, d_step_ctx)),
        )
        for d_cr_id, d_step_ctx in pending_dispatches:
            ctx.dispatch_chain_async(d_cr_id, d_step_ctx)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "chain_run_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.post("/chain-runs/{cr_id}/stop")
    async def stop_chain_run_endpoint(cr_id: str) -> JSONResponse:
        existing = await asyncio.to_thread(ctx.store.get_chain_run, cr_id)
        if existing is None:
            return JSONResponse(status_code=404, content={"detail": "chain_run_not_found"})
        updated = await asyncio.to_thread(
            ctx.store.update_chain_run,
            cr_id,
            {"status": "stopped", "current_run_id": "", "ended_at": _utc_iso()},
        )
        return JSONResponse(status_code=200, content=updated or existing)

    return router
