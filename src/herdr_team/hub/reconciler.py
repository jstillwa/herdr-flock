"""Run reconciler and idle/blocked/crash lead watchdog."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from herdr_team.core.stage_labels import FAILED_LABELS, STAGE_FAILED
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.herdr import HcRunner
from herdr_team.hub._bd_ops import get_issue_brief
from herdr_team.hub._reconciler_bead_notices import (
    DEFAULT_BEAD_NOTICE_BATCH_SEC,
    DEFAULT_BEAD_NOTICE_POLL_INTERVAL_SEC,
    poll_and_notify_bead_notices,
)
from herdr_team.hub._reconciler_exit_and_lead import (
    is_live_worker_terminal as _is_live_worker_terminal,
)
from herdr_team.hub._reconciler_exit_and_lead import (
    was_stopped_by_exit_message,
)
from herdr_team.hub._reconciler_leases import process_leases_and_breakers
from herdr_team.hub._reconciler_post_merge import (
    DEFAULT_POST_MERGE_SCAN_INTERVAL_SEC,
    reconcile_closed_beads_post_merge,
)
from herdr_team.hub._reconciler_questions import (
    _heal_live_exited_runs,
    _process_exited_and_escalated_side_effects,
    _reconcile_pending_question_terminal_replies,
)
from herdr_team.hub._reconciler_starting import (
    adopt_starting_run_with_terminal,
    try_adopt_starting_run,
)
from herdr_team.hub._reconciler_watchdog import (
    ReconcileTick,
    _prepare_lead_watchdog_notice,
    coalesce_and_dispatch_watchdog_notices,
    evaluate_run_watchdog,
)
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.store_runs import DEFAULT_CRASH_REARM_COOLDOWN_SEC
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    validate_snapshot_envelope,
)
from herdr_team.terminals import SHELL_AGENTS, TerminalIndex, extract_status

DEFAULT_RUNNING_GRACE_SEC = 15.0


def _apply_crash_bead_side_effects(
    tick: ReconcileTick,
    updated: dict[str, Any],
    *,
    addr_str: str,
    code_str: str,
) -> dict[str, Any]:
    bead_id = str(updated.get("bead_id") or "")
    if tick.bd_client is None or not bead_id:
        return updated
    try:
        already_failed = False
        issue = get_issue_brief(tick.bd_client, bead_id)
        if issue is not None:
            if str(issue.get("status") or "").strip().lower() == "closed":
                return updated
            already_failed = any(lbl in FAILED_LABELS for lbl in (issue.get("labels") or ()))
        if not already_failed:
            tick.bd_client.add_label(bead_id, STAGE_FAILED)
            marked = tick.store.update_run(updated["id"], {"reconciler_added_failed": True})
            if marked is not None:
                updated = marked
        tick.bd_client.add_comment(
            bead_id,
            f"Worker terminal {addr_str} exited (code {code_str}) without calling team complete.",
        )
    except Exception as exc:
        tick.errors.append(f"{bead_id}: {exc}")
    return updated


def _record_live_observation(
    tick: ReconcileTick,
    run: dict[str, Any],
    live_term: dict[str, Any],
    *,
    term_display: str,
    prev_turn: int | None = None,
) -> None:
    t_status, t_turn, _ = extract_status(live_term)
    tick.live_observations.append(
        {
            "run": run,
            "live_term": live_term,
            "term_display": term_display,
            "term_status": t_status,
            "term_turn": t_turn,
            "prev_turn": int(run.get("last_turn") or 0) if prev_turn is None else prev_turn,
        }
    )


def _build_crash_notice(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    addr_str: str,
    code_str: str,
) -> tuple[str, dict[str, Any] | None]:
    agent = str(run.get("agent") or "worker")
    bead_id = str(run.get("bead_id") or "")
    bead_label = f"bead {bead_id}" if bead_id else "ad-hoc run"
    crash_body = (
        f"Watchdog: {agent} ({addr_str}) exited unexpectedly (code {code_str}) "
        f"on {bead_label} without calling team complete."
    )
    notice_kwargs = _prepare_lead_watchdog_notice(
        tick.store,
        run,
        crash_body,
        hub_machine=tick.hub_machine,
        local_machine=tick.local_machine,
        index=tick.index,
        active_runs=tick.all_active_runs,
    )
    return crash_body, notice_kwargs


def _enqueue_or_claim_crash(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    claim_type: str,
    addr_str: str,
    exit_code: int | None,
) -> None:
    run_id = run["id"]
    code_str = str(exit_code) if exit_code is not None else "unknown"
    crash_body, notice_kwargs = _build_crash_notice(tick, run, addr_str=addr_str, code_str=code_str)
    if notice_kwargs is None:
        try:
            if claim_type == "crash":
                res_tx = tick.store.transition_active_run_exited_with_notice(
                    run_id,
                    ended_at=tick.now_iso,
                    exit_code=exit_code,
                    notice_message=None,
                    crash_rearm_cooldown_sec=tick.crash_rearm_cooldown_sec,
                )
            else:
                res_tx = tick.store.claim_deferred_crash_notice(
                    run_id,
                    now_iso=tick.now_iso,
                    notice_message=None,
                    crash_rearm_cooldown_sec=tick.crash_rearm_cooldown_sec,
                )
        except Exception as exc:
            tick.errors.append(f"watchdog:{run_id}: {exc}")
            return
        if res_tx is None:
            return
        if claim_type == "crash":
            updated, claim_notice, _ = res_tx
            if claim_notice:
                updated = _apply_crash_bead_side_effects(tick, updated, addr_str=addr_str, code_str=code_str)
            tick.exited_runs.append(updated)
        else:
            updated, _ = res_tx
            _apply_crash_bead_side_effects(tick, updated, addr_str=addr_str, code_str=code_str)
        return

    extra: dict[str, Any] = (
        {"ended_at": tick.now_iso, "exit_code": exit_code} if claim_type == "crash" else {"now_iso": tick.now_iso}
    )
    tick.pending_notices.append(
        {
            "claim_type": claim_type,
            "run_id": run_id,
            **extra,
            "crash_rearm_cooldown_sec": tick.crash_rearm_cooldown_sec,
            "addr_str": addr_str,
            "code_str": code_str,
            "body_text": crash_body,
            "notice_kwargs": notice_kwargs,
            "alert_payload": {
                "type": "crash",
                "run_id": run_id,
                "bead_id": str(run.get("bead_id") or ""),
                "agent": str(run.get("agent") or "worker"),
                "terminal": addr_str,
            },
        }
    )


def _handle_crashed_active_run(
    tick: ReconcileTick,
    run: dict[str, Any],
    *,
    addr_str: str,
    exit_code: int | None,
) -> None:
    _enqueue_or_claim_crash(tick, run, claim_type="crash", addr_str=addr_str, exit_code=exit_code)


def _reconcile_active_run(tick: ReconcileTick, run: dict[str, Any]) -> int:
    run_id = run["id"]
    if run["status"] == "starting":
        handled, adopted_row = try_adopt_starting_run(
            tick.store,
            run,
            tick.index,
            now_iso=tick.now_iso,
            adopted_runs=tick.adopted_runs,
            errors=tick.errors,
        )
        if handled:
            if adopted_row is not None:
                try:
                    adopted_term = tick.index.find_for_run(adopted_row, live_only=True)
                except InvalidIdentityError:
                    adopted_term = None
                if adopted_term is not None:
                    _record_live_observation(
                        tick,
                        adopted_row,
                        adopted_term,
                        term_display=str(adopted_row.get("terminal") or adopted_term.get("address") or ""),
                    )
            return 1
        if (tick.now_dt - _parse_iso(run["started_at"])).total_seconds() <= tick.starting_timeout_sec:
            return 0

    try:
        matched = tick.index.find_for_run(run, live_only=False)
    except InvalidIdentityError as exc:
        tick.errors.append(f"identity:{run_id}: {exc}")
        return 1

    live_term: dict[str, Any] | None = None
    exited = False
    transient_exit = False
    killed_by_lead = False
    exit_code: int | None = None
    term_display = run["terminal"]

    if matched is None:
        exited = True
        transient_exit = True
    else:
        term_display = term_display or str(matched.get("address") or "")
        labels = matched.get("labels") or {}
        matched_run_id = str(labels.get("team.run") or "").strip() if isinstance(labels, dict) else ""
        if matched.get("state") == "finished":
            exited = True
            exit_code = matched.get("exit_code")
            killed_by_lead = str(matched.get("reason") or "").strip().lower() == "killed"
        elif str(matched.get("agent") or "").strip().lower() in SHELL_AGENTS or (
            matched_run_id and matched_run_id != run_id
        ):
            exited = True
            if str(matched.get("agent") or "").strip().lower() in SHELL_AGENTS:
                transient_exit = True
        else:
            live_term = matched

    if not exited:
        if run["status"] == "starting" and live_term is not None:
            adopted_row = adopt_starting_run_with_terminal(
                tick.store,
                run,
                live_term,
                tick.index,
                now_iso=tick.now_iso,
                adopted_runs=tick.adopted_runs,
                errors=tick.errors,
            )
            if adopted_row is not None:
                _record_live_observation(
                    tick,
                    adopted_row,
                    live_term,
                    term_display=term_display,
                    prev_turn=int(run.get("last_turn") or 0),
                )
            return 1
        if live_term is not None and run["status"] == "running":
            _record_live_observation(tick, run, live_term, term_display=term_display)
        if (
            live_term is not None
            and run["status"] == "running"
            and (
                tick.idle_watchdog_sec > 0
                or tick.working_watchdog_sec > 0
                or tick.lead_working_watchdog_sec > 0
                or tick.loop_watchdog_count > 0
                or tick.lead_loop_watchdog_count > 0
                or tick.stall_watchdog_sec > 0
            )
        ):
            try:
                pending = evaluate_run_watchdog(tick, run, live_term, term_display=term_display)
            except Exception as exc:
                tick.errors.append(f"watchdog:{run_id}: {exc}")
                pending = []
            if pending:
                tick.pending_notices.extend(pending)
        return 1

    if killed_by_lead or was_stopped_by_exit_message(tick.store, run, tick.index):
        stop_reason = "killed via hc kill" if killed_by_lead else "stopped via /exit"
        tick.store.stop_run(run_id, reason=stop_reason, exit_code=exit_code, ended_at=tick.now_iso)
        return 1

    if (
        run["status"] == "running"
        and transient_exit
        and tick.running_grace_sec > 0
        and (tick.now_dt - _parse_iso(run["started_at"])).total_seconds() <= tick.running_grace_sec
    ):
        return 1

    addr_str = term_display or str(run.get("terminal") or "") or "unknown"
    _handle_crashed_active_run(tick, run, addr_str=addr_str, exit_code=exit_code)
    return 1


def _reconcile_deferred_crashes(
    tick: ReconcileTick,
    exited_unreported: list[dict[str, Any]] | None = None,
) -> None:
    candidates = tick.store.list_exited_unreported_runs() if exited_unreported is None else exited_unreported
    for run in candidates:
        if run.get("identity_state") == "unresolved":
            continue
        if run.get("machine") not in tick.reconcilable_machines:
            continue
        if bool(run.get("crash_notified")) or not run.get("last_healed_at"):
            continue
        if _is_live_worker_terminal(run, tick.index):
            continue
        addr_str = str(run.get("terminal") or "") or "unknown"
        _enqueue_or_claim_crash(
            tick,
            run,
            claim_type="deferred_crash",
            addr_str=addr_str,
            exit_code=run.get("exit_code"),
        )


def _collect_healed_observations(tick: ReconcileTick, healed_runs: list[dict[str, Any]]) -> None:
    for healed_run in healed_runs:
        try:
            healed_term = tick.index.find_for_run(healed_run, live_only=True)
        except InvalidIdentityError:
            healed_term = None
        if healed_term is not None:
            _record_live_observation(
                tick,
                healed_run,
                healed_term,
                term_display=str(healed_run.get("terminal") or healed_term.get("address") or ""),
            )


def _build_reconcile_tick(
    store: HubStore,
    snapshot: dict[str, Any],
    *,
    bd_client: Any,
    hc_reader: Callable[[str], str] | None,
    hc_interrupter: Callable[[str], Any] | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
    activity_cache: dict[str, dict[str, Any]] | None,
    agent_roles: Mapping[str, str] | None,
    starting_timeout_sec: float,
    running_grace_sec: float,
    crash_rearm_cooldown_sec: float,
    now_dt: datetime,
) -> ReconcileTick:
    now_iso = _utc_iso(now_dt)
    index = TerminalIndex.from_snapshot(snapshot, hub_machine=hub_machine, identity_ctx=identity_ctx)
    complete_machines: set[str] | None = (
        set(snapshot["complete_machines"]) if isinstance(snapshot.get("complete_machines"), list) else None
    )
    reconcilable_machines = index.reconcilable_machines
    rt = store.read_runtime_settings()
    return ReconcileTick(
        store=store,
        index=index,
        hub_machine=hub_machine,
        local_machine=index.default_local,
        visible_machines=index.visible_machines,
        complete_machines=complete_machines,
        reconcilable_machines=reconcilable_machines,
        all_active_runs=store.list_active_runs(),
        now_dt=now_dt,
        now_iso=now_iso,
        idle_watchdog_sec=rt.idle_watchdog_sec,
        working_watchdog_sec=rt.working_watchdog_sec,
        lead_working_watchdog_sec=rt.lead_working_watchdog_sec,
        loop_watchdog_count=rt.loop_watchdog_count,
        lead_loop_watchdog_count=rt.lead_loop_watchdog_count,
        agent_roles=dict(agent_roles or {}),
        stall_watchdog_sec=rt.stall_watchdog_sec,
        stall_auto_interrupt=rt.stall_auto_interrupt,
        bead_lease_sec=rt.bead_lease_sec,
        breaker_interrupt_sec=rt.breaker_interrupt_sec,
        breaker_release_sec=rt.breaker_release_sec,
        starting_timeout_sec=starting_timeout_sec,
        running_grace_sec=running_grace_sec,
        crash_rearm_cooldown_sec=crash_rearm_cooldown_sec,
        lead_bead_notices=rt.lead_bead_notices,
        triage_escalate_after_sec=rt.triage_escalate_after_sec,
        bd_client=bd_client,
        hc_reader=hc_reader,
        hc_interrupter=hc_interrupter,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        identity_ctx=identity_ctx,
        activity_cache=activity_cache,
        repo_main_branches=rt.repo_main_branches,
    )


def reconcile_once(
    store: HubStore,
    snapshot: dict[str, Any],
    *,
    bd_client: Any = None,
    hc_reader: Callable[[str], str] | None = None,
    hc_interrupter: Callable[[str], Any] | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
    activity_cache: dict[str, dict[str, Any]] | None = None,
    agent_roles: Mapping[str, str] | None = None,
    starting_timeout_sec: float = 90.0,
    running_grace_sec: float = DEFAULT_RUNNING_GRACE_SEC,
    crash_rearm_cooldown_sec: float = DEFAULT_CRASH_REARM_COOLDOWN_SEC,
    bead_notice_batch_sec: float = DEFAULT_BEAD_NOTICE_BATCH_SEC,
    bead_notice_poll_interval_sec: float = DEFAULT_BEAD_NOTICE_POLL_INTERVAL_SEC,
    post_merge_interval_sec: float = DEFAULT_POST_MERGE_SCAN_INTERVAL_SEC,
    now: datetime | None = None,
    now_ts: datetime | None = None,
) -> dict[str, Any]:
    """Reconcile active runs against a single `hc ls --all --json` snapshot."""
    if strict_identity:
        if "identity_version" not in (snapshot if isinstance(snapshot, dict) else {}) and identity_ctx is not None:
            snapshot = identity_ctx.enrich_snapshot(snapshot)
        validate_snapshot_envelope(snapshot)
    elif not isinstance(snapshot, dict) or not isinstance(snapshot.get("terminals"), list):
        return {
            "checked": 0,
            "local_machine": (hub_machine or "local").strip() or "local",
            "visible_machines": [],
            "exited_unreported": [],
            "healed_runs": [],
            "adopted_runs": [],
            "watchdog_alerts": [],
            "leases_renewed": [],
            "leases_expired": [],
            "leases_released": [],
            "breaker_escalations": [],
            "questions_answered_in_terminal": [],
            "bead_notices": [],
            "post_merge_warnings": [],
            "errors": [],
        }

    tick = _build_reconcile_tick(
        store,
        snapshot,
        bd_client=bd_client,
        hc_reader=hc_reader,
        hc_interrupter=hc_interrupter,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
        activity_cache=activity_cache,
        agent_roles=agent_roles,
        starting_timeout_sec=starting_timeout_sec,
        running_grace_sec=running_grace_sec,
        crash_rearm_cooldown_sec=crash_rearm_cooldown_sec,
        now_dt=now_ts or now or _utc_now(),
    )

    active_runs = [
        r
        for r in tick.all_active_runs
        if r.get("identity_state", "canonical") == "canonical" and r["machine"] in tick.reconcilable_machines
    ]
    checked = 0
    for run in active_runs:
        checked += _reconcile_active_run(tick, run)

    exited_unreported = tick.store.list_exited_unreported_runs()
    healed_runs = _heal_live_exited_runs(tick, exited_unreported)
    healed_ids = {str(r.get("id") or "") for r in healed_runs}
    remaining_exited = [r for r in exited_unreported if str(r.get("id") or "") not in healed_ids]
    _reconcile_deferred_crashes(tick, remaining_exited)
    coalesce_and_dispatch_watchdog_notices(
        tick,
        apply_crash_side_effects=_apply_crash_bead_side_effects,
    )
    _collect_healed_observations(tick, healed_runs)

    leases_renewed, leases_expired, leases_released, breaker_escalations = process_leases_and_breakers(tick)
    questions_answered_in_terminal = _reconcile_pending_question_terminal_replies(tick)
    post_merge_warnings = reconcile_closed_beads_post_merge(
        tick,
        post_merge_interval_sec=post_merge_interval_sec,
    )
    _process_exited_and_escalated_side_effects(tick, breaker_escalations)
    try:
        from herdr_team._copilot_triage import escalate_overdue_triage_proposals

        escalate_overdue_triage_proposals(
            tick.store,
            now_dt=tick.now_dt,
            escalate_after_sec=tick.triage_escalate_after_sec,
            bd_client=tick.bd_client,
        )
    except Exception as exc:
        tick.errors.append(f"triage_escalate: {exc}")

    bead_notices: list[dict[str, Any]] = []
    try:
        bead_notices = poll_and_notify_bead_notices(
            tick.store,
            bd_client=tick.bd_client,
            all_active_runs=tick.all_active_runs,
            index=tick.index,
            hc_runner=tick.hc_runner,
            enabled=tick.lead_bead_notices,
            now_dt=tick.now_dt,
            batch_window_sec=bead_notice_batch_sec,
            poll_interval_sec=bead_notice_poll_interval_sec,
        )
    except Exception as exc:
        tick.errors.append(f"bead_notices: {exc}")

    return {
        "checked": checked,
        "local_machine": tick.local_machine,
        "visible_machines": sorted(tick.visible_machines),
        "exited_unreported": tick.exited_runs,
        "healed_runs": healed_runs,
        "adopted_runs": tick.adopted_runs,
        "watchdog_alerts": tick.watchdog_alerts,
        "leases_renewed": leases_renewed,
        "leases_expired": leases_expired,
        "leases_released": leases_released,
        "breaker_escalations": breaker_escalations,
        "questions_answered_in_terminal": questions_answered_in_terminal,
        "bead_notices": bead_notices,
        "post_merge_warnings": post_merge_warnings,
        "errors": tick.errors,
    }


__all__ = [
    "DEFAULT_RUNNING_GRACE_SEC",
    "ReconcileTick",
    "_reconcile_pending_question_terminal_replies",
    "reconcile_once",
]
