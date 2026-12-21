"""BD snapshot fetching, brief-mode fallback, and atomic digest/revision synchronization."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from herdr_team.beads import list_issues_snapshot_compat, list_ready_snapshot_compat

logger = logging.getLogger("herdr_team.hub_server")

_LEGACY_REPROBE_SEC = 300.0


def compute_bd_digest(beads: list[dict[str, Any]], ready_ids: set[str]) -> str:
    """Compute a deterministic digest of BD assignment inputs."""
    bead_sig = [
        [
            str(b.get("id") or ""),
            str(b.get("status") or ""),
            str(b.get("assignee") or ""),
            sorted(str(x) for x in (b.get("labels") or ())),
            str(b.get("parent_id") or b.get("parent") or ""),
        ]
        for b in sorted(beads, key=lambda x: str(x.get("id") or ""))
    ]
    return json.dumps([bead_sig, sorted(ready_ids)], separators=(",", ":"))


def fetch_bd_snapshot_raw(
    ctx: Any,
    *,
    force: bool = False,
) -> tuple[list[dict[str, Any]], set[str], bool, int]:
    """Fetch (beads, ready_ids, ok, fetch_gen) outside locks without publishing freshness early."""
    bd = ctx.bd_client
    if bd is None or not callable(getattr(bd, "list_issues", None)):
        return [], set(), False, 0
    if not force and ctx.has_fresh_bd_snapshot():
        with ctx.activity_lock:
            cached_beads, cached_ready = ctx._last_bd_snapshot
            return [dict(b) for b in cached_beads], set(cached_ready), False, 0

    now_m = time.monotonic()
    with ctx.activity_lock:
        meta = ctx._bd_sync_meta
        meta["fetch_gen"] = int(meta.get("fetch_gen", 0)) + 1
        fetch_gen = int(meta["fetch_gen"])
        use_legacy_issues = now_m < float(meta.get("issues_legacy_until", 0.0))
        use_legacy_ready = now_m < float(meta.get("ready_legacy_until", 0.0))

    try:
        issues, issues_legacy = list_issues_snapshot_compat(bd, use_legacy=use_legacy_issues)
        beads = [dict(b) for b in issues if isinstance(b, Mapping)]
        ready_ids: set[str] = set()
        ready_legacy = use_legacy_ready
        if callable(getattr(bd, "list_ready", None)):
            ready_items, ready_legacy = list_ready_snapshot_compat(bd, use_legacy=use_legacy_ready)
            ready_ids = {
                str(r.get("id") or "").strip()
                for r in ready_items
                if isinstance(r, Mapping) and str(r.get("id") or "").strip()
            }
        with ctx.activity_lock:
            if issues_legacy and not use_legacy_issues:
                ctx._bd_sync_meta["issues_legacy_until"] = time.monotonic() + _LEGACY_REPROBE_SEC
            if ready_legacy and not use_legacy_ready:
                ctx._bd_sync_meta["ready_legacy_until"] = time.monotonic() + _LEGACY_REPROBE_SEC
        return beads, ready_ids, True, fetch_gen
    except Exception as exc:
        logger.warning(
            "Snapshot bd_client fetch failed: %s",
            exc,
            extra={
                "diag": {
                    "event": "bd_snapshot_error",
                    "target": "bd-serve",
                    "error": type(exc).__name__,
                    "detail": str(exc),
                }
            },
        )
        with ctx.activity_lock:
            cached_beads, cached_ready = ctx._last_bd_snapshot
            return [dict(b) for b in cached_beads], set(cached_ready), False, 0


def sync_bd_snapshot_and_revision(
    ctx: Any,
    beads: list[dict[str, Any]],
    ready_ids: set[str],
    *,
    fetch_gen: int | None = None,
) -> bool:
    """Atomically publish cached bd snapshot and bump store revision when inputs change (caller holds activity_lock)."""
    if fetch_gen is not None and fetch_gen < int(ctx._bd_sync_meta.get("committed_gen", 0)):
        return False
    digest = compute_bd_digest(beads, ready_ids)
    ctx._last_bd_snapshot = ([dict(b) for b in beads], set(ready_ids))
    ctx._last_bd_snapshot_at = time.monotonic()
    ctx._has_bd_snapshot = True
    if fetch_gen is not None:
        ctx._bd_sync_meta["committed_gen"] = fetch_gen
    prev = ctx._last_bd_digest
    ctx._last_bd_digest = digest
    served_without_bd = bool(ctx._bd_sync_meta.pop("served_without_bd", False))
    if (prev is not None and digest != prev) or (
        prev is None and (bool(beads) or bool(ready_ids) or served_without_bd)
    ):
        ctx.store.bump_revision()
        ctx.notify_wave_event()
        return True
    return False


def resolve_bd_snapshot_locked(
    ctx: Any,
    beads: list[dict[str, Any]],
    ready_ids: set[str],
    *,
    bd_ok: bool,
    fetch_gen: int,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Commit or fall back BD snapshot state under activity_lock and return effective data."""
    if bd_ok:
        ctx.sync_bd_snapshot_and_revision(beads, ready_ids, fetch_gen=fetch_gen)
        if fetch_gen < int(ctx._bd_sync_meta.get("committed_gen", 0)):
            cached_beads, cached_ready = ctx._last_bd_snapshot
            return [dict(b) for b in cached_beads], set(cached_ready)
    elif not ctx._has_bd_snapshot:
        ctx._bd_sync_meta["served_without_bd"] = True
    return beads, ready_ids


def build_terminal_index_from_cache(ctx: Any) -> Any:
    """Build a TerminalIndex from cached terminal snapshots, or None when unavailable."""
    from herdr_team.terminals import TerminalIndex

    if not ctx.has_terminal_snapshot:
        return None
    with ctx.activity_lock:
        cached_terms = ctx.cached_terminals_locked()
        covered = list(ctx._terminals_by_machine.keys())
    id_ctx = ctx.identity_context
    if id_ctx is not None:
        machines = [{"id": m, "machine": m, "state": "connected"} for m in covered if m != ctx.hub_machine]
        snap: dict[str, Any] = {
            "observer_machine": ctx.hub_machine,
            "local_machine": ctx.hub_machine,
            "machines": machines,
            "terminals": cached_terms,
        }
    else:
        machines = [{"name": m, "state": "connected"} for m in covered if m not in (ctx.hub_machine, "local")]
        snap = {"local_machine": ctx.hub_machine, "machines": machines, "terminals": cached_terms}
    return TerminalIndex.from_snapshot(snap, hub_machine=ctx.hub_machine, identity_ctx=id_ctx)
