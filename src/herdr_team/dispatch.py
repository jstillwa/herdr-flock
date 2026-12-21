"""Shared target dispatch engine for schedules, webhooks, and CLI assignment."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from herdr_team._dispatch_cmds import (
    _BEAD_BRIEF_DESC_LIMIT,
    _BUSY_SEND_KINDS,
    _BUSY_SEND_SUBSTRINGS,
    _DEAD_SEND_KINDS,
    _DEAD_SEND_RE,
    _format_bead_brief,
    build_assign_brief,
    build_spawn_brief,
    build_team_launch_cmd,
    build_temp_spawn_cmd,
    classify_send_error,
    invoke_hc_sender,
    invoke_hc_sender_result,
)
from herdr_team.core.errors import BadRequestError
from herdr_team.identity import (
    IdentityContext,
    IdentityUnavailableError,
    IdentityUnresolvedError,
    InvalidIdentityError,
    UnreachableMachineError,
    is_canonical_machine,
    qualify_run_terminal,
    validate_durable_machine,
)
from herdr_team.teams import TEAM_SLUG_RE, validate_project_slug
from herdr_team.terminals import TerminalIndex, extract_status, normalize_repo_path

AUTOMATION_TARGET_MODES = frozenset({"temp", "persistent", "team"})


def validate_dispatch_target(
    target_mode: str | None,
    agent: str | None,
    team_slug: str | None,
    project: str | None,
    *,
    default_mode: str = "temp",
    allow_default: bool = True,
    allow_empty_agent: bool = False,
    allow_shepherd_digest: bool = False,
) -> tuple[str, str, str, str]:
    """Validate and normalize target dispatch fields for automations, webhooks, and chains."""
    clean_mode = (target_mode or "").strip().lower()
    if not clean_mode and allow_default and default_mode:
        clean_mode = default_mode.strip().lower()
    allowed_modes = (
        AUTOMATION_TARGET_MODES | {"shepherd_digest", "shepherd_memory_upkeep"}
        if allow_shepherd_digest
        else AUTOMATION_TARGET_MODES
    )
    if clean_mode not in allowed_modes:
        raise BadRequestError(f"invalid_target_mode: {clean_mode}")
    clean_agent = (agent or "").strip()
    clean_team = (team_slug or "").strip()
    if clean_mode == "team":
        if not clean_team:
            raise BadRequestError("team_slug is required when target_mode is 'team'")
        if not TEAM_SLUG_RE.fullmatch(clean_team):
            raise BadRequestError(f"invalid team_slug '{clean_team}'")
    elif clean_mode in ("shepherd_digest", "shepherd_memory_upkeep"):
        if not clean_agent:
            clean_agent = "shepherd"
    elif not clean_agent and not allow_empty_agent:
        raise BadRequestError("agent is required")
    try:
        clean_project = validate_project_slug(project or "", allow_empty=True)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    return clean_mode, clean_agent, clean_team, clean_project


def rank_persistent_candidate(
    *,
    item_project: str,
    item_machine: str,
    term_status: str | None,
    started_at: str = "",
    project: str = "",
    preferred_machine: str = "",
    has_machine_filter: bool = True,
) -> tuple[int, int, int, str]:
    """Compute canonical priority key (project > machine > idle/done > started_at)."""
    if project:
        proj_rank = 0 if item_project == project else (1 if item_project == "" else 2)
    else:
        proj_rank = 0 if item_project == "" else 1

    if has_machine_filter and preferred_machine:
        mach_rank = 0 if item_machine == preferred_machine else 1
    else:
        mach_rank = 0

    clean_status = (term_status or "").strip().lower()
    busy_rank = 0 if clean_status in ("idle", "done", "") else 1
    return (proj_rank, mach_rank, busy_rank, started_at)


def _repo_matches(item_repo: str, target_repo: str) -> bool:
    clean_target = normalize_repo_path(target_repo)
    if not clean_target:
        return True
    clean_item = normalize_repo_path(item_repo)
    if not clean_item:
        return True
    return clean_item == clean_target


def _runtime_mismatches(
    item: dict[str, Any],
    *,
    harness: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
    bypass_permissions: bool | None = None,
) -> dict[str, dict[str, Any]]:
    diff: dict[str, dict[str, Any]] = {}
    live_harness = str(item.get("harness") or "").strip()
    live_model = str(item.get("model") or "").strip()
    if harness is not None and (not live_harness or live_harness != harness):
        diff["harness"] = {"live": live_harness or None, "requested": harness}
    if model is not None and (not live_model or live_model != model):
        diff["model"] = {"live": live_model or None, "requested": model}
    if thinking is not None:
        eff_harness = live_harness or harness or ""
        live_thinking = str(item.get("thinking") or "").strip().lower()
        req_thinking = thinking.strip().lower()
        if eff_harness != "pi":
            if live_thinking == "off":
                live_thinking = ""
            if req_thinking == "off":
                req_thinking = ""
        thinking_known = bool(item.get("thinking_known") or live_thinking or live_harness or live_model)
        if not thinking_known:
            diff["thinking"] = {"live": None, "requested": req_thinking}
        elif live_thinking != req_thinking:
            diff["thinking"] = {"live": live_thinking, "requested": req_thinking}
    if bypass_permissions is not None:
        live_bypass = item.get("bypass_permissions")
        if live_bypass is None or bool(live_bypass) != bool(bypass_permissions):
            diff["bypass_permissions"] = {
                "live": None if live_bypass is None else bool(live_bypass),
                "requested": bool(bypass_permissions),
            }
    return diff


def claim_persistent_member(
    pool: list[dict[str, Any]],
    *,
    agent: str,
    project: str,
    machine: str,
    repo: str = "",
    prefer_lead: bool = False,
    harness: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
    bypass_permissions: bool | None = None,
    mismatches_out: list[dict[str, Any]] | None = None,
    enrich_runtime: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any] | None:
    """Claim and pop the first matching live persistent terminal from a pool."""
    check_runtime = any(val is not None for val in (harness, model, thinking, bypass_permissions))
    if prefer_lead:
        order = [i for i, it in enumerate(pool) if it["is_lead"]] + [
            i for i, it in enumerate(pool) if not it["is_lead"]
        ]
    else:
        order = list(range(len(pool)))

    for idx in order:
        item = pool[idx]
        if not (
            item["agent"] == agent
            and item["project"] == project
            and item["machine"] == machine
            and _repo_matches(str(item.get("repo") or ""), repo)
        ):
            continue
        needs_enrich = (
            (harness is not None and not str(item.get("harness") or "").strip())
            or (model is not None and not str(item.get("model") or "").strip())
            or (thinking is not None and not item.get("thinking_known") and not str(item.get("thinking") or "").strip())
            or (bypass_permissions is not None and item.get("bypass_permissions") is None)
        )
        if check_runtime and enrich_runtime is not None and needs_enrich:
            enrich_runtime(item)
        if check_runtime:
            diff = _runtime_mismatches(
                item,
                harness=harness,
                model=model,
                thinking=thinking,
                bypass_permissions=bypass_permissions,
            )
            if diff:
                if mismatches_out is not None:
                    mismatches_out.append(
                        {
                            "agent": agent,
                            "terminal": item["terminal"],
                            "run_id": str(item.get("run_id") or ""),
                            "mismatches": diff,
                        }
                    )
                continue
        return pool.pop(idx)
    return None


def select_persistent_target(
    pool: list[dict[str, Any]],
    snapshot_or_index: dict[str, Any] | TerminalIndex,
    *,
    agent: str,
    project: str = "",
    on_machine: str | None = None,
    default_machine: str = "local",
) -> dict[str, Any] | None:
    """Select the best live persistent terminal entry from a pool for bead assignment."""
    index = (
        snapshot_or_index
        if isinstance(snapshot_or_index, TerminalIndex)
        else TerminalIndex.from_snapshot(snapshot_or_index)
    )
    candidates = [item for item in pool if item["agent"] == agent]
    if on_machine is not None and on_machine.strip():
        raw_m = on_machine.strip()
        if index.identity_ctx is not None:
            target_machine = index.identity_ctx.normalize_machine(raw_m)
        else:
            target_machine = "local" if raw_m in ("", "local") else raw_m
        candidates = [item for item in candidates if item["machine"] == target_machine]
    if not candidates:
        return None

    if index.identity_ctx is not None:
        try:
            default_m = index.identity_ctx.normalize_machine(default_machine)
        except InvalidIdentityError:
            default_m = index.identity_ctx.own_machine
    else:
        default_m = "local" if (default_machine or "").strip() in ("", "local") else default_machine.strip()

    return min(
        candidates,
        key=lambda item: rank_persistent_candidate(
            item_project=str(item.get("project") or ""),
            item_machine=str(item.get("machine") or ""),
            term_status=index.status_of(str(item["terminal"])),
            project=project,
            preferred_machine=default_m,
            has_machine_filter=True,
        ),
    )


def _canonical_machine(machine_name: str, index: TerminalIndex) -> str:
    clean = (machine_name or "").strip()
    if index.identity_ctx is not None:
        return index.identity_ctx.normalize_machine(clean)
    local_aliases = index.local_aliases | {"local"}
    if not clean or clean in local_aliases:
        return index.default_local
    return clean


def _candidate_machine(
    run: dict[str, Any],
    term: dict[str, Any],
    index: TerminalIndex,
) -> str:
    term_addr = str(term.get("address") or "").strip()
    if "/" in term_addr:
        addr_prefix = term_addr.split("/", 1)[0].strip()
        if addr_prefix:
            return _canonical_machine(addr_prefix, index)
    term_machine = str(term.get("machine") or "").strip()
    if term_machine:
        return _canonical_machine(term_machine, index)
    run_machine = str(run.get("machine") or "").strip()
    if run_machine:
        return _canonical_machine(run_machine, index)
    return index.default_local


def _normalize_repo(repo: str) -> str:
    clean = (repo or "").strip()
    if clean in ("", "/"):
        return clean
    return clean.rstrip("/")


def _scope_description(project: str, machine: str, repo: str) -> str:
    parts: list[str] = []
    if project:
        parts.append(f"project={project}")
    if machine:
        parts.append(f"machine={machine}")
    if repo:
        parts.append(f"repo={repo}")
    return ", ".join(parts)


def select_persistent_run_target(
    active_runs: list[dict[str, Any]],
    snapshot: dict[str, Any],
    *,
    agent: str,
    project: str = "",
    machine: str = "",
    repo: str = "",
    allow_unscoped: bool = False,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
) -> tuple[dict[str, Any], dict[str, Any], TerminalIndex]:
    """Select the best `(run, terminal, index)` for a persistent automation/webhook dispatch."""
    clean_project = (project or "").strip()
    clean_machine = (machine or "").strip()
    clean_repo = _normalize_repo(repo)
    scope_desc = _scope_description(clean_project, clean_machine, clean_repo)
    no_live_msg = (
        f"no live persistent terminal for agent '{agent}' ({scope_desc})"
        if scope_desc
        else f"no live persistent terminal for agent '{agent}'"
    )

    active_persistent = [
        r
        for r in active_runs
        if (r.get("is_temp") is False)
        and r.get("identity_state", "canonical") == "canonical"
        and str(r.get("agent") or "").strip() == agent
    ]
    if not active_persistent:
        raise RuntimeError(no_live_msg)
    if not isinstance(snapshot, dict):
        raise RuntimeError(no_live_msg)

    index = TerminalIndex.from_snapshot(
        snapshot,
        hub_machine=hub_machine,
        active_runs=active_persistent,
        identity_ctx=identity_ctx,
    )
    if not index.live_terminals:
        raise RuntimeError(no_live_msg)

    matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for run in active_persistent:
        found_term = index.find_for_run(run, live_only=True)
        if found_term is not None:
            matched_pairs.append((run, found_term))

    if not matched_pairs:
        raise RuntimeError(no_live_msg)

    target_machine = _canonical_machine(clean_machine, index) if clean_machine else ""
    eligible_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for run, term in matched_pairs:
        labels = term.get("labels") or {}
        r_proj = str(run.get("project") or "").strip()
        if not r_proj and isinstance(labels, dict):
            r_proj = str(labels.get("team.project") or "").strip()
        if clean_project and r_proj != clean_project and not (allow_unscoped and r_proj == ""):
            continue

        if target_machine and _candidate_machine(run, term, index) != target_machine:
            continue

        if clean_repo:
            r_repo = _normalize_repo(str(run.get("repo") or ""))
            if not r_repo and isinstance(labels, dict):
                r_repo = _normalize_repo(str(labels.get("team.repo") or ""))
            if r_repo != clean_repo:
                continue

        eligible_pairs.append((run, term))

    if not eligible_pairs:
        raise RuntimeError(f"no eligible persistent terminal for agent '{agent}' matching scope ({scope_desc})")

    def _rank(pair: tuple[dict[str, Any], dict[str, Any]]) -> tuple[int, int, int, str]:
        r, term = pair
        t_status, _, _ = extract_status(term)
        labels = term.get("labels") or {}
        r_proj = str(r.get("project") or "").strip()
        if not r_proj and isinstance(labels, dict):
            r_proj = str(labels.get("team.project") or "").strip()
        return rank_persistent_candidate(
            item_project=r_proj,
            item_machine=_candidate_machine(r, term, index),
            term_status=t_status,
            started_at=str(r.get("started_at") or ""),
            project=clean_project,
            preferred_machine=target_machine,
            has_machine_filter=bool(target_machine),
        )

    best_run, best_term = min(eligible_pairs, key=_rank)
    return best_run, best_term, index


def dispatch_persistent_target(
    store: Any,
    target_spec: dict[str, Any],
    *,
    hc_runner: Callable[[list[str]], Any],
    hc_sender: Callable[[str, str], Any],
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    source_label: str = "automation",
) -> dict[str, Any]:
    """Send or queue a prompt to the best live persistent terminal for `target_spec['agent']`."""
    if str(target_spec.get("identity_state") or "canonical") == "unresolved":
        raise IdentityUnresolvedError("Target has unresolved identity and cannot be dispatched before repair")
    agent = str(target_spec.get("agent") or "").strip()
    prompt = str(target_spec.get("prompt") or "").strip()
    machine = str(target_spec.get("machine") or "").strip()
    if identity_ctx is not None or getattr(store, "strict_identity", False):
        machine = validate_durable_machine(machine, field_name="target.machine")
        if machine:
            if identity_ctx is None:
                raise IdentityUnavailableError(
                    f"Cannot route canonical machine '{machine}' without hub IdentityContext"
                )
            identity_ctx.route_for_machine(machine)
    project = str(target_spec.get("project") or "").strip()
    repo = str(target_spec.get("repo") or "").strip()
    allow_unscoped = bool(target_spec.get("allow_unscoped", False))

    active_runs = store.list_active_runs()
    snapshot = hc_runner(["ls", "--all", "--json"])
    best_run, best_term, index = select_persistent_run_target(
        active_runs,
        snapshot,
        agent=agent,
        project=project,
        machine=machine,
        repo=repo,
        allow_unscoped=allow_unscoped,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
    )

    run_id = str(best_run["id"])
    raw_addr = str(best_run.get("terminal") or best_term.get("address") or "").strip()
    r_mach = str(best_run.get("machine") or "").strip()
    if identity_ctx is not None or is_canonical_machine(r_mach):
        canonical_to = (
            qualify_run_terminal(r_mach, raw_addr, identity_ctx=identity_ctx)
            or str(best_term.get("address") or "").strip()
        )
    elif raw_addr and "/" not in raw_addr and r_mach and r_mach != "local":
        canonical_to = f"{r_mach}/{raw_addr}"
    else:
        canonical_to = raw_addr or str(best_term.get("address") or "").strip()

    try:
        send_addr = index.local_send_addr(
            str(best_term.get("address") or canonical_to).strip(),
            hub_machine=hub_machine,
        )
    except UnreachableMachineError:
        send_addr = ""
    target_machine = _candidate_machine(best_run, best_term, index)
    msg_project = project or str(best_run.get("project") or "").strip()
    term_status, _, _ = extract_status(best_term)
    term_name = str(best_term.get("name") or "").strip()

    from herdr_team.hub.delivery import deliver_persistent_dispatch

    return deliver_persistent_dispatch(
        store,
        index,
        run_id=run_id,
        agent=agent,
        prompt=prompt,
        canonical_to=canonical_to,
        send_addr=send_addr,
        target_machine=target_machine,
        term_status=term_status,
        term_name=term_name,
        msg_project=msg_project,
        source_label=source_label,
        hc_sender=hc_sender,
        hub_machine=hub_machine,
    )


def _resolve_dispatch_cli_machine(
    raw_machine: str,
    *,
    identity_ctx: IdentityContext | None,
    strict_identity: bool = False,
) -> str:
    """Translate a durable canonical machine via the executing hub's alias map for CLI launch."""
    clean = (raw_machine or "").strip()
    if not clean:
        return ""
    if identity_ctx is not None:
        canon = validate_durable_machine(clean, field_name="target.machine")
        alias = identity_ctx.route_for_machine(canon)
        return "local" if alias is None else alias
    if strict_identity:
        validate_durable_machine(clean, field_name="target.machine")
    if is_canonical_machine(clean):
        raise IdentityUnavailableError(f"Cannot route canonical machine '{clean}' without hub IdentityContext")
    return clean


