"""Lease renewal, expiry, and breaker escalation (notify -> interrupt -> release)."""

from __future__ import annotations

from typing import Any

from herdr_team.beads import BeadsError
from herdr_team.core.time import _parse_iso
from herdr_team.hub._reconciler_watchdog import (
    ReconcileTick,
    _bead_has_open_children,
    _can_notify_lead,
    _has_active_probe_work,
    _lookup_terminal_activity,
    _prepare_lead_watchdog_notice,
)
from herdr_team.hub._reconciler_watchdog_helpers import (
    _dispatch_hc_interrupt,
    _effective_loop_watchdog_count,
    _effective_working_watchdog_sec,
)
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    qualify_run_terminal,
)
from herdr_team.terminals import local_send_addr as terminal_local_send_addr


def _resolve_interrupt_target(
    run: dict[str, Any],
    term_display: str,
    hub_machine: str,
    *,
    identity_ctx: IdentityContext | None,
) -> str:
    addr = str(term_display or run.get("terminal") or "").strip()
    if not addr:
        return ""
    run_mach = str(run.get("machine") or "").strip()
    try:
        qualified = qualify_run_terminal(run_mach, addr, identity_ctx=identity_ctx)
    except InvalidIdentityError:
        return ""
    if identity_ctx is not None:
        try:
            return identity_ctx.route_for_terminal(qualified)
        except Exception:
            return ""
    if "/" in qualified:
        return terminal_local_send_addr(qualified, hub_machine)
    return qualified


def _free_bead_in_bd(
    bd_client: Any,
    bead_id: str,
    *,
    agent: str,
    clear_reconciler_failed: bool,
    comment: str,
    errors: list[str],
    store: Any = None,
    expected_assignee: str | None = None,
) -> None:
    if bd_client is None or not bead_id:
        return
    eff_expected = (agent if expected_assignee is None else expected_assignee).strip()
    try:
        if store is not None:
            current_lease = store.get_bead_lease(bead_id)
            if current_lease is not None and str(current_lease.get("status") or "") == "active":
                return
        issue: dict[str, Any] | None = None
        if callable(getattr(bd_client, "get_issue", None)):
            try:
                raw_issue = bd_client.get_issue(bead_id, include_comments=False)
            except TypeError:
                raw_issue = bd_client.get_issue(bead_id)
            if isinstance(raw_issue, dict):
                issue = raw_issue
        if issue is not None and str(issue.get("status") or "").strip().lower() == "closed":
            return
        issue_assignee = str(issue.get("assignee") or "").strip() if issue is not None else ""
        if eff_expected and issue_assignee and issue_assignee != eff_expected:
            return
        if not eff_expected and issue_assignee:
            return
        if callable(getattr(bd_client, "release_issue", None)):
            try:
                if eff_expected:
                    bd_client.release_issue(
                        bead_id,
                        expected_assignee=eff_expected,
                        force=False,
                    )
                else:
                    bd_client.release_issue(bead_id, force=False)
            except BeadsError as exc:
                if exc.status_code == 409:
                    return
                raise
        labels_present = set(issue.get("labels") or ()) if issue is not None else None
        if callable(getattr(bd_client, "remove_label", None)):
            if eff_expected and (labels_present is None or f"agent:{eff_expected}" in labels_present):
                bd_client.remove_label(bead_id, f"agent:{eff_expected}")
            if clear_reconciler_failed:
                for lbl in ("stage:failed", "failed"):
                    if labels_present is None or lbl in labels_present:
                        bd_client.remove_label(bead_id, lbl)
        if comment and callable(getattr(bd_client, "add_comment", None)):
            bd_client.add_comment(bead_id, comment)
    except Exception as exc:
        errors.append(f"lease_bd:{bead_id}: {exc}")


