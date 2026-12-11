"""Target resolution and message recipient matching helpers for TerminalIndex."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from herdr_team._runtime_fingerprint import extract_pool_runtime_fields
from herdr_team._terminal_helpers import normalize_repo_path
from herdr_team.identity import (
    InvalidIdentityError,
    TargetAmbiguousError,
    TargetUnresolvedError,
    UnreachableMachineError,
    is_canonical_terminal,
    parse_canonical_terminal,
)

if TYPE_CHECKING:
    from herdr_team.terminals import TerminalIndex


def return_resolved_term(
    index: TerminalIndex,
    term: dict[str, Any],
    *,
    matched_run: dict[str, Any] | None = None,
    requested_target: str = "",
) -> tuple[str, str]:
    if index.identity_ctx is not None:
        canon = index.canonical_addr(term, matched_run=matched_run, requested_target=requested_target)
        return index.identity_ctx.route_for_terminal(canon), canon
    return (
        str(term.get("address") or "").strip(),
        index.canonical_addr(term, matched_run=matched_run, requested_target=requested_target),
    )


def _matches_caller_cwd(caller_cwd: str, run: dict[str, Any], term: dict[str, Any]) -> bool:
    clean_caller = normalize_repo_path(caller_cwd)
    if not clean_caller or clean_caller == "/":
        return False
    caller_path = Path(clean_caller)
    for raw_cand in (run.get("repo"), run.get("worktree"), term.get("cwd")):
        clean_cand = normalize_repo_path(str(raw_cand or ""))
        if not clean_cand or clean_cand == "/":
            continue
        if clean_caller == clean_cand:
            return True
        if caller_path.is_relative_to(Path(clean_cand)):
            return True
    return False


def pick_project_run_term(
    index: TerminalIndex,
    active_runs: list[dict[str, Any]],
    eff_project: str,
    predicate: Any,
    *,
    prefer_persistent: bool = False,
    machine_filter: str = "",
    caller_cwd: str = "",
) -> tuple[str, str] | None:
    matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for r in active_runs:
        if r.get("identity_state") == "unresolved":
            continue
        if not predicate(r):
            continue
        r_proj = str(r.get("project") or "").strip()
        if eff_project and r_proj not in (eff_project, ""):
            continue
        term = index.find_for_run(r, live_only=True)
        if term is not None:
            if machine_filter and index._term_machine_id(term) != machine_filter:
                continue
            matches.append((r, term))
    if not matches:
        return None

    if not eff_project:
        distinct_addrs = {str(pair[1].get("address") or "").strip() for pair in matches}
        if len(distinct_addrs) > 1:
            narrowed = (
                [pair for pair in matches if _matches_caller_cwd(caller_cwd, pair[0], pair[1])] if caller_cwd else []
            )
            narrowed_addrs = {str(pair[1].get("address") or "").strip() for pair in narrowed}
            if len(narrowed_addrs) == 1:
                matches = narrowed
            else:
                raise TargetAmbiguousError(f"Ambiguous target matching multiple live runs: {sorted(distinct_addrs)}")

    def _score(pair: tuple[dict[str, Any], dict[str, Any]]) -> tuple[int, int, str]:
        r = pair[0]
        r_proj = str(r.get("project") or "").strip()
        p_rank = 2 if (eff_project and r_proj == eff_project) else (1 if not r_proj else 0)
        pers_rank = (1 if r.get("is_temp") is False else 0) if prefer_persistent else 0
        ts = str(r.get("updated_at") or r.get("started_at") or "")
        return (p_rank, pers_rank, ts)

    best_score = max(_score(pair) for pair in matches)
    top = [pair for pair in matches if _score(pair) == best_score]
    if len(top) > 1:
        distinct_addrs = {str(pair[1].get("address") or "").strip() for pair in top}
        if len(distinct_addrs) > 1:
            raise TargetAmbiguousError(f"Ambiguous target matching multiple live runs: {sorted(distinct_addrs)}")
    best_run, best_term = top[0]
    return return_resolved_term(index, best_term, matched_run=best_run)


def resolve_lead_target(
    index: TerminalIndex,
    clean_target: str,
    *,
    eff_project: str,
    resolved_run: dict[str, Any] | None,
    lead_env: str,
    active_runs: list[dict[str, Any]],
    caller_parent: str = "",
    caller_cwd: str = "",
) -> tuple[str, str]:
    candidate_lead = str((resolved_run or {}).get("lead_addr") or caller_parent or lead_env or "").strip()
    if candidate_lead and candidate_lead != "human":
        if index.identity_ctx is not None:
            canon_lead = index.identity_ctx.normalize_terminal(candidate_lead)
            index.identity_ctx.route_for_terminal(canon_lead)
            lead_hits = index.match_all(canon_lead, live_only=True, allow_name=False)
            if not lead_hits:
                raise TargetUnresolvedError(f"Lead terminal '{canon_lead}' is not live")
            return return_resolved_term(index, lead_hits[0], requested_target=canon_lead)
        lead_hits = index.match_all(candidate_lead, live_only=True)
        if len(lead_hits) > 1:
            raise TargetAmbiguousError(f"Ambiguous lead terminal '{candidate_lead}'")
        if len(lead_hits) == 1:
            return return_resolved_term(index, lead_hits[0], requested_target=candidate_lead)

    eff_cwd = (caller_cwd or "").strip() or str(
        (resolved_run or {}).get("repo") or (resolved_run or {}).get("worktree") or ""
    ).strip()
    picked = pick_project_run_term(
        index,
        active_runs,
        eff_project,
        lambda r: r.get("is_temp") is False and not str(r.get("lead_addr") or "").strip(),
        caller_cwd=eff_cwd,
    )
    if picked is not None:
        return picked
    raise TargetUnresolvedError(f"Unresolved lead target '{clean_target}'")


def resolve_slug_or_prefix_target(
    index: TerminalIndex,
    clean_target: str,
    *,
    eff_project: str,
    active_runs: list[dict[str, Any]],
    machine_filter: str = "",
) -> tuple[str, str]:
    lowered = clean_target.lower()
    picked = pick_project_run_term(
        index,
        active_runs,
        eff_project,
        lambda r: str(r.get("agent") or "").strip().lower() == lowered,
        prefer_persistent=True,
        machine_filter=machine_filter,
    )
    if picked is not None:
        return picked

    runs_by_id = {str(r.get("id") or "").strip(): r for r in active_runs if r.get("id")}

    def _term_run_info(term: dict[str, Any]) -> tuple[str, bool, str]:
        labels = term.get("labels") or {}
        run_id = str(labels.get("team.run") or "").strip() if isinstance(labels, dict) else ""
        run = runs_by_id.get(run_id) or index.match_run(str(term.get("address") or "").strip(), runs=active_runs)
        t_proj = str((run or {}).get("project") or "").strip() or (
            str(labels.get("team.project") or "").strip() if isinstance(labels, dict) else ""
        )
        is_persist = (
            (run.get("is_temp") is False)
            if run is not None
            else (isinstance(labels, dict) and labels.get("team.persistent") == "1")
        )
        return t_proj, is_persist, str((run or {}).get("updated_at") or (run or {}).get("started_at") or "")

    prefix_matches: list[dict[str, Any]] = []
    for term in index.live_terminals:
        if machine_filter and index._term_machine_id(term) != machine_filter:
            continue
        t_name = str(term.get("name") or "").strip().lower()
        labels = term.get("labels") or {}
        t_agent = str(labels.get("team.agent") or "").strip().lower() if isinstance(labels, dict) else ""
        t_title = str(labels.get("team.title") or "").strip().lower() if isinstance(labels, dict) else ""
        if (t_name == lowered or t_name.startswith(f"{lowered}-") or t_agent == lowered or t_title == lowered) and (
            not eff_project or _term_run_info(term)[0] in (eff_project, "")
        ):
            prefix_matches.append(term)

    if not prefix_matches:
        raise TargetUnresolvedError(
            f"Unresolved target '{clean_target}'" + (f" in project '{eff_project}'" if eff_project else "")
        )
    if len(prefix_matches) == 1:
        return return_resolved_term(index, prefix_matches[0])

    proj_filtered = [t for t in prefix_matches if eff_project and _term_run_info(t)[0] == eff_project]
    pool = proj_filtered if proj_filtered else prefix_matches
    if len(pool) == 1:
        return return_resolved_term(index, pool[0])
    exact = [t for t in pool if str(t.get("name") or "").strip().lower() == lowered]
    if len(exact) == 1:
        return return_resolved_term(index, exact[0])
    if not proj_filtered:
        persist_filtered = [t for t in pool if _term_run_info(t)[1]]
        if len(persist_filtered) == 1:
            return return_resolved_term(index, persist_filtered[0])
    raise TargetAmbiguousError(f"Ambiguous target '{clean_target}' matches {len(pool)} live terminals")


def resolve_index_target(
    index: TerminalIndex,
    target: str,
    *,
    project: str = "",
    resolved_run: dict[str, Any] | None = None,
    lead_env: str = "",
    hub_client: Any = None,
    caller_parent: str = "",
    caller_cwd: str = "",
) -> tuple[str, str]:
    """Resolve a terminal addr, 'lead'/'orchestrator', or project-scoped slug/prefix."""
    clean_target = (target or "").strip()
    if not clean_target:
        raise TargetUnresolvedError("Target terminal cannot be empty")
    if clean_target == "human":
        return clean_target, clean_target

    eff_project = (project or "").strip() or str((resolved_run or {}).get("project") or "").strip()

    if clean_target.startswith("core:") or "/" in clean_target:
        if index.identity_ctx is not None:
            if is_canonical_terminal(clean_target):
                index.identity_ctx.route_for_terminal(clean_target)
                hits = index.match_all(clean_target, live_only=True, allow_name=False)
                if not hits:
                    raise TargetUnresolvedError(f"Terminal '{clean_target}' is not live")
                return return_resolved_term(index, hits[0], requested_target=clean_target)
            if clean_target.startswith("core:"):
                raise InvalidIdentityError(f"Malformed canonical terminal '{clean_target}'")
            resolved = index._resolve_query_prefix(clean_target)
            if resolved is None:
                prefix = clean_target.split("/", 1)[0]
                raise InvalidIdentityError(f"Unknown machine alias '{prefix}' in '{clean_target}'")
            target_mach, tail = resolved
            index.identity_ctx.route_for_machine(target_mach)
            addr_hits = index.match_all(f"{target_mach}/{tail}", live_only=True, allow_name=False)
            if len(addr_hits) == 1:
                return return_resolved_term(index, addr_hits[0], requested_target=clean_target)
            if eff_project:
                active_runs = index._ensure_active_runs(hub_client)
                return resolve_slug_or_prefix_target(
                    index,
                    tail,
                    eff_project=eff_project,
                    active_runs=active_runs,
                    machine_filter=target_mach,
                )
            name_hits = index.match_all(clean_target, live_only=True, allow_name=True)
            if len(name_hits) > 1:
                raise TargetAmbiguousError(f"Ambiguous target '{clean_target}'")
            if len(name_hits) == 1:
                return return_resolved_term(index, name_hits[0], requested_target=clean_target)
            raise TargetUnresolvedError(f"Terminal '{clean_target}' not found")

        resolved = index._resolve_query_prefix(clean_target)
        if resolved is None:
            raise InvalidIdentityError(f"Unknown machine prefix in '{clean_target}'")
        hits = index.match_all(clean_target, live_only=True, allow_name=not bool(eff_project))
        if len(hits) > 1:
            raise TargetAmbiguousError(f"Ambiguous target '{clean_target}'")
        if len(hits) == 1:
            return return_resolved_term(index, hits[0], requested_target=clean_target)
        if eff_project:
            active_runs = index._ensure_active_runs(hub_client)
            return resolve_slug_or_prefix_target(
                index,
                resolved[1],
                eff_project=eff_project,
                active_runs=active_runs,
                machine_filter=resolved[0],
            )
        raise TargetUnresolvedError(f"Terminal '{clean_target}' not found")

    direct_addr_hits = index.match_all(clean_target, live_only=True, allow_name=False)
    if len(direct_addr_hits) == 1:
        if not index.active_runs and hub_client is not None:
            index._ensure_active_runs(hub_client)
        return return_resolved_term(index, direct_addr_hits[0], requested_target=clean_target)

    if not eff_project:
        name_hits = index.match_all(clean_target, live_only=True, allow_name=True)
        if len(name_hits) > 1:
            raise TargetAmbiguousError(f"Ambiguous terminal name '{clean_target}'")
        if len(name_hits) == 1:
            if not index.active_runs and hub_client is not None:
                index._ensure_active_runs(hub_client)
            return return_resolved_term(index, name_hits[0], requested_target=clean_target)

    active_runs = index._ensure_active_runs(hub_client)
    if clean_target.lower() in ("lead", "orchestrator"):
        return resolve_lead_target(
            index,
            clean_target,
            eff_project=eff_project,
            resolved_run=resolved_run,
            lead_env=lead_env,
            active_runs=active_runs,
            caller_parent=caller_parent,
            caller_cwd=caller_cwd,
        )
    return resolve_slug_or_prefix_target(index, clean_target, eff_project=eff_project, active_runs=active_runs)


def resolve_message_target_impl(
    msg: dict[str, Any],
    index: TerminalIndex,
    *,
    hub_machine: str = "local",
) -> tuple[str, str, str, dict[str, Any] | None]:
    """Resolve (target_machine, target_key, local_send_addr, matched_term) for hub delivery."""
    local_machine = index.default_local
    to_addr = str(msg.get("to_addr") or "").strip()

    if is_canonical_terminal(to_addr):
        target_machine, _ = parse_canonical_terminal(to_addr)
        target_key = to_addr
        matched_term = index.match(to_addr, live_only=False, allow_name=False)
        if index.identity_ctx is not None:
            try:
                send_addr = index.identity_ctx.route_for_terminal(target_key)
            except UnreachableMachineError:
                send_addr = ""
        else:
            send_addr = index.local_send_addr(to_addr, hub_machine=hub_machine)
        return target_machine, target_key, send_addr, matched_term

    matched_term = index.match(to_addr, live_only=False)
    if matched_term is not None:
        cand = str(matched_term.get("address") or "").strip() or to_addr
        target_machine, bare_addr = index.queue_address_key(cand).split("/", 1)
    elif "/" in to_addr:
        target_machine, bare_addr = to_addr.split("/", 1)
        cand = to_addr
    else:
        bare_addr = to_addr
        cand = to_addr
        target_machine = local_machine

    target_key = f"{target_machine}/{bare_addr}"
    try:
        send_addr = index.local_send_addr(cand, hub_machine=hub_machine)
    except UnreachableMachineError:
        send_addr = ""
    return target_machine, target_key, send_addr, matched_term


def has_pending_message_for_recipient_impl(
    pending_messages: Sequence[dict[str, Any]],
    index: TerminalIndex,
    *,
    canonical_to: str,
    aliases: Iterable[str] = (),
    hub_machine: str = "local",
) -> bool:
    """Return True if any queued/delivering message targets the same recipient."""
    if not pending_messages:
        return False
    _, target_key, _, target_term = resolve_message_target_impl(
        {"to_addr": canonical_to},
        index,
        hub_machine=hub_machine,
    )
    target_addr = str(target_term.get("address") or "").strip() if target_term is not None else ""
    alias_set = {str(val).strip() for val in (canonical_to, target_key, target_addr, *aliases) if str(val).strip()}
    for msg in pending_messages:
        m_to = str(msg.get("to_addr") or "").strip()
        if not m_to:
            continue
        if m_to in alias_set or index.same_terminal(m_to, canonical_to) or index.same_terminal(m_to, target_key):
            return True
        _, msg_key, _, msg_term = resolve_message_target_impl(
            msg,
            index,
            hub_machine=hub_machine,
        )
        if msg_key == target_key or index.same_terminal(msg_key, target_key):
            return True
        if target_term is not None and msg_term is not None:
            msg_addr = str(msg_term.get("address") or "").strip()
            if target_addr and msg_addr and msg_addr == target_addr:
                return True
    return False


def collect_persistent_terminals_impl(
    index: TerminalIndex,
    active_runs: list[dict[str, Any]] | None,
    *,
    normalize_repo_fn: Any,
    terminal_machine_fn: Any,
) -> list[dict[str, Any]]:
    """Collect live persistent terminals enriched with active run and runtime metadata."""
    runs_source = index.active_runs if active_runs is None else active_runs
    active_sorted = sorted(
        (r for r in runs_source if r.get("status") in ("starting", "running")),
        key=lambda r: (str(r.get("started_at") or ""), str(r.get("updated_at") or "")),
        reverse=True,
    )
    active_by_id = {str(r["id"]): r for r in active_sorted if r.get("id")}
    snap_local = index.snapshot_local

    pool: list[dict[str, Any]] = []
    for term in index.live_terminals:
        labels = term.get("labels") or {}
        if not isinstance(labels, dict):
            labels = {}
        if labels.get("team.temp") == "1":
            continue
        term_addr = str(term.get("address") or "").strip()
        run_id = str(labels.get("team.run") or "").strip()
        run_row = active_by_id.get(run_id) if run_id else None
        if run_row is None and not run_id and term_addr:
            run_row = index.match_run(term_addr, runs=active_sorted, machine_hint=str(term.get("machine") or ""))
            if run_row is not None:
                run_id = str(run_row.get("id") or "").strip()
        if run_row is not None and (run_row.get("is_temp") is True or run_row.get("identity_state") == "unresolved"):
            continue
        is_lead_term = bool(
            labels.get("team.lead") == "1"
            or (
                run_row is not None
                and run_row.get("is_temp") is False
                and not str(run_row.get("lead_addr") or "").strip()
                and not labels.get("team.parent")
            )
        )
        if not (
            labels.get("team.persistent") == "1"
            or is_lead_term
            or (run_row is not None and run_row.get("is_temp") is False)
        ):
            continue
        agent = str(labels.get("team.agent") or (run_row.get("agent") if run_row else "") or "").strip()
        if not agent:
            continue
        project = (
            str(labels.get("team.project") or "").strip()
            if "team.project" in labels
            else str((run_row.get("project") if run_row else "") or "").strip()
        )
        machine = (
            index._term_machine_id(term)
            if index.identity_ctx is not None
            else terminal_machine_fn(term, snap_local, run_row)
        )
        repo = normalize_repo_fn(str((run_row.get("repo") if run_row else "") or "") or str(term.get("cwd") or ""))
        addr = term_addr or str((run_row.get("terminal") if run_row else "") or "").strip()
        if addr:
            pool.append(
                {
                    "agent": agent,
                    "project": project,
                    "machine": machine,
                    "repo": repo,
                    "terminal": addr,
                    "is_lead": is_lead_term,
                    "run_id": run_id,
                    **extract_pool_runtime_fields(labels, run_row),
                }
            )
    return pool
