"""Outbox dispatch, recovery, and bead claim helpers for `team assign`."""

from __future__ import annotations

import contextlib
import os
import subprocess
from typing import Any, NoReturn

from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands import messaging as _messaging_cmd
from herdr_team.commands._common import (
    CallerTerminalContext,
    CliError,
    _resolve_caller_terminal_context,
    _resolve_message_metadata,
    _strip_stage_labels,
)
from herdr_team.config import TeamConfig
from herdr_team.delivery import HubClientStoreAdapter, deliver_claimed_messages
from herdr_team.herdr import HcRunner, hc_send
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import HUMAN_SENTINEL, SERVICE_SENDERS, IdentityContext
from herdr_team.terminals import TerminalIndex, has_pending_message_for_recipient


def _force_release_relabel_comment(
    bd_client: BeadsHttpClient, *, bead_id: str, bead: dict[str, Any], new_agent: str
) -> None:
    old_assignee = str(bead.get("assignee") or "").strip()
    status = str(bead.get("status") or "").strip()
    agent_labels = [
        str(lbl).strip() for lbl in (bead.get("labels") or []) if str(lbl or "").strip().startswith("agent:")
    ]
    stale_labels = [lbl for lbl in agent_labels if lbl != f"agent:{new_agent}"]
    if not old_assignee and status != "in_progress" and not stale_labels:
        return
    old_owner = old_assignee or (stale_labels[0].split(":", 1)[1].strip() if stale_labels else "unassigned")
    if old_assignee or status == "in_progress":
        bd_client.release_issue(bead_id, force=True)
    for lbl in stale_labels:
        bd_client.remove_label(bead_id, lbl)
    actor = (
        os.environ.get("TEAM_AGENT_NAME", "").strip()
        or str(getattr(bd_client, "actor", "") or "").strip()
        or "team-cli"
    )
    bd_client.add_comment(bead_id, f"reassigned from {old_owner} to {new_agent} by {actor}")


def _raise_already_claimed(
    exc: BeadsError, *, bead_id: str, bead: dict[str, Any], bd_client: BeadsHttpClient, requested_agent: str
) -> NoReturn:
    current_owner = str(bead.get("assignee") or "").strip()
    if not current_owner:
        try:
            current_owner = str(bd_client.get_issue(bead_id, include_comments=False).get("assignee") or "").strip()
        except BeadsError:
            current_owner = ""
    owner_text = f"'{current_owner}'" if current_owner else "another owner"
    msg = (
        f"Bead {bead_id} is already claimed by {owner_text}; "
        f"re-run with --force to release and reassign to '{requested_agent}'"
    )
    raise CliError(
        msg,
        exit_code=1,
        payload={
            "error": "already_claimed",
            "message": msg,
            "bead_id": bead_id,
            "current_owner": current_owner or None,
            "requested_agent": requested_agent,
            "hint": f"Re-run with --force: team assign {requested_agent} {bead_id} --force",
        },
    ) from exc


def _ack_dispatch_message(hub_client: HubClient, msg_id: str, **kwargs: Any) -> dict[str, Any]:
    last_exc: Exception | None = None
    for _ in range(3):
        try:
            return hub_client.ack_message(msg_id, **kwargs)
        except HubError as exc:
            if exc.status_code in (400, 404, 409):
                raise
            last_exc = exc
        except OSError as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def _safe_get_message(hub_client: HubClient, msg_id: str) -> dict[str, Any] | None:
    try:
        for item in hub_client.list_messages(limit=200):
            if str(item.get("id") or "") == msg_id:
                return item
    except (HubError, OSError):
        pass
    return None


def _release_dispatch_to_queued(
    hub_client: HubClient, msg_id: str, *, claim_token: str, last_error: str, consume_attempt: bool
) -> dict[str, Any] | None:
    try:
        return _ack_dispatch_message(
            hub_client,
            msg_id,
            status="queued",
            claim_token=claim_token,
            last_error=last_error,
            consume_attempt=consume_attempt,
        )
    except (HubError, OSError):
        return _safe_get_message(hub_client, msg_id)


def _discard_aborted_dispatch(
    hub_client: HubClient,
    dispatch_msg: dict[str, Any],
    *,
    claim_token: str | None,
    delete_if_new: bool,
    reason: str = "",
) -> None:
    msg_id = str(dispatch_msg.get("id") or "").strip()
    if not msg_id:
        return
    try:
        if delete_if_new:
            if claim_token:
                hub_client.ack_message(msg_id, status="queued", claim_token=claim_token, consume_attempt=False)
            hub_client.delete_message(msg_id)
        elif claim_token:
            hub_client.ack_message(msg_id, status="failed", claim_token=claim_token, last_error=reason)
        else:
            hub_client.update_message(msg_id, status="failed", last_error=reason)
    except (HubError, OSError):
        pass


