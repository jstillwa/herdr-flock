"""Worktree cleanup commands (`clean`, `clean --all`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._clean_liveness import (
    check_run_terminal_live,
    fetch_hc_snapshot,
    record_cleanup_retention,
)
from herdr_team.commands._clean_render import (
    _build_clean_run_preview,
    _format_clean_all,
    _format_clean_run,
    _unmerged_commit_note,
)
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.config import TeamConfig, read_token, resolve_token_path
from herdr_team.herdr import HcRunner
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    discover_identity_context,
    resolve_observer_machine_route,
)
from herdr_team.terminals import TerminalIndex
from herdr_team.worktrees import (
    WorktreeError,
    inspect_branch_status,
    inspect_diff,
    inspect_worktree_status,
    is_missing_worktree_message,
    remove_worktree,
    resolve_unmerged_commit_count,
    teardown_worktree_preserve_branch,
    verify_worktree_for_removal,
)


def _is_existing_local_path(worktree: str, machine: str | None, cmd_runner: HcRunner | None) -> bool:
    return machine is None and cmd_runner is None and bool(worktree) and Path(worktree).exists()


def _resolve_clean_run(hub_client: HubClient, target_id: str) -> dict[str, Any]:
    try:
        return hub_client.get_run(target_id)
    except HubError as exc:
        if exc.status_code != 404:
            raise
    runs = hub_client.list_runs(bead_id=target_id, limit=50)
    for r in runs:
        if r.get("worktree_kept", True):
            return r
    if runs:
        return runs[0]
    raise CliError(
        f"No run found for '{target_id}'",
        payload={"error": "run_not_found", "target_id": target_id},
    )


def clean_run(
    *,
    target_id: str,
    hub_client: HubClient,
    yes: bool = False,
    dry_run: bool = False,
    keep_branches: bool = False,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    cfg: TeamConfig | None = None,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Remove a run's worktree and branch after verifying no live terminal or unmerged diff."""
    del cfg, hub_machine
    run = _resolve_clean_run(hub_client, target_id)
    run_id = str(run["id"])
    if run.get("identity_state") == "unresolved":
        raise CliError(
            f"Run '{run_id}' has unresolved legacy identity; run 'team config identity-repair'",
            payload={"error": "identity_unresolved", "run_id": run_id, "repair_reasons": run.get("repair_reasons", [])},
        )

    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    snapshot = id_ctx.enrich_snapshot(fetch_hc_snapshot(hc_runner=hc_runner))
    idx = TerminalIndex.from_snapshot(snapshot, identity_ctx=id_ctx)
    live_terminal = check_run_terminal_live(
        run,
        snapshot=snapshot,
        idx=idx,
        hub_client=hub_client,
        hc_runner=hc_runner,
        check_label_query=True,
    )

    if live_terminal is not None and not dry_run:
        raise CliError(
            f"Refusing to clean run {run_id}: terminal {live_terminal} is still live",
            payload={"error": "terminal_still_live", "run_id": run_id, "terminal": live_terminal},
        )

    _, hc_on = resolve_observer_machine_route(str(run.get("machine") or ""), id_ctx)
    worktree = str(run.get("worktree") or "")
    repo = str(run.get("repo") or "")
    branch = str(run.get("branch") or "") or None
    base_commit = str(run.get("base_commit") or "")
    base_branch = str(run.get("base_branch") or "")

    if not worktree:
        if dry_run:
            branch_status = (
                inspect_branch_status(repo, branch, base_branch, base_commit, machine=hc_on, runner=cmd_runner)
                if (branch and repo)
                else {"branch_exists": False, "merged": False, "unmerged_commit_count": 0}
            )
            return _build_clean_run_preview(
                run=run,
                worktree="",
                branch=branch,
                base_commit=base_commit,
                diff_info=None,
                branch_status=branch_status,
                merged=bool(branch_status.get("merged")),
                verify_err=None,
                yes=yes,
                keep_branches=keep_branches,
                live_terminal=live_terminal,
            )
        updated = hub_client.update_run(
            run_id,
            worktree_kept=False,
            worktree_dir_kept=False,
            branch_kept=bool(branch),
        )
        return {
            "run": updated,
            "removal": {"worktree_removed": False, "branch_deleted": False, "errors": []},
            "diff": None,
        }

    try:
        status_info: dict[str, Any] | None = inspect_worktree_status(
            worktree, base_commit, machine=hc_on, runner=cmd_runner
        )
    except WorktreeError as exc:
        if not is_missing_worktree_message(str(exc)) or _is_existing_local_path(worktree, hc_on, cmd_runner):
            raise CliError(
                f"Failed to inspect worktree {worktree}: {exc}",
                payload={
                    "error": "worktree_inspect_failed",
                    "run_id": run_id,
                    "worktree": worktree,
                    "detail": str(exc),
                },
            ) from exc
        status_info = None

    branch_status = (
        inspect_branch_status(repo, branch, base_branch, base_commit, machine=hc_on, runner=cmd_runner)
        if (branch and repo)
        else {"branch_exists": False, "merged": False, "unmerged_commit_count": 0}
    )
    merged = bool(branch and repo and (status_info is None or not status_info["dirty"]) and branch_status["merged"])
    head_commit_count = int(status_info.get("commit_count") or 0) if status_info is not None else 0
    unmerged_commit_count = resolve_unmerged_commit_count(
        branch_status, merged=merged, head_commit_count=head_commit_count
    )

    verify_err: str | None = None
    if status_info is not None:
        _, verify_err = verify_worktree_for_removal(repo, worktree, branch, machine=hc_on, runner=cmd_runner)

    if dry_run:
        return _build_clean_run_preview(
            run=run,
            worktree=worktree,
            branch=branch,
            base_commit=base_commit,
            diff_info=status_info,
            branch_status=branch_status,
            merged=merged,
            verify_err=verify_err,
            yes=yes,
            keep_branches=keep_branches,
            live_terminal=live_terminal,
        )

    if status_info is not None:
        clean_base_commit = base_commit.strip()
        has_unmerged_commits = bool(
            (unmerged_commit_count > 0)
            or (branch_status.get("branch_exists") and not merged)
            or (not clean_base_commit and branch and not merged)
        )
        has_unmerged = bool(status_info["dirty"] or (has_unmerged_commits and not merged))
        if has_unmerged and not yes and not keep_branches:
            raise CliError(
                (
                    f"Worktree {worktree} has uncommitted or unmerged changes "
                    f"({_unmerged_commit_note(unmerged_commit_count)}); pass --yes to remove"
                ),
                payload={
                    "error": "unmerged_work",
                    "run_id": run_id,
                    "worktree": worktree,
                    "branch": branch,
                    "dirty": status_info["dirty"],
                    "commit_count": unmerged_commit_count,
                    "unmerged_commit_count": unmerged_commit_count,
                },
            )

    diff_info: dict[str, Any] | None = (
        inspect_diff(worktree, base_commit, machine=hc_on, runner=cmd_runner)
        if (status_info is not None and verify_err is None)
        else None
    )

    if keep_branches:
        removal = teardown_worktree_preserve_branch(
            repo,
            worktree,
            branch,
            base_commit,
            base_branch=base_branch,
            machine=hc_on,
            runner=cmd_runner,
        )
    else:
        target_branch = branch if (merged or yes) else None
        removal = remove_worktree(
            repo,
            worktree,
            branch=target_branch,
            expected_branch=branch,
            missing_on_disk=(status_info is None),
            allow_unmerged_branch=yes,
            base_branch=base_branch,
            machine=hc_on,
            force=True,
            runner=cmd_runner,
        )
        removal["unmerged_commit_count"] = 0 if removal.get("branch_deleted") else unmerged_commit_count
    if removal.get("errors") and not removal.get("worktree_removed"):
        raise CliError(
            f"Failed to remove worktree {worktree}: {'; '.join(removal['errors'])}",
            payload={
                "error": "worktree_remove_failed",
                "run_id": run_id,
                "worktree": worktree,
                "removal": removal,
            },
        )
    updated = record_cleanup_retention(hub_client, run_id, removal)
    if removal.get("errors"):
        raise CliError(
            f"Removed worktree {worktree} but branch cleanup failed: {'; '.join(removal['errors'])}",
            payload={
                "error": "branch_delete_failed",
                "run_id": run_id,
                "worktree": worktree,
                "branch": branch,
                "run": updated,
                "removal": removal,
            },
        )
    return {"run": updated, "removal": removal, "diff": diff_info}


