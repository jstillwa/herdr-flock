"""Detect unmerged commits pushed to a bead branch after the bead was merged and closed."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from herdr_team._repo_knowledge_git import resolve_repo_main_branch
from herdr_team._worktree_merge import validate_merge_branch
from herdr_team._worktree_probe import WorktreeError, _is_local, _run_cmd
from herdr_team.ci_loop import infer_bead_id_from_branch
from herdr_team.core.stage_labels import STAGE_REVIEW, _strip_stage_labels
from herdr_team.herdr import HcRunner
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)

_MAX_LISTED_SHAS = 10


def format_unmerged_after_merge_comment(shas: Sequence[str]) -> str:
    """Format the comment `'N unmerged commits after merge: <shas>'`."""
    clean_shas = [str(s).strip() for s in shas if str(s).strip()]
    count = len(clean_shas)
    short_list = ", ".join(s[:12] for s in clean_shas[:_MAX_LISTED_SHAS])
    if count > _MAX_LISTED_SHAS:
        short_list += f" (+{count - _MAX_LISTED_SHAS} more)"
    return f"{count} unmerged commits after merge: {short_list}"


def _resolve_machine_route(
    machine: str,
    *,
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
    has_runner: bool = False,
) -> tuple[bool, str | None]:
    """Return `(reachable, hc_on)` for executing git commands for `machine`."""
    clean = (machine or "").strip()
    if not clean or clean == "local" or (hub_machine and clean == hub_machine):
        return True, None
    if is_canonical_machine(clean):
        if identity_ctx is not None:
            try:
                _, hc_on = resolve_observer_machine_route(clean, identity_ctx)
                return True, hc_on
            except (IdentityError, ValueError):
                return False, None
        if has_runner:
            return True, clean
        return False, None
    return True, clean


def _repo_dir_ready(repo: str, *, machine: str | None, runner: HcRunner | None) -> bool:
    if not repo:
        return False
    if _is_local(machine) and runner is None:
        return Path(repo).is_dir()
    return True


def list_unmerged_bead_branches(
    repo: str,
    *,
    main_branch: str = "main",
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> list[tuple[str, str]]:
    """Return `[(branch_name, head_sha), ...]` for local `bead/*` branches not merged into `main_branch`."""
    clean_repo = (repo or "").strip()
    if not _repo_dir_ready(clean_repo, machine=machine, runner=runner):
        return []
    try:
        clean_main = validate_merge_branch(main_branch)
    except WorktreeError:
        return []

    kw: dict[str, Any] = {"machine": machine, "cwd": clean_repo, "runner": runner}
    main_ref = f"refs/heads/{clean_main}"
    try:
        main_proc = _run_cmd(["git", "rev-parse", "--verify", "--quiet", main_ref], **kw)
        if int(getattr(main_proc, "returncode", 1)) != 0:
            return []
        ref_proc = _run_cmd(
            [
                "git",
                "for-each-ref",
                f"--no-merged={main_ref}",
                "--format=%(refname:short)\t%(objectname)",
                "refs/heads/bead/",
            ],
            **kw,
        )
    except (WorktreeError, RuntimeError, OSError):
        return []
    if int(getattr(ref_proc, "returncode", 1)) != 0:
        return []

    out: list[tuple[str, str]] = []
    for raw_line in (getattr(ref_proc, "stdout", "") or "").splitlines():
        line = raw_line.strip()
        if not line or "\t" not in line:
            continue
        br, sha = line.split("\t", 1)
        br = br.strip()
        sha = sha.strip()
        if br and sha:
            out.append((br, sha))
    return out


def _commit_committer_ts(
    repo: str,
    commit: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> int | None:
    proc = _run_cmd(
        ["git", "log", "-n", "1", "--format=%ct", commit],
        machine=machine,
        cwd=repo,
        runner=runner,
    )
    if int(getattr(proc, "returncode", 1)) != 0:
        return None
    raw = (getattr(proc, "stdout", "") or "").strip()
    if raw.isdigit():
        return int(raw)
    return None


def _find_named_merge_on_main(
    repo: str,
    main_ref: str,
    branch: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> tuple[str, int | None]:
    """Find the `'Merge <branch>'` or `'Merge branch <branch>'` merge commit on first-parent `main_ref`."""
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    for pattern in (f"Merge {branch}", f"Merge branch '{branch}'"):
        proc = _run_cmd(
            [
                "git",
                "log",
                "--first-parent",
                "--merges",
                "--fixed-strings",
                f"--grep={pattern}",
                "-n",
                "1",
                "--format=%H\t%ct",
                main_ref,
            ],
            **kw,
        )
        if int(getattr(proc, "returncode", 1)) != 0:
            continue
        line = (getattr(proc, "stdout", "") or "").strip().splitlines()
        if not line:
            continue
        parts = line[0].split("\t", 1)
        sha = parts[0].strip()
        ct = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip().isdigit() else None
        if sha:
            return sha, ct
    return "", None


def _find_off_first_parent_merge(
    repo: str,
    main_ref: str,
    merge_base: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> tuple[str, int | None]:
    """Return `(merge_sha, committer_ts)` if `merge_base` was merged off first-parent of `main_ref`."""
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    anc_proc = _run_cmd(
        ["git", "rev-list", "--first-parent", "--ancestry-path", f"{merge_base}..{main_ref}"],
        **kw,
    )
    if int(getattr(anc_proc, "returncode", 1)) != 0:
        return "", None
    lines = [ln.strip() for ln in (getattr(anc_proc, "stdout", "") or "").splitlines() if ln.strip()]
    if not lines:
        return "", None
    oldest_child = lines[-1]
    par_proc = _run_cmd(["git", "rev-list", "--parents", "-n", "1", oldest_child], **kw)
    if int(getattr(par_proc, "returncode", 1)) != 0:
        return "", None
    parts = (getattr(par_proc, "stdout", "") or "").strip().split()
    parents = parts[1:]
    if not parents or parents[0] == merge_base:
        return "", None
    return oldest_child, _commit_committer_ts(repo, oldest_child, machine=machine, runner=runner)


def _rev_list_unmerged(
    repo: str,
    main_ref: str,
    branch_ref: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> list[str]:
    proc = _run_cmd(
        ["git", "rev-list", "--reverse", f"{main_ref}..{branch_ref}"],
        machine=machine,
        cwd=repo,
        runner=runner,
    )
    if int(getattr(proc, "returncode", 1)) != 0:
        return []
    return [ln.strip() for ln in (getattr(proc, "stdout", "") or "").splitlines() if ln.strip()]


def _cherry_unmerged(
    repo: str,
    main_ref: str,
    branch_ref: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> list[str]:
    proc = _run_cmd(
        ["git", "cherry", main_ref, branch_ref],
        machine=machine,
        cwd=repo,
        runner=runner,
    )
    if int(getattr(proc, "returncode", 1)) != 0:
        return _rev_list_unmerged(repo, main_ref, branch_ref, machine=machine, runner=runner)
    shas: list[str] = []
    for raw_line in (getattr(proc, "stdout", "") or "").splitlines():
        line = raw_line.strip()
        if line.startswith("+ "):
            sha = line[2:].strip()
            if sha:
                shas.append(sha)
    return shas


def _fetch_commit_metadata(
    repo: str,
    shas: Sequence[str],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> list[tuple[str, int | None, str]]:
    """Return `[(sha, author_ts, subject), ...]` preserving `shas` order."""
    if not shas:
        return []
    proc = _run_cmd(
        ["git", "log", "--no-walk", "--format=%H%x09%at%x09%s", *shas],
        machine=machine,
        cwd=repo,
        runner=runner,
    )
    meta_by_sha: dict[str, tuple[int | None, str]] = {}
    if int(getattr(proc, "returncode", 1)) == 0:
        for raw_line in (getattr(proc, "stdout", "") or "").splitlines():
            parts = raw_line.split("\t", 2)
            if not parts[0].strip():
                continue
            sha = parts[0].strip()
            at = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip().isdigit() else None
            subj = parts[2].strip() if len(parts) > 2 else ""
            meta_by_sha[sha] = (at, subj)
    return [(s, *meta_by_sha.get(s, (None, ""))) for s in shas]


def _is_in_other_merged_bead_branch(
    repo: str,
    sha: str,
    *,
    clean_branch: str,
    main_ref: str,
    merged_branches: set[str],
    merged_branch_cache: dict[str, bool],
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> bool:
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    proc = _run_cmd(
        ["git", "for-each-ref", f"--contains={sha}", "--format=%(refname:short)", "refs/heads/bead/"],
        **kw,
    )
    if int(getattr(proc, "returncode", 1)) != 0:
        return False
    for raw_br in (getattr(proc, "stdout", "") or "").splitlines():
        other = raw_br.strip()
        if not other or other == clean_branch:
            continue
        if other in merged_branches:
            return True
        cached = merged_branch_cache.get(other)
        if cached is None:
            anc = _run_cmd(["git", "merge-base", "--is-ancestor", f"refs/heads/{other}", main_ref], **kw)
            if int(getattr(anc, "returncode", 1)) == 0:
                cached = True
            else:
                named_sha, _ = _find_named_merge_on_main(repo, main_ref, other, machine=machine, runner=runner)
                cached = bool(named_sha)
            merged_branch_cache[other] = cached
        if cached:
            return True
    return False


def _filter_post_merge_candidates(
    repo: str,
    raw_shas: Sequence[str],
    *,
    clean_branch: str,
    main_ref: str,
    merge_commit_ts: int | None,
    merged_tip: str,
    merged_branches: set[str],
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> list[str]:
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    merged_branch_cache: dict[str, bool] = {}
    filtered: list[str] = []
    for sha, author_ts, subject in _fetch_commit_metadata(repo, raw_shas, machine=machine, runner=runner):
        if subject.lstrip().lower().startswith("wip("):
            continue
        if merge_commit_ts is not None and author_ts is not None:
            if author_ts < merge_commit_ts:
                continue
            if author_ts == merge_commit_ts:
                if not merged_tip or sha == merged_tip:
                    continue
                tip_anc = _run_cmd(["git", "merge-base", "--is-ancestor", merged_tip, sha], **kw)
                if int(getattr(tip_anc, "returncode", 1)) != 0:
                    continue
        if _is_in_other_merged_bead_branch(
            repo,
            sha,
            clean_branch=clean_branch,
            main_ref=main_ref,
            merged_branches=merged_branches,
            merged_branch_cache=merged_branch_cache,
            machine=machine,
            runner=runner,
        ):
            continue
        filtered.append(sha)
    return filtered


def _resolve_merge_anchor(
    repo: str,
    clean_branch: str,
    main_ref: str,
    branch_ref: str,
    *,
    clean_merged: str,
    clean_base: str,
    require_merge_evidence: bool,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> tuple[bool, str, int | None, str, str]:
    """Return `(ok, eff_merged, merge_commit_ts, merged_tip, fail_reason)`."""
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    if clean_merged and not clean_merged.startswith("-"):
        ct = _commit_committer_ts(repo, clean_merged, machine=machine, runner=runner)
        anc = _run_cmd(["git", "merge-base", "--is-ancestor", clean_merged, branch_ref], **kw)
        tip = clean_merged if int(getattr(anc, "returncode", 1)) == 0 else ""
        return True, clean_merged, ct, tip, ""

    named_sha, named_ct = _find_named_merge_on_main(repo, main_ref, clean_branch, machine=machine, runner=runner)
    mb_proc = _run_cmd(["git", "merge-base", main_ref, branch_ref], **kw)
    mb = (getattr(mb_proc, "stdout", "") or "").strip() if int(getattr(mb_proc, "returncode", 1)) == 0 else ""

    if named_sha:
        tip = ""
        if mb:
            par_proc = _run_cmd(["git", "rev-list", "--parents", "-n", "1", named_sha], **kw)
            parents = (getattr(par_proc, "stdout", "") or "").strip().split()[1:]
            if mb in parents[1:]:
                tip = mb
        return True, named_sha, named_ct, tip, ""

    if not mb:
        if require_merge_evidence:
            return False, "", None, "", "no_merge_base"
        return True, "", None, "", ""

    off_sha, off_ct = _find_off_first_parent_merge(repo, main_ref, mb, machine=machine, runner=runner)
    if off_sha:
        return True, off_sha, off_ct, mb, ""

    if clean_base and not clean_base.startswith("-") and mb != clean_base:
        base_anc = _run_cmd(["git", "merge-base", "--is-ancestor", clean_base, mb], **kw)
        if int(getattr(base_anc, "returncode", 1)) == 0:
            return True, mb, _commit_committer_ts(repo, mb, machine=machine, runner=runner), mb, ""

    if require_merge_evidence:
        return False, "", None, "", "not_merged"
    return True, "", None, "", ""


def detect_unmerged_commits_after_merge(
    repo: str,
    branch: str,
    *,
    main_branch: str = "main",
    merged_commit: str = "",
    base_commit: str = "",
    merged_branches: set[str] | None = None,
    require_merge_evidence: bool = True,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Check whether `branch` has commits not in `main_branch` authored after its merge."""
    clean_repo = (repo or "").strip()
    if not _repo_dir_ready(clean_repo, machine=machine, runner=runner):
        return {"detected": False, "reason": "repo_unavailable"}
    try:
        clean_branch = validate_merge_branch(branch)
        clean_main = validate_merge_branch(main_branch)
    except WorktreeError:
        return {"detected": False, "reason": "invalid_branch"}

    kw: dict[str, Any] = {"machine": machine, "cwd": clean_repo, "runner": runner}
    branch_ref = f"refs/heads/{clean_branch}"
    main_ref = f"refs/heads/{clean_main}"
    clean_merged = (merged_commit or "").strip()
    clean_base = (base_commit or "").strip()

    try:
        br_proc = _run_cmd(["git", "rev-parse", "--verify", "--quiet", branch_ref], **kw)
        if int(getattr(br_proc, "returncode", 1)) != 0:
            return {"detected": False, "reason": "branch_not_found"}
        branch_head = (getattr(br_proc, "stdout", "") or "").strip()
        if not branch_head:
            return {"detected": False, "reason": "branch_not_found"}
        if clean_merged and branch_head == clean_merged:
            return {"detected": False, "reason": "at_merged_commit", "branch_head": branch_head}

        main_proc = _run_cmd(["git", "rev-parse", "--verify", "--quiet", main_ref], **kw)
        if int(getattr(main_proc, "returncode", 1)) != 0:
            return {"detected": False, "reason": "main_branch_not_found"}

        anc_proc = _run_cmd(["git", "merge-base", "--is-ancestor", branch_ref, main_ref], **kw)
        if int(getattr(anc_proc, "returncode", 1)) == 0:
            return {"detected": False, "reason": "already_in_main", "branch_head": branch_head}

        ok, eff_merged, merge_ts, merged_tip, fail_reason = _resolve_merge_anchor(
            clean_repo,
            clean_branch,
            main_ref,
            branch_ref,
            clean_merged=clean_merged,
            clean_base=clean_base,
            require_merge_evidence=require_merge_evidence,
            machine=machine,
            runner=runner,
        )
        if not ok:
            return {"detected": False, "reason": fail_reason, "branch_head": branch_head}
        if eff_merged and branch_head == eff_merged:
            return {"detected": False, "reason": "at_merged_commit", "branch_head": branch_head}

        raw_shas = (
            _rev_list_unmerged(clean_repo, main_ref, branch_ref, machine=machine, runner=runner)
            if merged_tip
            else _cherry_unmerged(clean_repo, main_ref, branch_ref, machine=machine, runner=runner)
        )
        unmerged_shas = _filter_post_merge_candidates(
            clean_repo,
            raw_shas,
            clean_branch=clean_branch,
            main_ref=main_ref,
            merge_commit_ts=merge_ts,
            merged_tip=merged_tip,
            merged_branches=set(merged_branches or ()),
            machine=machine,
            runner=runner,
        )
    except (WorktreeError, RuntimeError, OSError) as exc:
        return {"detected": False, "reason": "git_error", "error": str(exc)}

    if not unmerged_shas:
        return {"detected": False, "reason": "no_unmerged_commits", "branch_head": branch_head}

    return {
        "detected": True,
        "repo": clean_repo,
        "branch": clean_branch,
        "main_branch": clean_main,
        "branch_head": branch_head,
        "merged_commit": eff_merged,
        "unmerged_commits": unmerged_shas,
        "count": len(unmerged_shas),
        "comment": format_unmerged_after_merge_comment(unmerged_shas),
    }