def _cancel_stale_other_dispatches(hub_client: HubClient, *, bead_id: str, keep_id: str, new_agent: str) -> None:
    if not bead_id:
        return
    try:
        queued = hub_client.list_messages(bead_id=bead_id, status="queued", limit=50)
    except (HubError, OSError):
        return
    for item in queued:
        item_id = str(item.get("id") or "")
        if item_id and item_id != keep_id and item.get("kind") == "dispatch":
            try:
                hub_client.update_message(item_id, status="failed", last_error=f"reassigned to {new_agent}")
            except (HubError, OSError):
                pass


def _find_pending_dispatch(
    hub_client: HubClient,
    *,
    bead_id: str,
    agent: str,
    target_addr: str,
    run_id: str,
    logged_to_addr: str,
    body: str | None,
    index: TerminalIndex,
) -> dict[str, Any] | None:
    if bead_id:
        candidates = list(hub_client.list_messages(bead_id=bead_id, status="queued", limit=50) or []) + list(
            hub_client.list_messages(bead_id=bead_id, status="delivering", limit=50) or []
        )
    else:
        candidates = list(hub_client.list_messages(status="queued", to_addr=logged_to_addr, limit=50) or []) + list(
            hub_client.list_messages(status="delivering", to_addr=logged_to_addr, limit=50) or []
        )

    matched = [
        item
        for item in candidates
        if item.get("kind") == "dispatch"
        and str(item.get("bead_id") or "").strip() == bead_id
        and (bead_id or body is None or str(item.get("body") or "") == body)
        and (
            str(item.get("to_agent") or "").strip() == agent
            or (bool(run_id) and str(item.get("run_id") or "").strip() == run_id)
            or index.same_terminal(str(item.get("to_addr") or "").strip(), target_addr)
            or (bool(logged_to_addr) and index.same_terminal(str(item.get("to_addr") or "").strip(), logged_to_addr))
        )
    ]
    if not matched:
        return None
    matched.sort(key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))
    return matched[0]


def _has_older_pending_for_recipient(
    hub_client: HubClient,
    *,
    index: TerminalIndex,
    canonical_to: str,
    resolved_target: str,
    logged_to_addr: str,
    hub_machine: str,
    exclude_msg: dict[str, Any],
) -> bool:
    queued_msgs = list(hub_client.list_messages(status="queued", limit=500) or [])
    delivering_msgs = list(hub_client.list_messages(status="delivering", limit=500) or [])
    ex_id = str(exclude_msg.get("id") or "")
    ex_created = str(exclude_msg.get("created_at") or "")
    ex_idx = next((i for i, m in enumerate(queued_msgs) if str(m.get("id") or "") == ex_id), None)
    older_queued = []
    for idx, m in enumerate(queued_msgs):
        if str(m.get("id") or "") == ex_id:
            continue
        m_created = str(m.get("created_at") or "")
        if ex_idx is not None:
            if m_created < ex_created or (m_created == ex_created and idx > ex_idx):
                older_queued.append(m)
        elif not ex_created or m_created <= ex_created:
            older_queued.append(m)
    pending = older_queued + [m for m in delivering_msgs if str(m.get("id") or "") != ex_id]
    if not pending:
        return False
    return has_pending_message_for_recipient(
        pending,
        index,
        canonical_to=canonical_to,
        aliases=(resolved_target, logged_to_addr),
        active_runs=index.active_runs,
        hub_machine=hub_machine,
    )


def _attempt_hc_send(
    *,
    mode: str,
    resolved_target: str,
    canonical_to_addr: str,
    wire_msg: str,
    hc_runner: HcRunner | None,
    hub_machine: str,
    caller_ctx: IdentityContext,
) -> tuple[bool, dict[str, Any]]:
    try:
        if mode == "steer":
            return hc_send(resolved_target, wire_msg, if_status=None, runner=hc_runner)
        ok, send_res = hc_send(resolved_target, wire_msg, if_status="idle", runner=hc_runner)
        if not ok and send_res.get("kind") == "status_mismatch":
            err_lower = str(send_res.get("message") or send_res.get("detail") or "").lower()
            is_done = "is done, not idle" in err_lower or (
                "blocked" not in err_lower
                and "unfinished draft" not in err_lower
                and _messaging_cmd._target_terminal_status(
                    canonical_to_addr,
                    hc_runner=hc_runner,
                    hub_machine=hub_machine,
                    identity_ctx=caller_ctx,
                )
                == "done"
            )
            if is_done:
                ok, send_res = hc_send(resolved_target, wire_msg, if_status=None, runner=hc_runner)
        return ok, send_res
    except subprocess.TimeoutExpired as exc:
        return False, {"kind": "timeout", "message": str(exc)}
    except Exception as exc:
        return False, {"kind": "hc_error", "message": str(exc)}


