"""Question asking and operator answer routing helpers for `team ask` and `team answer`."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands._common import (
    MAX_QUESTION_CHARS,
    STAGE_NEEDS_HUMAN,
    CallerTerminalContext,
    CliError,
    _resolve_active_run,
    _resolve_caller_terminal_context,
    _resolve_message_metadata,
)
from herdr_team.dispatch import classify_send_error
from herdr_team.herdr import HcRunner, HerdrError, hc_ls, hc_send
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    IdentityContext,
    IdentityError,
    IdentityUnresolvedError,
    UnreachableMachineError,
    discover_identity_context,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.terminals import TerminalIndex, extract_status


def _probe_current_terminal_turn(raw_terminal: str, hc_runner: HcRunner | None) -> int | None:
    clean = (raw_terminal or "").strip()
    if not clean:
        return None
    bare = clean.split("/", 1)[-1]
    try:
        snap = hc_ls(all_terminals=False, runner=hc_runner)
    except Exception:
        return None
    for term in snap.get("terminals") or []:
        if not isinstance(term, dict):
            continue
        addr = str(term.get("address") or "").strip()
        if addr == clean or addr.split("/", 1)[-1] == bare:
            raw_turn = term.get("turn")
            if isinstance(raw_turn, int) and not isinstance(raw_turn, bool) and raw_turn >= 0:
                return raw_turn
            return None
    return None


def ask_question(
    *,
    bead_id: str,
    question: str,
    hub_client: HubClient,
    bd_client: BeadsHttpClient,
    options: list[str] | None = None,
    recommended: int | None = None,
    multi: bool = False,
    run_id: str | None = None,
    agent: str | None = None,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Post a structured human question to team-hub and label bead needs-human."""
    cleaned = question.strip()
    if not cleaned:
        raise CliError("Question must be non-empty", payload={"error": "empty_question"})
    if len(cleaned) > MAX_QUESTION_CHARS:
        raise CliError(
            f"Question exceeds {MAX_QUESTION_CHARS} characters ({len(cleaned)})",
            payload={"error": "question_too_long", "max_chars": MAX_QUESTION_CHARS, "length": len(cleaned)},
        )

    caller_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    explicit_run = bool(run_id and run_id.strip())
    explicit_agent = bool(agent and agent.strip())
    eff_run_id = (run_id or os.environ.get("TEAM_RUN_ID") or "").strip()
    eff_agent = (agent or os.environ.get("TEAM_AGENT_NAME") or "").strip()
    raw_env_terminal = os.environ.get("HC_TERMINAL_ID", "").strip()
    raw_env_lead = os.environ.get("TEAM_LEAD_ADDR", "").strip()
    env_terminal = caller_ctx.normalize_terminal(raw_env_terminal, allow_empty=True, allow_human=False)
    env_lead = caller_ctx.normalize_terminal(raw_env_lead, allow_empty=True, allow_human=True)

    active = _resolve_active_run(hub_client, run_id=eff_run_id or None, bead_id=bead_id)
    run_term = ""
    if active is not None:
        run_term_raw = str(active.get("terminal") or "").strip()
        run_term = (
            qualify_run_terminal(active.get("machine") or "", run_term_raw, identity_ctx=caller_ctx)
            if run_term_raw
            else ""
        )

    caller_info = CallerTerminalContext()
    has_live_caller_env = bool(env_terminal and raw_env_terminal not in (HUMAN_SENTINEL, *SERVICE_SENDERS))
    caller_differs_from_active = bool(
        active is not None
        and not explicit_run
        and has_live_caller_env
        and (active.get("status") not in ("starting", "running") or (run_term and run_term != env_terminal))
    )
    if has_live_caller_env and (active is None or caller_differs_from_active):
        caller_info = _resolve_caller_terminal_context(
            sender=env_terminal,
            hub_client=hub_client,
            caller_ctx=caller_ctx,
            hc_runner=hc_runner,
        )
        if active is None:
            active = caller_info.run

    if active is not None:
        run_lead_raw = str(active.get("lead_addr") or "").strip()
        run_lead = caller_ctx.normalize_terminal(run_lead_raw, allow_empty=True, allow_human=True)
        caller_run = caller_info.run if isinstance(caller_info.run, dict) else None
        caller_agent = (
            caller_info.caller_agent or (str(caller_run.get("agent") or "") if caller_run is not None else "")
        ).strip()
        if caller_differs_from_active:
            eff_terminal = env_terminal or run_term
            if not eff_run_id:
                eff_run_id = str(caller_run.get("id") or "") if caller_run is not None else str(active.get("id") or "")
            if not explicit_agent and not eff_agent:
                eff_agent = caller_agent or str(active.get("agent") or "")
            eff_lead = env_lead or caller_info.caller_parent or run_lead
        else:
            eff_run_id = eff_run_id or str(active.get("id") or "")
            eff_agent = eff_agent or str(active.get("agent") or "") or caller_agent
            if explicit_run or active.get("status") in ("starting", "running"):
                eff_terminal = run_term or env_terminal
                eff_lead = run_lead or env_lead or caller_info.caller_parent
            else:
                eff_terminal = env_terminal or run_term
                eff_lead = env_lead or run_lead or caller_info.caller_parent
    else:
        eff_terminal = env_terminal
        eff_agent = eff_agent or caller_info.caller_agent
        eff_lead = env_lead or caller_info.caller_parent
        if not eff_lead and caller_info.index is not None and (caller_info.caller_project or caller_info.caller_cwd):
            try:
                _, eff_lead = caller_info.index.resolve_target(
                    "lead",
                    project=caller_info.caller_project or os.environ.get("TEAM_PROJECT", "").strip(),
                    lead_env="",
                    hub_client=hub_client,
                    caller_parent=caller_info.caller_parent,
                    caller_cwd=caller_info.caller_cwd,
                )
            except IdentityError:
                pass

    asked_turn = _probe_current_terminal_turn(raw_env_terminal, hc_runner) if raw_env_terminal else None
    create_kwargs: dict[str, Any] = {
        "bead_id": bead_id,
        "question": cleaned,
        "run_id": eff_run_id,
        "agent": eff_agent,
        "terminal": eff_terminal,
        "lead_addr": eff_lead,
        "options": options,
        "recommended": recommended,
        "multi": multi,
    }
    if asked_turn is not None:
        create_kwargs["asked_turn"] = asked_turn
    created = hub_client.create_question(**create_kwargs)
    bd_client.add_comment(bead_id, f"[Question {created['id']}] {cleaned}")
    bd_client.add_label(bead_id, STAGE_NEEDS_HUMAN)
    return created