def reopen_bead_to_review(
    bd_client: Any,
    bead_id: str,
    *,
    comment: str,
    existing_labels: Sequence[str] | None = None,
) -> None:
    """Reopen a closed bead, set `stage:review`, and post `comment`."""
    if bd_client is None or not bead_id:
        return
    reopen_fn = getattr(bd_client, "reopen_issue", None)
    if callable(reopen_fn):
        try:
            reopen_fn(bead_id, reason=comment)
        except TypeError:
            reopen_fn(bead_id)

    labels_seq = existing_labels
    if labels_seq is None and callable(getattr(bd_client, "get_issue", None)):
        try:
            issue = bd_client.get_issue(bead_id, include_comments=False)
        except TypeError:
            issue = bd_client.get_issue(bead_id)
        if isinstance(issue, dict):
            labels_seq = issue.get("labels")

    _strip_stage_labels(bd_client, bead_id, labels=labels_seq, exclude=STAGE_REVIEW, ignore_errors=True)
    present = {str(lbl).strip() for lbl in (labels_seq or ()) if str(lbl).strip()}
    if STAGE_REVIEW not in present and callable(getattr(bd_client, "add_label", None)):
        bd_client.add_label(bead_id, STAGE_REVIEW)

    if comment and callable(getattr(bd_client, "add_comment", None)):
        bd_client.add_comment(bead_id, comment)


