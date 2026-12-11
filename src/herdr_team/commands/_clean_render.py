"""Dry-run preview construction and CLI output formatters for `team clean`."""

from __future__ import annotations

from typing import Any

from herdr_team.worktrees import resolve_unmerged_commit_count


def _unmerged_commit_note(count: int) -> str:
    return f"{count} unmerged commit{'s' if count != 1 else ''}"


def _build_clean_run_preview(
    *,
    run: dict[str, Any],
    worktree: str,
    branch: str | None,
    base_commit: str,
    diff_info: dict[str, Any] | None,
    branch_status: dict[str, Any],
    merged: bool,
    verify_err: str | None,
    yes: bool,
    keep_branches: bool,
    live_terminal: str | None,
) -> dict[str, Any]:
    run_id = str(run["id"])
    bead_id = str(run.get("bead_id") or "")
    worktree_exists = diff_info is not None
    dirty = bool(diff_info["dirty"]) if diff_info is not None else False
    dirty_file_count = (
        sum(1 for line in (diff_info.get("status_porcelain") or "").splitlines() if line.strip())
        if diff_info is not None
        else 0
    )
    head_commit_count = int(diff_info.get("commit_count") or 0) if diff_info is not None else 0
    unmerged_commit_count = resolve_unmerged_commit_count(
        branch_status, merged=merged, head_commit_count=head_commit_count
    )
    clean_base_commit = base_commit.strip()
    has_unmerged_commits = bool(
        (unmerged_commit_count > 0)
        or (branch_status.get("branch_exists") and not merged)
        or (diff_info is not None and not clean_base_commit and branch and not merged)
    )
    has_unmerged = bool(dirty or (has_unmerged_commits and not merged))

    would_auto_commit = False
    if live_terminal is not None:
        would_remove_worktree = False
        would_keep_worktree = worktree_exists
        would_delete_branch = False
        would_keep_branch = bool(branch)
        reason = "live_terminal"
    elif not worktree:
        would_remove_worktree = False
        would_keep_worktree = False
        would_delete_branch = False
        would_keep_branch = bool(branch)
        reason = "no_worktree_path"
    elif diff_info is None:
        would_remove_worktree = True
        would_keep_worktree = False
        would_delete_branch = False if keep_branches else bool(branch and (yes or merged))
        would_keep_branch = bool(branch) and not would_delete_branch
        reason = "missing_on_disk"
    elif has_unmerged and not yes and not keep_branches:
        would_remove_worktree = False
        would_keep_worktree = True
        would_delete_branch = False
        would_keep_branch = bool(branch)
        reason = "unmerged_work"
    elif verify_err is not None:
        would_remove_worktree = False
        would_keep_worktree = True
        would_delete_branch = False
        would_keep_branch = bool(branch)
        reason = "worktree_mismatch"
    elif keep_branches:
        would_remove_worktree = True
        would_keep_worktree = False
        would_auto_commit = dirty
        would_delete_branch = bool(branch and merged and not dirty)
        would_keep_branch = bool(branch) and not would_delete_branch
        reason = "keep_branches" if (would_keep_branch or would_auto_commit) else ("merged" if merged else "clean")
    else:
        would_remove_worktree = True
        would_keep_worktree = False
        would_delete_branch = bool(branch and (merged or yes))
        would_keep_branch = bool(branch) and not would_delete_branch
        reason = "forced" if has_unmerged else ("merged" if merged else "clean")

    preview: dict[str, Any] = {
        "dry_run": True,
        "run_id": run_id,
        "bead_id": bead_id,
        "worktree": worktree,
        "branch": branch,
        "dirty": dirty,
        "dirty_file_count": dirty_file_count,
        "unmerged_commit_count": unmerged_commit_count,
        "merged": merged,
        "worktree_exists": worktree_exists,
        "would_remove_worktree": would_remove_worktree,
        "would_keep_worktree": would_keep_worktree,
        "would_delete_branch": would_delete_branch,
        "would_keep_branch": would_keep_branch,
        "would_auto_commit": would_auto_commit,
        "reason": reason,
    }
    if verify_err is not None and reason == "worktree_mismatch":
        preview["detail"] = verify_err
    return preview