def _detect_active_breaker(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    term_display: str,
    term_status: str,
    term_turn: int,
) -> str:
    """Return active breaker reason ('loop'|'working'|'error'|'blocked'|'idle') or ''."""
    can_notify = _can_notify_lead(
        run,
        tick.hub_machine,
        tick.local_machine,
        index=tick.index,
        store=tick.store,
        active_runs=tick.all_active_runs,
    )
    if term_status == "working":
        if bool(run.get("loop_notified")):
            return "loop"
        if bool(run.get("working_notified")):
            return "working"
        if not can_notify:
            eff_loop_count = _effective_loop_watchdog_count(tick, run, live_term)
            if eff_loop_count > 0 and int(run.get("screen_sig_streak") or 0) >= eff_loop_count:
                return "loop"
            eff_working_watchdog_sec = _effective_working_watchdog_sec(tick, run, live_term)
            if eff_working_watchdog_sec > 0 and run.get("working_since"):
                elapsed = (tick.now_dt - _parse_iso(str(run["working_since"]))).total_seconds()
                if elapsed >= eff_working_watchdog_sec:
                    return "working"
        return ""

    if term_status == "error":
        if int(run.get("notified_error_turn", -1)) >= term_turn:
            return "error"
        if tick.idle_watchdog_sec > 0 and not can_notify:
            return "error"
        return ""

    if term_status == "blocked":
        if int(run.get("notified_blocked_turn", -1)) >= term_turn:
            return "blocked"
        if tick.idle_watchdog_sec > 0 and run.get("idle_since") and not can_notify:
            elapsed = (tick.now_dt - _parse_iso(str(run["idle_since"]))).total_seconds()
            if elapsed >= tick.idle_watchdog_sec:
                return "blocked"
        return ""

    if term_status in ("done", "idle"):
        if int(run.get("notified_idle_turn", -1)) >= 0:
            return "idle"
        bead_id = str(run.get("bead_id") or "").strip()
        if tick.idle_watchdog_sec > 0 and term_turn >= 1 and bead_id and run.get("idle_since") and not can_notify:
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
            if not suppressed:
                elapsed = (tick.now_dt - _parse_iso(str(run["idle_since"]))).total_seconds()
                if elapsed >= tick.idle_watchdog_sec:
                    return "idle"
    return ""


def _is_still_in_breaker_condition(
    run: dict[str, Any],
    term_status: str,
    breaker_reason: str,
    *,
    term_turn: int = 0,
    prev_turn: int = 0,
    eff_loop_count: int = 0,
    can_notify: bool = True,
) -> bool:
    reason = (breaker_reason or "").strip()
    if reason == "working":
        return term_status == "working" and term_turn <= prev_turn
    if reason == "loop":
        if term_status != "working":
            return False
        if bool(run.get("loop_notified")):
            return True
        return not can_notify and eff_loop_count > 0 and int(run.get("screen_sig_streak") or 0) >= eff_loop_count
    if reason == "idle":
        return term_status in ("done", "idle")
    if reason == "blocked":
        return term_status == "blocked"
    if reason == "error":
        return term_status == "error"
    return False


def _send_breaker_interrupt(
    tick: ReconcileTick,
    run: dict[str, Any],
    term_display: str,
) -> bool:
    routed_addr = _resolve_interrupt_target(
        run,
        term_display,
        tick.hub_machine,
        identity_ctx=tick.index.identity_ctx,
    )
    if not routed_addr:
        addr = str(term_display or run.get("terminal") or "").strip() or "unknown"
        tick.errors.append(f"breaker_interrupt:{run.get('id')}:{addr}: unroutable_terminal")
        return False
    return _dispatch_hc_interrupt(
        tick,
        routed_addr,
        error_prefix="breaker_interrupt",
        run_id=str(run.get("id") or ""),
    )


def _renew_queued_leases_for_run(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    term_display: str,
    leases_renewed: list[str],
) -> None:
    run_id = str(run["id"])
    primary_bead = str(run.get("bead_id") or "").strip()
    active_leases = tick.store.list_bead_leases(status="active", run_id=run_id, limit=100)
    if not active_leases:
        return
    pending_beads = tick.store.list_pending_dispatch_beads_for_run(run_id)
    for lease in active_leases:
        l_bead = str(lease.get("bead_id") or "").strip()
        if not l_bead or l_bead == primary_bead:
            continue
        if l_bead in pending_beads and lease.get("escalation_stage") == "none":
            code, _ = tick.store.renew_bead_lease(
                l_bead,
                run_id=run_id,
                terminal=term_display or str(run.get("terminal") or ""),
                now_ts=tick.now_dt,
            )
            if code == 200:
                leases_renewed.append(l_bead)


def _prepare_lease_notice(tick: ReconcileTick, run: dict[str, Any], body: str) -> dict[str, Any] | None:
    return _prepare_lead_watchdog_notice(
        tick.store,
        run,
        body,
        hub_machine=tick.hub_machine,
        local_machine=tick.local_machine,
        index=tick.index,
        active_runs=tick.all_active_runs,
    )


