"""Git branch inspection, worktree removal verification, and teardown helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from herdr_team._worktree_probe import (
    _DISALLOWED_BRANCH_REFS,
    GIT_STATUS_PORCELAIN_ALL,
    WorktreeError,
    _is_local,
    _run_checked,
    _run_cmd,
    confirm_worktree_deregistered,
    is_missing_directory_message,
    is_missing_worktree_message,
    probe_worktree_status,
    qualify_local_branch_ref,
)
from herdr_team._worktree_probe import (
    parse_worktree_list_porcelain as _parse_worktree_list_porcelain,
)
from herdr_team.herdr import HcRunner


def inspect_branch_status(
    repo: str,
    branch: str | None,
    base_branch: str = "",
    base_commit: str = "",
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Inspect whether branch exists locally, is merged into base_branch, and its unmerged commits."""
    clean_branch = (branch or "").strip()
    clean_repo = (repo or "").strip()
    clean_base_branch = (base_branch or "").strip()
    clean_base_commit = (base_commit or "").strip()
    if not clean_branch or not clean_repo:
        return {"branch_exists": False, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}
    try:
        ref_name = qualify_local_branch_ref(clean_branch)
    except WorktreeError:
        return {"branch_exists": False, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}

    if not clean_base_branch or clean_base_branch == "HEAD":
        target_ref = "HEAD"
    else:
        try:
            target_ref = qualify_local_branch_ref(clean_base_branch)
        except WorktreeError:
            return {"branch_exists": False, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}

    try:
        ref_proc = _run_cmd(
            ["git", "show-ref", "--verify", "--quiet", ref_name],
            machine=machine,
            cwd=clean_repo,
            runner=runner,
        )
        if int(getattr(ref_proc, "returncode", 1)) != 0:
            return {"branch_exists": False, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}

        target_verified = target_ref == "HEAD"
        if target_ref and target_ref != "HEAD":
            target_proc = _run_cmd(
                ["git", "show-ref", "--verify", "--quiet", target_ref],
                machine=machine,
                cwd=clean_repo,
                runner=runner,
            )
            target_verified = int(getattr(target_proc, "returncode", 1)) == 0

        if target_verified:
            anc_proc = _run_cmd(
                ["git", "merge-base", "--is-ancestor", ref_name, target_ref],
                machine=machine,
                cwd=clean_repo,
                runner=runner,
            )
            if int(getattr(anc_proc, "returncode", 1)) == 0:
                return {"branch_exists": True, "merged": True, "unmerged_commit_count": 0, "unmerged_count_known": True}

            count_proc = _run_cmd(
                ["git", "rev-list", "--count", f"{target_ref}..{ref_name}"],
                machine=machine,
                cwd=clean_repo,
                runner=runner,
            )
            if int(getattr(count_proc, "returncode", 1)) == 0:
                raw_cnt = (getattr(count_proc, "stdout", "") or "").strip()
                return {
                    "branch_exists": True,
                    "merged": False,
                    "unmerged_commit_count": int(raw_cnt) if raw_cnt.isdigit() else 0,
                    "unmerged_count_known": raw_cnt.isdigit(),
                }

        if clean_base_commit and not clean_base_commit.startswith("-"):
            fb_proc = _run_cmd(
                ["git", "rev-list", "--count", f"{clean_base_commit}..{ref_name}"],
                machine=machine,
                cwd=clean_repo,
                runner=runner,
            )
            if int(getattr(fb_proc, "returncode", 1)) == 0:
                raw_cnt = (getattr(fb_proc, "stdout", "") or "").strip()
                return {
                    "branch_exists": True,
                    "merged": False,
                    "unmerged_commit_count": int(raw_cnt) if raw_cnt.isdigit() else 0,
                    "unmerged_count_known": raw_cnt.isdigit(),
                }
    except WorktreeError:
        return {"branch_exists": False, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}

    return {"branch_exists": True, "merged": False, "unmerged_commit_count": 0, "unmerged_count_known": False}


