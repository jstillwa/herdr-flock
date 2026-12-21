"""Shared safe branch merge command (`team merge`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from herdr_team._worktree_removal import _parse_porcelain_path
from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands.complete import complete_bead
from herdr_team.config import read_token
from herdr_team.handoffs import find_reusable_passing_verification
from herdr_team.herdr import HcRunner
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    discover_identity_context,
    resolve_observer_machine_route,
)
from herdr_team.worktrees import (
    WorktreeError,
    detect_cross_worktree_overlaps,
    execute_git_merge,
    inspect_repo_merge_state,
    inspect_worktree_status,
    is_missing_worktree_message,
    validate_merge_branch,
)


def _resolve_merge_run(hub_client: HubClient, target_id: str) -> dict[str, Any]:
    clean_target = (target_id or "").strip()
    if not clean_target:
        raise CliError(
            "Target run_id or bead_id must be non-empty",
            payload={"error": "invalid_target", "target_id": target_id},
        )
    try:
        return hub_client.get_run(clean_target)
    except HubError as exc:
        if exc.status_code != 404:
            raise
    runs = hub_client.list_runs(bead_id=clean_target, limit=50)
    for r in runs:
        if str(r.get("branch") or "").strip() and str(r.get("repo") or "").strip():
            return r
    if runs:
        return runs[0]
    raise CliError(
        f"No run found for '{clean_target}'",
        payload={"error": "run_not_found", "target_id": clean_target},
    )


def _best_effort_closed_bead_ids(bd_client: Any) -> set[str]:
    if bd_client is None:
        return set()
    try:
        closed = bd_client.list_issues(status="closed", limit=500)
    except (BeadsError, OSError, ValueError):
        return set()
    out: set[str] = set()
    for b in closed or ():
        if isinstance(b, dict) and b.get("id"):
            out.add(str(b["id"]))
    return out


def _format_merge_text(data: dict[str, Any]) -> str:
    if data.get("dry_run"):
        status = "READY" if data.get("can_merge") else "BLOCKED"
        lines = [
            (
                f"Merge preview [{status}]: {data.get('branch')} -> {data.get('into_branch')} "
                f"({data.get('commit_count', 0)} commit(s))"
            )
        ]
        if data.get("already_merged"):
            lines.append("  Already merged into target branch.")
        for b in data.get("blockers") or []:
            lines.append(f"  BLOCKER [{b.get('code')}]: {b.get('message')}")
        for w in data.get("warnings") or []:
            lines.append(f"  WARN: {w}")
        for ov in data.get("overlaps") or []:
            state = "dirty" if ov.get("dirty") else "committed"
            owner = ov.get("bead_id") or ov.get("run_id")
            lines.append(f"  OVERLAP: {ov.get('file')} ({state} in {owner} / {ov.get('agent') or 'agent'})")
        if data.get("integration_suggestion"):
            lines.append(f"  Suggestion: {data['integration_suggestion']}")
        return "\n".join(lines)

    action = "Already merged" if data.get("already_merged") else "Merged"
    msg = f"{action} {data.get('branch')} -> {data.get('into_branch')} in {data.get('repo')}"
    if data.get("closed") is True:
        msg += f"; closed {data.get('bead_id')}"
    elif data.get("closed") is False and data.get("bead_id"):
        reason = (data.get("verification_gate") or {}).get("reason") or "verification gate downgraded to review"
        msg += f"; {data.get('bead_id')} stayed in {data.get('outcome')}: {reason}"
    return msg


def merge_run(
    *,
    target_id: str,
    hub_client: HubClient,
    bd_client: Any = None,
    dry_run: bool = False,
    into: str | None = None,
    close: bool = False,
    yes: bool = False,
    require_verification: bool = False,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Preview or execute a guarded `--no-ff` branch merge for a bead or run."""
    run = _resolve_merge_run(hub_client, target_id)
    run_id = str(run["id"])
    bead_id = str(run.get("bead_id") or "").strip()
    if run.get("identity_state") == "unresolved":
        raise CliError(
            f"Run '{run_id}' has unresolved legacy identity; run 'team config identity-repair'",
            payload={"error": "identity_unresolved", "run_id": run_id, "repair_reasons": run.get("repair_reasons", [])},
        )

    repo = str(run.get("repo") or "").strip()
    raw_branch = str(run.get("branch") or "").strip()
    if not repo:
        raise CliError(
            f"Run '{run_id}' has no linked repository path",
            payload={"error": "missing_repo", "run_id": run_id, "bead_id": bead_id},
        )
    if not raw_branch:
        raise CliError(
            f"Run '{run_id}' has no linked branch",
            payload={"error": "missing_branch", "run_id": run_id, "bead_id": bead_id},
        )
    try:
        branch = validate_merge_branch(raw_branch)
    except WorktreeError as exc:
        raise CliError(
            str(exc),
            payload={"error": "invalid_branch", "run_id": run_id, "bead_id": bead_id, "branch": raw_branch},
        ) from exc

    clean_into = (into or "").strip()
    if clean_into:
        try:
            clean_into = validate_merge_branch(clean_into)
        except WorktreeError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_branch", "run_id": run_id, "bead_id": bead_id, "into": clean_into},
            ) from exc

    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    _, hc_on = resolve_observer_machine_route(str(run.get("machine") or ""), id_ctx)

    base_commit = str(run.get("base_commit") or "").strip()
    base_branch = str(run.get("base_branch") or "").strip()
    worktree = str(run.get("worktree") or "").strip()

    try:
        repo_state = inspect_repo_merge_state(
            repo,
            branch,
            base_commit=base_commit,
            machine=hc_on,
            runner=cmd_runner,
        )
    except WorktreeError as exc:
        raise CliError(
            f"Failed to inspect repository {repo}: {exc}",
            payload={"error": "repo_inspect_failed", "run_id": run_id, "repo": repo, "detail": str(exc)},
        ) from exc

    dirty_worktree = False
    dirty_worktree_files: list[str] = []
    worktree_missing = False
    if worktree and run.get("worktree_kept", True):
        try:
            wt_status = inspect_worktree_status(worktree, base_commit, machine=hc_on, runner=cmd_runner)
            dirty_worktree = bool(wt_status.get("dirty"))
            dirty_worktree_files = [
                p
                for line in (wt_status.get("status_porcelain") or "").splitlines()
                if (p := _parse_porcelain_path(line))
            ]
        except WorktreeError as exc:
            if is_missing_worktree_message(str(exc)):
                worktree_missing = True
            else:
                raise CliError(
                    f"Failed to inspect worktree {worktree}: {exc}",
                    payload={
                        "error": "worktree_inspect_failed",
                        "run_id": run_id,
                        "worktree": worktree,
                        "detail": str(exc),
                    },
                ) from exc

    committed_files = list(repo_state.get("committed_files") or [])
    target_files = set(committed_files) | set(dirty_worktree_files)

    try:
        candidate_runs = hub_client.list_runs(limit=200)
    except (HubError, OSError, ValueError):
        candidate_runs = []
    closed_bead_ids = _best_effort_closed_bead_ids(bd_client)
    overlaps, integration_suggestion = detect_cross_worktree_overlaps(
        run,
        target_files,
        candidate_runs,
        closed_bead_ids=closed_bead_ids,
        identity_ctx=id_ctx,
        runner=cmd_runner,
    )

    into_branch = str(repo_state.get("into_branch") or "HEAD")
    detached_head = bool(repo_state.get("detached_head"))
    dirty_repo = bool(repo_state.get("dirty_repo"))
    dirty_repo_files = list(repo_state.get("dirty_repo_files") or [])
    branch_exists = bool(repo_state.get("branch_exists"))
    already_merged = bool(repo_state.get("already_merged"))
    commit_count = int(repo_state.get("commit_count") or 0)
    has_conflicts = bool(repo_state.get("has_conflicts"))
    conflict_files = list(repo_state.get("conflict_files") or [])

    blockers: list[dict[str, str]] = []
    warnings: list[str] = []

    if detached_head:
        blockers.append(
            {
                "code": "detached_head",
                "message": f"Repository '{repo}' is in detached HEAD state; checkout a target branch first.",
            }
        )
    if not branch_exists:
        blockers.append({"code": "branch_not_found", "message": f"Branch '{branch}' does not exist in '{repo}'."})
    if clean_into and not detached_head and into_branch != clean_into:
        blockers.append(
            {
                "code": "branch_mismatch",
                "message": f"Repository '{repo}' is on '{into_branch}', expected '{clean_into}'.",
            }
        )
    if dirty_repo:
        blockers.append(
            {
                "code": "dirty_repo",
                "message": f"Repository '{repo}' has {len(dirty_repo_files)} uncommitted change(s); commit or stash before merging.",
            }
        )
    if dirty_worktree and not yes:
        blockers.append(
            {
                "code": "dirty_worktree",
                "message": f"Worktree '{worktree}' has {len(dirty_worktree_files)} uncommitted file(s); commit them or pass --yes to merge committed branch.",
            }
        )
    if has_conflicts:
        blockers.append(
            {
                "code": "merge_conflict",
                "message": f"Merging '{branch}' into '{into_branch}' conflicts in {len(conflict_files) or 'one or more'} file(s).",
            }
        )
    if require_verification and not already_merged:
        passing_ver = (
            find_reusable_passing_verification(hub_client, bead_id=bead_id, target_run=run) if bead_id else None
        )
        if passing_ver is None:
            blockers.append(
                {
                    "code": "verification_required",
                    "message": "Passing handoff verification is required before merging (--require-verification).",
                }
            )

    if base_branch and not detached_head and into_branch != base_branch:
        warnings.append(f"Current branch '{into_branch}' differs from run base_branch '{base_branch}'.")
    if dirty_worktree and yes:
        warnings.append("Worktree has uncommitted changes that are not included in the merged branch.")
    if worktree_missing:
        warnings.append("Worktree directory is missing on disk; inspecting recorded branch in repository.")
    if run.get("status") in ("starting", "running") and bead_id and str(run.get("bead_id") or "") == bead_id:
        warnings.append(f"Worker run '{run_id}' is still marked {run.get('status')}.")
    if overlaps:
        warnings.append(integration_suggestion or f"Cross-worktree file overlap detected ({len(overlaps)} overlap(s)).")

    preview_payload: dict[str, Any] = {
        "dry_run": True,
        "can_merge": len(blockers) == 0,
        "run_id": run_id,
        "bead_id": bead_id,
        "agent": str(run.get("agent") or ""),
        "repo": repo,
        "branch": branch,
        "into_branch": into_branch,
        "base_branch": base_branch,
        "commit_count": commit_count,
        "already_merged": already_merged,
        "dirty_repo": dirty_repo,
        "dirty_repo_files": dirty_repo_files,
        "dirty_worktree": dirty_worktree,
        "dirty_worktree_files": dirty_worktree_files,
        "has_conflicts": has_conflicts,
        "conflict_files": conflict_files,
        "files_changed": sorted(target_files),
        "overlaps": overlaps,
        "integration_suggestion": integration_suggestion,
        "blockers": blockers,
        "warnings": warnings,
    }
    if dry_run:
        return preview_payload

    if blockers:
        first = blockers[0]
        raise CliError(
            first["message"],
            payload={
                "error": first["code"],
                "run_id": run_id,
                "bead_id": bead_id,
                "repo": repo,
                "branch": branch,
                "into_branch": into_branch,
                "dirty_repo_files": dirty_repo_files,
                "dirty_worktree_files": dirty_worktree_files,
                "conflict_files": conflict_files,
                "blockers": blockers,
                "overlaps": overlaps,
            },
        )

    merge_commit = ""
    if not already_merged:
        merge_res = execute_git_merge(repo, branch, machine=hc_on, runner=cmd_runner)
        if not merge_res.get("ok"):
            c_files = list(merge_res.get("conflict_files") or [])
            err_code = "merge_conflict" if c_files else "merge_failed"
            raise CliError(
                str(merge_res.get("error") or "git merge failed"),
                payload={
                    "error": err_code,
                    "run_id": run_id,
                    "bead_id": bead_id,
                    "repo": repo,
                    "branch": branch,
                    "into_branch": into_branch,
                    "conflict_files": c_files,
                    "aborted": bool(merge_res.get("aborted")),
                },
            )
        merge_commit = str(merge_res.get("merge_commit") or "")

    out: dict[str, Any] = {
        "ok": True,
        "merged": True,
        "already_merged": already_merged,
        "run_id": run_id,
        "bead_id": bead_id,
        "repo": repo,
        "branch": branch,
        "into_branch": into_branch,
        "base_branch": base_branch,
        "commit_count": commit_count,
        "merge_commit": merge_commit,
        "overlaps": overlaps,
        "integration_suggestion": integration_suggestion,
        "warnings": warnings,
    }

    if close:
        if not bead_id:
            raise CliError(
                f"Merged {branch}, but run '{run_id}' has no linked bead_id to close",
                payload={"error": "missing_bead_id", "run_id": run_id, "merged": True},
            )
        if bd_client is None:
            raise CliError(
                "Merged branch, but Beads client is unavailable for --close",
                payload={"error": "bd_unavailable", "run_id": run_id, "bead_id": bead_id, "merged": True},
            )
        complete_res = complete_bead(
            bead_id=bead_id,
            hub_client=hub_client,
            bd_client=bd_client,
            outcome="done",
            run_id=run_id,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
        )
        out["closed"] = complete_res.get("outcome") == "done"
        out["outcome"] = complete_res.get("outcome")
        out["verification_gate"] = complete_res.get("verification_gate")
        out["complete_result"] = complete_res

    return out


