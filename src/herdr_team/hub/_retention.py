"""Retention pruning for aged terminal hub history without bumping global revision."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from herdr_team.core.time import normalize_utc, utc_iso

if TYPE_CHECKING:
    from herdr_team.hub.context import HubContext
    from herdr_team.hub.store_core import HubStore

logger = logging.getLogger("herdr_team.hub_server")

# (table, pk_col, ts_expr, terminal_where, order_expr, uses_now_iso)
_PRUNE_SPECS: tuple[tuple[str, str, str, str, str, bool], ...] = (
    (
        "run_events",
        "id",
        "ts",
        "(run_id = '' OR run_id NOT IN (SELECT id FROM runs WHERE status IN ('starting', 'running', 'launch_stalled')))",
        "ts DESC, id DESC",
        False,
    ),
    (
        "messages",
        "id",
        "COALESCE(delivered_at, created_at)",
        "status IN ('delivered', 'failed', 'cancelled', 'expired')",
        "COALESCE(delivered_at, created_at) DESC, rowid DESC",
        False,
    ),
    (
        "webhook_events",
        "id",
        "COALESCE(decided_at, received_at)",
        (
            "status IN ('dispatched', 'rejected', 'failed', 'filtered') "
            "AND NOT EXISTS ("
            "SELECT 1 FROM webhook_replay_keys rk "
            "WHERE rk.event_id = webhook_events.id AND rk.expires_at > ?"
            ")"
        ),
        "COALESCE(decided_at, received_at) DESC, rowid DESC",
        True,
    ),
    (
        "automation_runs",
        "id",
        "COALESCE(ended_at, started_at)",
        "status NOT IN ('queued', 'running', 'pending', 'triggered')",
        "COALESCE(ended_at, started_at) DESC, rowid DESC",
        False,
    ),
    (
        "chain_runs",
        "id",
        "COALESCE(ended_at, updated_at, started_at)",
        "status NOT IN ('running', 'pending', 'escalated', 'halted')",
        "COALESCE(ended_at, updated_at, started_at) DESC, rowid DESC",
        False,
    ),
    (
        "copilot_proposals",
        "id",
        "COALESCE(decided_at, updated_at, created_at)",
        "status != 'pending'",
        "COALESCE(decided_at, updated_at, created_at) DESC, rowid DESC",
        False,
    ),
    (
        "bead_leases",
        "bead_id",
        "COALESCE(released_at, updated_at, acquired_at)",
        "status != 'active'",
        "COALESCE(released_at, updated_at, acquired_at) DESC, rowid DESC",
        False,
    ),
    (
        "merge_queue",
        "id",
        "COALESCE(completed_at, updated_at, created_at)",
        "status NOT IN ('queued', 'processing')",
        "COALESCE(completed_at, updated_at, created_at) DESC, rowid DESC",
        False,
    ),
)


def prune_terminal_history(
    store: HubStore,
    *,
    now: datetime | None = None,
    max_age_days: int = 30,
    keep_recent_per_table: int = 500,
) -> dict[str, int]:
    """Delete aged terminal rows beyond the recent keep cap without bumping store.revision."""
    eff_days = max(0, int(max_age_days))
    eff_keep = max(0, int(keep_recent_per_table))
    ref_now = normalize_utc(now)
    now_iso = utc_iso(ref_now)
    cutoff_iso = utc_iso(ref_now - timedelta(days=eff_days))

    deleted: dict[str, int] = {}
    for table, pk_col, ts_expr, terminal_where, order_expr, uses_now_iso in _PRUNE_SPECS:
        where_params = (now_iso,) if uses_now_iso else ()
        sql = (
            f"DELETE FROM {table} "  # nosec B608  # hardcoded table/column specs
            f"WHERE ({terminal_where}) AND ({ts_expr}) < ? "
            f"AND {pk_col} NOT IN ("
            f"SELECT {pk_col} FROM {table} WHERE ({terminal_where}) "
            f"ORDER BY {order_expr} LIMIT ?"
            f")"
        )
        params = (*where_params, cutoff_iso, *where_params, eff_keep)
        with store.db.tx(bump_revision=False) as conn:
            cur = conn.execute(sql, params)
            deleted[table] = max(0, int(cur.rowcount or 0))
    return deleted


async def run_retention_loop(
    ctx: HubContext,
    *,
    interval_sec: float = 21600.0,
    initial_delay_sec: float = 60.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Periodically prune aged terminal hub history in the background."""
    delay = max(0.0, float(initial_delay_sec))
    period = max(60.0, float(interval_sec))
    while not ctx.is_shutting_down():
        if stop_event is not None and stop_event.is_set():
            break
        if delay > 0.0:
            try:
                if stop_event is not None:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                    break
                await asyncio.sleep(delay)
            except TimeoutError:
                pass
        if ctx.is_shutting_down() or (stop_event is not None and stop_event.is_set()):
            break
        try:
            deleted = await asyncio.to_thread(prune_terminal_history, ctx.store)
            total = sum(deleted.values())
            if total > 0:
                logger.info("Retention pruned %d terminal row(s): %s", total, deleted)
        except Exception as exc:
            logger.warning("Retention pruning failed: %s", exc)
        delay = period


__all__ = ["prune_terminal_history", "run_retention_loop"]