def resolve_unmerged_commit_count(
    branch_status: dict[str, Any],
    *,
    merged: bool,
    head_commit_count: int = 0,
) -> int:
    """Resolve unmerged commit count preferring recorded branch count over worktree HEAD."""
    if merged:
        return 0
    if branch_status.get("unmerged_count_known"):
        return int(branch_status.get("unmerged_commit_count") or 0)
    return max(int(branch_status.get("unmerged_commit_count") or 0), head_commit_count)


def verify_worktree_for_removal(
    repo: str,
    worktree: str,
    expected_branch: str | None,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> tuple[bool, str | None]:
    """Verify path is a registered worktree of repo checked out to expected_branch.

    Returns ``(missing_on_disk, error_message)``.
    """
    clean_repo = (repo or "").strip()
    clean_wt = (worktree or "").strip()
    clean_branch = (expected_branch or "").strip()
    if not clean_repo:
        return (False, "refusing forced worktree removal: repository path is empty")
    if not clean_wt:
        return (False, "refusing forced worktree removal: worktree path is empty")
    if not clean_branch or clean_branch in _DISALLOWED_BRANCH_REFS or clean_branch.startswith("-"):
        return (
            False,
            f"refusing forced worktree removal: recorded branch '{clean_branch}' is empty or invalid",
        )

    try:
        wt_top_proc = _run_cmd(
            ["git", "rev-parse", "--show-toplevel"],
            machine=machine,
            cwd=clean_wt,
            runner=runner,
        )
    except WorktreeError as exc:
        msg = str(exc)
        if is_missing_directory_message(msg):
            return (True, None)
        return (False, f"refusing forced worktree removal: cannot inspect '{clean_wt}': {msg}")

    if int(getattr(wt_top_proc, "returncode", 1)) != 0:
        err_msg = (getattr(wt_top_proc, "stderr", "") or getattr(wt_top_proc, "stdout", "") or "").strip()
        lowered = err_msg.lower()
        if (
            "no such file or directory" in lowered
            or is_missing_directory_message(lowered)
            or (_is_local(machine) and runner is None and not Path(clean_wt).exists())
        ):
            return (True, None)
        return (
            False,
            f"refusing forced worktree removal: '{clean_wt}' is not a valid git worktree ({err_msg})",
        )

    wt_toplevel = (getattr(wt_top_proc, "stdout", "") or "").strip()
    wt_pfx_proc = _run_cmd(
        ["git", "rev-parse", "--show-prefix"],
        machine=machine,
        cwd=clean_wt,
        runner=runner,
    )
    if int(getattr(wt_pfx_proc, "returncode", 1)) != 0:
        err_msg = (getattr(wt_pfx_proc, "stderr", "") or getattr(wt_pfx_proc, "stdout", "") or "").strip()
        return (
            False,
            f"refusing forced worktree removal: cannot verify path prefix for '{clean_wt}': {err_msg}",
        )
    if (getattr(wt_pfx_proc, "stdout", "") or "").strip():
        return (
            False,
            f"refusing forced worktree removal: '{clean_wt}' is a subdirectory, not a worktree root",
        )

    wt_list_proc = _run_cmd(
        ["git", "worktree", "list", "--porcelain"],
        machine=machine,
        cwd=clean_repo,
        runner=runner,
    )
    if int(getattr(wt_list_proc, "returncode", 1)) != 0:
        err_msg = (getattr(wt_list_proc, "stderr", "") or getattr(wt_list_proc, "stdout", "") or "").strip()
        return (
            False,
            f"refusing forced worktree removal: cannot list worktrees for '{clean_repo}': {err_msg}",
        )

    stanzas = _parse_worktree_list_porcelain(getattr(wt_list_proc, "stdout", "") or "")
    repo_top_proc = _run_cmd(
        ["git", "rev-parse", "--show-toplevel"],
        machine=machine,
        cwd=clean_repo,
        runner=runner,
    )
    main_toplevel = (
        (getattr(repo_top_proc, "stdout", "") or "").strip()
        if int(getattr(repo_top_proc, "returncode", 1)) == 0
        else ""
    )

    if not wt_toplevel:
        return (
            False,
            f"refusing forced worktree removal: '{clean_wt}' is not a registered worktree of '{clean_repo}'",
        )
    if main_toplevel and wt_toplevel == main_toplevel:
        return (
            False,
            f"refusing forced worktree removal: '{clean_wt}' resolves to the main repository '{clean_repo}'",
        )

    matched_stanza: dict[str, Any] | None = None
    for stanza in stanzas:
        if stanza.get("bare"):
            continue
        if stanza.get("path") == wt_toplevel:
            matched_stanza = stanza
            break
    if matched_stanza is None:
        return (
            False,
            f"refusing forced worktree removal: '{clean_wt}' is not a registered worktree of '{clean_repo}'",
        )

    head_proc = _run_cmd(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        machine=machine,
        cwd=clean_wt,
        runner=runner,
    )
    if int(getattr(head_proc, "returncode", 1)) != 0:
        err_msg = (getattr(head_proc, "stderr", "") or getattr(head_proc, "stdout", "") or "").strip()
        return (
            False,
            f"refusing forced worktree removal: cannot check HEAD branch of '{clean_wt}': {err_msg}",
        )
    head_branch = (getattr(head_proc, "stdout", "") or "").strip()
    if head_branch == "HEAD" or matched_stanza.get("detached"):
        return (
            False,
            f"refusing forced worktree removal: worktree '{clean_wt}' is in detached HEAD state, expected '{clean_branch}'",
        )
    if head_branch != clean_branch:
        return (
            False,
            f"refusing forced worktree removal: worktree '{clean_wt}' is on branch '{head_branch}', expected '{clean_branch}'",
        )
    stanza_branch = str(matched_stanza.get("branch") or "")
    if stanza_branch and stanza_branch != f"refs/heads/{clean_branch}":
        return (
            False,
            f"refusing forced worktree removal: worktree '{clean_wt}' registration points to '{stanza_branch}', expected 'refs/heads/{clean_branch}'",
        )
    return (False, None)


def remove_worktree(
    repo: str,
    worktree: str,
    branch: str | None = None,
    machine: str | None = None,
    force: bool = True,
    *,
    expected_branch: str | None = None,
    missing_on_disk: bool = False,
    allow_unmerged_branch: bool = False,
    base_branch: str = "",
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Best-effort clean removal of a git worktree and (when verified merged or allowed) its branch."""
    errors: list[str] = []
    worktree_removed = False
    branch_deleted = False
    clean_branch = (branch or "").strip() or None
    eff_expected = (expected_branch if expected_branch is not None else clean_branch) or ""

    if worktree and force and not missing_on_disk:
        detected_missing, verify_err = verify_worktree_for_removal(
            repo,
            worktree,
            eff_expected,
            machine=machine,
            runner=runner,
        )
        if verify_err is not None:
            return {
                "worktree_removed": False,
                "branch_deleted": False,
                "branch_kept": bool(clean_branch or eff_expected),
                "errors": [verify_err],
            }
        missing_on_disk = detected_missing

    if worktree:
        wt_cmd = ["git", "worktree", "remove"]
        if force:
            wt_cmd.append("--force")
        wt_cmd.append(worktree)
        proc = _run_cmd(wt_cmd, machine=machine, cwd=repo or None, runner=runner)
        rc = int(getattr(proc, "returncode", 1))
        if rc == 0:
            dereg_err = confirm_worktree_deregistered(
                repo,
                worktree,
                machine=machine,
                runner=runner,
                run_cmd=_run_cmd,
                error_cls=WorktreeError,
            )
            if dereg_err is None:
                worktree_removed = True
            else:
                errors.append(f"worktree_remove: {dereg_err}")
        else:
            err_msg = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
            existing_local = _is_local(machine) and runner is None and Path(worktree).exists()
            missing_wt = (
                missing_on_disk or (bool(err_msg) and is_missing_worktree_message(err_msg))
            ) and not existing_local
            if not missing_wt:
                errors.append(f"worktree_remove: {err_msg or f'exit {rc}'}")
            else:
                prune_proc = _run_cmd(["git", "worktree", "prune"], machine=machine, cwd=repo or None, runner=runner)
                prune_rc = int(getattr(prune_proc, "returncode", 1))
                if prune_rc == 0:
                    dereg_err = confirm_worktree_deregistered(
                        repo,
                        worktree,
                        machine=machine,
                        runner=runner,
                        run_cmd=_run_cmd,
                        error_cls=WorktreeError,
                    )
                    if dereg_err is None:
                        worktree_removed = True
                    else:
                        errors.append(f"worktree_remove: {dereg_err}")
                else:
                    if err_msg:
                        errors.append(f"worktree_remove: {err_msg}")
                    prune_err = (getattr(prune_proc, "stderr", "") or getattr(prune_proc, "stdout", "") or "").strip()
                    errors.append(f"worktree_prune: {prune_err or f'exit {prune_rc}'}")

    if clean_branch and (not worktree or worktree_removed):
        merged_ok = allow_unmerged_branch or is_branch_merged(
            repo,
            clean_branch,
            base_branch,
            machine=machine,
            runner=runner,
        )
        if not merged_ok:
            errors.append(f"branch_delete: refusing to delete unmerged branch '{clean_branch}'")
        else:
            flag = "-D" if force else "-d"
            proc_br = _run_cmd(
                ["git", "branch", flag, clean_branch],
                machine=machine,
                cwd=repo or None,
                runner=runner,
            )
            br_rc = int(getattr(proc_br, "returncode", 1))
            if br_rc == 0:
                branch_deleted = True
            else:
                err_msg = (getattr(proc_br, "stderr", "") or getattr(proc_br, "stdout", "") or "").strip()
                errors.append(f"branch_delete: {err_msg or f'exit {br_rc}'}")

    return {
        "worktree_removed": worktree_removed,
        "branch_deleted": branch_deleted,
        "branch_kept": bool((clean_branch or eff_expected.strip()) and not branch_deleted),
        "errors": errors,
    }


def is_branch_merged(
    repo: str,
    branch: str,
    base_branch: str = "",
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> bool:
    """Return True iff branch is a local branch and an ancestor of base_branch (or HEAD)."""
    status = inspect_branch_status(
        repo,
        branch,
        base_branch,
        machine=machine,
        runner=runner,
    )
    return bool(status["merged"])


def _missing_worktree_teardown(
    repo: str,
    worktree: str,
    clean_branch: str | None,
    machine: str | None,
    runner: HcRunner | None,
    *,
    base_branch: str = "",
    base_commit: str = "",
) -> dict[str, Any]:
    clean_repo = (repo or "").strip()
    errors: list[str] = []
    worktree_removed = True
    if clean_repo:
        try:
            prune_proc = _run_cmd(
                ["git", "worktree", "prune"],
                machine=machine,
                cwd=clean_repo,
                runner=runner,
            )
            prune_rc = int(getattr(prune_proc, "returncode", 1))
            if prune_rc != 0:
                err_msg = (
                    getattr(prune_proc, "stderr", "")
                    or getattr(prune_proc, "stdout", "")
                    or f"git worktree prune failed ({prune_rc})"
                ).strip()
                errors.append(f"worktree_prune: {err_msg}")
                worktree_removed = False
            else:
                dereg_err = confirm_worktree_deregistered(
                    clean_repo,
                    worktree,
                    machine=machine,
                    runner=runner,
                    run_cmd=_run_cmd,
                    error_cls=WorktreeError,
                )
                if dereg_err is not None:
                    errors.append(f"worktree_prune: {dereg_err}")
                    worktree_removed = False
        except WorktreeError as exc:
            errors.append(f"worktree_prune: {exc}")
            worktree_removed = False
    branch_status = (
        inspect_branch_status(
            clean_repo,
            clean_branch,
            base_branch,
            base_commit,
            machine=machine,
            runner=runner,
        )
        if clean_repo and clean_branch
        else {"unmerged_commit_count": 0}
    )
    unmerged_commit_count = int(branch_status.get("unmerged_commit_count") or 0)
    return {
        "worktree_removed": worktree_removed,
        "branch_deleted": False,
        "branch_kept": bool(clean_branch),
        "auto_committed": False,
        "commit_count": unmerged_commit_count,
        "unmerged_commit_count": unmerged_commit_count,
        "branch": clean_branch,
        "errors": errors,
    }


def _auto_commit_worktree(
    worktree: str,
    auto_commit_message: str,
    machine: str | None,
    runner: HcRunner | None,
) -> bool:
    _run_checked(["git", "add", "-A"], machine=machine, cwd=worktree, runner=runner)
    cached_proc = _run_cmd(
        ["git", "diff", "--cached", "--quiet"],
        machine=machine,
        cwd=worktree,
        runner=runner,
    )
    cached_rc = int(getattr(cached_proc, "returncode", 1))
    if cached_rc == 0:
        return False
    if cached_rc != 1:
        err_msg = (
            getattr(cached_proc, "stderr", "")
            or getattr(cached_proc, "stdout", "")
            or f"git diff --cached --quiet failed ({cached_rc})"
        ).strip()
        raise WorktreeError(err_msg)

    ident_proc = _run_cmd(
        ["git", "var", "GIT_AUTHOR_IDENT"],
        machine=machine,
        cwd=worktree,
        runner=runner,
    )
    commit_cmd = ["git"]
    if int(getattr(ident_proc, "returncode", 1)) != 0:
        commit_cmd.extend(["-c", "user.name=herdr-team", "-c", "user.email=herdr-team@local"])
    commit_cmd.extend(["commit", "-m", auto_commit_message])
    _run_checked(commit_cmd, machine=machine, cwd=worktree, runner=runner)
    return True


def _parse_porcelain_path(line: str) -> str:
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return ""
    path_part = raw[3:] if len(raw) >= 4 and raw[2] == " " else raw.strip()
    if len(raw) >= 2 and (raw[0] in "RC" or raw[1] in "RC") and " -> " in path_part:
        path_part = path_part.split(" -> ", 1)[1]
    path_part = path_part.strip()
    return path_part[1:-1] if len(path_part) >= 2 and path_part[0] == '"' and path_part[-1] == '"' else path_part


def _inspect_residual_dirty_paths(
    worktree: str,
    machine: str | None = None,
    *,
    runner: HcRunner | None = None,
) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    kw: dict[str, Any] = {"machine": machine, "cwd": worktree, "runner": runner}

    def _add(p: str) -> None:
        if p and p not in seen:
            seen.add(p)
            paths.append(p)

    top_status = _run_checked(list(GIT_STATUS_PORCELAIN_ALL), **kw)
    for line in top_status.splitlines():
        _add(_parse_porcelain_path(line))

    sub_cmd = ["git", "submodule", "foreach", "--recursive", *GIT_STATUS_PORCELAIN_ALL]
    current_sub = ""
    for raw_line in _run_checked(sub_cmd, **kw).splitlines():
        line = raw_line.rstrip("\r\n")
        if line.startswith("Entering '") and line.endswith("'"):
            current_sub = line[len("Entering '") : -1].rstrip("/")
            continue
        rel = _parse_porcelain_path(line)
        if rel:
            _add(f"{current_sub}/{rel}" if current_sub else rel)
    return paths


def teardown_worktree_preserve_branch(
    repo: str,
    worktree: str,
    branch: str | None,
    base_commit: str,
    *,
    base_branch: str = "",
    machine: str | None = None,
    auto_commit_message: str = "WIP: auto-commit before worktree teardown",
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Auto-commit dirty work if needed, remove worktree directory, and keep unmerged branch."""
    clean_branch = (branch or "").strip() or None

    def _refuse(
        errors: list[str],
        *,
        auto_committed: bool = False,
        commits: int = 0,
        unmerged: int = 0,
        residual_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        res: dict[str, Any] = {
            "worktree_removed": False,
            "branch_deleted": False,
            "branch_kept": bool(clean_branch),
            "auto_committed": auto_committed,
            "commit_count": commits,
            "unmerged_commit_count": unmerged,
            "branch": clean_branch,
            "errors": errors,
        }
        if residual_paths is not None:
            res["residual_paths"] = residual_paths
        return res

    try:
        wt_status = probe_worktree_status(
            worktree,
            base_commit,
            machine=machine,
            runner=runner,
            run_checked=_run_checked,
        )
    except WorktreeError as exc:
        if is_missing_worktree_message(str(exc)) and (
            not _is_local(machine) or runner is not None or not Path(worktree).exists()
        ):
            return _missing_worktree_teardown(
                repo,
                worktree,
                clean_branch,
                machine,
                runner,
                base_branch=base_branch,
                base_commit=base_commit,
            )
        return _refuse([f"inspect_worktree_status: {exc}"])

    commit_count = int(wt_status.get("commit_count") or 0)
    detected_missing, verify_err = verify_worktree_for_removal(
        repo, worktree, clean_branch, machine=machine, runner=runner
    )
    if detected_missing:
        return _missing_worktree_teardown(
            repo,
            worktree,
            clean_branch,
            machine,
            runner,
            base_branch=base_branch,
            base_commit=base_commit,
        )
    if verify_err is not None:
        return _refuse([verify_err], commits=commit_count, unmerged=commit_count)

    auto_committed = False
    if wt_status["dirty"]:
        auto_committed = _auto_commit_worktree(worktree, auto_commit_message, machine, runner)
        if auto_committed:
            wt_status = probe_worktree_status(
                worktree,
                base_commit,
                machine=machine,
                runner=runner,
                run_checked=_run_checked,
            )
            commit_count = max(int(wt_status.get("commit_count") or 0), 1)

    branch_status = inspect_branch_status(repo, clean_branch, base_branch, base_commit, machine=machine, runner=runner)
    merged = bool(clean_branch and branch_status["merged"])
    unmerged_commit_count = resolve_unmerged_commit_count(branch_status, merged=merged, head_commit_count=commit_count)

    try:
        residual_paths = _inspect_residual_dirty_paths(worktree, machine=machine, runner=runner)
    except WorktreeError as exc:
        return _refuse(
            [f"residual_status: {exc}"],
            auto_committed=auto_committed,
            commits=commit_count,
            unmerged=unmerged_commit_count,
        )
    if residual_paths:
        return _refuse(
            [
                "refusing worktree removal: residual uncommitted or untracked changes remain: "
                + ", ".join(residual_paths)
            ],
            auto_committed=auto_committed,
            commits=commit_count,
            unmerged=unmerged_commit_count,
            residual_paths=residual_paths,
        )

    removal = remove_worktree(
        repo,
        worktree,
        branch=clean_branch if merged else None,
        expected_branch=clean_branch,
        base_branch=base_branch,
        machine=machine,
        force=True,
        runner=runner,
    )
    branch_deleted = bool(removal.get("branch_deleted", False)) if merged else False
    return {
        "worktree_removed": bool(removal.get("worktree_removed", False)),
        "branch_deleted": branch_deleted,
        "branch_kept": bool(clean_branch and not branch_deleted),
        "auto_committed": auto_committed,
        "commit_count": commit_count,
        "unmerged_commit_count": unmerged_commit_count,
        "branch": clean_branch,
        "errors": list(removal.get("errors") or []),
    }
