"""Runbook dry-run preview, instantiation/launch, and finished-epic template extraction."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from herdr_team._runbook_extract import (
    _collect_descendants,
    _collect_subtree_blocks,
    _make_node_id,
    _sanitize_slug,
    save_epic_as_runbook,
)
from herdr_team._worktree_merge import validate_merge_branch
from herdr_team.agents import (
    AgentProfile,
    FileParseError,
    agent_from_dict,
    load_agent,
    parse_agent_markdown,
    resolve_capability_policy,
)
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubError
from herdr_team.identity import (
    IdentityContext,
    is_canonical_machine,
)
from herdr_team.runbooks import (
    RunbookTemplate,
    render_template_vars,
    runbook_to_dict,
    topological_order_beads,
)
from herdr_team.teams import (
    TeamPreset,
    load_team,
    team_from_dict,
    validate_project_slug,
)

logger = logging.getLogger(__name__)


def _load_team_soft(
    slug: str,
    cfg: TeamConfig,
    *,
    team_dirs: Sequence[str | Path] | None = None,
    hub_client: Any = None,
    store: Any = None,
) -> TeamPreset | None:
    dirs = list(team_dirs) if team_dirs is not None else [Path("teams"), Path(cfg.teams_dir).expanduser()]
    try:
        return load_team(slug, search_dirs=dirs)
    except (FileNotFoundError, FileParseError, ValueError):
        pass
    if store is not None:
        item = store.get_team(slug)
        if isinstance(item, dict):
            try:
                return team_from_dict(item, source_path=f"db:{slug}")
            except ValueError:
                pass
    if hub_client is not None and callable(getattr(hub_client, "get_team", None)):
        try:
            data = hub_client.get_team(slug)
            if isinstance(data, dict):
                return team_from_dict(data, source_path=f"hub:{slug}")
        except (HubError, FileParseError, ValueError, OSError) as exc:
            logger.debug("Hub team lookup failed for '%s': %s", slug, exc)
    return None


def _load_agent_soft(
    slug: str,
    cfg: TeamConfig,
    *,
    agent_dirs: Sequence[str | Path] | None = None,
    hub_client: Any = None,
) -> AgentProfile | None:
    dirs = list(agent_dirs) if agent_dirs is not None else [Path("agents"), Path(cfg.agents_dir).expanduser()]
    try:
        return load_agent(slug, search_dirs=dirs)
    except (FileNotFoundError, FileParseError, ValueError):
        pass
    if hub_client is not None and callable(getattr(hub_client, "get_agent", None)):
        try:
            data = hub_client.get_agent(slug)
            if isinstance(data, dict):
                raw_md = data.get("markdown")
                if isinstance(raw_md, str) and raw_md.strip():
                    return parse_agent_markdown(raw_md, source_path=f"hub:{slug}")
                return agent_from_dict(data, source_path=f"hub:{slug}")
        except (HubError, FileParseError, ValueError, OSError) as exc:
            logger.debug("Hub agent lookup failed for '%s': %s", slug, exc)
    return None


def _agent_uses_worktree(profile: AgentProfile | None, *, cfg: TeamConfig, no_worktree: bool) -> bool:
    if no_worktree:
        return False
    if profile is None:
        return True
    enforced = bool(profile.enforce_groups or cfg.enforce_capability_groups)
    policy = resolve_capability_policy(profile.groups)
    return not (enforced and policy["restricted"] and not policy["edit"])


def _probe_hub_slots(
    *,
    cfg: TeamConfig,
    hub_client: Any = None,
    store: Any = None,
) -> tuple[int, int]:
    hub_max = max(1, int(cfg.max_concurrent_runs))
    active_temp = 0
    if store is not None:
        hub_max = max(1, int(store.read_runtime_settings().max_concurrent_runs))
        active_temp = sum(1 for r in store.list_active_runs() if r.get("is_temp", True))
        return hub_max, active_temp
    if hub_client is not None and callable(getattr(hub_client, "get_snapshot", None)):
        try:
            snap = hub_client.get_snapshot()
            if isinstance(snap, dict):
                settings = snap.get("settings")
                if isinstance(settings, dict) and settings.get("max_concurrent_runs"):
                    hub_max = max(1, int(settings["max_concurrent_runs"]))
                runs = snap.get("runs")
                if isinstance(runs, list):
                    active_temp = sum(
                        1
                        for r in runs
                        if isinstance(r, dict)
                        and r.get("status") in ("starting", "running", "launch_stalled", "exited_unreported")
                        and r.get("is_temp", True)
                    )
        except (HubError, ValueError, TypeError, OSError) as exc:
            logger.debug("Snapshot slot probe failed: %s", exc)
    return hub_max, active_temp


def _probe_machines_status(hc_runner: Any = None) -> tuple[set[str], set[str], bool]:
    if hc_runner is None:
        return set(), set(), False
    try:
        snap = hc_runner(["ls", "--all", "--json"])
    except Exception:
        return set(), set(), False
    if not isinstance(snap, dict):
        return set(), set(), False
    online: set[str] = {"local"}
    offline: set[str] = set()
    for m in snap.get("machines") or ():
        if not isinstance(m, Mapping):
            continue
        mid = str(m.get("id") or m.get("name") or "").strip()
        if not mid:
            continue
        connected = m.get("connected", True)
        if connected is False or str(m.get("status") or "").lower() in ("offline", "disconnected"):
            offline.add(mid)
        else:
            online.add(mid)
    return online, offline, True


def preview_runbook(
    runbook: RunbookTemplate,
    *,
    cfg: TeamConfig,
    title: str = "",
    project: str | None = None,
    repo: str | None = None,
    machine: str | None = None,
    mode: str | None = None,
    merge_into: str | None = None,
    auto_merge: bool | None = None,
    max_concurrent_runs: int | None = None,
    no_worktree: bool = False,
    hub_client: Any = None,
    store: Any = None,
    hc_runner: Any = None,
    team_dirs: Sequence[str | Path] | None = None,
    agent_dirs: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Build a non-mutating dry-run preview of a runbook (DAG, team, agents, machines, slots, worktrees)."""
    warnings: list[str] = []
    blockers: list[str] = []

    eff_project_raw = runbook.project if project is None else project
    try:
        eff_project = validate_project_slug(eff_project_raw or "", allow_empty=True)
    except ValueError as exc:
        eff_project = str(eff_project_raw or "")
        blockers.append(str(exc))

    eff_mode = (mode or runbook.launch_mode or "wave").strip().lower()
    if eff_mode not in ("wave", "lead", "team", "fanout"):
        blockers.append(f"Invalid launch mode '{eff_mode}'")

    eff_merge_into = (merge_into if merge_into is not None else runbook.merge_into or "main").strip()
    if eff_mode == "wave":
        try:
            eff_merge_into = validate_merge_branch(eff_merge_into)
        except Exception as exc:
            blockers.append(f"Invalid merge_into branch '{eff_merge_into}': {exc}")

    eff_auto_merge = runbook.auto_merge if auto_merge is None else bool(auto_merge)

    team_preset = _load_team_soft(
        runbook.team,
        cfg,
        team_dirs=team_dirs,
        hub_client=hub_client,
        store=store,
    )
    if team_preset is None:
        blockers.append(f"Team preset '{runbook.team}' not found")

    eff_machine = (
        (machine or "").strip()
        or (runbook.default_machine or "").strip()
        or (team_preset.default_machine if team_preset else None)
        or cfg.default_machine
        or "local"
    )
    eff_repo = (
        (repo if repo is not None else "")
        or runbook.repo
        or (team_preset.repo if team_preset else "")
        or cfg.resolve_repo(None, eff_machine)
    ).strip()

    eff_title = (title or "").strip() or runbook.name
    tpl_vars: dict[str, Any] = {
        "title": eff_title,
        "topic": eff_title,
        "project": eff_project,
        "repo": eff_repo,
        "merge_into": eff_merge_into,
        "runbook": runbook.slug,
        "team": runbook.team,
    }

    ordered_beads = topological_order_beads(runbook.beads)
    bead_agent_slugs = {b.agent for b in ordered_beads if b.agent}
    team_agent_slugs: set[str] = set()
    if team_preset is not None:
        team_agent_slugs = {m.agent for m in team_preset.members}
        if team_preset.lead:
            team_agent_slugs.add(team_preset.lead)
    all_agent_slugs = sorted(bead_agent_slugs | team_agent_slugs)

    profiles: dict[str, AgentProfile] = {}
    agent_rows: list[dict[str, Any]] = []
    for slug in all_agent_slugs:
        prof = _load_agent_soft(slug, cfg, agent_dirs=agent_dirs, hub_client=hub_client)
        if prof is not None:
            profiles[slug] = prof
            agent_rows.append(
                {
                    "slug": slug,
                    "found": True,
                    "harness": prof.harness,
                    "model": prof.model,
                    "thinking": prof.thinking,
                    "machine": prof.default_machine or eff_machine,
                    "enforce_groups": bool(prof.enforce_groups or cfg.enforce_capability_groups),
                    "worktree_enabled": _agent_uses_worktree(prof, cfg=cfg, no_worktree=no_worktree),
                }
            )
        else:
            warnings.append(f"Agent profile '{slug}' not found locally or on hub")
            agent_rows.append(
                {
                    "slug": slug,
                    "found": False,
                    "harness": "",
                    "model": "",
                    "thinking": "",
                    "machine": eff_machine,
                    "enforce_groups": False,
                    "worktree_enabled": not no_worktree,
                }
            )

    rendered_beads: list[dict[str, Any]] = []
    initial_ready_count = 0
    worktree_planned_count = 0
    for b in ordered_beads:
        prof = profiles.get(b.agent) if b.agent else None
        wt_planned = _agent_uses_worktree(prof, cfg=cfg, no_worktree=no_worktree)
        if wt_planned:
            worktree_planned_count += 1
        ready_initially = len(b.depends_on) == 0
        if ready_initially:
            initial_ready_count += 1
        labels = list(b.labels)
        if eff_project and f"project:{eff_project}" not in labels:
            labels.append(f"project:{eff_project}")
        if b.phase and f"phase:{b.phase}" not in labels:
            labels.append(f"phase:{b.phase}")
        if b.agent and f"agent:{b.agent}" not in labels:
            labels.append(f"agent:{b.agent}")
        for g in b.gates:
            glbl = f"gate:{g}"
            if glbl not in labels:
                labels.append(glbl)
        rendered_beads.append(
            {
                "id": b.id,
                "title": render_template_vars(b.title, tpl_vars),
                "description": render_template_vars(b.description, tpl_vars),
                "issue_type": b.issue_type,
                "priority": b.priority,
                "phase": b.phase,
                "agent": b.agent,
                "parent": b.parent,
                "depends_on": list(b.depends_on),
                "labels": labels,
                "gates": list(b.gates),
                "exit_criteria": [render_template_vars(c, tpl_vars) for c in b.exit_criteria],
                "ready_initially": ready_initially,
                "worktree_planned": wt_planned,
            }
        )

    epic_labels = [f"runbook:{runbook.slug}", *runbook.epic.labels]
    if eff_project and f"project:{eff_project}" not in epic_labels:
        epic_labels.append(f"project:{eff_project}")
    rendered_epic = {
        "title": render_template_vars(runbook.epic.title, tpl_vars),
        "description": render_template_vars(runbook.epic.description, tpl_vars),
        "issue_type": "epic",
        "priority": runbook.epic.priority,
        "labels": epic_labels,
    }

    hub_max, active_temp = _probe_hub_slots(cfg=cfg, hub_client=hub_client, store=store)
    req_mcr = max_concurrent_runs if max_concurrent_runs is not None else runbook.max_concurrent_runs
    eff_mcr = min(hub_max, max(1, int(req_mcr))) if req_mcr is not None else hub_max
    avail_slots = max(0, min(hub_max - active_temp, eff_mcr))
    will_queue = max(0, initial_ready_count - avail_slots)
    if eff_mode == "wave" and avail_slots == 0:
        warnings.append(
            f"All {hub_max} temp run slot(s) currently active; initial ready beads ({initial_ready_count}) will queue"
        )
    if not eff_repo and not no_worktree:
        warnings.append("No repo path resolved; provide --repo before launching worktree workers")

    machines_involved: list[str] = [eff_machine]
    if team_preset is not None:
        for m in team_preset.members:
            mm = m.machine or ""
            if mm and mm not in machines_involved:
                machines_involved.append(mm)
    online_m, offline_m, hc_probed = _probe_machines_status(hc_runner)
    machine_rows = []
    for mid in machines_involved:
        status = "unknown"
        if hc_probed:
            status = "offline" if mid in offline_m else ("online" if (mid in online_m or mid == "local") else "unknown")
        machine_rows.append({"machine": mid, "status": status})

    wt_root = cfg.resolve_worktree_root(eff_machine)
    return {
        "runbook": runbook_to_dict(runbook),
        "title": eff_title,
        "project": eff_project,
        "repo": eff_repo,
        "machine": eff_machine,
        "mode": eff_mode,
        "merge_into": eff_merge_into,
        "auto_merge": eff_auto_merge,
        "epic": rendered_epic,
        "beads": rendered_beads,
        "team": {
            "slug": runbook.team,
            "found": team_preset is not None,
            "name": team_preset.name if team_preset else runbook.team,
            "launch_mode": team_preset.launch_mode if team_preset else eff_mode,
            "lead": team_preset.lead if team_preset else None,
            "member_count": len(team_preset.members) if team_preset else 0,
        },
        "agents": agent_rows,
        "machines": machine_rows,
        "slots": {
            "hub_max_concurrent_runs": hub_max,
            "active_temp_runs": active_temp,
            "requested_max_concurrent_runs": req_mcr,
            "effective_max_concurrent_runs": eff_mcr,
            "available_slots": avail_slots,
            "initial_ready_count": initial_ready_count,
            "will_queue_count": will_queue,
        },
        "worktrees": {
            "enabled": not no_worktree,
            "repo": eff_repo,
            "worktree_root": wt_root,
            "estimated_count": worktree_planned_count,
            "merge_into": eff_merge_into,
            "auto_merge": eff_auto_merge,
        },
        "phases": [{"id": p.id, "label": p.label} for p in runbook.phases],
        "gates": [{"name": g.name, "kind": g.kind, "cmd": g.cmd, "required": g.required} for g in runbook.gates],
        "exit_criteria": [render_template_vars(c, tpl_vars) for c in runbook.exit_criteria],
        "warnings": warnings,
        "blockers": blockers,
    }


