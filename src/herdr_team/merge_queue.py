"""Hub-serialized worktree merge queue processor: rebase -> verify -> fast-forward or bounce."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from herdr_team._merge_queue_bounce import bounce_merge_queue_item, finalize_merged_bead
from herdr_team._worktree_merge import validate_merge_branch
from herdr_team._worktree_probe import (
    GIT_STATUS_PORCELAIN_ALL,
    WorktreeError,
    _is_local,
    _run_cmd,
    is_missing_worktree_message,
    normalize_worktree_path,
    parse_worktree_list_porcelain,
    qualify_local_branch_ref,
)
from herdr_team._worktree_removal import _parse_porcelain_path, inspect_branch_status
from herdr_team.herdr import HcRunner, HerdrError, adapt_hc_runner_for_raw_exec, run_target_shell_command
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)
from herdr_team.worktrees import inspect_worktree_status

logger = logging.getLogger(__name__)
_MAX_EXCERPT_CHARS = 1800


def _tail_excerpt(stdout: str = "", stderr: str = "", limit: int = _MAX_EXCERPT_CHARS) -> str:
    parts = [p.strip() for p in (stdout, stderr) if p and p.strip()]
    combined = "\n".join(parts).strip()
    if len(combined) > limit:
        return "..." + combined[-(limit - 3) :].lstrip()
    return combined


def resolve_effective_verify_cmd(
    store: Any,
    item: Mapping[str, Any],
) -> str:
    """Resolve verification command: item override -> repo setting -> latest handoff."""
    explicit = str(item.get("verify_cmd") or "").strip()
    if explicit:
        return explicit

    repo = str(item.get("repo") or "").strip()
    repo_key = str(item.get("repo_key") or "").strip()
    if callable(getattr(store, "read_runtime_settings", None)):
        cmds = store.read_runtime_settings().repo_verify_cmds or {}
        norm_repo = normalize_worktree_path(repo) if repo else ""
        for cand in (repo_key, norm_repo, repo, "default"):
            if cand and isinstance(cmds.get(cand), str) and cmds[cand].strip():
                return cmds[cand].strip()

    run_id = str(item.get("run_id") or "").strip()
    bead_id = str(item.get("bead_id") or "").strip()
    if callable(getattr(store, "list_handoffs", None)):
        if run_id:
            for ho in store.list_handoffs(run_id=run_id, limit=10):
                ver = ho.get("verification") or {}
                cmd = str(ver.get("cmd") or "").strip()
                if cmd:
                    return cmd
        if bead_id:
            for ho in store.list_handoffs(bead_id=bead_id, limit=10):
                ver = ho.get("verification") or {}
                cmd = str(ver.get("cmd") or "").strip()
                if cmd:
                    return cmd
    return ""


def _create_temp_integration_worktree(
    repo: str,
    branch: str,
    *,
    machine: str | None,
    runner: HcRunner | None,
) -> str:
    if _is_local(machine) and runner is None:
        integ_dir = tempfile.mkdtemp(prefix="herdr-mq-")
    else:
        mk_proc = _run_cmd(
            ["python3", "-c", "import tempfile; print(tempfile.mkdtemp(prefix='herdr-mq-'))"],
            machine=machine,
            cwd=repo,
            runner=runner,
        )
        if int(getattr(mk_proc, "returncode", 1)) != 0:
            err = (getattr(mk_proc, "stderr", "") or getattr(mk_proc, "stdout", "") or "mkdtemp failed").strip()
            raise WorktreeError(f"Failed to create integration temp directory: {err}")
        integ_dir = (getattr(mk_proc, "stdout", "") or "").strip().splitlines()[-1].strip()
        if not integ_dir:
            raise WorktreeError("Failed to create integration temp directory: empty path")

    add_proc = _run_cmd(
        ["git", "worktree", "add", "--detach", integ_dir, qualify_local_branch_ref(branch)],
        machine=machine,
        cwd=repo,
        runner=runner,
    )
    if int(getattr(add_proc, "returncode", 1)) != 0:
        err = (getattr(add_proc, "stderr", "") or getattr(add_proc, "stdout", "") or "git worktree add failed").strip()
        _cleanup_temp_integration_worktree(repo, integ_dir, machine=machine, runner=runner)
        raise WorktreeError(f"Failed to create integration worktree: {err}")
    return integ_dir


def _cleanup_temp_integration_worktree(
    repo: str,
    integ_dir: str,
    *,
    machine: str | None,
    runner: HcRunner | None,
) -> None:
    if not integ_dir:
        return
    with suppress(Exception):
        _run_cmd(["git", "worktree", "remove", "--force", integ_dir], machine=machine, cwd=repo, runner=runner)
    with suppress(Exception):
        if _is_local(machine) and runner is None:
            shutil.rmtree(integ_dir, ignore_errors=True)
        else:
            _run_cmd(["rm", "-rf", integ_dir], machine=machine, cwd=repo, runner=runner)
    with suppress(Exception):
        _run_cmd(["git", "worktree", "prune"], machine=machine, cwd=repo, runner=runner)


def _run_integ_verification(
    cmd: str,
    *,
    integ_dir: str,
    machine: str | None,
    runner: HcRunner | None,
    timeout_sec: float,
) -> tuple[int, str]:
    try:
        proc, _argv = run_target_shell_command(
            cmd,
            on=None if _is_local(machine) else machine,
            cwd=integ_dir,
            paths=(integ_dir,),
            runner=runner,
            timeout_sec=timeout_sec,
        )
        rc = int(getattr(proc, "returncode", 1))
        excerpt = _tail_excerpt(
            str(getattr(proc, "stdout", "") or ""),
            str(getattr(proc, "stderr", "") or ""),
        )
        return rc, excerpt
    except HerdrError as exc:
        rc = 124 if exc.kind == "timeout" else (int(exc.returncode) or 1)
        return rc, str(exc)
    except (WorktreeError, FileNotFoundError, OSError) as exc:
        return 1, str(exc)


def _is_branch_checked_out_anywhere(
    repo: str,
    branch: str,
    *,
    machine: str | None,
    runner: HcRunner | None,
) -> bool:
    wt_list = _run_cmd(["git", "worktree", "list", "--porcelain"], machine=machine, cwd=repo, runner=runner)
    if int(getattr(wt_list, "returncode", 1)) != 0:
        return True
    target_ref = qualify_local_branch_ref(branch)
    for stanza in parse_worktree_list_porcelain(getattr(wt_list, "stdout", "") or ""):
        if stanza.get("branch") == target_ref:
            return True
    return False


def _sync_worker_branch_and_worktree(
    repo: str,
    branch: str,
    worktree: str,
    *,
    pre_merge_branch_sha: str,
    rebased_sha: str,
    machine: str | None,
    runner: HcRunner | None,
) -> bool:
    """Safely advance worker worktree/branch only when unconflicted; return True if worktree_not_synced."""
    if worktree:
        try:
            st_proc = _run_cmd(
                list(GIT_STATUS_PORCELAIN_ALL),
                machine=machine,
                cwd=worktree,
                runner=runner,
            )
            wt_head_proc = _run_cmd(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                machine=machine,
                cwd=worktree,
                runner=runner,
            )
            wt_sha_proc = _run_cmd(
                ["git", "rev-parse", "HEAD"],
                machine=machine,
                cwd=worktree,
                runner=runner,
            )
            wt_clean = (
                int(getattr(st_proc, "returncode", 1)) == 0 and not (getattr(st_proc, "stdout", "") or "").strip()
            )
            wt_on_branch = (
                int(getattr(wt_head_proc, "returncode", 1)) == 0
                and (getattr(wt_head_proc, "stdout", "") or "").strip() == branch
            )
            wt_at_merged_tip = (
                bool(pre_merge_branch_sha)
                and int(getattr(wt_sha_proc, "returncode", 1)) == 0
                and (getattr(wt_sha_proc, "stdout", "") or "").strip() == pre_merge_branch_sha
            )
            if wt_clean and wt_on_branch and wt_at_merged_tip:
                reset_proc = _run_cmd(
                    ["git", "reset", "--hard", rebased_sha],
                    machine=machine,
                    cwd=worktree,
                    runner=runner,
                )
                return int(getattr(reset_proc, "returncode", 1)) != 0
        except WorktreeError:
            pass

    if not pre_merge_branch_sha:
        return True

    if not _is_branch_checked_out_anywhere(repo, branch, machine=machine, runner=runner):
        branch_ref = qualify_local_branch_ref(branch)
        bf_proc = _run_cmd(
            ["git", "update-ref", branch_ref, rebased_sha, pre_merge_branch_sha],
            machine=machine,
            cwd=repo,
            runner=runner,
        )
        return int(getattr(bf_proc, "returncode", 1)) != 0

    return True


def _fast_forward_base_branch(
    *,
    repo: str,
    base_branch: str,
    base_sha: str,
    rebased_sha: str,
    require_checked_out_base: bool,
    hc_on: str | None,
    eff_runner: HcRunner | None,
    bounce_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any] | None:
    """Revalidate target base branch and checkout cleanliness before fast-forwarding."""
    base_ref = qualify_local_branch_ref(base_branch)
    cur_base_proc = _run_cmd(["git", "rev-parse", base_ref], machine=hc_on, cwd=repo, runner=eff_runner)
    cur_base_sha = (getattr(cur_base_proc, "stdout", "") or "").strip()
    if int(getattr(cur_base_proc, "returncode", 1)) != 0 or cur_base_sha != base_sha:
        return bounce_fn(
            "merging",
            "base_branch_moved",
            f"Base branch '{base_branch}' moved from {base_sha[:12]} to {cur_base_sha[:12]} during verification.",
        )

    cur_head_proc = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], machine=hc_on, cwd=repo, runner=eff_runner)
    if int(getattr(cur_head_proc, "returncode", 1)) != 0:
        err = (
            getattr(cur_head_proc, "stderr", "") or getattr(cur_head_proc, "stdout", "") or "git rev-parse failed"
        ).strip()
        return bounce_fn("merging", "repo_inspect_failed", err)
    cur_into_branch = (getattr(cur_head_proc, "stdout", "") or "").strip() or "HEAD"

    if require_checked_out_base and cur_into_branch != base_branch:
        return bounce_fn(
            "merging",
            "branch_mismatch",
            f"Repository '{repo}' is on '{cur_into_branch}', expected '{base_branch}' (--into requires checked-out target branch).",
        )

    if cur_into_branch == base_branch:
        st_proc = _run_cmd(list(GIT_STATUS_PORCELAIN_ALL), machine=hc_on, cwd=repo, runner=eff_runner)
        if int(getattr(st_proc, "returncode", 1)) != 0:
            err = (getattr(st_proc, "stderr", "") or getattr(st_proc, "stdout", "") or "git status failed").strip()
            return bounce_fn("merging", "repo_inspect_failed", err)
        dirty_repo_files = [
            p for line in (getattr(st_proc, "stdout", "") or "").splitlines() if (p := _parse_porcelain_path(line))
        ]
        if dirty_repo_files:
            return bounce_fn(
                "merging",
                "dirty_repo",
                f"Repository '{repo}' has {len(dirty_repo_files)} uncommitted change(s) on '{base_branch}'.",
            )
        cur_head_sha_proc = _run_cmd(["git", "rev-parse", "HEAD"], machine=hc_on, cwd=repo, runner=eff_runner)
        cur_head_sha = (getattr(cur_head_sha_proc, "stdout", "") or "").strip()
        if int(getattr(cur_head_sha_proc, "returncode", 1)) != 0 or cur_head_sha != base_sha:
            return bounce_fn(
                "merging",
                "checkout_changed",
                f"Checkout HEAD on '{base_branch}' moved from {base_sha[:12]} to {cur_head_sha[:12]} during verification.",
            )
        ff_proc = _run_cmd(["git", "merge", "--ff-only", rebased_sha], machine=hc_on, cwd=repo, runner=eff_runner)
    else:
        if _is_branch_checked_out_anywhere(repo, base_branch, machine=hc_on, runner=eff_runner):
            return bounce_fn(
                "merging",
                "base_branch_checked_out_elsewhere",
                f"Base branch '{base_branch}' is checked out in another worktree; refusing non-checkout update.",
            )
        ff_proc = _run_cmd(
            ["git", "update-ref", base_ref, rebased_sha, base_sha],
            machine=hc_on,
            cwd=repo,
            runner=eff_runner,
        )

    if int(getattr(ff_proc, "returncode", 1)) != 0:
        ff_err = _tail_excerpt(
            str(getattr(ff_proc, "stdout", "") or ""),
            str(getattr(ff_proc, "stderr", "") or ""),
        )
        return bounce_fn(
            "merging",
            "fast_forward_failed",
            f"Fast-forward of '{base_branch}' to {rebased_sha[:12]} failed.",
            output_excerpt=ff_err,
        )

    verify_base_proc = _run_cmd(["git", "rev-parse", base_ref], machine=hc_on, cwd=repo, runner=eff_runner)
    verify_base_sha = (getattr(verify_base_proc, "stdout", "") or "").strip()
    if int(getattr(verify_base_proc, "returncode", 1)) != 0 or verify_base_sha != rebased_sha:
        return bounce_fn(
            "merging",
            "fast_forward_failed",
            f"Fast-forward verification failed: '{base_ref}' is {verify_base_sha[:12] or 'unknown'}, expected {rebased_sha[:12]}.",
        )
    return None


def _fail_safe_bounce_item(
    store: Any,
    item: Mapping[str, Any],
    *,
    item_id: str,
    claim_token: str,
    phase: str,
    already_bounced: bool,
    exc: Exception,
    bounce_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    err_msg = f"{type(exc).__name__}: {exc}"
    logger.exception("Unexpected error processing merge queue item %s during %s", item_id, phase)
    if not already_bounced:
        try:
            return bounce_fn(phase, "internal_error", err_msg)
        except Exception:
            logger.exception("Failed to send bounce notification for merge queue item %s", item_id)
    with suppress(Exception):
        finished = store.finish_merge_queue_item(
            item_id,
            claim_token=claim_token,
            fields={
                "status": "bounced",
                "phase": "bounced",
                "error_code": "internal_error",
                "error": err_msg,
            },
        )
        if finished is not None:
            return finished
    fallback = dict(item)
    fallback.update({"status": "bounced", "phase": "bounced", "error_code": "internal_error", "error": err_msg})
    return fallback


def _resolve_merge_hc_runner(
    hc_on: str | None,
    hc_runner: Callable[[list[str]], Any] | None,
    cmd_runner: HcRunner | None,
) -> HcRunner | None:
    if cmd_runner is not None:
        return cmd_runner
    if hc_on is not None and hc_runner is not None:
        return adapt_hc_runner_for_raw_exec(hc_runner)
    if _is_local(hc_on):

        def _local_adapter(argv: list[str], **kw: Any) -> Any:
            return subprocess.run(
                argv,
                cwd=kw.get("cwd"),
                input=kw.get("input_text"),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )

        return _local_adapter
    return None


def _resolve_merge_hc_on(
    machine: str,
    identity_ctx: IdentityContext | None,
) -> tuple[str | None, tuple[str, str] | None]:
    if not machine or machine == "local":
        return None, None
    if identity_ctx is not None:
        try:
            _, hc_on = resolve_observer_machine_route(machine, identity_ctx)
            return hc_on, None
        except (IdentityError, ValueError) as exc:
            return None, ("unreachable_machine", str(exc))
    if is_canonical_machine(machine):
        return None, ("identity_unavailable", f"Cannot route canonical machine '{machine}' without identity discovery.")
    return machine, None


def process_merge_queue_item(
    store: Any,
    item: Mapping[str, Any],
    *,
    claim_token: str,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    cmd_runner: HcRunner | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
    verify_timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Execute rebase -> verify -> fast-forward for one claimed merge queue item, or bounce."""
    item_id = str(item["id"])
    repo = str(item.get("repo") or "").strip()
    worktree = str(item.get("worktree") or "").strip()
    machine = str(item.get("machine") or "").strip()
    yes = bool(item.get("yes"))
    allow_unverified = bool(item.get("allow_unverified"))

    state = {"phase": "rebasing", "bounced": False, "finalized": False}

    def _bounce(
        phase: str,
        error_code: str,
        error: str,
        *,
        conflict_files: list[str] | None = None,
        output_excerpt: str = "",
    ) -> dict[str, Any]:
        state["bounced"] = True
        return bounce_merge_queue_item(
            store,
            item,
            claim_token=claim_token,
            phase=phase,
            error_code=error_code,
            error=error,
            conflict_files=conflict_files,
            output_excerpt=output_excerpt,
            hc_runner=hc_runner,
            hc_sender=hc_sender,
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            bd_client=bd_client,
        )

    try:
        if item.get("identity_state") == "unresolved":
            return _bounce("rebasing", "identity_unresolved", "Run has unresolved legacy identity.")

        try:
            branch = validate_merge_branch(str(item.get("branch") or ""))
            base_branch = validate_merge_branch(str(item.get("base_branch") or "main"))
        except WorktreeError as exc:
            return _bounce("rebasing", "invalid_branch", str(exc))

        hc_on, route_err = _resolve_merge_hc_on(machine, identity_ctx)
        if route_err is not None:
            return _bounce("rebasing", route_err[0], route_err[1])

        eff_runner = _resolve_merge_hc_runner(hc_on, hc_runner, cmd_runner)

        if _is_local(hc_on) and cmd_runner is None and not Path(repo).is_dir():
            return _bounce("rebasing", "missing_repo", f"Repository '{repo}' does not exist.")

        base_st = inspect_branch_status(repo, base_branch, "HEAD", "", machine=hc_on, runner=eff_runner)
        if not base_st.get("branch_exists"):
            return _bounce(
                "rebasing", "base_branch_not_found", f"Base branch '{base_branch}' does not exist in '{repo}'."
            )

        branch_st = inspect_branch_status(repo, branch, base_branch, "", machine=hc_on, runner=eff_runner)
        if not branch_st.get("branch_exists"):
            return _bounce("rebasing", "branch_not_found", f"Branch '{branch}' does not exist in '{repo}'.")

        head_proc = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], machine=hc_on, cwd=repo, runner=eff_runner)
        if int(getattr(head_proc, "returncode", 1)) != 0:
            err = (
                getattr(head_proc, "stderr", "") or getattr(head_proc, "stdout", "") or "git rev-parse failed"
            ).strip()
            return _bounce("rebasing", "repo_inspect_failed", err)
        require_checked_out_base = bool(item.get("require_checked_out_base"))
        into_branch = (getattr(head_proc, "stdout", "") or "").strip() or "HEAD"
        if require_checked_out_base and into_branch != base_branch:
            return _bounce(
                "rebasing",
                "branch_mismatch",
                f"Repository '{repo}' is on '{into_branch}', expected '{base_branch}' (--into requires checked-out target branch).",
            )

        if into_branch == base_branch:
            st_proc = _run_cmd(
                list(GIT_STATUS_PORCELAIN_ALL),
                machine=hc_on,
                cwd=repo,
                runner=eff_runner,
            )
            if int(getattr(st_proc, "returncode", 1)) != 0:
                err = (getattr(st_proc, "stderr", "") or getattr(st_proc, "stdout", "") or "git status failed").strip()
                return _bounce("rebasing", "repo_inspect_failed", err)
            dirty_repo_files = [
                p for line in (getattr(st_proc, "stdout", "") or "").splitlines() if (p := _parse_porcelain_path(line))
            ]
            if dirty_repo_files:
                return _bounce(
                    "rebasing",
                    "dirty_repo",
                    f"Repository '{repo}' has {len(dirty_repo_files)} uncommitted change(s) on '{base_branch}'.",
                )

        if worktree and not yes:
            try:
                wt_status = inspect_worktree_status(worktree, "", machine=hc_on, runner=eff_runner)
                if bool(wt_status.get("dirty")):
                    dirty_files = [
                        p
                        for line in (wt_status.get("status_porcelain") or "").splitlines()
                        if (p := _parse_porcelain_path(line))
                    ]
                    return _bounce(
                        "rebasing",
                        "dirty_worktree",
                        f"Worktree '{worktree}' has {len(dirty_files)} uncommitted file(s); commit them before merging.",
                        output_excerpt="\n".join(dirty_files[:20]),
                    )
            except WorktreeError as exc:
                if not is_missing_worktree_message(str(exc)):
                    return _bounce("rebasing", "worktree_inspect_failed", str(exc))

        base_ref = qualify_local_branch_ref(base_branch)
        branch_ref = qualify_local_branch_ref(branch)
        base_rev_proc = _run_cmd(["git", "rev-parse", base_ref], machine=hc_on, cwd=repo, runner=eff_runner)
        if int(getattr(base_rev_proc, "returncode", 1)) != 0:
            return _bounce("rebasing", "base_branch_not_found", f"Could not resolve {base_ref}.")
        base_sha = (getattr(base_rev_proc, "stdout", "") or "").strip()

        branch_rev_proc = _run_cmd(["git", "rev-parse", branch_ref], machine=hc_on, cwd=repo, runner=eff_runner)
        if int(getattr(branch_rev_proc, "returncode", 1)) != 0:
            return _bounce("rebasing", "branch_not_found", f"Could not resolve {branch_ref}.")
        pre_merge_branch_sha = (getattr(branch_rev_proc, "stdout", "") or "").strip()

        integ_dir = ""
        eff_verify_cmd = ""
        worktree_not_synced = False
        try:
            integ_dir = _create_temp_integration_worktree(repo, branch, machine=hc_on, runner=eff_runner)

            # Phase 1: Rebase onto base_branch
            reb_proc = _run_cmd(
                ["git", "rebase", base_ref],
                machine=hc_on,
                cwd=integ_dir,
                runner=eff_runner,
            )
            if int(getattr(reb_proc, "returncode", 1)) != 0:
                u_proc = _run_cmd(
                    ["git", "diff", "--name-only", "--diff-filter=U"],
                    machine=hc_on,
                    cwd=integ_dir,
                    runner=eff_runner,
                )
                conflict_files = (
                    sorted(
                        {line.strip() for line in (getattr(u_proc, "stdout", "") or "").splitlines() if line.strip()}
                    )
                    if int(getattr(u_proc, "returncode", 1)) == 0
                    else []
                )
                reb_excerpt = _tail_excerpt(
                    str(getattr(reb_proc, "stdout", "") or ""),
                    str(getattr(reb_proc, "stderr", "") or ""),
                )
                _run_cmd(["git", "rebase", "--abort"], machine=hc_on, cwd=integ_dir, runner=eff_runner)
                err_code = "rebase_conflict" if conflict_files else "rebase_failed"
                msg = (
                    f"Rebasing '{branch}' onto '{base_branch}' conflicted in {len(conflict_files)} file(s)."
                    if conflict_files
                    else f"Rebasing '{branch}' onto '{base_branch}' failed."
                )
                return _bounce(
                    "rebasing",
                    err_code,
                    msg,
                    conflict_files=conflict_files,
                    output_excerpt=reb_excerpt,
                )

            rebased_proc = _run_cmd(["git", "rev-parse", "HEAD"], machine=hc_on, cwd=integ_dir, runner=eff_runner)
            rebased_sha = (getattr(rebased_proc, "stdout", "") or "").strip()
            if not rebased_sha:
                return _bounce("rebasing", "rebase_failed", "Could not resolve rebased HEAD commit.")

            # Phase 2: Verification command on rebased tree (no verification, no merge unless opted in)
            state["phase"] = "verifying"
            store.update_merge_queue_phase(
                item_id,
                claim_token=claim_token,
                phase="verifying",
                rebased_commit=rebased_sha,
            )
            raw_verify_cmd = resolve_effective_verify_cmd(store, item)
            explicit_opt_out = allow_unverified or raw_verify_cmd.strip().lower() == "none"
            eff_verify_cmd = "" if raw_verify_cmd.strip().lower() == "none" else raw_verify_cmd.strip()

            if not eff_verify_cmd and not explicit_opt_out:
                return _bounce(
                    "verifying",
                    "verification_required",
                    (
                        f"No verification command configured for '{repo}'; "
                        "set repo_verify_cmds, pass --verify-cmd, or opt in with allow_unverified=true / verify_cmd='none'."
                    ),
                )

            if eff_verify_cmd:
                ver_rc, ver_excerpt = _run_integ_verification(
                    eff_verify_cmd,
                    integ_dir=integ_dir,
                    machine=hc_on,
                    runner=cmd_runner or (eff_runner if hc_on is not None else None),
                    timeout_sec=verify_timeout_sec,
                )
                if ver_rc != 0:
                    err_code = "verification_timeout" if ver_rc == 124 else "verification_failed"
                    return _bounce(
                        "verifying",
                        err_code,
                        f"Verification command '{eff_verify_cmd}' failed (exit_code={ver_rc}).",
                        output_excerpt=ver_excerpt,
                    )

            # Phase 3: Fast-forward base_branch
            state["phase"] = "merging"
            store.update_merge_queue_phase(
                item_id,
                claim_token=claim_token,
                phase="merging",
                rebased_commit=rebased_sha,
            )
            ff_bounce = _fast_forward_base_branch(
                repo=repo,
                base_branch=base_branch,
                base_sha=base_sha,
                rebased_sha=rebased_sha,
                require_checked_out_base=require_checked_out_base,
                hc_on=hc_on,
                eff_runner=eff_runner,
                bounce_fn=_bounce,
            )
            if ff_bounce is not None:
                return ff_bounce

            worktree_not_synced = _sync_worker_branch_and_worktree(
                repo,
                branch,
                worktree,
                pre_merge_branch_sha=pre_merge_branch_sha,
                rebased_sha=rebased_sha,
                machine=hc_on,
                runner=eff_runner,
            )

        except WorktreeError as exc:
            return _bounce(state["phase"], "worktree_error", str(exc))
        finally:
            _cleanup_temp_integration_worktree(repo, integ_dir, machine=hc_on, runner=eff_runner)

        state["phase"] = "finalizing"
        finalize_info = finalize_merged_bead(
            store,
            item,
            merge_commit=rebased_sha,
            verify_cmd=eff_verify_cmd,
            bd_client=bd_client,
            worktree_not_synced=worktree_not_synced,
        )
        finished = store.finish_merge_queue_item(
            item_id,
            claim_token=claim_token,
            fields={
                "status": "merged",
                "phase": "merged",
                "merge_commit": rebased_sha,
                "rebased_commit": rebased_sha,
                "worktree_not_synced": worktree_not_synced,
            },
        )
        state["finalized"] = True
        out = finished or dict(item)
        out["finalize"] = finalize_info
        return out
    except Exception as exc:
        if state["finalized"]:
            raise
        return _fail_safe_bounce_item(
            store,
            item,
            item_id=item_id,
            claim_token=claim_token,
            phase=state["phase"],
            already_bounced=state["bounced"],
            exc=exc,
            bounce_fn=_bounce,
        )


def process_next_merge_queue_item(
    store: Any,
    *,
    repo_key: str | None = None,
    item_id: str | None = None,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    cmd_runner: HcRunner | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
    verify_timeout_sec: float = 300.0,
) -> tuple[str, dict[str, Any] | None]:
    """Claim and process one ready merge queue item (or specific item_id)."""
    if item_id:
        status, claimed = store.claim_specific_merge_queue_item(item_id)
    else:
        status, claimed = store.claim_next_merge_queue_item(repo_key=repo_key)
    if status != "ok" or claimed is None:
        return status, claimed
    claim_token = str(claimed.pop("_claim_token", "") or "")
    result = process_merge_queue_item(
        store,
        claimed,
        claim_token=claim_token,
        hc_runner=hc_runner,
        hc_sender=hc_sender,
        cmd_runner=cmd_runner,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
        bd_client=bd_client,
        verify_timeout_sec=verify_timeout_sec,
    )
    return "ok", result
