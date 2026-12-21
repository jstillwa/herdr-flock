"""Lightweight git worktree status, porcelain parsing, and deregistration probes."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from herdr_team.herdr import (
    _HC_SCRIPT_BOOTSTRAP,
    _HC_SCRIPT_MARKER,
    HcRunner,
    HerdrError,
    default_hc_runner,
    format_timeout_error,
    hc_exec,
    hc_exec_python_script,
)
from herdr_team.identity import is_canonical_machine


class WorktreeError(RuntimeError):
    """Error raised when a git or remote host command fails."""

    def __init__(self, message: str, *, kind: str = "worktree_error") -> None:
        super().__init__(message)
        self.kind = kind


_DISALLOWED_BRANCH_REFS = frozenset({"HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD"})
_INVALID_BRANCH_CHARS = ("~", "^", ":", "?", "*", "[", "\\")

GIT_STATUS_PORCELAIN_ALL: tuple[str, ...] = (
    "git",
    "status",
    "--porcelain",
    "--untracked-files=all",
    "--ignore-submodules=none",
)

_MISSING_DIRECTORY_NEEDLES: tuple[str, ...] = (
    "no such file or directory",
    "does not exist",
    "the directory name is invalid",
    "winerror 267",
    "cannot find the path specified",
)


def qualify_local_branch_ref(branch: str | None) -> str:
    """Return canonical ``refs/heads/<name>`` for a validated local branch name."""
    clean = (branch or "").strip()
    clean = clean.removeprefix("refs/heads/")
    if (
        not clean
        or clean in _DISALLOWED_BRANCH_REFS
        or clean.startswith(("-", "/", "refs/"))
        or clean.endswith(("/", ".", ".lock"))
        or ".." in clean
        or "//" in clean
        or "@{" in clean
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in clean)
        or any(ch in clean for ch in _INVALID_BRANCH_CHARS)
    ):
        raise WorktreeError(f"Refusing invalid branch name: '{clean or ''}'")
    return f"refs/heads/{clean}"


def run_git_status_porcelain(
    *,
    machine: str | None = None,
    cwd: str | None = None,
    runner: HcRunner | None = None,
    include_untracked: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run config-immune ``git status --porcelain`` returning the CompletedProcess."""
    argv = (
        list(GIT_STATUS_PORCELAIN_ALL)
        if include_untracked
        else ["git", "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"]
    )
    return _run_cmd(argv, machine=machine, cwd=cwd, runner=runner)


def is_missing_directory_message(msg: str) -> bool:
    """Return True when an OS or subprocess error indicates a missing directory path."""
    lowered = msg.lower()
    return any(needle in lowered for needle in _MISSING_DIRECTORY_NEEDLES)


def is_missing_worktree_message(msg: str) -> bool:
    """Return True when an error message indicates a missing worktree/git directory."""
    lowered = msg.lower()
    return is_missing_directory_message(lowered) or any(
        needle in lowered
        for needle in (
            "is not a working tree",
            "not a git repository",
            "not a directory",
            "missing path",
        )
    )


def _is_local(machine: str | None) -> bool:
    if machine and is_canonical_machine(machine):
        raise WorktreeError(f"Canonical machine '{machine}' must be translated to local or observer alias")
    return machine is None or machine == "" or machine == "local"


