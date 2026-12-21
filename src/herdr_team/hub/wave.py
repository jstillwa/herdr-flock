"""Wave automation runner over `bd ready` with verification-gated merges."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from herdr_team._dispatch_cmds import build_temp_spawn_cmd
from herdr_team._worktree_merge import (
    execute_git_merge,
    inspect_repo_merge_state,
    validate_merge_branch,
)
from herdr_team._worktree_probe import WorktreeError
from herdr_team._worktree_removal import _parse_porcelain_path
from herdr_team.core.identifiers import validate_bead_id
from herdr_team.core.stage_labels import is_reserved_stage_label
from herdr_team.core.stage_labels import (
    strip_stage_labels as _strip_stage_labels,
)
from herdr_team.dispatch import _resolve_dispatch_cli_machine
from herdr_team.handoffs import is_passing_verification
from herdr_team.herdr import HcRunner
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    IdentityUnresolvedError,
    is_canonical_machine,
    resolve_observer_machine_route,
)
from herdr_team.worktrees import inspect_worktree_status, is_missing_worktree_message


def build_wave_child_spawn_cmd(
    agent: str,
    bead_id: str,
    *,
    prompt: str = "",
    machine: str = "",
    repo: str = "",
    project: str = "",
    no_worktree: bool = False,
    bypass_permissions: bool = False,
) -> list[str]:
    """Build `team spawn` argv for dispatching a wave child bead."""
    clean_bead = validate_bead_id(bead_id)
    return build_temp_spawn_cmd(
        agent,
        prompt,
        bead_id=clean_bead,
        machine=machine,
        repo=repo,
        project=project,
        no_worktree=no_worktree,
        bypass_permissions=bypass_permissions,
    )


def dispatch_wave_child(
    target_spec: dict[str, Any],
    *,
    agent: str,
    bead_id: str,
    project: str = "",
    team_cli_runner: Callable[[list[str]], Any],
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
) -> dict[str, Any]:
    """Dispatch a ready child bead of a wave automation via `team spawn`."""
    if str(target_spec.get("identity_state") or "canonical") == "unresolved":
        raise IdentityUnresolvedError("Target has unresolved identity and cannot be dispatched before repair")
    prompt = str(target_spec.get("prompt") or "").strip()
    machine = _resolve_dispatch_cli_machine(
        str(target_spec.get("machine") or ""),
        identity_ctx=identity_ctx,
        strict_identity=strict_identity,
    )
    repo = str(target_spec.get("repo") or "").strip()
    eff_project = (project or "").strip() or str(target_spec.get("project") or "").strip()
    bypass = bool(target_spec.get("bypass_permissions", False))
    no_worktree = bool(target_spec.get("no_worktree", False))

    cli_args = build_wave_child_spawn_cmd(
        agent,
        bead_id,
        prompt=prompt,
        machine=machine,
        repo=repo,
        project=eff_project,
        no_worktree=no_worktree,
        bypass_permissions=bypass,
    )
    res = team_cli_runner(cli_args)
    run_obj = res.get("run") or {}
    run_id = str(run_obj.get("id") or res.get("run_id") or "")
    terminal = str(res.get("terminal") or run_obj.get("terminal") or "")
    out_bead = str(run_obj.get("bead_id") or res.get("bead_id") or bead_id)
    summary = f"Spawned {agent} for {out_bead}" + (f" ({terminal})" if terminal else "")
    return {
        "run_id": run_id,
        "terminal": terminal,
        "bead_id": out_bead,
        "agent": agent,
        "summary": summary,
    }


def is_epic_child(issue: Mapping[str, Any], epic_id: str) -> bool:
    """Return True if `issue` is a direct child of `epic_id` by parent_id or dotted ID."""
    clean_epic = (epic_id or "").strip()
    cid = str(issue.get("id") or "").strip()
    if not clean_epic or not cid or cid == clean_epic:
        return False
    parent_val = str(issue.get("parent_id") or issue.get("parent") or "").strip()
    if parent_val:
        return parent_val == clean_epic
    return "." in cid and cid.rsplit(".", 1)[0] == clean_epic


def list_epic_children(bd_client: Any, epic_id: str) -> list[dict[str, Any]]:
    """Fetch all direct children of `epic_id` from `bd_client`."""
    list_issues = getattr(bd_client, "list_issues", None)
    if not callable(list_issues):
        return []
    try:
        items = list_issues(all_issues=True, limit=500)
    except TypeError:
        try:
            items = list_issues(all_issues=True)
        except TypeError:
            items = list_issues()
    return [dict(item) for item in (items or ()) if isinstance(item, Mapping) and is_epic_child(item, epic_id)]


def list_ready_items(bd_client: Any) -> list[dict[str, Any]]:
    """Fetch ready issues from `bd_client`."""
    list_ready = getattr(bd_client, "list_ready", None)
    if not callable(list_ready):
        return []
    try:
        items = list_ready(limit=200)
    except TypeError:
        items = list_ready()
    return [dict(item) for item in (items or ()) if isinstance(item, Mapping)]


def resolve_wave_child_agent(child: Mapping[str, Any], automation: Mapping[str, Any]) -> str:
    """Resolve target agent slug from child `agent:*` label, `assignee`, or automation fallback."""
    for lbl in child.get("labels") or ():
        s = str(lbl or "").strip()
        if s.startswith("agent:"):
            slug = s.split(":", 1)[1].strip()
            if slug:
                return slug
    assignee = str(child.get("assignee") or "").strip()
    if assignee:
        return assignee
    fallback = str(automation.get("agent") or "").strip()
    if fallback:
        return fallback
    raise RuntimeError(f"No agent resolved for wave child '{child.get('id', '')}'")


def resolve_wave_child_project(child: Mapping[str, Any], automation: Mapping[str, Any]) -> str:
    """Resolve project slug from automation or child `project:*` label."""
    auto_proj = str(automation.get("project") or "").strip()
    if auto_proj:
        return auto_proj
    for lbl in child.get("labels") or ():
        s = str(lbl or "").strip()
        if s.startswith("project:"):
            slug = s.split(":", 1)[1].strip()
            if slug:
                return slug
    return ""


def _format_gate_reason(verification: Any) -> str:
    if not isinstance(verification, dict):
        return "Verification required before merge (no passing handoff recorded)."
    cmd = str(verification.get("cmd") or "").strip()
    ec = verification.get("exit_code")
    if cmd and ec is not None:
        return f"Verification command '{cmd}' failed (exit_code={ec}); merge gated."
    return "Verification required before merge (missing cmd or exit_code=0); merge gated."


def check_run_passing_verification(
    store: HubStore,
    *,
    bead_id: str,
    run: Mapping[str, Any],
) -> tuple[bool, str, dict[str, Any] | None]:
    """Verify that `run` (or latest handoff with no newer run) has passing verification."""
    prior = store.list_handoffs(bead_id=bead_id, limit=20)
    if not prior:
        return False, "Verification required before merge (no passing handoff recorded).", None

    run_id = str(run.get("id") or "").strip()
    if run_id:
        for item in prior:
            if str(item.get("run_id") or "").strip() == run_id:
                ver = item.get("verification")
                if is_passing_verification(ver):
                    return True, "", item
                return False, _format_gate_reason(ver), item
        return False, "Verification required before merge (no handoff for completed run).", None

    latest = prior[0]
    ver = latest.get("verification")
    if is_passing_verification(ver):
        return True, "", latest
    return False, _format_gate_reason(ver), latest


def _latest_run_for_bead(store: HubStore, bead_id: str) -> dict[str, Any] | None:
    runs = store.list_runs(bead_id=bead_id, limit=20)
    return runs[0] if runs else None


def _available_wave_slots(
    store: HubStore,
    automation: Mapping[str, Any],
    epic_child_ids: set[str],
) -> int:
    hub_max = max(1, int(store.read_runtime_settings().max_concurrent_runs))
    active_runs = store.list_active_runs()
    active_temp = sum(1 for r in active_runs if r.get("is_temp", True))
    avail = max(0, hub_max - active_temp)
    raw_auto_max = automation.get("max_concurrent_runs")
    if raw_auto_max is not None:
        auto_max = max(1, int(raw_auto_max))
        epic_active = sum(1 for r in active_runs if str(r.get("bead_id") or "").strip() in epic_child_ids)
        avail = min(avail, max(0, auto_max - epic_active))
    return avail


def _is_ready_child_spawnable(
    child: Mapping[str, Any],
    *,
    active_bead_ids: set[str],
    latest_runs_by_bead: Mapping[str, Mapping[str, Any]],
) -> bool:
    cid = str(child.get("id") or "").strip()
    if not cid or cid in active_bead_ids:
        return False
    status = str(child.get("status") or "open").strip().lower()
    if status in ("closed", "in_progress", "blocked"):
        return False
    for lbl in child.get("labels") or ():
        if is_reserved_stage_label(str(lbl or "")):
            return False
    latest = latest_runs_by_bead.get(cid)
    if latest is not None:
        lst = str(latest.get("status") or "").strip().lower()
        lout = str(latest.get("outcome") or "").strip().lower()
        if lst in ("starting", "running", "launch_stalled", "exited_unreported"):
            return False
        if lst == "completed" and lout in ("review", "needs-human", "failed"):
            return False
    return True


def _resolve_run_hc_route(
    run: Mapping[str, Any],
    *,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
) -> str | None:
    run_mach = str(run.get("machine") or "").strip()
    if not run_mach or run_mach == "local":
        return None
    if identity_ctx is not None:
        _, hc_on = resolve_observer_machine_route(run_mach, identity_ctx)
        return hc_on
    if is_canonical_machine(run_mach):
        if hub_machine and run_mach == hub_machine:
            return None
        raise IdentityError(f"Cannot route canonical machine '{run_mach}' without identity context")
    return run_mach


def _close_merged_child(
    bd_client: Any,
    *,
    bead_id: str,
    child: Mapping[str, Any],
    branch: str,
) -> None:
    if str(child.get("status") or "").strip().lower() != "closed":
        close_fn = getattr(bd_client, "close_issue", None)
        if callable(close_fn):
            try:
                close_fn(bead_id, reason=f"Merged verified branch {branch}")
            except TypeError:
                close_fn(bead_id)
    _strip_stage_labels(
        bd_client,
        bead_id,
        labels=child.get("labels"),
        ignore_errors=True,
    )


def _evaluate_completed_child_merge(
    store: HubStore,
    *,
    bd_client: Any,
    child: Mapping[str, Any],
    run: Mapping[str, Any],
    auto_merge: bool,
    merge_into: str,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
    cmd_runner: HcRunner | None,
    merge_runner: Callable[..., dict[str, Any]] | None,
) -> tuple[str, dict[str, Any]]:
    bead_id = str(child.get("id") or "").strip()
    run_id = str(run.get("id") or "").strip()
    branch = str(run.get("branch") or "").strip()
    repo = str(run.get("repo") or "").strip()

    passed, reason, handoff = check_run_passing_verification(
        store,
        bead_id=bead_id,
        run=run,
    )
    if not passed:
        return "gated", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "reason": reason}

    if not auto_merge:
        return "ready_to_merge", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "merge_into": merge_into,
            "status": "ready to merge",
        }

    try:
        clean_into = validate_merge_branch(merge_into)
    except WorktreeError:
        return "error", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "error": "wrong_target_branch",
            "detail": f"Invalid or missing merge_into branch '{merge_into}'.",
        }

    if merge_runner is not None:
        res = merge_runner(run=dict(run), bead=dict(child), handoff=handoff, merge_into=clean_into)
        if not res.get("ok"):
            return "error", {
                "bead_id": bead_id,
                "run_id": run_id,
                "branch": branch,
                "error": str(res.get("error") or "merge_failed"),
            }
        _close_merged_child(bd_client, bead_id=bead_id, child=child, branch=branch)
        return "merged", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "into_branch": clean_into,
            "already_merged": bool(res.get("already_merged", False)),
            "merge_commit": str(res.get("merge_commit") or ""),
        }

    try:
        hc_on = _resolve_run_hc_route(run, hub_machine=hub_machine, identity_ctx=identity_ctx)
    except (IdentityError, WorktreeError, ValueError) as exc:
        return "error", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "error": str(exc)}

    base_commit = str(run.get("base_commit") or "").strip()
    try:
        repo_state = inspect_repo_merge_state(
            repo,
            branch,
            base_commit=base_commit,
            machine=hc_on,
            runner=cmd_runner,
        )
    except WorktreeError as exc:
        return "error", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "error": str(exc)}

    into_branch = str(repo_state.get("into_branch") or "HEAD")
    if repo_state.get("detached_head"):
        return "error", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "error": "wrong_target_branch",
            "detail": f"Repository '{repo}' is in detached HEAD state, expected '{clean_into}'.",
        }
    if into_branch != clean_into:
        return "error", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "error": "wrong_target_branch",
            "into_branch": into_branch,
            "expected_branch": clean_into,
            "detail": f"Repository '{repo}' is on '{into_branch}', expected '{clean_into}'.",
        }

    if repo_state.get("already_merged"):
        _close_merged_child(bd_client, bead_id=bead_id, child=child, branch=branch)
        return "merged", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "into_branch": clean_into,
            "already_merged": True,
            "merge_commit": "",
        }

    if not repo_state.get("branch_exists"):
        return "error", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "error": "branch_not_found"}
    if repo_state.get("dirty_repo"):
        return "error", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "error": "dirty_repo"}
    if repo_state.get("has_conflicts"):
        return "error", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "error": "merge_conflict",
            "conflict_files": list(repo_state.get("conflict_files") or []),
        }

    worktree = str(run.get("worktree") or "").strip()
    if worktree and run.get("worktree_kept", True):
        try:
            wt_status = inspect_worktree_status(worktree, base_commit, machine=hc_on, runner=cmd_runner)
            dirty_wt = [
                p
                for line in (wt_status.get("status_porcelain") or "").splitlines()
                if (p := _parse_porcelain_path(line))
            ]
            if dirty_wt:
                return "error", {
                    "bead_id": bead_id,
                    "run_id": run_id,
                    "branch": branch,
                    "error": f"dirty_worktree ({len(dirty_wt)} file(s))",
                }
        except WorktreeError as exc:
            if not is_missing_worktree_message(str(exc)):
                return "error", {"bead_id": bead_id, "run_id": run_id, "branch": branch, "error": str(exc)}

    merge_res = execute_git_merge(repo, branch, machine=hc_on, runner=cmd_runner)
    if not merge_res.get("ok"):
        return "error", {
            "bead_id": bead_id,
            "run_id": run_id,
            "branch": branch,
            "error": str(merge_res.get("error") or "merge_failed"),
        }

    _close_merged_child(bd_client, bead_id=bead_id, child=child, branch=branch)
    return "merged", {
        "bead_id": bead_id,
        "run_id": run_id,
        "branch": branch,
        "into_branch": clean_into,
        "already_merged": False,
        "merge_commit": str(merge_res.get("merge_commit") or ""),
    }


def wave_has_pending_work(
    store: HubStore,
    automation: Mapping[str, Any],
    *,
    bd_client: Any,
    seen_state: dict[str, dict[str, tuple[str, str, str]]] | None = None,
) -> bool:
    """Return True if a background wave automation has spawnable work or unexamined completed runs."""
    if bd_client is None:
        return False
    aid = str(automation.get("id") or "")
    epic_id = str(automation.get("epic_id") or "").strip()
    if not epic_id:
        return False
    if not automation.get("last_run_at"):
        return True

    children = list_epic_children(bd_client, epic_id)
    epic_child_ids = {str(c.get("id") or "").strip() for c in children if c.get("id")}

    latest_runs: dict[str, dict[str, Any]] = {}
    for cid in epic_child_ids:
        run = _latest_run_for_bead(store, cid)
        if run is not None:
            latest_runs[cid] = run

    prev_seen = seen_state.get(aid, {}) if seen_state is not None else {}
    for child in children:
        cid = str(child.get("id") or "").strip()
        if not cid:
            continue
        run = latest_runs.get(cid)
        if run is None or run.get("status") != "completed":
            continue
        if not (str(run.get("branch") or "").strip() and str(run.get("repo") or "").strip()):
            continue
        if str(run.get("outcome") or "review") not in ("review", "done", ""):
            continue
        c_status = str(child.get("status") or "").strip().lower()
        handoffs = store.list_handoffs(bead_id=cid, limit=1)
        hid = str(handoffs[0]["id"]) if handoffs else ""
        sig = (str(run.get("id") or ""), hid, c_status)
        if prev_seen.get(cid) != sig:
            return True

    avail = _available_wave_slots(store, automation, epic_child_ids)
    if avail <= 0:
        return False

    active_bead_ids = {
        str(r.get("bead_id") or "").strip() for r in store.list_active_runs() if str(r.get("bead_id") or "").strip()
    }
    for item in list_ready_items(bd_client):
        if not is_epic_child(item, epic_id):
            continue
        if _is_ready_child_spawnable(
            item,
            active_bead_ids=active_bead_ids,
            latest_runs_by_bead=latest_runs,
        ):
            return True
    return False


def _record_wave_seen(
    seen_state: dict[str, dict[str, tuple[str, str, str]]] | None,
    aid: str,
    store: HubStore,
    children: list[dict[str, Any]],
) -> None:
    if seen_state is None or not aid:
        return
    snapshot: dict[str, tuple[str, str, str]] = {}
    for child in children:
        cid = str(child.get("id") or "").strip()
        if not cid:
            continue
        run = _latest_run_for_bead(store, cid)
        if run is None:
            continue
        handoffs = store.list_handoffs(bead_id=cid, limit=1)
        hid = str(handoffs[0]["id"]) if handoffs else ""
        snapshot[cid] = (
            str(run.get("id") or ""),
            hid,
            str(child.get("status") or "").strip().lower(),
        )
    seen_state[aid] = snapshot


def run_wave_automation(
    store: HubStore,
    automation: Mapping[str, Any],
    *,
    bd_client: Any,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    team_cli_runner: Callable[[list[str]], Any],
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    merge_runner: Callable[..., dict[str, Any]] | None = None,
    seen_state: dict[str, dict[str, tuple[str, str, str]]] | None = None,
) -> dict[str, Any]:
    """Execute one wave pass over `epic_id`: evaluate/gate/merge verified runs, re-query ready, spawn up to cap."""
    del hc_runner
    if bd_client is None:
        raise RuntimeError("bd_client is required for wave automations")

    aid = str(automation.get("id") or "")
    epic_id = str(automation.get("epic_id") or "").strip()
    if not epic_id:
        raise RuntimeError("epic_id is required for wave automations")
    auto_merge = bool(automation.get("auto_merge", False))
    merge_into = str(automation.get("merge_into") or "").strip()

    get_issue = getattr(bd_client, "get_issue", None)
    if callable(get_issue):
        try:
            get_issue(epic_id, include_comments=False)
        except TypeError:
            get_issue(epic_id)

    children = list_epic_children(bd_client, epic_id)
    merged: list[dict[str, Any]] = []
    ready_to_merge: list[dict[str, Any]] = []
    gated: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for child in children:
        cid = str(child.get("id") or "").strip()
        if not cid:
            continue
        run = _latest_run_for_bead(store, cid)
        if run is None or run.get("status") != "completed":
            continue
        if not (str(run.get("branch") or "").strip() and str(run.get("repo") or "").strip()):
            continue
        if str(run.get("outcome") or "review") not in ("review", "done", ""):
            continue
        c_status = str(child.get("status") or "").strip().lower()
        if c_status == "closed":
            prev_seen = seen_state.get(aid, {}) if seen_state is not None else {}
            handoffs = store.list_handoffs(bead_id=cid, limit=1)
            hid = str(handoffs[0]["id"]) if handoffs else ""
            if prev_seen.get(cid) == (str(run.get("id") or ""), hid, "closed"):
                continue
            if not auto_merge:
                continue
        kind, info = _evaluate_completed_child_merge(
            store,
            bd_client=bd_client,
            child=child,
            run=run,
            auto_merge=auto_merge,
            merge_into=merge_into,
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            cmd_runner=cmd_runner,
            merge_runner=merge_runner,
        )
        if kind == "merged":
            merged.append(info)
        elif kind == "ready_to_merge":
            ready_to_merge.append(info)
        elif kind == "gated":
            gated.append(info)
        else:
            errors.append(info)

    # Always re-query `bd ready` after merge/close pass so newly unblocked dependents launch immediately.
    children = list_epic_children(bd_client, epic_id)
    epic_child_ids = {str(c.get("id") or "").strip() for c in children if c.get("id")}
    latest_runs: dict[str, dict[str, Any]] = {}
    for cid in epic_child_ids:
        run = _latest_run_for_bead(store, cid)
        if run is not None:
            latest_runs[cid] = run

    avail = _available_wave_slots(store, automation, epic_child_ids)
    active_bead_ids = {
        str(r.get("bead_id") or "").strip() for r in store.list_active_runs() if str(r.get("bead_id") or "").strip()
    }
    ready_children = [
        item
        for item in list_ready_items(bd_client)
        if is_epic_child(item, epic_id)
        and _is_ready_child_spawnable(
            item,
            active_bead_ids=active_bead_ids,
            latest_runs_by_bead=latest_runs,
        )
    ]

    strict = bool(getattr(store, "strict_identity", False))
    spawned: list[dict[str, Any]] = []
    for child in ready_children:
        if avail <= 0:
            break
        cid = str(child.get("id") or "").strip()
        try:
            agent = resolve_wave_child_agent(child, automation)
            proj = resolve_wave_child_project(child, automation)
            res = dispatch_wave_child(
                dict(automation),
                agent=agent,
                bead_id=cid,
                project=proj,
                team_cli_runner=team_cli_runner,
                identity_ctx=identity_ctx,
                strict_identity=strict,
            )
            spawned.append(res)
            active_bead_ids.add(cid)
            avail -= 1
        except Exception as exc:
            msg = str(exc)
            if "max_concurrent_runs" in msg:
                break
            errors.append({"bead_id": cid, "error": msg})

    _record_wave_seen(seen_state, aid, store, children)

    first = spawned[0] if spawned else {}
    ready_remaining = max(0, len(ready_children) - len(spawned))
    parts = [
        f"spawned {len(spawned)}",
        f"merged {len(merged)}",
        f"ready to merge {len(ready_to_merge)}",
        f"gated {len(gated)}",
        f"ready_remaining {ready_remaining}",
    ]
    if errors:
        err_codes = ",".join(str(e.get("error") or "error") for e in errors[:3])
        parts.append(f"errors {len(errors)} ({err_codes})")
    summary = f"Wave {epic_id}: " + ", ".join(parts)
    return {
        "run_id": str(first.get("run_id") or ""),
        "terminal": str(first.get("terminal") or ""),
        "bead_id": str(first.get("bead_id") or ""),
        "summary": summary,
        "spawned": spawned,
        "merged": merged,
        "ready_to_merge": ready_to_merge,
        "gated": gated,
        "errors": errors,
        "ready_remaining": ready_remaining,
    }
