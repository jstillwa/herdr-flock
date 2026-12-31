"""Completion and reconciliation commands (`complete`, `reconcile`)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from herdr_team._post_merge_check import handle_closed_bead_on_complete
from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, validate_agent_slug
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._clean_liveness import auto_teardown_temp_run, kill_completed_temp_terminal
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _extract_project_from_labels,
    _print_output,
    _resolve_active_run,
    _run_matches_bead,
    _strip_stage_labels,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._complete_notify import (
    _log_notify_warning,
    _notify_bead_cli_best_effort,
    _notify_lead_of_bead_event,
)
from herdr_team.commands.clean import clean_run
from herdr_team.commands.state import _read_memory_source
from herdr_team.config import TeamConfig
from herdr_team.handoffs import (
    VALID_HANDOFF_OUTCOMES,
    format_handoff_notice_suffix,
    parse_handoff_arg,
    persist_handoff_record,
    resolve_and_gate_handoff,
    resolve_handoff_inputs,
    split_csv_items,
)
from herdr_team.herdr import HcRunner, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, _utc_iso, discover_identity_context
from herdr_team.repo_knowledge import (
    parse_repo_knowledge_markdown,
    process_repo_knowledge_at_complete,
    read_repo_knowledge_source,
)

_PERSISTENT_RUN_RESET: dict[str, Any] = {
    "status": "running",
    "bead_id": "",
    "idle_since": None,
    "notified_idle_turn": -1,
    "working_since": None,
    "working_notified": False,
    "last_screen_sig": "",
    "screen_sig_streak": 0,
    "loop_notified": False,
    "stall_reason": "",
    "stall_detail": "",
    "stall_since": None,
    "turn_progressed_at": None,
    "stall_notified": False,
    "stall_auto_interrupted": False,
    "stall_dismissed": False,
}


@dataclass(frozen=True)
class CompleteRequest:
    """Inputs for completing a bead, recording handoffs, and tearing down worktrees."""

    bead_id: str
    hub_client: HubClient
    bd_client: BeadsHttpClient
    outcome: str = "review"
    note: str | None = None
    run_id: str | None = None
    teardown: bool = False
    keep_worktree: bool = False
    artifacts: Sequence[str] | None = None
    files: Sequence[str] | None = None
    verification: dict[str, Any] | None = None
    verify_cmd: str | None = None
    verify_exit_code: int | None = None
    verify_timeout_sec: float = 300.0
    next_step: str | None = None
    handoff: dict[str, Any] | None = None
    role_memory: str | None = None
    repo_knowledge: str | None = None
    cfg: TeamConfig | None = None
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None


def _coerce_complete_request(request: CompleteRequest | None, kwargs: dict[str, Any]) -> CompleteRequest:
    if request is not None:
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"complete_bead() cannot combine CompleteRequest with keyword arguments: {unexpected}")
        return request
    return CompleteRequest(**kwargs)


def _validate_complete_request(
    req: CompleteRequest,
) -> tuple[str, dict[str, Any] | None, tuple[list[str], list[str], str, dict[str, Any] | None]]:
    if req.outcome not in VALID_HANDOFF_OUTCOMES:
        raise CliError(f"Invalid outcome '{req.outcome}'", payload={"error": "invalid_outcome"})
    clean_bead_id = (req.bead_id or "").strip()
    if not clean_bead_id:
        raise CliError("Bead ID must be non-empty", payload={"error": "invalid_bead_id"})
    if req.role_memory is not None:
        if not isinstance(req.role_memory, str):
            raise CliError("role_memory must be a string", payload={"error": "invalid_role_memory"})
        if len(req.role_memory) > ROLE_MEMORY_CHAR_LIMIT:
            raise CliError(
                f"Role memory exceeds budget ({len(req.role_memory)} > {ROLE_MEMORY_CHAR_LIMIT} chars); "
                "rewrite tighter instead of appending",
                payload={
                    "error": "role_memory_too_large",
                    "length": len(req.role_memory),
                    "limit": ROLE_MEMORY_CHAR_LIMIT,
                },
            )
    if req.handoff is not None and not isinstance(req.handoff, dict):
        raise CliError("handoff must be an object", payload={"error": "invalid_handoff"})
    if isinstance(req.verify_timeout_sec, bool) or req.verify_timeout_sec <= 0:
        raise CliError("verify_timeout_sec must be > 0", payload={"error": "invalid_verify_timeout"})
    if req.verify_exit_code is not None and (
        isinstance(req.verify_exit_code, bool) or not isinstance(req.verify_exit_code, int)
    ):
        raise CliError("verify_exit_code must be an integer", payload={"error": "invalid_verification"})
    rk_spec = parse_repo_knowledge_markdown(req.repo_knowledge) if req.repo_knowledge is not None else None
    try:
        handoff_inputs = resolve_handoff_inputs(
            handoff=req.handoff,
            artifacts=req.artifacts,
            files=req.files,
            verification=req.verification,
            verify_cmd=req.verify_cmd,
            verify_exit_code=req.verify_exit_code,
            next_step=req.next_step,
        )
    except (ValueError, TypeError) as exc:
        raise CliError(str(exc), payload={"error": "invalid_handoff", "detail": str(exc)}) from exc
    return clean_bead_id, rk_spec, handoff_inputs


def _resolve_complete_target_run(
    req: CompleteRequest,
    clean_bead_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    explicit_run_id = (req.run_id or "").strip() or None
    env_run_id = os.environ.get("TEAM_RUN_ID", "").strip() or None
    if explicit_run_id is not None:
        return (
            _resolve_active_run(req.hub_client, run_id=explicit_run_id, bead_id=clean_bead_id, require_bead_match=True),
            None,
            explicit_run_id,
        )
    env_run: dict[str, Any] | None = None
    if env_run_id is not None:
        try:
            env_run = _resolve_active_run(req.hub_client, run_id=env_run_id)
        except HubError as exc:
            if exc.status_code != 404:
                raise
    if env_run is not None and _run_matches_bead(env_run, clean_bead_id):
        return env_run, env_run, None
    return _resolve_active_run(req.hub_client, bead_id=clean_bead_id), env_run, None


def _resolve_role_memory_agent(
    req: CompleteRequest,
    target_run: dict[str, Any] | None,
    env_run: dict[str, Any] | None,
    issue: dict[str, Any],
) -> str:
    if req.role_memory is None:
        return ""
    raw = str(
        (target_run or env_run or {}).get("agent") or os.environ.get("TEAM_AGENT_NAME") or issue.get("assignee") or ""
    ).strip()
    try:
        return validate_agent_slug(raw)
    except ValueError as exc:
        raise CliError(
            f"Cannot resolve valid agent slug for --role-memory ({raw!r}): {exc}",
            payload={"error": "invalid_role_memory_agent", "agent": raw},
        ) from exc


def _apply_complete_bead_labels_and_comment(
    req: CompleteRequest,
    clean_bead_id: str,
    existing_labels: set[str],
    effective_outcome: str,
    gate_info: dict[str, Any],
) -> None:
    if effective_outcome == "done":
        req.bd_client.close_issue(clean_bead_id, reason=req.note)
        _strip_stage_labels(req.bd_client, clean_bead_id, labels=existing_labels, ignore_errors=True)
        if req.note:
            req.bd_client.add_comment(clean_bead_id, req.note)
        return
    target_label = f"stage:{effective_outcome}"
    _strip_stage_labels(req.bd_client, clean_bead_id, labels=existing_labels, exclude=target_label, ignore_errors=True)
    if target_label not in existing_labels:
        req.bd_client.add_label(clean_bead_id, target_label)
    if gate_info["downgraded"]:
        gate_line = gate_info["reason"]
        body = f"{req.note.strip()}\n\n{gate_line}" if (req.note and req.note.strip()) else gate_line
        req.bd_client.add_comment(clean_bead_id, body)
    elif req.note:
        req.bd_client.add_comment(clean_bead_id, req.note)


def _update_complete_run_and_lease(
    req: CompleteRequest,
    clean_bead_id: str,
    target_run: dict[str, Any] | None,
    explicit_run_id: str | None,
    effective_outcome: str,
) -> dict[str, Any] | None:
    updated_run: dict[str, Any] | None = None
    if target_run is not None and (explicit_run_id is not None or target_run.get("status") in ("starting", "running")):
        if target_run.get("is_temp") is False:
            updated_run = req.hub_client.update_run(str(target_run["id"]), **_PERSISTENT_RUN_RESET)
        else:
            updated_run = req.hub_client.update_run(
                str(target_run["id"]), status="completed", outcome=effective_outcome, ended_at=_utc_iso()
            )
    if callable(getattr(req.hub_client, "release_bead_lease", None)):
        try:
            req.hub_client.release_bead_lease(
                clean_bead_id, run_id=str((target_run or {}).get("id") or ""), reason=f"completed:{req.outcome}"
            )
        except HubError as exc:
            if exc.status_code != 404:
                raise
    return updated_run


def _maybe_teardown_completed_run(
    req: CompleteRequest,
    run_for_teardown: dict[str, Any] | None,
    effective_outcome: str,
    id_ctx: IdentityContext | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    keep_policy = (
        str(run_for_teardown.get("keep_worktree") or "on_dirty").strip().lower()
        if run_for_teardown is not None
        else "on_dirty"
    )
    if run_for_teardown is None or not run_for_teardown.get("is_temp") or req.keep_worktree:
        return None, None, None
    has_worktree = bool(str(run_for_teardown.get("worktree") or "").strip())
    if not has_worktree:
        if effective_outcome == "done" or req.teardown:
            kill_res = kill_completed_temp_terminal(
                run_for_teardown,
                id_ctx=id_ctx,
                hc_runner=req.hc_runner,
            )
            if kill_res.get("terminal_killed") or kill_res.get("terminal_kill_error"):
                return (
                    None,
                    {"worktree_removed": False, **kill_res},
                    kill_res.get("terminal_kill_error") or None,
                )
        return None, None, None
    if not (
        run_for_teardown.get("worktree_kept")
        and effective_outcome in ("review", "done")
        and (req.teardown or keep_policy != "always")
    ):
        return None, None, None
    return auto_teardown_temp_run(
        run_for_teardown,
        hub_client=req.hub_client,
        teardown=req.teardown,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
        identity_ctx=id_ctx,
    )


def _format_complete_event_text(
    req: CompleteRequest,
    *,
    clean_bead_id: str,
    agent_name: str,
    effective_outcome: str,
    bead_run_for_notify: dict[str, Any] | None,
    post_merge_branch: str,
    post_merge_unmerged: dict[str, Any] | None,
    teardown_info: dict[str, Any] | None,
    teardown_error: str | None,
    contract: dict[str, Any],
    gate_info: dict[str, Any],
    repo_knowledge_result: dict[str, Any] | None,
) -> str:
    branch = str((bead_run_for_notify or {}).get("branch") or post_merge_branch or "").strip()
    branch_suffix = f", branch: {branch}" if branch else ""
    teardown_note = ""
    if teardown_error and teardown_info is not None and teardown_info.get("worktree_removed"):
        teardown_note = f" Worktree directory removed; branch cleanup failed ({teardown_error})."
    elif teardown_error:
        teardown_note = f" Worktree kept ({teardown_error})."
    elif (
        teardown_info is not None
        and teardown_info.get("worktree_removed")
        and teardown_info.get("branch_kept")
        and branch
    ):
        unmerged_cnt = int(teardown_info.get("unmerged_commit_count") or 0)
        count_note = f" ({unmerged_cnt} unmerged commit{'s' if unmerged_cnt != 1 else ''})" if unmerged_cnt > 0 else ""
        teardown_note = f" Worktree torn down; branch {branch} preserved{count_note}."
    elif teardown_info is not None and teardown_info.get("worktree_removed"):
        teardown_note = " Worktree removed."
    note_suffix = f" {req.note.strip()}" if req.note and req.note.strip() else ""
    handoff_suffix = format_handoff_notice_suffix(contract, gate_info)
    rk_suffix = ""
    if repo_knowledge_result is not None:
        rk_status = repo_knowledge_result.get("status")
        if rk_status == "committed":
            rk_suffix = f" Repo knowledge committed ({repo_knowledge_result.get('path')})."
        elif rk_status == "held":
            rk_suffix = (
                f" Repo knowledge held ({repo_knowledge_result.get('reason')}: {repo_knowledge_result.get('path')})."
            )
    post_merge_note = (
        f" Reopened closed bead to stage:review: {post_merge_unmerged['comment']}."
        if post_merge_unmerged is not None
        else ""
    )
    return (
        f"{agent_name} completed bead {clean_bead_id} (outcome: {effective_outcome}{branch_suffix})."
        f"{post_merge_note}{teardown_note}{note_suffix}{handoff_suffix}{rk_suffix}"
    )


def _run_shepherd_retro_best_effort(
    req: CompleteRequest,
    clean_bead_id: str,
    effective_outcome: str,
    contract: dict[str, Any],
) -> dict[str, Any] | None:
    if effective_outcome != "done" or not callable(getattr(req.hub_client, "run_shepherd_retro", None)):
        return None
    try:
        return req.hub_client.run_shepherd_retro(clean_bead_id, note=req.note or "", handoff=contract)
    except HubError as exc:
        if exc.status_code != 404:
            _log_notify_warning("shepherd retro failed on bead close", clean_bead_id, exc)
    except (httpx.HTTPError, OSError) as exc:
        _log_notify_warning("shepherd retro failed on bead close", clean_bead_id, exc)
    return None


def complete_bead(
    request: CompleteRequest | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Mark bead outcome, record structured handoff, enforce verification gate, and optionally tear down temp worktrees."""
    req = _coerce_complete_request(request, kwargs)
    clean_bead_id, rk_spec, (eff_artifacts, eff_files, eff_next, eff_ver_input) = _validate_complete_request(req)
    target_run, env_run, explicit_run_id = _resolve_complete_target_run(req, clean_bead_id)

    issue = req.bd_client.get_issue(clean_bead_id, include_comments=False)
    existing_labels = set(issue.get("labels") or ())
    role_memory_agent = _resolve_role_memory_agent(req, target_run, env_run, issue)

    id_ctx: IdentityContext | None = None
    try:
        id_ctx = discover_identity_context(hc_runner=req.hc_runner)
    except Exception:
        id_ctx = None

    effective_outcome, gate_info, contract = resolve_and_gate_handoff(
        hub_client=req.hub_client,
        bead_id=clean_bead_id,
        requested_outcome=req.outcome,
        artifacts=eff_artifacts,
        files=eff_files,
        next_step=eff_next,
        verification_input=eff_ver_input,
        target_run=target_run,
        id_ctx=id_ctx,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
        verify_timeout_sec=float(req.verify_timeout_sec),
    )

    post_merge_unmerged, fallback_notify_run, post_merge_branch = handle_closed_bead_on_complete(
        issue=issue,
        bead_id=clean_bead_id,
        note=req.note,
        gate_info=gate_info,
        existing_labels=existing_labels,
        hub_client=req.hub_client,
        bd_client=req.bd_client,
        target_run=target_run,
        env_run=env_run,
        cfg=req.cfg,
        id_ctx=id_ctx,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
    )
    if post_merge_unmerged is not None:
        effective_outcome = "review"
        contract["outcome"] = "review"
    else:
        _apply_complete_bead_labels_and_comment(req, clean_bead_id, existing_labels, effective_outcome, gate_info)
    updated_run = _update_complete_run_and_lease(req, clean_bead_id, target_run, explicit_run_id, effective_outcome)

    bead_run_for_notify = updated_run or target_run
    run_for_notify = bead_run_for_notify or env_run or fallback_notify_run
    if not str((run_for_notify or {}).get("lead_addr") or "").strip() and fallback_notify_run is not None:
        run_for_notify = fallback_notify_run
    agent_name = str((run_for_notify or {}).get("agent") or os.environ.get("TEAM_AGENT_NAME") or "worker").strip()
    eff_project = (
        str((run_for_notify or {}).get("project") or "").strip()
        or os.environ.get("TEAM_PROJECT", "").strip()
        or _extract_project_from_labels(existing_labels)
    )

    saved_handoff = persist_handoff_record(
        req.hub_client,
        bead_id=clean_bead_id,
        run_id=str((bead_run_for_notify or {}).get("id") or ""),
        agent=agent_name,
        project=eff_project,
        requested_outcome=req.outcome,
        contract=contract,
    )
    saved_role_memory = (
        req.hub_client.update_agent_state(role_memory_agent, project="global", memory_md=req.role_memory)
        if req.role_memory is not None and role_memory_agent
        else None
    )
    repo_knowledge_result = (
        process_repo_knowledge_at_complete(
            spec=rk_spec,
            bead_id=clean_bead_id,
            target_run=bead_run_for_notify or target_run,
            agent_name=agent_name,
            project=eff_project,
            hub_client=req.hub_client,
            bd_client=req.bd_client,
            cfg=req.cfg,
            id_ctx=id_ctx,
            cmd_runner=req.cmd_runner,
        )
        if rk_spec is not None
        else None
    )

    retro_info = _run_shepherd_retro_best_effort(req, clean_bead_id, effective_outcome, contract)

    td_updated, teardown_info, teardown_error = _maybe_teardown_completed_run(
        req, updated_run or target_run, effective_outcome, id_ctx
    )
    if td_updated is not None:
        updated_run = td_updated

    event_text = _format_complete_event_text(
        req,
        clean_bead_id=clean_bead_id,
        agent_name=agent_name,
        effective_outcome=effective_outcome,
        bead_run_for_notify=bead_run_for_notify,
        post_merge_branch=post_merge_branch,
        post_merge_unmerged=post_merge_unmerged,
        teardown_info=teardown_info,
        teardown_error=teardown_error,
        contract=contract,
        gate_info=gate_info,
        repo_knowledge_result=repo_knowledge_result,
    )
    _notify_lead_of_bead_event(
        req.hub_client,
        bead_id=clean_bead_id,
        event_text=event_text,
        run=run_for_notify,
        project=eff_project,
        hc_runner=req.hc_runner,
        identity_ctx=id_ctx,
    )

    result: dict[str, Any] = {
        "bead_id": clean_bead_id,
        "outcome": effective_outcome,
        "requested_outcome": req.outcome,
        "handoff": saved_handoff,
        "verification_gate": gate_info,
        "run": updated_run,
    }
    for key, val in (
        ("teardown", teardown_info),
        ("teardown_error", teardown_error),
        ("retro", retro_info),
        ("role_memory", saved_role_memory),
        ("repo_knowledge", repo_knowledge_result),
        ("post_merge_unmerged", post_merge_unmerged),
    ):
        if val is not None:
            result[key] = val
    return result


