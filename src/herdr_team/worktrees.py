"""Local and remote git worktree management, diff inspection, and harness trust seeding."""

from __future__ import annotations

import json
import os
import posixpath
import sys
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from herdr_team._worktree_merge import (
    detect_cross_worktree_overlaps,
    execute_git_merge,
    inspect_repo_merge_state,
    inspect_run_changed_files,
    validate_merge_branch,
)
from herdr_team._worktree_probe import (
    WorktreeError,
    _is_local,
    _run_checked,
    _run_cmd,
    _run_python_script,
    is_missing_worktree_message,
    probe_worktree_status,
)
from herdr_team._worktree_removal import (
    _auto_commit_worktree,  # noqa: F401
    _inspect_residual_dirty_paths,  # noqa: F401
    _missing_worktree_teardown,  # noqa: F401
    _parse_porcelain_path,  # noqa: F401
    inspect_branch_status,
    is_branch_merged,
    remove_worktree,
    resolve_unmerged_commit_count,
    teardown_worktree_preserve_branch,
    verify_worktree_for_removal,
)
from herdr_team._worktree_trust import (
    _AGY_TRUST_PY_SNIPPET,
    _CODEX_TRUST_PY_SNIPPET,
    _PI_TRUST_PY_SNIPPET,
    _TRUST_PY_SNIPPET,
)
from herdr_team._worktree_trust import (
    dedupe_paths as _dedupe_paths,
)
from herdr_team.herdr import HcRunner


