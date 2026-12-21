"""Reconciler scan for closed beads with unmerged post-merge commits on bead/* branches."""

from __future__ import annotations

import logging
from typing import Any

from herdr_team._post_merge_check import (
    _resolve_machine_route,
    detect_unmerged_commits_after_merge,
    list_unmerged_bead_branches,
)
from herdr_team._repo_knowledge_git import resolve_repo_main_branch
from herdr_team._worktree_probe import normalize_worktree_path
from herdr_team.ci_loop import infer_bead_id_from_branch
from herdr_team.core.time import _parse_iso, _utc_iso
from herdr_team.herdr import HcRunner
from herdr_team.hub._bd_ops import get_issue_with_comments, list_issues_filtered
from herdr_team.hub._reconciler_watchdog_helpers import (
    ReconcileTick,
    _prepare_human_watchdog_notice,
    _prepare_lead_watchdog_notice,
)
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityContext,
    InvalidIdentityError,
    is_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex

logger = logging.getLogger(__name__)

DEFAULT_POST_MERGE_SCAN_INTERVAL_SEC = 600.0
_POST_MERGE_SCAN_SETTING_KEY = "last_post_merge_scan_at"


def _fetch_closed_issues_for_candidates(
    bd_client: Any,
    candidate_bead_ids: set[str],
    *,
    errors: list[str],
) -> dict[str, dict[str, Any]]:
    """Return `{bead_id: issue_dict}` for candidate IDs whose current status is `'closed'`."""
    if not candidate_bead_ids or bd_client is None:
        return {}

    closed_from_list: dict[str, dict[str, Any]] = {}
    used_list = False
    if callable(getattr(bd_client, "list_issues", None)):
        used_list = True
        try:
            items = list_issues_filtered(bd_client, all_issues=True, status="closed", limit=500)
            for item in items or ():
                bid = str(item.get("id") or "").strip()
                if bid in candidate_bead_ids and str(item.get("status") or "").strip().lower() == "closed":
                    closed_from_list[bid] = item
        except Exception as exc:
            errors.append(f"post_merge_bd_list:{exc}")
            used_list = False

    target_ids = set(closed_from_list.keys()) if used_list else set(candidate_bead_ids)
    if not target_ids:
        return {}

    out: dict[str, dict[str, Any]] = {}
    if callable(getattr(bd_client, "get_issue", None)):
        for bid in sorted(target_ids):
            try:
                issue = get_issue_with_comments(bd_client, bid)
            except Exception as exc:
                logger.debug("post-merge get_issue failed for %s: %s", bid, exc)
                continue
            if isinstance(issue, dict) and str(issue.get("status") or "").strip().lower() == "closed":
                out[bid] = issue
        return out

    return closed_from_list


def _issue_already_noted(issue: dict[str, Any], comment: str) -> bool:
    for c in issue.get("comments") or ():
        text = str(c.get("text") or c.get("body") or "" if isinstance(c, dict) else c)
        if comment in text:
            return True
    return False


def _issue_project(issue: dict[str, Any]) -> str:
    for lbl in issue.get("labels") or ():
        s = str(lbl or "").strip()
        if s.startswith("project:"):
            return s.split(":", 1)[1].strip()
    return ""