def reconcile_runs(
    *,
    hub_client: HubClient,
    hc_runner: HcRunner | None = None,
    cfg: TeamConfig | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Capture `hc ls --all --json` locally, enrich with core identity, and post to /reconcile."""
    del cfg
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    snapshot = hc_ls(all_terminals=True, runner=hc_runner)
    return hub_client.reconcile(id_ctx.enrich_snapshot(snapshot))


def _cmd_complete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    try:
        handoff_obj = parse_handoff_arg(getattr(args, "handoff", None))
    except FileNotFoundError as exc:
        raise CliError(str(exc), payload={"error": "handoff_file_not_found", "detail": str(exc)}) from exc
    except (ValueError, TypeError) as exc:
        raise CliError(str(exc), payload={"error": "invalid_handoff_json", "detail": str(exc)}) from exc
    raw_artifacts = getattr(args, "artifacts", None)
    raw_artifacts_csv = getattr(args, "artifacts_csv", None)
    eff_artifacts = (
        [*(raw_artifacts or []), *split_csv_items(raw_artifacts_csv)]
        if (raw_artifacts is not None or raw_artifacts_csv is not None)
        else None
    )
    raw_files = getattr(args, "files", None)
    raw_files_csv = getattr(args, "files_csv", None)
    eff_files = (
        [*(raw_files or []), *split_csv_items(raw_files_csv)]
        if (raw_files is not None or raw_files_csv is not None)
        else None
    )
    raw_role_memory = getattr(args, "role_memory", None)
    role_memory_text = _read_memory_source(raw_role_memory) if raw_role_memory is not None else None
    raw_rk_source = getattr(args, "repo_knowledge", None)
    repo_knowledge_text = read_repo_knowledge_source(raw_rk_source) if raw_rk_source is not None else None

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = complete_bead(
            CompleteRequest(
                bead_id=args.bead_id,
                hub_client=eff_hub,
                bd_client=eff_bd,
                outcome=args.outcome,
                note=args.note,
                run_id=args.run,
                teardown=bool(args.teardown),
                keep_worktree=bool(args.keep_worktree),
                artifacts=eff_artifacts,
                files=eff_files,
                verify_cmd=getattr(args, "verify_cmd", None),
                verify_exit_code=getattr(args, "verify_exit_code", None),
                verify_timeout_sec=float(getattr(args, "verify_timeout", 300.0)),
                next_step=getattr(args, "next_text", None),
                handoff=handoff_obj,
                role_memory=role_memory_text,
                repo_knowledge=repo_knowledge_text,
                cfg=ctx.cfg,
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
            )
        )
        _print_output(res, as_json)
        return 0


def _cmd_reconcile(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        _print_output(reconcile_runs(hub_client=eff_hub, hc_runner=ctx.hc_runner, cfg=ctx.cfg), as_json)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_comp = subparsers.add_parser("complete", help="Mark a bead and active run complete")
    p_comp.add_argument("bead_id")
    p_comp.add_argument("--outcome", choices=["review", "done", "failed", "needs-human"], default="review")
    p_comp.add_argument("--note", default=None)
    p_comp.add_argument("--run", default=None)
    p_comp.add_argument(
        "--teardown",
        action="store_true",
        help="Auto-commit dirty work, remove temp worktree, and preserve unmerged branch",
    )
    p_comp.add_argument("--keep-worktree", action="store_true", help="Retain temp worktree even when clean")
    p_comp.add_argument(
        "--artifact",
        action="append",
        dest="artifacts",
        default=None,
        help="Record an artifact path/SHA/URL (repeatable)",
    )
    p_comp.add_argument(
        "--artifacts", dest="artifacts_csv", default=None, help="Comma-separated artifact paths/SHAs/URLs"
    )
    p_comp.add_argument(
        "--file", action="append", dest="files", default=None, help="Record a changed file path (repeatable)"
    )
    p_comp.add_argument("--files", dest="files_csv", default=None, help="Comma-separated changed file paths")
    p_comp.add_argument(
        "--verify-cmd", default=None, help="Verification command run (or executed if --verify-exit-code is omitted)"
    )
    p_comp.add_argument("--verify-exit-code", type=int, default=None, help="Recorded exit code for --verify-cmd")
    p_comp.add_argument(
        "--verify-timeout", type=float, default=300.0, help="Timeout in seconds when executing --verify-cmd"
    )
    p_comp.add_argument("--next", dest="next_text", default=None, help="Recommended next step for Lead/reviewer")
    p_comp.add_argument("--handoff", default=None, help="Structured handoff JSON string or @path")
    p_comp.add_argument(
        "--role-memory",
        dest="role_memory",
        default=None,
        metavar="FILE|-",
        help="Rewrite the agent's global role memory document from markdown file or '-' for stdin",
    )
    p_comp.add_argument(
        "--repo-knowledge",
        default=None,
        metavar="FILE|-",
        help="Markdown file (or '-' for stdin) with YAML frontmatter path under .agent/project/ and current-truth text",
    )
    p_comp.add_argument("--json", action="store_true")
    p_comp.set_defaults(func=_cmd_complete)

    p_rec = subparsers.add_parser("reconcile", help="Reconcile hc ls --all snapshot with team-hub")
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(func=_cmd_reconcile)


__all__ = [
    "CompleteRequest",
    "_notify_bead_cli_best_effort",
    "_notify_lead_of_bead_event",
    "clean_run",
    "complete_bead",
    "reconcile_runs",
    "register",
]