def _ack_answer_message(
    hub_client: HubClient,
    msg_id: str,
    *,
    retries: int = 3,
    **kwargs: Any,
) -> dict[str, Any]:
    last_exc: Exception | None = None
    for _ in range(max(1, retries)):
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


def _validate_question_before_answer(
    question_id: str,
    q_current: dict[str, Any] | None,
    chosen: list[int] | None,
    force: bool,
    answer_source: str = "cli",
) -> None:
    if isinstance(q_current, dict):
        if q_current.get("identity_state") == "unresolved":
            raise IdentityUnresolvedError(
                f"Question '{question_id}' has unresolved legacy identity",
                payload={
                    "error": "identity_unresolved",
                    "detail": "identity_unresolved",
                    "question_id": question_id,
                    "repair_reasons": q_current.get("repair_reasons", []),
                },
            )
        q_status = str(q_current.get("status") or "").strip().lower()
        q_source = str(q_current.get("answer_source") or "").strip().lower()
        allow_provisional_overwrite = (
            q_status == "answered" and q_source == "terminal" and (answer_source or "").strip().lower() != "terminal"
        )
        if q_status not in ("", "pending", "open") and not force and not allow_provisional_overwrite:
            msg = f"Question '{question_id}' is already answered (use --force to overwrite)"
            raise CliError(
                msg,
                payload={
                    "error": "question_already_answered",
                    "detail": msg,
                    "question_id": question_id,
                    "status": q_current.get("status"),
                    "answer": q_current.get("answer"),
                },
            )
        if chosen is not None:
            options = q_current.get("options") if isinstance(q_current.get("options"), list) else []
            numbered = [f"{i + 1}. {opt}" for i, opt in enumerate(options)]
            if chosen and not options:
                raise CliError(
                    f"Question '{question_id}' has no selectable options; omit --chosen",
                    payload={
                        "error": "chosen_out_of_range",
                        "question_id": question_id,
                        "chosen_1based": [c + 1 for c in chosen],
                        "options": [],
                    },
                )
            for idx in chosen:
                if idx < 0 or idx >= len(options):
                    opts_text = "; ".join(numbered)
                    raise CliError(
                        f"Invalid --chosen {idx + 1}: must be in 1..{len(options)} (options: {opts_text})",
                        payload={
                            "error": "chosen_out_of_range",
                            "question_id": question_id,
                            "chosen_1based": [c + 1 for c in chosen],
                            "valid_range": f"1..{len(options)}",
                            "options": numbered,
                        },
                    )
    elif chosen is not None and any(idx < 0 for idx in chosen):
        bad = next(idx + 1 for idx in chosen if idx < 0)
        raise CliError(
            f"Invalid --chosen {bad}: option numbers are 1-based (>= 1)",
            payload={
                "error": "chosen_out_of_range",
                "question_id": question_id,
                "chosen_1based": [c + 1 for c in chosen],
            },
        )


