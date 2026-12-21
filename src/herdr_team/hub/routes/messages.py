"""Message log and queued delivery endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.delivery import (
    DEFAULT_MAX_ATTEMPTS,
    deliver_one,
    post_exited_bounce_message,
    resolve_exited_bounce_plan,
)
from herdr_team.dispatch import classify_send_error
from herdr_team.hub.context import HubContext
from herdr_team.hub.delivery import deliver_queued_messages_once
from herdr_team.hub.http import _parse_json_object, _parse_lease_sec
from herdr_team.hub.store_messages_delivery import _MESSAGE_STATUSES
from herdr_team.identity import (
    HUMAN_SENTINEL,
    validate_message_identity,
    validate_snapshot_envelope,
)
from herdr_team.terminals import TerminalIndex


async def _handle_retarget_messages(ctx: HubContext, request: Request) -> JSONResponse:
    body = await _parse_json_object(request)
    raw_from = body.get("from_terminals")
    if raw_from is None and isinstance(body.get("from_terminal"), str):
        raw_from = [body["from_terminal"]]
    if not isinstance(raw_from, list):
        raise _BadRequest("from_terminals_must_be_list")
    from_terminals: list[str] = []
    for item in raw_from:
        if not isinstance(item, str):
            raise _BadRequest("from_terminals_must_be_list_of_strings")
        clean = item.strip()
        if clean == HUMAN_SENTINEL:
            raise _BadRequest("cannot_retarget_human_sentinel")
        if clean:
            from_terminals.append(clean)
    if not from_terminals:
        raise _BadRequest("from_terminals is required")
    raw_to_terminal = body.get("to_terminal")
    if not isinstance(raw_to_terminal, str) or not raw_to_terminal.strip():
        raise _BadRequest("to_terminal is required")
    raw_to_machine = body.get("to_machine")
    if raw_to_machine is not None and not isinstance(raw_to_machine, str):
        raise _BadRequest("to_machine_must_be_string")
    raw_to_run_id = body.get("to_run_id")
    if raw_to_run_id is not None and not isinstance(raw_to_run_id, str):
        raise _BadRequest("to_run_id_must_be_string")
    raw_project = body.get("project")
    if raw_project is not None and not isinstance(raw_project, str):
        raise _BadRequest("project_must_be_string")
    result = await asyncio.to_thread(
        ctx.store.retarget_delivery,
        from_terminals,
        raw_to_terminal.strip(),
        (raw_to_machine or "").strip(),
        to_run_id=(raw_to_run_id or "").strip(),
        project=raw_project.strip() if raw_project is not None else None,
    )
    return JSONResponse(status_code=200, content=result)


async def _handle_claim_message(ctx: HubContext, msg_id: str, request: Request) -> JSONResponse:
    body = await _parse_json_object(request, allow_empty=True)
    owner = str(body.get("owner") or "").strip() or "client"
    lease_sec = _parse_lease_sec(body.get("lease_sec"))
    require_fifo = _parse_bool(body.get("require_fifo"), "require_fifo", default=False)
    raw_aliases = body.get("target_aliases")
    if raw_aliases is not None and not isinstance(raw_aliases, list):
        raise _BadRequest("target_aliases_must_be_list")
    aliases = [str(a).strip() for a in (raw_aliases or []) if str(a).strip()]
    raw_expected = body.get("expected_to_addrs")
    expected_to_addrs: list[str] | None = None
    if raw_expected is not None:
        if not isinstance(raw_expected, list):
            raise _BadRequest("expected_to_addrs_must_be_list")
        expected_to_addrs = []
        for item in raw_expected:
            if not isinstance(item, str):
                raise _BadRequest("expected_to_addrs_must_be_list_of_strings")
            clean = item.strip()
            if clean:
                expected_to_addrs.append(clean)
    code, payload = await asyncio.to_thread(
        ctx.store.claim_message,
        msg_id,
        owner=owner,
        lease_sec=lease_sec,
        require_fifo=require_fifo,
        target_aliases=aliases or None,
        expected_to_addrs=expected_to_addrs,
    )
    return JSONResponse(status_code=code, content=payload)


async def _handle_ack_message(ctx: HubContext, msg_id: str, request: Request) -> JSONResponse:
    body = await _parse_json_object(request)
    status = str(body.get("status") or "delivered").strip() or "delivered"
    claim_token = str(body.get("claim_token") or "").strip()
    raw_err = body.get("last_error")
    if raw_err is not None and not isinstance(raw_err, str):
        raise _BadRequest("last_error_must_be_string_or_null")
    recipient = body.get("delivered_to")
    if recipient is not None:
        if not isinstance(recipient, str) or not recipient.strip():
            raise _BadRequest("delivered_to_must_be_a_nonempty_address")
        if ctx.strict_identity:
            validate_message_identity(HUMAN_SENTINEL, HUMAN_SENTINEL, delivered_to=recipient.strip())
            recipient = recipient.strip()
    max_attempts = _parse_int(body.get("max_attempts"), "max_attempts", default=DEFAULT_MAX_ATTEMPTS, minimum=0)
    default_consume = not (status == "queued" and raw_err is not None and classify_send_error(raw_err) == "busy")
    consume_attempt = _parse_bool(body.get("consume_attempt"), "consume_attempt", default=default_consume)
    raw_next_retry = body.get("next_retry_at")
    if raw_next_retry is not None and not isinstance(raw_next_retry, str):
        raise _BadRequest("next_retry_at_must_be_string_or_null")
    raw_to_addr = body.get("to_addr")
    if raw_to_addr is not None:
        if not isinstance(raw_to_addr, str) or not raw_to_addr.strip():
            raise _BadRequest("to_addr_must_be_nonempty")
        raw_to_addr = raw_to_addr.strip()
        if ctx.strict_identity:
            validate_message_identity(HUMAN_SENTINEL, raw_to_addr)
    raw_to_agent = body.get("to_agent")
    if raw_to_agent is not None and not isinstance(raw_to_agent, str):
        raise _BadRequest("to_agent_must_be_string")
    raw_project = body.get("project")
    if raw_project is not None and not isinstance(raw_project, str):
        raise _BadRequest("project_must_be_string")
    raw_bounced_to = body.get("bounced_to")
    if raw_bounced_to is not None and not isinstance(raw_bounced_to, str):
        raise _BadRequest("bounced_to_must_be_string")

    def _ack_and_maybe_bounce() -> tuple[int, dict[str, Any]]:
        code, payload = ctx.store.ack_message_delivery(
            msg_id,
            status=status,
            claim_token=claim_token,
            last_error=raw_err,
            recipient_addr=recipient,
            local_machine=ctx.hub_machine,
            max_attempts=max_attempts,
            consume_attempt=consume_attempt,
            next_retry_at=raw_next_retry,
            to_addr=raw_to_addr,
            to_agent=raw_to_agent,
            project=raw_project,
            bounced_to=raw_bounced_to,
        )
        if (
            code == 200
            and payload.get("status") == "failed"
            and raw_err
            and classify_send_error(raw_err) == "dead"
            and not str(payload.get("bounced_to") or "").strip()
            and ctx.has_terminal_snapshot
        ):
            with ctx.activity_lock:
                cached_terms = ctx.cached_terminals_locked()
                covered = list(ctx._terminals_by_machine.keys())
            id_ctx = ctx.identity_context
            if id_ctx is not None:
                snap_for_idx: dict[str, Any] = {
                    "observer_machine": ctx.hub_machine,
                    "local_machine": ctx.hub_machine,
                    "machines": [
                        {"id": m, "machine": m, "state": "connected"} for m in covered if m != ctx.hub_machine
                    ],
                    "terminals": cached_terms,
                }
            else:
                snap_for_idx = {
                    "local_machine": ctx.hub_machine,
                    "machines": [
                        {"name": m, "state": "connected"} for m in covered if m not in (ctx.hub_machine, "local")
                    ],
                    "terminals": cached_terms,
                }
            ack_index = TerminalIndex.from_snapshot(
                snap_for_idx,
                hub_machine=ctx.hub_machine,
                identity_ctx=id_ctx,
            )
            bounce_to, bounce_agent, eff_err = resolve_exited_bounce_plan(
                ctx.store,
                payload,
                ack_index,
                default_error=raw_err,
            )
            if bounce_to or eff_err != str(payload.get("last_error") or ""):
                upd = ctx.store.update_message(
                    msg_id,
                    {"bounced_to": bounce_to, "last_error": eff_err},
                )
                if upd is not None:
                    payload = upd
                if bounce_to:
                    post_exited_bounce_message(
                        ctx.store,
                        payload,
                        bounce_to_addr=bounce_to,
                        bounce_to_agent=bounce_agent,
                    )
        return code, payload

    code, payload = await asyncio.to_thread(_ack_and_maybe_bounce)
    return JSONResponse(status_code=code, content=payload)


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/messages")
    def list_messages(
        limit: int = 200,
        q: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        project: str | None = None,
        to_addr: str | None = None,
        order: str = "desc",
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_messages(
                limit=_clamp_limit(limit),
                q=q,
                bead_id=bead_id,
                status=status,
                project=project,
                to_addr=to_addr,
                order=order,
            )
        }

    @router.post("/messages")
    async def post_message(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        from_addr = str(body.get("from_addr") or "").strip()
        to_addr = str(body.get("to_addr") or "").strip()
        text = str(body.get("body") or "")
        if not from_addr or not to_addr or not text.strip():
            return JSONResponse(
                status_code=400,
                content={"detail": "from_addr, to_addr, and body are required"},
            )
        raw_status = body.get("status")
        status = str(raw_status).strip() if raw_status is not None else ""
        if not status and "delivered" in body and body["delivered"] is not None:
            delivered_flag = _parse_bool(body.get("delivered"), "delivered")
            status = "delivered" if delivered_flag else "failed"
        if not status:
            status = "delivered"
        if status not in _MESSAGE_STATUSES:
            raise _BadRequest(f"invalid_message_status: {status}")
        if status == "delivering":
            raise _BadRequest("cannot_set_delivering_without_claim")
        if ctx.strict_identity:
            validate_message_identity(from_addr, to_addr)
        attempts = _parse_int(body.get("attempts"), "attempts", default=0, minimum=0)
        delivered_at = body.get("delivered_at")
        if delivered_at is not None and not isinstance(delivered_at, str):
            raise _BadRequest("delivered_at_must_be_string_or_null")
        msg = await asyncio.to_thread(
            ctx.store.post_message,
            from_addr=from_addr,
            to_addr=to_addr,
            body=text,
            bead_id=str(body.get("bead_id") or ""),
            run_id=str(body.get("run_id") or ""),
            kind=str(body.get("kind") or "request"),
            mode=str(body.get("mode") or "send"),
            status=status,
            from_agent=str(body.get("from_agent") or ""),
            to_agent=str(body.get("to_agent") or ""),
            project=str(body.get("project") or ""),
            delivered_at=delivered_at,
            attempts=attempts,
            last_error=str(body.get("last_error") or ""),
        )
        return JSONResponse(status_code=201, content=msg)

    @router.post("/messages/deliver")
    async def deliver_messages_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        if raw and raw.strip():
            snapshot = await _parse_json_object(request)
            if ctx.strict_identity:
                validate_snapshot_envelope(snapshot)
                id_ctx = await asyncio.to_thread(ctx.resolve_identity_context)
            else:
                id_ctx = ctx.identity_context
        else:
            snapshot = await asyncio.to_thread(ctx.hc_runner, ["ls", "--all", "--json"])
            if not isinstance(snapshot, dict):
                return JSONResponse(status_code=500, content={"detail": "invalid_hc_snapshot"})
            id_ctx = (
                await asyncio.to_thread(ctx.resolve_identity_context) if ctx.strict_identity else ctx.identity_context
            )
            if ctx.strict_identity and id_ctx is not None and "identity_version" not in snapshot:
                snapshot = id_ctx.enrich_snapshot(snapshot)
        result = await asyncio.to_thread(
            deliver_queued_messages_once,
            ctx.store,
            snapshot,
            hc_sender=ctx.hc_sender,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            strict_identity=ctx.strict_identity,
            now_ts=ctx.now_ts,
        )
        return JSONResponse(status_code=200, content=result)

    @router.post("/messages/retarget")
    async def retarget_messages_endpoint(request: Request) -> JSONResponse:
        return await _handle_retarget_messages(ctx, request)

    @router.post("/messages/{msg_id}/claim")
    async def claim_message_endpoint(msg_id: str, request: Request) -> JSONResponse:
        return await _handle_claim_message(ctx, msg_id, request)

    @router.post("/messages/{msg_id}/ack")
    async def ack_message_endpoint(msg_id: str, request: Request) -> JSONResponse:
        return await _handle_ack_message(ctx, msg_id, request)

    @router.patch("/messages/{msg_id}")
    async def patch_message_endpoint(msg_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        recipient = body.get("delivered_to")
        if recipient is not None:
            if not isinstance(recipient, str) or not recipient.strip():
                raise _BadRequest("delivered_to_must_be_a_nonempty_address")
            if ctx.strict_identity:
                validate_message_identity(HUMAN_SENTINEL, HUMAN_SENTINEL, delivered_to=recipient.strip())
                recipient = recipient.strip()
        updated = await asyncio.to_thread(
            ctx.store.update_message,
            msg_id,
            body,
            recipient_addr=recipient,
        )
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "message_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.delete("/messages/{msg_id}")
    def delete_message_endpoint(msg_id: str) -> JSONResponse:
        if not ctx.store.delete_message(msg_id):
            return JSONResponse(status_code=404, content={"detail": "message_not_found"})
        return JSONResponse(status_code=200, content={"deleted": True, "id": msg_id})

    @router.post("/messages/{msg_id}/deliver")
    async def deliver_single_message_endpoint(msg_id: str, request: Request) -> JSONResponse:
        raw = await request.body()
        if raw and raw.strip():
            snapshot = await _parse_json_object(request)
            if ctx.strict_identity:
                validate_snapshot_envelope(snapshot)
                id_ctx = await asyncio.to_thread(ctx.resolve_identity_context)
            else:
                id_ctx = ctx.identity_context
        else:
            snapshot = await asyncio.to_thread(ctx.hc_runner, ["ls", "--all", "--json"])
            if not isinstance(snapshot, dict):
                return JSONResponse(status_code=500, content={"detail": "invalid_hc_snapshot"})
            id_ctx = (
                await asyncio.to_thread(ctx.resolve_identity_context) if ctx.strict_identity else ctx.identity_context
            )
            if ctx.strict_identity and id_ctx is not None and "identity_version" not in snapshot:
                snapshot = id_ctx.enrich_snapshot(snapshot)

        status_code, payload = await asyncio.to_thread(
            deliver_one,
            ctx.store,
            msg_id,
            snapshot,
            hc_sender=ctx.hc_sender,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            now_ts=ctx.now_ts,
        )
        return JSONResponse(status_code=status_code, content=payload)

    return router
