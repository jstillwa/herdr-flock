"""Cross-host and same-host agent migration command (`team move`)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from herdr_team.agents import VALID_HARNESSES
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._common import CliError
from herdr_team.commands._move_cli import format_transfer_text, register_move_commands
from herdr_team.commands._move_preflight import (
    PreparedMove,
    ResolvedTarget,
    discover_lead_children,
    resolve_source_target,
    verify_destination_reachable,
)
from herdr_team.commands._move_prepare import prepare_move_member, prepare_team_members
from herdr_team.commands._move_session import (
    build_cutover_result,
    build_dry_run_member,
    build_move_recovery_error,
    extract_member_session,
    materialize_member_session,
    reparent_live_children_to_lead,
    retarget_member_delivery,
    wait_for_terminals_idle,
)
from herdr_team.commands.spawn import SpawnRequest, _seed_resumed_watermarks, spawn_agent
from herdr_team.commands.stop import stop_run_or_terminal
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_ls
from herdr_team.hub_client import HubClient
from herdr_team.identity import IdentityContext, discover_identity_context
from herdr_team.summaries import detect_harness
from herdr_team.terminals import is_live_terminal, normalize_repo_path


@dataclass(frozen=True)
class MoveRequest:
    """Inputs for migrating a live agent (or whole team) to a target host."""

    target: str
    on: str
    cfg: TeamConfig
    hub_client: HubClient
    bd_client: BeadsHttpClient | None = None
    repo: str | None = None
    override_harness: str | None = None
    override_model: str | None = None
    override_thinking: str | None = None
    bypass_permissions: bool = False
    team: bool = False
    force: bool = False
    wait_timeout_sec: float = 90.0
    title: str | None = None
    dry_run: bool = False
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    agent_dirs: list[str | Path] | None = None
    identity_ctx: IdentityContext | None = None
    launch_probe_delay_sec: float | None = None
    poll_interval_sec: float = 1.0


@dataclass(frozen=True)
class ResumeRequest:
    """Inputs for resuming a live or recently exited/orphaned agent (or --team)."""

    target: str
    cfg: TeamConfig
    hub_client: HubClient
    on: str | None = None
    bd_client: BeadsHttpClient | None = None
    repo: str | None = None
    override_harness: str | None = None
    override_model: str | None = None
    override_thinking: str | None = None
    bypass_permissions: bool = False
    team: bool = False
    force: bool = False
    wait_timeout_sec: float = 90.0
    title: str | None = None
    dry_run: bool = False
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    agent_dirs: list[str | Path] | None = None
    identity_ctx: IdentityContext | None = None
    launch_probe_delay_sec: float | None = None
    poll_interval_sec: float = 1.0


@dataclass(frozen=True)
class SwapRequest:
    """Inputs for relaunching a live or exited/orphaned agent into a new harness on its current host."""

    target: str
    harness: str
    cfg: TeamConfig
    hub_client: HubClient
    bd_client: BeadsHttpClient | None = None
    model: str | None = None
    thinking: str | None = None
    bypass_permissions: bool = False
    repo: str | None = None
    force: bool = False
    wait_timeout_sec: float = 90.0
    title: str | None = None
    dry_run: bool = False
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    agent_dirs: list[str | Path] | None = None
    identity_ctx: IdentityContext | None = None
    launch_probe_delay_sec: float | None = None
    poll_interval_sec: float = 1.0


def _coerce_move_request(request: MoveRequest | None, kwargs: dict[str, Any]) -> MoveRequest:
    if request is not None:
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"move_agent() cannot combine MoveRequest with keyword arguments: {unexpected}")
        return request
    return MoveRequest(**kwargs)


def _coerce_resume_request(request: ResumeRequest | None, kwargs: dict[str, Any]) -> ResumeRequest:
    if request is not None:
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"resume_agent() cannot combine ResumeRequest with keyword arguments: {unexpected}")
        return request
    return ResumeRequest(**kwargs)


def _coerce_swap_request(request: SwapRequest | None, kwargs: dict[str, Any]) -> SwapRequest:
    if request is not None:
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"swap_agent() cannot combine SwapRequest with keyword arguments: {unexpected}")
        return request
    return SwapRequest(**kwargs)


def _target_shares_cwd_with_peer(target: ResolvedTarget, snap: dict[str, Any]) -> bool:
    t_cwds = {normalize_repo_path(c) for c in target.cwds if normalize_repo_path(c)}
    if not t_cwds:
        return False
    for term in snap.get("terminals") or ():
        if not isinstance(term, dict) or not is_live_terminal(term):
            continue
        t_addr = str(term.get("address") or "").strip()
        if t_addr in (target.canon_terminal, target.route_terminal, target.bare_id):
            continue
        if (detect_harness(term) or "").strip().lower() != target.src_harness:
            continue
        term_cwd = normalize_repo_path(str(term.get("cwd") or ""))
        if term_cwd and term_cwd in t_cwds:
            return True
    return False


def _confirm_source_stopped_for_cutover(
    prep: PreparedMove,
    stop_res: dict[str, Any],
    *,
    old_run_id: str,
    hc_runner: HcRunner | None,
) -> None:
    if stop_res.get("killed_terminal") is True:
        return
    confirmed_dead = False
    probe_error = ""
    try:
        info = hc_get(prep.target.route_terminal, runner=hc_runner)
        if isinstance(info, dict) and not is_live_terminal(info):
            confirmed_dead = True
    except HerdrError as exc:
        if getattr(exc, "kind", "") == "not_found" or "not found" in str(exc).lower():
            confirmed_dead = True
        else:
            probe_error = str(exc)
    if confirmed_dead:
        return
    detail = stop_res.get("kill_note") or probe_error or "source terminal still live"
    raise CliError(
        f"Cannot cut over '{prep.target.canon_terminal}': failed to confirm source termination ({detail}); "
        "replacement was not spawned",
        payload={
            "error": "cutover_source_kill_failed",
            "detail": str(detail),
            "old_run_id": old_run_id,
            "old_terminal": prep.target.canon_terminal,
            "stop": stop_res,
            "replacement_spawned": False,
        },
        exit_code=1,
    )


def _execute_cutover_one(
    prep: PreparedMove,
    read_res: dict[str, Any],
    materialized: dict[str, Any],
    req: MoveRequest | ResumeRequest,
    identity_ctx: IdentityContext,
    *,
    bound_lead_override: str | None = None,
    action: str = "move",
) -> dict[str, Any]:
    eff_prep = prep
    if bound_lead_override is not None and not prep.is_lead:
        eff_prep = replace(
            prep,
            lead_addr_for_spawn=bound_lead_override,
            parent_addr_for_spawn=bound_lead_override if bound_lead_override != "human" else "",
        )

    old_run = eff_prep.target.run or {}
    old_run_id = str(old_run.get("id") or "").strip()
    old_run_status = str(old_run.get("status") or "").strip()
    should_stop = eff_prep.target.is_live or old_run_status in ("starting", "running", "launch_stalled")
    if should_stop:
        stop_target = old_run_id or eff_prep.target.route_terminal
        if action == "swap":
            stop_reason = f"swapped harness to {eff_prep.target_harness}"
        elif action == "resume":
            stop_reason = f"resumed on {eff_prep.dest_machine_display}"
        else:
            stop_reason = f"moved to {eff_prep.dest_machine_display}"
        stop_res = stop_run_or_terminal(
            target=stop_target,
            reason=stop_reason,
            hub_client=req.hub_client,
            hc_runner=req.hc_runner,
            identity_ctx=identity_ctx,
        )
        if eff_prep.target.is_live:
            _confirm_source_stopped_for_cutover(eff_prep, stop_res, old_run_id=old_run_id, hc_runner=req.hc_runner)
    else:
        stop_res = {
            "run_id": old_run_id or None,
            "terminal": eff_prep.target.canon_terminal,
            "reason": "already exited",
            "killed_terminal": False,
        }

    src_host_label = eff_prep.target.src_hc_on or "local"
    extra_sections: list[str] | None = None
    if materialized.get("mode") != "fast_path":
        verb_label = {"resume": "Resumed", "swap": "Swapped"}.get(action, "Migrated")
        extra_sections = [
            (
                f"Session Migration Context:\n{verb_label} from {src_host_label} ({eff_prep.target.src_harness}) "
                f"to {eff_prep.dest_machine_display} ({eff_prep.target_harness}) in {eff_prep.dest_repo}."
            )
        ]

    spawn_req = SpawnRequest(
        agent=eff_prep.profile.slug,
        bead_id=eff_prep.bead_id,
        cfg=req.cfg,
        hub_client=req.hub_client,
        bd_client=req.bd_client,
        on=eff_prep.dest_hc_on or "local",
        repo=eff_prep.dest_repo,
        project=eff_prep.project,
        lead=eff_prep.lead_addr_for_spawn,
        parent_addr=eff_prep.parent_addr_for_spawn,
        extra_sections=extra_sections,
        is_lead=eff_prep.is_lead,
        is_persistent=eff_prep.is_persistent,
        no_worktree=True,
        bypass_permissions=eff_prep.bypass_permissions,
        title=eff_prep.title,
        inline_profile=eff_prep.profile,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
        agent_dirs=req.agent_dirs,
        identity_ctx=identity_ctx,
        launch_probe_delay_sec=req.launch_probe_delay_sec,
        resume_session=str(materialized.get("resume_session") or ""),
        resume_prompt=str(materialized.get("resume_prompt") or ""),
    )
    try:
        spawn_res = spawn_agent(spawn_req)
    except Exception as exc:
        raise build_move_recovery_error(
            exc,
            eff_prep,
            materialized,
            old_run_id=old_run_id,
            source_stopped=should_stop,
        ) from exc

    new_terminal = str(spawn_res.get("terminal") or "").strip()
    new_run_id = str((spawn_res.get("run") or {}).get("id") or "").strip()
    old_aliases = [
        eff_prep.target.canon_terminal,
        eff_prep.target.route_terminal,
        str((eff_prep.target.run or {}).get("terminal") or "").strip(),
    ]
    retarget_res = retarget_member_delivery(
        old_aliases=old_aliases,
        new_terminal=new_terminal,
        dest_machine=eff_prep.dest_machine,
        to_run_id=new_run_id,
        project=eff_prep.project,
        hub_client=req.hub_client,
    )
    if new_run_id and materialized.get("mode") == "fast_path" and eff_prep.target_harness == "agy":
        _seed_resumed_watermarks(req.hub_client, new_run_id, sentinel=False, prior_run=old_run)
    return build_cutover_result(
        eff_prep,
        read_res,
        materialized,
        stop_res,
        retarget_res,
        spawn_res,
        old_run_id=old_run_id,
    )


def _move_single(
    req: MoveRequest | ResumeRequest,
    *,
    snap: dict[str, Any],
    active_runs: list[dict[str, Any]],
    identity_ctx: IdentityContext,
    dest_machine: str,
    dest_hc_on: str | None,
    dest_display: str,
    cfg_aliases: tuple[str, ...],
    allow_exited: bool = False,
    all_runs: list[dict[str, Any]] | None = None,
    pre_resolved_target: ResolvedTarget | None = None,
    action: str = "move",
) -> dict[str, Any]:
    target = pre_resolved_target or resolve_source_target(
        req.target,
        snap=snap,
        active_runs=active_runs,
        hub_client=req.hub_client,
        hc_runner=req.hc_runner,
        identity_ctx=identity_ctx,
        allow_exited=allow_exited,
        all_runs=all_runs,
    )
    checked_repos: dict[str, bool] = {}
    trusted_pairs: set[tuple[str, str]] = set()
    prep = prepare_move_member(
        target,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_display=dest_display,
        cfg_aliases=cfg_aliases,
        explicit_repo=req.repo,
        override_harness=req.override_harness,
        override_model=req.override_model,
        override_thinking=req.override_thinking,
        cli_bypass=req.bypass_permissions,
        explicit_title=req.title,
        bound_lead_addr=None,
        dry_run=req.dry_run,
        cfg=req.cfg,
        hub_client=req.hub_client,
        bd_client=req.bd_client,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
        agent_dirs=req.agent_dirs,
        checked_repos=checked_repos,
        trusted_pairs=trusted_pairs,
    )

    detail_for_read = target.detail
    if target.is_live and not req.force and not req.dry_run:
        latest = wait_for_terminals_idle(
            [target],
            timeout_sec=req.wait_timeout_sec,
            poll_interval_sec=req.poll_interval_sec,
            hc_runner=req.hc_runner,
        )
        detail_for_read = latest.get(target.canon_terminal, target.detail)

    read_res = extract_member_session(
        target,
        detail_for_read,
        force=req.force,
        hc_runner=req.hc_runner,
        cwd_shared=_target_shares_cwd_with_peer(target, snap),
    )

    if req.dry_run:
        child_addrs: list[str] = []
        if prep.is_lead:
            kids = discover_lead_children(
                target,
                snap=snap,
                active_runs=active_runs,
                hub_client=req.hub_client,
                hc_runner=req.hc_runner,
                identity_ctx=identity_ctx,
            )
            child_addrs = [k.canon_terminal for k in kids]
        return {"team": False, **build_dry_run_member(prep, read_res, children_to_reparent=child_addrs)}

    materialized = materialize_member_session(prep, read_res, force=req.force, hc_runner=req.hc_runner)
    result = _execute_cutover_one(prep, read_res, materialized, req, identity_ctx, action=action)

    if prep.is_lead:
        post_snap = identity_ctx.enrich_snapshot(hc_ls(all_terminals=True, runner=req.hc_runner))
        post_runs = req.hub_client.list_runs(status="running", limit=500) + req.hub_client.list_runs(
            status="starting", limit=500
        )
        old_lead_targets = [
            target.canon_terminal,
            target.route_terminal,
            str((target.run or {}).get("terminal") or "").strip(),
        ]
        result["reparented"] = reparent_live_children_to_lead(
            old_lead_targets=old_lead_targets,
            new_lead_terminal=result["terminal"],
            snap=post_snap,
            active_runs=post_runs,
            hub_client=req.hub_client,
            hc_runner=req.hc_runner,
            identity_ctx=identity_ctx,
        )

    return {"team": False, **result}


def _execute_team_cutover(
    req: MoveRequest | ResumeRequest,
    *,
    lead_prep: PreparedMove,
    child_preps: list[PreparedMove],
    lead_read: dict[str, Any],
    child_reads: list[dict[str, Any]],
    lead_mat: dict[str, Any],
    child_mats: list[dict[str, Any]],
    identity_ctx: IdentityContext,
    dest_machine: str,
    action: str = "move",
) -> dict[str, Any]:
    lead_res = _execute_cutover_one(lead_prep, lead_read, lead_mat, req, identity_ctx, action=action)
    new_lead_terminal = str(lead_res["terminal"])

    moved_children: list[dict[str, Any]] = []
    failed_children: list[dict[str, Any]] = []
    for c_prep, c_read, c_mat in zip(child_preps, child_reads, child_mats, strict=True):
        try:
            moved_children.append(
                _execute_cutover_one(
                    c_prep,
                    c_read,
                    c_mat,
                    req,
                    identity_ctx,
                    bound_lead_override=new_lead_terminal,
                    action=action,
                )
            )
        except Exception as exc:
            err_payload = exc.payload if isinstance(exc, CliError) else {"detail": str(exc)}
            failed_children.append(
                {
                    "source_terminal": c_prep.target.canon_terminal,
                    "agent": c_prep.profile.slug,
                    "bead_id": c_prep.bead_id or "",
                    "error": str(exc),
                    "details": err_payload,
                }
            )

    if failed_children:
        raise CliError(
            f"Team {action} partially failed: Lead {action}d to {new_lead_terminal}, "
            f"{len(moved_children)} child(ren) {action}d, {len(failed_children)} child(ren) failed",
            payload={
                "error": "partial_team_move",
                "team": True,
                "terminal": new_lead_terminal,
                "run": lead_res.get("run"),
                "lead": lead_res,
                "children": moved_children,
                "failed_children": failed_children,
            },
            exit_code=1,
        )

    return {
        "ok": True,
        "dry_run": False,
        "team": True,
        "terminal": new_lead_terminal,
        "run": lead_res.get("run"),
        "lead": lead_res,
        "children": moved_children,
        "moved_count": 1 + len(moved_children),
        "destination": {"machine": dest_machine, "repo": lead_prep.dest_repo},
    }


def _move_team(
    req: MoveRequest | ResumeRequest,
    *,
    snap: dict[str, Any],
    active_runs: list[dict[str, Any]],
    identity_ctx: IdentityContext,
    dest_machine: str,
    dest_hc_on: str | None,
    dest_display: str,
    cfg_aliases: tuple[str, ...],
    allow_exited: bool = False,
    all_runs: list[dict[str, Any]] | None = None,
    pre_resolved_lead: ResolvedTarget | None = None,
    action: str = "move",
) -> dict[str, Any]:
    lead_target = pre_resolved_lead or resolve_source_target(
        req.target,
        snap=snap,
        active_runs=active_runs,
        hub_client=req.hub_client,
        hc_runner=req.hc_runner,
        identity_ctx=identity_ctx,
        allow_exited=allow_exited,
        all_runs=all_runs,
    )
    children = discover_lead_children(
        lead_target,
        snap=snap,
        active_runs=active_runs,
        hub_client=req.hub_client,
        hc_runner=req.hc_runner,
        identity_ctx=identity_ctx,
    )
    if not lead_target.is_lead and not children:
        raise CliError(
            f"Target '{lead_target.canon_terminal}' is not a Lead (cannot use --team)",
            payload={"error": "not_a_lead", "terminal": lead_target.canon_terminal},
            exit_code=2,
        )

    lead_prep, child_preps = prepare_team_members(
        lead_target,
        children,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_display=dest_display,
        cfg_aliases=cfg_aliases,
        explicit_repo=req.repo,
        override_harness=req.override_harness,
        override_model=req.override_model,
        override_thinking=req.override_thinking,
        cli_bypass=req.bypass_permissions,
        explicit_title=req.title,
        dry_run=req.dry_run,
        cfg=req.cfg,
        hub_client=req.hub_client,
        bd_client=req.bd_client,
        hc_runner=req.hc_runner,
        cmd_runner=req.cmd_runner,
        agent_dirs=req.agent_dirs,
    )

    all_targets: list[ResolvedTarget] = [lead_target, *children]
    latest_details: dict[str, dict[str, Any]] = {t.canon_terminal: t.detail for t in all_targets}
    live_targets = [t for t in all_targets if t.is_live]
    if live_targets and not req.force and not req.dry_run:
        latest_details.update(
            wait_for_terminals_idle(
                live_targets,
                timeout_sec=req.wait_timeout_sec,
                poll_interval_sec=req.poll_interval_sec,
                hc_runner=req.hc_runner,
            )
        )

    claimed_paths: list[str] = []
    lead_read = extract_member_session(
        lead_target,
        latest_details.get(lead_target.canon_terminal, lead_target.detail),
        force=req.force,
        hc_runner=req.hc_runner,
        claimed_paths=claimed_paths,
        cwd_shared=_target_shares_cwd_with_peer(lead_target, snap),
    )
    if lead_read.get("session_path"):
        claimed_paths.append(str(lead_read["session_path"]))
    child_reads: list[dict[str, Any]] = []
    for c_prep in child_preps:
        c_read = extract_member_session(
            c_prep.target,
            latest_details.get(c_prep.target.canon_terminal, c_prep.target.detail),
            force=req.force,
            hc_runner=req.hc_runner,
            claimed_paths=claimed_paths,
            cwd_shared=_target_shares_cwd_with_peer(c_prep.target, snap),
        )
        if c_read.get("session_path"):
            claimed_paths.append(str(c_read["session_path"]))
        child_reads.append(c_read)

    if req.dry_run:
        lead_dry = build_dry_run_member(lead_prep, lead_read)
        child_drys = [build_dry_run_member(cp, cr) for cp, cr in zip(child_preps, child_reads, strict=True)]
        return {
            "ok": True,
            "dry_run": True,
            "team": True,
            "lead": lead_dry,
            "children": child_drys,
            "member_count": 1 + len(child_drys),
            "destination": {"machine": dest_machine, "repo": lead_prep.dest_repo},
        }

    lead_mat = materialize_member_session(lead_prep, lead_read, force=req.force, hc_runner=req.hc_runner)
    child_mats = [
        materialize_member_session(cp, cr, force=req.force, hc_runner=req.hc_runner)
        for cp, cr in zip(child_preps, child_reads, strict=True)
    ]

    return _execute_team_cutover(
        req,
        lead_prep=lead_prep,
        child_preps=child_preps,
        lead_read=lead_read,
        child_reads=child_reads,
        lead_mat=lead_mat,
        child_mats=child_mats,
        identity_ctx=identity_ctx,
        dest_machine=dest_machine,
        action=action,
    )


def move_agent(
    request: MoveRequest | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Migrate a live agent (or whole team with team=True) across hosts or harnesses."""
    req = _coerce_move_request(request, kwargs)
    if req.wait_timeout_sec < 0:
        raise CliError(
            f"Invalid --wait-timeout '{req.wait_timeout_sec}' (must be >= 0)",
            payload={"error": "invalid_wait_timeout", "wait_timeout_sec": req.wait_timeout_sec},
            exit_code=2,
        )
    identity_ctx = req.identity_ctx or discover_identity_context(hc_runner=req.hc_runner)
    snap = identity_ctx.enrich_snapshot(hc_ls(all_terminals=True, runner=req.hc_runner))
    dest_machine, dest_hc_on, dest_display, cfg_aliases = verify_destination_reachable(req.on, snap, identity_ctx)
    active_runs = req.hub_client.list_runs(status="running", limit=500) + req.hub_client.list_runs(
        status="starting", limit=500
    )

    if req.team:
        return _move_team(
            req,
            snap=snap,
            active_runs=active_runs,
            identity_ctx=identity_ctx,
            dest_machine=dest_machine,
            dest_hc_on=dest_hc_on,
            dest_display=dest_display,
            cfg_aliases=cfg_aliases,
        )
    return _move_single(
        req,
        snap=snap,
        active_runs=active_runs,
        identity_ctx=identity_ctx,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_display=dest_display,
        cfg_aliases=cfg_aliases,
    )