def _build_post_merge_lead_notice(
    store: HubStore,
    *,
    bead_id: str,
    body_text: str,
    matched_run: dict[str, Any] | None,
    matched_mq: dict[str, Any] | None,
    project: str,
    norm_repo: str,
    recent_runs: list[dict[str, Any]],
    all_active_runs: list[dict[str, Any]],
    hub_machine: str,
    local_machine: str,
    index: TerminalIndex,
    identity_ctx: IdentityContext | None,
) -> dict[str, Any] | None:
    lead_run = matched_run
    if lead_run is None or not str(lead_run.get("lead_addr") or "").strip():
        mq_lead = str((matched_mq or {}).get("lead_addr") or "").strip()
        if mq_lead:
            lead_run = {
                "id": str((matched_mq or {}).get("run_id") or ""),
                "bead_id": bead_id,
                "agent": str((matched_mq or {}).get("agent") or "worker"),
                "project": project or str((matched_mq or {}).get("project") or ""),
                "machine": str((matched_mq or {}).get("machine") or hub_machine),
                "terminal": str((matched_mq or {}).get("terminal") or ""),
                "lead_addr": mq_lead,
            }
        else:

            def _pick_lead_from_run(r: dict[str, Any], r_proj: str) -> dict[str, Any] | None:
                if str(r.get("lead_addr") or "").strip():
                    return {
                        "id": "",
                        "bead_id": bead_id,
                        "agent": "watchdog",
                        "project": project or r_proj,
                        "machine": str(r.get("machine") or hub_machine),
                        "terminal": "",
                        "lead_addr": str(r["lead_addr"]),
                    }
                if str(r.get("agent") or "").strip() == "lead" and str(r.get("terminal") or "").strip():
                    return {
                        "id": "",
                        "bead_id": bead_id,
                        "agent": "watchdog",
                        "project": project or r_proj,
                        "machine": str(r.get("machine") or hub_machine),
                        "terminal": "",
                        "lead_addr": str(r["terminal"]),
                    }
                return None

            # Pass 1: when project is set, strictly require matching project (preferring same repo).
            # Pass 2: fall back to repo match only when project is unset or the candidate run has no project.
            for pool in (all_active_runs, recent_runs):
                if project:
                    same_proj_repo: list[dict[str, Any]] = []
                    same_proj_any: list[dict[str, Any]] = []
                    untagged_same_repo: list[dict[str, Any]] = []
                    for r in pool:
                        r_proj = str(r.get("project") or "").strip()
                        r_repo = normalize_worktree_path(str(r.get("repo") or ""))
                        if r_proj == project:
                            if norm_repo and r_repo == norm_repo:
                                same_proj_repo.append(r)
                            else:
                                same_proj_any.append(r)
                        elif not r_proj and norm_repo and r_repo == norm_repo:
                            untagged_same_repo.append(r)
                    ordered = [*same_proj_repo, *same_proj_any, *untagged_same_repo]
                else:
                    ordered = [
                        r for r in pool if norm_repo and normalize_worktree_path(str(r.get("repo") or "")) == norm_repo
                    ]
                for r in ordered:
                    cand_lead = _pick_lead_from_run(r, str(r.get("project") or "").strip())
                    if cand_lead is not None:
                        lead_run = cand_lead
                        break
                if lead_run is not None and str(lead_run.get("lead_addr") or "").strip():
                    break

    if lead_run is None:
        return None
    raw_lead = str(lead_run.get("lead_addr") or "").strip()
    if not raw_lead:
        return None
    if raw_lead == HUMAN_SENTINEL:
        return _prepare_human_watchdog_notice(lead_run, body_text, index=index)

    notice = _prepare_lead_watchdog_notice(
        store,
        lead_run,
        body_text,
        hub_machine=hub_machine,
        local_machine=local_machine,
        index=index,
        active_runs=all_active_runs,
    )
    if notice is None:
        return None
    to_addr = str(notice.get("to_addr") or "").strip()
    if getattr(store, "strict_identity", False) and to_addr != HUMAN_SENTINEL and not is_canonical_terminal(to_addr):
        if identity_ctx is not None:
            try:
                to_addr = identity_ctx.normalize_terminal(to_addr, allow_empty=True)
            except InvalidIdentityError:
                to_addr = ""
        else:
            to_addr = ""
        if not to_addr:
            return None
        notice["to_addr"] = to_addr
    return notice


