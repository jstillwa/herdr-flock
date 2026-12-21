"""Snapshot, health, activity, and reconcile endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from herdr_team.assignments import build_assignment_rows, build_stalled_queued_attention_items
from herdr_team.hub._reconciler_questions import bind_chain_dispatch_sink
from herdr_team.hub._reconciler_starting import enrich_reconcile_labels
from herdr_team.hub.context import HUB_API_VERSION, HubContext
from herdr_team.hub.http import (
    _etag_matches,
    _parse_json_object,
    format_weak_etag,
    json_response_maybe_gzip,
)
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.roster_loader import _agent_payload
from herdr_team.identity import IDENTITY_VERSION, validate_snapshot_envelope


def _execute_reconcile(
    ctx: HubContext,
    eff_snapshot: dict[str, Any],
    *,
    has_body: bool,
    id_ctx: Any,
    pending_chains: list[tuple[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    if not has_body:
        eff_snapshot = enrich_reconcile_labels(
            ctx.store,
            eff_snapshot,
            ctx.hc_runner,
            identity_ctx=id_ctx,
        )
    ctx.refresh_activity_cache(eff_snapshot)
    if ctx.record_terminal_snapshot(eff_snapshot, identity_ctx=id_ctx):
        ctx.store.bump_revision()
    sink = (lambda cid, sctx: pending_chains.append((cid, sctx))) if pending_chains is not None else None
    with bind_chain_dispatch_sink(sink):
        return reconcile_once(
            ctx.store,
            eff_snapshot,
            bd_client=ctx.bd_client,
            hc_reader=ctx.hc_reader,
            hc_interrupter=ctx.hc_interrupter,
            hc_runner=ctx.hc_adapter(),
            cmd_runner=ctx.cmd_runner,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            strict_identity=ctx.strict_identity,
            activity_cache=ctx.activity_snapshot(),
            agent_roles=ctx.agent_roles_map(),
            post_merge_interval_sec=0.0,
            now_ts=ctx.now_ts,
        )


def _snapshot_etag(ctx: HubContext, request: Request) -> str:
    ctx.ensure_build_stamp_revision(str(getattr(request.app, "version", "") or ""))
    return format_weak_etag(ctx.store.revision)


def _build_snapshot_response(ctx: HubContext, request: Request) -> Response:
    if_none_match = request.headers.get("if-none-match")
    bd_fresh = (
        ctx.bd_client is None
        or not callable(getattr(ctx.bd_client, "list_issues", None))
        or ctx.has_fresh_bd_snapshot()
    )
    entries: list[Any] | None = None
    file_teams: dict[str, dict[str, Any]] | None = None
    if if_none_match and bd_fresh:
        fast_etag = _snapshot_etag(ctx, request)
        if _etag_matches(if_none_match, fast_etag):
            if ctx.has_watched_roster_dirs():
                with ctx.snapshot_lock:
                    entries, file_teams = ctx.read_roster_and_sync_revision()
                fast_etag = _snapshot_etag(ctx, request)
            if _etag_matches(if_none_match, fast_etag):
                return Response(
                    status_code=304,
                    headers={
                        "ETag": fast_etag,
                        "Cache-Control": "no-cache",
                        "Vary": "Accept-Encoding",
                    },
                )

    beads, ready_ids, bd_ok, fetch_gen = ctx.fetch_bd_snapshot_raw()
    # Hold snapshot_lock -> activity_lock -> db.lock across roster and DB snapshot read.
    with ctx.snapshot_lock:
        entries, file_teams = ctx.read_roster_and_sync_revision()
        with ctx.activity_lock:
            if bd_ok:
                ctx.sync_bd_snapshot_and_revision(beads, ready_ids, fetch_gen=fetch_gen)
            elif not ctx._has_bd_snapshot:
                ctx._bd_sync_meta["served_without_bd"] = True
            etag = _snapshot_etag(ctx, request)
            if _etag_matches(if_none_match, etag):
                return Response(
                    status_code=304,
                    headers={
                        "ETag": etag,
                        "Cache-Control": "no-cache",
                        "Vary": "Accept-Encoding",
                    },
                )
            activity_items = {k: dict(v) for k, v in ctx.activity_cache.items()}
            activity_version = int(ctx.activity_meta.get("version") or 0)
            terminals_list = ctx.cached_terminals_locked()
            if bd_ok and fetch_gen < int(ctx._bd_sync_meta.get("committed_gen", 0)):
                cached_beads, cached_ready = ctx._last_bd_snapshot
                beads = [dict(b) for b in cached_beads]
                ready_ids = set(cached_ready)
        snap = ctx.store.snapshot_state()
    rev = snap["revision"]
    etag = format_weak_etag(rev)
    teams = ctx.merged_teams_list(db_teams=snap["teams"], file_teams=file_teams)
    runbooks = ctx.merged_runbooks_list(db_runbooks=snap.get("runbooks"))
    agents = [_agent_payload(p, raw, path) for p, raw, path in entries]
    runs = ctx.enrich_runs_effective_permissions(
        snap["runs"],
        terminals=terminals_list,
        entries=entries,
    )
    assignments = build_assignment_rows(
        beads=beads,
        ready_ids=ready_ids,
        runs=runs,
        terminals=terminals_list,
        leases=snap["leases"],
        identity_ctx=ctx.identity_context,
    )
    queued_msgs = ctx.store.list_queued_messages(limit=500)
    attention_items = build_stalled_queued_attention_items(
        runs=runs,
        queued_messages=queued_msgs,
        hub_machine=ctx.hub_machine,
        identity_ctx=ctx.identity_context,
    )
    payload = {
        "revision": rev,
        "api_version": HUB_API_VERSION,
        "features": ctx.features(),
        "identity_version": IDENTITY_VERSION,
        "hub_machine": ctx.hub_machine,
        "hub_display_name": ctx.hub_display_name,
        "hub_version": str(getattr(request.app, "version", "") or ""),
        "hub_git_sha": ctx.hub_git_sha,
        "capabilities": ctx.capabilities(),
        "runs": runs,
        "leases": snap["leases"],
        "assignments": assignments,
        "attention_items": attention_items,
        "messages": snap["messages"],
        "questions": snap["questions"],
        "automations": snap["automations"],
        "automation_runs": snap["automation_runs"],
        "context_rules": snap["context_rules"],
        "webhooks": snap["webhooks"],
        "webhook_events": snap["webhook_events"],
        "chains": snap.get("chains", []),
        "chain_runs": snap.get("chain_runs", []),
        "copilot_proposals": snap.get("copilot_proposals", []),
        "notes": snap["notes"],
        "teams": teams,
        "runbooks": runbooks,
        "runbook_runs": snap.get("runbook_runs", []),
        "agents": agents,
        "agent_state": snap["agent_state"],
        "handoffs": snap.get("handoffs", []),
        "merge_queue": snap.get("merge_queue", []),
        "run_events": snap.get("run_events", []),
        "settings": ctx.settings_payload(snapshot=snap),
        "activity": activity_items,
        "updates": ctx.updates_payload(),
    }
    return json_response_maybe_gzip(
        request,
        payload,
        headers={"ETag": etag, "Cache-Control": "no-cache"},
        gz_cache=ctx._snapshot_gz_cache,
        gz_cache_lock=ctx._snapshot_gz_lock,
        cache_key=(rev, activity_version),
    )


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/healthz")
    async def healthz(request: Request) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": str(getattr(request.app, "version", "") or ""),
            "git_sha": ctx.hub_git_sha,
            "api_version": HUB_API_VERSION,
            "features": ctx.features(),
            "identity_version": IDENTITY_VERSION,
            "hub_machine": ctx.hub_machine,
            "hub_display_name": ctx.hub_display_name,
            "capabilities": ctx.capabilities(),
        }

    @router.get("/snapshot")
    def get_snapshot_endpoint(request: Request) -> Response:
        return _build_snapshot_response(ctx, request)

    @router.get("/activity")
    def get_activity_endpoint(request: Request) -> Response:
        with ctx.activity_lock:
            version = int(ctx.activity_meta.get("version") or 0)
            etag = f'"act-{version}"'
            if _etag_matches(request.headers.get("if-none-match"), etag):
                return Response(
                    status_code=304,
                    headers={"ETag": etag, "Cache-Control": "no-cache"},
                )
            items_copy = {k: dict(v) for k, v in ctx.activity_cache.items()}
            updated_at = ctx.activity_meta.get("updated_at")
        return JSONResponse(
            status_code=200,
            content={
                "version": version,
                "items": items_copy,
                "identity_version": IDENTITY_VERSION,
                "hub_machine": ctx.hub_machine,
                "hub_display_name": ctx.hub_display_name,
                "updated_at": updated_at,
            },
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )

    @router.post("/reconcile")
    async def reconcile_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        has_body = bool(raw and raw.strip())
        if has_body:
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
        if not isinstance(snapshot.get("terminals"), list):
            return JSONResponse(status_code=400, content={"detail": "terminals_must_be_list"})

        pending_chains: list[tuple[str, dict[str, Any]]] = []
        result = await asyncio.to_thread(
            _execute_reconcile,
            ctx,
            snapshot,
            has_body=has_body,
            id_ctx=id_ctx,
            pending_chains=pending_chains,
        )
        for d_cr_id, d_step_ctx in pending_chains:
            ctx.dispatch_chain_async(d_cr_id, d_step_ctx)
        return JSONResponse(status_code=200, content=result)

    return router