def dispatch_team_target(
    target_spec: dict[str, Any],
    *,
    team_cli_runner: Callable[[list[str]], Any],
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
) -> dict[str, Any]:
    """Dispatch a `team` target mode via `team teams launch`."""
    if str(target_spec.get("identity_state") or "canonical") == "unresolved":
        raise IdentityUnresolvedError("Target has unresolved identity and cannot be dispatched before repair")
    team_slug = str(target_spec.get("team_slug") or "").strip()
    prompt = str(target_spec.get("prompt") or "").strip()
    machine = _resolve_dispatch_cli_machine(
        str(target_spec.get("machine") or ""),
        identity_ctx=identity_ctx,
        strict_identity=strict_identity,
    )
    repo = str(target_spec.get("repo") or "").strip()
    project = str(target_spec.get("project") or "").strip()
    bypass = bool(target_spec.get("bypass_permissions", False))

    cli_args = build_team_launch_cmd(
        team_slug,
        prompt,
        machine=machine,
        repo=repo,
        project=project,
        bypass_permissions=bypass,
    )
    res = team_cli_runner(cli_args)
    runs = res.get("runs") or []
    reused = res.get("reused") or []
    first_terminal = str(res.get("lead_terminal") or "")
    first_run_id = ""
    if runs and isinstance(runs[0], dict):
        r0 = runs[0]
        r0_run = r0.get("run") or {}
        if not first_terminal:
            first_terminal = str(r0.get("terminal") or r0_run.get("terminal") or "")
        first_run_id = str(r0_run.get("id") or r0.get("run_id") or "")
    elif reused and isinstance(reused[0], dict):
        if not first_terminal:
            first_terminal = str(reused[0].get("terminal") or "")
        first_run_id = str(reused[0].get("run_id") or "")
    mode_used = str(res.get("mode") or "")
    summary = (
        f"Launched team {team_slug}"
        + (f" ({mode_used})" if mode_used else "")
        + (f" -> {first_terminal}" if first_terminal else "")
    )
    return {
        "run_id": first_run_id,
        "terminal": first_terminal,
        "summary": summary,
    }


