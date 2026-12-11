"""Assign command for delegating beads and tasks to persistent teammates."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from herdr_team.agents import validate_agent_slug
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands import spawn as _spawn_cmd
from herdr_team.commands._assign_dispatch import (
    _ack_dispatch_message,
    _apply_bead_claim_and_labels,
    _assign_result,
    _attempt_hc_send,
    _cancel_stale_other_dispatches,
    _discard_aborted_dispatch,
    _execute_persistent_assignment,
    _find_pending_dispatch,
    _force_release_relabel_comment,
    _has_older_pending_for_recipient,
    _raise_already_claimed,
    _release_dispatch_to_queued,
    _safe_get_message,
)
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_bd_client,
    open_hub_client,
)
from herdr_team.config import TeamConfig
from herdr_team.dispatch import build_assign_brief, select_persistent_target
from herdr_team.herdr import HcRunner, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, discover_identity_context
from herdr_team.teams import validate_project_slug
from herdr_team.terminals import TerminalIndex


def _build_assignment_index(
    *,
    cfg: TeamConfig,
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext | None,
    snapshot: dict[str, Any] | None,
    active_runs: list[dict[str, Any]] | None,
) -> tuple[IdentityContext, list[dict[str, Any]], TerminalIndex]:
    caller_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    raw_snap = snapshot if snapshot is not None else hc_ls(all_terminals=True, runner=hc_runner)
    eff_snap = (
        raw_snap
        if isinstance(raw_snap, dict) and "identity_version" in raw_snap
        else caller_ctx.enrich_snapshot(raw_snap)
    )
    eff_runs = (
        active_runs
        if active_runs is not None
        else (hub_client.list_runs(status="running", limit=500) + hub_client.list_runs(status="starting", limit=500))
    )
    index = TerminalIndex.from_snapshot(
        eff_snap,
        local_machine_hint=cfg.hub_machine,
        hub_machine=cfg.hub_machine,
        active_runs=eff_runs,
        identity_ctx=caller_ctx,
    )
    return caller_ctx, eff_runs, index


def assign_bead(
    *,
    agent_name: str,
    bead_id: str,
    cfg: TeamConfig,
    bd_client: BeadsHttpClient,
    hub_client: HubClient,
    project: str | None = None,
    note: str = "",
    mode: str = "send",
    spawn_if_missing: bool = False,
    force: bool = False,
    on_machine: str | None = None,
    repo: str | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: Any = None,
    agents_dirs: Sequence[str | Path] | None = None,
    identity_ctx: IdentityContext | None = None,
    matched_target: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    active_runs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assign a bead to a live persistent teammate, queuing FIFO if busy."""
    if mode not in ("send", "steer"):
        raise CliError(f"Invalid mode: {mode}", payload={"error": "invalid_mode"})
    clean_agent = validate_agent_slug(agent_name)
    clean_bead_id = (bead_id or "").strip()
    if not clean_bead_id:
        raise CliError("bead_id is required", payload={"error": "missing_bead_id"})

    bead = bd_client.get_issue(clean_bead_id, include_comments=True)
    eff_project = (project or "").strip()
    if not eff_project:
        for lbl in bead.get("labels") or []:
            lbl_str = str(lbl or "").strip()
            if lbl_str.startswith("project:"):
                candidate_proj = lbl_str.split(":", 1)[1].strip()
                if candidate_proj:
                    eff_project = candidate_proj
                    break
    if not eff_project:
        eff_project = os.environ.get("TEAM_PROJECT", "").strip()
    eff_project = validate_project_slug(eff_project, allow_empty=True)

    caller_ctx, eff_runs, index = _build_assignment_index(
        cfg=cfg,
        hub_client=hub_client,
        hc_runner=hc_runner,
        identity_ctx=identity_ctx,
        snapshot=snapshot,
        active_runs=active_runs,
    )
    matched = matched_target or select_persistent_target(
        index.collect_persistent_terminals(),
        index,
        agent=clean_agent,
        project=eff_project,
        on_machine=on_machine,
        default_machine=cfg.default_machine,
    )

    if matched is None:
        if spawn_if_missing:
            if force:
                _force_release_relabel_comment(bd_client, bead_id=clean_bead_id, bead=bead, new_agent=clean_agent)
                if callable(getattr(hub_client, "release_bead_lease", None)):
                    try:
                        hub_client.release_bead_lease(clean_bead_id, reason="reassigned")
                    except HubError as exc:
                        if exc.status_code != 404:
                            raise
                for active_r in hub_client.list_runs(bead_id=clean_bead_id, limit=50):
                    if active_r.get("status") in ("starting", "running"):
                        if active_r.get("is_temp") is False:
                            hub_client.update_run(str(active_r["id"]), bead_id="")
                        else:
                            hub_client.update_run(str(active_r["id"]), status="aborted", outcome="reassigned")
            spawn_res = _spawn_cmd.spawn_worker(
                agent=clean_agent,
                bead_id=clean_bead_id,
                cfg=cfg,
                hub_client=hub_client,
                bd_client=bd_client,
                on=on_machine,
                repo=repo,
                project=eff_project or None,
                task_extra=note.strip() or None,
                hc_runner=hc_runner,
                cmd_runner=cmd_runner,
                agent_dirs=list(agents_dirs) if agents_dirs is not None else None,
                identity_ctx=caller_ctx,
            )
            return {
                **spawn_res,
                "assigned": True,
                "reused": False,
                "spawned": True,
                "agent": clean_agent,
                "bead_id": clean_bead_id,
                "terminal": str(spawn_res.get("terminal") or ""),
                "run_id": str((spawn_res.get("run") or {}).get("id") or ""),
            }
        raise CliError(
            f"No live persistent terminal found for agent '{clean_agent}'",
            exit_code=1,
            payload={
                "error": "no_live_persistent_agent",
                "agent": clean_agent,
                "bead_id": clean_bead_id,
                "hint": "Use --spawn-if-missing, team spawn, or Load Team first.",
            },
        )

    latest_handoff: dict[str, Any] | None = None
    list_handoffs_fn = getattr(hub_client, "list_handoffs", None)
    if callable(list_handoffs_fn):
        try:
            handoffs = list_handoffs_fn(bead_id=clean_bead_id, limit=1)
            if isinstance(handoffs, list) and handoffs:
                cand = handoffs[0]
                if isinstance(cand, dict) and str(cand.get("bead_id") or clean_bead_id).strip() == clean_bead_id:
                    latest_handoff = cand
        except Exception:
            latest_handoff = None

    return _execute_persistent_assignment(
        clean_agent=clean_agent,
        clean_bead_id=clean_bead_id,
        bead=bead,
        message_body=build_assign_brief(clean_bead_id, bead, note=note, latest_handoff=latest_handoff),
        matched=matched,
        eff_project=eff_project,
        mode=mode,
        force=force,
        cfg=cfg,
        bd_client=bd_client,
        hub_client=hub_client,
        index=index,
        active_runs=eff_runs,
        caller_ctx=caller_ctx,
        hc_runner=hc_runner,
    )


