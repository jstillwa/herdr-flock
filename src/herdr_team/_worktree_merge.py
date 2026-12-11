"""Shared git merge safety guards, conflict probes, and cross-worktree overlap detection."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from herdr_team._worktree_probe import (
    WorktreeError,
    _run_cmd,
    normalize_worktree_path,
)
from herdr_team._worktree_removal import (
    _DISALLOWED_BRANCH_REFS,
    _parse_porcelain_path,
    inspect_branch_status,
)
from herdr_team.herdr import HcRunner
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)

_INVALID_BRANCH_CHARS = ("~", "^", ":", "?", "*", "[", "\\")
_CONFLICT_IN_RE = re.compile(r"^CONFLICT\s*\([^)]*\):.*?\bin\s+(.+)$")


def validate_merge_branch(branch: str | None) -> str:
    """Validate a git branch name for safe use in merge commands."""
    clean = (branch or "").strip()
    if (
        not clean
        or clean in _DISALLOWED_BRANCH_REFS
        or clean.startswith(("-", "/"))
        or clean.endswith(("/", ".", ".lock"))
        or ".." in clean
        or "//" in clean
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in clean)
        or any(ch in clean for ch in _INVALID_BRANCH_CHARS)
    ):
        raise WorktreeError(f"Refusing invalid branch name: '{clean or ''}'")
    return clean


def _parse_merge_tree_conflicts(output: str) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()

    def _add(path: str) -> None:
        clean = path.strip()
        if clean and clean not in seen:
            seen.add(clean)
            files.append(clean)

    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "\t" in raw_line:
            meta, path = raw_line.split("\t", 1)
            parts = meta.strip().split()
            if len(parts) >= 3 and parts[2] in ("1", "2", "3"):
                _add(path)
                continue
        m = _CONFLICT_IN_RE.match(line)
        if m:
            _add(m.group(1))
    return files


def inspect_repo_merge_state(
    repo: str,
    branch: str,
    *,
    base_commit: str = "",
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Inspect repo HEAD, dirty status, branch existence, merge state, and dry-run conflicts."""
    clean_repo = (repo or "").strip()
    if not clean_repo:
        raise WorktreeError("Repository path is empty.")
    clean_branch = validate_merge_branch(branch)
    kw: dict[str, Any] = {"machine": machine, "cwd": clean_repo, "runner": runner}

    head_proc = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], **kw)
    if int(getattr(head_proc, "returncode", 1)) != 0:
        err = (getattr(head_proc, "stderr", "") or getattr(head_proc, "stdout", "") or "git rev-parse failed").strip()
        raise WorktreeError(err)
    into_branch = (getattr(head_proc, "stdout", "") or "").strip() or "HEAD"
    detached_head = into_branch == "HEAD"

    status_proc = _run_cmd(["git", "status", "--porcelain", "--ignore-submodules=none"], **kw)
    if int(getattr(status_proc, "returncode", 1)) != 0:
        err = (getattr(status_proc, "stderr", "") or getattr(status_proc, "stdout", "") or "git status failed").strip()
        raise WorktreeError(err)
    dirty_repo_files = [
        p for line in (getattr(status_proc, "stdout", "") or "").splitlines() if (p := _parse_porcelain_path(line))
    ]
    dirty_repo = bool(dirty_repo_files)

    branch_status = inspect_branch_status(
        clean_repo,
        clean_branch,
        into_branch if not detached_head else "HEAD",
        base_commit,
        machine=machine,
        runner=runner,
    )
    branch_exists = bool(branch_status.get("branch_exists"))
    already_merged = bool(branch_status.get("merged"))
    commit_count = int(branch_status.get("unmerged_commit_count") or 0)
    if not branch_exists:
        return {
            "into_branch": into_branch,
            "detached_head": detached_head,
            "dirty_repo": dirty_repo,
            "dirty_repo_files": dirty_repo_files,
            "branch_exists": False,
            "already_merged": False,
            "commit_count": 0,
            "has_conflicts": False,
            "conflict_files": [],
            "conflict_check_supported": True,
            "committed_files": [],
        }

    ref_name = f"refs/heads/{clean_branch}"
    clean_base = (base_commit or "").strip()
    diff_range = (
        f"{clean_base}...{ref_name}" if (clean_base and not clean_base.startswith("-")) else f"HEAD...{ref_name}"
    )
    diff_proc = _run_cmd(["git", "diff", "--name-only", diff_range], **kw)
    if int(getattr(diff_proc, "returncode", 1)) != 0 and diff_range != f"HEAD...{ref_name}":
        diff_proc = _run_cmd(["git", "diff", "--name-only", f"HEAD...{ref_name}"], **kw)
    committed_files = (
        sorted({line.strip() for line in (getattr(diff_proc, "stdout", "") or "").splitlines() if line.strip()})
        if int(getattr(diff_proc, "returncode", 1)) == 0
        else []
    )

    has_conflicts = False
    conflict_files: list[str] = []
    conflict_check_supported = True
    if not already_merged and not detached_head:
        mt_proc = _run_cmd(["git", "merge-tree", "--write-tree", "HEAD", ref_name], **kw)
        mt_rc = int(getattr(mt_proc, "returncode", 1))
        if mt_rc == 0:
            has_conflicts = False
        elif mt_rc == 1:
            has_conflicts = True
            conflict_files = _parse_merge_tree_conflicts(getattr(mt_proc, "stdout", "") or "")
        else:
            conflict_check_supported = False

    return {
        "into_branch": into_branch,
        "detached_head": detached_head,
        "dirty_repo": dirty_repo,
        "dirty_repo_files": dirty_repo_files,
        "branch_exists": True,
        "already_merged": already_merged,
        "commit_count": commit_count,
        "has_conflicts": has_conflicts,
        "conflict_files": conflict_files,
        "conflict_check_supported": conflict_check_supported,
        "committed_files": committed_files,
    }


