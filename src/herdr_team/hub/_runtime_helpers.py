"""Structured diagnostic logging and lease-heartbeat helpers for HubSupervisor."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Sequence
from typing import Any

from herdr_team.hub._reconciler_questions import bind_chain_dispatch_sink

logger = logging.getLogger("herdr_team.hub_server")


def _log_background_task_error(label: str, item_id: str, exc: Exception) -> None:
    """Log background task errors while swallowing expected closed-DB shutdown races."""
    if isinstance(exc, sqlite3.ProgrammingError) and "closed database" in str(exc).lower():
        return
    ev = f"bg_{label.strip().lower().replace(' ', '_')}_error"
    logger.exception(
        "Background %s %s failed",
        label,
        item_id,
        extra={
            "diag": {
                "event": ev,
                "target": str(item_id),
                "error": type(exc).__name__,
                "detail": f"{label} ({item_id}): {exc}",
            }
        },
    )


def _log_scheduler_error(event: str, target: str, msg: str, exc: Exception) -> None:
    """Log a structured scheduler loop error to hub.log.jsonl."""
    logger.exception(
        msg,
        extra={
            "diag": {
                "event": event,
                "target": target,
                "error": type(exc).__name__,
                "detail": str(exc),
            }
        },
    )


def _emit_reconcile_errors(errors: Sequence[Any]) -> None:
    """Emit deduplicated reconciler step errors with prefix target."""
    for err in dict.fromkeys(str(e).strip() for e in errors if str(e).strip()):
        target = err.split(":", 1)[0].strip() if ":" in err else "reconciler"
        logger.error(
            "Reconcile error: %s",
            err,
            extra={
                "diag": {
                    "event": "reconcile_error",
                    "target": target,
                    "error": "reconcile_error",
                    "detail": err,
                }
            },
        )


async def _renew_claim_loop(
    store: Any,
    aid: str,
    token: str,
    *,
    interval_sec: float,
    lease_sec: float,
) -> None:
    """Periodically renew an active automation claim until cancelled or lost."""
    while True:
        await asyncio.sleep(interval_sec)
        if not await asyncio.to_thread(store.renew_automation_claim, aid, token, lease_sec=lease_sec):
            return


def _invoke_reconcile_with_sink(
    reconcile_fn: Callable[..., dict[str, Any]],
    ctx: Any,
    enriched: dict[str, Any],
    *,
    id_ctx: Any,
    activity_snap: dict[str, dict[str, Any]],
    agent_roles: dict[str, str],
    pending_chains: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Run one reconciler pass capturing any deferred recovery chain dispatches."""
    with bind_chain_dispatch_sink(lambda cid, sctx: pending_chains.append((cid, sctx))):
        return reconcile_fn(
            ctx.store,
            enriched,
            bd_client=ctx.bd_client,
            hc_reader=ctx.hc_reader,
            hc_interrupter=ctx.hc_interrupter,
            hc_runner=ctx.hc_adapter(),
            cmd_runner=ctx.cmd_runner,
            hub_machine=ctx.hub_machine,
            identity_ctx=id_ctx,
            strict_identity=ctx.strict_identity,
            activity_cache=activity_snap,
            agent_roles=agent_roles,
            now_ts=ctx.now_ts,
        )


__all__ = [
    "_emit_reconcile_errors",
    "_invoke_reconcile_with_sink",
    "_log_background_task_error",
    "_log_scheduler_error",
    "_renew_claim_loop",
]