def dispatch_temp_target(
    target_spec: dict[str, Any],
    *,
    team_cli_runner: Callable[[list[str]], Any],
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
) -> dict[str, Any]:
    """Dispatch a `temp` target mode via `team spawn`."""
    if str(target_spec.get("identity_state") or "canonical") == "unresolved":
        raise IdentityUnresolvedError("Target has unresolved identity and cannot be dispatched before repair")
    agent = str(target_spec.get("agent") or "").strip()
    prompt = str(target_spec.get("prompt") or "").strip()
    machine = _resolve_dispatch_cli_machine(
        str(target_spec.get("machine") or ""),
        identity_ctx=identity_ctx,
        strict_identity=strict_identity,
    )
    repo = str(target_spec.get("repo") or "").strip()
    project = str(target_spec.get("project") or "").strip()
    bypass = bool(target_spec.get("bypass_permissions", False))

    cli_args = build_temp_spawn_cmd(
        agent,
        prompt,
        machine=machine,
        repo=repo,
        project=project,
        bypass_permissions=bypass,
    )
    res = team_cli_runner(cli_args)
    run_obj = res.get("run") or {}
    run_id = str(run_obj.get("id") or res.get("run_id") or "")
    terminal = str(res.get("terminal") or run_obj.get("terminal") or "")
    bead_id = str(run_obj.get("bead_id") or res.get("bead_id") or "")
    summary = f"Spawned {agent}" + (f" ({terminal})" if terminal else "")
    return {
        "run_id": run_id,
        "terminal": terminal,
        "bead_id": bead_id,
        "summary": summary,
    }


