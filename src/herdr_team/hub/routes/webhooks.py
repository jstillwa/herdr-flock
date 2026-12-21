"""Webhook definitions, event queue, approval actions, and inbound /hooks/{slug}."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.ci_loop import (
    extract_check_run_info,
    format_ci_failure_excerpt,
    is_ci_failure_event,
    is_ci_success_event,
    matches_payload_filter,
    resolve_ci_owning_run,
)
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import (
    _parse_finite_json_float,
    _parse_json_object,
    _read_bounded_body,
    _reject_json_constant,
)
from herdr_team.hub.scheduler import dispatch_webhook_event
from herdr_team.hub.webhook_catalog import (
    _MAX_WEBHOOK_BODY_BYTES,
    _MAX_WEBHOOK_PREVIEW_CHARS,
    _WEBHOOK_EVENT_STATUSES,
    _WEBHOOK_SLUG_RE,
    _render_webhook_prompt,
    _resolve_webhook_event_metadata,
)
from herdr_team.identity import validate_durable_machine


def _parse_inbound_webhook_payload(raw_body: bytes) -> tuple[str, Any]:
    payload_text = raw_body.decode("utf-8", errors="replace")
    if not payload_text.strip():
        return payload_text, None
    try:
        obj = json.loads(
            payload_text,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
        return payload_text, obj
    except (ValueError, _BadRequest):
        return payload_text, None


def _reset_ci_state_for_success(ctx: HubContext, webhook: dict[str, Any], ci_info: dict[str, str]) -> None:
    owning_run, resolved_bead = resolve_ci_owning_run(
        ctx.store,
        branch=ci_info["branch"],
        bead_id=ci_info["bead_id"],
        project=str(webhook.get("project") or ""),
        machine=str(webhook.get("machine") or ""),
        repo=str(webhook.get("repo") or ""),
        allow_unscoped=bool(webhook.get("allow_unscoped", False)),
    )
    eff_bead = resolved_bead or str((owning_run or {}).get("bead_id") or "").strip()
    eff_branch = ci_info["branch"] or str((owning_run or {}).get("branch") or "").strip()
    ctx.store.reset_webhook_ci_state(
        webhook_id=str(webhook["id"]),
        match_keys=(ci_info["bead_id"], eff_bead, eff_branch, ci_info["check_name"]),
        branch=eff_branch,
        check_name=ci_info["check_name"],
    )


def _classify_inbound_webhook(
    webhook: dict[str, Any],
    *,
    event_type: str,
    prompt_event: str,
    payload_text: str,
    payload_obj: Any,
    ci_info: dict[str, str],
) -> tuple[bool, bool, str, str, str, str]:
    ci_loop_enabled = bool(webhook.get("ci_loop"))
    ci_success = ci_loop_enabled and is_ci_success_event(ci_info)
    ci_failure = ci_loop_enabled and is_ci_failure_event(ci_info)
    filter_matched = matches_payload_filter(
        webhook.get("payload_filter") or {},
        event_type=event_type,
        payload_obj=payload_obj,
    )
    should_dispatch = filter_matched and (not ci_loop_enabled or ci_failure)
    if ci_failure and not str(webhook.get("prompt_template") or "").strip():
        rendered_prompt = format_ci_failure_excerpt(ci_info)
    else:
        rendered_prompt = _render_webhook_prompt(
            str(webhook.get("prompt_template") or ""),
            slug=str(webhook["slug"]),
            name=str(webhook["name"]),
            event_type=prompt_event,
            payload_text=payload_text,
            payload_obj=payload_obj,
        )
    if not filter_matched:
        return (
            ci_success,
            should_dispatch,
            "filtered",
            "CI check passed; reset retry counter" if ci_success else "Filtered out by payload_filter",
            rendered_prompt,
            json.dumps(ci_info, allow_nan=False) if ci_loop_enabled else "",
        )
    if ci_loop_enabled and not ci_failure:
        return (
            ci_success,
            should_dispatch,
            "filtered",
            "CI check passed; reset retry counter" if ci_success else "Non-failure CI event ignored",
            rendered_prompt,
            json.dumps(ci_info, allow_nan=False),
        )
    initial_status = "held" if bool(webhook["require_approval"]) else "approved"
    return (
        ci_success,
        should_dispatch,
        initial_status,
        "",
        rendered_prompt,
        json.dumps(ci_info, allow_nan=False) if ci_loop_enabled else "",
    )


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/webhooks")
    def list_webhooks_endpoint() -> dict[str, Any]:
        return {"items": ctx.store.list_webhooks()}

    @router.post("/webhooks")
    async def create_webhook_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        slug = body.get("slug")
        name = body.get("name")
        if not isinstance(slug, str) or not isinstance(name, str):
            raise _BadRequest("slug and name must be strings")
        for opt_str in ("target_mode", "agent", "team_slug", "project", "machine", "repo", "prompt_template"):
            if opt_str in body and body[opt_str] is not None and not isinstance(body[opt_str], str):
                raise _BadRequest(f"{opt_str}_must_be_string")
        enabled = _parse_bool(body.get("enabled"), "enabled", default=True)
        require_approval = _parse_bool(body.get("require_approval"), "require_approval", default=True)
        bypass_permissions = _parse_bool(body.get("bypass_permissions"), "bypass_permissions", default=False)
        allow_unscoped = _parse_bool(body.get("allow_unscoped"), "allow_unscoped", default=False)
        ci_loop = _parse_bool(body.get("ci_loop"), "ci_loop", default=False)
        ci_max_retries = _parse_int(body.get("ci_max_retries"), "ci_max_retries", default=3, minimum=0)
        payload_filter = body.get("payload_filter")
        machine = str(body.get("machine") or "").strip()
        if ctx.strict_identity:
            machine = validate_durable_machine(machine, field_name="webhooks.machine")
        webhook, raw_secret = await asyncio.to_thread(
            ctx.store.create_webhook,
            slug=slug,
            name=name,
            target_mode=("persistent" if body.get("target_mode") is None else str(body.get("target_mode"))),
            agent=str(body.get("agent") or ""),
            team_slug=str(body.get("team_slug") or ""),
            project=str(body.get("project") or ""),
            machine=machine,
            repo=str(body.get("repo") or ""),
            bypass_permissions=bypass_permissions,
            allow_unscoped=allow_unscoped,
            ci_loop=ci_loop,
            ci_max_retries=ci_max_retries,
            payload_filter=payload_filter,
            require_approval=require_approval,
            enabled=enabled,
            prompt_template=str(body.get("prompt_template") or ""),
        )
        return JSONResponse(status_code=201, content={"webhook": webhook, "secret": raw_secret})

    @router.patch("/webhooks/{wid}")
    async def patch_webhook_endpoint(wid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        if ctx.strict_identity and "machine" in body and body["machine"] is not None:
            validate_durable_machine(body["machine"], field_name="webhooks.machine")
        updated = await asyncio.to_thread(ctx.store.update_webhook, wid, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "webhook_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.post("/webhooks/{wid}/rotate-secret")
    def rotate_webhook_secret_endpoint(wid: str) -> JSONResponse:
        rotated = ctx.store.rotate_webhook_secret(wid)
        if rotated is None:
            return JSONResponse(status_code=404, content={"detail": "webhook_not_found"})
        webhook, raw_secret = rotated
        return JSONResponse(status_code=200, content={"webhook": webhook, "secret": raw_secret})

    @router.delete("/webhooks/{wid}")
    def delete_webhook_endpoint(wid: str) -> JSONResponse:
        if not ctx.store.delete_webhook(wid):
            return JSONResponse(status_code=404, content={"detail": "webhook_not_found"})
        return JSONResponse(status_code=200, content={"deleted": True, "id": wid})

    @router.get("/webhook-events")
    def list_webhook_events_endpoint(
        webhook_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        if status is not None and status.strip() != "" and status.strip() not in _WEBHOOK_EVENT_STATUSES:
            raise _BadRequest(f"invalid_webhook_event_status: {status}")
        return {
            "items": ctx.store.list_webhook_events(
                webhook_id=webhook_id,
                status=(status.strip() if status else None),
                limit=_clamp_limit(limit),
            )
        }

    @router.post("/webhook-events/{eid}/approve")
    def approve_webhook_event_endpoint(eid: str) -> JSONResponse:
        ev_check = ctx.store.get_webhook_event(eid)
        if ev_check is not None:
            wh_check = ctx.store.get_webhook(str(ev_check["webhook_id"]))
            if wh_check is not None and wh_check.get("identity_state") == "unresolved":
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "identity_unresolved",
                        "error": "identity_unresolved",
                        "webhook_id": str(wh_check["id"]),
                        "repair_reasons": wh_check.get("repair_reasons", []),
                    },
                )
        id_ctx = ctx.refresh_identity_bindings() if ctx.strict_identity else ctx.identity_context
        claim_state, existing = ctx.store.claim_held_webhook_event(eid, new_status="approved")
        if claim_state == "not_found":
            return JSONResponse(status_code=404, content={"detail": "webhook_event_not_found"})
        if claim_state == "not_held":
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "webhook_event_not_held",
                    "status": existing["status"] if existing else "",
                },
            )
        updated = dispatch_webhook_event(
            ctx.store,
            eid,
            hc_runner=ctx.hc_runner,
            hc_sender=ctx.hc_sender,
            team_cli_runner=ctx.team_cli_runner,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            bd_client=ctx.bd_client,
        )
        return JSONResponse(status_code=200, content=updated)

    @router.post("/webhook-events/{eid}/reject")
    def reject_webhook_event_endpoint(eid: str) -> JSONResponse:
        claim_state, existing = ctx.store.claim_held_webhook_event(eid, new_status="rejected")
        if claim_state == "not_found":
            return JSONResponse(status_code=404, content={"detail": "webhook_event_not_found"})
        if claim_state == "not_held":
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "webhook_event_not_held",
                    "status": existing["status"] if existing else "",
                },
            )
        assert existing is not None
        return JSONResponse(status_code=200, content=existing)

    @router.post("/hooks/{slug}")
    async def receive_webhook_endpoint(slug: str, request: Request) -> JSONResponse:
        if not _WEBHOOK_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid_webhook_slug: '{slug}'")
        raw_body = await _read_bounded_body(request, _MAX_WEBHOOK_BODY_BYTES)
        if raw_body is None:
            return JSONResponse(status_code=413, content={"detail": "payload_too_large"})

        auth_header = request.headers.get("authorization") or ""
        bearer_secret = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
        x_secret = (request.headers.get("x-herdr-webhook-secret") or "").strip()
        sig_header = (request.headers.get("x-hub-signature-256") or "").strip()

        status_code_key, webhook, replay_key = await asyncio.to_thread(
            ctx.store.verify_webhook_request,
            slug,
            presented_secrets=(x_secret, bearer_secret),
            signature_header=sig_header,
            raw_body=raw_body,
        )
        if status_code_key == "not_found":
            return JSONResponse(status_code=404, content={"detail": "webhook_not_found"})
        if status_code_key == "disabled":
            return JSONResponse(status_code=403, content={"detail": "webhook_disabled"})
        if status_code_key != "ok" or webhook is None:
            return JSONResponse(status_code=401, content={"detail": "invalid_webhook_secret"})

        payload_text, payload_obj = _parse_inbound_webhook_payload(raw_body)
        prompt_event, event_type, safe_headers = _resolve_webhook_event_metadata(request.headers, payload_obj)
        ci_info = extract_check_run_info(payload_obj, event_type=event_type)
        ci_success, should_dispatch, initial_status, filter_summary, rendered_prompt, ci_info_json = (
            _classify_inbound_webhook(
                webhook,
                event_type=event_type,
                prompt_event=prompt_event,
                payload_text=payload_text,
                payload_obj=payload_obj,
                ci_info=ci_info,
            )
        )
        admit_status, event, extra = await asyncio.to_thread(
            ctx.store.admit_webhook_event,
            webhook_id=str(webhook["id"]),
            webhook_slug=str(webhook["slug"]),
            webhook_name=str(webhook["name"]),
            replay_key=replay_key,
            status=initial_status,
            source_ip=(request.client.host if request.client else ""),
            event_type=event_type,
            headers=safe_headers,
            payload_preview=payload_text[:_MAX_WEBHOOK_PREVIEW_CHARS],
            rendered_prompt=rendered_prompt,
            bead_id=ci_info["bead_id"],
            branch=ci_info["branch"],
            summary=filter_summary,
            ci_info_json=ci_info_json,
            expected_updated_at=str(webhook.get("updated_at") or ""),
            now_ts=ctx.now_ts,
        )
        if admit_status == "not_found":
            return JSONResponse(status_code=404, content={"detail": "webhook_not_found"})
        if admit_status == "disabled":
            return JSONResponse(status_code=403, content={"detail": "webhook_disabled"})
        if admit_status == "rate_limited":
            retry_after = int(extra) if isinstance(extra, int) and extra >= 1 else 1
            return JSONResponse(
                status_code=429,
                content={"detail": "webhook_admission_limit_exceeded"},
                headers={"Retry-After": str(retry_after)},
            )
        assert event is not None
        if admit_status == "duplicate":
            dup_status = 202 if event["status"] in ("held", "approved", "dispatching") else 200
            return JSONResponse(status_code=dup_status, content={"status": event["status"], "event": event})
        if ci_success:
            await asyncio.to_thread(_reset_ci_state_for_success, ctx, webhook, ci_info)
        if not should_dispatch or event["status"] == "filtered":
            return JSONResponse(status_code=200, content={"status": "filtered", "event": event})
        if event["status"] == "held":
            return JSONResponse(status_code=202, content={"status": "held", "event": event})
        ctx.dispatch_webhook_async(str(event["id"]))
        return JSONResponse(status_code=202, content={"status": event["status"], "event": event})

    return router