def _assign_result(
    *,
    agent: str,
    bead_id: str,
    terminal: str,
    run_id: str,
    dispatch_id: str,
    sent: bool,
    queued: bool,
    message: dict[str, Any],
    recoverable: bool = False,
    error: str | None = None,
    detail: str | None = None,
    partial_failure: str | None = None,
    delivery_error: str | None = None,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "assigned": True,
        "reused": True,
        "agent": agent,
        "bead_id": bead_id,
        "terminal": terminal,
        "run_id": run_id,
        "dispatch_id": dispatch_id,
        "sent": sent,
        "queued": queued,
        "message": message,
    }
    if message.get("status") == "delivering" and not sent:
        res["delivering"] = True
    if recoverable:
        res["recoverable"] = True
    if partial_failure:
        res["partial_failure"] = partial_failure
    if delivery_error:
        res["delivery_error"] = delivery_error
    if error:
        res["error"] = error
        res["detail"] = detail or delivery_error or error
    return res


def _apply_bead_claim_and_labels(
    *,
    clean_bead_id: str,
    bead: dict[str, Any],
    clean_agent: str,
    eff_project: str,
    force: bool,
    created_new_dispatch: bool,
    dispatch_msg: dict[str, Any],
    claim_token: str | None,
    bd_client: BeadsHttpClient,
    hub_client: HubClient,
    persistent_run_id: str = "",
    run_machine: str = "",
    canonical_to_addr: str = "",
) -> dict[str, Any] | None:
    """Apply claim/label side effects; return a partial failure dict or None on success."""
    dispatch_id = str(dispatch_msg["id"])
    if force:
        try:
            _force_release_relabel_comment(bd_client, bead_id=clean_bead_id, bead=bead, new_agent=clean_agent)
        except Exception as exc:
            if claim_token:
                _release_dispatch_to_queued(
                    hub_client,
                    dispatch_id,
                    claim_token=claim_token,
                    last_error=f"force release failed: {exc}",
                    consume_attempt=False,
                )
            raise

    bead_already_owned = (
        (not force)
        and (not created_new_dispatch)
        and str(bead.get("status") or "").strip() == "in_progress"
        and str(bead.get("assignee") or "").strip() == clean_agent
    )
    did_claim_bd = False
    if not bead_already_owned:
        try:
            bd_client.claim_issue(clean_bead_id, assignee=clean_agent)
            did_claim_bd = True
        except BeadsError as exc:
            if (not force) and (exc.status_code == 409 or exc.code == "already_claimed"):
                _discard_aborted_dispatch(
                    hub_client,
                    dispatch_msg,
                    claim_token=claim_token,
                    delete_if_new=created_new_dispatch,
                    reason=str(exc),
                )
                _raise_already_claimed(
                    exc, bead_id=clean_bead_id, bead=bead, bd_client=bd_client, requested_agent=clean_agent
                )
            if claim_token:
                _release_dispatch_to_queued(
                    hub_client,
                    dispatch_id,
                    claim_token=claim_token,
                    last_error=f"bead claim failed: {exc}",
                    consume_attempt=False,
                )
            if created_new_dispatch and not force:
                _discard_aborted_dispatch(hub_client, dispatch_msg, claim_token=None, delete_if_new=True)
            raise

    if callable(getattr(hub_client, "acquire_bead_lease", None)):
        try:
            hub_client.acquire_bead_lease(
                clean_bead_id,
                agent=clean_agent,
                run_id=persistent_run_id,
                machine=run_machine,
                terminal=canonical_to_addr,
                force=force,
            )
        except HubError as exc:
            if did_claim_bd:
                with contextlib.suppress(Exception):
                    bd_client.release_issue(clean_bead_id, expected_assignee=clean_agent, force=True)
            if exc.status_code == 409:
                _discard_aborted_dispatch(
                    hub_client,
                    dispatch_msg,
                    claim_token=claim_token,
                    delete_if_new=created_new_dispatch,
                    reason=str(exc),
                )
                lease_info = exc.payload.get("lease") if isinstance(exc.payload, dict) else None
                holder = str((lease_info or {}).get("agent") or "").strip()
                owner_text = f"'{holder}'" if holder else "another run"
                msg = (
                    f"Bead {clean_bead_id} already has an active lease held by {owner_text}; "
                    f"re-run with --force to release and reassign to '{clean_agent}'"
                )
                raise CliError(
                    msg,
                    exit_code=1,
                    payload={
                        "error": "already_claimed",
                        "message": msg,
                        "bead_id": clean_bead_id,
                        "current_owner": holder or None,
                        "requested_agent": clean_agent,
                        "lease": lease_info,
                        "hint": f"Re-run with --force: team assign {clean_agent} {clean_bead_id} --force",
                    },
                ) from exc
            if claim_token:
                _release_dispatch_to_queued(
                    hub_client,
                    dispatch_id,
                    claim_token=claim_token,
                    last_error=f"bead lease failed: {exc}",
                    consume_attempt=False,
                )
            if created_new_dispatch and not force:
                _discard_aborted_dispatch(hub_client, dispatch_msg, claim_token=None, delete_if_new=True)
            raise

    if force:
        _cancel_stale_other_dispatches(hub_client, bead_id=clean_bead_id, keep_id=dispatch_id, new_agent=clean_agent)

    try:
        bd_client.add_label(clean_bead_id, f"agent:{clean_agent}")
        if eff_project:
            bd_client.add_label(clean_bead_id, f"project:{eff_project}")
        _strip_stage_labels(bd_client, clean_bead_id, labels=bead.get("labels"))
    except Exception as exc:
        released = (
            _release_dispatch_to_queued(
                hub_client,
                dispatch_id,
                claim_token=claim_token,
                last_error=f"bead label update failed: {exc}",
                consume_attempt=False,
            )
            if claim_token
            else _safe_get_message(hub_client, dispatch_id)
        )
        return {"partial_failure": "bead_labels_failed", "detail": str(exc), "message": released or dispatch_msg}
    return None


