"""Run session token usage persistence and protocol-refresh watermark helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from herdr_team.core.time import _utc_iso

if TYPE_CHECKING:
    from herdr_team.hub.store_runs import RunsRepo

_ACTIVE_RUN_STATUSES = frozenset({"starting", "running"})
_MAX_INT64_SAFE = (1 << 62) - 1
_MAX_REFRESH_BYTES = 1_000_000
_MAX_REFRESH_REASON_LEN = 256
_MAX_LAST_REINJECT_AT_LEN = 64


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(_MAX_INT64_SAFE, parsed))


def _int_default(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(-_MAX_INT64_SAFE, min(_MAX_INT64_SAFE, parsed))


def _require_int_in_range(
    value: Any,
    field: str,
    *,
    minimum: int,
    maximum: int = _MAX_INT64_SAFE,
    default: int = 0,
) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field}_must_be_int")
    if value < minimum or value > maximum:
        raise ValueError(f"{field}_out_of_range")
    return value


def _require_pending_flag(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValueError("protocol_refresh_pending_must_be_bool_or_01")


def _validate_prior_run(prior_run: Any) -> tuple[Any, ...]:
    if not isinstance(prior_run, Mapping):
        raise ValueError("prior_run_must_be_object")
    raw_reason = prior_run.get("protocol_refresh_reason")
    if raw_reason is None:
        reason = ""
    elif not isinstance(raw_reason, str):
        raise ValueError("protocol_refresh_reason_must_be_string")
    elif len(raw_reason) > _MAX_REFRESH_REASON_LEN:
        raise ValueError("protocol_refresh_reason_too_long")
    else:
        reason = raw_reason

    raw_last_at = prior_run.get("last_reinject_at")
    if raw_last_at is None:
        last_at: str | None = None
    elif not isinstance(raw_last_at, str):
        raise ValueError("last_reinject_at_must_be_string_or_null")
    elif len(raw_last_at) > _MAX_LAST_REINJECT_AT_LEN:
        raise ValueError("last_reinject_at_too_long")
    else:
        last_at = raw_last_at

    return (
        _require_int_in_range(prior_run.get("session_new_tokens"), "session_new_tokens", minimum=0),
        _require_int_in_range(prior_run.get("session_total_tokens"), "session_total_tokens", minimum=0),
        _require_int_in_range(prior_run.get("session_context_tokens"), "session_context_tokens", minimum=0),
        _require_int_in_range(prior_run.get("session_context_window"), "session_context_window", minimum=0),
        _require_int_in_range(prior_run.get("session_compactions"), "session_compactions", minimum=0),
        _require_int_in_range(prior_run.get("last_reinject_tokens"), "last_reinject_tokens", minimum=-1),
        _require_int_in_range(prior_run.get("last_reinject_compactions"), "last_reinject_compactions", minimum=-1),
        _require_pending_flag(prior_run.get("protocol_refresh_pending")),
        reason,
        last_at,
    )


def _evaluate_refresh_trigger(
    new_tokens: int,
    compactions: int,
    last_tokens: int,
    last_compactions: int,
    *,
    reinject_tokens: int,
    reinject_on_compact: bool,
) -> tuple[bool, str]:
    compacted = bool(reinject_on_compact) and compactions > last_compactions
    token_crossed = reinject_tokens > 0 and (new_tokens - last_tokens) >= reinject_tokens
    if compacted and token_crossed:
        return True, "compaction+tokens"
    if compacted:
        return True, "compaction"
    if token_crossed:
        return True, f"tokens:{new_tokens}"
    return False, ""


def format_run_usage(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """Format persisted session usage counters on a run dict for API/snapshot output."""
    new_tokens = _nonneg_int(run.get("session_new_tokens"))
    total_tokens = _nonneg_int(run.get("session_total_tokens"))
    context_tokens = _nonneg_int(run.get("session_context_tokens"))
    context_window = _nonneg_int(run.get("session_context_window"))
    compactions = _nonneg_int(run.get("session_compactions"))
    if new_tokens == 0 and total_tokens == 0 and context_tokens == 0 and compactions == 0:
        return None
    context_pct = round(100.0 * context_tokens / context_window, 1) if context_window > 0 else None
    return {
        "tokens": total_tokens,
        "new_tokens": new_tokens,
        "context_tokens": context_tokens,
        "context_window": context_window,
        "context_pct": context_pct,
        "compactions": compactions,
    }


def record_run_usage(
    repo: RunsRepo,
    run_id: str,
    usage: Mapping[str, Any],
    *,
    reinject_tokens: int,
    reinject_on_compact: bool,
) -> dict[str, Any] | None:
    """Persist observed session token usage and evaluate protocol-refresh triggers."""
    new_tokens = _nonneg_int(usage.get("new_tokens"))
    total_tokens = _nonneg_int(usage.get("total_tokens"))
    context_tokens = _nonneg_int(usage.get("context_tokens"))
    context_window = _nonneg_int(usage.get("context_window"))
    compactions = _nonneg_int(usage.get("compactions"))
    eff_reinject_tokens = _nonneg_int(reinject_tokens)
    now = _utc_iso()

    with repo.db.tx(bump_revision=False) as conn:
        existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            conn.execute("ROLLBACK")
            return None

        last_tokens = _int_default(existing["last_reinject_tokens"], 0)
        last_compactions = _int_default(existing["last_reinject_compactions"], 0)
        prev_pending = 1 if existing["protocol_refresh_pending"] else 0
        prev_reason = str(existing["protocol_refresh_reason"] or "")

        next_last_tokens = last_tokens
        next_last_compactions = last_compactions
        next_pending = prev_pending
        next_reason = prev_reason

        # Resumed runs carry a -1 sentinel so the first probe seeds baseline watermarks without firing.
        is_sentinel = last_tokens < 0 or last_compactions < 0
        if last_tokens < 0 or new_tokens < last_tokens:
            next_last_tokens = new_tokens
        if last_compactions < 0 or compactions < last_compactions:
            next_last_compactions = compactions

        if eff_reinject_tokens == 0 and not reinject_on_compact:
            next_pending = 0
            next_reason = ""
        elif not is_sentinel and str(existing["status"] or "") in _ACTIVE_RUN_STATUSES:
            triggered, trigger_reason = _evaluate_refresh_trigger(
                new_tokens,
                compactions,
                next_last_tokens,
                next_last_compactions,
                reinject_tokens=eff_reinject_tokens,
                reinject_on_compact=reinject_on_compact,
            )
            if triggered:
                next_pending = 1
                next_reason = trigger_reason

        old_state = (
            _nonneg_int(existing["session_new_tokens"]),
            _nonneg_int(existing["session_total_tokens"]),
            _nonneg_int(existing["session_context_tokens"]),
            _nonneg_int(existing["session_context_window"]),
            _nonneg_int(existing["session_compactions"]),
            last_tokens,
            last_compactions,
            prev_pending,
            prev_reason,
        )
        new_state = (
            new_tokens,
            total_tokens,
            context_tokens,
            context_window,
            compactions,
            next_last_tokens,
            next_last_compactions,
            next_pending,
            next_reason,
        )
        if new_state == old_state:
            conn.execute("ROLLBACK")
            return repo.row_to_run(existing)

        conn.execute(
            """
            UPDATE runs
            SET session_new_tokens = ?,
                session_total_tokens = ?,
                session_context_tokens = ?,
                session_context_window = ?,
                session_compactions = ?,
                last_reinject_tokens = ?,
                last_reinject_compactions = ?,
                protocol_refresh_pending = ?,
                protocol_refresh_reason = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (*new_state, now, run_id),
        )
        repo.db.bump_usage_write_seq_locked()
        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        return repo.row_to_run(updated)