def _resolve_wave_fallback_agent(team_preset: TeamPreset | None, beads: Sequence[Mapping[str, Any]]) -> str:
    if team_preset is not None:
        if team_preset.lead:
            return team_preset.lead
        if team_preset.members:
            return team_preset.members[0].agent
    for b in beads:
        a = str(b.get("agent") or "").strip()
        if a:
            return a
    return "coder"


def _resolve_hub_machine_for_wave(
    raw_machine: str,
    *,
    identity_ctx: IdentityContext | None = None,
    hc_runner: Any = None,
    strict_identity: bool = False,
) -> str:
    clean = (raw_machine or "").strip()
    if not clean:
        return ""
    if is_canonical_machine(clean):
        return clean
    if identity_ctx is not None:
        return identity_ctx.normalize_machine(clean)
    if hc_runner is not None:
        from herdr_team.identity import discover_identity_context

        try:
            ctx = discover_identity_context(hc_runner=hc_runner)
            return ctx.normalize_machine(clean)
        except Exception:
            if strict_identity:
                raise
    if strict_identity:
        raise ValueError(f"Cannot resolve machine '{clean}' to canonical core:<id> without identity context")
    return "" if clean == "local" else clean


def _create_wave_automation(
    *,
    store: Any,
    hub_client: Any,
    runbook: Any,
    epic_id: str,
    fallback_agent: str,
    hub_mach: str,
    eff_repo: str,
    eff_project: str,
    eff_merge_into: str,
    eff_auto_merge: bool,
    eff_mcr: int | None,
    bypass_permissions: bool,
    no_worktree: bool,
) -> dict[str, Any] | None:
    auto_name = f"Runbook {runbook.slug}: {epic_id}"
    if store is not None:
        return store.create_automation(
            name=auto_name,
            agent=fallback_agent,
            prompt="",
            machine=hub_mach,
            repo=eff_repo,
            enabled=True,
            target_mode="temp",
            project=eff_project,
            bypass_permissions=bypass_permissions,
            no_worktree=no_worktree,
            kind="wave",
            epic_id=epic_id,
            merge_into=eff_merge_into,
            auto_merge=eff_auto_merge,
            max_concurrent_runs=eff_mcr,
        )
    if hub_client is not None:
        return hub_client.create_wave_automation(
            auto_name,
            epic_id=epic_id,
            merge_into=eff_merge_into,
            agent=fallback_agent,
            machine=hub_mach,
            repo=eff_repo,
            enabled=True,
            target_mode="temp",
            project=eff_project,
            bypass_permissions=bypass_permissions,
            no_worktree=no_worktree,
            auto_merge=eff_auto_merge,
            max_concurrent_runs=eff_mcr,
        )
    return None


