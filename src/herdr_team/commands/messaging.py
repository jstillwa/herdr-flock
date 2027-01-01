"""Messaging, question, and answer commands (`send`, `ask`, `answer`)."""

from __future__ import annotations

import argparse
import os
import re
from typing import Any

from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._common import (
    STAGE_NEEDS_HUMAN,
    CallerTerminalContext,
    CliContext,
    CliError,
    _print_output,
    _resolve_active_run,
    _resolve_caller_terminal_context,
    _resolve_message_metadata,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._messaging_questions import (
    _ack_answer_message,
    answer_question,
    ask_question,
)
from herdr_team.delivery import build_hub_client_refresh_callbacks, send_with_client_refresh
from herdr_team.herdr import HcRunner, hc_ls, hc_send
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    IdentityContext,
    IdentityError,
    TargetUnresolvedError,
    discover_identity_context,
)
from herdr_team.protocol_refresh import should_skip_refresh
from herdr_team.terminals import TerminalIndex, has_pending_message_for_recipient

_QUEUEABLE_SEND_KINDS = frozenset(
    {
        "status_mismatch",
        "blocked",
        "busy",
        "draft_in_progress",
        "unfinished_draft",
    }
)
_EXCLUDED_SEND_KINDS = frozenset({"not_found", "terminal_not_found", "no_terminal", "exited", "finished"})
_EXCLUDED_SEND_RE = re.compile(r"\b(?:not_found|not found|no terminal|exited|finished)\b")
_QUEUEABLE_SEND_SUBSTRINGS = (
    "status_mismatch",
    "not idle",
    "is blocked",
    "blocked",
    "busy",
    "unfinished draft",
    "draft",
)


def _snapshot_terminal_status(
    snapshot: dict[str, Any],
    target: str,
    *,
    local_machine_hint: str = "",
    identity_ctx: IdentityContext | None = None,
) -> str | None:
    return TerminalIndex.from_snapshot(
        snapshot,
        local_machine_hint=local_machine_hint,
        identity_ctx=identity_ctx,
    ).status_of(target, live_only=True)


def _target_terminal_status(
    target: str,
    hc_runner: HcRunner | None = None,
    *,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
) -> str | None:
    try:
        id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
        snapshot = hc_ls(all_terminals=True, runner=hc_runner)
    except Exception:
        return None
    return _snapshot_terminal_status(
        snapshot,
        target,
        local_machine_hint=hub_machine,
        identity_ctx=id_ctx,
    )


def _is_queueable_send_error(send_res: dict[str, Any]) -> bool:
    if not isinstance(send_res, dict):
        return False
    kind = str(send_res.get("kind") or "").strip().lower()
    msg = str(send_res.get("message") or send_res.get("detail") or "").strip().lower()
    if kind in _EXCLUDED_SEND_KINDS:
        return False
    if _EXCLUDED_SEND_RE.search(msg):
        return False
    if kind in _QUEUEABLE_SEND_KINDS:
        return True
    return any(tok in msg for tok in _QUEUEABLE_SEND_SUBSTRINGS)


def _resolve_send_target_with_index(
    target: str,
    *,
    hub_client: HubClient,
    resolved_run: dict[str, Any] | None = None,
    project: str = "",
    hc_runner: HcRunner | None = None,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
    index: TerminalIndex | None = None,
    caller_parent: str = "",
    caller_cwd: str = "",
) -> tuple[str, str, TerminalIndex | None]:
    clean_target = (target or "").strip()
    if not clean_target:
        raise TargetUnresolvedError("Target terminal cannot be empty")
    if clean_target == HUMAN_SENTINEL:
        return clean_target, clean_target, None

    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    eff_index = index
    if eff_index is None:
        try:
            snapshot = hc_ls(all_terminals=True, runner=hc_runner)
        except Exception as exc:
            raise CliError(
                f"Cannot resolve target '{clean_target}': hc snapshot failed ({exc})",
                payload={"error": "indeterminate_snapshot", "target": clean_target, "detail": str(exc)},
            ) from exc
        eff_index = TerminalIndex.from_snapshot(
            snapshot,
            local_machine_hint=hub_machine,
            hub_machine=hub_machine,
            identity_ctx=id_ctx,
        )

    eff_project = (
        (project or "").strip()
        or str((resolved_run or {}).get("project") or "").strip()
        or os.environ.get("TEAM_PROJECT", "").strip()
    )
    resolved, canonical = eff_index.resolve_target(
        clean_target,
        project=eff_project,
        resolved_run=resolved_run,
        lead_env=os.environ.get("TEAM_LEAD_ADDR", ""),
        hub_client=hub_client,
        caller_parent=caller_parent,
        caller_cwd=caller_cwd,
    )
    return resolved, canonical, eff_index