def _collect_repo_and_bead_indexes(
    store: HubStore,
    *,
    hub_machine: str,
    repo_main_branches: dict[str, str],
) -> dict[str, Any]:
    recent_runs = store.list_runs(limit=500)
    merged_mq = store.list_merge_queue(status="merged", limit=200)

    repo_machines: dict[tuple[str, str], tuple[str, str]] = {}
    runs_by_bead_branch: dict[tuple[str, str, str], dict[str, Any]] = {}
    runs_by_bead: dict[str, list[dict[str, Any]]] = {}
    bead_by_repo_branch: dict[tuple[str, str], str] = {}
    mq_by_bead_branch: dict[tuple[str, str, str], dict[str, Any]] = {}
    mq_by_bead: dict[str, list[dict[str, Any]]] = {}
    merged_branches_by_repo: dict[str, set[str]] = {}

    for run in recent_runs:
        repo = str(run.get("repo") or "").strip()
        if not repo:
            continue
        norm_repo = normalize_worktree_path(repo)
        mach = str(run.get("machine") or hub_machine or "local").strip()
        base_br = str(run.get("base_branch") or "").strip()
        if base_br == "HEAD":
            base_br = ""
        if (norm_repo, mach) not in repo_machines or (not repo_machines[(norm_repo, mach)][1] and base_br):
            repo_machines[(norm_repo, mach)] = (repo, base_br)
        bid = str(run.get("bead_id") or "").strip()
        br = str(run.get("branch") or "").strip()
        if bid and br:
            runs_by_bead_branch.setdefault((bid, norm_repo, br), run)
            runs_by_bead.setdefault(bid, []).append(run)
            bead_by_repo_branch.setdefault((norm_repo, br), bid)

    for item in merged_mq:
        repo = str(item.get("repo") or "").strip()
        if not repo:
            continue
        norm_repo = normalize_worktree_path(repo)
        mach = str(item.get("machine") or hub_machine or "local").strip()
        base_br = str(item.get("base_branch") or "").strip()
        if (norm_repo, mach) not in repo_machines:
            repo_machines[(norm_repo, mach)] = (repo, base_br)
        bid = str(item.get("bead_id") or "").strip()
        br = str(item.get("branch") or "").strip()
        if br:
            merged_branches_by_repo.setdefault(norm_repo, set()).add(br)
        if bid and br:
            mq_by_bead_branch.setdefault((bid, norm_repo, br), item)
            mq_by_bead.setdefault(bid, []).append(item)
            bead_by_repo_branch.setdefault((norm_repo, br), bid)

    for raw_key, mb_name in (repo_main_branches or {}).items():
        if raw_key == "default" or not str(raw_key).strip():
            continue
        norm_repo = normalize_worktree_path(raw_key)
        if not any(nr == norm_repo for nr, _ in repo_machines):
            repo_machines[(norm_repo, hub_machine or "local")] = (raw_key, str(mb_name or "").strip())

    return {
        "recent_runs": recent_runs,
        "repo_machines": repo_machines,
        "runs_by_bead_branch": runs_by_bead_branch,
        "runs_by_bead": runs_by_bead,
        "bead_by_repo_branch": bead_by_repo_branch,
        "mq_by_bead_branch": mq_by_bead_branch,
        "mq_by_bead": mq_by_bead,
        "merged_branches_by_repo": merged_branches_by_repo,
    }