def _validate_launch_dependencies(
    *,
    eff_mode: str,
    no_start: bool,
    store: Any,
    hub_client: Any,
    team_launcher: Callable[..., dict[str, Any]] | None,
) -> None:
    if no_start:
        return
    if eff_mode == "wave":
        if store is None and hub_client is None:
            raise ValueError("store or hub_client is required to launch a wave runbook")
        return
    if team_launcher is None and hub_client is None:
        raise ValueError("team_launcher or hub_client is required to launch a team runbook")


def launch_runbook(
    runbook: RunbookTemplate,
    *,
    cfg: TeamConfig,
    bd_client: Any,
    hub_client: Any = None,
    store: Any = None,
    hc_runner: Any = None,
    cmd_runner: Any = None,
    title: str = "",
    project: str | None = None,
    repo: str | None = None,
    machine: str | None = None,
    mode: str | None = None,
    merge_into: str | None = None,
    auto_merge: bool | None = None,
    max_concurrent_runs: int | None = None,
    no_worktree: bool = False,
    bypass_permissions: bool = False,
    no_start: bool = False,
    dry_run: bool = False,
    team_launcher: Callable[..., dict[str, Any]] | None = None,
    identity_ctx: IdentityContext | None = None,
    team_dirs: Sequence[str | Path] | None = None,
    agent_dirs: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Preview (`dry_run=True`) or materialize and launch a runbook epic + DAG + wave/team."""
    preview = preview_runbook(
        runbook,
        cfg=cfg,
        title=title,
        project=project,
        repo=repo,
        machine=machine,
        mode=mode,
        merge_into=merge_into,
        auto_merge=auto_merge,
        max_concurrent_runs=max_concurrent_runs,
        no_worktree=no_worktree,
        hub_client=hub_client,
        store=store,
        hc_runner=hc_runner,
        team_dirs=team_dirs,
        agent_dirs=agent_dirs,
    )
    if dry_run:
        return {"dry_run": True, **preview}

    if preview["blockers"]:
        raise ValueError("; ".join(preview["blockers"]))
    if bd_client is None:
        raise ValueError("bd_client is required to launch a runbook")
    eff_mode = preview["mode"]
    _validate_launch_dependencies(
        eff_mode=eff_mode, no_start=no_start, store=store, hub_client=hub_client, team_launcher=team_launcher
    )

    eff_project = preview["project"]
    eff_repo = preview["repo"]
    eff_machine = preview["machine"]
    eff_merge_into = preview["merge_into"]
    eff_auto_merge = bool(preview["auto_merge"])
    eff_mcr = preview["slots"]["requested_max_concurrent_runs"]

    epic_spec = preview["epic"]
    epic_desc_parts = [epic_spec["description"]] if epic_spec["description"] else []
    if preview["gates"]:
        gate_names = ", ".join(g["name"] for g in preview["gates"])
        epic_desc_parts.append(f"Gates: {gate_names}")
    if preview["exit_criteria"]:
        epic_desc_parts.append("Exit Criteria:\n" + "\n".join(f"- {c}" for c in preview["exit_criteria"]))
    epic_desc = "\n\n".join(part for part in epic_desc_parts if part)

    created_epic = bd_client.create_issue(
        title=epic_spec["title"],
        issue_type="epic",
        description=epic_desc or None,
        priority=epic_spec["priority"],
        labels=epic_spec["labels"] or None,
    )
    epic_id = str(created_epic.get("id") or "").strip()
    if not epic_id:
        raise RuntimeError("bd create_issue did not return an epic id")

    node_to_bead_id: dict[str, str] = {}
    created_beads: list[dict[str, Any]] = []
    for node in preview["beads"]:
        desc_parts = [node["description"]] if node["description"] else []
        if node["gates"]:
            desc_parts.append(f"Required gates: {', '.join(node['gates'])}")
        if node["exit_criteria"]:
            desc_parts.append("Exit criteria:\n" + "\n".join(f"- {c}" for c in node["exit_criteria"]))
        parent_bid = node_to_bead_id.get(node["parent"], epic_id)
        created_child = bd_client.create_issue(
            title=node["title"],
            issue_type=node["issue_type"],
            description="\n\n".join(desc_parts) or None,
            priority=node["priority"],
            labels=node["labels"] or None,
            assignee=node["agent"] or None,
            parent_id=parent_bid,
        )
        child_id = str(created_child.get("id") or "").strip()
        if not child_id:
            raise RuntimeError(f"bd create_issue did not return an id for template node '{node['id']}'")
        node_to_bead_id[node["id"]] = child_id
        created_beads.append(
            {
                "template_id": node["id"],
                "bead_id": child_id,
                "parent_id": parent_bid,
                "phase": node["phase"],
                "agent": node["agent"],
                "title": node["title"],
                "depends_on": list(node["depends_on"]),
            }
        )

    created_deps: list[dict[str, str]] = []
    for node in preview["beads"]:
        bid = node_to_bead_id[node["id"]]
        for dep_tpl_id in node["depends_on"]:
            dep_bid = node_to_bead_id[dep_tpl_id]
            bd_client.add_dependency(bid, dep_bid, dep_type="blocks")
            created_deps.append({"issue_id": bid, "depends_on_id": dep_bid, "type": "blocks"})

    automation_res: dict[str, Any] | None = None
    team_launch_res: dict[str, Any] | None = None
    team_preset = _load_team_soft(
        runbook.team,
        cfg,
        team_dirs=team_dirs,
        hub_client=hub_client,
        store=store,
    )

    if not no_start:
        if eff_mode == "wave":
            fallback_agent = _resolve_wave_fallback_agent(team_preset, preview["beads"])
            strict = bool(getattr(store, "strict_identity", False)) if store is not None else False
            hub_mach = _resolve_hub_machine_for_wave(
                eff_machine,
                identity_ctx=identity_ctx,
                hc_runner=hc_runner,
                strict_identity=strict,
            )
            automation_res = _create_wave_automation(
                store=store,
                hub_client=hub_client,
                runbook=runbook,
                epic_id=epic_id,
                fallback_agent=fallback_agent,
                hub_mach=hub_mach,
                eff_repo=eff_repo,
                eff_project=eff_project,
                eff_merge_into=eff_merge_into,
                eff_auto_merge=eff_auto_merge,
                eff_mcr=eff_mcr,
                bypass_permissions=bypass_permissions,
                no_worktree=no_worktree,
            )
        else:
            if team_launcher is None:
                from herdr_team.commands.teams import launch_team

                team_launcher = launch_team
            team_launch_res = team_launcher(
                slug=runbook.team,
                bead_id=epic_id,
                cfg=cfg,
                hub_client=hub_client,
                bd_client=bd_client,
                on=eff_machine,
                repo=eff_repo or None,
                project=eff_project or None,
                mode=eff_mode,
                no_worktree=no_worktree,
                bypass_permissions=bypass_permissions,
                hc_runner=hc_runner,
                cmd_runner=cmd_runner,
                agent_dirs=list(agent_dirs) if agent_dirs is not None else None,
                team_dirs=list(team_dirs) if team_dirs is not None else None,
                identity_ctx=identity_ctx,
            )

    runbook_run_rec: dict[str, Any] | None = None
    rr_payload = {
        "runbook_slug": runbook.slug,
        "epic_id": epic_id,
        "team_slug": runbook.team,
        "mode": eff_mode,
        "automation_id": str((automation_res or {}).get("id") or ""),
        "project": eff_project,
        "repo": eff_repo,
        "merge_into": eff_merge_into,
        "phases": preview["phases"],
        "gates": preview["gates"],
        "exit_criteria": preview["exit_criteria"],
        "status": "paused" if no_start else "active",
    }
    if store is not None and hasattr(store, "create_runbook_run"):
        runbook_run_rec = store.create_runbook_run(**rr_payload)
    elif hub_client is not None and hasattr(hub_client, "create_runbook_run"):
        try:
            runbook_run_rec = hub_client.create_runbook_run(rr_payload)
        except (HubError, ValueError, OSError) as exc:
            logger.debug("create_runbook_run skipped: %s", exc)

    return {
        "dry_run": False,
        "runbook": runbook.slug,
        "epic_id": epic_id,
        "epic": created_epic,
        "beads": created_beads,
        "dependencies": created_deps,
        "mode": eff_mode,
        "automation": automation_res,
        "team_launch": team_launch_res,
        "runbook_run": runbook_run_rec,
        "phases": preview["phases"],
        "gates": preview["gates"],
        "exit_criteria": preview["exit_criteria"],
    }


__all__ = [
    "_agent_uses_worktree",
    "_collect_descendants",
    "_collect_subtree_blocks",
    "_load_agent_soft",
    "_load_team_soft",
    "_make_node_id",
    "_probe_hub_slots",
    "_probe_machines_status",
    "_resolve_hub_machine_for_wave",
    "_resolve_wave_fallback_agent",
    "_sanitize_slug",
    "launch_runbook",
    "preview_runbook",
    "save_epic_as_runbook",
]