def resume_agent(
    request: ResumeRequest | None = None,
    *,
    _action: str = "resume",
    **kwargs: Any,
) -> dict[str, Any]:
    """Restart and resume a live or recently exited/orphaned agent (or --team)."""
    req = _coerce_resume_request(request, kwargs)
    if req.wait_timeout_sec < 0:
        raise CliError(
            f"Invalid --wait-timeout '{req.wait_timeout_sec}' (must be >= 0)",
            payload={"error": "invalid_wait_timeout", "wait_timeout_sec": req.wait_timeout_sec},
            exit_code=2,
        )
    identity_ctx = req.identity_ctx or discover_identity_context(hc_runner=req.hc_runner)
    snap = identity_ctx.enrich_snapshot(hc_ls(all_terminals=True, runner=req.hc_runner))
    all_runs = req.hub_client.list_runs(limit=500)
    active_runs = [r for r in all_runs if r.get("status") in ("running", "starting")]
    target = resolve_source_target(
        req.target,
        snap=snap,
        active_runs=active_runs,
        hub_client=req.hub_client,
        hc_runner=req.hc_runner,
        identity_ctx=identity_ctx,
        allow_exited=True,
        all_runs=all_runs,
    )
    raw_dest_on = req.on.strip() if (req.on and req.on.strip()) else target.src_machine
    dest_machine, dest_hc_on, dest_display, cfg_aliases = verify_destination_reachable(raw_dest_on, snap, identity_ctx)

    if req.team:
        return _move_team(
            req,
            snap=snap,
            active_runs=active_runs,
            identity_ctx=identity_ctx,
            dest_machine=dest_machine,
            dest_hc_on=dest_hc_on,
            dest_display=dest_display,
            cfg_aliases=cfg_aliases,
            allow_exited=True,
            all_runs=all_runs,
            pre_resolved_lead=target,
            action=_action,
        )
    return _move_single(
        req,
        snap=snap,
        active_runs=active_runs,
        identity_ctx=identity_ctx,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_display=dest_display,
        cfg_aliases=cfg_aliases,
        allow_exited=True,
        all_runs=all_runs,
        pre_resolved_target=target,
        action=_action,
    )


