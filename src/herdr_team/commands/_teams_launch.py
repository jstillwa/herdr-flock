"""Team launch mode executors (`team`, `lead`, `fanout`)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from herdr_team._runtime_fingerprint import effective_runtime_settings
from herdr_team.agents import AgentProfile
from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands._common import CliError, _resolve_machine_label
from herdr_team.commands._teams_batches import (
    build_lead_task,
    dispatch_reused_lead,
    make_runtime_enricher,
    notify_floor_teammates,
    persist_batch,
    raise_partial_launch_error,
    resolve_floor_member_machine,
    resolve_lead_launch_target,
    resolve_lead_slug,
    resolve_target_repo,
)
from herdr_team.config import TeamConfig
from herdr_team.dispatch import claim_persistent_member
from herdr_team.herdr import HcRunner, HerdrError, hc_label, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, IdentityError, InvalidIdentityError
from herdr_team.teams import TeamPreset
from herdr_team.terminals import TerminalIndex

_LAUNCH_STEP_ERRORS = (
    CliError,
    HerdrError,
    HubError,
    BeadsError,
    IdentityError,
    OSError,
    subprocess.SubprocessError,
    ValueError,
    RuntimeError,
)


def launch_floor_team(
    *,
    preset: TeamPreset,
    clean_bead_id: str | None,
    effective_project: str,
    effective_repo: str | None = None,
    extra_task: str,
    title: str | None = None,
    on: str | None,
    roster_prompt: str,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None,
    agents_by_slug: dict[str, AgentProfile],
    agent_dirs: list[str | Path] | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    spawn: Callable[..., dict[str, Any]],
    validated_overrides: dict[str, dict[str, Any]] | None = None,
    identity_ctx: IdentityContext,
    batch: dict[str, Any],
    resumed: bool,
) -> dict[str, Any]:
    if clean_bead_id and bd_client is None:
        raise ValueError("bd_client is required when bead_id is provided")

    overrides = validated_overrides or {}
    snapshot = identity_ctx.enrich_snapshot(hc_ls(all_terminals=True, runner=hc_runner))
    all_runs = hub_client.list_runs(status="running", limit=500) + hub_client.list_runs(status="starting", limit=500)
    live_index = TerminalIndex.from_snapshot(
        snapshot,
        active_runs=all_runs,
        identity_ctx=identity_ctx,
    )
    live_pool = live_index.collect_persistent_terminals()
    enrich_runtime = make_runtime_enricher(hc_runner, identity_ctx)
    mismatches: list[dict[str, Any]] = []
    batch_members: list[dict[str, Any]] = batch["members"]

    lead_slug = resolve_lead_slug(preset)
    lead_member = next((m for m in preset.members if m.agent == lead_slug), None)
    _spawns_lead, lead_on = resolve_lead_launch_target("team", preset, on, overrides, clean_bead_id)
    lead_profile = agents_by_slug[lead_slug]
    lead_runtime = effective_runtime_settings(lead_profile)
    lead_machine_target = identity_ctx.normalize_machine(_resolve_machine_label(lead_on, lead_profile, cfg))
    lead_repo_target = resolve_target_repo(cfg, effective_repo, lead_machine_target, identity_ctx)

    spawned_runs: list[dict[str, Any]] = []
    reused_list: list[dict[str, Any]] = []
    lead_slot = batch_members[0]
    matched_lead = claim_persistent_member(
        live_pool,
        agent=lead_slug,
        project=effective_project,
        machine=lead_machine_target,
        repo=lead_repo_target,
        prefer_lead=True,
        harness=lead_runtime["harness"],
        model=lead_runtime["model"],
        thinking=lead_runtime["thinking"],
        bypass_permissions=lead_runtime["bypass_permissions"],
        mismatches_out=mismatches,
        enrich_runtime=enrich_runtime,
    )
    if matched_lead is not None:
        if clean_bead_id:
            assert bd_client is not None
            bd_client.get_issue(clean_bead_id, include_comments=False)
        lead_terminal = matched_lead["terminal"]
        if title:
            try:
                route_addr = identity_ctx.route_for_terminal(lead_terminal)
                hc_label(route_addr, {"team.title": title}, runner=hc_runner)
            except (HerdrError, OSError, subprocess.SubprocessError, InvalidIdentityError):
                pass
        lead_was_started = bool(batch.get("lead_was_started", False))
        lead_role = lead_member.role if lead_member and lead_member.role else lead_profile.role
        reused_list.append({**matched_lead, "role": lead_role, "is_lead": True})
        lead_slot["reused"] = True
        lead_slot["run_id"] = str(matched_lead.get("run_id") or "")
        lead_slot["terminal"] = lead_terminal
        lead_slot["status"] = "reused"
        lead_slot.pop("error", None)
        persist_batch(hub_client, batch, lead_terminal=lead_terminal, members=batch_members)
    else:
        try:
            spawned_lead = spawn(
                agent=lead_slug,
                bead_id=clean_bead_id,
                on=lead_on,
                extra_sections=[roster_prompt],
                task_extra=build_lead_task(preset.slug, clean_bead_id, extra_task),
                is_lead=True,
                is_persistent=True,
                title=title,
            )
        except _LAUNCH_STEP_ERRORS as exc:
            lead_slot["status"] = "failed"
            lead_slot["error"] = str(exc)
            persist_batch(hub_client, batch, status="failed", last_error=str(exc), members=batch_members)
            raise_partial_launch_error(
                exc,
                batch=batch,
                team_slug=preset.slug,
                mode="team",
                runs=spawned_runs,
                reused=reused_list,
                mismatches=mismatches,
                failed_member={"slot": 0, "agent": lead_slug, "error": str(exc)},
            )
        spawned_runs.append(spawned_lead)
        lead_terminal = str(spawned_lead.get("terminal") or "")
        lead_was_started = True
        lead_slot["reused"] = False
        lead_slot["run_id"] = str((spawned_lead.get("run") or {}).get("id") or "")
        lead_slot["terminal"] = lead_terminal
        lead_slot["status"] = "launched"
        lead_slot.pop("error", None)
        persist_batch(
            hub_client,
            batch,
            lead_terminal=lead_terminal,
            lead_was_started=True,
            lead_dispatched=True,
            members=batch_members,
        )

    live_teammates: list[dict[str, str]] = []
    slot_idx = 1
    for member in preset.members:
        if member.agent == lead_slug:
            continue
        member_on = resolve_floor_member_machine(overrides.get(member.agent), on=on, member=member, preset=preset)
        member_profile = agents_by_slug[member.agent]
        member_runtime = effective_runtime_settings(member_profile)
        member_machine = identity_ctx.normalize_machine(_resolve_machine_label(member_on, member_profile, cfg))
        member_repo_target = resolve_target_repo(cfg, effective_repo, member_machine, identity_ctx)
        member_role = member.role or member_profile.role
        member_task = member.prompt.strip() or None

        for _ in range(member.count):
            slot = batch_members[slot_idx]
            slot_idx += 1
            matched = claim_persistent_member(
                live_pool,
                agent=member.agent,
                project=effective_project,
                machine=member_machine,
                repo=member_repo_target,
                prefer_lead=False,
                harness=member_runtime["harness"],
                model=member_runtime["model"],
                thinking=member_runtime["thinking"],
                bypass_permissions=member_runtime["bypass_permissions"],
                mismatches_out=mismatches,
                enrich_runtime=enrich_runtime,
            )
            if matched is not None:
                reused_list.append({**matched, "role": member_role, "is_lead": False})
                term_addr = matched["terminal"]
                slot["reused"] = True
                slot["run_id"] = str(matched.get("run_id") or "")
                slot["terminal"] = term_addr
                slot["status"] = "reused"
                slot.pop("error", None)
                persist_batch(hub_client, batch, members=batch_members)
            else:
                try:
                    res = spawn(
                        agent=member.agent,
                        bead_id=None,
                        on=member_on,
                        lead=lead_terminal,
                        parent_addr=lead_terminal,
                        task_extra=member_task,
                        extra_sections=[roster_prompt],
                        is_lead=False,
                        is_persistent=True,
                    )
                except _LAUNCH_STEP_ERRORS as exc:
                    slot["status"] = "failed"
                    slot["error"] = str(exc)
                    persist_batch(
                        hub_client,
                        batch,
                        status="failed",
                        last_error=str(exc),
                        members=batch_members,
                    )
                    raise_partial_launch_error(
                        exc,
                        batch=batch,
                        team_slug=preset.slug,
                        mode="team",
                        lead_terminal=lead_terminal,
                        runs=spawned_runs,
                        reused=reused_list,
                        mismatches=mismatches,
                        failed_member={"slot": slot["slot"], "agent": member.agent, "error": str(exc)},
                    )
                spawned_runs.append(res)
                term_addr = str(res.get("terminal") or "")
                slot["reused"] = False
                slot["run_id"] = str((res.get("run") or {}).get("id") or "")
                slot["terminal"] = term_addr
                slot["status"] = "launched"
                slot.pop("error", None)
                persist_batch(hub_client, batch, members=batch_members)
            live_teammates.append({"agent": member.agent, "terminal": term_addr, "role": member_role})

    lead_assignment: dict[str, Any] | None = None
    if lead_was_started:
        notify_floor_teammates(
            lead_terminal,
            preset.slug,
            live_teammates,
            hc_runner,
            identity_ctx=identity_ctx,
        )
    elif matched_lead is not None and not batch.get("lead_dispatched"):
        lead_ov_prompt = str((overrides.get(lead_slug) or {}).get("prompt") or "").strip()
        if clean_bead_id or extra_task.strip() or lead_ov_prompt:
            try:
                lead_assignment = dispatch_reused_lead(
                    matched_lead=matched_lead,
                    preset_slug=preset.slug,
                    lead_slug=lead_slug,
                    clean_bead_id=clean_bead_id,
                    extra_task=extra_task,
                    lead_ov_prompt=lead_ov_prompt,
                    live_teammates=live_teammates,
                    effective_project=effective_project,
                    cfg=cfg,
                    hub_client=hub_client,
                    bd_client=bd_client,
                    hc_runner=hc_runner,
                    cmd_runner=cmd_runner,
                    agent_dirs=agent_dirs,
                    identity_ctx=identity_ctx,
                    snapshot=snapshot,
                    all_runs=all_runs,
                )
            except _LAUNCH_STEP_ERRORS as exc:
                lead_slot["status"] = "failed"
                lead_slot["error"] = str(exc)
                persist_batch(
                    hub_client,
                    batch,
                    status="failed",
                    last_error=str(exc),
                    members=batch_members,
                )
                raise_partial_launch_error(
                    exc,
                    batch=batch,
                    team_slug=preset.slug,
                    mode="team",
                    lead_terminal=lead_terminal,
                    runs=spawned_runs,
                    reused=reused_list,
                    mismatches=mismatches,
                    failed_member={"slot": 0, "agent": lead_slug, "error": str(exc)},
                )
            if lead_assignment is not None:
                reused_list[0]["assignment"] = lead_assignment
                persist_batch(
                    hub_client,
                    batch,
                    lead_dispatched=True,
                    members=batch_members,
                )

    persist_batch(hub_client, batch, status="completed", members=batch_members)
    result: dict[str, Any] = {
        "team": preset.slug,
        "project": effective_project,
        "mode": "team",
        "batch_id": str(batch.get("id") or ""),
        "resumed": resumed,
        "lead_terminal": lead_terminal,
        "runs": spawned_runs,
        "reused": reused_list,
        "mismatches": mismatches,
    }
    if lead_assignment is not None:
        result["lead_assignment"] = lead_assignment
    if title:
        result["title"] = title
    return result


def launch_lead_only(
    *,
    preset: TeamPreset,
    clean_bead_id: str | None,
    effective_project: str,
    effective_machine: str | None,
    extra_task: str,
    title: str | None = None,
    roster_prompt: str,
    hub_client: HubClient,
    spawn: Callable[..., dict[str, Any]],
    batch: dict[str, Any],
    resumed: bool,
) -> dict[str, Any]:
    lead_slug = resolve_lead_slug(preset)
    batch_members: list[dict[str, Any]] = batch["members"]
    lead_slot = batch_members[0]
    try:
        spawned = spawn(
            agent=lead_slug,
            bead_id=clean_bead_id,
            on=effective_machine,
            extra_sections=[roster_prompt],
            task_extra=build_lead_task(preset.slug, clean_bead_id, extra_task),
            is_lead=True,
            title=title,
        )
    except _LAUNCH_STEP_ERRORS as exc:
        lead_slot["status"] = "failed"
        lead_slot["error"] = str(exc)
        persist_batch(hub_client, batch, status="failed", last_error=str(exc), members=batch_members)
        raise_partial_launch_error(
            exc,
            batch=batch,
            team_slug=preset.slug,
            mode="lead",
            failed_member={"slot": 0, "agent": lead_slug, "error": str(exc)},
        )
    lead_slot["run_id"] = str((spawned.get("run") or {}).get("id") or "")
    lead_slot["terminal"] = str(spawned.get("terminal") or "")
    lead_slot["status"] = "launched"
    lead_slot.pop("error", None)
    persist_batch(
        hub_client,
        batch,
        status="completed",
        lead_terminal=lead_slot["terminal"],
        lead_was_started=True,
        lead_dispatched=True,
        members=batch_members,
    )
    out: dict[str, Any] = {
        "team": preset.slug,
        "project": effective_project,
        "mode": "lead",
        "batch_id": str(batch.get("id") or ""),
        "resumed": resumed,
        "runs": [spawned],
    }
    if title:
        out["title"] = title
    return out


def _existing_fanout_slot_run(
    hub_client: HubClient,
    slot: dict[str, Any],
) -> dict[str, Any] | None:
    if slot.get("status") != "launched":
        return None
    run_id = str(slot.get("run_id") or "").strip()
    if not run_id:
        return None
    try:
        run_obj = hub_client.get_run(run_id)
    except HubError:
        return None
    if run_obj.get("status") in ("aborted", "exited_unreported"):
        return None
    return run_obj


def _spawn_adhoc_fanout_member(
    spawn: Callable[..., dict[str, Any]],
    member: Any,
    *,
    member_is_lead: bool,
    idx: int,
    on: str | None,
    lead_on: str | None,
    preset: TeamPreset,
    member_task: str | None,
    roster_prompt: str,
    title: str | None,
) -> dict[str, Any]:
    return spawn(
        agent=member.agent,
        bead_id=None,
        on=lead_on if member_is_lead else (on or member.machine or preset.default_machine),
        task_extra=member_task,
        extra_sections=[roster_prompt],
        is_lead=member_is_lead,
        adopt_space=member_is_lead,
        title=title if (member_is_lead and idx == 0) else None,
    )


def _fail_fanout_slot(
    exc: Exception,
    *,
    hub_client: HubClient,
    batch: dict[str, Any],
    batch_members: list[dict[str, Any]],
    slot: dict[str, Any],
    team_slug: str,
    agent: str,
    runs: list[dict[str, Any]],
    parent_bead: str | None = None,
    child_bead_id: str = "",
) -> None:
    slot["status"] = "failed"
    slot["error"] = str(exc)
    persist_batch(hub_client, batch, status="failed", last_error=str(exc), members=batch_members)
    failed_member: dict[str, Any] = {"slot": slot["slot"], "agent": agent, "error": str(exc)}
    if child_bead_id:
        failed_member["child_bead_id"] = child_bead_id
    raise_partial_launch_error(
        exc,
        batch=batch,
        team_slug=team_slug,
        mode="fanout",
        parent_bead=parent_bead,
        runs=runs,
        failed_member=failed_member,
    )


def launch_fanout(
    *,
    preset: TeamPreset,
    clean_bead_id: str | None,
    effective_project: str,
    extra_task: str,
    title: str | None = None,
    on: str | None,
    lead_on: str | None,
    roster_prompt: str,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None,
    spawn: Callable[..., dict[str, Any]],
    batch: dict[str, Any],
    resumed: bool,
    parent_bead: dict[str, Any] | None = None,
) -> dict[str, Any]:
    selected = [m for m in preset.members if m.auto_spawn] or list(preset.members)
    spawned_runs: list[dict[str, Any]] = []
    batch_members: list[dict[str, Any]] = batch["members"]

    if clean_bead_id:
        if bd_client is None:
            raise ValueError("bd_client is required when bead_id is provided")
        eff_parent = parent_bead or bd_client.get_issue(clean_bead_id, include_comments=False)
        parent_title = str(eff_parent.get("title") or clean_bead_id)
        parent_desc = str(eff_parent.get("description") or "")
        child_labels = [f"project:{effective_project}"] if effective_project else None

        slot_idx = 0
        for member in selected:
            for idx in range(member.count):
                slot = batch_members[slot_idx]
                slot_idx += 1
                existing_run = _existing_fanout_slot_run(hub_client, slot)
                if existing_run is not None:
                    spawned_runs.append(
                        {
                            "run": existing_run,
                            "terminal": str(existing_run.get("terminal") or ""),
                            "bead_id": str(slot.get("child_bead_id") or ""),
                            "resumed": True,
                        }
                    )
                    continue

                child_id = str(slot.get("child_bead_id") or "").strip()
                if child_id:
                    try:
                        bd_client.get_issue(child_id, include_comments=False)
                    except BeadsError as exc:
                        if exc.status_code == 404:
                            child_id = ""
                            slot["child_bead_id"] = ""
                        else:
                            _fail_fanout_slot(
                                exc,
                                hub_client=hub_client,
                                batch=batch,
                                batch_members=batch_members,
                                slot=slot,
                                team_slug=preset.slug,
                                agent=member.agent,
                                runs=spawned_runs,
                                parent_bead=clean_bead_id,
                                child_bead_id=child_id,
                            )

                if not child_id:
                    suffix = f" #{idx + 1}" if member.count > 1 else ""
                    child_desc_parts = [p for p in (member.prompt, parent_desc) if p]
                    try:
                        child = bd_client.create_issue(
                            title=f"[{member.agent}] {parent_title}{suffix}",
                            issue_type="task",
                            description="\n\n".join(child_desc_parts) if child_desc_parts else None,
                            parent_id=clean_bead_id,
                            labels=child_labels,
                        )
                    except _LAUNCH_STEP_ERRORS as exc:
                        _fail_fanout_slot(
                            exc,
                            hub_client=hub_client,
                            batch=batch,
                            batch_members=batch_members,
                            slot=slot,
                            team_slug=preset.slug,
                            agent=member.agent,
                            runs=spawned_runs,
                            parent_bead=clean_bead_id,
                        )
                    child_id = str(child["id"])
                    slot["child_bead_id"] = child_id
                    slot["status"] = "bead_created"
                    slot.pop("error", None)
                    persist_batch(hub_client, batch, members=batch_members)

                task_parts = [p.strip() for p in (member.prompt, extra_task) if p and p.strip()]
                try:
                    res = spawn(
                        agent=member.agent,
                        bead_id=child_id,
                        on=on or member.machine or preset.default_machine,
                        task_extra="\n\n".join(task_parts) if task_parts else None,
                    )
                except _LAUNCH_STEP_ERRORS as exc:
                    _fail_fanout_slot(
                        exc,
                        hub_client=hub_client,
                        batch=batch,
                        batch_members=batch_members,
                        slot=slot,
                        team_slug=preset.slug,
                        agent=member.agent,
                        runs=spawned_runs,
                        parent_bead=clean_bead_id,
                        child_bead_id=child_id,
                    )
                slot["run_id"] = str((res.get("run") or {}).get("id") or "")
                slot["terminal"] = str(res.get("terminal") or "")
                slot["status"] = "launched"
                slot.pop("error", None)
                persist_batch(hub_client, batch, members=batch_members)
                spawned_runs.append(res)

        persist_batch(hub_client, batch, status="completed", members=batch_members)
        return {
            "team": preset.slug,
            "project": effective_project,
            "mode": "fanout",
            "batch_id": str(batch.get("id") or ""),
            "resumed": resumed,
            "parent_bead": clean_bead_id,
            "child_beads": [str(m["child_bead_id"]) for m in batch_members if m.get("child_bead_id")],
            "runs": spawned_runs,
        }

    slot_idx = 0
    for member in selected:
        member_is_lead = bool(preset.lead and member.agent == preset.lead)
        member_task = "\n\n".join(p.strip() for p in (member.prompt, extra_task) if p and p.strip()) or None
        for idx in range(member.count):
            slot = batch_members[slot_idx]
            slot_idx += 1
            existing_run = _existing_fanout_slot_run(hub_client, slot)
            if existing_run is not None:
                spawned_runs.append(
                    {
                        "run": existing_run,
                        "terminal": str(existing_run.get("terminal") or ""),
                        "bead_id": "",
                        "resumed": True,
                    }
                )
                continue
            try:
                res = _spawn_adhoc_fanout_member(
                    spawn,
                    member,
                    member_is_lead=member_is_lead,
                    idx=idx,
                    on=on,
                    lead_on=lead_on,
                    preset=preset,
                    member_task=member_task,
                    roster_prompt=roster_prompt,
                    title=title,
                )
            except _LAUNCH_STEP_ERRORS as exc:
                _fail_fanout_slot(
                    exc,
                    hub_client=hub_client,
                    batch=batch,
                    batch_members=batch_members,
                    slot=slot,
                    team_slug=preset.slug,
                    agent=member.agent,
                    runs=spawned_runs,
                )
            slot["run_id"] = str((res.get("run") or {}).get("id") or "")
            slot["terminal"] = str(res.get("terminal") or "")
            slot["status"] = "launched"
            slot.pop("error", None)
            persist_batch(hub_client, batch, members=batch_members)
            spawned_runs.append(res)

    persist_batch(hub_client, batch, status="completed", members=batch_members)
    out: dict[str, Any] = {
        "team": preset.slug,
        "project": effective_project,
        "mode": "fanout",
        "batch_id": str(batch.get("id") or ""),
        "resumed": resumed,
        "parent_bead": None,
        "runs": spawned_runs,
    }
    if title:
        out["title"] = title
    return out
