"""Snapshot validation and terminal ownership/liveness checks for `team clean`."""

from __future__ import annotations

import os
import posixpath
import subprocess
from pathlib import Path
from typing import Any

from herdr_team.commands._common import CliError
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_kill, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    InvalidIdentityError,
    UnreachableMachineError,
    discover_identity_context,
    is_canonical_terminal,
    qualify_run_terminal,
    resolve_observer_machine_route,
)
from herdr_team.terminals import TerminalIndex, is_live_terminal
from herdr_team.worktrees import (
    WorktreeError,
    inspect_branch_status,
    inspect_worktree_status,
    is_missing_worktree_message,
    remove_worktree,
    resolve_unmerged_commit_count,
    teardown_worktree_preserve_branch,
)


def _snapshot_error(exc: Exception, *, command: str, prefix: str, addr: str = "") -> CliError:
    if isinstance(exc, HerdrError) and exc.kind == "timeout":
        return CliError(str(exc), payload={"error": "timeout", "command": command, "detail": str(exc)})
    kind = exc.kind if isinstance(exc, HerdrError) else "hc_error"
    payload: dict[str, Any] = {"error": "indeterminate_snapshot", "detail": str(exc), "kind": kind}
    if addr:
        payload["terminal"] = addr
    return CliError(f"{prefix}: {exc}", payload=payload)


def fetch_hc_snapshot(*, label: str | None = None, hc_runner: HcRunner | None = None) -> dict[str, Any]:
    """Run `hc ls --all --json` and fail closed on empty, malformed, or non-list snapshots."""
    try:
        snapshot = hc_ls(all_terminals=True, label=label, runner=hc_runner)
    except (HerdrError, OSError, subprocess.SubprocessError) as exc:
        raise _snapshot_error(exc, command="hc ls", prefix="Cannot verify terminal liveness from hc snapshot") from exc
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("terminals"), list):
        raise CliError(
            "Cannot verify terminal liveness: hc ls snapshot missing 'terminals' list",
            payload={
                "error": "indeterminate_snapshot",
                "detail": "hc ls snapshot missing 'terminals' list",
                "kind": "invalid_snapshot",
            },
        )
    return snapshot


