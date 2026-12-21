"""Worker run lifecycle endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.agents import VALID_KEEP_WORKTREE, validate_groups
from herdr_team.chains import handle_handoff_chains
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.identity import validate_run_identity
from herdr_team.teams import validate_project_slug


async def _handle_stop_run(ctx: HubContext, run_id: str, request: Request) -> JSONResponse:
    body = await _parse_json_object(request, allow_empty=True)
    raw_reason = body.get("reason")
    if raw_reason is not None and not isinstance(raw_reason, str):
        raise _BadRequest("reason_must_be_string")
    reason = str(raw_reason or "").strip()
    raw_exit_code = body.get("exit_code")
    exit_code: int | None = None
    if raw_exit_code is not None:
        if isinstance(raw_exit_code, bool) or not isinstance(raw_exit_code, int):
            raise _BadRequest("exit_code_must_be_int")
        exit_code = raw_exit_code
    status_code, payload = await asyncio.to_thread(
        ctx.store.stop_run,
        run_id,
        reason=reason,
        exit_code=exit_code,
    )
    if status_code == 200:
        ctx.notify_wave_event()
    return JSONResponse(status_code=status_code, content=payload)


async def _handle_create_handoff(ctx: HubContext, request: Request) -> JSONResponse:
    body = await _parse_json_object(request)
    bead_id = body.get("bead_id")
    if not isinstance(bead_id, str) or not bead_id.strip():
        raise _BadRequest("bead_id is required")
    for opt_str in ("run_id", "agent", "project", "outcome", "requested_outcome", "next"):
        val = body.get(opt_str)
        if val is not None and not isinstance(val, str):
            raise _BadRequest(f"{opt_str} must be a string")
    saved = await asyncio.to_thread(
        ctx.store.create_handoff,
        bead_id=bead_id.strip(),
        run_id=str(body.get("run_id") or ""),
        agent=str(body.get("agent") or ""),
        project=str(body.get("project") or ""),
        outcome=str(body.get("outcome") or "review"),
        requested_outcome=body.get("requested_outcome"),
        artifacts=body.get("artifacts"),
        files=body.get("files"),
        verification=body.get("verification"),
        next_step=str(body.get("next") or ""),
    )
    pending_chain_dispatches: list[tuple[str, dict[str, Any]]] = []
    chain_runs = await asyncio.to_thread(
        handle_handoff_chains,
        ctx.store,
        saved,
        hc_runner=ctx.hc_runner,
        hc_sender=ctx.hc_sender,
        team_cli_runner=ctx.team_cli_runner,
        hub_machine=ctx.hub_machine,
        identity_ctx=ctx.identity_context,
        bd_client=ctx.bd_client,
        async_dispatcher=lambda cr_id, step_ctx: pending_chain_dispatches.append((cr_id, step_ctx)),
    )
    for cr_id, step_ctx in pending_chain_dispatches:
        ctx.dispatch_chain_async(cr_id, step_ctx)
    if chain_runs:
        saved = {**saved, "chain_runs": chain_runs}
    ctx.notify_wave_event()
    return JSONResponse(status_code=201, content=saved)


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.post("/runs/intent")
    async def create_run_intent(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        bead_id = str(body.get("bead_id") or "").strip()
        agent = str(body.get("agent") or "").strip()
        if ctx.strict_identity:
            machine = str(body.get("machine") or "").strip()
        else:
            machine = str(body.get("machine") or ctx.hub_machine).strip()
        if not agent:
            return JSONResponse(status_code=400, content={"detail": "agent is required"})
        terminal = str(body.get("terminal") or "").strip()
        lead_addr = str(body.get("lead_addr") or "").strip()
        if ctx.strict_identity:
            validate_run_identity(machine, terminal, lead_addr)
        raw_project = body.get("project")
        if raw_project is not None and not isinstance(raw_project, str):
            raise _BadRequest("project_must_be_string")
        try:
            project = validate_project_slug(str(raw_project or ""), allow_empty=True)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        max_hops = _parse_int(body.get("max_hops"), "max_hops", default=20, minimum=0)
        raw_wk = body.get("worktree_kept")
        worktree_kept = None if raw_wk is None else _parse_bool(raw_wk, "worktree_kept")
        raw_wdk = body.get("worktree_dir_kept")
        worktree_dir_kept = None if raw_wdk is None else _parse_bool(raw_wdk, "worktree_dir_kept")
        raw_bk = body.get("branch_kept")
        branch_kept = None if raw_bk is None else _parse_bool(raw_bk, "branch_kept")
        raw_kw = body.get("keep_worktree")
        if raw_kw is None:
            keep_worktree = "on_dirty"
        elif not isinstance(raw_kw, str) or raw_kw.strip() not in VALID_KEEP_WORKTREE:
            raise _BadRequest(f"invalid_keep_worktree: {raw_kw}")
        else:
            keep_worktree = raw_kw.strip()
        is_temp = _parse_bool(body.get("is_temp"), "is_temp", default=True)
        raw_bp = body.get("bypass_permissions")
        bypass_permissions = None if raw_bp is None else _parse_bool(raw_bp, "bypass_permissions")
        raw_groups = body.get("groups")
        if raw_groups is None:
            groups = None
        else:
            try:
                groups = validate_groups(raw_groups, "runs/intent")
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
        raw_eg = body.get("enforce_groups")
        enforce_groups = None if raw_eg is None else _parse_bool(raw_eg, "enforce_groups")
        status_code, payload = await asyncio.to_thread(
            ctx.store.create_run_intent,
            bead_id=bead_id,
            agent=agent,
            machine=machine,
            project=project,
            repo=str(body.get("repo") or ""),
            worktree=str(body.get("worktree") or ""),
            branch=str(body.get("branch") or ""),
            base_commit=str(body.get("base_commit") or ""),
            base_branch=str(body.get("base_branch") or ""),
            terminal=terminal,
            lead_addr=lead_addr,
            max_hops=max_hops,
            worktree_kept=worktree_kept,
            worktree_dir_kept=worktree_dir_kept,
            branch_kept=branch_kept,
            keep_worktree=keep_worktree,
            is_temp=is_temp,
            harness=str(body.get("harness") or ""),
            model=str(body.get("model") or ""),
            thinking=str(body.get("thinking") or ""),
            bypass_permissions=bypass_permissions,
            groups=groups,
            enforce_groups=enforce_groups,
        )
        return JSONResponse(status_code=status_code, content=payload)

    @router.get("/runs")
    def list_runs(
        bead_id: str | None = None,
        status: str | None = None,
        machine: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        items = ctx.store.list_runs(
            bead_id=bead_id,
            status=status,
            machine=machine,
            project=project,
            limit=_clamp_limit(limit),
        )
        return {"items": ctx.enrich_runs_effective_permissions(items)}

    @router.get("/runs/{run_id}")
    def get_run(run_id: str) -> JSONResponse:
        run = ctx.store.get_run(run_id)
        if run is None:
            return JSONResponse(status_code=404, content={"detail": "run_not_found"})
        ctx.enrich_runs_effective_permissions([run])
        return JSONResponse(status_code=200, content=run)

    @router.patch("/runs/{run_id}")
    async def patch_run(run_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        updated = await asyncio.to_thread(ctx.store.update_run, run_id, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "run_not_found"})
        if updated.get("status") in ("completed", "aborted", "exited_unreported", "stopped_by_lead"):
            ctx.notify_wave_event()
        return JSONResponse(status_code=200, content=updated)

    @router.post("/runs/{run_id}/stop")
    async def stop_run(run_id: str, request: Request) -> JSONResponse:
        return await _handle_stop_run(ctx, run_id, request)

    @router.post("/runs/{run_id}/hop")
    async def hop_run(run_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        action = str(body.get("action") or "increment")
        status_code, payload = await asyncio.to_thread(ctx.store.hop_run, run_id, action=action)
        return JSONResponse(status_code=status_code, content=payload)

    @router.post("/handoffs")
    async def create_handoff(request: Request) -> JSONResponse:
        return await _handle_create_handoff(ctx, request)

    @router.get("/handoffs")
    def list_handoffs(
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_handoffs(
                bead_id=bead_id,
                run_id=run_id,
                project=project,
                limit=_clamp_limit(limit),
            )
        }

    return router
