"""Server-Sent Events (SSE) revision push endpoint."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.hub.context import HubContext


def _parse_optional_rev(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/events")
    async def stream_events(
        request: Request,
        since: int | None = None,
        max_events: int | None = None,
        max_duration_sec: float | None = None,
    ) -> StreamingResponse:
        last_seen = since if since is not None else _parse_optional_rev(request.headers.get("last-event-id"))
        if max_events is not None and max_events < 1:
            raise _BadRequest("max_events must be >= 1")
        if max_duration_sec is not None and max_duration_sec <= 0:
            raise _BadRequest("max_duration_sec must be > 0")
        eff_max_events = min(10000, max_events) if max_events is not None else None
        eff_max_duration = min(3600.0, float(max_duration_sec)) if max_duration_sec is not None else None
        heartbeat = max(0.05, float(ctx.sse_heartbeat_sec))
        check_slice = min(heartbeat, 0.5)

        async def _event_stream() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            wake = asyncio.Event()
            listener = (loop, wake)
            ctx.store.register_revision_listener(listener)
            last_sent: int | None = last_seen
            sent_count = 0
            start_t = loop.time()
            last_emit_t = start_t
            deadline = (start_t + eff_max_duration) if eff_max_duration is not None else None
            try:
                while not ctx.is_shutting_down():
                    if await request.is_disconnected():
                        break
                    now_t = loop.time()
                    if deadline is not None and now_t >= deadline:
                        break
                    current_rev = ctx.store.revision
                    if last_sent is None or current_rev != last_sent:
                        last_sent = current_rev
                        sent_count += 1
                        last_emit_t = now_t
                        yield f"id: {current_rev}\ndata: {json.dumps({'revision': current_rev})}\n\n"
                        if eff_max_events is not None and sent_count >= eff_max_events:
                            break
                    wake.clear()
                    if ctx.is_shutting_down() or await request.is_disconnected():
                        break
                    if ctx.store.revision != last_sent:
                        continue
                    now_t = loop.time()
                    if deadline is not None and now_t >= deadline:
                        break
                    wait_timeout = check_slice
                    if deadline is not None:
                        wait_timeout = min(wait_timeout, max(0.005, deadline - now_t))
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=wait_timeout)
                    except TimeoutError:
                        if ctx.is_shutting_down() or await request.is_disconnected():
                            break
                        now_after = loop.time()
                        if deadline is not None and now_after >= deadline:
                            break
                        if now_after - last_emit_t >= heartbeat:
                            last_emit_t = now_after
                            yield ": keepalive\n\n"
            finally:
                ctx.store.unregister_revision_listener(listener)

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/run-events")
    def list_run_events_endpoint(
        bead_id: str | None = None,
        run_id: str | None = None,
        kind: str | None = None,
        since_id: int | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        if since_id is not None and since_id < 0:
            raise _BadRequest("since_id must be >= 0")
        return {
            "items": ctx.store.list_run_events(
                run_id=run_id,
                bead_id=bead_id,
                kind=kind,
                since_id=since_id,
                limit=_clamp_limit(limit),
            )
        }

    return router
