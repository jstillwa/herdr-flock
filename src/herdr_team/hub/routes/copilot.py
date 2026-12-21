"""Shepherd copilot endpoints: triage proposals, digests, retros, and approval gates."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.shepherd_copilot import (
    apply_memory_upkeep_item,
    execute_copilot_approval,
    generate_shepherd_digest,
    run_bead_close_retro,
    run_memory_upkeep_pass,
    triage_run_or_bead,
)

logger = logging.getLogger("herdr_team.hub_server")


async def _post_reject_bd_comment(ctx: HubContext, pid: str, proposal: Any) -> None:
    if (
        not isinstance(proposal, dict)
        or proposal.get("kind") != "repo_knowledge"
        or not proposal.get("bead_id")
        or ctx.bd_client is None
        or not callable(getattr(ctx.bd_client, "add_comment", None))
    ):
        return
    p_path = str((proposal.get("payload") or {}).get("path") or "").strip()
    comment = f"Rejected repo knowledge proposal {pid}" + (f" ({p_path})" if p_path else "") + "."
    bead_id = str(proposal["bead_id"])
    try:
        await asyncio.to_thread(ctx.bd_client.add_comment, bead_id, comment)
    except Exception as exc:
        logger.warning(
            "Failed to record copilot rejection comment on %s: %s",
            bead_id,
            exc,
            extra={
                "diag": {
                    "event": "copilot_reject_bd_comment_error",
                    "target": bead_id,
                    "error": type(exc).__name__,
                    "detail": str(exc),
                }
            },
        )


async def _handle_shepherd_triage(ctx: HubContext, request: Request) -> JSONResponse:
    body = await _parse_json_object(request, allow_empty=True)
    run_id = str(body.get("run_id") or "").strip()
    bead_id = str(body.get("bead_id") or "").strip()
    no_llm = _parse_bool(body.get("no_llm"), "no_llm", default=False)

    def _triage() -> dict[str, Any] | None:
        id_ctx = ctx.identity_context
        entries, _ = ctx.read_roster_and_sync_revision()
        avail_agents = [p.slug for p, _, _ in entries]
        return triage_run_or_bead(
            ctx.store,
            run_id=run_id,
            bead_id=bead_id,
            bd_client=ctx.bd_client,
            hc_reader=ctx.hc_reader,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            available_agents=avail_agents,
            no_llm=no_llm,
        )

    proposal = await asyncio.to_thread(_triage)
    if proposal is None:
        return JSONResponse(
            status_code=200,
            content={"skipped": True, "run_id": run_id, "bead_id": bead_id},
        )
    return JSONResponse(status_code=201, content=proposal)


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/copilot/proposals")
    def list_copilot_proposals_endpoint(
        kind: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        target_audience: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_copilot_proposals(
                kind=kind,
                status=status,
                bead_id=bead_id,
                run_id=run_id,
                project=project,
                target_audience=target_audience,
                limit=_clamp_limit(limit),
            )
        }

    @router.post("/copilot/proposals")
    async def create_copilot_proposal_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        kind = str(body.get("kind") or "").strip()
        title = str(body.get("title") or "").strip()
        summary = str(body.get("summary") or "")
        recommended_action = str(body.get("recommended_action") or "").strip()
        raw_payload = body.get("payload")
        if raw_payload is not None and not isinstance(raw_payload, dict):
            raise _BadRequest("payload_must_be_object")
        raw_sources = body.get("untrusted_sources")
        if raw_sources is not None and not isinstance(raw_sources, list):
            raise _BadRequest("untrusted_sources_must_be_list")
        contains_untrusted = (
            _parse_bool(body.get("contains_untrusted"), "contains_untrusted", default=False)
            if "contains_untrusted" in body
            else None
        )
        prop = await asyncio.to_thread(
            ctx.store.create_copilot_proposal,
            kind=kind,
            title=title,
            summary=summary,
            recommended_action=recommended_action,
            payload=dict(raw_payload or {}),
            project=str(body.get("project") or ""),
            bead_id=str(body.get("bead_id") or ""),
            run_id=str(body.get("run_id") or ""),
            agent=str(body.get("agent") or ""),
            log_excerpt=str(body.get("log_excerpt") or ""),
            untrusted_sources=raw_sources,
            contains_untrusted=contains_untrusted,
        )
        return JSONResponse(status_code=201, content=prop)

    @router.post("/copilot/proposals/{pid}/approve")
    async def approve_copilot_proposal_endpoint(pid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        action = body.get("action")
        if action is not None and not isinstance(action, str):
            raise _BadRequest("action_must_be_string")
        target_agent = body.get("target_agent")
        if target_agent is not None and not isinstance(target_agent, str):
            raise _BadRequest("target_agent_must_be_string")
        subtasks = body.get("subtasks")
        if subtasks is not None and not isinstance(subtasks, list):
            raise _BadRequest("subtasks_must_be_list")
        note = str(body.get("note") or "")
        rule_overrides = {
            k: body[k]
            for k in ("name", "body", "scope_type", "scope_value", "priority")
            if k in body and body[k] is not None
        }

        def _approve() -> tuple[str, dict[str, Any]]:
            id_ctx = ctx.refresh_identity_bindings() if ctx.strict_identity else ctx.identity_context
            repo_main_branches = (
                ctx.store.read_runtime_settings().repo_main_branches
                if callable(getattr(ctx.store, "read_runtime_settings", None))
                else None
            )
            return execute_copilot_approval(
                ctx.store,
                pid,
                action=action,
                target_agent=target_agent,
                subtasks=subtasks,
                decision_note=note,
                rule_overrides=rule_overrides or None,
                bd_client=ctx.bd_client,
                hc_runner=ctx.hc_runner,
                hc_sender=ctx.hc_sender,
                team_cli_runner=ctx.team_cli_runner,
                cmd_runner=ctx.cmd_runner,
                hub_machine=ctx.hub_machine,
                identity_ctx=id_ctx,
                repo_main_branches=repo_main_branches,
            )

        status_flag, payload = await asyncio.to_thread(_approve)
        if status_flag == "not_found":
            return JSONResponse(status_code=404, content=payload)
        if status_flag == "not_pending":
            return JSONResponse(status_code=409, content=payload)
        if status_flag == "failed":
            return JSONResponse(status_code=502, content=payload)
        return JSONResponse(status_code=200, content=payload)

    @router.post("/copilot/proposals/{pid}/reject")
    async def reject_copilot_proposal_endpoint(pid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        raw_status = str(body.get("status") or "rejected").strip().lower()
        if raw_status not in ("rejected", "dismissed"):
            raise _BadRequest("status must be 'rejected' or 'dismissed'")
        note = str(body.get("note") or "")
        claim_state, proposal = await asyncio.to_thread(
            ctx.store.claim_copilot_proposal,
            pid,
            new_status=raw_status,
            decision_note=note,
        )
        if claim_state == "not_found":
            return JSONResponse(status_code=404, content={"detail": "copilot_proposal_not_found"})
        if claim_state == "not_pending":
            return JSONResponse(
                status_code=409,
                content={"detail": "proposal_not_pending", "proposal": proposal},
            )
        await _post_reject_bd_comment(ctx, pid, proposal)
        return JSONResponse(status_code=200, content={"proposal": proposal})

    @router.post("/shepherd/triage")
    async def shepherd_triage_endpoint(request: Request) -> JSONResponse:
        return await _handle_shepherd_triage(ctx, request)

    @router.post("/shepherd/digest")
    async def shepherd_digest_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        project = str(body.get("project") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        since_hours = _parse_int(body.get("since_hours"), "since_hours", default=24, minimum=1)
        no_llm = _parse_bool(body.get("no_llm"), "no_llm", default=False)
        note = await asyncio.to_thread(
            generate_shepherd_digest,
            ctx.store,
            bd_client=ctx.bd_client,
            project=project,
            since_hours=since_hours,
            prompt=prompt,
            no_llm=no_llm,
        )
        return JSONResponse(status_code=201, content=note)

    @router.post("/shepherd/retro")
    async def shepherd_retro_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        bead_id = str(body.get("bead_id") or "").strip()
        if not bead_id:
            raise _BadRequest("bead_id is required")
        note = str(body.get("note") or "")
        handoff = body.get("handoff") if isinstance(body.get("handoff"), dict) else None
        no_llm = _parse_bool(body.get("no_llm"), "no_llm", default=False)
        res = await asyncio.to_thread(
            run_bead_close_retro,
            ctx.store,
            bead_id=bead_id,
            bd_client=ctx.bd_client,
            note=note,
            handoff=handoff,
            no_llm=no_llm,
        )
        return JSONResponse(status_code=201, content=res)

    @router.post("/shepherd/memory-upkeep")
    async def shepherd_memory_upkeep_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request, allow_empty=True)
        project = str(body.get("project") or "").strip()
        repo = str(body.get("repo") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        no_llm = _parse_bool(body.get("no_llm"), "no_llm", default=False)
        res = await asyncio.to_thread(
            run_memory_upkeep_pass,
            ctx.store,
            project=project,
            repo=repo,
            prompt=prompt,
            no_llm=no_llm,
        )
        status_code = 201 if res.get("proposal") is not None else 200
        return JSONResponse(status_code=status_code, content=res)

    @router.post("/copilot/proposals/{pid}/memory-upkeep/item")
    async def memory_upkeep_item_endpoint(pid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        item_type = body.get("item_type")
        key = body.get("key")
        action = body.get("action")
        if not isinstance(item_type, str) or not isinstance(key, str) or not isinstance(action, str):
            raise _BadRequest("item_type, key, and action must be strings")
        note = str(body.get("note") or "")
        integration_branch = str(body.get("integration_branch") or "")
        status_flag, payload = await asyncio.to_thread(
            apply_memory_upkeep_item,
            ctx.store,
            pid,
            item_type=item_type,
            key=key,
            action=action,
            integration_branch=integration_branch,
            decision_note=note,
        )
        if status_flag == "not_found":
            return JSONResponse(status_code=404, content=payload)
        if status_flag == "not_pending":
            return JSONResponse(status_code=409, content=payload)
        if status_flag == "failed":
            return JSONResponse(status_code=502, content=payload)
        return JSONResponse(status_code=200, content=payload)

    return router