def _collect_unmerged_candidates(
    tick: ReconcileTick,
    indexes: dict[str, Any],
    *,
    cmd_runner: HcRunner | None,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    local_mach_aliases = {"", "local", tick.hub_machine, tick.local_machine}
    if tick.identity_ctx is not None:
        local_mach_aliases.add(tick.identity_ctx.own_machine)

    for (norm_repo, mach), (raw_repo, sample_base) in indexes["repo_machines"].items():
        if mach not in local_mach_aliases and mach not in tick.reconcilable_machines:
            continue
        reachable, hc_on = _resolve_machine_route(
            mach,
            hub_machine=tick.hub_machine,
            identity_ctx=tick.identity_ctx,
            has_runner=(cmd_runner is not None or tick.hc_runner is not None),
        )
        if not reachable:
            continue
        eff_runner = cmd_runner if hc_on is None else (cmd_runner or tick.hc_runner)
        if hc_on is not None and eff_runner is None:
            continue

        default_main = sample_base if (sample_base and sample_base != "HEAD") else "main"
        main_branch = resolve_repo_main_branch(
            raw_repo,
            repo_main_branches=tick.repo_main_branches,
            default_branch=default_main,
        )
        for br, _head_sha in list_unmerged_bead_branches(
            raw_repo,
            main_branch=main_branch,
            machine=hc_on,
            runner=eff_runner,
        ):
            bid = indexes["bead_by_repo_branch"].get((norm_repo, br)) or infer_bead_id_from_branch(br)
            if not bid:
                continue
            candidates.append(
                {
                    "bead_id": bid,
                    "repo": raw_repo,
                    "norm_repo": norm_repo,
                    "hc_on": hc_on,
                    "runner": eff_runner,
                    "branch": br,
                    "default_main": default_main,
                }
            )
    return candidates


def reconcile_closed_beads_post_merge(
    tick: ReconcileTick,
    *,
    post_merge_interval_sec: float = DEFAULT_POST_MERGE_SCAN_INTERVAL_SEC,
) -> list[dict[str, Any]]:
    """Comment and notify lead when a closed bead has post-merge commits on a `bead/*` branch.

    Runs at most once every `post_merge_interval_sec` (default 10 min) and does not auto-reopen.
    """
    bd_client = tick.bd_client
    if bd_client is None or (
        not callable(getattr(bd_client, "list_issues", None)) and not callable(getattr(bd_client, "get_issue", None))
    ):
        return []

    raw_last_scan = tick.store.get_setting(_POST_MERGE_SCAN_SETTING_KEY)
    if post_merge_interval_sec > 0 and raw_last_scan:
        try:
            if (tick.now_dt - _parse_iso(raw_last_scan)).total_seconds() < post_merge_interval_sec:
                return []
        except ValueError:
            pass
    tick.store.set_setting(_POST_MERGE_SCAN_SETTING_KEY, _utc_iso(tick.now_dt), bump_revision=False)

    indexes = _collect_repo_and_bead_indexes(
        tick.store,
        hub_machine=tick.hub_machine,
        repo_main_branches=tick.repo_main_branches,
    )
    if not indexes["repo_machines"]:
        return []

    candidates = _collect_unmerged_candidates(tick, indexes, cmd_runner=tick.cmd_runner)
    if not candidates:
        return []

    closed_issues = _fetch_closed_issues_for_candidates(
        bd_client,
        {c["bead_id"] for c in candidates},
        errors=tick.errors,
    )
    if not closed_issues:
        return []

    warnings: list[dict[str, Any]] = []
    warned_beads: set[str] = set()
    for cand in candidates:
        bid = cand["bead_id"]
        if bid in warned_beads or bid not in closed_issues:
            continue
        issue = closed_issues[bid]
        norm_repo = cand["norm_repo"]
        br = cand["branch"]

        matched_run = indexes["runs_by_bead_branch"].get((bid, norm_repo, br)) or next(
            (
                r
                for r in indexes["runs_by_bead"].get(bid, ())
                if normalize_worktree_path(str(r.get("repo") or "")) == norm_repo
            ),
            None,
        )
        matched_mq = indexes["mq_by_bead_branch"].get((bid, norm_repo, br)) or next(
            (
                it
                for it in indexes["mq_by_bead"].get(bid, ())
                if normalize_worktree_path(str(it.get("repo") or "")) == norm_repo
            ),
            None,
        )
        cand_base = str((matched_mq or {}).get("base_branch") or (matched_run or {}).get("base_branch") or "").strip()
        if cand_base == "HEAD":
            cand_base = ""
        eff_main = resolve_repo_main_branch(
            cand["repo"],
            repo_main_branches=tick.repo_main_branches,
            default_branch=cand_base or cand["default_main"],
        )
        detection = detect_unmerged_commits_after_merge(
            cand["repo"],
            br,
            main_branch=eff_main,
            merged_commit=str((matched_mq or {}).get("merge_commit") or "").strip(),
            base_commit=str((matched_run or {}).get("base_commit") or "").strip(),
            merged_branches=indexes["merged_branches_by_repo"].get(norm_repo),
            require_merge_evidence=True,
            machine=cand["hc_on"],
            runner=cand["runner"],
        )
        if not detection.get("detected"):
            continue
        comment = str(detection["comment"])
        if _issue_already_noted(issue, comment):
            continue

        if callable(getattr(bd_client, "add_comment", None)):
            try:
                bd_client.add_comment(bid, comment)
            except Exception as exc:
                tick.errors.append(f"post_merge:{bid}: {exc}")
                continue

        warned_beads.add(bid)
        eff_project = _issue_project(issue) or str((matched_run or {}).get("project") or "").strip()
        body_text = (
            f"Watchdog: closed bead {bid} ({br}) has {comment} (not in {eff_main}); please review and reopen if needed."
        )
        msg_id = ""
        notice_kwargs = _build_post_merge_lead_notice(
            tick.store,
            bead_id=bid,
            body_text=body_text,
            matched_run=matched_run,
            matched_mq=matched_mq,
            project=eff_project,
            norm_repo=norm_repo,
            recent_runs=indexes["recent_runs"],
            all_active_runs=tick.all_active_runs,
            hub_machine=tick.hub_machine,
            local_machine=tick.local_machine,
            index=tick.index,
            identity_ctx=tick.identity_ctx,
        )
        if notice_kwargs is not None:
            try:
                msg = tick.store.post_message(**notice_kwargs)
                msg_id = str(msg["id"])
                tick.watchdog_alerts.append(
                    {
                        "type": "unmerged_after_merge",
                        "bead_id": bid,
                        "branch": br,
                        "main_branch": eff_main,
                        "unmerged_commits": detection["unmerged_commits"],
                        "message_id": msg_id,
                    }
                )
            except Exception as exc:
                tick.errors.append(f"post_merge_notify:{bid}: {exc}")

        warnings.append({**detection, "bead_id": bid, "message_id": msg_id})

    return warnings
