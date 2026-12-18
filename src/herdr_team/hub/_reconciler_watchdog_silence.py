"""Idle turn-0 evaluation and unanswered Lead request silence detection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from herdr_team.core.time import _parse_iso
from herdr_team.hub._reconciler_watchdog_helpers import (
    ReconcileTick,
    _bead_has_open_children,
    _can_notify_lead,
    _capture_screen_tail,
    _format_detail_suffix,
    _has_active_probe_work,
    _hub_readable_addr,
    _is_lead_run,
    _lookup_terminal_activity,
    _prepare_lead_watchdog_notice,
    _reset_non_working_activity,
    _sanitize_stall_detail,
)
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    InvalidIdentityError,
    is_canonical_machine,
    qualify_run_terminal,
)


def _created_at_or_after(value: Any, threshold: datetime) -> bool:
    raw_created = str(value or "").strip()
    if not raw_created:
        return False
    try:
        return _parse_iso(raw_created) >= threshold
    except ValueError:
        return False


def resolve_initial_idle_since(
    run: Mapping[str, Any],
    *,
    term_turn: int,
    now_dt: datetime,
    now_iso: str,
) -> str:
    """Return initial idle_since for a run entering idle, using started_at for turn-0 stalls."""
    if term_turn == 0 and not run.get("last_osc_status") and not run.get("last_healed_at"):
        raw_started = str(run.get("started_at") or "").strip()
        if raw_started:
            try:
                if _parse_iso(raw_started) <= now_dt:
                    return raw_started
            except ValueError:
                pass
    return now_iso


def evaluate_idle_policy(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    policy: dict[str, Any],
    term_display: str,
    term_status: str,
    term_turn: int,
    has_working_state: bool,
    bead_id: str,
) -> tuple[dict[str, Any], float | None]:
    """Evaluate bead-bound idle/done policy and return `(updated_run, elapsed_or_none)`."""
    run_id = run["id"]
    act_entry = _lookup_terminal_activity(
        tick.activity_cache,
        run,
        live_term,
        term_display,
        hub_machine=tick.hub_machine,
        index=tick.index,
    )
    suppressed = _has_active_probe_work(act_entry) or _bead_has_open_children(
        tick.bd_client,
        bead_id,
        cache=tick.open_children_cache,
    )
    if suppressed:
        if (
            run.get("idle_since") is not None
            or run.get("last_osc_status") not in policy["statuses"]
            or int(run.get("last_turn") or 0) != term_turn
            or has_working_state
        ):
            updated = _reset_non_working_activity(
                tick,
                run_id,
                term_turn=term_turn,
                term_status=term_status,
                idle_since=None,
            )
            if updated is not None:
                run = updated
        return run, None

    entering_idle = run.get("last_osc_status") not in policy["statuses"] or not run.get("idle_since")
    if entering_idle:
        eff_idle_since = resolve_initial_idle_since(
            run,
            term_turn=term_turn,
            now_dt=tick.now_dt,
            now_iso=tick.now_iso,
        )
        updated = _reset_non_working_activity(
            tick,
            run_id,
            term_turn=term_turn,
            term_status=term_status,
            idle_since=eff_idle_since,
        )
        if updated is not None:
            run = updated
        if eff_idle_since == tick.now_iso:
            return run, None
    elif int(run.get("last_turn") or 0) != term_turn or run.get("last_osc_status") != term_status or has_working_state:
        updated = _reset_non_working_activity(
            tick,
            run_id,
            term_turn=term_turn,
            term_status=term_status,
            idle_since=run.get("idle_since"),
        )
        if updated is not None:
            run = updated

    elapsed = (tick.now_dt - _parse_iso(str(run["idle_since"]))).total_seconds()
    if elapsed < tick.idle_watchdog_sec:
        return run, None
    if int(run.get("notified_idle_turn", -1)) >= 0 or not _can_notify_lead(
        run, tick.hub_machine, tick.local_machine, index=tick.index, store=tick.store, active_runs=tick.all_active_runs
    ):
        return run, None
    return run, elapsed


def sync_non_bead_idle_state(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    term_display: str,
    term_status: str,
    term_turn: int,
    has_working_state: bool,
    reset_idle_turn: bool,
) -> tuple[dict[str, Any], bool, str | None]:
    """Track idle_since for non-bead runs and return `(run, suppressed_by_probe, eval_idle_since)`."""
    run_id = run["id"]
    act_entry = _lookup_terminal_activity(
        tick.activity_cache,
        run,
        live_term,
        term_display,
        hub_machine=tick.hub_machine,
        index=tick.index,
    )
    if _has_active_probe_work(act_entry):
        if (
            run.get("idle_since") is not None
            or run.get("last_osc_status") not in ("done", "idle")
            or int(run.get("last_turn") or 0) != term_turn
            or has_working_state
            or reset_idle_turn
        ):
            updated = _reset_non_working_activity(
                tick,
                run_id,
                term_turn=term_turn,
                term_status=term_status,
                idle_since=None,
                reset_idle_turn=reset_idle_turn,
            )
            if updated is not None:
                run = updated
        return run, True, None

    was_working = run.get("last_osc_status") == "working" or has_working_state
    came_out_of_suppression = run.get("last_osc_status") in ("done", "idle") and not run.get("idle_since")
    if was_working or came_out_of_suppression:
        updated = _reset_non_working_activity(
            tick,
            run_id,
            term_turn=term_turn,
            term_status=term_status,
            idle_since=tick.now_iso,
            reset_idle_turn=reset_idle_turn,
        )
        if updated is not None:
            run = updated
        return run, False, str(run.get("idle_since") or tick.now_iso)

    eval_idle_since = str(run.get("idle_since") or "").strip() or None
    if eval_idle_since is None and not run.get("last_osc_status") and not run.get("last_healed_at"):
        raw_started = str(run.get("started_at") or "").strip()
        if raw_started:
            try:
                if _parse_iso(raw_started) <= tick.now_dt:
                    eval_idle_since = raw_started
            except ValueError:
                pass
    if (
        not run.get("idle_since")
        or run.get("last_osc_status") != term_status
        or int(run.get("last_turn") or 0) != term_turn
        or reset_idle_turn
    ):
        updated = _reset_non_working_activity(
            tick,
            run_id,
            term_turn=term_turn,
            term_status=term_status,
            idle_since=eval_idle_since or tick.now_iso,
            reset_idle_turn=reset_idle_turn,
        )
        if updated is not None:
            run = updated
    return run, False, eval_idle_since


def _collect_terminal_addrs(
    tick: ReconcileTick,
    run: Mapping[str, Any],
    live_term: Mapping[str, Any] | None,
    term_display: str,
) -> list[str]:
    run_mach = str(run.get("machine") or "").strip()
    raw_vals = [
        str(term_display or "").strip(),
        str((live_term or {}).get("address") or "").strip(),
        str(run.get("terminal") or "").strip(),
    ]
    addrs: list[str] = []
    for raw in raw_vals:
        if not raw:
            continue
        if raw not in addrs:
            addrs.append(raw)
        try:
            qualified = qualify_run_terminal(run_mach, raw, identity_ctx=tick.identity_ctx)
        except InvalidIdentityError:
            qualified = ""
        if qualified and qualified not in addrs:
            addrs.append(qualified)
    if (
        tick.identity_ctx is None
        and not is_canonical_machine(run_mach)
        and run_mach in ("", "local", tick.local_machine, tick.hub_machine)
    ):
        for addr in list(addrs):
            bare = addr.split("/", 1)[1] if "/" in addr else addr
            local_variant = f"local/{bare}"
            if bare and local_variant not in addrs:
                addrs.append(local_variant)
    return addrs


def _same_terminal_or_alias(tick: ReconcileTick, addr_a: str, addr_b: str) -> bool:
    ca = str(addr_a or "").strip()
    cb = str(addr_b or "").strip()
    if not ca or not cb:
        return False
    if tick.index.same_terminal(ca, cb):
        return True
    if tick.identity_ctx is not None:
        try:
            return tick.identity_ctx.normalize_terminal(ca) == tick.identity_ctx.normalize_terminal(cb)
        except InvalidIdentityError:
            pass
    return False


def _matches_any_terminal(tick: ReconcileTick, candidate: str, addrs: Sequence[str]) -> bool:
    clean = str(candidate or "").strip()
    if not clean:
        return False
    return any(_same_terminal_or_alias(tick, clean, addr) for addr in addrs)


def _is_watchdog_notice_message(kind: str, body: str) -> bool:
    if str(kind or "").strip() != "report":
        return False
    clean = str(body or "").lstrip()
    prefix = "[kind=report: terminal, do not reply with ack] Watchdog"
    return clean.startswith((f"{prefix}:", f"{prefix} ("))


def _format_request_preview(body: str, limit: int = 120) -> str:
    text = _sanitize_stall_detail(body, limit=limit)
    return text or "(empty)"


def _find_silence_candidate_locked(
    tick: ReconcileTick,
    run: Mapping[str, Any],
    *,
    worker_addrs: Sequence[str],
    bare_ids: Sequence[str],
    lead_addr: str,
    idle_since: str | None,
) -> tuple[dict[str, Any], float] | None:
    conn = tick.store.db.conn
    slots = ", ".join("?" for _ in bare_ids)
    pending_rows = conn.execute(
        f"SELECT DISTINCT to_addr FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE status IN ('queued', 'delivering') AND identity_state != 'unresolved' "
        f"AND substr(to_addr, instr(to_addr, '/') + 1) IN ({slots})",
        bare_ids,
    ).fetchall()
    if any(_matches_any_terminal(tick, str(r["to_addr"] or ""), worker_addrs) for r in pending_rows):
        return None

    req_rows = conn.execute(
        f"SELECT id, from_addr, to_addr, body, delivered_at, created_at FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE status = 'delivered' AND kind = 'request' "
        f"AND delivered_at IS NOT NULL AND delivered_at != '' "
        f"AND identity_state != 'unresolved' "
        f"AND substr(to_addr, instr(to_addr, '/') + 1) IN ({slots}) "
        f"ORDER BY delivered_at DESC, created_at DESC, rowid DESC LIMIT 100",
        bare_ids,
    ).fetchall()

    latest_req: dict[str, Any] | None = None
    for row in req_rows:
        if not _matches_any_terminal(tick, str(row["to_addr"] or ""), worker_addrs):
            continue
        clean_from = str(row["from_addr"] or "").strip()
        if not clean_from or clean_from == HUMAN_SENTINEL or clean_from in SERVICE_SENDERS:
            continue
        if _same_terminal_or_alias(tick, clean_from, lead_addr):
            latest_req = dict(row)
            break

    if latest_req is None:
        return None
    if str(latest_req["id"]) == str(run.get("notified_request_msg_id") or "").strip():
        return None

    try:
        delivered_dt = _parse_iso(str(latest_req["delivered_at"] or "").strip())
    except ValueError:
        return None

    anchor_dt = delivered_dt
    eff_idle = str(idle_since or "").strip()
    if eff_idle:
        try:
            idle_dt = _parse_iso(eff_idle)
            anchor_dt = max(anchor_dt, idle_dt)
        except ValueError:
            pass
    elapsed = (tick.now_dt - anchor_dt).total_seconds()
    if elapsed < tick.idle_watchdog_sec:
        return None

    reply_rows = conn.execute(
        f"SELECT from_addr, kind, body, created_at FROM messages "  # nosec B608  # slots is '?' placeholders
        f"WHERE identity_state != 'unresolved' "
        f"AND substr(from_addr, instr(from_addr, '/') + 1) IN ({slots}) "
        f"ORDER BY created_at DESC, rowid DESC LIMIT 100",
        bare_ids,
    ).fetchall()
    for row in reply_rows:
        if not _matches_any_terminal(tick, str(row["from_addr"] or ""), worker_addrs):
            continue
        if _is_watchdog_notice_message(str(row["kind"] or ""), str(row["body"] or "")):
            continue
        if _created_at_or_after(row["created_at"], delivered_dt):
            return None

    run_id = str(run.get("id") or "").strip()
    q_rows = conn.execute(
        f"SELECT terminal, run_id, created_at FROM questions "  # nosec B608  # slots is '?' placeholders
        f"WHERE identity_state != 'unresolved' "
        f"AND (run_id = ? OR substr(terminal, instr(terminal, '/') + 1) IN ({slots})) "
        f"ORDER BY created_at DESC, rowid DESC LIMIT 50",
        [run_id, *bare_ids],
    ).fetchall()
    for row in q_rows:
        q_term = str(row["terminal"] or "").strip()
        q_run = str(row["run_id"] or "").strip()
        if q_term:
            if not _matches_any_terminal(tick, q_term, worker_addrs):
                continue
        elif not run_id or q_run != run_id:
            continue
        if _created_at_or_after(row["created_at"], delivered_dt):
            return None

    return latest_req, elapsed


def evaluate_unanswered_lead_request_silence(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    term_display: str,
    term_status: str,
    term_turn: int,
    idle_since_override: str | None = None,
    use_idle_since_override: bool = False,
) -> dict[str, Any] | None:
    """Detect unanswered delivered Lead request messages on an idle/done non-Lead run."""
    if tick.idle_watchdog_sec <= 0 or term_status not in ("done", "idle"):
        return None
    if _is_lead_run(run, live_term, agent_roles=tick.agent_roles):
        return None
    if not _can_notify_lead(
        run, tick.hub_machine, tick.local_machine, index=tick.index, store=tick.store, active_runs=tick.all_active_runs
    ):
        return None

    act_entry = _lookup_terminal_activity(
        tick.activity_cache,
        run,
        live_term,
        term_display,
        hub_machine=tick.hub_machine,
        index=tick.index,
    )
    if _has_active_probe_work(act_entry):
        return None

    worker_addrs = _collect_terminal_addrs(tick, run, live_term, term_display)
    bare_ids = sorted({a.split("/", 1)[1] if "/" in a else a for a in worker_addrs if a})
    if not bare_ids:
        return None

    lead_addr = str(run.get("lead_addr") or "").strip()
    eff_idle_since = idle_since_override if use_idle_since_override else run.get("idle_since")
    with tick.store.db.lock:
        found = _find_silence_candidate_locked(
            tick,
            run,
            worker_addrs=worker_addrs,
            bare_ids=bare_ids,
            lead_addr=lead_addr,
            idle_since=str(eff_idle_since) if eff_idle_since else None,
        )
    if found is None:
        return None

    latest_req, elapsed = found
    msg_id = str(latest_req["id"])
    preview = _format_request_preview(str(latest_req.get("body") or ""))
    run_id = str(run["id"])
    agent = str(run.get("agent") or "worker")
    terminal = str(term_display or run.get("terminal") or "unknown")
    bead_id = str(run.get("bead_id") or "").strip()
    bead_part = f" on bead {bead_id}" if bead_id else ""
    readable_addr = _hub_readable_addr(run, term_display, tick.hub_machine, identity_ctx=tick.identity_ctx)
    tail = _capture_screen_tail(readable_addr, tick.hc_reader, hc_runner=tick.hc_runner)
    detail_suffix = _format_detail_suffix(tail, include_report=False)

    body = (
        f"Watchdog: {agent} ({terminal}) stayed idle (status={term_status}){bead_part} "
        f'for {int(elapsed)}s without replying to request {msg_id} ("{preview}").{detail_suffix}'
    )
    notice_kwargs = _prepare_lead_watchdog_notice(
        tick.store,
        run,
        body,
        hub_machine=tick.hub_machine,
        local_machine=tick.local_machine,
        index=tick.index,
        active_runs=tick.all_active_runs,
    )
    if notice_kwargs is None:
        return None
    return {
        "claim_type": "run_notice",
        "run_id": run_id,
        "kind": "silence",
        "turn": term_turn,
        "request_msg_id": msg_id,
        "body_text": body,
        "notice_kwargs": notice_kwargs,
        "alert_payload": {
            "type": "silence",
            "run_id": run_id,
            "bead_id": bead_id,
            "agent": agent,
            "terminal": terminal,
            "turn": term_turn,
            "status": term_status,
            "elapsed_s": int(elapsed),
            "request_msg_id": msg_id,
        },
    }


__all__ = [
    "evaluate_idle_policy",
    "evaluate_unanswered_lead_request_silence",
    "resolve_initial_idle_since",
    "sync_non_bead_idle_state",
]
