"""Watchdog evaluation, activity/children suppression, and per-lead alert coalescing."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from herdr_team.core.time import _parse_iso
from herdr_team.herdr import hc_interrupt
from herdr_team.hub._reconciler_watchdog_helpers import (
    ReconcileTick,
    _bead_has_open_children,
    _can_notify_lead,
    _capture_raw_screen_tail,
    _capture_screen_tail,
    _collapse_screen_tail,
    _effective_loop_watchdog_count,
    _effective_working_watchdog_sec,
    _evaluate_provider_stall_state,
    _format_detail_suffix,
    _has_active_probe_work,
    _has_working_state,
    _hub_readable_addr,
    _issue_has_open_children,
    _lookup_terminal_activity,
    _prepare_human_watchdog_notice,
    _prepare_lead_watchdog_notice,
    _reset_non_working_activity,
    _screen_tail_signature,
)
from herdr_team.hub._reconciler_watchdog_silence import (
    evaluate_idle_policy,
    evaluate_unanswered_lead_request_silence,
    sync_non_bead_idle_state,
)
from herdr_team.identity import HUMAN_SENTINEL
from herdr_team.terminals import extract_status

_WATCHDOG_POLICIES: tuple[dict[str, Any], ...] = (
    {
        "statuses": ("done", "idle"),
        "alert_type": "idle",
        "notice_kind": "idle",
        "notified_col": "notified_idle_turn",
        "min_turn": 0,
        "require_bead": True,
        "grace_window": True,
        "include_report": False,
        "template": (
            "Watchdog: {agent} ({terminal}) stopped at turn {turn} "
            "(status={status}) on bead {bead_id} for {elapsed_s}s "
            "without calling team complete.{detail_suffix}"
        ),
    },
    {
        "statuses": ("error",),
        "alert_type": "error",
        "notice_kind": "error",
        "notified_col": "notified_error_turn",
        "min_turn": 0,
        "require_bead": False,
        "grace_window": False,
        "include_report": True,
        "template": ("Watchdog: {agent} ({terminal}) reported error at turn {turn} on {bead_label}.{detail_suffix}"),
    },
    {
        "statuses": ("blocked",),
        "alert_type": "blocked",
        "notice_kind": "blocked",
        "notified_col": "notified_blocked_turn",
        "min_turn": 0,
        "require_bead": False,
        "grace_window": True,
        "include_report": True,
        "template": (
            "Watchdog: {agent} ({terminal}) has been blocked at turn {turn} "
            "on {bead_label} for {elapsed_s}s.{detail_suffix}"
        ),
    },
)


def _compute_loop_screen_state(
    run: dict[str, Any],
    *,
    run_loop_check: bool,
    loop_watchdog_count: int,
    get_tail: Callable[[], str],
) -> tuple[str, str, int, bool]:
    if run_loop_check:
        sig = _screen_tail_signature(get_tail())
        if sig:
            prev_sig = str(run.get("last_screen_sig") or "")
            prev_streak = int(run.get("screen_sig_streak") or 0)
            if sig == prev_sig:
                return sig, sig, prev_streak + 1, False
            return sig, sig, 1, bool(run.get("loop_notified"))
        return "", "", 0, bool(run.get("loop_notified"))
    if loop_watchdog_count <= 0:
        return "", "", 0, bool(run.get("loop_notified"))
    return (
        "",
        str(run.get("last_screen_sig") or ""),
        int(run.get("screen_sig_streak") or 0),
        False,
    )


def _sync_working_run_activity(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    term_turn: int,
    eff_progressed_at: str,
    run_loop_check: bool,
    eff_loop_count: int,
    new_sig: str,
    new_streak: int,
    reset_loop_flag: bool,
    stall_state: tuple[str, str, Any, bool, bool, bool, str],
) -> dict[str, Any]:
    (
        new_stall_reason,
        new_stall_detail,
        new_stall_since,
        new_stall_notified,
        new_stall_auto_interrupted,
        new_stall_dismissed,
        stall_clear_reason,
    ) = stall_state
    prev_turn = int(run.get("last_turn") or 0)
    was_working = run.get("last_osc_status") == "working"
    prev_progressed_at = run.get("turn_progressed_at")
    stall_fields_changed = (
        str(prev_progressed_at or "") != eff_progressed_at
        or str(run.get("stall_reason") or "") != new_stall_reason
        or str(run.get("stall_detail") or "") != new_stall_detail
        or run.get("stall_since") != new_stall_since
        or bool(run.get("stall_notified")) != new_stall_notified
        or bool(run.get("stall_auto_interrupted")) != new_stall_auto_interrupted
        or bool(run.get("stall_dismissed")) != new_stall_dismissed
    )
    reset_idle_turn = int(run.get("notified_idle_turn", -1)) != -1
    needs_update = (
        run.get("idle_since") is not None
        or reset_idle_turn
        or prev_turn != term_turn
        or not was_working
        or not run.get("working_since")
        or stall_fields_changed
        or (
            (run_loop_check or eff_loop_count <= 0)
            and (
                str(run.get("last_screen_sig") or "") != new_sig
                or int(run.get("screen_sig_streak") or 0) != new_streak
                or reset_loop_flag
            )
        )
    )
    if not needs_update:
        return run

    update_kwargs: dict[str, Any] = {
        "last_turn": term_turn,
        "last_osc_status": "working",
        "idle_since": None,
        "turn_progressed_at": eff_progressed_at,
        "stall_reason": new_stall_reason,
        "stall_detail": new_stall_detail,
        "stall_since": new_stall_since,
        "stall_notified": new_stall_notified,
        "stall_auto_interrupted": new_stall_auto_interrupted,
        "stall_dismissed": new_stall_dismissed,
        "stall_clear_reason": stall_clear_reason,
    }
    if reset_idle_turn:
        update_kwargs["notified_idle_turn"] = -1
    if run_loop_check or eff_loop_count <= 0:
        update_kwargs["last_screen_sig"] = new_sig
        update_kwargs["screen_sig_streak"] = new_streak
        if reset_loop_flag:
            update_kwargs["loop_notified"] = False
    if not run.get("working_since"):
        update_kwargs["working_since"] = tick.now_iso
    updated = tick.store.update_run_activity(run["id"], **update_kwargs)
    return updated if updated is not None else run


def _lead_notice_for_tick(tick: ReconcileTick, run: dict[str, Any], body: str) -> dict[str, Any] | None:
    return _prepare_lead_watchdog_notice(
        tick.store,
        run,
        body,
        hub_machine=tick.hub_machine,
        local_machine=tick.local_machine,
        index=tick.index,
        active_runs=tick.all_active_runs,
    )


def _emit_working_lead_notices(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    live_term: Mapping[str, Any] | None = None,
    term_turn: int,
    report_msg: str,
    terminal: str,
    bead_id: str,
    bead_label: str,
    run_loop_check: bool,
    eff_loop_count: int,
    sig: str,
    new_streak: int,
    get_tail: Callable[[], str],
    pending: list[dict[str, Any]],
) -> None:
    run_id = run["id"]
    agent = str(run.get("agent") or "worker")
    eff_working_watchdog_sec = _effective_working_watchdog_sec(tick, run, live_term)
    if eff_working_watchdog_sec > 0 and not bool(run.get("working_notified")):
        working_since = str(run.get("working_since") or tick.now_iso)
        working_elapsed = (tick.now_dt - _parse_iso(working_since)).total_seconds()
        if working_elapsed >= eff_working_watchdog_sec:
            detail_suffix = _format_detail_suffix(get_tail(), report_msg, include_report=bool(report_msg))
            body = (
                f"Watchdog: {agent} ({terminal}) has been continuously working at turn "
                f"{term_turn} on {bead_label} for {int(working_elapsed)}s "
                f"(ceiling {eff_working_watchdog_sec}s).{detail_suffix}"
            )
            notice_kwargs = _lead_notice_for_tick(tick, run, body)
            if notice_kwargs is not None:
                pending.append(
                    {
                        "claim_type": "run_notice",
                        "run_id": run_id,
                        "kind": "working",
                        "turn": term_turn,
                        "body_text": body,
                        "notice_kwargs": notice_kwargs,
                        "alert_payload": {
                            "type": "working",
                            "run_id": run_id,
                            "bead_id": bead_id,
                            "agent": agent,
                            "terminal": terminal,
                            "turn": term_turn,
                            "elapsed_s": int(working_elapsed),
                        },
                    }
                )

    if run_loop_check and sig and new_streak >= eff_loop_count and not bool(run.get("loop_notified")):
        detail_suffix = _format_detail_suffix(get_tail(), report_msg, include_report=bool(report_msg))
        body = (
            f"Watchdog: {agent} ({terminal}) possible loop detected at turn "
            f"{term_turn} on {bead_label} (same screen tail for {new_streak} "
            f"consecutive observations).{detail_suffix}"
        )
        notice_kwargs = _lead_notice_for_tick(tick, run, body)
        if notice_kwargs is not None:
            pending.append(
                {
                    "claim_type": "run_notice",
                    "run_id": run_id,
                    "kind": "loop",
                    "turn": term_turn,
                    "body_text": body,
                    "notice_kwargs": notice_kwargs,
                    "alert_payload": {
                        "type": "loop",
                        "run_id": run_id,
                        "bead_id": bead_id,
                        "agent": agent,
                        "terminal": terminal,
                        "turn": term_turn,
                        "streak": new_streak,
                    },
                }
            )


def _evaluate_working_watchdog(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    live_term: Mapping[str, Any] | None = None,
    term_turn: int,
    report_msg: str,
    term_display: str,
) -> list[dict[str, Any]]:
    run_id = run["id"]
    agent = str(run.get("agent") or "worker")
    terminal = str(term_display or run.get("terminal") or "unknown")
    bead_id = str(run.get("bead_id") or "").strip()
    bead_label = f"bead {bead_id}" if bead_id else "ad-hoc run"
    readable_addr = _hub_readable_addr(run, term_display, tick.hub_machine, identity_ctx=tick.identity_ctx)

    raw_tail: str | None = None

    def _get_raw_tail() -> str:
        nonlocal raw_tail
        if raw_tail is None:
            raw_tail = _capture_raw_screen_tail(readable_addr, tick.hc_reader, lines=60, hc_runner=tick.hc_runner)
        return raw_tail

    def _get_tail() -> str:
        return _collapse_screen_tail(_get_raw_tail())

    prev_turn = int(run.get("last_turn") or 0)
    was_working = run.get("last_osc_status") == "working"
    prev_progressed_at = run.get("turn_progressed_at")
    turn_changed = (not was_working) or (prev_turn != term_turn) or (not prev_progressed_at)
    eff_progressed_at = tick.now_iso if turn_changed else str(prev_progressed_at)
    no_progress_elapsed = (tick.now_dt - _parse_iso(eff_progressed_at)).total_seconds()

    eff_loop_count = _effective_loop_watchdog_count(tick, run, live_term)
    run_loop_check = eff_loop_count > 0 and bool(readable_addr)
    sig, new_sig, new_streak, reset_loop_flag = _compute_loop_screen_state(
        run,
        run_loop_check=run_loop_check,
        loop_watchdog_count=eff_loop_count,
        get_tail=_get_tail,
    )
    stall_state = _evaluate_provider_stall_state(
        run,
        stall_watchdog_sec=tick.stall_watchdog_sec,
        readable_addr=readable_addr,
        turn_changed=turn_changed,
        no_progress_elapsed=no_progress_elapsed,
        run_loop_check=run_loop_check,
        now_iso=tick.now_iso,
        get_raw_tail=_get_raw_tail,
    )
    run = _sync_working_run_activity(
        tick,
        run,
        term_turn=term_turn,
        eff_progressed_at=eff_progressed_at,
        run_loop_check=run_loop_check,
        eff_loop_count=eff_loop_count,
        new_sig=new_sig,
        new_streak=new_streak,
        reset_loop_flag=reset_loop_flag,
        stall_state=stall_state,
    )

    new_stall_reason, new_stall_detail = stall_state[0], stall_state[1]
    can_notify_lead = _can_notify_lead(
        run, tick.hub_machine, tick.local_machine, index=tick.index, store=tick.store, active_runs=tick.all_active_runs
    )
    pending: list[dict[str, Any]] = []
    if new_stall_reason == "provider_error" and not bool(run.get("stall_notified")):
        stall_body = (
            f"Watchdog: {agent} ({terminal}) stalled on model API errors at turn "
            f"{term_turn} on {bead_label} for {int(no_progress_elapsed)}s: {new_stall_detail}"
        )
        notice_kwargs = _lead_notice_for_tick(tick, run, stall_body) if can_notify_lead else None
        if notice_kwargs is None:
            notice_kwargs = _prepare_human_watchdog_notice(run, stall_body, index=tick.index)
        if notice_kwargs is not None:
            pending.append(
                {
                    "claim_type": "run_notice",
                    "run_id": run_id,
                    "kind": "stall",
                    "turn": term_turn,
                    "body_text": stall_body,
                    "notice_kwargs": notice_kwargs,
                    "alert_payload": {
                        "type": "stall",
                        "stall_reason": new_stall_reason,
                        "stall_detail": new_stall_detail,
                        "run_id": run_id,
                        "bead_id": bead_id,
                        "agent": agent,
                        "terminal": terminal,
                        "turn": term_turn,
                        "elapsed_s": int(no_progress_elapsed),
                    },
                }
            )

    if (
        tick.stall_auto_interrupt
        and new_stall_reason == "provider_error"
        and not bool(run.get("stall_auto_interrupted"))
        and bool(readable_addr)
    ):
        try:
            if tick.hc_interrupter is not None:
                tick.hc_interrupter(readable_addr)
            elif tick.hc_runner is not None:
                hc_interrupt(readable_addr, runner=tick.hc_runner)
            else:
                hc_interrupt(readable_addr)
            tick.store.update_run_activity(
                run_id,
                last_turn=term_turn,
                last_osc_status="working",
                idle_since=None,
                stall_auto_interrupted=True,
            )
        except Exception as exc:
            tick.errors.append(f"stall_interrupt:{run_id}:{readable_addr}: {exc}")

    if not can_notify_lead:
        return pending
    _emit_working_lead_notices(
        tick,
        run,
        live_term=live_term,
        term_turn=term_turn,
        report_msg=report_msg,
        terminal=terminal,
        bead_id=bead_id,
        bead_label=bead_label,
        run_loop_check=run_loop_check,
        eff_loop_count=eff_loop_count,
        sig=sig,
        new_streak=new_streak,
        get_tail=_get_tail,
        pending=pending,
    )
    return pending


def _evaluate_non_idle_policy(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    policy: dict[str, Any],
    term_status: str,
    term_turn: int,
    has_working_state: bool,
    reset_idle_turn: bool,
) -> float | None:
    run_id = run["id"]
    grace = bool(policy["grace_window"])
    activity_changed = (
        run.get("last_osc_status") not in policy["statuses"]
        or int(run.get("last_turn") or 0) != term_turn
        or (not run.get("idle_since") if grace else run.get("idle_since") is not None)
    )
    if activity_changed or has_working_state or reset_idle_turn:
        _reset_non_working_activity(
            tick,
            run_id,
            term_turn=term_turn,
            term_status=term_status,
            idle_since=tick.now_iso if grace else None,
            reset_idle_turn=reset_idle_turn,
        )
        if grace and activity_changed:
            return None

    elapsed = 0.0
    if grace:
        elapsed = (tick.now_dt - _parse_iso(str(run["idle_since"]))).total_seconds()
        if elapsed < tick.idle_watchdog_sec:
            return None

    if int(run.get(policy["notified_col"], -1)) >= term_turn or not _can_notify_lead(
        run, tick.hub_machine, tick.local_machine, index=tick.index, store=tick.store, active_runs=tick.all_active_runs
    ):
        return None
    return elapsed


def evaluate_run_watchdog(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    term_display: str,
) -> list[dict[str, Any]]:
    """Evaluate watchdog policies for one live running run and return pending claims."""
    term_status, term_turn, report_msg = extract_status(live_term)
    run_id = run["id"]
    if term_status == "working":
        return _evaluate_working_watchdog(
            tick,
            run,
            live_term=live_term,
            term_turn=term_turn,
            report_msg=report_msg,
            term_display=term_display,
        )

    if not term_status:
        return []

    has_working_state = _has_working_state(run)
    policy = next((p for p in _WATCHDOG_POLICIES if term_status in p["statuses"]), None)
    bead_id = str(run.get("bead_id") or "").strip()
    policy_applies = (
        tick.idle_watchdog_sec > 0
        and policy is not None
        and term_turn >= policy["min_turn"]
        and not (policy["require_bead"] and not bead_id)
    )
    is_idle_status = term_status in ("done", "idle")
    reset_idle_turn = (not is_idle_status) and int(run.get("notified_idle_turn", -1)) != -1
    if is_idle_status and tick.idle_watchdog_sec > 0:
        pending: list[dict[str, Any]] = []
        if policy_applies:
            assert policy is not None
            run, elapsed = evaluate_idle_policy(
                tick,
                run,
                live_term,
                policy=policy,
                term_display=term_display,
                term_status=term_status,
                term_turn=term_turn,
                has_working_state=has_working_state,
                bead_id=bead_id,
            )
            if elapsed is not None:
                idle_claim = _build_policy_claim(
                    tick,
                    run,
                    policy=policy,
                    term_display=term_display,
                    term_status=term_status,
                    term_turn=term_turn,
                    report_msg=report_msg,
                    bead_id=bead_id,
                    elapsed=elapsed,
                )
                if idle_claim is not None:
                    pending.append(idle_claim)
            silence_claim = evaluate_unanswered_lead_request_silence(
                tick,
                run,
                live_term,
                term_display=term_display,
                term_status=term_status,
                term_turn=term_turn,
            )
            if silence_claim is not None:
                pending.append(silence_claim)
            return pending

        run, suppressed_by_probe, eval_idle_since = sync_non_bead_idle_state(
            tick,
            run,
            live_term,
            term_display=term_display,
            term_status=term_status,
            term_turn=term_turn,
            has_working_state=has_working_state,
            reset_idle_turn=reset_idle_turn,
        )
        if not suppressed_by_probe:
            silence_claim = evaluate_unanswered_lead_request_silence(
                tick,
                run,
                live_term,
                term_display=term_display,
                term_status=term_status,
                term_turn=term_turn,
                idle_since_override=eval_idle_since,
                use_idle_since_override=True,
            )
            if silence_claim is not None:
                pending.append(silence_claim)
        return pending

    if not policy_applies:
        if has_working_state or reset_idle_turn:
            _reset_non_working_activity(
                tick,
                run_id,
                term_turn=term_turn,
                term_status=term_status,
                idle_since=run.get("idle_since"),
                reset_idle_turn=reset_idle_turn,
            )
        return []

    assert policy is not None
    elapsed = _evaluate_non_idle_policy(
        tick,
        run,
        policy=policy,
        term_status=term_status,
        term_turn=term_turn,
        has_working_state=has_working_state,
        reset_idle_turn=reset_idle_turn,
    )
    if elapsed is None:
        return []

    claim = _build_policy_claim(
        tick,
        run,
        policy=policy,
        term_display=term_display,
        term_status=term_status,
        term_turn=term_turn,
        report_msg=report_msg,
        bead_id=bead_id,
        elapsed=elapsed,
    )
    return [claim] if claim is not None else []


def _build_policy_claim(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    policy: dict[str, Any],
    term_display: str,
    term_status: str,
    term_turn: int,
    report_msg: str,
    bead_id: str,
    elapsed: float,
) -> dict[str, Any] | None:
    run_id = run["id"]
    agent = str(run.get("agent") or "worker")
    terminal = str(term_display or run.get("terminal") or "unknown")
    bead_label = f"bead {bead_id}" if bead_id else "ad-hoc run"
    readable_addr = _hub_readable_addr(run, term_display, tick.hub_machine, identity_ctx=tick.identity_ctx)
    tail = _capture_screen_tail(readable_addr, tick.hc_reader, hc_runner=tick.hc_runner)
    detail_suffix = _format_detail_suffix(tail, report_msg, include_report=bool(policy["include_report"]))

    body = policy["template"].format(
        agent=agent,
        terminal=terminal,
        turn=term_turn,
        status=term_status,
        bead_id=bead_id,
        bead_label=bead_label,
        elapsed_s=int(elapsed),
        detail_suffix=detail_suffix,
    )
    notice_kwargs = _lead_notice_for_tick(tick, run, body)
    if notice_kwargs is None:
        return None
    return {
        "claim_type": "run_notice",
        "run_id": run_id,
        "kind": policy["notice_kind"],
        "turn": term_turn,
        "body_text": body,
        "notice_kwargs": notice_kwargs,
        "alert_payload": {
            "type": policy["alert_type"],
            "run_id": run_id,
            "bead_id": bead_id,
            "agent": agent,
            "terminal": terminal,
            "turn": term_turn,
        },
    }


def _build_coalesced_watchdog_message(winning_notices: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not winning_notices:
        return None
    if len(winning_notices) == 1:
        return winning_notices[0]["notice_kwargs"]

    first_nk = winning_notices[0]["notice_kwargs"]
    bead_ids = {str(n["notice_kwargs"].get("bead_id") or "").strip() for n in winning_notices} - {""}
    run_ids = {str(n["notice_kwargs"].get("run_id") or "").strip() for n in winning_notices} - {""}
    projects = {str(n["notice_kwargs"].get("project") or "").strip() for n in winning_notices} - {""}
    lines: list[str] = []
    for n in winning_notices:
        bt = str(n.get("body_text") or "").strip().removeprefix("Watchdog: ")
        lines.append(f"- {bt}")
    body = f"[kind=report: terminal, do not reply with ack] Watchdog ({len(winning_notices)} alerts):\n" + "\n".join(
        lines
    )
    single_run = len(run_ids) == 1
    return {
        "from_addr": first_nk["from_addr"] if single_run else "watchdog",
        "to_addr": first_nk["to_addr"],
        "from_agent": first_nk["from_agent"] if single_run else "watchdog",
        "to_agent": first_nk["to_agent"],
        "project": next(iter(projects)) if len(projects) == 1 else "",
        "bead_id": next(iter(bead_ids)) if len(bead_ids) == 1 else "",
        "run_id": next(iter(run_ids)) if single_run else "",
        "kind": "report",
        "mode": "send",
        "status": str(first_nk.get("status") or "queued"),
        "body": body,
    }


def coalesce_and_dispatch_watchdog_notices(
    tick: ReconcileTick,
    *,
    apply_crash_side_effects: Callable[..., dict[str, Any]],
) -> None:
    """Group pending watchdog claims per lead terminal and dispatch one message per lead."""
    if not tick.pending_notices:
        return

    lead_groups: list[tuple[str, list[dict[str, Any]]]] = []
    for item in tick.pending_notices:
        to_addr = str(item["notice_kwargs"]["to_addr"])
        placed = False
        for group_addr, group_items in lead_groups:
            if to_addr == HUMAN_SENTINEL or group_addr == HUMAN_SENTINEL:
                if to_addr == group_addr:
                    group_items.append(item)
                    placed = True
                    break
            elif tick.index.same_terminal(group_addr, to_addr):
                group_items.append(item)
                placed = True
                break
        if not placed:
            lead_groups.append((to_addr, [item]))

    for lead_addr, group_items in lead_groups:
        try:
            claimed_results, msg = tick.store.claim_watchdog_batch(
                group_items,
                build_message=_build_coalesced_watchdog_message,
            )
        except Exception as exc:
            tick.errors.append(f"watchdog:{lead_addr}: {exc}")
            continue

        for entry in claimed_results:
            claim = entry["claim"]
            updated = entry["run"]
            claim_notice = bool(entry["claim_notice"])
            ctype = claim["claim_type"]
            if ctype in ("crash", "deferred_crash"):
                if claim_notice:
                    updated = apply_crash_side_effects(
                        tick,
                        updated,
                        addr_str=str(claim["addr_str"]),
                        code_str=str(claim["code_str"]),
                    )
                if ctype == "crash":
                    tick.exited_runs.append(updated)
            if claim_notice and msg is not None:
                alert = dict(claim["alert_payload"])
                alert["message_id"] = msg["id"]
                tick.watchdog_alerts.append(alert)


__all__ = [
    "_WATCHDOG_POLICIES",
    "ReconcileTick",
    "_bead_has_open_children",
    "_build_coalesced_watchdog_message",
    "_can_notify_lead",
    "_capture_screen_tail",
    "_evaluate_working_watchdog",
    "_format_detail_suffix",
    "_has_active_probe_work",
    "_hub_readable_addr",
    "_issue_has_open_children",
    "_lookup_terminal_activity",
    "_prepare_lead_watchdog_notice",
    "_screen_tail_signature",
    "coalesce_and_dispatch_watchdog_notices",
    "evaluate_run_watchdog",
]