def _is_run_terminal_live(
    r: dict[str, Any],
    *,
    run_id: str,
    snapshot: dict[str, Any],
    index: TerminalIndex,
    live_labeled_runs: set[tuple[str, str]],
    active_runs: list[dict[str, Any]],
    hub_client: HubClient,
    hc_runner: HcRunner | None,
) -> bool:
    r_mach = str(r.get("machine") or "").strip()
    if r.get("status") in ("starting", "running") or (run_id, r_mach) in live_labeled_runs:
        return True
    return (
        check_run_terminal_live(
            r,
            snapshot=snapshot,
            idx=index,
            hub_client=hub_client,
            active_runs=active_runs,
            hc_runner=hc_runner,
            check_label_query=bool(index.live_terminals),
        )
        is not None
    )


def _execute_bulk_clean(
    *,
    hub_client: HubClient,
    run_id: str,
    repo: str,
    worktree: str,
    branch: str | None,
    expected_branch: str | None = None,
    missing_on_disk: bool = False,
    allow_unmerged_branch: bool = False,
    base_commit: str,
    base_branch: str,
    hc_on: str | None,
    keep_branches: bool,
    cmd_runner: HcRunner | None,
) -> dict[str, Any]:
    if keep_branches:
        removal = teardown_worktree_preserve_branch(
            repo,
            worktree,
            expected_branch or branch,
            base_commit,
            base_branch=base_branch,
            machine=hc_on,
            runner=cmd_runner,
        )
    else:
        removal = remove_worktree(
            repo,
            worktree,
            branch=branch,
            expected_branch=expected_branch,
            missing_on_disk=missing_on_disk,
            allow_unmerged_branch=allow_unmerged_branch,
            base_branch=base_branch,
            machine=hc_on,
            force=True,
            runner=cmd_runner,
        )
    if removal.get("errors") and not removal.get("worktree_removed"):
        raise WorktreeError("; ".join(str(e) for e in removal["errors"]))
    record_cleanup_retention(hub_client, run_id, removal)
    if removal.get("errors"):
        raise WorktreeError("; ".join(str(e) for e in removal["errors"]))
    return removal