def _resolve_assign_sender_and_target(
    *,
    target_addr: str,
    eff_project: str,
    persistent_run: dict[str, Any] | None,
    clean_bead_id: str,
    cfg: TeamConfig,
    hub_client: HubClient,
    index: TerminalIndex,
    caller_ctx: IdentityContext,
    hc_runner: HcRunner | None,
) -> tuple[str, str, str, dict[str, str], str]:
    raw_sender = (os.environ.get("HC_TERMINAL_ID") or HUMAN_SENTINEL).strip()
    is_terminal_sender = raw_sender != HUMAN_SENTINEL and raw_sender not in SERVICE_SENDERS
    sender = raw_sender if not is_terminal_sender else caller_ctx.normalize_terminal(raw_sender)
    caller_info = (
        _resolve_caller_terminal_context(
            sender=sender,
            hub_client=hub_client,
            caller_ctx=caller_ctx,
            hc_runner=hc_runner,
            hub_machine=cfg.hub_machine,
            index=index,
        )
        if is_terminal_sender
        else CallerTerminalContext()
    )
    resolved_project = (
        eff_project or caller_info.caller_project or str((caller_info.run or {}).get("project") or "").strip()
    )
    resolved_target, canonical_to_addr = index.resolve_target(
        target_addr,
        project=resolved_project,
        resolved_run=persistent_run,
        lead_env=os.environ.get("TEAM_LEAD_ADDR", ""),
        hub_client=hub_client,
        caller_parent=caller_info.caller_parent,
        caller_cwd=caller_info.caller_cwd,
    )
    meta = _resolve_message_metadata(
        hub_client,
        from_addr=sender,
        to_addr=canonical_to_addr,
        run=persistent_run,
        bead_id=clean_bead_id,
        project=resolved_project,
        identity_ctx=caller_ctx,
    )
    if not meta["from_agent"] and caller_info.caller_agent:
        meta["from_agent"] = caller_info.caller_agent
    return sender, resolved_target, canonical_to_addr, meta, resolved_project