def _resolve_send_target(
    target: str,
    *,
    hub_client: HubClient,
    resolved_run: dict[str, Any] | None = None,
    project: str = "",
    hc_runner: HcRunner | None = None,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
) -> tuple[str, str]:
    resolved, canonical, _ = _resolve_send_target_with_index(
        target,
        hub_client=hub_client,
        resolved_run=resolved_run,
        project=project,
        hc_runner=hc_runner,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
    )
    return resolved, canonical


def _label_needs_human_best_effort(bd_client: Any, bead_id: str) -> tuple[bool, str]:
    if bd_client is None or not bead_id:
        return False, ("bd_client unavailable" if bead_id else "")
    try:
        bd_client.add_label(bead_id, STAGE_NEEDS_HUMAN)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _raise_max_hops_exceeded(bd_client: Any, *, run_id: str, bead_id: str) -> Any:
    labeled, label_err = _label_needs_human_best_effort(bd_client, bead_id)
    if labeled:
        msg = f"Advisory max_hops exceeded; labeled bead {STAGE_NEEDS_HUMAN}"
    elif label_err:
        msg = f"Advisory max_hops exceeded; failed to label bead {STAGE_NEEDS_HUMAN} ({label_err})"
    else:
        msg = "Advisory max_hops exceeded"
    payload: dict[str, Any] = {
        "error": "max_hops_exceeded",
        "run_id": run_id,
        "bead_id": bead_id,
        "labeled_needs_human": labeled,
    }
    if label_err:
        payload["label_error"] = label_err
    raise CliError(msg, payload=payload)


def _resolve_target_run_for_send(
    *,
    hub_client: HubClient,
    canonical_to_addr: str,
    target_index: TerminalIndex | None,
    resolved_run: dict[str, Any] | None,
    hub_machine: str,
    identity_ctx: IdentityContext,
) -> dict[str, Any] | None:
    if not canonical_to_addr or canonical_to_addr == HUMAN_SENTINEL:
        return None
    idx = target_index or TerminalIndex.from_snapshot(
        {}, local_machine_hint=hub_machine, hub_machine=hub_machine, identity_ctx=identity_ctx
    )
    active_runs = list(idx.active_runs) if idx.active_runs else []
    if not active_runs:
        try:
            active_runs = list(hub_client.list_runs(status="running", limit=200) or []) + list(
                hub_client.list_runs(status="starting", limit=200) or []
            )
        except Exception:
            return None
    matched = idx.match_run(canonical_to_addr, runs=active_runs) if active_runs else None
    if matched is None and resolved_run is not None and resolved_run.get("status") in ("starting", "running"):
        matched = idx.match_run(canonical_to_addr, runs=[resolved_run])
    return matched


def _send_idle_or_done(
    body: str,
    *,
    resolved_target: str,
    canonical_to_addr: str,
    hc_runner: HcRunner | None,
    hub_machine: str,
    caller_ctx: IdentityContext,
) -> tuple[bool, dict[str, Any]]:
    ok, send_res = hc_send(resolved_target, body, if_status="idle", runner=hc_runner)
    if not ok and send_res.get("kind") == "status_mismatch":
        err_msg_lower = str(send_res.get("message") or send_res.get("detail") or "").lower()
        is_blocked_or_draft = "blocked" in err_msg_lower or "unfinished draft" in err_msg_lower
        is_done = "is done, not idle" in err_msg_lower
        if not is_done and not is_blocked_or_draft:
            is_done = (
                _target_terminal_status(
                    canonical_to_addr, hc_runner=hc_runner, hub_machine=hub_machine, identity_ctx=caller_ctx
                )
                == "done"
            )
        if is_done:
            ok, send_res = hc_send(resolved_target, body, if_status=None, runner=hc_runner)
    return ok, send_res


