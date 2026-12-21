"""Pending question terminal-reply reconciliation, healing, triage side effects, and bd helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from herdr_team.core.errors import _Conflict
from herdr_team.core.time import _parse_iso
from herdr_team.hub._reconciler_exit_and_lead import (
    _SHELL_AGENTS,
    is_lead_target_live,
)
from herdr_team.hub._reconciler_exit_and_lead import (
    is_live_worker_terminal as _is_live_worker_terminal,
)
from herdr_team.hub._reconciler_watchdog import ReconcileTick
from herdr_team.identity import InvalidIdentityError
from herdr_team.terminals import extract_status

_CHAIN_DISPATCH_SINK: ContextVar[Callable[[str, dict[str, Any]], None] | None] = ContextVar(
    "herdr_chain_dispatch_sink",
    default=None,
)


@contextmanager
def bind_chain_dispatch_sink(sink: Callable[[str, dict[str, Any]], None] | None):
    """Temporarily bind an async chain recovery dispatcher for the current reconciler tick."""
    token = _CHAIN_DISPATCH_SINK.set(sink)
    try:
        yield
    finally:
        _CHAIN_DISPATCH_SINK.reset(token)


def _get_bd_issue_brief(bd_client: Any, bead_id: str) -> dict[str, Any] | None:
    """Fetch a bead issue dict without comments when bd_client supports get_issue."""
    get_issue = getattr(bd_client, "get_issue", None)
    if not callable(get_issue):
        return None
    try:
        issue = get_issue(bead_id, include_comments=False)
    except TypeError:
        issue = get_issue(bead_id)
    return issue if isinstance(issue, dict) else None


def _filter_removable_bd_labels(
    bd_client: Any,
    bead_id: str,
    candidates: Sequence[str],
    *,
    fallback: Sequence[str] | None = None,
) -> list[str]:
    """Return labels from `candidates` currently present on an open bead, or [] if closed."""
    issue = _get_bd_issue_brief(bd_client, bead_id)
    if issue is None:
        return list(candidates if fallback is None else fallback)
    if str(issue.get("status") or "").strip().lower() == "closed":
        return []
    present = set(issue.get("labels") or ())
    return [lbl for lbl in candidates if lbl in present]


def _is_delivered_after(delivered_at: str, created_at: str) -> bool:
    if not delivered_at or not created_at:
        return False
    try:
        return _parse_iso(delivered_at) > _parse_iso(created_at)
    except ValueError:
        return delivered_at > created_at


def _reconcile_pending_question_terminal_replies(tick: ReconcileTick) -> list[dict[str, Any]]:
    pending_qs = tick.store.list_questions(status="pending", limit=500)
    if not pending_qs:
        return []
    delivered_msgs = tick.store.list_delivered_messages_for_terminal_check(limit=500)
    obs_by_run: dict[str, dict[str, Any]] = {}
    for obs in tick.live_observations:
        rid = str((obs.get("run") or {}).get("id") or "").strip()
        if rid:
            obs_by_run[rid] = obs

    answered_in_terminal: list[dict[str, Any]] = []
    for q in pending_qs:
        if q.get("identity_state") == "unresolved":
            continue
        qid = str(q.get("id") or "").strip()
        if not qid:
            continue
        q_run_id = str(q.get("run_id") or "").strip()
        q_term = str(q.get("terminal") or "").strip()
        live_term: dict[str, Any] | None = None
        if q_run_id and q_run_id in obs_by_run:
            live_term = obs_by_run[q_run_id].get("live_term")
        elif q_term:
            try:
                live_term = tick.index.match(q_term, live_only=True, allow_name=False)
            except InvalidIdentityError:
                live_term = None
        if (
            live_term is None
            or live_term.get("state") != "live"
            or str(live_term.get("agent") or "").strip().lower() in _SHELL_AGENTS
        ):
            continue
        if tick.index._term_machine_id(live_term) not in tick.reconcilable_machines:
            continue

        q_created = str(q.get("created_at") or "").strip()
        live_term_addr = str(live_term.get("address") or "").strip()
        if delivered_msgs and q_created:
            has_hub_delivery = any(
                _is_delivered_after(d_at, q_created)
                and (
                    (q_term and tick.index.same_terminal(to_addr, q_term))
                    or (live_term_addr and tick.index.same_terminal(to_addr, live_term_addr))
                )
                for to_addr, d_at in delivered_msgs
            )
            if has_hub_delivery:
                continue

        t_status, t_turn, _ = extract_status(live_term)
        wait_turn = q.get("terminal_wait_turn")
        asked_turn = q.get("asked_turn")
        replied = False
        if wait_turn is None:
            if asked_turn is not None and t_turn >= int(asked_turn) + 2:
                replied = True
            elif t_status in ("done", "idle"):
                tick.store.mark_question_terminal_waiting(qid, wait_turn=t_turn)
        elif t_status == "working" or t_turn > int(wait_turn):
            replied = True

        if not replied:
            continue

        try:
            updated = tick.store.answer_question(
                qid,
                answer="(answered in terminal)",
                answer_source="terminal",
            )
        except _Conflict:
            continue
        except Exception as exc:
            tick.errors.append(f"question_terminal:{qid}: {exc}")
            continue
        if updated is None:
            continue
        answered_in_terminal.append(updated)
        bead_id = str(updated.get("bead_id") or "").strip()
        if tick.bd_client is not None and bead_id:
            try:
                if callable(getattr(tick.bd_client, "add_comment", None)):
                    tick.bd_client.add_comment(bead_id, f"[Answer {qid}] (answered in terminal)")
                if callable(getattr(tick.bd_client, "remove_label", None)):
                    labels_to_remove = _filter_removable_bd_labels(
                        tick.bd_client,
                        bead_id,
                        ("stage:needs-human", "needs-human"),
                    )
                    for lbl in labels_to_remove:
                        tick.bd_client.remove_label(bead_id, lbl)
            except Exception as exc:
                tick.errors.append(f"question_terminal_bd:{bead_id}: {exc}")
    return answered_in_terminal


def _heal_live_exited_runs(
    tick: ReconcileTick,
    exited_unreported: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    healed: list[dict[str, Any]] = []
    candidates = tick.store.list_exited_unreported_runs() if exited_unreported is None else exited_unreported
    for run in candidates:
        if run.get("identity_state") == "unresolved":
            continue
        if run.get("machine") not in tick.reconcilable_machines or not _is_live_worker_terminal(run, tick.index):
            continue
        had_reconciler_failed = bool(run.get("reconciler_added_failed"))
        updated = tick.store.heal_exited_run(run["id"], updated_at=tick.now_iso)
        if updated is not None:
            if (
                had_reconciler_failed
                and tick.bd_client is not None
                and run.get("bead_id")
                and callable(getattr(tick.bd_client, "remove_label", None))
            ):
                try:
                    labels_to_remove = _filter_removable_bd_labels(
                        tick.bd_client,
                        run["bead_id"],
                        ("stage:failed", "failed"),
                        fallback=("stage:failed",),
                    )
                    for lbl in labels_to_remove:
                        tick.bd_client.remove_label(run["bead_id"], lbl)
                except Exception as exc:
                    tick.errors.append(f"{run['bead_id']}: {exc}")
            healed.append(updated)
    return healed


def _process_exited_and_escalated_side_effects(
    tick: ReconcileTick,
    breaker_escalations: list[dict[str, Any]],
) -> None:
    from herdr_team.shepherd_copilot import maybe_triage_stalled_run

    def _lead_live(addr: str, lead_run: dict[str, Any] | None) -> bool:
        return is_lead_target_live(
            tick.store, addr, lead_run=lead_run, local_machine=tick.local_machine, index=tick.index
        )

    def _triage(target_run: dict[str, Any]) -> None:
        maybe_triage_stalled_run(
            tick.store,
            target_run,
            bd_client=tick.bd_client,
            hc_reader=tick.hc_reader,
            hub_machine=tick.hub_machine,
            identity_ctx=tick.identity_ctx,
            index=tick.index,
            lead_live_fn=_lead_live,
        )

    for exited_run in tick.exited_runs:
        _triage(exited_run)
        ex_rid = str(exited_run.get("id") or "").strip()
        ex_bid = str(exited_run.get("bead_id") or "").strip()
        if not ex_rid or not ex_bid:
            continue
        list_chain_runs_fn = getattr(tick.store, "list_active_chain_runs_for_bead", None)
        if not callable(list_chain_runs_fn):
            continue
        try:
            active_chains = list_chain_runs_fn(ex_bid)
        except Exception as exc:
            tick.errors.append(f"chain:{ex_rid}: {exc}")
            continue
        if not active_chains:
            continue
        from herdr_team.chains import advance_chain_run

        sink = _CHAIN_DISPATCH_SINK.get()
        for cr in active_chains:
            if str(cr.get("current_run_id") or "").strip() != ex_rid:
                continue
            try:
                advance_chain_run(
                    tick.store,
                    str(cr["id"]),
                    verdict="fail",
                    outcome="exited_unreported",
                    run_id=ex_rid,
                    note="Worker exited without calling team complete",
                    dispatch_next=True,
                    hc_runner=tick.hc_runner,
                    hub_machine=tick.hub_machine,
                    identity_ctx=tick.identity_ctx,
                    bd_client=tick.bd_client,
                    async_dispatcher=sink,
                )
            except Exception as exc:
                tick.errors.append(f"chain:{cr.get('id')}: {exc}")

    for esc in breaker_escalations:
        esc_rid = str(esc.get("run_id") or "").strip()
        if esc_rid and esc.get("stage") in ("notified", "interrupted", "released"):
            esc_run = tick.store.get_run(esc_rid)
            if esc_run is not None:
                _triage(esc_run)


__all__ = [
    "_filter_removable_bd_labels",
    "_get_bd_issue_brief",
    "_heal_live_exited_runs",
    "_is_delivered_after",
    "_process_exited_and_escalated_side_effects",
    "_reconcile_pending_question_terminal_replies",
    "bind_chain_dispatch_sink",
]