def _step_breaker_notified(
    tick: ReconcileTick,
    fresh_run: dict[str, Any],
    lease: dict[str, Any],
    *,
    bead_id: str,
    term_display: str,
    breaker_escalations: list[dict[str, Any]],
) -> None:
    run_id = str(fresh_run["id"])
    raw_agent = str(fresh_run.get("agent") or lease.get("agent") or "").strip()
    agent = raw_agent or "worker"
    addr_str = term_display or str(fresh_run.get("terminal") or "") or "unknown"
    breaker_reason = str(lease.get("breaker_reason") or "")
    tick.store.renew_bead_lease(
        bead_id,
        run_id=run_id,
        machine=str(fresh_run.get("machine") or ""),
        terminal=term_display,
        now_ts=tick.now_dt,
    )
    esc_at = lease.get("escalated_at")
    if tick.breaker_interrupt_sec <= 0 or not esc_at:
        return
    elapsed = (tick.now_dt - _parse_iso(str(esc_at))).total_seconds()
    if elapsed < tick.breaker_interrupt_sec:
        return
    if not _send_breaker_interrupt(tick, fresh_run, term_display):
        return
    notice_body = (
        f"Breaker escalated to INTERRUPT for {agent} ({addr_str}) on bead {bead_id} "
        f"(reason={breaker_reason}, {int(elapsed)}s after notify)."
    )
    esc = tick.store.escalate_bead_lease(
        bead_id,
        run_id=run_id,
        stage="interrupted",
        breaker_reason=breaker_reason,
        notice_message=_prepare_lease_notice(tick, fresh_run, notice_body),
        now_ts=tick.now_dt,
    )
    if esc is not None:
        _, msg = esc
        breaker_escalations.append(
            {
                "stage": "interrupted",
                "bead_id": bead_id,
                "agent": agent,
                "run_id": run_id,
                "terminal": addr_str,
                "reason": breaker_reason,
                "message_id": msg["id"] if msg is not None else "",
            }
        )


def _step_breaker_interrupted(
    tick: ReconcileTick,
    fresh_run: dict[str, Any],
    lease: dict[str, Any],
    *,
    bead_id: str,
    term_display: str,
    leases_released: list[dict[str, Any]],
    breaker_escalations: list[dict[str, Any]],
) -> None:
    run_id = str(fresh_run["id"])
    raw_agent = str(fresh_run.get("agent") or lease.get("agent") or "").strip()
    agent = raw_agent or "worker"
    addr_str = term_display or str(fresh_run.get("terminal") or "") or "unknown"
    breaker_reason = str(lease.get("breaker_reason") or "")
    tick.store.renew_bead_lease(
        bead_id,
        run_id=run_id,
        machine=str(fresh_run.get("machine") or ""),
        terminal=term_display,
        now_ts=tick.now_dt,
    )
    int_at = lease.get("interrupt_sent_at")
    if tick.breaker_release_sec <= 0 or not int_at:
        return
    elapsed = (tick.now_dt - _parse_iso(str(int_at))).total_seconds()
    if elapsed < tick.breaker_release_sec:
        return
    notice_body = (
        f"Breaker escalated to RELEASE for {agent} ({addr_str}) on bead {bead_id} "
        f"(reason={breaker_reason}, {int(elapsed)}s after interrupt): "
        "bead freed automatically."
    )
    rel = tick.store.release_expired_or_breaker_lease(
        bead_id,
        run_id=run_id,
        status="released",
        reason=f"breaker:{breaker_reason}",
        expected_stage="interrupted",
        notice_message=_prepare_lease_notice(tick, fresh_run, notice_body),
        now_ts=tick.now_dt,
    )
    if rel is None:
        return
    rel_lease, _, msg = rel
    _free_bead_in_bd(
        tick.bd_client,
        bead_id,
        agent=agent,
        expected_assignee=raw_agent,
        store=tick.store,
        clear_reconciler_failed=bool(fresh_run.get("reconciler_added_failed")),
        comment=(
            f"Ownership lease released automatically by breaker escalation ({breaker_reason}) from {agent} ({run_id})."
        ),
        errors=tick.errors,
    )
    leases_released.append(rel_lease)
    breaker_escalations.append(
        {
            "stage": "released",
            "bead_id": bead_id,
            "agent": agent,
            "run_id": run_id,
            "terminal": addr_str,
            "reason": breaker_reason,
            "message_id": msg["id"] if msg is not None else "",
        }
    )


