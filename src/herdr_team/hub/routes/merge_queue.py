"""Serialized per-repo worktree merge queue endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team._worktree_probe import normalize_worktree_path
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.hub.store_merge_queue import compute_merge_repo_key
from herdr_team.identity import validate_question_identity, validate_run_identity
from herdr_team.merge_queue import process_next_merge_queue_item


def _resolve_target_run_for_queue(ctx: HubContext, target_id: str) -> dict[str, Any] | None:
    clean = (target_id or "").strip()
    if not clean:
        return None
    run = ctx.store.get_run(clean)
    if run is not None:
        return run
    runs = ctx.store.list_runs(bead_id=clean, limit=50)
    for r in runs:
        if str(r.get("branch") or "").strip() and str(r.get("repo") or "").strip():
            return r
    return runs[0] if runs else None


def _parse_verify_timeout_sec(raw_timeout: Any) -> float:
    if raw_timeout is None:
        return 300.0
    if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)) or float(raw_timeout) <= 0:
        raise _BadRequest("verify_timeout_sec_must_be_positive_number")
    return float(raw_timeout)


def _validate_merge_run_identifiers(
    run: dict[str, Any] | None,
    *,
    run_id: str,
    bead_id: str,
    caller_repo: str,
    caller_branch: str,
) -> None:
    if run is None:
        return
    r_id = str(run.get("id") or "").strip()
    r_bead = str(run.get("bead_id") or "").strip()
    r_repo = str(run.get("repo") or "").strip()
    r_branch = str(run.get("branch") or "").strip()
    if run_id and r_id and run_id != r_id:
        raise _BadRequest(f"merge_identifier_mismatch: run_id '{run_id}' != resolved run '{r_id}'")
    if bead_id and r_bead and bead_id != r_bead:
        raise _BadRequest(f"merge_identifier_mismatch: bead_id '{bead_id}' != run bead_id '{r_bead}'")
    if caller_repo and r_repo and normalize_worktree_path(caller_repo) != normalize_worktree_path(r_repo):
        raise _BadRequest(f"merge_identifier_mismatch: repo '{caller_repo}' != run repo '{r_repo}'")
    if caller_branch and r_branch and caller_branch != r_branch:
        raise _BadRequest(f"merge_identifier_mismatch: branch '{caller_branch}' != run branch '{r_branch}'")


def _register_merge_queue_item_actions(router: APIRouter, ctx: HubContext) -> None:
    @router.post("/merge-queue/{item_id}/retry")
    async def retry_merge_queue_item_endpoint(item_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        raw_v = body.get("verify_cmd")
        if raw_v is not None and not isinstance(raw_v, str):
            raise _BadRequest("verify_cmd_must_be_string")
        raw_allow = body.get("allow_unverified")
        allow_unverified = None if raw_allow is None else _parse_bool(raw_allow, "allow_unverified")
        auto_process = _parse_bool(body.get("auto_process"), "auto_process", default=True)
        code, payload = await asyncio.to_thread(
            ctx.store.retry_merge_queue_item,
            item_id,
            verify_cmd=raw_v,
            allow_unverified=allow_unverified,
        )
        if code == 200 and auto_process:
            ctx.dispatch_merge_queue_async(str(payload.get("repo_key") or ""))
        return JSONResponse(status_code=code, content=payload)

    @router.post("/merge-queue/{item_id}/cancel")
    async def cancel_merge_queue_item_endpoint(item_id: str) -> JSONResponse:
        code, payload = await asyncio.to_thread(ctx.store.cancel_merge_queue_item, item_id)
        return JSONResponse(status_code=code, content=payload)

    @router.delete("/merge-queue/{item_id}")
    async def delete_merge_queue_item_endpoint(item_id: str) -> JSONResponse:
        code, payload = await asyncio.to_thread(ctx.store.cancel_merge_queue_item, item_id)
        return JSONResponse(status_code=code, content=payload)


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/merge-queue")
    def list_merge_queue_endpoint(
        repo: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_merge_queue(
                repo=repo,
                status=status,
                bead_id=bead_id,
                run_id=run_id,
                limit=_clamp_limit(limit),
            )
        }

    @router.get("/merge-queue/{item_id}")
    def get_merge_queue_item_endpoint(item_id: str) -> JSONResponse:
        item = ctx.store.get_merge_queue_item(item_id)
        if item is None:
            return JSONResponse(status_code=404, content={"detail": "merge_queue_item_not_found"})
        return JSONResponse(status_code=200, content=item)

    @router.post("/merge-queue")
    async def enqueue_merge_queue_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        target_id = str(body.get("target_id") or "").strip()
        run_id = str(body.get("run_id") or "").strip()
        bead_id = str(body.get("bead_id") or "").strip()

        run: dict[str, Any] | None = None
        if target_id:
            run = await asyncio.to_thread(_resolve_target_run_for_queue, ctx, target_id)
        elif run_id:
            run = await asyncio.to_thread(ctx.store.get_run, run_id)
        elif bead_id:
            run = await asyncio.to_thread(_resolve_target_run_for_queue, ctx, bead_id)

        if (
            target_id
            and run is None
            and not (str(body.get("repo") or "").strip() and str(body.get("branch") or "").strip())
        ):
            return JSONResponse(status_code=404, content={"detail": "run_not_found", "target_id": target_id})

        if run is not None and run.get("identity_state") == "unresolved":
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "identity_unresolved",
                    "run_id": run.get("id", ""),
                    "repair_reasons": run.get("repair_reasons", []),
                },
            )

        _validate_merge_run_identifiers(
            run,
            run_id=run_id,
            bead_id=bead_id,
            caller_repo=str(body.get("repo") or "").strip(),
            caller_branch=str(body.get("branch") or "").strip(),
        )

        repo = str(body.get("repo") or (run or {}).get("repo") or "").strip()
        branch = str(body.get("branch") or (run or {}).get("branch") or "").strip()
        base_branch = str(
            body.get("base_branch") or body.get("into") or (run or {}).get("base_branch") or "main"
        ).strip()
        base_branch = base_branch or "main"
        require_checked_out_base = _parse_bool(
            body.get("require_checked_out_base"), "require_checked_out_base", default=False
        )
        worktree = str(body.get("worktree") if "worktree" in body else ((run or {}).get("worktree") or "")).strip()
        machine = str(body.get("machine") if "machine" in body else ((run or {}).get("machine") or "")).strip()
        eff_run_id = run_id or str((run or {}).get("id") or "").strip()
        eff_bead_id = bead_id or str((run or {}).get("bead_id") or "").strip()
        agent = str(body.get("agent") if "agent" in body else ((run or {}).get("agent") or "")).strip()
        terminal = str(body.get("terminal") if "terminal" in body else ((run or {}).get("terminal") or "")).strip()
        lead_addr = str(body.get("lead_addr") if "lead_addr" in body else ((run or {}).get("lead_addr") or "")).strip()
        project = str(body.get("project") if "project" in body else ((run or {}).get("project") or "")).strip()
        verify_cmd = str(body.get("verify_cmd") or "").strip()
        allow_unverified = _parse_bool(body.get("allow_unverified"), "allow_unverified", default=False)
        close_on_merge = _parse_bool(body.get("close_on_merge"), "close_on_merge", default=False)
        yes = _parse_bool(body.get("yes"), "yes", default=False)
        auto_process = _parse_bool(body.get("auto_process"), "auto_process", default=True)
        if not repo:
            raise _BadRequest("repo_required")
        if not branch:
            raise _BadRequest("branch_required")
        if ctx.strict_identity:
            if machine:
                validate_run_identity(machine, terminal, lead_addr)
            else:
                validate_question_identity(terminal, lead_addr)
        code, payload = await asyncio.to_thread(
            ctx.store.enqueue_merge_queue_item,
            repo=repo,
            branch=branch,
            base_branch=base_branch,
            require_checked_out_base=require_checked_out_base,
            worktree=worktree,
            machine=machine,
            run_id=eff_run_id,
            bead_id=eff_bead_id,
            agent=agent,
            terminal=terminal,
            lead_addr=lead_addr,
            project=project,
            verify_cmd=verify_cmd,
            allow_unverified=allow_unverified,
            close_on_merge=close_on_merge,
            yes=yes,
        )
        if code == 201 and auto_process:
            ctx.dispatch_merge_queue_async(str(payload.get("repo_key") or ""))
        return JSONResponse(status_code=code, content=payload)

    @router.post("/merge-queue/process")
    async def process_merge_queue_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        item_id = str(body.get("item_id") or "").strip() or None
        raw_repo = str(body.get("repo") or "").strip()
        raw_machine = str(body.get("machine") or "").strip()
        repo_key = compute_merge_repo_key(raw_repo, raw_machine) if raw_repo else None
        verify_timeout_sec = _parse_verify_timeout_sec(body.get("verify_timeout_sec"))

        id_ctx = await asyncio.to_thread(ctx.refresh_identity_bindings) if ctx.strict_identity else ctx.identity_context
        status, item = await asyncio.to_thread(
            process_next_merge_queue_item,
            ctx.store,
            repo_key=repo_key,
            item_id=item_id,
            hc_runner=ctx.hc_runner,
            hc_sender=ctx.hc_sender,
            cmd_runner=ctx.cmd_runner,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            bd_client=ctx.bd_client,
            verify_timeout_sec=verify_timeout_sec,
        )
        if status == "not_found":
            return JSONResponse(status_code=404, content={"detail": "merge_queue_item_not_found"})
        if status in ("repo_busy", "busy"):
            return JSONResponse(
                status_code=409,
                content={"detail": "repo_merge_in_progress", "item": item},
            )
        if status.startswith("invalid_status:"):
            return JSONResponse(status_code=409, content={"detail": status, "item": item})
        if status == "empty":
            return JSONResponse(status_code=200, content={"processed": False, "reason": "empty"})
        return JSONResponse(status_code=200, content={"processed": True, "item": item})

    _register_merge_queue_item_actions(router, ctx)
    return router
