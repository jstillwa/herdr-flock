"""Source target and Lead-children resolution for `team move`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from herdr_team.agents import AgentProfile
from herdr_team.commands._common import CliError
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    TargetAmbiguousError,
    TargetUnresolvedError,
    UnreachableMachineError,
    parse_canonical_terminal,
    qualify_run_terminal,
    resolve_observer_machine_route,
)
from herdr_team.summaries import detect_harness
from herdr_team.terminals import TerminalIndex, is_live_terminal

_ACTIVE_RUN_STATUSES = frozenset({"starting", "running", "launch_stalled"})
_RESUMABLE_RUN_STATUSES = frozenset(
    {"starting", "running", "launch_stalled", "exited_unreported", "aborted", "stopped_by_lead", "completed"}
)


@dataclass(frozen=True)
class ResolvedTarget:
    """Resolved live source terminal, hub run, and harness metadata."""

    canon_terminal: str
    route_terminal: str
    bare_id: str
    src_machine: str
    src_hc_on: str | None
    detail: dict[str, Any]
    run: dict[str, Any] | None
    labels: dict[str, Any]
    src_harness: str
    source_cwd: str
    cwds: list[str]
    fg_argv: list[str]
    pid: int
    fg_pid: int
    is_lead: bool
    is_persistent: bool
    bead_id: str
    project: str
    lead_addr: str
    title: str
    agent_slug: str
    is_live: bool = True


@dataclass(frozen=True)
class PreparedMove:
    """Validated destination runtime profile and spawn parameters for one member."""

    target: ResolvedTarget
    dest_machine: str
    dest_hc_on: str | None
    dest_machine_display: str
    dest_repo: str
    repo_exists: bool
    profile: AgentProfile
    target_harness: str
    target_model: str
    target_thinking: str
    bypass_permissions: bool
    title: str | None
    lead_addr_for_spawn: str
    parent_addr_for_spawn: str
    is_lead: bool
    is_persistent: bool
    bead_id: str | None
    project: str | None
    pi_provider: str | None
    policy: dict[str, Any]
    enforce_groups: bool


def verify_destination_reachable(
    raw_machine: str,
    snap: dict[str, Any],
    identity_ctx: IdentityContext,
) -> tuple[str, str | None, str, tuple[str, ...]]:
    """Resolve destination machine and verify it is online in both discovery and snapshot."""
    dest_machine, dest_hc_on = resolve_observer_machine_route(raw_machine, identity_ctx)
    if dest_machine != identity_ctx.own_machine:
        for entry in snap.get("machines") or ():
            if not isinstance(entry, dict):
                continue
            m_id = str(entry.get("id") or entry.get("machine") or "").strip()
            if m_id != dest_machine:
                continue
            m_state = str(entry.get("state") or "").strip().lower()
            if m_state and m_state != "connected":
                raise UnreachableMachineError(
                    f"Destination machine {dest_machine} (alias '{dest_hc_on or m_id}') is {m_state}"
                )
    dest_display = dest_hc_on or "local"
    cfg_aliases = ("local",) if dest_hc_on is None else tuple(dict.fromkeys((dest_hc_on, str(raw_machine).strip())))
    return dest_machine, dest_hc_on, dest_display, cfg_aliases


def _run_belongs_to_terminal(run: dict[str, Any], canon_terminal: str, idx: TerminalIndex) -> bool:
    r_term = str(run.get("terminal") or "").strip()
    if not r_term:
        return False
    return r_term == canon_terminal or idx.same_terminal(r_term, canon_terminal)


def _lookup_active_run_for_terminal(
    canon_terminal: str,
    labels: dict[str, Any],
    *,
    matched_run: dict[str, Any] | None,
    active_runs: Sequence[dict[str, Any]],
    idx: TerminalIndex,
    hub_client: HubClient,
    all_runs: Sequence[dict[str, Any]] = (),
    allow_exited: bool = False,
) -> dict[str, Any] | None:
    if matched_run is not None and _run_belongs_to_terminal(matched_run, canon_terminal, idx):
        return matched_run
    allowed_statuses = _RESUMABLE_RUN_STATUSES if allow_exited else _ACTIVE_RUN_STATUSES
    label_run_id = str(labels.get("team.run") or "").strip()
    if label_run_id:
        for r in (*active_runs, *all_runs):
            if (
                str(r.get("id") or "").strip() == label_run_id
                and r.get("status") in allowed_statuses
                and _run_belongs_to_terminal(r, canon_terminal, idx)
            ):
                return r
        try:
            fetched = hub_client.get_run(label_run_id)
            if (
                isinstance(fetched, dict)
                and fetched.get("status") in allowed_statuses
                and _run_belongs_to_terminal(fetched, canon_terminal, idx)
            ):
                return fetched
        except HubError:
            pass
    active_hit = idx.match_run(canon_terminal, runs=list(active_runs))
    if active_hit is not None or not allow_exited:
        return active_hit
    resumable_sorted = sorted(
        (r for r in all_runs if r.get("status") in _RESUMABLE_RUN_STATUSES),
        key=lambda r: str(r.get("started_at") or ""),
        reverse=True,
    )
    return idx.match_run(canon_terminal, runs=resumable_sorted)


def _build_resolved_target(
    canon_terminal: str,
    route_terminal: str,
    detail: dict[str, Any],
    run: dict[str, Any] | None,
    identity_ctx: IdentityContext,
) -> ResolvedTarget:
    src_machine, bare_id = parse_canonical_terminal(canon_terminal)
    src_hc_on = identity_ctx.route_for_machine(src_machine)
    labels = detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
    if str(labels.get("team.shepherd") or "").strip() == "1":
        raise CliError(
            "Cannot move Shepherd via 'team move'; use 'team shepherd' instead",
            payload={"error": "shepherd_excluded", "terminal": canon_terminal},
            exit_code=2,
        )

    src_harness = detect_harness(detail) or str((run or {}).get("harness") or "").strip().lower()
    if not src_harness or src_harness not in ("pi", "claude", "codex", "agy", "opencode"):
        raise CliError(
            f"Cannot determine source harness for terminal '{canon_terminal}'",
            payload={"error": "unknown_source_harness", "terminal": canon_terminal, "harness": src_harness},
            exit_code=1,
        )

    fg = detail.get("foreground") if isinstance(detail.get("foreground"), dict) else {}
    fg_argv = [str(a) for a in (fg.get("argv") or [])] if isinstance(fg.get("argv"), list) else []
    cwds = list(
        dict.fromkeys(
            c
            for c in (
                str(fg.get("cwd") or "").strip(),
                str(detail.get("cwd") or "").strip(),
                str((run or {}).get("worktree") or "").strip(),
                str((run or {}).get("repo") or "").strip(),
            )
            if c
        )
    )
    source_cwd = cwds[0] if cwds else ""
    pid = int(detail["pid"]) if isinstance(detail.get("pid"), int) and not isinstance(detail.get("pid"), bool) else 0
    fg_pid = int(fg["pid"]) if isinstance(fg.get("pid"), int) and not isinstance(fg.get("pid"), bool) else 0

    is_lead = str(labels.get("team.lead") or "").strip() == "1"
    is_persistent = (
        is_lead
        or str(labels.get("team.persistent") or "").strip() == "1"
        or (run is not None and not bool(run.get("is_temp", True)))
    )
    bead_id = str((run or {}).get("bead_id") or labels.get("team.bead") or "").strip()
    project = str((run or {}).get("project") or labels.get("team.project") or "").strip()
    lead_addr = str((run or {}).get("lead_addr") or labels.get("team.parent") or "").strip()
    title = str(labels.get("team.title") or "").strip()
    agent_slug = str((run or {}).get("agent") or labels.get("team.agent") or "").strip()

    is_live = is_live_terminal(detail)

    return ResolvedTarget(
        canon_terminal=canon_terminal,
        route_terminal=route_terminal,
        bare_id=bare_id,
        src_machine=src_machine,
        src_hc_on=src_hc_on,
        detail=detail,
        run=run,
        labels=dict(labels),
        src_harness=src_harness,
        source_cwd=source_cwd,
        cwds=cwds,
        fg_argv=fg_argv,
        pid=pid,
        fg_pid=fg_pid,
        is_lead=is_lead,
        is_persistent=is_persistent,
        bead_id=bead_id,
        project=project,
        lead_addr=lead_addr,
        title=title,
        agent_slug=agent_slug,
        is_live=is_live,
    )


def _synthesize_finished_term_from_run(
    run: dict[str, Any],
    idx: TerminalIndex,
) -> dict[str, Any] | None:
    r_term = str(run.get("terminal") or "").strip()
    r_mach = str(run.get("machine") or "").strip()
    if not r_term or not r_mach:
        return None
    canon = qualify_run_terminal(r_mach, r_term, identity_ctx=idx.identity_ctx) if idx.identity_ctx else r_term
    return {
        "address": canon or r_term,
        "machine": r_mach,
        "state": "finished",
        "cwd": str(run.get("worktree") or run.get("repo") or "").strip(),
        "labels": {},
    }


def _find_exited_run_for_query(
    clean_query: str,
    *,
    all_runs: Sequence[dict[str, Any]],
    idx: TerminalIndex,
) -> dict[str, Any] | None:
    resumable = sorted(
        (r for r in all_runs if r.get("status") in _RESUMABLE_RUN_STATUSES and r.get("terminal") and r.get("machine")),
        key=lambda r: str(r.get("started_at") or ""),
        reverse=True,
    )
    hit = idx.match_run(clean_query, runs=resumable)
    if hit is not None:
        return hit
    if "/" not in clean_query:
        for r in resumable:
            if str(r.get("agent") or "").strip() == clean_query:
                return r
    return None


def resolve_source_target(
    target_query: str,
    *,
    snap: dict[str, Any],
    active_runs: list[dict[str, Any]],
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext,
    allow_exited: bool = False,
    all_runs: Sequence[dict[str, Any]] | None = None,
) -> ResolvedTarget:
    """Resolve <target> (run ID, terminal address/name, or slug) to a ResolvedTarget."""
    clean_query = (target_query or "").strip()
    if not clean_query:
        raise CliError("Target terminal or run ID is required", payload={"error": "missing_target"}, exit_code=2)

    eff_all_runs: list[dict[str, Any]] = (
        list(all_runs) if all_runs is not None else (hub_client.list_runs(limit=500) if allow_exited else [])
    )
    idx = TerminalIndex.from_snapshot(snap, active_runs=active_runs, identity_ctx=identity_ctx)
    matched_run: dict[str, Any] | None = None
    matched_term: dict[str, Any] | None = None

    if "/" not in clean_query:
        for r in (*active_runs, *eff_all_runs):
            if str(r.get("id") or "").strip() == clean_query:
                matched_run = r
                break
        if matched_run is None:
            try:
                cand_run = hub_client.get_run(clean_query)
                if isinstance(cand_run, dict):
                    matched_run = cand_run
            except HubError as exc:
                if exc.status_code != 404:
                    raise
        if matched_run is not None:
            matched_term = idx.find_for_run(matched_run, live_only=True)
            if matched_term is None and allow_exited:
                matched_term = idx.find_for_run(matched_run, live_only=False)
                if matched_term is None:
                    matched_term = _synthesize_finished_term_from_run(matched_run, idx)
            if matched_term is None:
                raise CliError(
                    f"Run '{clean_query}' has no live terminal (status={matched_run.get('status')})",
                    payload={"error": "terminal_not_live", "target": clean_query, "run_id": matched_run.get("id")},
                    exit_code=1,
                )

    if matched_term is None:
        hits = idx.match_all(clean_query, live_only=True, allow_name=True)
        if not hits and allow_exited:
            hits = idx.match_all(clean_query, live_only=False, allow_name=True)
        if len(hits) > 1:
            raise CliError(
                f"Target '{clean_query}' is ambiguous ({len(hits)} terminals match)",
                payload={
                    "error": "ambiguous_target",
                    "target": clean_query,
                    "matches": [str(h.get("address") or "") for h in hits],
                },
                exit_code=1,
            )
        if len(hits) == 1:
            matched_term = hits[0]
        else:
            try:
                canon_hit, _ = idx.resolve_target(clean_query, hub_client=hub_client)
                matched_term = idx.match(canon_hit, live_only=not allow_exited, allow_name=False)
            except TargetAmbiguousError as exc:
                raise CliError(str(exc), payload=exc.payload, exit_code=1) from exc
            except TargetUnresolvedError:
                if allow_exited:
                    run_hit = _find_exited_run_for_query(clean_query, all_runs=eff_all_runs, idx=idx)
                    if run_hit is not None:
                        matched_run = run_hit
                        matched_term = idx.find_for_run(run_hit, live_only=False) or _synthesize_finished_term_from_run(
                            run_hit, idx
                        )
                if matched_term is None:
                    finished = idx.match(clean_query, live_only=False, allow_name=True)
                    if finished is not None and not allow_exited:
                        raise CliError(
                            f"Terminal '{clean_query}' is not live (state={finished.get('state')})",
                            payload={"error": "terminal_not_live", "target": clean_query},
                            exit_code=1,
                        ) from None
                    raise CliError(
                        f"No {'resumable' if allow_exited else 'live'} terminal or run found for '{clean_query}'",
                        payload={"error": "not_found", "target": clean_query},
                        exit_code=1,
                    ) from None

    assert matched_term is not None
    canon_terminal = idx.canonical_addr(matched_term, matched_run=matched_run, requested_target=clean_query)
    route_terminal = idx.route_for_terminal(canon_terminal)
    detail: dict[str, Any] | None = None
    try:
        detail = hc_get(route_terminal, runner=hc_runner)
    except (HerdrError, IdentityError):
        if not allow_exited:
            raise
    if allow_exited and not isinstance(detail, dict):
        detail = dict(matched_term)
    if not isinstance(detail, dict) or (not allow_exited and not is_live_terminal(detail)):
        raise CliError(
            f"Terminal '{canon_terminal}' is not live",
            payload={"error": "terminal_not_live", "terminal": canon_terminal},
            exit_code=1,
        )
    merged_detail = {**matched_term, **detail, "address": canon_terminal, "machine": matched_term.get("machine")}
    labels = merged_detail.get("labels") if isinstance(merged_detail.get("labels"), dict) else {}
    eff_run = _lookup_active_run_for_terminal(
        canon_terminal,
        labels,
        matched_run=matched_run,
        active_runs=active_runs,
        idx=idx,
        hub_client=hub_client,
        all_runs=eff_all_runs,
        allow_exited=allow_exited,
    )
    return _build_resolved_target(canon_terminal, route_terminal, merged_detail, eff_run, identity_ctx)


def discover_lead_children(
    lead_target: ResolvedTarget,
    *,
    snap: dict[str, Any],
    active_runs: list[dict[str, Any]],
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext,
) -> list[ResolvedTarget]:
    """Discover all live non-Shepherd child terminals belonging to a Lead."""
    idx = TerminalIndex.from_snapshot(snap, active_runs=active_runs, identity_ctx=identity_ctx)
    old_addrs = {a for a in (lead_target.canon_terminal, lead_target.route_terminal) if a}
    if lead_target.run and lead_target.run.get("terminal"):
        old_addrs.add(str(lead_target.run["terminal"]).strip())

    child_candidates: dict[str, tuple[dict[str, Any], dict[str, Any] | None]] = {}

    for r in active_runs:
        if r.get("status") not in ("starting", "running"):
            continue
        r_lead = str(r.get("lead_addr") or "").strip()
        if not r_lead:
            continue
        if not (r_lead in old_addrs or idx.same_terminal(r_lead, lead_target.canon_terminal)):
            continue
        term = idx.find_for_run(r, live_only=True)
        if term is None:
            continue
        canon = idx.canonical_addr(term, matched_run=r)
        if canon and canon != lead_target.canon_terminal:
            child_candidates[canon] = (term, r)

    label_queries = [f"team.parent={lead_target.canon_terminal}"]
    if lead_target.route_terminal and lead_target.route_terminal != lead_target.canon_terminal:
        label_queries.append(f"team.parent={lead_target.route_terminal}")
    for lq in label_queries:
        try:
            ls_lbl = identity_ctx.enrich_snapshot(hc_ls(all_terminals=True, label=lq, runner=hc_runner))
        except (HerdrError, IdentityError):
            continue
        for term in ls_lbl.get("terminals") or ():
            if isinstance(term, dict) and is_live_terminal(term):
                canon = str(term.get("address") or "").strip()
                if canon and canon != lead_target.canon_terminal and canon not in child_candidates:
                    child_candidates[canon] = (term, idx.match_run(canon, runs=active_runs))

    for term in idx.live_terminals:
        t_labels = term.get("labels")
        if not isinstance(t_labels, dict):
            continue
        p_lbl = str(t_labels.get("team.parent") or "").strip()
        if not p_lbl:
            continue
        if p_lbl in old_addrs or idx.same_terminal(p_lbl, lead_target.canon_terminal):
            canon = idx.canonical_addr(term)
            if canon and canon != lead_target.canon_terminal and canon not in child_candidates:
                child_candidates[canon] = (term, idx.match_run(canon, runs=active_runs))

    children: list[ResolvedTarget] = []
    for canon, (term, r_match) in sorted(child_candidates.items()):
        route = idx.route_for_terminal(canon)
        try:
            detail = hc_get(route, runner=hc_runner)
        except (HerdrError, IdentityError):
            continue
        if not isinstance(detail, dict) or not is_live_terminal(detail):
            continue
        merged = {**term, **detail, "address": canon, "machine": term.get("machine")}
        labels = merged.get("labels") if isinstance(merged.get("labels"), dict) else {}
        if str(labels.get("team.shepherd") or "").strip() == "1":
            continue
        eff_run = _lookup_active_run_for_terminal(
            canon,
            labels,
            matched_run=r_match,
            active_runs=active_runs,
            idx=idx,
            hub_client=hub_client,
        )
        children.append(_build_resolved_target(canon, route, merged, eff_run, identity_ctx))
    children.sort(key=lambda c: (c.agent_slug, c.canon_terminal))
    return children