def _step_breaker_none(
    tick: ReconcileTick,
    fresh_run: dict[str, Any],
    lease: dict[str, Any],
    *,
    live_term: dict[str, Any],
    term_display: str,
    term_status: str,
    term_turn: int,
    prev_turn: int,
    leases_renewed: list[str],
    breaker_escalations: list[dict[str, Any]],
) -> None:
    run_id = str(fresh_run["id"])
    bead_id = str(fresh_run.get("bead_id") or "").strip()
    agent = str(fresh_run.get("agent") or lease.get("agent") or "worker")
    addr_str = term_display or str(fresh_run.get("terminal") or "") or "unknown"
    active_breaker = _detect_active_breaker(
        tick,
        fresh_run,
        live_term,
        term_display=term_display,
        term_status=term_status,
        term_turn=term_turn,
    )
    if (
        active_breaker
        and tick.breaker_interrupt_sec > 0
        and not (active_breaker == "working" and term_turn > prev_turn)
    ):
        tick.store.renew_bead_lease(
            bead_id,
            run_id=run_id,
            machine=str(fresh_run.get("machine") or ""),
            terminal=term_display,
            now_ts=tick.now_dt,
        )
        esc = tick.store.escalate_bead_lease(
            bead_id,
            run_id=run_id,
            stage="notified",
            breaker_reason=active_breaker,
            now_ts=tick.now_dt,
        )
        if esc is not None:
            breaker_escalations.append(
                {
                    "stage": "notified",
                    "bead_id": bead_id,
                    "agent": agent,
                    "run_id": run_id,
                    "terminal": addr_str,
                    "reason": active_breaker,
                }
            )
        return
    code, _ = tick.store.renew_bead_lease(
        bead_id,
        run_id=run_id,
        machine=str(fresh_run.get("machine") or ""),
        terminal=term_display,
        now_ts=tick.now_dt,
    )
    if code == 200:
        leases_renewed.append(bead_id)


def _process_live_observation_lease(
    tick: ReconcileTick,
    obs: dict[str, Any],
    *,
    leases_renewed: list[str],
    leases_released: list[dict[str, Any]],
    breaker_escalations: list[dict[str, Any]],
) -> None:
    run_id = str(obs["run"]["id"])
    fresh_run = tick.store.get_run(run_id) or obs["run"]
    if fresh_run.get("status") not in ("starting", "running"):
        return
    term_display = str(obs["term_display"] or fresh_run.get("terminal") or "")
    term_status = str(obs["term_status"] or "")
    term_turn = int(obs["term_turn"] or 0)
    prev_turn = int(obs.get("prev_turn") if obs.get("prev_turn") is not None else term_turn)
    live_term = obs["live_term"]

    _renew_queued_leases_for_run(
        tick,
        fresh_run,
        term_display=term_display,
        leases_renewed=leases_renewed,
    )

    bead_id = str(fresh_run.get("bead_id") or "").strip()
    if not bead_id:
        return

    lease = tick.store.get_bead_lease(bead_id)
    if lease is None:
        if fresh_run.get("status") == "running":
            code, _ = tick.store.renew_bead_lease(
                bead_id,
                run_id=run_id,
                agent=str(fresh_run.get("agent") or ""),
                machine=str(fresh_run.get("machine") or ""),
                terminal=term_display,
                create_missing=True,
                now_ts=tick.now_dt,
            )
            if code == 200:
                leases_renewed.append(bead_id)
        return

    if lease.get("status") != "active" or str(lease.get("run_id") or "") != run_id:
        return

    if fresh_run.get("status") == "starting":
        code, _ = tick.store.renew_bead_lease(
            bead_id,
            run_id=run_id,
            terminal=term_display,
            now_ts=tick.now_dt,
        )
        if code == 200:
            leases_renewed.append(bead_id)
        return

    stage = str(lease.get("escalation_stage") or "none")
    breaker_reason = str(lease.get("breaker_reason") or "")

    if stage == "none":
        _step_breaker_none(
            tick,
            fresh_run,
            lease,
            live_term=live_term,
            term_display=term_display,
            term_status=term_status,
            term_turn=term_turn,
            prev_turn=prev_turn,
            leases_renewed=leases_renewed,
            breaker_escalations=breaker_escalations,
        )
        return

    can_notify = True
    eff_loop_count = 0
    if breaker_reason == "loop":
        can_notify = _can_notify_lead(
            fresh_run,
            tick.hub_machine,
            tick.local_machine,
            index=tick.index,
            store=tick.store,
            active_runs=tick.all_active_runs,
        )
        eff_loop_count = _effective_loop_watchdog_count(tick, fresh_run, live_term)
    still_stuck = tick.breaker_interrupt_sec > 0 and _is_still_in_breaker_condition(
        fresh_run,
        term_status,
        breaker_reason,
        term_turn=term_turn,
        prev_turn=prev_turn,
        eff_loop_count=eff_loop_count,
        can_notify=can_notify,
    )
    if not still_stuck:
        tick.store.escalate_bead_lease(
            bead_id,
            run_id=run_id,
            stage="none",
            now_ts=tick.now_dt,
        )
        code, _ = tick.store.renew_bead_lease(
            bead_id,
            run_id=run_id,
            machine=str(fresh_run.get("machine") or ""),
            terminal=term_display,
            now_ts=tick.now_dt,
        )
        if code == 200:
            leases_renewed.append(bead_id)
        return

    if stage == "notified":
        _step_breaker_notified(
            tick,
            fresh_run,
            lease,
            bead_id=bead_id,
            term_display=term_display,
            breaker_escalations=breaker_escalations,
        )
    elif stage == "interrupted":
        _step_breaker_interrupted(
            tick,
            fresh_run,
            lease,
            bead_id=bead_id,
            term_display=term_display,
            leases_released=leases_released,
            breaker_escalations=breaker_escalations,
        )