def _inspect_terminal_details(
    addr: str,
    *,
    hc_runner: HcRunner | None = None,
    term_hint: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if term_hint is not None and isinstance(term_hint.get("labels"), dict):
        return term_hint
    try:
        detail = hc_get(addr, runner=hc_runner)
    except HerdrError as exc:
        if exc.kind == "not_found":
            return None
        raise _snapshot_error(
            exc, command="hc get", prefix=f"Cannot verify terminal ownership for {addr}", addr=addr
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise _snapshot_error(
            exc, command="hc get", prefix=f"Cannot verify terminal ownership for {addr}", addr=addr
        ) from exc
    if not isinstance(detail, dict):
        raise CliError(
            f"Cannot verify terminal ownership for {addr}: invalid hc get response",
            payload={
                "error": "indeterminate_snapshot",
                "terminal": addr,
                "detail": "invalid hc get response",
                "kind": "invalid_json",
            },
        )
    if term_hint is None:
        return detail
    merged = {**term_hint, **detail}
    if term_hint.get("address"):
        merged["address"] = term_hint["address"]
    if term_hint.get("machine"):
        merged["machine"] = term_hint["machine"]
    return merged


def _is_path_inside(child: str, parent: str, *, is_local: bool) -> bool:
    c_raw, p_raw = (child or "").strip(), (parent or "").strip()
    if not c_raw or not p_raw:
        return False
    norm = os.path.realpath if is_local else posixpath.normpath
    try:
        c_norm, p_norm = norm(c_raw), norm(p_raw)
    except OSError:
        c_norm, p_norm = posixpath.normpath(c_raw), posixpath.normpath(p_raw)
    if is_local and os.sep == "\\":
        c_norm = os.path.normcase(c_norm).replace("\\", "/")
        p_norm = os.path.normcase(p_norm).replace("\\", "/")
    return c_norm == p_norm or c_norm.startswith(p_norm if p_norm.endswith("/") else f"{p_norm}/")


def _term_has_cwd_in_worktree(term: dict[str, Any], worktree: str, *, run_machine: str, idx: TerminalIndex) -> bool:
    if not worktree:
        return False
    norm_mach = (run_machine or "").strip() or "local"
    if idx.identity_ctx is not None:
        try:
            canon_mach = idx.identity_ctx.normalize_machine(norm_mach)
        except InvalidIdentityError:
            return False
        is_local = canon_mach == idx.identity_ctx.own_machine
        same_mach = idx._term_machine_id(term) == canon_mach
    else:
        is_local = norm_mach == "local" or norm_mach in idx.local_aliases
        addr = str(term.get("address") or "").strip()
        if is_local:
            same_mach = ("/" not in addr) or (addr.split("/", 1)[0].strip() in idx.local_aliases)
        else:
            same_mach = "/" in addr and addr.split("/", 1)[0].strip() == norm_mach
    if not same_mach:
        return False
    fg = term.get("foreground")
    cwds = [str(term.get("cwd") or "").strip(), str(fg.get("cwd") or "").strip() if isinstance(fg, dict) else ""]
    return any(cwd and _is_path_inside(cwd, worktree, is_local=is_local) for cwd in cwds)


def check_run_terminal_live(
    run: dict[str, Any],
    *,
    snapshot: dict[str, Any],
    idx: TerminalIndex,
    hub_client: HubClient,
    active_runs: list[dict[str, Any]] | None = None,
    hc_runner: HcRunner | None = None,
    check_label_query: bool = True,
) -> str | None:
    """Return a live terminal address still owning `run` or using its `worktree`, else None."""
    run_id = str(run.get("id") or "").strip()
    worktree = str(run.get("worktree") or "").strip()
    run_machine = str(run.get("machine") or "").strip() or (
        idx.identity_ctx.own_machine if idx.identity_ctx is not None else "local"
    )
    eff_run_mach = idx.identity_ctx.normalize_machine(run_machine) if idx.identity_ctx is not None else run_machine

    for term in idx.live_terminals:
        if _term_has_cwd_in_worktree(term, worktree, run_machine=eff_run_mach, idx=idx) and (
            addr := str(term.get("address") or "").strip()
        ):
            return addr
        labels = term.get("labels")
        if (
            isinstance(labels, dict)
            and str(labels.get("team.run") or "").strip() == run_id
            and idx._term_machine_id(term) == eff_run_mach
            and (addr := str(term.get("address") or "").strip())
        ):
            return addr

    r_term = str(run.get("terminal") or "").strip()
    if r_term:
        lookup = qualify_run_terminal(eff_run_mach, r_term, identity_ctx=idx.identity_ctx)
        live_term = idx.find_for_run({**run, "machine": eff_run_mach, "terminal": lookup}, live_only=True)
        if live_term is not None:
            term_addr = str(live_term.get("address") or "").strip()
            try:
                route_addr = idx.local_send_addr(term_addr, idx.hub_machine)
            except UnreachableMachineError:
                route_addr = ""
            detail = (
                _inspect_terminal_details(route_addr, hc_runner=hc_runner, term_hint=live_term)
                if route_addr
                else live_term
            )
            if detail is not None and is_live_terminal(detail):
                if _term_has_cwd_in_worktree(detail, worktree, run_machine=eff_run_mach, idx=idx):
                    return term_addr
                labels = detail.get("labels")
                label_owner = str(labels.get("team.run") or "").strip() if isinstance(labels, dict) else ""
                if label_owner == run_id or (not label_owner and run.get("status") in ("starting", "running")):
                    return term_addr
                if not label_owner:
                    if active_runs is None:
                        active_runs = list(
                            hub_client.list_runs(status="running", limit=200)
                            + hub_client.list_runs(status="starting", limit=200)
                        )
                    matched = idx.match_run(term_addr, runs=active_runs)
                    if matched is None or str(matched.get("id") or "").strip() == run_id:
                        return term_addr

    if check_label_query and run_id:
        label_snap = fetch_hc_snapshot(label=f"team.run={run_id}", hc_runner=hc_runner)
        if idx.identity_ctx is not None:
            label_snap = idx.identity_ctx.enrich_snapshot(label_snap)
        label_terms = label_snap.get("terminals") or []
        all_count = len(snapshot.get("terminals") or [])
        for term in label_terms:
            if not isinstance(term, dict) or not is_live_terminal(term):
                continue
            if idx._term_machine_id(term) != eff_run_mach:
                continue
            if not (term_addr := str(term.get("address") or "").strip()):
                continue
            try:
                route_addr = idx.local_send_addr(term_addr, idx.hub_machine)
            except UnreachableMachineError:
                continue
            detail = _inspect_terminal_details(
                route_addr,
                hc_runner=hc_runner,
                term_hint=term,
            )
            if detail is None or not is_live_terminal(detail):
                continue
            labels = detail.get("labels")
            if isinstance(labels, dict):
                if str(labels.get("team.run") or "").strip() == run_id:
                    return term_addr
            elif len(label_terms) < all_count:
                return term_addr
    return None


def record_cleanup_retention(
    hub_client: HubClient,
    run_id: str,
    removal: dict[str, Any],
) -> dict[str, Any]:
    """Record directory and branch cleanup outcomes separately on the run."""
    has_errors = bool(removal.get("errors"))
    worktree_removed = bool(removal.get("worktree_removed"))
    branch_kept = bool(removal.get("branch_kept"))
    return hub_client.update_run(
        run_id,
        worktree_kept=has_errors or not worktree_removed,
        worktree_dir_kept=not worktree_removed,
        branch_kept=branch_kept,
    )


def _route_temp_terminal_for_kill(
    raw_addr: str,
    *,
    machine_hint: str = "",
    id_ctx: IdentityContext | None = None,
) -> str:
    clean = (raw_addr or "").strip()
    if not clean:
        return ""
    if id_ctx is not None:
        try:
            canon = clean if is_canonical_terminal(clean) else id_ctx.normalize_terminal(clean, allow_empty=True)
            if not canon and machine_hint and "/" not in clean:
                canon = id_ctx.normalize_terminal(f"{machine_hint}/{clean}", allow_empty=True)
            if canon:
                return id_ctx.route_for_terminal(canon)
        except IdentityError:
            pass
    return clean


def _is_same_caller_terminal(
    run: dict[str, Any],
    term_addr: str,
    *,
    id_ctx: IdentityContext | None,
) -> bool:
    run_id = str(run.get("id") or "").strip()
    env_run_id = os.environ.get("TEAM_RUN_ID", "").strip()
    if run_id and env_run_id and env_run_id == run_id:
        return True
    env_term = os.environ.get("HC_TERMINAL_ID", "").strip()
    if not env_term or not term_addr:
        return False
    if env_term == term_addr:
        return True
    if id_ctx is not None:
        try:
            canon_env = id_ctx.normalize_terminal(env_term, allow_empty=True)
            canon_target = (
                term_addr
                if is_canonical_terminal(term_addr)
                else id_ctx.normalize_terminal(term_addr, allow_empty=True)
            )
            if canon_env and canon_target and canon_env == canon_target:
                return True
        except IdentityError:
            pass
    return False


def kill_completed_temp_terminal(
    run: dict[str, Any],
    *,
    id_ctx: IdentityContext | None = None,
    hc_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Best-effort kill for a live temp worker terminal after teardown/closure by an external caller."""
    if not run.get("is_temp"):
        return {"terminal_killed": False}
    term_addr = str(run.get("terminal") or "").strip()
    if not term_addr:
        return {"terminal_killed": False}
    if _is_same_caller_terminal(run, term_addr, id_ctx=id_ctx):
        return {"terminal_killed": False}
    route_target = _route_temp_terminal_for_kill(
        term_addr,
        machine_hint=str(run.get("machine") or ""),
        id_ctx=id_ctx,
    )
    if not route_target:
        return {"terminal_killed": False}
    try:
        detail = hc_get(route_target, runner=hc_runner)
    except HerdrError as exc:
        if exc.kind == "not_found":
            return {"terminal_killed": False}
        return {"terminal_killed": False, "terminal_kill_error": str(exc)}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"terminal_killed": False, "terminal_kill_error": str(exc)}
    if not isinstance(detail, dict) or not is_live_terminal(detail):
        return {"terminal_killed": False}
    run_id = str(run.get("id") or "").strip()
    labels = detail.get("labels")
    if isinstance(labels, dict):
        label_owner = str(labels.get("team.run") or "").strip()
        if label_owner and run_id and label_owner != run_id:
            return {"terminal_killed": False}
    try:
        hc_kill(route_target, runner=hc_runner)
    except (HerdrError, IdentityError, OSError, subprocess.SubprocessError) as exc:
        return {"terminal_killed": False, "terminal_kill_error": str(exc)}
    return {"terminal_killed": True}


def auto_teardown_temp_run(
    run: dict[str, Any],
    *,
    hub_client: HubClient,
    teardown: bool,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Handle temp run worktree teardown on completion.

    Returns ``(updated_run_or_none, teardown_info, teardown_error)``.
    """
    run_id = str(run["id"])
    worktree = str(run.get("worktree") or "").strip()
    machine = str(run.get("machine") or "")
    try:
        id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
        _, hc_on = resolve_observer_machine_route(machine, id_ctx)
    except Exception as exc:
        return None, None, str(exc)
    repo = str(run.get("repo") or "")
    branch = str(run.get("branch") or "") or None
    base_commit = str(run.get("base_commit") or "")
    base_branch = str(run.get("base_branch") or "")

    try:
        if teardown:
            td_res = teardown_worktree_preserve_branch(
                repo,
                worktree,
                branch,
                base_commit,
                base_branch=base_branch,
                machine=hc_on,
                runner=cmd_runner,
            )
            err = "; ".join(str(e) for e in (td_res.get("errors") or [])) or None
            if td_res.get("worktree_removed"):
                kill_res = kill_completed_temp_terminal(run, id_ctx=id_ctx, hc_runner=hc_runner)
                td_res.update(kill_res)
                updated = record_cleanup_retention(hub_client, run_id, td_res)
                return updated, td_res, err
            return None, td_res, err

        status_info: dict[str, Any] | None = None
        missing = False
        try:
            status_info = inspect_worktree_status(worktree, base_commit, machine=hc_on, runner=cmd_runner)
        except WorktreeError as exc:
            if is_missing_worktree_message(str(exc)) and (
                hc_on is not None or cmd_runner is not None or not Path(worktree).exists()
            ):
                missing = True
            else:
                raise

        branch_status = (
            inspect_branch_status(repo, branch, base_branch, base_commit, machine=hc_on, runner=cmd_runner)
            if (branch and repo)
            else {"branch_exists": False, "merged": False, "unmerged_commit_count": 0}
        )
        merged = bool(
            branch
            and repo
            and (missing or (status_info is not None and not status_info["dirty"]))
            and branch_status["merged"]
        )
        head_commit_count = int(status_info.get("commit_count") or 0) if status_info is not None else 0
        unmerged_commit_count = resolve_unmerged_commit_count(
            branch_status, merged=merged, head_commit_count=head_commit_count
        )

        should_remove = missing
        if not should_remove and status_info is not None and not status_info["dirty"]:
            clean_base_commit = base_commit.strip()
            has_unmerged_commits = bool(
                (unmerged_commit_count > 0)
                or (branch_status.get("branch_exists") and not merged)
                or (not clean_base_commit and branch and not merged)
            )
            if not has_unmerged_commits or merged:
                should_remove = True

        if not should_remove:
            return None, None, None

        target_branch = branch if merged else None
        removal = remove_worktree(
            repo,
            worktree,
            branch=target_branch,
            expected_branch=branch,
            missing_on_disk=missing,
            base_branch=base_branch,
            machine=hc_on,
            force=True,
            runner=cmd_runner,
        )
        removal["unmerged_commit_count"] = 0 if removal.get("branch_deleted") else unmerged_commit_count
        err = "; ".join(str(e) for e in (removal.get("errors") or [])) or None
        if removal.get("worktree_removed"):
            kill_res = kill_completed_temp_terminal(run, id_ctx=id_ctx, hc_runner=hc_runner)
            removal.update(kill_res)
            updated = record_cleanup_retention(hub_client, run_id, removal)
            return updated, removal, err
        return None, removal, err
    except (WorktreeError, HubError, OSError, ValueError) as exc:
        return None, None, str(exc)