def _classify_bulk_reason(
    diff_info: dict[str, Any],
    *,
    has_unmerged_commits: bool,
    merged: bool,
    bead_closed: bool,
    keep_branches: bool,
    yes: bool,
) -> str:
    if merged and not diff_info["dirty"]:
        return "merged"
    if bead_closed and not diff_info["dirty"] and has_unmerged_commits and not yes and not keep_branches:
        return "bead_closed"
    if (diff_info["dirty"] or has_unmerged_commits) and keep_branches:
        return "keep_branches"
    if (diff_info["dirty"] or has_unmerged_commits) and yes:
        return "forced"
    return "clean"


def _clean_single_bulk_candidate(
    r: dict[str, Any],
    *,
    hub_client: HubClient,
    snapshot: dict[str, Any],
    index: TerminalIndex,
    live_labeled_runs: set[str],
    active_runs: list[dict[str, Any]],
    closed_bead_ids: set[str],
    yes: bool,
    dry_run: bool,
    keep_branches: bool,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
) -> tuple[str, dict[str, Any]]:
    run_id = str(r.get("id") or "")
    bead_id = str(r.get("bead_id") or "")
    worktree = str(r.get("worktree") or "")
    repo = str(r.get("repo") or "")
    branch = str(r.get("branch") or "") or None
    base_commit = str(r.get("base_commit") or "")
    base_branch = str(r.get("base_branch") or "")
    r_machine = str(r.get("machine") or "")
    base_entry: dict[str, Any] = {
        "run_id": run_id,
        "bead_id": bead_id,
        "worktree": worktree,
        "branch": branch,
        "machine": r_machine or (index.identity_ctx.own_machine if index.identity_ctx else "local"),
    }
    if r.get("identity_state") == "unresolved":
        return "skipped", {**base_entry, "reason": "identity_unresolved"}
    try:
        assert index.identity_ctx is not None
        _, hc_on = resolve_observer_machine_route(r_machine, index.identity_ctx)
    except IdentityError as exc:
        return "failed", {**base_entry, "error": str(exc)}

    if _is_run_terminal_live(
        r,
        run_id=run_id,
        snapshot=snapshot,
        index=index,
        live_labeled_runs=live_labeled_runs,
        active_runs=active_runs,
        hub_client=hub_client,
        hc_runner=hc_runner,
    ):
        return "skipped", {**base_entry, "reason": "live_terminal"}

    try:
        if not worktree:
            branch_status = (
                inspect_branch_status(repo, branch, base_branch, base_commit, machine=hc_on, runner=cmd_runner)
                if (branch and repo)
                else {"branch_exists": False, "merged": False, "unmerged_commit_count": 0}
            )
            unmerged_cnt = int(branch_status.get("unmerged_commit_count") or 0)
            entry = {
                **base_entry,
                "reason": "no_worktree_path",
                "unmerged_commit_count": unmerged_cnt,
                "branch_kept": bool(branch),
            }
            if dry_run:
                return "would_clean", entry
            hub_client.update_run(
                run_id,
                worktree_kept=False,
                worktree_dir_kept=False,
                branch_kept=bool(branch),
            )
            return "cleaned", entry

        status_info: dict[str, Any] | None = None
        missing = False
        try:
            status_info = inspect_worktree_status(worktree, base_commit, machine=hc_on, runner=cmd_runner)
        except WorktreeError as exc:
            if not is_missing_worktree_message(str(exc)) or _is_existing_local_path(worktree, hc_on, cmd_runner):
                raise
            missing = True

        branch_status = (
            inspect_branch_status(repo, branch, base_branch, base_commit, machine=hc_on, runner=cmd_runner)
            if (branch and repo)
            else {"branch_exists": False, "merged": False, "unmerged_commit_count": 0}
        )
        merged = bool(branch and repo and (status_info is None or not status_info["dirty"]) and branch_status["merged"])
        head_commit_count = int(status_info.get("commit_count") or 0) if status_info is not None else 0
        unmerged_commit_count = resolve_unmerged_commit_count(
            branch_status, merged=merged, head_commit_count=head_commit_count
        )
        bead_closed = bool(bead_id and bead_id in closed_bead_ids)

        if missing:
            target_branch = branch if ((not keep_branches) and (merged or yes)) else None
            branch_kept = bool(branch and target_branch is None)
            entry = {
                **base_entry,
                "reason": "missing_on_disk",
                "merged": merged,
                "unmerged_commit_count": unmerged_commit_count,
                "branch_kept": branch_kept,
            }
            if dry_run:
                return "would_clean", {
                    **entry,
                    "would_delete_branch": bool(target_branch),
                    "would_keep_branch": branch_kept,
                }
            removal = _execute_bulk_clean(
                hub_client=hub_client,
                run_id=run_id,
                repo=repo,
                worktree=worktree,
                branch=target_branch,
                expected_branch=branch,
                missing_on_disk=True,
                allow_unmerged_branch=yes,
                base_commit=base_commit,
                base_branch=base_branch,
                hc_on=hc_on,
                keep_branches=False,
                cmd_runner=cmd_runner,
            )
            removal["unmerged_commit_count"] = 0 if removal.get("branch_deleted") else unmerged_commit_count
            return "cleaned", {**entry, "removal": removal}

        assert status_info is not None
        has_unmerged_commits = bool(
            (unmerged_commit_count > 0)
            or (branch_status.get("branch_exists") and not merged)
            or (not base_commit.strip() and branch and not merged)
        )
        safe = (not status_info["dirty"]) and ((not has_unmerged_commits) or merged or bead_closed)
        if not safe and not yes and not keep_branches:
            return "skipped", {
                **base_entry,
                "reason": "unmerged_work",
                "dirty": status_info["dirty"],
                "commit_count": unmerged_commit_count,
                "unmerged_commit_count": unmerged_commit_count,
            }

        reason = _classify_bulk_reason(
            status_info,
            has_unmerged_commits=has_unmerged_commits,
            merged=merged,
            bead_closed=bead_closed,
            keep_branches=keep_branches,
            yes=yes,
        )
        if dry_run:
            _, verify_err = verify_worktree_for_removal(repo, worktree, branch, machine=hc_on, runner=cmd_runner)
            if verify_err is not None:
                return "failed", {**base_entry, "error": verify_err}
            would_delete_branch = bool(
                branch and (merged and not status_info["dirty"] if keep_branches else (merged or yes))
            )
            return "would_clean", {
                **base_entry,
                "reason": reason,
                "dirty": status_info["dirty"],
                "commit_count": unmerged_commit_count,
                "unmerged_commit_count": unmerged_commit_count,
                "merged": merged,
                "would_delete_branch": would_delete_branch,
                "would_keep_branch": bool(branch) and not would_delete_branch,
                "branch_kept": bool(branch) and not would_delete_branch,
            }

        target_branch = branch if (keep_branches or merged or yes) else None
        removal = _execute_bulk_clean(
            hub_client=hub_client,
            run_id=run_id,
            repo=repo,
            worktree=worktree,
            branch=target_branch,
            expected_branch=branch,
            missing_on_disk=False,
            allow_unmerged_branch=yes and not keep_branches,
            base_commit=base_commit,
            base_branch=base_branch,
            hc_on=hc_on,
            keep_branches=keep_branches,
            cmd_runner=cmd_runner,
        )
        removal["unmerged_commit_count"] = 0 if removal.get("branch_deleted") else unmerged_commit_count
        branch_kept = bool(removal.get("branch_kept"))
        return "cleaned", {
            **base_entry,
            "reason": reason,
            "removal": removal,
            "dirty": status_info["dirty"],
            "commit_count": unmerged_commit_count,
            "unmerged_commit_count": unmerged_commit_count,
            "merged": merged,
            "branch_kept": branch_kept,
        }
    except (WorktreeError, HubError, OSError) as exc:
        return "failed", {**base_entry, "error": str(exc)}