def _current_branch_for_bead(
    repo: str,
    bead_id: str,
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> str:
    if not _repo_dir_ready(repo, machine=machine, runner=runner):
        return ""
    try:
        proc = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], machine=machine, cwd=repo, runner=runner)
    except (WorktreeError, RuntimeError, OSError):
        return ""
    if int(getattr(proc, "returncode", 1)) != 0:
        return ""
    cur = (getattr(proc, "stdout", "") or "").strip()
    if cur.startswith("bead/") and infer_bead_id_from_branch(cur) == bead_id:
        return cur
    return ""


def inspect_closed_bead_for_complete(
    *,
    bead_id: str,
    hub_client: Any,
    target_run: dict[str, Any] | None = None,
    env_run: dict[str, Any] | None = None,
    cfg: Any = None,
    id_ctx: IdentityContext | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Inspect a closed bead on `team complete` for unmerged commits pushed after merge."""
    candidates: list[dict[str, Any]] = []
    if target_run is not None:
        candidates.append(target_run)
    if env_run is not None and env_run is not target_run and str(env_run.get("bead_id") or "").strip() == bead_id:
        candidates.append(env_run)

    list_runs = getattr(hub_client, "list_runs", None)
    if callable(list_runs):
        try:
            for r in list_runs(bead_id=bead_id, limit=20) or ():
                if (
                    isinstance(r, dict)
                    and str(r.get("bead_id") or "").strip() == bead_id
                    and not any(str(c.get("id") or "") == str(r.get("id") or "") for c in candidates)
                ):
                    candidates.append(r)
        except Exception:
            pass

    merged_mq_items: list[dict[str, Any]] = []
    list_mq = getattr(hub_client, "list_merge_queue", None)
    if callable(list_mq):
        try:
            for it in list_mq(bead_id=bead_id, status="merged", limit=10) or ():
                if isinstance(it, dict):
                    merged_mq_items.append(it)
        except Exception:
            pass

    branch_run = next((r for r in candidates if str(r.get("branch") or "").strip()), None)
    notify_run = next((r for r in candidates if str(r.get("lead_addr") or "").strip()), None) or branch_run
    if notify_run is None and candidates:
        notify_run = candidates[0]

    matched_mq = None
    if merged_mq_items:
        run_branch = str((branch_run or {}).get("branch") or "").strip()
        if run_branch:
            matched_mq = next((it for it in merged_mq_items if str(it.get("branch") or "").strip() == run_branch), None)
        if matched_mq is None:
            matched_mq = merged_mq_items[0]

    eff_repo = str(
        (branch_run or {}).get("repo") or (matched_mq or {}).get("repo") or os.environ.get("TEAM_REPO") or ""
    ).strip()
    eff_branch = str((branch_run or {}).get("branch") or (matched_mq or {}).get("branch") or "").strip()
    eff_machine = str((branch_run or {}).get("machine") or (matched_mq or {}).get("machine") or "").strip()
    eff_base_branch = str((matched_mq or {}).get("base_branch") or (branch_run or {}).get("base_branch") or "").strip()
    if eff_base_branch == "HEAD":
        eff_base_branch = ""
    eff_base_commit = str((branch_run or {}).get("base_commit") or "").strip()
    eff_merged_commit = str((matched_mq or {}).get("merge_commit") or "").strip()

    if not eff_branch:
        probe_dir = os.getcwd()
        cur_br = _current_branch_for_bead(probe_dir, bead_id, runner=cmd_runner)
        if not cur_br and eff_repo and eff_repo != probe_dir:
            cur_br = _current_branch_for_bead(eff_repo, bead_id, runner=cmd_runner)
        if cur_br:
            if not eff_repo:
                eff_repo = probe_dir
            eff_branch = cur_br

    if not eff_repo or not eff_branch:
        return None, notify_run, eff_branch

    reachable, hc_on = _resolve_machine_route(
        eff_machine,
        identity_ctx=id_ctx,
        has_runner=(cmd_runner is not None or hc_runner is not None),
    )
    if not reachable:
        return None, notify_run, eff_branch

    eff_runner = cmd_runner if hc_on is None else (cmd_runner or hc_runner)
    main_branch = resolve_repo_main_branch(
        eff_repo,
        cfg=cfg,
        hub_client=hub_client,
        default_branch=eff_base_branch or "main",
    )
    detection = detect_unmerged_commits_after_merge(
        eff_repo,
        eff_branch,
        main_branch=main_branch,
        merged_commit=eff_merged_commit,
        base_commit=eff_base_commit,
        require_merge_evidence=False,
        machine=hc_on,
        runner=eff_runner,
    )
    if not detection.get("detected"):
        return None, notify_run, eff_branch
    return detection, notify_run, eff_branch


def handle_closed_bead_on_complete(
    *,
    issue: Any,
    bead_id: str,
    note: str | None,
    gate_info: dict[str, Any],
    existing_labels: set[str],
    hub_client: Any,
    bd_client: Any,
    target_run: dict[str, Any] | None = None,
    env_run: dict[str, Any] | None = None,
    cfg: Any = None,
    id_ctx: IdentityContext | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """If `issue` is closed and has unmerged commits after merge, reopen to `stage:review`."""
    if not isinstance(issue, dict) or str(issue.get("status") or "").strip().lower() != "closed":
        return None, None, ""
    detection, fallback_run, branch = inspect_closed_bead_for_complete(
        bead_id=bead_id,
        hub_client=hub_client,
        target_run=target_run,
        env_run=env_run,
        cfg=cfg,
        id_ctx=id_ctx,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
    )
    if detection is None:
        return None, fallback_run, branch
    comment_parts = [
        part
        for part in (
            (note or "").strip(),
            str(detection["comment"]),
            str(gate_info.get("reason") or "") if gate_info.get("downgraded") else "",
        )
        if part
    ]
    reopen_bead_to_review(
        bd_client,
        bead_id,
        comment="\n\n".join(comment_parts),
        existing_labels=existing_labels,
    )
    return detection, fallback_run, branch
