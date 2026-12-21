"""Spawn launch health probes, rollback, and finalization helpers."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, NoReturn

from herdr_team.agents import AgentProfile
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._common import (
    STAGE_NEEDS_HUMAN,
    CliError,
    _resolve_message_metadata,
    _strip_stage_labels,
)
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_ls, hc_read
from herdr_team.hub_client import HubClient
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    format_canonical_terminal,
    parse_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex, is_live_terminal
from herdr_team.worktrees import inspect_branch_status, remove_worktree


@dataclass(frozen=True)
class _SpawnCtx:
    profile: AgentProfile
    bead_id: str
    machine_label: str
    hc_on: str | None
    repo_path: str
    repo_created: bool
    worktree_root: str
    lead_addr: str
    project: str
    is_lead: bool
    is_persistent: bool
    effective_parent: str
    cmd_runner: HcRunner | None
    hub_client: HubClient
    bd_client: BeadsHttpClient | None
    identity_ctx: IdentityContext
    title: str = ""
    herdr_space: str = ""
    adopt_space: bool = True


@dataclass(frozen=True)
class _ProbeOutcome:
    state: str  # "live" | "absent" | "unknown"
    terminal: str = ""
    error: str = ""


def _log_spawn_dispatch(
    hub_client: HubClient,
    *,
    from_addr: str,
    to_addr: str,
    to_agent: str,
    bead_id: str,
    run_id: str,
    project: str,
    summary: str,
    identity_ctx: IdentityContext | None = None,
) -> None:
    try:
        meta = _resolve_message_metadata(
            hub_client,
            from_addr=from_addr,
            to_addr=to_addr,
            bead_id=bead_id,
            project=project,
            identity_ctx=identity_ctx,
        )
        env_agent = os.environ.get("TEAM_AGENT_NAME", "").strip()
        env_term = os.environ.get("HC_TERMINAL_ID", "").strip()
        norm_env_term = env_term
        if identity_ctx is not None and env_term:
            try:
                norm_env_term = identity_ctx.normalize_terminal(env_term)
            except Exception:
                norm_env_term = env_term
        if from_addr == "human":
            from_agent = "human"
        elif meta["from_agent"]:
            from_agent = meta["from_agent"]
        elif env_agent and (not env_term or from_addr in (env_term, norm_env_term)):
            from_agent = env_agent
        else:
            from_agent = ""
        body = summary.strip()
        if len(body) > 600:
            body = body[:597].rstrip() + "..."
        hub_client.post_message(
            from_addr=from_addr,
            to_addr=to_addr,
            body=body,
            bead_id=bead_id,
            run_id=run_id,
            kind="dispatch",
            mode="spawn",
            status="delivered",
            from_agent=from_agent,
            to_agent=to_agent,
            project=project or meta["project"],
        )
    except Exception:
        pass


class _ImmediateLaunchCrashError(RuntimeError):
    """Raised when a newly launched terminal exits inside the startup probe window."""


def _route_spawned_terminal(ctx: _SpawnCtx, raw_run_addr: str) -> str:
    if "/" in raw_run_addr:
        norm_addr = ctx.identity_ctx.normalize_terminal(raw_run_addr)
        return ctx.identity_ctx.route_for_terminal(norm_addr)
    return f"{ctx.hc_on}/{raw_run_addr}" if ctx.hc_on else raw_run_addr


def _format_launch_crash(info: dict[str, Any], route_addr: str, *, hc_runner: HcRunner | None) -> str:
    detail = ""
    try:
        read_out = hc_read(route_addr, lines=25, runner=hc_runner)
        lines = [line.strip() for line in read_out.splitlines() if line.strip()]
        if lines:
            detail = " | ".join(lines[-3:])
            if len(detail) > 240:
                detail = f"{detail[:237]}..."
    except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError):
        detail = ""
    exit_code = info.get("exit_code")
    if exit_code is not None and not isinstance(exit_code, bool):
        code_str = f"exit {exit_code}"
    else:
        code_str = str(info.get("reason") or info.get("state") or "exited").strip() or "exited"
    if detail:
        return f"Agent exited immediately ({code_str}): {detail}"
    return f"Agent exited immediately ({code_str}). Check model and CLI flags."


def _probe_launch_health(
    route_addr: str,
    *,
    hc_runner: HcRunner | None,
    probe_delay_sec: float,
) -> None:
    def _check_once() -> dict[str, Any] | None:
        try:
            info = hc_get(route_addr, runner=hc_runner)
        except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError):
            return None
        return info if isinstance(info, dict) else None

    info = _check_once()
    if info is None:
        return
    if not is_live_terminal(info) or info.get("exit_code") is not None:
        raise _ImmediateLaunchCrashError(_format_launch_crash(info, route_addr, hc_runner=hc_runner))

    remaining = max(0.0, float(probe_delay_sec))
    while remaining > 0.0:
        step = min(0.25, remaining)
        time.sleep(step)
        remaining -= step
        info = _check_once()
        if info is None:
            return
        if not is_live_terminal(info) or info.get("exit_code") is not None:
            raise _ImmediateLaunchCrashError(_format_launch_crash(info, route_addr, hc_runner=hc_runner))


def _probe_live_run_terminal_state(
    ctx: _SpawnCtx,
    run_id: str,
    *,
    hc_runner: HcRunner | None,
) -> _ProbeOutcome:
    """Return 3-valued probe outcome (`live`/`absent`/`unknown`) for `run_id`."""
    try:
        snap = hc_ls(all_terminals=True, label=f"team.run={run_id}", runner=hc_runner)
    except (HerdrError, OSError, subprocess.SubprocessError) as exc:
        return _ProbeOutcome(state="unknown", error=str(exc))
    if not isinstance(snap, dict):
        return _ProbeOutcome(state="unknown", error="hc ls returned non-dict snapshot")
    enriched = ctx.identity_ctx.enrich_snapshot(snap)
    idx = TerminalIndex.from_snapshot(enriched, identity_ctx=ctx.identity_ctx)
    unknown_errors: list[str] = []
    for term in idx.live_terminals:
        if term.get("agent") in ("sh", "bash", "zsh", "fish") or idx._term_machine_id(term) != ctx.machine_label:
            continue
        term_addr = str(term.get("address") or "").strip()
        if not term_addr:
            continue
        labels = term.get("labels")
        if isinstance(labels, dict):
            if str(labels.get("team.run") or "").strip() == run_id:
                return _ProbeOutcome(state="live", terminal=idx.canonical_addr(term))
            continue
        try:
            route_addr = idx.route_for_terminal(term_addr)
            detail = hc_get(route_addr, runner=hc_runner)
        except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError) as exc:
            unknown_errors.append(f"{term_addr}: {exc}")
            continue
        if not isinstance(detail, dict) or not is_live_terminal(detail):
            continue
        d_labels = detail.get("labels")
        if isinstance(d_labels, dict) and str(d_labels.get("team.run") or "").strip() == run_id:
            return _ProbeOutcome(state="live", terminal=idx.canonical_addr(term))
    if unknown_errors:
        return _ProbeOutcome(state="unknown", error="; ".join(unknown_errors))
    return _ProbeOutcome(state="absent")


def _probe_live_run_terminal(
    ctx: _SpawnCtx,
    run_id: str,
    *,
    hc_runner: HcRunner | None,
) -> str | None:
    """Return canonical terminal address if `hc` started a live worker terminal for `run_id`."""
    outcome = _probe_live_run_terminal_state(ctx, run_id, hc_runner=hc_runner)
    return outcome.terminal if outcome.state == "live" else None


def _rollback_spawn(
    exc: Exception,
    ctx: _SpawnCtx,
    *,
    run_id: str,
    wt: dict[str, str] | None,
    wt_created: bool,
    wt_preexisting_branch: bool = False,
    wt_preexisting_dir: bool = False,
    bead_claimed: bool,
    label_added: bool,
    remove_worktree_fn: Callable[..., dict[str, Any]] = remove_worktree,
    inspect_branch_status_fn: Callable[..., dict[str, Any]] = inspect_branch_status,
) -> NoReturn:
    steps: dict[str, dict[str, Any]] = {}

    if label_added and ctx.bd_client is not None:
        try:
            ctx.bd_client.remove_label(ctx.bead_id, f"agent:{ctx.profile.slug}")
            steps["remove_label"] = {"status": "ok", "ok": True}
        except Exception as step_exc:
            steps["remove_label"] = {"status": "failed", "ok": False, "error": str(step_exc)}
    else:
        steps["remove_label"] = {"status": "skipped", "ok": True}

    if bead_claimed and ctx.bd_client is not None:
        try:
            ctx.bd_client.release_issue(
                ctx.bead_id,
                actor=ctx.profile.slug,
                expected_assignee=ctx.profile.slug,
                force=False,
            )
            steps["release_claim"] = {"status": "ok", "ok": True}
        except Exception as step_exc:
            steps["release_claim"] = {"status": "failed", "ok": False, "error": str(step_exc)}
    else:
        steps["release_claim"] = {"status": "skipped", "ok": True}

    wt_removed_ok = True
    wt_dir_kept = False
    branch_kept = False
    if wt is not None and not wt_created and (wt_preexisting_dir or wt_preexisting_branch):
        wt_dir_kept = True
        branch_kept = bool(wt.get("branch"))
        steps["remove_worktree"] = {
            "status": "skipped",
            "ok": True,
            "worktree_removed": False,
            "branch_deleted": False,
            "branch_kept": branch_kept,
            "reason": "preexisting_worktree_preserved",
        }
    elif wt is not None:
        branch_to_delete: str | None = wt["branch"] or None
        if not wt_created and branch_to_delete:
            try:
                br_status = inspect_branch_status_fn(
                    ctx.repo_path,
                    branch_to_delete,
                    wt.get("base_branch", ""),
                    wt.get("base_commit", ""),
                    machine=ctx.hc_on,
                    runner=ctx.cmd_runner,
                )
            except Exception:
                br_status = {"branch_exists": True}
            if not br_status.get("branch_exists"):
                branch_to_delete = None
        try:
            rem = remove_worktree_fn(
                ctx.repo_path,
                wt["worktree"],
                branch=branch_to_delete,
                expected_branch=wt["branch"],
                base_branch=wt.get("base_branch", ""),
                machine=ctx.hc_on,
                force=True,
                runner=ctx.cmd_runner,
            )
            rem_errors = list(rem.get("errors") or [])
            worktree_removed = bool(rem.get("worktree_removed"))
            branch_deleted = bool(rem.get("branch_deleted"))
            wt_dir_kept = not worktree_removed
            branch_kept = bool(rem.get("branch_kept", not branch_deleted)) if branch_to_delete is not None else False
            step_ok = not rem_errors and worktree_removed and (branch_to_delete is None or branch_deleted)
            wt_removed_ok = step_ok
            step_rec: dict[str, Any] = {
                "status": "ok" if step_ok else "failed",
                "ok": step_ok,
                "worktree_removed": worktree_removed,
                "branch_deleted": branch_deleted,
                "branch_kept": branch_kept,
                "errors": rem_errors,
            }
            if not step_ok:
                step_rec["error"] = "; ".join(rem_errors) if rem_errors else "worktree/branch removal incomplete"
            steps["remove_worktree"] = step_rec
        except Exception as step_exc:
            wt_removed_ok = False
            wt_dir_kept = True
            branch_kept = bool(branch_to_delete)
            steps["remove_worktree"] = {
                "status": "failed",
                "ok": False,
                "worktree_removed": False,
                "branch_deleted": False,
                "branch_kept": branch_kept,
                "errors": [str(step_exc)],
                "error": str(step_exc),
            }
    else:
        steps["remove_worktree"] = {"status": "skipped", "ok": True}

    abort_fields: dict[str, Any] = {"status": "aborted", "outcome": "aborted"}
    if wt is not None:
        abort_fields["worktree_kept"] = (not wt_removed_ok) or wt_dir_kept or branch_kept
        abort_fields["worktree_dir_kept"] = wt_dir_kept
        abort_fields["branch_kept"] = branch_kept
    try:
        ctx.hub_client.update_run(run_id, **abort_fields)
        steps["abort_run"] = {"status": "ok", "ok": True}
    except Exception as step_exc:
        steps["abort_run"] = {"status": "failed", "ok": False, "error": str(step_exc)}

    rolled_back = all(bool(info.get("ok")) for info in steps.values())
    if rolled_back:
        msg = f"Spawn failed and rolled back: {exc}"
    else:
        failed_names = [name for name, info in steps.items() if not info.get("ok")]
        msg = f"Spawn failed with incomplete rollback ({', '.join(failed_names)}): {exc}"

    raise CliError(
        msg,
        payload={
            "error": "spawn_failed",
            "detail": str(exc),
            "run_id": run_id,
            "bead_id": ctx.bead_id,
            "rolled_back": rolled_back,
            "rollback_steps": steps,
        },
    ) from exc


def _finalize_spawn(
    ctx: _SpawnCtx,
    *,
    run_id: str,
    run_res: dict[str, Any],
    bead_title: str,
    bead_labels: Sequence[str] | None = None,
    task_text: str | None,
    extra_clean: str,
    wt: dict[str, str] | None,
    log_dispatch_fn: Callable[..., None] = _log_spawn_dispatch,
) -> dict[str, Any]:
    fm = run_res.get("first_message")
    if task_text is not None:
        sent = bool(fm.get("sent", True)) if isinstance(fm, dict) else True
        final_status = "running" if sent else "launch_stalled"
    else:
        sent = bool(fm.get("sent", False)) if isinstance(fm, dict) else False
        final_status = "running"

    raw_run_addr = str(run_res.get("address") or "").strip()
    if "/" in raw_run_addr:
        norm_addr = ctx.identity_ctx.normalize_terminal(raw_run_addr)
        addr_mach, _bare_term = parse_canonical_terminal(norm_addr)
        if addr_mach != ctx.machine_label:
            raise CliError(
                f"Spawned terminal '{raw_run_addr}' conflicts with target machine '{ctx.machine_label}'",
                payload={"error": "invalid_identity", "terminal": raw_run_addr, "machine": ctx.machine_label},
            )
        terminal_addr = norm_addr
    else:
        terminal_addr = format_canonical_terminal(ctx.machine_label, raw_run_addr)
    try:
        if wt is not None:
            updated_run = ctx.hub_client.update_run(
                run_id,
                worktree=wt["worktree"],
                branch=wt["branch"],
                base_commit=wt["base_commit"],
                base_branch=wt["base_branch"],
                terminal=terminal_addr,
                status=final_status,
            )
        else:
            updated_run = ctx.hub_client.update_run(
                run_id,
                worktree="",
                branch="",
                terminal=terminal_addr,
                status=final_status,
                worktree_kept=False,
            )

        if ctx.bead_id and ctx.bd_client is not None:
            _strip_stage_labels(
                ctx.bd_client,
                ctx.bead_id,
                labels=bead_labels,
                ignore_errors=True,
            )
        if ctx.bead_id and not sent and ctx.bd_client is not None:
            ctx.bd_client.add_label(ctx.bead_id, STAGE_NEEDS_HUMAN)
    except Exception as exc:
        raise CliError(
            f"Terminal '{terminal_addr}' launched for run {run_id}, but finalization failed: {exc}",
            payload={
                "error": "spawn_finalize_failed",
                "detail": str(exc),
                "run_id": run_id,
                "bead_id": ctx.bead_id,
                "terminal": terminal_addr,
                "worktree": wt["worktree"] if wt is not None else "",
                "branch": wt["branch"] if wt is not None else "",
                "live_terminal_preserved": True,
            },
        ) from exc

    env_hc_term = os.environ.get("HC_TERMINAL_ID", "").strip()
    caller_term = ctx.identity_ctx.normalize_terminal(env_hc_term) if env_hc_term else ""
    dispatch_from = (ctx.lead_addr if ctx.lead_addr and ctx.lead_addr != "human" else "") or caller_term or "human"
    if ctx.bead_id:
        dispatch_summary = f"Spawned {ctx.profile.slug} on {ctx.bead_id} ({bead_title})" + (
            f": {extra_clean}" if extra_clean else ""
        )
    else:
        dispatch_summary = (
            f"Spawned {ctx.profile.slug}"
            + (f" ({ctx.project})" if ctx.project else "")
            + (f": {task_text}" if task_text else f" standby in {ctx.repo_path}")
        )
    log_dispatch_fn(
        ctx.hub_client,
        from_addr=dispatch_from,
        to_addr=terminal_addr,
        to_agent=ctx.profile.slug,
        bead_id=ctx.bead_id,
        run_id=run_id,
        project=ctx.project,
        summary=dispatch_summary,
        identity_ctx=ctx.identity_ctx,
    )
    return {
        "run": updated_run,
        "terminal": terminal_addr,
        "worktree": wt,
        "repo_created": ctx.repo_created,
        "first_message_sent": sent,
        "hc_run": run_res,
    }
