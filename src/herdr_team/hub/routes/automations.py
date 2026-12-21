"""Automations, automation runs, and context rules endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.dispatch import validate_dispatch_target
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.hub.scheduler import run_automation_now
from herdr_team.hub.store_wave import (
    _AUTOMATION_KINDS,
    validate_wave_max_concurrent_runs,
    validate_wave_merge_into,
)
from herdr_team.identity import validate_durable_machine

_WAVE_CACHE_INVALIDATION_FIELDS: frozenset[str] = frozenset({"auto_merge", "merge_into", "epic_id", "repo", "enabled"})


def _register_context_rule_routes(router: APIRouter, ctx: HubContext) -> None:
    @router.get("/context-rules")
    def list_context_rules_endpoint(
        enabled: str | None = None,
        project: str | None = None,
        folder: str | None = None,
        agent: str | None = None,
        match: str | None = None,
    ) -> dict[str, Any]:
        eff_enabled: bool | None = None
        if enabled is not None and enabled.strip() != "":
            low = enabled.strip().lower()
            if low in ("1", "true", "yes"):
                eff_enabled = True
            elif low in ("0", "false", "no"):
                eff_enabled = False
            else:
                raise _BadRequest(f"invalid_enabled_filter: {enabled}")
        eff_match = bool(match is not None and match.strip().lower() in ("1", "true", "yes"))
        return {
            "items": ctx.store.list_context_rules(
                enabled=eff_enabled,
                project=project,
                folder=folder,
                agent=agent,
                match=eff_match,
            )
        }

    @router.post("/context-rules")
    async def create_context_rule_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        name = body.get("name")
        rule_body = body.get("body")
        if not isinstance(name, str) or not isinstance(rule_body, str):
            raise _BadRequest("name and body must be strings")
        scope_type = body.get("scope_type", "global")
        scope_value = body.get("scope_value", "")
        if not isinstance(scope_type, str) or (scope_value is not None and not isinstance(scope_value, str)):
            raise _BadRequest("scope_type and scope_value must be strings")
        priority = _parse_int(body.get("priority"), "priority", default=100)
        enabled = _parse_bool(body.get("enabled"), "enabled", default=True)
        created = await asyncio.to_thread(
            ctx.store.create_context_rule,
            name=name,
            body=rule_body,
            scope_type=scope_type,
            scope_value=scope_value or "",
            priority=priority,
            enabled=enabled,
        )
        return JSONResponse(status_code=201, content=created)

    @router.patch("/context-rules/{rule_id}")
    async def patch_context_rule_endpoint(rule_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        updated = await asyncio.to_thread(ctx.store.update_context_rule, rule_id, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "context_rule_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.delete("/context-rules/{rule_id}")
    def delete_context_rule_endpoint(rule_id: str) -> JSONResponse:
        if not ctx.store.delete_context_rule(rule_id):
            return JSONResponse(status_code=404, content={"detail": "context_rule_not_found"})
        return JSONResponse(status_code=200, content={"deleted": True, "id": rule_id})


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/automations")
    def list_automations() -> dict[str, Any]:
        return {"items": ctx.store.list_automations()}

    @router.post("/automations")
    async def create_automation(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        name = str(body.get("name") or "").strip()
        raw_kind = body.get("kind")
        if raw_kind is not None and not isinstance(raw_kind, str):
            raise _BadRequest("kind_must_be_string")
        kind = str(raw_kind or "schedule").strip().lower()
        if kind not in _AUTOMATION_KINDS:
            raise _BadRequest(f"invalid_automation_kind: {kind}")
        raw_epic = body.get("epic_id")
        if raw_epic is not None and not isinstance(raw_epic, str):
            raise _BadRequest("epic_id_must_be_string")
        epic_id = str(raw_epic or "").strip()
        raw_merge_into = body.get("merge_into")
        merge_into = ""
        prompt = str(body.get("prompt") or "").strip()
        if not name:
            return JSONResponse(status_code=400, content={"detail": "name is required"})
        if kind == "wave":
            if not epic_id or any(ch.isspace() for ch in epic_id):
                return JSONResponse(
                    status_code=400,
                    content={"detail": "epic_id is required for wave automations"},
                )
            merge_into = validate_wave_merge_into(raw_merge_into)
        elif not prompt:
            return JSONResponse(status_code=400, content={"detail": "name and prompt are required"})

        raw_mode = body.get("target_mode")
        if raw_mode is not None and not isinstance(raw_mode, str):
            raise _BadRequest("target_mode_must_be_string")
        try:
            target_mode, agent, team_slug, project = validate_dispatch_target(
                raw_mode,
                str(body.get("agent") or ""),
                str(body.get("team_slug") or ""),
                str(body.get("project") or ""),
                default_mode="temp",
                allow_default=(raw_mode is None),
                allow_empty_agent=(kind == "wave"),
                allow_shepherd_digest=True,
            )
        except _BadRequest as exc:
            if exc.detail == "agent is required":
                return JSONResponse(
                    status_code=400,
                    content={"detail": "name, agent, and prompt are required"},
                )
            raise

        interval_sec = _parse_int(body.get("interval_sec"), "interval_sec", default=3600, minimum=1)
        enabled = _parse_bool(body.get("enabled"), "enabled", default=True)
        bypass_permissions = _parse_bool(body.get("bypass_permissions"), "bypass_permissions", default=False)
        raw_auto_merge = body.get("auto_merge")
        auto_merge = None if raw_auto_merge is None else _parse_bool(raw_auto_merge, "auto_merge")
        max_concurrent_runs = validate_wave_max_concurrent_runs(body.get("max_concurrent_runs"))
        raw_next = body.get("next_run_at")
        if raw_next is not None and not isinstance(raw_next, str):
            raise _BadRequest("next_run_at_must_be_string")
        raw_machine = body.get("machine")
        if raw_machine is not None and not isinstance(raw_machine, str):
            raise _BadRequest("machine_must_be_string")
        machine = str(raw_machine or "").strip()
        if ctx.strict_identity:
            machine = validate_durable_machine(machine, field_name="automations.machine")
        created = await asyncio.to_thread(
            ctx.store.create_automation,
            name=name,
            agent=agent,
            prompt=prompt,
            machine=machine,
            repo=str(body.get("repo") or ""),
            interval_sec=interval_sec,
            enabled=enabled,
            next_run_at=raw_next,
            schedule_kind=str(body.get("schedule_kind") or "interval"),
            schedule_spec=str(body.get("schedule_spec") or ""),
            timezone=str(body.get("timezone") or "UTC"),
            target_mode=target_mode,
            team_slug=team_slug,
            project=project,
            bypass_permissions=bypass_permissions,
            allow_unscoped=_parse_bool(body.get("allow_unscoped"), "allow_unscoped", default=False),
            no_worktree=_parse_bool(body.get("no_worktree"), "no_worktree", default=False),
            kind=kind,
            epic_id=epic_id,
            merge_into=merge_into,
            auto_merge=auto_merge,
            max_concurrent_runs=max_concurrent_runs,
        )
        if created.get("kind") == "wave" and created.get("enabled"):
            ctx.notify_wave_event()
        return JSONResponse(status_code=201, content=created)

    @router.patch("/automations/{aid}")
    async def patch_automation(aid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        if ctx.strict_identity and "machine" in body and body["machine"] is not None:
            validate_durable_machine(body["machine"], field_name="automations.machine")
        updated = await asyncio.to_thread(ctx.store.update_automation, aid, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "automation_not_found"})
        if updated.get("kind") != "wave" or (body.keys() & _WAVE_CACHE_INVALIDATION_FIELDS):
            ctx.wave_seen_state.pop(aid, None)
        if updated.get("kind") == "wave" and updated.get("enabled"):
            ctx.notify_wave_event()
        return JSONResponse(status_code=200, content=updated)

    @router.delete("/automations/{aid}")
    def delete_automation(aid: str) -> JSONResponse:
        if not ctx.store.delete_automation(aid):
            return JSONResponse(status_code=404, content={"detail": "automation_not_found"})
        ctx.wave_seen_state.pop(aid, None)
        return JSONResponse(status_code=200, content={"deleted": True, "id": aid})

    @router.post("/automations/{aid}/run")
    def run_automation(aid: str) -> JSONResponse:
        auto = ctx.store.get_automation(aid)
        if auto is None:
            return JSONResponse(status_code=404, content={"detail": "automation_not_found"})
        if auto.get("identity_state") == "unresolved":
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "identity_unresolved",
                    "error": "identity_unresolved",
                    "automation_id": aid,
                    "repair_reasons": auto.get("repair_reasons", []),
                },
            )
        id_ctx = ctx.refresh_identity_bindings() if ctx.strict_identity else ctx.identity_context
        try:
            ar = run_automation_now(
                ctx.store,
                auto,
                automation_runner=ctx.automation_runner,
                bd_client=ctx.bd_client,
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
                hc_sender=ctx.hc_sender,
                team_cli_runner=ctx.team_cli_runner,
                hub_machine=ctx.hub_machine,
                identity_ctx=id_ctx,
                trigger_source="manual",
                merge_runner=ctx.merge_runner,
                wave_seen_state=ctx.wave_seen_state,
            )
        except LookupError:
            return JSONResponse(status_code=404, content={"detail": "automation_not_found"})
        return JSONResponse(status_code=200, content=ar)

    @router.get("/automation-runs")
    def list_automation_runs(automation_id: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {
            "items": ctx.store.list_automation_runs(
                automation_id=automation_id,
                limit=_clamp_limit(limit),
            )
        }

    _register_context_rule_routes(router, ctx)
    return router