def seed_resumed_run_watermarks(
    repo: RunsRepo,
    run_id: str,
    *,
    sentinel: bool = True,
    prior_run: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Seed protocol-refresh watermarks for a resumed run from a prior run or sentinel."""
    validated_prior = _validate_prior_run(prior_run) if prior_run is not None else None
    now = _utc_iso()
    with repo.db.tx() as conn:
        existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            conn.execute("ROLLBACK")
            return None

        if validated_prior is not None:
            conn.execute(
                """
                UPDATE runs
                SET session_new_tokens = ?,
                    session_total_tokens = ?,
                    session_context_tokens = ?,
                    session_context_window = ?,
                    session_compactions = ?,
                    last_reinject_tokens = ?,
                    last_reinject_compactions = ?,
                    protocol_refresh_pending = ?,
                    protocol_refresh_reason = ?,
                    last_reinject_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (*validated_prior, now, run_id),
            )
        else:
            wm = -1 if sentinel else 0
            conn.execute(
                """
                UPDATE runs
                SET last_reinject_tokens = ?,
                    last_reinject_compactions = ?,
                    protocol_refresh_pending = 0,
                    protocol_refresh_reason = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (wm, wm, now, run_id),
            )

        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        return repo.row_to_run(updated)


def ack_protocol_refresh(
    repo: RunsRepo,
    run_id: str,
    *,
    target_tokens: int,
    target_compactions: int,
    reason: str = "",
    refresh_bytes: int = 0,
    reinject_tokens: int = 250_000,
    reinject_on_compact: bool = True,
) -> dict[str, Any] | None:
    """Monotonically advance protocol-refresh watermarks and record a protocol.refreshed event."""
    eff_target_tokens = _nonneg_int(target_tokens)
    eff_target_compactions = _nonneg_int(target_compactions)
    eff_refresh_bytes = min(_MAX_REFRESH_BYTES, _nonneg_int(refresh_bytes))
    eff_reason = str(reason or "")[:_MAX_REFRESH_REASON_LEN]
    eff_reinject_tokens = _nonneg_int(reinject_tokens)
    now = _utc_iso()
    with repo.db.tx() as conn:
        existing = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            conn.execute("ROLLBACK")
            return None

        new_last_tokens = max(_int_default(existing["last_reinject_tokens"], 0), eff_target_tokens)
        new_last_compactions = max(_int_default(existing["last_reinject_compactions"], 0), eff_target_compactions)
        cur_new_tokens = _nonneg_int(existing["session_new_tokens"])
        cur_compactions = _nonneg_int(existing["session_compactions"])

        still_pending, next_reason = _evaluate_refresh_trigger(
            cur_new_tokens,
            cur_compactions,
            new_last_tokens,
            new_last_compactions,
            reinject_tokens=eff_reinject_tokens,
            reinject_on_compact=reinject_on_compact,
        )
        pending_int = 1 if still_pending else 0
        conn.execute(
            """
            UPDATE runs
            SET last_reinject_tokens = ?,
                last_reinject_compactions = ?,
                protocol_refresh_pending = ?,
                protocol_refresh_reason = ?,
                last_reinject_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (new_last_tokens, new_last_compactions, pending_int, next_reason, now, now, run_id),
        )
        repo.db.append_run_event_locked(
            conn,
            run_id=run_id,
            kind="protocol.refreshed",
            payload={
                "reason": eff_reason,
                "new_tokens": eff_target_tokens,
                "compactions": eff_target_compactions,
                "bytes": eff_refresh_bytes,
            },
            ts=now,
        )
        updated = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert updated is not None
        return repo.row_to_run(updated)


__all__ = [
    "_MAX_INT64_SAFE",
    "_MAX_REFRESH_BYTES",
    "_MAX_REFRESH_REASON_LEN",
    "ack_protocol_refresh",
    "format_run_usage",
    "record_run_usage",
    "seed_resumed_run_watermarks",
]