def assign_task(
    *,
    agent_name: str,
    task: str,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None = None,
    project: str | None = None,
    mode: str = "send",
    on_machine: str | None = None,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
    matched_target: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    active_runs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Dispatch a bead-less task to a live persistent teammate through the durable assignment path."""
    if mode not in ("send", "steer"):
        raise CliError(f"Invalid mode: {mode}", payload={"error": "invalid_mode"})
    clean_agent = validate_agent_slug(agent_name)
    clean_task = (task or "").strip()
    if not clean_task:
        raise CliError("task is required", payload={"error": "missing_task"})

    eff_project = validate_project_slug(
        (project or "").strip() or os.environ.get("TEAM_PROJECT", "").strip(),
        allow_empty=True,
    )
    caller_ctx, eff_runs, index = _build_assignment_index(
        cfg=cfg,
        hub_client=hub_client,
        hc_runner=hc_runner,
        identity_ctx=identity_ctx,
        snapshot=snapshot,
        active_runs=active_runs,
    )
    matched = matched_target or select_persistent_target(
        index.collect_persistent_terminals(),
        index,
        agent=clean_agent,
        project=eff_project,
        on_machine=on_machine,
        default_machine=cfg.default_machine,
    )
    if matched is None:
        raise CliError(
            f"No live persistent terminal found for agent '{clean_agent}'",
            exit_code=1,
            payload={"error": "no_live_persistent_agent", "agent": clean_agent},
        )
    return _execute_persistent_assignment(
        clean_agent=clean_agent,
        clean_bead_id="",
        bead=None,
        message_body=clean_task,
        matched=matched,
        eff_project=eff_project,
        mode=mode,
        force=False,
        cfg=cfg,
        bd_client=bd_client,
        hub_client=hub_client,
        index=index,
        active_runs=eff_runs,
        caller_ctx=caller_ctx,
        hc_runner=hc_runner,
    )


def _cmd_assign(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        res = assign_bead(
            agent_name=args.agent,
            bead_id=args.bead_id,
            cfg=ctx.cfg,
            bd_client=eff_bd,
            hub_client=eff_hub,
            project=args.project,
            note=args.note,
            mode=args.mode,
            spawn_if_missing=args.spawn_if_missing,
            force=bool(getattr(args, "force", False)),
            on_machine=args.machine,
            repo=args.repo,
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            agents_dirs=ctx.agent_dirs,
        )
        _print_output(
            res,
            as_json,
            lambda r: (
                f"Assigned {r['bead_id']} to {r['agent']} ({r['terminal']})"
                + (
                    f" [queued: {r['delivery_error']}]"
                    if r.get("error") and r.get("queued")
                    else (
                        f" [error: {r['detail']}]"
                        if r.get("error")
                        else (" [queued]" if r.get("queued") else (" [spawned]" if r.get("spawned") else ""))
                    )
                )
            ),
        )
        return 1 if res.get("error") else 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_assign = subparsers.add_parser(
        "assign",
        help="Assign a bead to a live persistent teammate (queuing FIFO if busy)",
    )
    p_assign.add_argument("agent")
    p_assign.add_argument("bead_id")
    p_assign.add_argument("--project", default=None)
    p_assign.add_argument("--note", default="")
    p_assign.add_argument("--mode", choices=["send", "steer"], default="send")
    p_assign.add_argument("--on", dest="machine", default=None)
    p_assign.add_argument("--repo", default=None)
    p_assign.add_argument("--spawn-if-missing", action="store_true")
    p_assign.add_argument("--force", action="store_true")
    p_assign.add_argument("--json", action="store_true")
    p_assign.set_defaults(func=_cmd_assign)


__all__ = [
    "_ack_dispatch_message",
    "_apply_bead_claim_and_labels",
    "_assign_result",
    "_attempt_hc_send",
    "_build_assignment_index",
    "_cancel_stale_other_dispatches",
    "_discard_aborted_dispatch",
    "_execute_persistent_assignment",
    "_find_pending_dispatch",
    "_force_release_relabel_comment",
    "_has_older_pending_for_recipient",
    "_raise_already_claimed",
    "_release_dispatch_to_queued",
    "_safe_get_message",
    "assign_bead",
    "assign_task",
    "register",
]