def _send_lead_notice(
    *,
    lead_msg: dict[str, Any],
    raw_lead: str,
    bead_id: str,
    q_run: dict[str, Any] | None,
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    caller_ctx: IdentityContext,
) -> tuple[bool, bool, dict[str, Any] | None]:
    lead_body = str(lead_msg.get("body") or "")
    try:
        canon_lead = raw_lead if is_canonical_terminal(raw_lead) else caller_ctx.normalize_terminal(raw_lead)
        routed_lead = caller_ctx.route_for_terminal(canon_lead)
    except (UnreachableMachineError, IdentityError) as exc:
        if lead_msg.get("id") and lead_msg.get("claim_token"):
            acked = _ack_answer_message(
                hub_client,
                str(lead_msg["id"]),
                status="queued",
                claim_token=str(lead_msg["claim_token"]),
                last_error=str(exc),
                consume_attempt=True,
            )
            return False, True, acked
        return False, True, lead_msg

    try:
        ok, res = hc_send(routed_lead, lead_body, if_status="idle", runner=hc_runner)
        if not ok and res.get("kind") == "status_mismatch":
            err_lower = str(res.get("message") or res.get("detail") or "").lower()
            is_done = "is done, not idle" in err_lower
            if not is_done and "blocked" not in err_lower and "unfinished draft" not in err_lower:
                try:
                    snap = hc_ls(all_terminals=True, runner=hc_runner)
                    idx = TerminalIndex.from_snapshot(snap, identity_ctx=caller_ctx)
                    matched = idx.match(canon_lead, live_only=True, allow_name=False)
                    if matched is not None and extract_status(matched)[0] == "done":
                        is_done = True
                except Exception:
                    pass
            if is_done:
                ok, res = hc_send(routed_lead, lead_body, if_status=None, runner=hc_runner)
    except (subprocess.TimeoutExpired, HerdrError, OSError) as exc:
        ok = False
        res = {"kind": "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "hc_error", "message": str(exc)}

    meta = _resolve_message_metadata(
        hub_client,
        from_addr=HUMAN_SENTINEL,
        to_addr=canon_lead,
        run=q_run,
        bead_id=bead_id,
        identity_ctx=caller_ctx,
    )
    target_to_addr = meta["to_addr"] or canon_lead
    target_to_agent = meta["to_agent"]
    if ok:
        if lead_msg.get("id") and lead_msg.get("claim_token"):
            ack_kwargs: dict[str, Any] = {
                "status": "delivered",
                "claim_token": str(lead_msg["claim_token"]),
                "delivered_to": canon_lead,
            }
            if target_to_addr != lead_msg.get("to_addr"):
                ack_kwargs["to_addr"] = target_to_addr
            if target_to_agent != lead_msg.get("to_agent"):
                ack_kwargs["to_agent"] = target_to_agent
            if meta["project"] != lead_msg.get("project"):
                ack_kwargs["project"] = meta["project"]
            acked = _ack_answer_message(hub_client, str(lead_msg["id"]), **ack_kwargs)
            return True, False, acked
        return True, False, lead_msg

    err_msg = str(res.get("message") or res)
    if lead_msg.get("id") and lead_msg.get("claim_token"):
        ack_kwargs = {
            "status": "queued",
            "claim_token": str(lead_msg["claim_token"]),
            "last_error": err_msg,
            "consume_attempt": classify_send_error(res) != "busy",
        }
        if target_to_addr != lead_msg.get("to_addr"):
            ack_kwargs["to_addr"] = target_to_addr
        if target_to_agent != lead_msg.get("to_agent"):
            ack_kwargs["to_agent"] = target_to_agent
        if meta["project"] != lead_msg.get("project"):
            ack_kwargs["project"] = meta["project"]
        acked = _ack_answer_message(hub_client, str(lead_msg["id"]), **ack_kwargs)
        return False, True, acked
    return False, True, lead_msg


def _sync_answer_to_bd(bd_client: BeadsHttpClient, bead_id: str, question_id: str, answer: str) -> None:
    """Record question answer comment and clear needs-human labels in bd."""
    bd_client.add_comment(bead_id, f"[Answer {question_id}] {answer}")
    if callable(getattr(bd_client, "update_issue", None)):
        try:
            bd_client.update_issue(bead_id, remove_labels=[STAGE_NEEDS_HUMAN, "needs-human"])
        except BeadsError:
            pass
    elif callable(getattr(bd_client, "remove_label", None)):
        for lbl in (STAGE_NEEDS_HUMAN, "needs-human"):
            try:
                bd_client.remove_label(bead_id, lbl)
            except BeadsError:
                pass


def answer_question(
    *,
    question_id: str,
    answer: str,
    hub_client: HubClient,
    bd_client: BeadsHttpClient,
    chosen: list[int] | None = None,
    force: bool = False,
    answer_source: str = "cli",
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Answer a pending question, reset hops, update bd, and notify terminal/lead."""
    caller_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    q_current = hub_client.get_question(question_id) if hasattr(hub_client, "get_question") else None
    _validate_question_before_answer(question_id, q_current, chosen, force, answer_source=answer_source)

    claim_owner = f"cli:{os.getpid()}"
    try:
        if callable(getattr(hub_client, "ack_message", None)):
            updated = hub_client.answer_question(
                question_id,
                answer,
                chosen=chosen,
                force=force,
                answer_source=answer_source,
                claim_owner=claim_owner,
            )
        else:
            updated = hub_client.answer_question(question_id, answer, chosen=chosen)
    except HubError as exc:
        if exc.status_code == 409:
            detail = str(getattr(exc, "detail", "") or exc)
            prefix = "question_already_answered:"
            if detail.lower().startswith(prefix):
                detail = detail[len(prefix) :].strip()
            raise CliError(
                detail,
                payload={"error": "question_already_answered", "question_id": question_id, "detail": detail},
            ) from exc
        if exc.status_code == 400 and "chosen" in str(exc).lower():
            raise CliError(
                str(exc),
                payload={"error": "chosen_out_of_range", "question_id": question_id, "detail": str(exc)},
            ) from exc
        raise

    raw_reply_msg = updated.get("reply_message") if isinstance(updated, dict) else None
    raw_lead_msg = updated.get("lead_message") if isinstance(updated, dict) else None
    reply_msg: dict[str, Any] | None = dict(raw_reply_msg) if isinstance(raw_reply_msg, dict) else None
    lead_msg: dict[str, Any] | None = dict(raw_lead_msg) if isinstance(raw_lead_msg, dict) else None
    question_out = (
        {k: v for k, v in updated.items() if k not in ("reply_message", "lead_message")}
        if isinstance(updated, dict)
        else updated
    )

    bead_id = str(updated["bead_id"])
    _sync_answer_to_bd(bd_client, bead_id, question_id, answer)

    delivered_to = ""
    delivery_error = ""
    queued = False
    final_msg: dict[str, Any] | None = reply_msg
    reply_text = f"[kind=note: terminal, do not reply with ack] Answer to {question_id} ({bead_id}): {answer}"
    targets: list[str] = []
    for raw_t in (updated.get("terminal"), updated.get("lead_addr")):
        clean_t = str(raw_t or "").strip()
        if not clean_t or clean_t == HUMAN_SENTINEL:
            continue
        if clean_t not in targets:
            targets.append(clean_t)

    q_run_id = str(updated.get("run_id") or "")
    q_run: dict[str, Any] | None = None
    if targets and q_run_id:
        try:
            q_run = hub_client.get_run(q_run_id)
        except (HubError, OSError):
            q_run = None

    if (
        targets
        and reply_msg is not None
        and reply_msg.get("id")
        and not reply_msg.get("claim_token")
        and reply_msg.get("status") == "queued"
        and callable(getattr(hub_client, "claim_message", None))
    ):
        try:
            reply_msg = hub_client.claim_message(str(reply_msg["id"]), owner=claim_owner)
        except HubError as exc:
            if exc.status_code == 409:
                fresh = next(
                    (m for m in hub_client.list_messages(bead_id=bead_id, limit=50) if m.get("id") == reply_msg["id"]),
                    None,
                )
                if isinstance(fresh, dict) and fresh.get("status") == "delivered":
                    return {
                        "question": question_out,
                        "delivered_to": str(fresh.get("to_addr") or ""),
                        "delivery_error": "",
                        "queued": False,
                        "message": fresh,
                    }
                return {
                    "question": question_out,
                    "delivered_to": "",
                    "delivery_error": str(exc),
                    "queued": True,
                    "message": fresh or reply_msg,
                    "error": "reply_queued_delivery_failed",
                    "detail": str(exc),
                }
            raise

    q_lead = str(updated.get("lead_addr") or "").strip()
    if not q_lead and q_run is not None:
        q_lead = str(q_run.get("lead_addr") or "").strip()

    def _delete_redundant_lead_msg() -> None:
        nonlocal lead_msg
        if lead_msg is None or not lead_msg.get("id"):
            return
        if lead_msg.get("claim_token") and callable(getattr(hub_client, "ack_message", None)):
            try:
                _ack_answer_message(
                    hub_client,
                    str(lead_msg["id"]),
                    status="queued",
                    claim_token=str(lead_msg["claim_token"]),
                    consume_attempt=False,
                )
            except (HubError, OSError):
                pass
        if callable(getattr(hub_client, "delete_message", None)):
            try:
                hub_client.delete_message(str(lead_msg["id"]))
            except (HubError, OSError):
                pass
        lead_msg = None

    attempts_log: list[tuple[str, str | None, str, str]] = []
    delivered_via_fallback_lead = False
    for raw_target in targets:
        try:
            canon_target = (
                raw_target if is_canonical_terminal(raw_target) else caller_ctx.normalize_terminal(raw_target)
            )
            routed_target = caller_ctx.route_for_terminal(canon_target)
        except (UnreachableMachineError, IdentityError) as exc:
            err_str = str(exc)
            delivery_error = err_str
            attempts_log.append((raw_target, None, "unreachable", err_str))
            continue

        try:
            ok, res = hc_send(routed_target, reply_text, runner=hc_runner)
        except (subprocess.TimeoutExpired, HerdrError, OSError) as exc:
            ok = False
            res = {
                "kind": "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "hc_error",
                "message": str(exc),
            }

        if ok:
            delivered_to = canon_target
            delivery_error = ""
            if raw_target != updated.get("terminal") and q_lead and raw_target == q_lead:
                delivered_via_fallback_lead = True
            meta = _resolve_message_metadata(
                hub_client,
                from_addr=HUMAN_SENTINEL,
                to_addr=canon_target,
                run=q_run,
                bead_id=bead_id,
                identity_ctx=caller_ctx,
            )
            target_to_addr = meta["to_addr"] or canon_target
            target_to_agent = meta["to_agent"] or (
                str(updated.get("agent") or "") if raw_target == updated.get("terminal") else ""
            )
            if reply_msg is not None and reply_msg.get("id") and reply_msg.get("claim_token"):
                ack_kwargs: dict[str, Any] = {
                    "status": "delivered",
                    "claim_token": str(reply_msg["claim_token"]),
                    "delivered_to": canon_target,
                }
                if target_to_addr != reply_msg.get("to_addr"):
                    ack_kwargs["to_addr"] = target_to_addr
                if target_to_agent != reply_msg.get("to_agent"):
                    ack_kwargs["to_agent"] = target_to_agent
                if meta["project"] != reply_msg.get("project"):
                    ack_kwargs["project"] = meta["project"]
                final_msg = _ack_answer_message(hub_client, str(reply_msg["id"]), **ack_kwargs)
            else:
                final_msg = hub_client.post_message(
                    from_addr=HUMAN_SENTINEL,
                    to_addr=target_to_addr,
                    body=reply_text,
                    bead_id=bead_id,
                    run_id=q_run_id,
                    kind="note",
                    mode="steer",
                    status="delivered",
                    from_agent=HUMAN_SENTINEL,
                    to_agent=target_to_agent,
                    project=meta["project"],
                )
            break

        err_msg = str(res.get("message") or res)
        delivery_error = err_msg
        attempts_log.append((raw_target, canon_target, classify_send_error(res), err_msg))

    if targets and not delivered_to:
        chosen_raw, chosen_canon, chosen_kind, chosen_err = attempts_log[-1]
        for entry in attempts_log:
            if entry[1] is not None and entry[2] != "dead":
                chosen_raw, chosen_canon, chosen_kind, chosen_err = entry
                break
        else:
            for entry in attempts_log:
                if entry[1] is not None:
                    chosen_raw, chosen_canon, chosen_kind, chosen_err = entry
                    break

        errors_summary = "; ".join(dict.fromkeys(e[3] for e in attempts_log if e[3]))
        delivery_error = errors_summary or chosen_err or "delivery failed"
        q_target = chosen_canon or (str(reply_msg.get("to_addr") or "").strip() if reply_msg else "") or chosen_raw
        if q_lead and (chosen_raw == q_lead or q_target == q_lead):
            _delete_redundant_lead_msg()
        meta = _resolve_message_metadata(
            hub_client,
            from_addr=HUMAN_SENTINEL,
            to_addr=q_target,
            run=q_run,
            bead_id=bead_id,
            identity_ctx=caller_ctx,
        )
        target_to_addr = meta["to_addr"] or q_target
        target_to_agent = meta["to_agent"] or (
            str(updated.get("agent") or "") if chosen_raw == updated.get("terminal") else ""
        )
        if reply_msg is not None and reply_msg.get("id") and reply_msg.get("claim_token"):
            ack_kwargs = {
                "status": "queued",
                "claim_token": str(reply_msg["claim_token"]),
                "last_error": delivery_error,
                "consume_attempt": chosen_kind != "busy",
            }
            if target_to_addr != reply_msg.get("to_addr"):
                ack_kwargs["to_addr"] = target_to_addr
            if target_to_agent != reply_msg.get("to_agent"):
                ack_kwargs["to_agent"] = target_to_agent
            if meta["project"] != reply_msg.get("project"):
                ack_kwargs["project"] = meta["project"]
            final_msg = _ack_answer_message(hub_client, str(reply_msg["id"]), **ack_kwargs)
        else:
            final_msg = hub_client.post_message(
                from_addr=HUMAN_SENTINEL,
                to_addr=target_to_addr,
                body=reply_text,
                bead_id=bead_id,
                run_id=q_run_id,
                kind="note",
                mode="steer",
                status="queued",
                from_agent=HUMAN_SENTINEL,
                to_agent=target_to_agent,
                project=meta["project"],
                last_error=delivery_error,
            )
        queued = True

    lead_notified = delivered_via_fallback_lead
    lead_queued = False
    final_lead_msg: dict[str, Any] | None = None
    if delivered_via_fallback_lead:
        _delete_redundant_lead_msg()
    elif lead_msg is not None and q_lead and q_lead != HUMAN_SENTINEL:
        lead_notified, lead_queued, final_lead_msg = _send_lead_notice(
            lead_msg=lead_msg,
            raw_lead=q_lead,
            bead_id=bead_id,
            q_run=q_run,
            hub_client=hub_client,
            hc_runner=hc_runner,
            caller_ctx=caller_ctx,
        )

    result: dict[str, Any] = {
        "question": question_out,
        "delivered_to": delivered_to,
        "delivery_error": delivery_error,
        "queued": queued,
        "message": final_msg,
    }
    if final_lead_msg is not None or lead_notified or lead_queued:
        result["lead_notified"] = lead_notified
        result["lead_queued"] = lead_queued
        result["lead_message"] = final_lead_msg
    if targets and not delivered_to:
        result["error"] = "reply_queued_delivery_failed" if queued else "answer_delivery_failed"
        result["detail"] = delivery_error
    return result