def _format_clean_all(data: dict[str, Any]) -> str:
    counts = data.get("counts") or {}
    skipped = data.get("skipped") or []
    failed = data.get("failed") or []
    is_dry = bool(data.get("dry_run"))
    action_label = "Would clean" if is_dry else "Cleaned"
    action_count = counts.get("would_clean", 0) if is_dry else counts.get("cleaned", 0)
    lines = [
        (
            f"{action_label} {action_count}, skipped {len(skipped)} "
            f"({counts.get('skipped_live', 0)} live, {counts.get('skipped_unmerged', 0)} dirty/unmerged), "
            f"failed {counts.get('failed', 0)}"
        )
    ]
    items_key = "would_clean" if is_dry else "cleaned"
    for item in data.get(items_key) or []:
        tag = "would_clean" if is_dry else "cleaned"
        detail = item.get("reason") or ("branch kept" if (item.get("removal") or {}).get("branch_kept") else "removed")
        unmerged_cnt = int(item.get("unmerged_commit_count") or 0)
        branch_kept = bool(item.get("branch_kept") or (item.get("removal") or {}).get("branch_kept"))
        if unmerged_cnt > 0:
            if branch_kept:
                detail = f"{detail}, branch kept ({_unmerged_commit_note(unmerged_cnt)})"
            else:
                detail = f"{detail} ({_unmerged_commit_note(unmerged_cnt)})"
        elif branch_kept and detail == "missing_on_disk":
            detail = f"{detail}, branch kept"
        lines.append(
            f"  [{tag}] {item.get('run_id', '')} ({item.get('bead_id') or '-'}) "
            f"{item.get('worktree') or '-'} - {detail}"
        )
    for item in skipped:
        reason = item.get("reason", "")
        unmerged_cnt = int(item.get("unmerged_commit_count") or 0)
        extra = ""
        if reason == "unmerged_work":
            parts: list[str] = []
            if item.get("dirty"):
                parts.append("dirty")
            if unmerged_cnt > 0:
                parts.append(_unmerged_commit_note(unmerged_cnt))
            if parts:
                extra = f" ({', '.join(parts)})"
        lines.append(
            f"  [skipped] {item.get('run_id', '')} ({item.get('bead_id') or '-'}) "
            f"{item.get('worktree') or '-'} - {reason}{extra}"
        )
    for item in failed:
        lines.append(
            f"  [failed] {item.get('run_id', '')} ({item.get('bead_id') or '-'}) "
            f"{item.get('worktree') or '-'} - {item.get('error', '')}"
        )
    return "\n".join(lines)


def _format_clean_run(data: dict[str, Any]) -> str:
    run_id = data.get("run_id") or "-"
    bead_id = data.get("bead_id") or "-"
    worktree = data.get("worktree") or "-"
    branch = data.get("branch") or "-"
    dirty_files = int(data.get("dirty_file_count") or 0)
    unmerged_commits = int(data.get("unmerged_commit_count") or 0)
    reason = data.get("reason") or "-"

    wt_action = (
        "remove" if data.get("would_remove_worktree") else ("keep" if data.get("would_keep_worktree") else "none")
    )
    if data.get("worktree") and not data.get("worktree_exists") and data.get("would_remove_worktree"):
        wt_action = "prune (missing on disk)"
    if data.get("would_auto_commit"):
        wt_action = f"{wt_action} (after auto-commit)"

    if not data.get("branch"):
        br_action = "none"
    elif data.get("would_delete_branch"):
        br_action = "delete"
    elif data.get("would_keep_branch"):
        br_action = "keep"
    else:
        br_action = "none"

    lines = [
        f"Dry run for {run_id} ({bead_id}) [{reason}]:",
        f"  worktree: {worktree}",
        f"  branch: {branch}",
        f"  dirty_file_count: {dirty_files}",
        f"  unmerged_commit_count: {unmerged_commits}",
        f"  would_remove_worktree: {bool(data.get('would_remove_worktree'))} ({wt_action})",
        f"  would_keep_worktree: {bool(data.get('would_keep_worktree'))}",
        f"  would_delete_branch: {bool(data.get('would_delete_branch'))} ({br_action})",
        f"  would_keep_branch: {bool(data.get('would_keep_branch'))}",
    ]
    return "\n".join(lines)