def _execute_persistent_assignment(
    *,
    clean_agent: str,
    clean_bead_id: str,
    bead: dict[str, Any] | None,
    message_body: str,
    matched: dict[str, Any],
    eff_project: str,
    mode: str,
    force: bool,
    cfg: TeamConfig,
    bd_client: BeadsHttpClient | None,
    hub_client: HubClient,
    index: TerminalIndex,
    active_runs: list[dict[str, Any]],
    caller_ctx: IdentityContext,
    hc_runner: HcRunner | None,
) -> dict[str, Any]:
    target_addr = str(matched["terminal"])
    persistent_run_id = str(matched.get("run_id") or "").strip()
    persistent_run = next((r for r in active_runs if str(r.get("id") or "") == persistent_run_id), None)
    if persistent_run_id and persistent_run is None:
        try:
            persistent_run = hub_client.get_run(persistent_run_id)
        except HubError:
            persistent_run = None

    initial_run_bead = str((persistent_run or {}).get("bead_id") or "").strip()
    term_status = index.status_of(target_addr)

    sender, resolved_target, canonical_to_addr, meta, resolved_project = _resolve_assign_sender_and_target(
        target_addr=target_addr,
        eff_project=eff_project,
        persistent_run=persistent_run,
        clean_bead_id=clean_bead_id,
        cfg=cfg,
        hub_client=hub_client,
        index=index,
        caller_ctx=caller_ctx,
        hc_runner=hc_runner,
    )
    logged_to_addr = meta["to_addr"] or canonical_to_addr
    effective_to_agent = meta["to_agent"] or clean_agent
    effective_project = meta["project"] or resolved_project

    existing_dispatch = _find_pending_dispatch(
        hub_client,
        bead_id=clean_bead_id,
        agent=clean_agent,
        target_addr=canonical_to_addr,
        run_id=persistent_run_id,
        logged_to_addr=logged_to_addr,
        body=None if clean_bead_id else message_body,
        index=index,
    )
    created_new_dispatch = existing_dispatch is None
    dispatch_msg = existing_dispatch or hub_client.post_message(
        from_addr=sender,
        to_addr=logged_to_addr,
        body=message_body,
        bead_id=clean_bead_id,
        run_id=persistent_run_id,
        kind="dispatch",
        mode=mode,
        status="queued",
        from_agent=meta["from_agent"],
        to_agent=effective_to_agent,
        project=effective_project,
    )
    dispatch_id = str(dispatch_msg["id"])

    claim_token: str | None = None
    has_older = (mode != "steer") and _has_older_pending_for_recipient(
        hub_client,
        index=index,
        canonical_to=canonical_to_addr,
        resolved_target=resolved_target,
        logged_to_addr=logged_to_addr,
        hub_machine=cfg.hub_machine,
        exclude_msg=dispatch_msg,
    )
    if (mode == "steer" or not has_older) and callable(getattr(hub_client, "claim_message", None)):
        aliases = [x for x in (canonical_to_addr, logged_to_addr, resolved_target, target_addr) if x]
        try:
            claimed = hub_client.claim_message(
                dispatch_id,
                owner=f"assign:{os.getpid()}",
                require_fifo=(mode != "steer"),
                target_aliases=aliases,
            )
            claim_token = str(claimed.get("claim_token") or "")
            dispatch_msg = claimed
        except HubError as exc:
            if exc.status_code != 409:
                raise

    if clean_bead_id and bd_client is not None:
        assert bead is not None
        label_err = _apply_bead_claim_and_labels(
            clean_bead_id=clean_bead_id,
            bead=bead,
            clean_agent=clean_agent,
            eff_project=eff_project,
            force=force,
            created_new_dispatch=created_new_dispatch,
            dispatch_msg=dispatch_msg,
            claim_token=claim_token,
            bd_client=bd_client,
            hub_client=hub_client,
            persistent_run_id=persistent_run_id,
            run_machine=str((persistent_run or {}).get("machine") or ""),
            canonical_to_addr=canonical_to_addr,
        )
        if label_err is not None:
            msg = label_err["message"]
            return _assign_result(
                agent=clean_agent,
                bead_id=clean_bead_id,
                terminal=target_addr,
                run_id=persistent_run_id,
                dispatch_id=dispatch_id,
                sent=False,
                queued=msg.get("status") == "queued",
                message=msg,
                recoverable=True,
                partial_failure=label_err["partial_failure"],
                error="assign_partial_failure",
                detail=label_err["detail"],
            )

    if not claim_token:
        latest = _safe_get_message(hub_client, dispatch_id) or dispatch_msg
        return _assign_result(
            agent=clean_agent,
            bead_id=clean_bead_id,
            terminal=target_addr,
            run_id=persistent_run_id,
            dispatch_id=dispatch_id,
            sent=False,
            queued=True,
            message=latest,
        )

    adapter = HubClientStoreAdapter(
        hub_client,
        strict_identity=bool(caller_ctx),
        owner=f"assign:{os.getpid()}",
    )
    outcome = deliver_claimed_messages(
        adapter,
        index,
        claimed_msgs=[dispatch_msg],
        claim_token=claim_token,
        send_addr=resolved_target,
        send_body=str(dispatch_msg.get("body") or message_body),
        target_key=canonical_to_addr,
        local_machine=index.default_local,
        sender=lambda _addr, body: _attempt_hc_send(
            mode=mode,
            resolved_target=resolved_target,
            canonical_to_addr=canonical_to_addr,
            wire_msg=body,
            hc_runner=hc_runner,
            hub_machine=cfg.hub_machine,
            caller_ctx=caller_ctx,
        ),
        bounce_on_dead=False,
        to_addr=logged_to_addr,
        to_agent=effective_to_agent,
        project=effective_project,
        target_run=persistent_run,
        send_mode=mode,
    )
    if outcome.kind != "ok":
        is_busy = outcome.kind == "busy"
        final_msg = (
            outcome.last_updated
            or _safe_get_message(hub_client, dispatch_id)
            or {**dispatch_msg, "status": "queued", "last_error": outcome.err_msg}
        )
        return _assign_result(
            agent=clean_agent,
            bead_id=clean_bead_id,
            terminal=target_addr,
            run_id=persistent_run_id,
            dispatch_id=dispatch_id,
            sent=False,
            queued=final_msg.get("status") == "queued",
            message=final_msg,
            recoverable=not is_busy,
            delivery_error=None if is_busy else outcome.err_msg,
            error=None if is_busy else "dispatch_queued_delivery_failed",
            detail=None if is_busy else outcome.err_msg,
        )

    if outcome.last_ack_exc is not None or outcome.last_ack_code != 200 or outcome.last_updated is None:
        ack_detail = (
            str(outcome.last_ack_exc)
            if outcome.last_ack_exc is not None
            else str((outcome.last_updated or {}).get("detail") or "ack_failed")
        )
        return _assign_result(
            agent=clean_agent,
            bead_id=clean_bead_id,
            terminal=target_addr,
            run_id=persistent_run_id,
            dispatch_id=dispatch_id,
            sent=True,
            queued=False,
            message=dispatch_msg,
            recoverable=True,
            partial_failure="ack_failed",
            error="assign_ack_failed",
            detail=ack_detail,
        )
    acked_msg = outcome.last_updated

    if (
        clean_bead_id
        and persistent_run_id
        and persistent_run is not None
        and ((not initial_run_bead) or (initial_run_bead != clean_bead_id and term_status in ("idle", "done")))
    ):
        try:
            fresh_run = hub_client.get_run(persistent_run_id)
        except HubError:
            fresh_run = None
        fresh_bead = str((fresh_run or {}).get("bead_id") or "").strip()
        if fresh_run is not None and fresh_bead == initial_run_bead and fresh_bead != clean_bead_id:
            try:
                hub_client.update_run(
                    persistent_run_id,
                    expected_bead_id=initial_run_bead,
                    bead_id=clean_bead_id,
                    notified_idle_turn=-1,
                    idle_since=None,
                    working_since=None,
                    working_notified=False,
                    last_screen_sig="",
                    screen_sig_streak=0,
                    loop_notified=False,
                    stall_reason="",
                    stall_detail="",
                    stall_since=None,
                    turn_progressed_at=None,
                    stall_notified=False,
                    stall_auto_interrupted=False,
                    stall_dismissed=False,
                )
            except HubError as exc:
                if exc.status_code != 409:
                    return _assign_result(
                        agent=clean_agent,
                        bead_id=clean_bead_id,
                        terminal=target_addr,
                        run_id=persistent_run_id,
                        dispatch_id=dispatch_id,
                        sent=True,
                        queued=False,
                        message=acked_msg,
                        recoverable=True,
                        partial_failure="run_bind_failed",
                        error="assign_run_bind_failed",
                        detail=str(exc),
                    )

    if persistent_run_id and sender == HUMAN_SENTINEL:
        try:
            hub_client.hop(persistent_run_id, action="reset")
        except HubError:
            pass

    return _assign_result(
        agent=clean_agent,
        bead_id=clean_bead_id,
        terminal=target_addr,
        run_id=persistent_run_id,
        dispatch_id=dispatch_id,
        sent=True,
        queued=False,
        message=acked_msg,
    )