def _cmd_merge(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if bool(getattr(args, "queue", False)):
        if bool(getattr(args, "dry_run", False)):
            raise CliError(
                "--dry-run cannot be combined with --queue",
                payload={"error": "invalid_flags"},
            )
        with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
            clean_into = (args.into or "").strip()
            verify_cmd = str(getattr(args, "verify_cmd", None) or "").strip()
            allow_unverified = bool(getattr(args, "allow_unverified", False))
            req_ver = bool(getattr(args, "require_verification", False))
            if req_ver:
                if allow_unverified or verify_cmd.lower() == "none":
                    raise CliError(
                        "Cannot combine --require-verification with --allow-unverified or --verify-cmd none",
                        payload={"error": "verification_required"},
                    )
                run = _resolve_merge_run(eff_hub, args.target_id)
                bead_id = str(run.get("bead_id") or "").strip()
                passing_ver = (
                    find_reusable_passing_verification(eff_hub, bead_id=bead_id, target_run=run) if bead_id else None
                )
                if passing_ver is None:
                    raise CliError(
                        "Passing handoff verification is required before merging (--require-verification).",
                        payload={"error": "verification_required", "run_id": run.get("id"), "bead_id": bead_id},
                    )
            item = eff_hub.enqueue_merge_queue(
                target_id=args.target_id,
                base_branch=clean_into,
                require_checked_out_base=bool(clean_into),
                verify_cmd=verify_cmd,
                allow_unverified=allow_unverified,
                close_on_merge=bool(args.close),
                yes=bool(args.yes),
            )
            _print_output(
                item,
                as_json,
                lambda it: (
                    f"Queued merge {it['id']}: {it.get('branch')} -> {it.get('base_branch')} in {it.get('repo')}"
                ),
            )
            return 0

    want_close = bool(getattr(args, "close", False)) and not bool(getattr(args, "dry_run", False))

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        if want_close:
            with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
                res = merge_run(
                    target_id=args.target_id,
                    hub_client=eff_hub,
                    bd_client=eff_bd,
                    dry_run=bool(args.dry_run),
                    into=args.into,
                    close=True,
                    yes=bool(args.yes),
                    require_verification=bool(getattr(args, "require_verification", False)),
                    hc_runner=ctx.hc_runner,
                    cmd_runner=ctx.cmd_runner,
                )
        else:
            eff_bd_opt: Any = ctx.bd_client
            own_bd = False
            if eff_bd_opt is None:
                try:
                    token: str | None = None
                    token_path = Path(ctx.cfg.bd_token_file).expanduser()
                    if token_path.is_file():
                        token = read_token(token_path)
                    eff_bd_opt = BeadsHttpClient(ctx.cfg.bd_url, token=token, actor="team-cli", timeout=2.0)
                    own_bd = True
                except Exception:
                    eff_bd_opt = None
            try:
                res = merge_run(
                    target_id=args.target_id,
                    hub_client=eff_hub,
                    bd_client=eff_bd_opt,
                    dry_run=bool(args.dry_run),
                    into=args.into,
                    close=False,
                    yes=bool(args.yes),
                    require_verification=bool(getattr(args, "require_verification", False)),
                    hc_runner=ctx.hc_runner,
                    cmd_runner=ctx.cmd_runner,
                )
            finally:
                if own_bd and eff_bd_opt is not None:
                    try:
                        eff_bd_opt.close()
                    except Exception:
                        pass

        _print_output(res, as_json, _format_merge_text)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_merge = subparsers.add_parser("merge", help="Safely preview or merge a run/bead branch into the repository")
    p_merge.add_argument("target_id", help="Run ID or bead ID to merge")
    p_merge.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview merge checks, conflicts, and cross-worktree overlaps without merging",
    )
    p_merge.add_argument("--into", default=None, help="Require repository HEAD to match this branch")
    p_merge.add_argument(
        "--close",
        action="store_true",
        help="After merging, complete the linked bead as done (enforces verification gate)",
    )
    p_merge.add_argument(
        "--yes", action="store_true", help="Proceed even when the run worktree has uncommitted changes"
    )
    p_merge.add_argument(
        "--require-verification",
        action="store_true",
        help="Block merge unless the run/bead has a passing handoff verification record",
    )
    p_merge.add_argument(
        "--queue",
        action="store_true",
        help="Enqueue onto the hub-serialized merge queue (rebase -> verify -> fast-forward)",
    )
    p_merge.add_argument(
        "--verify-cmd",
        default=None,
        help="Verification command for --queue (overrides hub repo setting; 'none' to opt out)",
    )
    p_merge.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Allow --queue fast-forward when no verification command is configured",
    )
    p_merge.add_argument("--json", action="store_true")
    p_merge.set_defaults(func=_cmd_merge)