def _expire_stale_leases(
    tick: ReconcileTick,
    *,
    leases_expired: list[dict[str, Any]],
    leases_released: list[dict[str, Any]],
) -> None:
    if tick.bead_lease_sec <= 0:
        return
    for exp_lease in tick.store.list_expired_bead_leases(now_ts=tick.now_dt):
        bead_id = str(exp_lease.get("bead_id") or "").strip()
        run_id = str(exp_lease.get("run_id") or "").strip()
        raw_agent = str(exp_lease.get("agent") or "").strip()
        agent = raw_agent or "worker"
        addr_str = str(exp_lease.get("terminal") or "") or "unknown"
        bound_run = tick.store.get_run(run_id) if run_id else None
        # An unobserved machine (asleep, hc disconnected) cannot renew; do not free live work.
        if (
            bound_run is not None
            and bound_run.get("status") in ("starting", "running")
            and str(bound_run.get("machine") or "") not in tick.reconcilable_machines
        ):
            continue
        notice_kwargs = None
        if bound_run is not None:
            notice_body = (
                f"Watchdog: ownership lease expired for {agent} ({addr_str}) "
                f"on bead {bead_id}: bead freed automatically."
            )
            notice_kwargs = _prepare_lease_notice(tick, bound_run, notice_body)
        rel = tick.store.release_expired_or_breaker_lease(
            bead_id,
            run_id=run_id,
            status="expired",
            reason="lease_expired",
            notice_message=notice_kwargs,
            now_ts=tick.now_dt,
        )
        if rel is not None:
            rel_lease, _, _ = rel
            _free_bead_in_bd(
                tick.bd_client,
                bead_id,
                agent=agent,
                expected_assignee=raw_agent,
                store=tick.store,
                clear_reconciler_failed=bool(bound_run and bound_run.get("reconciler_added_failed")),
                comment=(f"Ownership lease expired for {agent} ({run_id or 'untracked'}); bead freed automatically."),
                errors=tick.errors,
            )
            leases_expired.append(rel_lease)
            leases_released.append(rel_lease)


def process_leases_and_breakers(
    tick: ReconcileTick,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Renew live leases, step breaker escalations, and expire stale leases."""
    leases_renewed: list[str] = []
    leases_expired: list[dict[str, Any]] = []
    leases_released: list[dict[str, Any]] = []
    breaker_escalations: list[dict[str, Any]] = []

    for obs in tick.live_observations:
        _process_live_observation_lease(
            tick,
            obs,
            leases_renewed=leases_renewed,
            leases_released=leases_released,
            breaker_escalations=breaker_escalations,
        )

    _expire_stale_leases(
        tick,
        leases_expired=leases_expired,
        leases_released=leases_released,
    )

    return leases_renewed, leases_expired, leases_released, breaker_escalations