def _recipient_has_pending_messages(
    *,
    hub_client: HubClient,
    index: TerminalIndex | None,
    canonical_to: str,
    resolved_target: str,
    logged_to_addr: str,
    resolved_run: dict[str, Any] | None,
    hub_machine: str,
) -> bool:
    list_fn = getattr(hub_client, "list_messages", None)
    if not callable(list_fn):
        return False
    addrs = list(dict.fromkeys(a for a in (canonical_to, logged_to_addr, resolved_target) if str(a or "").strip()))
    pending: list[dict[str, Any]] = []
    for st in ("queued", "delivering"):
        for addr in addrs:
            pending.extend(list_fn(status=st, to_addr=addr, limit=1, order="asc") or [])
    if not pending:
        return False
    eff_index = index or TerminalIndex.from_snapshot(
        {},
        local_machine_hint=hub_machine,
        hub_machine=hub_machine,
    )
    active_runs = eff_index.active_runs or ([resolved_run] if resolved_run else [])
    return has_pending_message_for_recipient(
        pending,
        eff_index,
        canonical_to=canonical_to,
        aliases=(resolved_target, logged_to_addr),
        active_runs=active_runs,
        hub_machine=hub_machine,
    )


def _prepare_send_context(
    *,
    target: str,
    from_addr: str | None,
    run_id: str,
    bead_id: str,
    project: str,
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    hub_machine: str,
    caller_ctx: IdentityContext,
) -> tuple[str, dict[str, Any] | None, str, str, str, str, str, TerminalIndex | None, str]:
    raw_sender = (from_addr or os.environ.get("HC_TERMINAL_ID") or HUMAN_SENTINEL).strip()
    is_terminal_sender = raw_sender != HUMAN_SENTINEL and raw_sender not in SERVICE_SENDERS
    sender = raw_sender if not is_terminal_sender else caller_ctx.normalize_terminal(raw_sender)
    resolved_run = _resolve_active_run(
        hub_client,
        run_id=run_id or os.environ.get("TEAM_RUN_ID", "").strip() or None,
        bead_id=bead_id or None,
    )
    caller_info = CallerTerminalContext()
    if resolved_run is None and is_terminal_sender:
        caller_info = _resolve_caller_terminal_context(
            sender=sender,
            hub_client=hub_client,
            caller_ctx=caller_ctx,
            hc_runner=hc_runner,
            hub_machine=hub_machine,
        )
        resolved_run = caller_info.run
    effective_run_id = str(resolved_run["id"]) if resolved_run else (run_id or "")
    effective_bead_id = bead_id or (str(resolved_run["bead_id"]) if resolved_run else "")
    eff_project = (
        (project or "").strip()
        or str((resolved_run or {}).get("project") or "").strip()
        or caller_info.caller_project
        or os.environ.get("TEAM_PROJECT", "").strip()
    )
    resolved_target, canonical_to_addr, target_index = _resolve_send_target_with_index(
        target,
        hub_client=hub_client,
        resolved_run=resolved_run,
        project=eff_project,
        hc_runner=hc_runner,
        hub_machine=hub_machine,
        identity_ctx=caller_ctx,
        index=caller_info.index,
        caller_parent=caller_info.caller_parent,
        caller_cwd=caller_info.caller_cwd,
    )
    return (
        sender,
        resolved_run,
        effective_run_id,
        effective_bead_id,
        eff_project,
        resolved_target,
        canonical_to_addr,
        target_index,
        caller_info.caller_agent,
    )


