"""Snapshot, health, activity, and reconcile endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from herdr_team.assignments import build_assignment_rows, build_stalled_queued_attention_items
from herdr_team.hub._reconciler_questions import bind_chain_dispatch_sink
from herdr_team.hub._reconciler_starting import enrich_reconcile_labels
from herdr_team.hub._snapshot_hot import project_hot_snapshot
from herdr_team.hub._store_runs_usage import format_run_usage
from herdr_team.hub._usage_probe import canonical_run_terminal
from herdr_team.hub.context import HUB_API_VERSION, HubContext
from herdr_team.hub.http import (
    _etag_matches,
    format_weak_etag,
    json_response_maybe_gzip,
    resolve_request_snapshot,
)
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.roster_loader import _agent_payload
from herdr_team.identity import IDENTITY_VERSION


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


def _collect_terminal_usage(
    ctx: HubContext,
    runs: list[dict[str, Any]],
) -> tuple[int, dict[str, dict[str, Any]]]:
    usage_version, terminal_usage = ctx.usage_probe.snapshot_with_version()
    for run in runs:
        usage = format_run_usage(run)
        is_active = str(run.get("status") or "") in ("starting", "running")
        addr = (
            canonical_run_terminal(
                run,
                hub_machine=ctx.hub_machine,
                identity_ctx=ctx.identity_context,
            )
            if is_active
            else ""
        )
        if usage is not None:
            run["usage"] = usage
            if addr:
                terminal_usage[addr] = usage
        elif addr:
            terminal_usage.pop(addr, None)
    return usage_version, terminal_usage


def _list_active_run_usage_rows(ctx: HubContext) -> list[dict[str, Any]]:
    """Read only the columns needed for /usage from active runs."""
    with ctx.store.db.lock:
        rows = ctx.store.db.conn.execute(
            """
            SELECT status, machine, terminal,
                   session_new_tokens, session_total_tokens,
                   session_context_tokens, session_context_window,
                   session_compactions
            FROM runs
            WHERE status IN ('starting', 'running')
            ORDER BY started_at ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def _snapshot_etag(ctx: HubContext, request: Request, *, is_hot: bool = False) -> str:
    ctx.ensure_build_stamp_revision(str(getattr(request.app, "version", "") or ""))
    rev = ctx.store.revision
    return f'W/"hot-rev-{int(rev)}"' if is_hot else format_weak_etag(rev)


def _build_snapshot_response(ctx: HubContext, request: Request) -> Response:
    view_vals = request.query_params.getlist("view")
    if not view_vals:
        is_hot = False
    elif len(view_vals) == 1 and view_vals[0] in ("full", "hot"):
        is_hot = view_vals[0] == "hot"
    else:
        return JSONResponse(status_code=400, content={"detail": "invalid_snapshot_view"})
    cache_control = "private, no-cache" if is_hot else "no-cache"
    if_none_match = request.headers.get("if-none-match")
    bd_fresh = (
        ctx.bd_client is None
        or not callable(getattr(ctx.bd_client, "list_issues", None))
        or ctx.has_fresh_bd_snapshot()
    )
    entries: list[Any] | None = None
    file_teams: dict[str, dict[str, Any]] | None = None
    if if_none_match and bd_fresh:
        fast_etag = _snapshot_etag(ctx, request, is_hot=is_hot)
        if _etag_matches(if_none_match, fast_etag):
            if ctx.has_watched_roster_dirs():
                with ctx.snapshot_lock:
                    entries, file_teams = ctx.read_roster_and_sync_revision()
                fast_etag = _snapshot_etag(ctx, request, is_hot=is_hot)
            if _etag_matches(if_none_match, fast_etag):
                return Response(
                    status_code=304,
                    headers={
                        "ETag": fast_etag,
                        "Cache-Control": cache_control,
                        "Vary": "Accept-Encoding",
                    },
                )

    beads, ready_ids, bd_ok, fetch_gen = ctx.fetch_bd_snapshot_raw()
    # Hold snapshot_lock -> activity_lock -> db.lock across roster and DB snapshot read.
    with ctx.snapshot_lock:
        entries, file_teams = ctx.read_roster_and_sync_revision()
        with ctx.activity_lock:
            beads, ready_ids = ctx.resolve_bd_snapshot_locked(
                beads,
                ready_ids,
                bd_ok=bd_ok,
                fetch_gen=fetch_gen,
            )
            etag = _snapshot_etag(ctx, request, is_hot=is_hot)
            if _etag_matches(if_none_match, etag):
                return Response(
                    status_code=304,
                    headers={
                        "ETag": etag,
                        "Cache-Control": cache_control,
                        "Vary": "Accept-Encoding",
                    },
                )
            activity_items = {k: dict(v) for k, v in ctx.activity_cache.items()}
            activity_version = int(ctx.activity_meta.get("version") or 0)
            terminals_list = ctx.cached_terminals_locked()
        usage_write_seq = ctx.store.db.usage_write_seq
        snap = ctx.store.snapshot_state()
        queued_msgs = ctx.store.list_queued_messages(limit=500)
        updates_data = ctx.updates_payload()
    rev = snap["revision"]
    etag = f'W/"hot-rev-{int(rev)}"' if is_hot else format_weak_etag(rev)
    teams = ctx.merged_teams_list(db_teams=snap["teams"], file_teams=file_teams)
    runbooks = ctx.merged_runbooks_list(db_runbooks=snap.get("runbooks"))
    agents = [_agent_payload(p, raw, path) for p, raw, path in entries]
    runs = ctx.enrich_runs_effective_permissions(
        snap["runs"],
        terminals=terminals_list,
        entries=entries,
    )
    usage_version, terminal_usage = _collect_terminal_usage(ctx, runs)
    assignments = build_assignment_rows(
        beads=beads,
        ready_ids=ready_ids,
        runs=runs,
        terminals=terminals_list,
        leases=snap["leases"],
        identity_ctx=ctx.identity_context,
    )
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
        "terminal_usage": terminal_usage,
        "updates": updates_data,
    }
    cache_key = (rev, activity_version, usage_version, usage_write_seq)
    resp_headers = {"ETag": etag, "Cache-Control": cache_control}
    if is_hot:
        hot_payload = project_hot_snapshot(payload, beads=beads)
        return json_response_maybe_gzip(
            request,
            hot_payload,
            headers=resp_headers,
            gz_cache=ctx._hot_snapshot_gz_cache,
            gz_cache_lock=ctx._hot_snapshot_gz_lock,
            cache_key=cache_key,
        )
    return ctx.json_snapshot_response(request, payload, headers=resp_headers, cache_key=cache_key)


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

    @router.get("/usage")
    def get_usage_endpoint(request: Request) -> Response:
        active_runs = _list_active_run_usage_rows(ctx)
        version, items = _collect_terminal_usage(ctx, active_runs)
        items_hash = hashlib.blake2b(
            json.dumps(items, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            digest_size=8,
        ).hexdigest()
        etag = f'"usage-{version}-{items_hash}"'
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(
                status_code=304,
                headers={"ETag": etag, "Cache-Control": "no-cache"},
            )
        return JSONResponse(
            status_code=200,
            content={
                "version": version,
                "items": items,
                "hub_machine": ctx.hub_machine,
            },
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )

    @router.post("/reconcile")
    async def reconcile_endpoint(request: Request) -> JSONResponse:
        snapshot, id_ctx, has_body, err = await resolve_request_snapshot(ctx, request)
        if err is not None:
            return err
        assert snapshot is not None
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