def clean_all_runs(
    *,
    hub_client: HubClient,
    bd_client: Any = None,
    yes: bool = False,
    dry_run: bool = False,
    keep_branches: bool = False,
    machine: str = "",
    project: str = "",
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    cfg: TeamConfig | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Bulk-clean finished runs with retained worktrees using safety and merge checks."""
    del cfg
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    want_machine_raw = (machine or "").strip()
    want_machine = id_ctx.normalize_machine(want_machine_raw) if want_machine_raw else ""
    want_project = (project or "").strip()

    all_runs = hub_client.list_runs(limit=500)
    active_runs = [ar for ar in all_runs if ar.get("status") in ("starting", "running")]
    candidates: list[dict[str, Any]] = []
    for r in all_runs:
        if not r.get("worktree_kept"):
            continue
        if want_machine and str(r.get("machine") or "").strip() != want_machine:
            continue
        if want_project and str(r.get("project") or "").strip() != want_project:
            continue
        candidates.append(r)

    snapshot = id_ctx.enrich_snapshot(fetch_hc_snapshot(hc_runner=hc_runner))
    index = TerminalIndex.from_snapshot(snapshot, active_runs=active_runs, identity_ctx=id_ctx)

    live_labeled_runs: set[tuple[str, str]] = set()
    for term in snapshot.get("terminals") or []:
        if term.get("state") == "live":
            labels = term.get("labels") or {}
            if isinstance(labels, dict):
                tr = str(labels.get("team.run") or "").strip()
                if tr:
                    live_labeled_runs.add((tr, index._term_machine_id(term)))

    closed_bead_ids: set[str] = set()
    if bd_client is not None:
        try:
            issues = bd_client.list_issues(all_issues=True, status="closed", limit=500)
            for issue in issues or []:
                if isinstance(issue, dict) and str(issue.get("status") or "").strip().lower() == "closed":
                    bid = str(issue.get("id") or "").strip()
                    if bid:
                        closed_bead_ids.add(bid)
        except Exception:
            closed_bead_ids = set()

    cleaned: list[dict[str, Any]] = []
    would_clean: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    buckets = {
        "cleaned": cleaned,
        "would_clean": would_clean,
        "skipped": skipped,
        "failed": failed,
    }

    for r in candidates:
        bucket, entry = _clean_single_bulk_candidate(
            r,
            hub_client=hub_client,
            snapshot=snapshot,
            index=index,
            live_labeled_runs=live_labeled_runs,
            active_runs=active_runs,
            closed_bead_ids=closed_bead_ids,
            yes=yes,
            dry_run=dry_run,
            keep_branches=keep_branches,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
        )
        buckets[bucket].append(entry)

    skipped_unmerged_ids = [str(s["run_id"]) for s in skipped if s.get("reason") == "unmerged_work" and s.get("run_id")]
    skipped_dirty_ids = [
        str(s["run_id"]) for s in skipped if s.get("reason") == "unmerged_work" and s.get("dirty") and s.get("run_id")
    ]
    return {
        "dry_run": dry_run,
        "cleaned": cleaned,
        "would_clean": would_clean,
        "skipped": skipped,
        "failed": failed,
        "skipped_unmerged_ids": skipped_unmerged_ids,
        "skipped_dirty_ids": skipped_dirty_ids,
        "counts": {
            "total_candidates": len(candidates),
            "cleaned": len(cleaned),
            "would_clean": len(would_clean),
            "skipped_live": sum(1 for s in skipped if s["reason"] == "live_terminal"),
            "skipped_unmerged": len(skipped_unmerged_ids),
            "failed": len(failed),
        },
    }


def _cmd_clean(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if args.all and args.target_id:
        raise CliError(
            "Cannot specify both target_id and --all",
            payload={"error": "invalid_args"},
            exit_code=2,
        )
    if not args.all and not args.target_id:
        raise CliError(
            "Specify a target_id or pass --all",
            payload={"error": "missing_target"},
            exit_code=2,
        )
    if not args.all and (args.machine is not None or args.project is not None):
        msg = "--machine and --project can only be used with --all"
        raise CliError(
            msg,
            payload={"error": "invalid_args", "message": msg},
            exit_code=2,
        )

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        if args.all:
            eff_bd: Any = ctx.bd_client
            own_bd = False
            if eff_bd is None:
                try:
                    token: str | None = None
                    token_path = resolve_token_path(ctx.cfg.bd_token_file)
                    if token_path.is_file():
                        token = read_token(token_path)
                    eff_bd = BeadsHttpClient(ctx.cfg.bd_url, token=token, actor="team-cli", timeout=2.0)
                    own_bd = True
                except Exception:
                    eff_bd = None
            try:
                res = clean_all_runs(
                    hub_client=eff_hub,
                    bd_client=eff_bd,
                    yes=bool(args.yes),
                    dry_run=bool(args.dry_run),
                    keep_branches=bool(args.keep_branches),
                    machine=args.machine or "",
                    project=args.project or "",
                    hc_runner=ctx.hc_runner,
                    cmd_runner=ctx.cmd_runner,
                    cfg=ctx.cfg,
                )
            finally:
                if own_bd and eff_bd is not None:
                    try:
                        eff_bd.close()
                    except Exception:
                        pass
            _print_output(res, as_json, _format_clean_all)
            return 0

        res = clean_run(
            target_id=args.target_id,
            hub_client=eff_hub,
            yes=bool(args.yes),
            dry_run=bool(args.dry_run),
            keep_branches=bool(args.keep_branches),
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            cfg=ctx.cfg,
        )
        _print_output(res, as_json, _format_clean_run if bool(args.dry_run) else None)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_clean = subparsers.add_parser("clean", help="Clean up finished run worktrees and branches")
    p_clean.add_argument("target_id", nargs="?", default=None)
    p_clean.add_argument("--all", action="store_true", help="Clean all finished runs with retained worktrees")
    p_clean.add_argument(
        "--dry-run", action="store_true", help="Preview cleanup without removing worktrees or updating hub"
    )
    p_clean.add_argument(
        "--keep-branches",
        action="store_true",
        help="Auto-commit dirty work and remove worktree while preserving unmerged branches",
    )
    p_clean.add_argument("--machine", default=None, help="Filter --all runs by machine")
    p_clean.add_argument("--project", default=None, help="Filter --all runs by project")
    p_clean.add_argument("--yes", action="store_true")
    p_clean.add_argument("--json", action="store_true")
    p_clean.set_defaults(func=_cmd_clean)