def _run_cmd(
    argv: list[str],
    *,
    machine: str | None = None,
    cwd: str | None = None,
    input_text: str | None = None,
    runner: HcRunner | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        if _is_local(machine):
            run_fn = runner or default_hc_runner
            return run_fn(argv, input_text=input_text, cwd=cwd)
        return hc_exec(argv, on=machine, cwd=cwd, input_text=input_text, runner=runner)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise WorktreeError(str(exc)) from exc
    except HerdrError as exc:
        raise WorktreeError(str(exc), kind=exc.kind) from exc
    except subprocess.TimeoutExpired as exc:
        raise WorktreeError(format_timeout_error(exc, cmd=argv), kind="timeout") from exc


def _run_checked(
    argv: list[str],
    *,
    machine: str | None = None,
    cwd: str | None = None,
    input_text: str | None = None,
    runner: HcRunner | None = None,
) -> str:
    proc = _run_cmd(argv, machine=machine, cwd=cwd, input_text=input_text, runner=runner)
    rc = int(getattr(proc, "returncode", 1))
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if rc != 0:
        msg = stderr.strip() or stdout.strip() or f"{' '.join(argv)} failed ({rc})"
        raise WorktreeError(msg)
    return stdout


def _run_python_script(
    script: str,
    args: list[str] | None = None,
    *,
    machine: str | None = None,
    input_text: str | None = None,
    runner: HcRunner | None = None,
) -> subprocess.CompletedProcess[str]:
    eff_args = list(args or ())
    try:
        if _is_local(machine):
            argv = [sys.executable, "-c", _HC_SCRIPT_BOOTSTRAP, *eff_args]
            run_fn = runner or default_hc_runner
            return run_fn(argv, input_text=script + _HC_SCRIPT_MARKER + (input_text or ""), cwd=None)
        return hc_exec_python_script(
            script,
            eff_args,
            on=machine,
            input_text=input_text,
            runner=runner,
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise WorktreeError(str(exc)) from exc
    except HerdrError as exc:
        raise WorktreeError(str(exc), kind=exc.kind) from exc
    except subprocess.TimeoutExpired as exc:
        raise WorktreeError(format_timeout_error(exc, cmd=["python3"]), kind="timeout") from exc


def parse_worktree_list_porcelain(output: str) -> list[dict[str, Any]]:
    """Parse `git worktree list --porcelain` output into stanza dicts."""
    stanzas: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            if cur:
                stanzas.append(cur)
                cur = {}
            continue
        if line.startswith("worktree "):
            if cur:
                stanzas.append(cur)
            cur = {"path": line[len("worktree ") :].strip()}
        elif line.startswith("HEAD "):
            cur["head"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch ") :].strip()
        elif line == "detached":
            cur["detached"] = True
        elif line == "bare":
            cur["bare"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    if cur:
        stanzas.append(cur)
    return stanzas


def normalize_worktree_path(path: str) -> str:
    """Normalize a POSIX-style worktree path for comparison."""
    clean = (path or "").strip()
    if not clean:
        return ""
    norm = PurePosixPath(clean).as_posix().rstrip("/")
    return norm or "/"


def worktree_paths_match(a: str, b: str, *, machine: str | None = None) -> bool:
    """Return True if two worktree paths refer to the same directory."""
    norm_a = normalize_worktree_path(a)
    norm_b = normalize_worktree_path(b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if _is_local(machine):
        try:
            return os.path.realpath(norm_a) == os.path.realpath(norm_b)
        except OSError:
            return False
    return False


def confirm_worktree_deregistered(
    repo: str,
    worktree: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]],
    error_cls: type[Exception],
) -> str | None:
    """Verify exact worktree path is absent from `git worktree list --porcelain`.

    Returns ``None`` when confirmed deregistered, or an error string otherwise.
    """
    clean_wt = (worktree or "").strip()
    clean_repo = (repo or "").strip()
    if not clean_wt:
        return None
    if not clean_repo:
        if _is_local(machine) and runner is None and Path(clean_wt).exists():
            return f"worktree directory '{clean_wt}' still exists"
        return None
    try:
        list_proc = run_cmd(
            ["git", "worktree", "list", "--porcelain"],
            machine=machine,
            cwd=clean_repo,
            runner=runner,
        )
    except error_cls as exc:
        return f"worktree_list: {exc}"
    rc = int(getattr(list_proc, "returncode", 1))
    if rc != 0:
        err_msg = (
            getattr(list_proc, "stderr", "")
            or getattr(list_proc, "stdout", "")
            or f"git worktree list --porcelain failed ({rc})"
        ).strip()
        return f"worktree_list: {err_msg}"
    stanzas = parse_worktree_list_porcelain(getattr(list_proc, "stdout", "") or "")
    for stanza in stanzas:
        if stanza.get("bare"):
            continue
        stanza_path = str(stanza.get("path") or "")
        if worktree_paths_match(stanza_path, clean_wt, machine=machine):
            return f"worktree '{clean_wt}' is still registered in '{clean_repo}'"
    return None


def probe_worktree_status(
    worktree: str,
    base_commit: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
    run_checked: Callable[..., str],
) -> dict[str, Any]:
    """Inspect working tree dirtiness and commit count without rendering full diffs."""
    kw: dict[str, Any] = {"machine": machine, "cwd": worktree, "runner": runner}
    status_porcelain = run_checked(list(GIT_STATUS_PORCELAIN_ALL), **kw).rstrip("\n")
    dirty_file_count = sum(1 for line in status_porcelain.splitlines() if line.strip())
    if base_commit:
        count_raw = run_checked(["git", "rev-list", "--count", f"{base_commit}..HEAD"], **kw).strip()
        commit_count = int(count_raw) if count_raw else 0
    else:
        commit_count = 0
    return {
        "dirty": bool(status_porcelain.strip()),
        "dirty_file_count": dirty_file_count,
        "has_unmerged_commits": commit_count > 0,
        "commit_count": commit_count,
        "status_porcelain": status_porcelain,
    }