def dispatch_target(
    store: Any,
    target_spec: dict[str, Any],
    *,
    hc_runner: Callable[[list[str]], Any],
    hc_sender: Callable[[str, str], Any],
    team_cli_runner: Callable[[list[str]], Any],
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    source_label: str = "automation",
) -> dict[str, Any]:
    """Execute a `persistent`, `team`, or `temp` dispatch specification."""
    if str(target_spec.get("identity_state") or "canonical") == "unresolved":
        raise IdentityUnresolvedError("Target has unresolved identity and cannot be dispatched before repair")
    strict = bool(getattr(store, "strict_identity", False))
    target_mode = str(target_spec.get("target_mode") or "temp").strip().lower()
    if target_mode == "persistent":
        return dispatch_persistent_target(
            store,
            target_spec,
            hc_runner=hc_runner,
            hc_sender=hc_sender,
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            source_label=source_label,
        )
    if target_mode == "team":
        return dispatch_team_target(
            target_spec,
            team_cli_runner=team_cli_runner,
            identity_ctx=identity_ctx,
            strict_identity=strict,
        )
    return dispatch_temp_target(
        target_spec,
        team_cli_runner=team_cli_runner,
        identity_ctx=identity_ctx,
        strict_identity=strict,
    )


__all__ = [
    "AUTOMATION_TARGET_MODES",
    "_BEAD_BRIEF_DESC_LIMIT",
    "_BUSY_SEND_KINDS",
    "_BUSY_SEND_SUBSTRINGS",
    "_DEAD_SEND_KINDS",
    "_DEAD_SEND_RE",
    "_format_bead_brief",
    "build_assign_brief",
    "build_spawn_brief",
    "build_team_launch_cmd",
    "build_temp_spawn_cmd",
    "claim_persistent_member",
    "classify_send_error",
    "dispatch_persistent_target",
    "dispatch_target",
    "dispatch_team_target",
    "dispatch_temp_target",
    "invoke_hc_sender",
    "invoke_hc_sender_result",
    "rank_persistent_candidate",
    "select_persistent_run_target",
    "select_persistent_target",
    "validate_dispatch_target",
]