def check_repo_exists(
    repo: str,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> tuple[bool, str]:
    """Verify that the target workspace/repo directory exists on local or remote machine."""
    clean_repo = str(repo).strip() if repo is not None else ""
    if not clean_repo:
        return (False, "Workspace / repo path is empty.")
    if not _is_local(machine) and (clean_repo == "~" or clean_repo.startswith("~/")):
        return (
            False,
            f"Use an absolute path (e.g. /home/...) instead of '~' on remote machine {machine}.",
        )
    if _is_local(machine):
        if Path(clean_repo).expanduser().is_dir():
            return (True, "")
        return (False, f"Directory '{clean_repo}' does not exist on local.")
    try:
        proc = _run_cmd(["test", "-d", clean_repo], machine=machine, runner=runner)
    except WorktreeError as exc:
        return (False, f"Cannot verify directory '{clean_repo}' on {machine}: {exc}")
    rc = int(getattr(proc, "returncode", 1))
    stderr = (getattr(proc, "stderr", "") or "").strip()
    if rc == 0:
        return (True, "")
    if rc == 1 and not stderr:
        return (False, f"Directory '{clean_repo}' does not exist on {machine}.")
    return (False, f"Cannot verify directory '{clean_repo}' on {machine}: {stderr or f'exit {rc}'}")


def _target_host_os(
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> str:
    if _is_local(machine):
        if sys.platform == "darwin":
            return "Darwin"
        if sys.platform.startswith("linux"):
            return "Linux"
        return ""
    try:
        proc = _run_cmd(["uname", "-s"], machine=machine, runner=runner)
    except WorktreeError:
        return ""
    if int(getattr(proc, "returncode", 1)) == 0:
        return (getattr(proc, "stdout", "") or "").strip()
    return ""


def resolve_target_path(
    path: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> str:
    """Resolve `~` and relative paths to an absolute POSIX path on the target host."""
    clean = str(path).strip() if path is not None else ""
    if not clean:
        raise WorktreeError("Path is empty.")
    if _is_local(machine):
        return os.path.abspath(os.path.expanduser(clean))
    if clean.startswith("/"):
        return posixpath.normpath(clean)
    resolved = _run_checked(
        [
            "python3",
            "-c",
            "import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))",
            clean,
        ],
        machine=machine,
        runner=runner,
    ).strip()
    if not resolved or not resolved.startswith("/"):
        raise WorktreeError(f"Failed to resolve absolute path for '{clean}' on {machine}.")
    return posixpath.normpath(resolved)


def ensure_repo_dir(
    repo: str,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> tuple[bool, bool, str]:
    """Ensure the target workspace/repo directory exists, creating it if missing.

    Returns ``(ok, created, error_msg)``.
    """
    clean_repo = str(repo).strip() if repo is not None else ""
    if not clean_repo:
        return (False, False, "Workspace / repo path is empty.")

    if not _is_local(machine) and (clean_repo == "~" or clean_repo.startswith("~/")):
        return (
            False,
            False,
            f"Use an absolute path (e.g. /home/...) instead of '~' on remote machine {machine}.",
        )

    exists, check_err = check_repo_exists(clean_repo, machine=machine, runner=runner)
    if exists:
        return (True, False, "")
    if "does not exist on" not in check_err:
        return (False, False, check_err)

    if clean_repo.startswith(("/Users/", "/home/")):
        target_os = _target_host_os(machine=machine, runner=runner)
        target_label = "local" if _is_local(machine) else str(machine)
        if target_os == "Linux" and clean_repo.startswith("/Users/"):
            return (
                False,
                False,
                f"Path '{clean_repo}' looks like a macOS path, not a Linux path on {target_label}.",
            )
        if target_os == "Darwin" and clean_repo.startswith("/home/"):
            return (
                False,
                False,
                f"Path '{clean_repo}' looks like a Linux path, not a macOS path on {target_label}.",
            )

    if _is_local(machine):
        try:
            Path(clean_repo).expanduser().mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return (False, False, f"Cannot create directory '{clean_repo}' on local: {exc}")
        return (True, True, "")

    try:
        proc = _run_cmd(["mkdir", "-p", clean_repo], machine=machine, runner=runner)
    except WorktreeError as exc:
        return (False, False, f"Cannot create directory '{clean_repo}' on {machine}: {exc}")
    rc = int(getattr(proc, "returncode", 1))
    stderr = (getattr(proc, "stderr", "") or "").strip()
    if rc == 0:
        return (True, True, "")
    return (False, False, f"Cannot create directory '{clean_repo}' on {machine}: {stderr or f'exit {rc}'}")


def repo_has_tracked_files(
    repo: str,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> bool:
    """Return True only when repo is inside a git worktree and HEAD has >=1 tracked file."""
    proc = _run_cmd(
        ["git", "-C", repo, "rev-parse", "--is-inside-work-tree"],
        machine=machine,
        runner=runner,
    )
    if int(getattr(proc, "returncode", 1)) != 0:
        return False
    if (getattr(proc, "stdout", "") or "").strip().lower() != "true":
        return False

    ls_proc = _run_cmd(
        ["git", "-C", repo, "ls-tree", "-r", "--name-only", "HEAD"],
        machine=machine,
        runner=runner,
    )
    if int(getattr(ls_proc, "returncode", 1)) != 0:
        return False
    return bool((getattr(ls_proc, "stdout", "") or "").strip())


def create_worktree(
    repo: str,
    worktree_root: str,
    bead_id: str,
    run_id: str,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
    on_planned: Callable[[dict[str, str]], None] | None = None,
) -> dict[str, str]:
    """Capture base commit/branch and create an isolated git worktree."""
    abs_repo = resolve_target_path(repo, machine=machine, runner=runner)
    abs_wt_root = resolve_target_path(worktree_root, machine=machine, runner=runner)

    base_commit = _run_checked(
        ["git", "rev-parse", "HEAD"],
        machine=machine,
        cwd=abs_repo,
        runner=runner,
    ).strip()
    base_branch = _run_checked(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        machine=machine,
        cwd=abs_repo,
        runner=runner,
    ).strip()

    suffix = f"{bead_id}--{run_id[:6]}"
    if _is_local(machine):
        repo_name = Path(abs_repo).name or "repo"
        parent_dir = str(Path(abs_wt_root) / repo_name)
        worktree = str(Path(parent_dir) / suffix)
    else:
        repo_name = PurePosixPath(abs_repo.rstrip("/")).name or "repo"
        parent_dir = f"{abs_wt_root.rstrip('/')}/{repo_name}"
        worktree = f"{parent_dir}/{suffix}"
    branch = f"bead/{suffix}"

    planned = {
        "worktree": worktree,
        "branch": branch,
        "base_commit": base_commit,
        "base_branch": base_branch,
    }
    if on_planned is not None:
        on_planned(dict(planned))

    if _is_local(machine) and runner is None:
        try:
            Path(parent_dir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorktreeError(str(exc)) from exc
    else:
        _run_checked(["mkdir", "-p", parent_dir], machine=machine, runner=runner)
    _run_checked(
        ["git", "worktree", "add", "-b", branch, worktree, base_commit],
        machine=machine,
        cwd=abs_repo,
        runner=runner,
    )

    return planned


def inspect_worktree_status(
    worktree: str,
    base_commit: str,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Inspect working tree status and commit count relative to base_commit without full diffs."""
    return probe_worktree_status(
        worktree,
        base_commit,
        machine=machine,
        runner=runner,
        run_checked=_run_checked,
    )


def inspect_diff(
    worktree: str,
    base_commit: str,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Inspect working tree status and committed/working diffs relative to base_commit."""
    status = inspect_worktree_status(worktree, base_commit, machine=machine, runner=runner)
    kw: dict[str, Any] = {"machine": machine, "cwd": worktree, "runner": runner}
    unstaged = _run_checked(["git", "diff"], **kw)
    staged = _run_checked(["git", "diff", "--cached"], **kw)

    if base_commit:
        committed_diff_stat = _run_checked(["git", "diff", "--stat", f"{base_commit}...HEAD"], **kw).rstrip("\n")
        committed_diff = _run_checked(["git", "diff", f"{base_commit}...HEAD"], **kw)
    else:
        committed_diff_stat = ""
        committed_diff = ""

    working_parts = [part for part in (staged.strip("\n"), unstaged.strip("\n")) if part]
    working_diff = "\n".join(working_parts)

    return {
        "dirty": status["dirty"],
        "has_unmerged_commits": status["has_unmerged_commits"],
        "commit_count": status["commit_count"],
        "status_porcelain": status["status_porcelain"],
        "committed_diff_stat": committed_diff_stat,
        "committed_diff": committed_diff,
        "working_diff": working_diff,
    }


def _run_trust_snippet(
    snippet: str,
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    unique_paths = _dedupe_paths(paths)
    if not unique_paths:
        return
    proc = _run_python_script(
        snippet,
        machine=machine,
        input_text=json.dumps(unique_paths),
        runner=runner,
    )
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        stdout = getattr(proc, "stdout", "") or ""
        stderr = getattr(proc, "stderr", "") or ""
        msg = stderr.strip() or stdout.strip() or f"trust snippet failed ({rc})"
        raise WorktreeError(msg)


def ensure_claude_trust(
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    """Ensure ~/.claude.json marks each path as trusted atomically on local or remote machine."""
    _run_trust_snippet(_TRUST_PY_SNIPPET, paths, machine=machine, runner=runner)


def ensure_codex_trust(
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    """Ensure ~/.codex/config.toml marks each path as trusted atomically on local or remote machine."""
    _run_trust_snippet(_CODEX_TRUST_PY_SNIPPET, paths, machine=machine, runner=runner)


def ensure_agy_trust(
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    """Ensure ~/.gemini/antigravity-cli/settings.json and trustedFolders.json trust each path."""
    _run_trust_snippet(_AGY_TRUST_PY_SNIPPET, paths, machine=machine, runner=runner)


def ensure_pi_trust(
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    """Ensure ~/.pi/agent/trust.json marks each path as trusted atomically on local or remote machine."""
    _run_trust_snippet(_PI_TRUST_PY_SNIPPET, paths, machine=machine, runner=runner)


def ensure_harness_trust(
    harness: str,
    paths: Iterable[str],
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> None:
    """Ensure harness-specific workspace trust config marks each path as trusted."""
    clean = (harness or "").strip().lower()
    if clean == "claude":
        ensure_claude_trust(paths, machine=machine, runner=runner)
    elif clean == "codex":
        ensure_codex_trust(paths, machine=machine, runner=runner)
    elif clean == "agy":
        ensure_agy_trust(paths, machine=machine, runner=runner)
    elif clean == "pi":
        ensure_pi_trust(paths, machine=machine, runner=runner)


__all__ = [
    "WorktreeError",
    "check_repo_exists",
    "create_worktree",
    "detect_cross_worktree_overlaps",
    "ensure_agy_trust",
    "ensure_claude_trust",
    "ensure_codex_trust",
    "ensure_harness_trust",
    "ensure_pi_trust",
    "ensure_repo_dir",
    "execute_git_merge",
    "inspect_branch_status",
    "inspect_diff",
    "inspect_repo_merge_state",
    "inspect_run_changed_files",
    "inspect_worktree_status",
    "is_branch_merged",
    "is_missing_worktree_message",
    "remove_worktree",
    "repo_has_tracked_files",
    "resolve_target_path",
    "resolve_unmerged_commit_count",
    "teardown_worktree_preserve_branch",
    "validate_merge_branch",
    "verify_worktree_for_removal",
]