def swap_agent(
    request: SwapRequest | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Relaunch a live or exited/orphaned agent into a target harness on its current host."""
    req = _coerce_swap_request(request, kwargs)
    clean_harness = (req.harness or "").strip().lower()
    if not clean_harness:
        raise CliError(
            "Target harness is required (pass --harness)",
            payload={"error": "missing_harness"},
            exit_code=2,
        )
    if clean_harness not in VALID_HARNESSES:
        raise CliError(
            f"Unsupported target harness '{clean_harness}' (expected one of {sorted(VALID_HARNESSES)})",
            payload={"error": "unsupported_target_harness", "harness": clean_harness},
            exit_code=2,
        )
    return resume_agent(
        ResumeRequest(
            target=req.target,
            cfg=req.cfg,
            hub_client=req.hub_client,
            on=None,
            bd_client=req.bd_client,
            repo=req.repo,
            override_harness=clean_harness,
            override_model=req.model,
            override_thinking=req.thinking,
            bypass_permissions=req.bypass_permissions,
            team=False,
            force=req.force,
            wait_timeout_sec=req.wait_timeout_sec,
            title=req.title,
            dry_run=req.dry_run,
            hc_runner=req.hc_runner,
            cmd_runner=req.cmd_runner,
            agent_dirs=req.agent_dirs,
            identity_ctx=req.identity_ctx,
            launch_probe_delay_sec=req.launch_probe_delay_sec,
            poll_interval_sec=req.poll_interval_sec,
        ),
        _action="swap",
    )


move_target = move_agent
_format_transfer_text = format_transfer_text


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `team move`, `team resume`, and `team swap` subcommands."""
    register_move_commands(subparsers, move_fn=move_agent, resume_fn=resume_agent, swap_fn=swap_agent)