def inspect_run_changed_files(
    run: dict[str, Any],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Best-effort collection of committed and dirty file paths for a run."""
    committed: set[str] = set()
    dirty: set[str] = set()
    wt = str(run.get("worktree") or "").strip()
    repo = str(run.get("repo") or "").strip()
    branch = str(run.get("branch") or "").strip()
    base_commit = str(run.get("base_commit") or "").strip()

    try:
        if wt and run.get("worktree_kept", True):
            kw: dict[str, Any] = {"machine": machine, "cwd": wt, "runner": runner}
            st_proc = _run_cmd(["git", "status", "--porcelain", "--ignore-submodules=none"], **kw)
            if int(getattr(st_proc, "returncode", 1)) == 0:
                for line in (getattr(st_proc, "stdout", "") or "").splitlines():
                    p = _parse_porcelain_path(line)
                    if p:
                        dirty.add(p)
            if base_commit and not base_commit.startswith("-"):
                df_proc = _run_cmd(["git", "diff", "--name-only", f"{base_commit}...HEAD"], **kw)
                if int(getattr(df_proc, "returncode", 1)) == 0:
                    for line in (getattr(df_proc, "stdout", "") or "").splitlines():
                        if line.strip():
                            committed.add(line.strip())
        elif repo and branch:
            clean_branch = validate_merge_branch(branch)
            ref_name = f"refs/heads/{clean_branch}"
            diff_range = (
                f"{base_commit}...{ref_name}"
                if (base_commit and not base_commit.startswith("-"))
                else f"HEAD...{ref_name}"
            )
            df_proc = _run_cmd(["git", "diff", "--name-only", diff_range], machine=machine, cwd=repo, runner=runner)
            if int(getattr(df_proc, "returncode", 1)) == 0:
                for line in (getattr(df_proc, "stdout", "") or "").splitlines():
                    if line.strip():
                        committed.add(line.strip())
    except WorktreeError as exc:
        return {"committed": [], "dirty": [], "all": [], "error": str(exc)}

    all_files = sorted(committed | dirty)
    return {
        "committed": sorted(committed),
        "dirty": sorted(dirty),
        "all": all_files,
    }


def _same_run_repo(a: dict[str, Any], b: dict[str, Any]) -> bool:
    repo_a = normalize_worktree_path(str(a.get("repo") or ""))
    repo_b = normalize_worktree_path(str(b.get("repo") or ""))
    if not repo_a or not repo_b or repo_a != repo_b:
        return False
    mach_a = str(a.get("machine") or "").strip()
    mach_b = str(b.get("machine") or "").strip()
    return not (mach_a and mach_b and mach_a != mach_b)


def _format_integration_suggestion(overlaps: list[dict[str, Any]]) -> str:
    if not overlaps:
        return ""
    by_sib: dict[str, dict[str, Any]] = {}
    for ov in overlaps:
        rid = str(ov.get("run_id") or "")
        if rid and rid not in by_sib:
            by_sib[rid] = ov
    active_sibs = [s for s in by_sib.values() if s.get("status") in ("starting", "running")]
    waiting_sibs = [s for s in by_sib.values() if s.get("status") not in ("starting", "running")]
    distinct_files = len({ov["file"] for ov in overlaps if ov.get("file")})

    def _label(s: dict[str, Any]) -> str:
        name = s.get("bead_id") or s.get("run_id") or "run"
        agent = s.get("agent") or ""
        return f"{name} ({agent})" if agent else str(name)

    if waiting_sibs and not active_sibs:
        labels = ", ".join(_label(s) for s in waiting_sibs[:3])
        return (
            f"Overlap on {distinct_files} file(s) with {labels}; "
            "merge one branch first and rebase the other before merging."
        )
    if active_sibs:
        labels = ", ".join(_label(s) for s in active_sibs[:3])
        return (
            f"Overlap on {distinct_files} file(s) with active worker(s) {labels}; "
            "coordinate or rebase active worktrees after merging."
        )
    return ""


def detect_cross_worktree_overlaps(
    target_run: dict[str, Any],
    target_files: set[str],
    candidate_runs: Sequence[dict[str, Any]],
    *,
    closed_bead_ids: set[str] | None = None,
    identity_ctx: IdentityContext | None = None,
    runner: HcRunner | None = None,
    max_siblings: int = 20,
) -> tuple[list[dict[str, Any]], str]:
    """Detect file overlaps between target_run and other active/kept runs in the same repo."""
    if not target_files or not str(target_run.get("repo") or "").strip():
        return [], ""

    target_id = str(target_run.get("id") or "")
    target_bead = str(target_run.get("bead_id") or "").strip()
    closed_set = closed_bead_ids or set()

    siblings: list[dict[str, Any]] = []
    seen_beads: set[str] = set()
    for sib in candidate_runs:
        if not isinstance(sib, dict):
            continue
        sib_id = str(sib.get("id") or "")
        if not sib_id or sib_id == target_id:
            continue
        if sib.get("identity_state") == "unresolved":
            continue
        sib_bead = str(sib.get("bead_id") or "").strip()
        if target_bead and sib_bead and sib_bead == target_bead:
            continue
        if sib_bead and sib_bead in closed_set:
            continue
        is_active = sib.get("status") in ("starting", "running")
        if not is_active and not sib.get("worktree_kept"):
            continue
        if not _same_run_repo(target_run, sib):
            continue
        if sib_bead:
            if sib_bead in seen_beads:
                continue
            seen_beads.add(sib_bead)
        siblings.append(sib)
        if len(siblings) >= max_siblings:
            break

    overlaps: list[dict[str, Any]] = []
    for sib in siblings:
        sib_mach = str(sib.get("machine") or "").strip()
        sib_on: str | None = None
        if sib_mach:
            if is_canonical_machine(sib_mach):
                if identity_ctx is None:
                    continue
                try:
                    _, sib_on = resolve_observer_machine_route(sib_mach, identity_ctx)
                except (IdentityError, WorktreeError, ValueError):
                    continue
            elif sib_mach != "local":
                sib_on = sib_mach

        sib_files = inspect_run_changed_files(sib, machine=sib_on, runner=runner)
        sib_all = set(sib_files.get("all") or ())
        shared_files = sorted(target_files & sib_all)
        if not shared_files:
            continue
        sib_dirty = set(sib_files.get("dirty") or ())
        sib_committed = set(sib_files.get("committed") or ())
        for fname in shared_files:
            overlaps.append(
                {
                    "file": fname,
                    "run_id": str(sib.get("id") or ""),
                    "bead_id": str(sib.get("bead_id") or ""),
                    "agent": str(sib.get("agent") or ""),
                    "status": str(sib.get("status") or ""),
                    "branch": str(sib.get("branch") or ""),
                    "dirty": fname in sib_dirty,
                    "committed": fname in sib_committed,
                }
            )

    return overlaps, _format_integration_suggestion(overlaps)


def execute_git_merge(
    repo: str,
    branch: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Execute `git merge --no-ff -- <branch>` in repo, aborting cleanly on conflict."""
    clean_repo = (repo or "").strip()
    if not clean_repo:
        raise WorktreeError("Repository path is empty.")
    clean_branch = validate_merge_branch(branch)
    kw: dict[str, Any] = {"machine": machine, "cwd": clean_repo, "runner": runner}

    proc = _run_cmd(["git", "merge", "--no-ff", "--", clean_branch], **kw)
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        err_msg = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"git merge failed ({rc})").strip()
        u_proc = _run_cmd(["git", "diff", "--name-only", "--diff-filter=U"], **kw)
        conflict_files = (
            sorted({line.strip() for line in (getattr(u_proc, "stdout", "") or "").splitlines() if line.strip()})
            if int(getattr(u_proc, "returncode", 1)) == 0
            else []
        )
        aborted = False
        mh_proc = _run_cmd(["git", "rev-parse", "--verify", "-q", "MERGE_HEAD"], **kw)
        if int(getattr(mh_proc, "returncode", 1)) == 0:
            ab_proc = _run_cmd(["git", "merge", "--abort"], **kw)
            aborted = int(getattr(ab_proc, "returncode", 1)) == 0
        return {
            "ok": False,
            "error": err_msg,
            "conflict_files": conflict_files,
            "aborted": aborted,
        }

    rev_proc = _run_cmd(["git", "rev-parse", "HEAD"], **kw)
    merge_commit = (
        (getattr(rev_proc, "stdout", "") or "").strip() if int(getattr(rev_proc, "returncode", 1)) == 0 else ""
    )
    return {
        "ok": True,
        "merge_commit": merge_commit,
    }
