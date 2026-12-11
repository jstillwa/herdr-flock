"""Lead notification helpers for `team complete` and bead status transitions."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from herdr_team.commands import messaging as _messaging_cmd
from herdr_team.commands._common import (
    CallerTerminalContext,
    CliError,
    _make_hub_client,
    _resolve_active_run,
    _resolve_caller_terminal_context,
    _resolve_message_metadata,
)
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner, HerdrError
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    IdentityContext,
    IdentityError,
    TargetUnresolvedError,
    discover_identity_context,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.terminals import TerminalIndex

_NOTIFY_ERRORS = (CliError, HubError, HerdrError, IdentityError, httpx.HTTPError, OSError)
_NOTIFY_SEND_ERRORS = (*_NOTIFY_ERRORS, RuntimeError)


def _log_notify_warning(context: str, bead_id: str, exc: BaseException) -> None:
    print(f"team warning: {context} for {bead_id}: {type(exc).__name__}: {exc}", file=sys.stderr)


def _resolve_caller_lead_context(
    hub_client: HubClient,
    *,
    bead_id: str,
    raw_terminal: str,
    id_ctx: IdentityContext,
    bead_project: str = "",
    hc_runner: HcRunner | None = None,
    hub_machine: str = "",
) -> tuple[CallerTerminalContext, str]:
    """Resolve caller terminal context and fallback lead target from HC_TERMINAL_ID."""
    sender = id_ctx.normalize_terminal(raw_terminal)
    caller_info = _resolve_caller_terminal_context(
        sender=sender,
        hub_client=hub_client,
        caller_ctx=id_ctx,
        hc_runner=hc_runner,
        hub_machine=hub_machine,
    )
    active_run = caller_info.run
    eff_lead = str((active_run or {}).get("lead_addr") or caller_info.caller_parent or "").strip()
    is_top_lead = (
        active_run is not None
        and active_run.get("is_temp") is False
        and not str(active_run.get("lead_addr") or "").strip()
        and not caller_info.caller_parent
    )
    if (
        not eff_lead
        and not is_top_lead
        and caller_info.index is not None
        and (caller_info.caller_project or caller_info.caller_cwd)
    ):
        clean_bead_proj = str(bead_project or "").strip()
        caller_proj = str((active_run or {}).get("project") or "").strip() or caller_info.caller_project
        if clean_bead_proj and caller_proj and clean_bead_proj != caller_proj:
            return caller_info, ""
        try:
            _, eff_lead = caller_info.index.resolve_target(
                "lead",
                project=caller_proj or os.environ.get("TEAM_PROJECT", "").strip(),
                lead_env="",
                hub_client=hub_client,
                caller_parent=caller_info.caller_parent,
                caller_cwd=caller_info.caller_cwd,
            )
        except TargetUnresolvedError:
            eff_lead = ""
        except _NOTIFY_ERRORS as exc:
            _log_notify_warning("lead resolution failed during lead notification", bead_id, exc)
            eff_lead = ""
    return caller_info, eff_lead


def _notify_bead_cli_best_effort(
    cfg: TeamConfig,
    *,
    hub_client: HubClient | None,
    bead_id: str,
    build_text: Callable[[str], str],
    bead_project: str = "",
    hc_runner: HcRunner | None = None,
) -> None:
    if os.environ.get("TEAM_IS_LEAD", "").strip() == "1":
        return
    env_lead = os.environ.get("TEAM_LEAD_ADDR", "").strip()
    env_run_id = os.environ.get("TEAM_RUN_ID", "").strip()
    env_term = os.environ.get("HC_TERMINAL_ID", "").strip()
    env_agent = os.environ.get("TEAM_AGENT_NAME", "").strip()
    if hub_client is None and not env_lead and not env_run_id and not env_term:
        return
    notify_hub = hub_client
    own_notify_hub = False
    try:
        if notify_hub is None:
            if not Path(cfg.hub_token_file).expanduser().is_file():
                return
            try:
                notify_hub = _make_hub_client(cfg, timeout=2.0)
            except (CliError, OSError, ValueError) as exc:
                _log_notify_warning("hub client setup failed during lead notification", bead_id, exc)
                return
            own_notify_hub = True
        active_run = None
        try:
            active_run = _resolve_active_run(notify_hub, run_id=env_run_id or None, bead_id=bead_id)
        except (CliError, HubError, httpx.HTTPError, OSError) as exc:
            _log_notify_warning("active run lookup failed during lead notification", bead_id, exc)
        if active_run is not None and not env_run_id and active_run.get("status") not in ("starting", "running"):
            active_run = None
        id_ctx: IdentityContext | None = None
        caller_info = CallerTerminalContext()
        fallback_lead = ""
        if active_run is None and env_term and env_term not in (HUMAN_SENTINEL, *SERVICE_SENDERS):
            try:
                id_ctx = discover_identity_context(hc_runner=hc_runner)
                caller_info, fallback_lead = _resolve_caller_lead_context(
                    notify_hub,
                    bead_id=bead_id,
                    raw_terminal=env_term,
                    id_ctx=id_ctx,
                    bead_project=bead_project,
                    hc_runner=hc_runner,
                    hub_machine=cfg.hub_machine,
                )
                active_run = caller_info.run
            except _NOTIFY_ERRORS as exc:
                _log_notify_warning("terminal run lookup failed during lead notification", bead_id, exc)
                active_run = None
        clean_bead_proj = str(bead_project or "").strip()
        run_proj = str((active_run or {}).get("project") or "").strip() or caller_info.caller_project
        if clean_bead_proj and run_proj and clean_bead_proj != run_proj:
            print(
                f"team warning: skipping cross-project lead notification for {bead_id} "
                f"(bead project={clean_bead_proj!r}, run project={run_proj!r})",
                file=sys.stderr,
            )
            return
        eff_lead = str((active_run or {}).get("lead_addr") or fallback_lead or env_lead or "").strip()
        if not eff_lead:
            return
        agent_name = (
            env_agent or str((active_run or {}).get("agent") or "").strip() or caller_info.caller_agent or "worker"
        )
        _notify_lead_of_bead_event(
            notify_hub,
            bead_id=bead_id,
            event_text=build_text(agent_name),
            run=active_run,
            project=clean_bead_proj or run_proj,
            hc_runner=hc_runner,
            identity_ctx=id_ctx,
            lead_addr=eff_lead,
            from_agent=caller_info.caller_agent,
        )
    except _NOTIFY_ERRORS as exc:
        _log_notify_warning("lead notification failed", bead_id, exc)
    finally:
        if own_notify_hub and notify_hub is not None:
            try:
                notify_hub.close()
            except (HubError, httpx.HTTPError, OSError) as exc:
                _log_notify_warning("hub client close failed after lead notification", bead_id, exc)


def _queue_lead_notification_fallback(
    hub_client: HubClient,
    *,
    bead_id: str,
    event_text: str,
    sender: str,
    lead_addr: str,
    run: dict[str, Any] | None,
    run_id: str,
    eff_project: str,
    fallback_from_agent: str,
    identity_ctx: IdentityContext | None,
) -> dict[str, Any] | None:
    try:
        prefix = "[kind=report: terminal, do not reply with ack]"
        wire_msg = event_text if event_text.lstrip().startswith(prefix) else f"{prefix} {event_text}"
        meta = {"from_agent": fallback_from_agent, "to_agent": "", "to_addr": lead_addr, "project": eff_project}
        try:
            meta = _resolve_message_metadata(
                hub_client,
                from_addr=sender,
                to_addr=lead_addr,
                run=run,
                bead_id=bead_id,
                project=eff_project,
                identity_ctx=identity_ctx,
            )
        except _NOTIFY_ERRORS as meta_exc:
            _log_notify_warning("message metadata lookup failed during lead notification", bead_id, meta_exc)
        queued_msg = hub_client.post_message(
            from_addr=sender,
            to_addr=meta["to_addr"] or lead_addr,
            body=wire_msg,
            bead_id=bead_id,
            run_id=run_id,
            kind="report",
            mode="send",
            status="queued",
            from_agent=meta["from_agent"] or fallback_from_agent,
            to_agent=meta["to_agent"],
            project=meta["project"] or eff_project,
        )
        return {
            "sent": False,
            "queued": True,
            "target": lead_addr,
            "mode": "send",
            "kind": "report",
            "message": queued_msg,
        }
    except (HubError, httpx.HTTPError, OSError) as queue_exc:
        _log_notify_warning("fallback lead notification queueing failed", bead_id, queue_exc)
        return None


def _notify_lead_of_bead_event(
    hub_client: HubClient,
    *,
    bead_id: str,
    event_text: str,
    run: dict[str, Any] | None = None,
    project: str = "",
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
    lead_addr: str = "",
    from_agent: str = "",
) -> dict[str, Any] | None:
    raw_lead = str((run or {}).get("lead_addr") or lead_addr or os.environ.get("TEAM_LEAD_ADDR") or "").strip()
    env_terminal = os.environ.get("HC_TERMINAL_ID", "").strip()
    id_ctx = identity_ctx
    if id_ctx is None:
        try:
            id_ctx = discover_identity_context(hc_runner=hc_runner)
        except (HerdrError, IdentityError, OSError) as exc:
            _log_notify_warning("identity discovery failed during lead notification", bead_id, exc)
            id_ctx = None

    caller_info = CallerTerminalContext()
    if not raw_lead and env_terminal and env_terminal not in (HUMAN_SENTINEL, *SERVICE_SENDERS) and id_ctx is not None:
        try:
            caller_info, resolved_lead = _resolve_caller_lead_context(
                hub_client,
                bead_id=bead_id,
                raw_terminal=env_terminal,
                id_ctx=id_ctx,
                bead_project=project,
                hc_runner=hc_runner,
            )
            if run is None and caller_info.run is not None:
                run = caller_info.run
            raw_lead = str((run or {}).get("lead_addr") or resolved_lead or "").strip()
        except _NOTIFY_ERRORS as exc:
            _log_notify_warning("terminal run lookup failed during lead notification", bead_id, exc)
            return None

    run_terminal_raw = str((run or {}).get("terminal") or "").strip()

    def _norm_term(val: str, *, allow_human: bool = False) -> str:
        if not val:
            return ""
        if allow_human and val == HUMAN_SENTINEL:
            return HUMAN_SENTINEL
        if is_canonical_terminal(val):
            return val
        return id_ctx.normalize_terminal(val, allow_empty=True, allow_human=allow_human) if id_ctx is not None else val

    run_terminal = (
        qualify_run_terminal((run or {}).get("machine") or "", run_terminal_raw, identity_ctx=id_ctx)
        if run_terminal_raw
        else ""
    )
    norm_env_term = _norm_term(env_terminal)
    lead_addr = _norm_term(raw_lead, allow_human=True)
    term_idx = TerminalIndex.from_snapshot(
        {"local_machine": id_ctx.own_machine if id_ctx is not None else str((run or {}).get("machine") or "")},
        identity_ctx=id_ctx,
    )
    if (
        not lead_addr
        or lead_addr == HUMAN_SENTINEL
        or term_idx.same_terminal(lead_addr, norm_env_term)
        or term_idx.same_terminal(lead_addr, run_terminal)
    ):
        return None
    sender = norm_env_term or run_terminal or HUMAN_SENTINEL
    run_id = str((run or {}).get("id") or os.environ.get("TEAM_RUN_ID") or "").strip()
    eff_project = (
        (project or "").strip()
        or str((run or {}).get("project") or "").strip()
        or caller_info.caller_project
        or os.environ.get("TEAM_PROJECT", "").strip()
    )
    caller_proj = str((run or {}).get("project") or "").strip() or caller_info.caller_project
    if project and caller_proj and project.strip() != caller_proj:
        print(
            f"team warning: skipping cross-project lead notification for {bead_id} "
            f"(bead project={project.strip()!r}, run project={caller_proj!r})",
            file=sys.stderr,
        )
        return None
    if eff_project and callable(getattr(hub_client, "list_runs", None)):
        try:
            active_runs = list(hub_client.list_runs(status="running", limit=200) or ()) + list(
                hub_client.list_runs(status="starting", limit=200) or ()
            )
            lead_run = term_idx.match_run(lead_addr, runs=active_runs)
            lead_project = str((lead_run or {}).get("project") or "").strip()
            if lead_project and lead_project != eff_project:
                print(
                    f"team warning: skipping cross-project lead notification to {lead_addr} "
                    f"(lead project={lead_project!r}, event project={eff_project!r}) for {bead_id}",
                    file=sys.stderr,
                )
                return None
        except _NOTIFY_ERRORS as exc:
            _log_notify_warning("lead project check failed during lead notification", bead_id, exc)
    try:
        return _messaging_cmd.send_message(
            target=lead_addr,
            message=event_text,
            hub_client=hub_client,
            bd_client=None,
            from_addr=sender,
            mode="send",
            kind="report",
            bead_id=bead_id,
            run_id=run_id,
            queue_on_busy=True,
            project=eff_project,
            hc_runner=hc_runner,
            identity_ctx=id_ctx,
        )
    except _NOTIFY_SEND_ERRORS as exc:
        _log_notify_warning("direct lead notification failed, falling back to queue", bead_id, exc)
        fallback_from_agent = str(
            (run or {}).get("agent")
            or from_agent
            or caller_info.caller_agent
            or os.environ.get("TEAM_AGENT_NAME")
            or ""
        ).strip()
        return _queue_lead_notification_fallback(
            hub_client,
            bead_id=bead_id,
            event_text=event_text,
            sender=sender,
            lead_addr=lead_addr,
            run=run,
            run_id=run_id,
            eff_project=eff_project,
            fallback_from_agent=fallback_from_agent,
            identity_ctx=id_ctx,
        )