def send_message(
    *,
    target: str,
    message: str,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None = None,
    mode: str = "send",
    kind: str = "request",
    bead_id: str = "",
    run_id: str = "",
    from_addr: str | None = None,
    queue_on_busy: bool = True,
    project: str = "",
    hc_runner: HcRunner | None = None,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Send or steer a message to a terminal with hop enforcement, busy queueing, and hub logging."""
    if mode not in ("send", "steer"):
        raise CliError(f"Invalid mode: {mode}", payload={"error": "invalid_mode"})
    if kind not in ("request", "report", "note", "dispatch"):
        raise CliError(f"Invalid kind: {kind}", payload={"error": "invalid_kind"})

    caller_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    wire_msg = message
    if kind in ("report", "note"):
        prefix = f"[kind={kind}: terminal, do not reply with ack]"
        if not message.lstrip().startswith(prefix):
            wire_msg = f"{prefix} {message}"

    (
        sender,
        resolved_run,
        effective_run_id,
        effective_bead_id,
        eff_project,
        resolved_target,
        canonical_to_addr,
        target_index,
        caller_agent,
    ) = _prepare_send_context(
        target=target,
        from_addr=from_addr,
        run_id=run_id,
        bead_id=bead_id,
        project=project,
        hub_client=hub_client,
        hc_runner=hc_runner,
        hub_machine=hub_machine,
        caller_ctx=caller_ctx,
    )

    is_peer_request = False
    if effective_run_id and sender != HUMAN_SENTINEL and kind == "request":
        lead_addr = str(resolved_run.get("lead_addr") or "") if resolved_run else ""
        if lead_addr and lead_addr != HUMAN_SENTINEL:
            try:
                lead_addr = caller_ctx.normalize_terminal(lead_addr)
            except IdentityError:
                pass
        is_peer_request = sender != lead_addr

    if is_peer_request and resolved_run is not None:
        max_hops = int(resolved_run.get("max_hops") or 0)
        current_hops = int(resolved_run.get("hops") or 0)
        if max_hops > 0 and current_hops >= max_hops:
            _raise_max_hops_exceeded(bd_client, run_id=effective_run_id, bead_id=effective_bead_id)

    meta = _resolve_message_metadata(
        hub_client,
        from_addr=sender,
        to_addr=canonical_to_addr,
        run=resolved_run,
        bead_id=effective_bead_id,
        project=eff_project,
        identity_ctx=caller_ctx,
    )
    if not meta["from_agent"] and caller_agent:
        meta["from_agent"] = caller_agent
    logged_to_addr = meta["to_addr"] or canonical_to_addr

    def _apply_hops() -> None:
        if not effective_run_id:
            return
        if sender == "human" and kind != "report":
            hub_client.hop(effective_run_id, action="reset")
        elif is_peer_request:
            try:
                hub_client.hop(effective_run_id, action="increment")
            except HubError as exc:
                if exc.status_code == 409:
                    try:
                        _raise_max_hops_exceeded(bd_client, run_id=effective_run_id, bead_id=effective_bead_id)
                    except CliError as hop_exc:
                        raise hop_exc from exc
                raise

    def _queue_message() -> dict[str, Any]:
        _apply_hops()
        queued_msg = hub_client.post_message(
            from_addr=sender,
            to_addr=logged_to_addr,
            body=wire_msg,
            bead_id=effective_bead_id,
            run_id=effective_run_id,
            kind=kind,
            mode="send",
            status="queued",
            from_agent=meta["from_agent"],
            to_agent=meta["to_agent"],
            project=meta["project"],
        )
        return {
            "sent": False,
            "queued": True,
            "target": target,
            "resolved_target": resolved_target,
            "mode": mode,
            "kind": kind,
            "message": queued_msg,
        }

    if mode == "steer":
        ok, send_res = hc_send(resolved_target, wire_msg, if_status=None, runner=hc_runner)
    else:
        if _recipient_has_pending_messages(
            hub_client=hub_client,
            index=target_index,
            canonical_to=canonical_to_addr,
            resolved_target=resolved_target,
            logged_to_addr=logged_to_addr,
            resolved_run=resolved_run,
            hub_machine=hub_machine,
        ):
            if not queue_on_busy:
                raise CliError(
                    "Target terminal has older queued messages",
                    payload={"error": "busy", "hint": "wait for queue or use --mode steer"},
                )
            return _queue_message()

        prep_fn, ack_fn = (
            (None, None) if should_skip_refresh(mode, wire_msg) else build_hub_client_refresh_callbacks(hub_client)
        )
        target_run = (
            _resolve_target_run_for_send(
                hub_client=hub_client,
                canonical_to_addr=canonical_to_addr,
                target_index=target_index,
                resolved_run=resolved_run,
                hub_machine=hub_machine,
                identity_ctx=caller_ctx,
            )
            if prep_fn is not None and ack_fn is not None
            else None
        )
        ok, send_res = send_with_client_refresh(
            target_run,
            hub_client,
            mode,
            wire_msg,
            lambda b: _send_idle_or_done(
                b,
                resolved_target=resolved_target,
                canonical_to_addr=canonical_to_addr,
                hc_runner=hc_runner,
                hub_machine=hub_machine,
                caller_ctx=caller_ctx,
            ),
            prepare_fn=prep_fn,
            ack_fn=ack_fn,
        )
        if not ok and _is_queueable_send_error(send_res):
            if not queue_on_busy:
                raise CliError(
                    "Target terminal is busy or blocked",
                    payload={"error": "busy", "hint": "retry or use --mode steer", "detail": send_res},
                )
            return _queue_message()

    if not ok:
        raise CliError(
            str(send_res.get("message") or "hc send failed"),
            payload={"error": str(send_res.get("kind") or "hc_send_failed"), "detail": send_res},
        )

    _apply_hops()
    logged = hub_client.post_message(
        from_addr=sender,
        to_addr=logged_to_addr,
        body=wire_msg,
        bead_id=effective_bead_id,
        run_id=effective_run_id,
        kind=kind,
        mode=mode,
        status="delivered",
        from_agent=meta["from_agent"],
        to_agent=meta["to_agent"],
        project=meta["project"],
    )
    return {
        "sent": True,
        "queued": False,
        "target": target,
        "resolved_target": resolved_target,
        "send_result": send_res,
        "message": logged,
    }


def _cmd_send(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = send_message(
            target=args.target,
            message=args.message,
            hub_client=eff_hub,
            bd_client=eff_bd,
            mode=args.mode,
            kind=args.kind,
            bead_id=args.bead,
            run_id=args.run,
            from_addr=args.from_addr,
            queue_on_busy=not args.no_queue,
            hc_runner=ctx.hc_runner,
            hub_machine=ctx.cfg.hub_machine,
        )
        _print_output(res, as_json)
        return 0


def _cmd_ask(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = ask_question(
            bead_id=args.bead_id,
            question=args.question,
            hub_client=eff_hub,
            bd_client=eff_bd,
            options=args.options,
            recommended=args.recommended,
            multi=args.multi,
            run_id=args.run,
            agent=args.agent,
            hc_runner=ctx.hc_runner,
        )
        _print_output(res, as_json)
        return 0


def _cmd_answer(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    chosen_zero_based = [int(c) - 1 for c in args.chosen] if args.chosen is not None else None
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = answer_question(
            question_id=args.question_id,
            answer=args.answer,
            hub_client=eff_hub,
            bd_client=eff_bd,
            chosen=chosen_zero_based,
            force=bool(getattr(args, "force", False)),
            hc_runner=ctx.hc_runner,
        )
        _print_output(res, as_json)
        return 1 if res.get("queued") or res.get("delivery_error") or res.get("error") else 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_send = subparsers.add_parser("send", help="Send or steer a message to a terminal")
    p_send.add_argument("target")
    p_send.add_argument("message")
    p_send.add_argument("--mode", choices=["send", "steer"], default="send")
    p_send.add_argument("--kind", choices=["request", "report", "note", "dispatch"], default="request")
    p_send.add_argument("--bead", default="")
    p_send.add_argument("--run", default="")
    p_send.add_argument("--from", dest="from_addr", default=None)
    p_send.add_argument(
        "--no-queue",
        action="store_true",
        help="Return busy error immediately instead of queueing when target is busy",
    )
    p_send.add_argument("--json", action="store_true")
    p_send.set_defaults(func=_cmd_send)

    p_ask = subparsers.add_parser("ask", help="Ask the human operator a concise structured question")
    p_ask.add_argument("bead_id")
    p_ask.add_argument("question")
    p_ask.add_argument("--option", action="append", dest="options", default=[])
    p_ask.add_argument("--recommended", type=int, default=None)
    p_ask.add_argument("--multi", action="store_true")
    p_ask.add_argument("--run", default=None)
    p_ask.add_argument("--agent", default=None)
    p_ask.add_argument("--json", action="store_true")
    p_ask.set_defaults(func=_cmd_ask)

    p_ans = subparsers.add_parser(
        "answer",
        help="Answer a pending human question and route reply",
        description=(
            "Answer a pending question and route the reply to the asking worker and lead. "
            "Option numbers for --chosen are 1-based (1..N); stored indices are 0-based."
        ),
        epilog="Options are numbered 1..N (for example: --chosen 1 for the first option).",
    )
    p_ans.add_argument("question_id")
    p_ans.add_argument("answer")
    p_ans.add_argument(
        "--chosen",
        action="append",
        type=int,
        default=None,
        metavar="N",
        help="1-based option number (1..N, matching numbered options; repeatable for --multi; stored 0-based)",
    )
    p_ans.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an already-answered question",
    )
    p_ans.add_argument("--json", action="store_true")
    p_ans.set_defaults(func=_cmd_answer)


__all__ = [
    "_ack_answer_message",
    "_is_queueable_send_error",
    "_recipient_has_pending_messages",
    "_resolve_send_target",
    "_resolve_send_target_with_index",
    "_snapshot_terminal_status",
    "_target_terminal_status",
    "answer_question",
    "ask_question",
    "register",
    "send_message",
]
