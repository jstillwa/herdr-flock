"""Spawn command and worker orchestration helpers."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from herdr_team._runtime_fingerprint import (
    effective_runtime_settings,
    strip_bypass_and_sandbox_args,
)
from herdr_team.agents import (
    VALID_HARNESSES,
    VALID_KEEP_WORKTREE,
    AgentProfile,
    agent_from_dict,
    build_context_rules_prompt_section,
    build_system_prompt,
    load_agent,
    parse_agent_markdown,
    resolve_capability_policy,
    validate_agent_slug,
)
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _agent_search_dirs,
    _print_output,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._spawn_prompt import (
    _build_agent_state_prompt_sections,
    _build_bead_state_prompt_section,
    _check_not_recursive_temp,
    _format_env_header,
    _format_herdr_runtime_override,
    _format_lead_instructions,
    _format_project_beads_protocol,
    _format_repo_proc_section,
    _format_state_instructions,
    apply_spawn_runtime_overrides,
)
from herdr_team.commands._spawn_rollback import (
    _finalize_spawn,
    _ImmediateLaunchCrashError,
    _log_spawn_dispatch,
    _probe_launch_health,
    _probe_live_run_terminal,
    _rollback_spawn,
    _route_spawned_terminal,
    _SpawnCtx,
)
from herdr_team.config import TeamConfig
from herdr_team.dispatch import build_spawn_brief
from herdr_team.herdr import (
    HcRunner,
    HerdrError,
    build_harness_argv,
    hc_run,
    sanitize_terminal_name,
    validate_capability_enforcement,
)
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    discover_identity_context,
    resolve_observer_machine_route,
)
from herdr_team.models import resolve_pi_model
from herdr_team.teams import validate_project_slug, validate_team_title
from herdr_team.worktrees import (
    create_worktree,
    ensure_harness_trust,
    ensure_repo_dir,
    inspect_branch_status,
    remove_worktree,
    repo_has_tracked_files,
    resolve_target_path,
)

DEFAULT_LAUNCH_PROBE_DELAY_SEC = 1.0


@dataclass(frozen=True)
class SpawnRequest:
    """Inputs for spawning a worker terminal in bead-bound or standby mode."""

    agent: str
    cfg: TeamConfig
    hub_client: HubClient
    bead_id: str | None = None
    bd_client: BeadsHttpClient | None = None
    on: str | None = None
    repo: str | None = None
    project: str | None = None
    lead: str | None = None
    parent_addr: str = ""
    task_extra: str | None = None
    extra_sections: list[str] | None = None
    is_lead: bool = False
    is_persistent: bool = False
    no_worktree: bool = False
    bypass_permissions: bool = False
    keep_worktree: str | None = None
    title: str | None = None
    harness_override: str | None = None
    model_override: str | None = None
    thinking_override: str | None = None
    inline_profile: AgentProfile | None = None
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    agent_dirs: list[str | Path] | None = None
    identity_ctx: IdentityContext | None = None
    launch_probe_delay_sec: float | None = None
    resume_session: str | None = None
    resume_prompt: str | None = None


@dataclass(frozen=True)
class _SpawnPreflight:
    bead_title: str
    bead_labels: list[str]
    use_worktree: bool
    enforce_groups: bool
    policy: dict[str, Any]
    pi_provider: str | None
    eff_extra_sections: list[str]
    task_text: str | None
    extra_clean: str
    resume_session: str = ""


def _coerce_spawn_request(request: SpawnRequest | None, kwargs: dict[str, Any]) -> SpawnRequest:
    if request is not None:
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"spawn_worker() cannot combine SpawnRequest with keyword arguments: {unexpected}")
        return request
    return SpawnRequest(**kwargs)


def _load_agent_with_hub_fallback(
    agent_name: str,
    cfg: TeamConfig,
    *,
    agent_dirs: list[str | Path] | None = None,
    hub_client: HubClient | None = None,
) -> AgentProfile:
    try:
        return load_agent(agent_name, search_dirs=_agent_search_dirs(cfg, agent_dirs))
    except FileNotFoundError:
        if hub_client is not None:
            try:
                data = hub_client.get_agent(agent_name)
                raw_md = data.get("markdown")
                if isinstance(raw_md, str) and raw_md.strip():
                    profile = parse_agent_markdown(raw_md, source_path=f"hub:{agent_name}")
                    if profile.slug != agent_name:
                        raise ValueError(f"hub:{agent_name}: agent slug '{profile.slug}' does not match '{agent_name}'")
                    return profile
                return agent_from_dict(data, source_path=f"hub:{agent_name}")
            except HubError:
                pass
        raise


def _assemble_spawn_sections(ctx: _SpawnCtx, extra_sections: list[str] | None) -> list[str]:
    eff = list(extra_sections or [])
    if ctx.is_lead:
        eff.append(_format_lead_instructions(machine=ctx.machine_label, repo_path=ctx.repo_path, project=ctx.project))
    if ctx.project:
        eff.append(_format_project_beads_protocol(ctx.project))
    rules_section = build_context_rules_prompt_section(
        ctx.hub_client, project=ctx.project, folder=ctx.profile.folder, agent=ctx.profile.slug
    )
    if rules_section:
        eff.append(rules_section)
    eff.extend(_build_agent_state_prompt_sections(ctx.hub_client, ctx.profile.slug, ctx.project))
    eff.append(_format_state_instructions(ctx.profile.slug, ctx.project))
    return eff


def _build_role_labels(
    ctx: _SpawnCtx,
    run_id: str,
    *,
    enforce_groups: bool = False,
) -> dict[str, str]:
    runtime = effective_runtime_settings(ctx.profile)
    labels: dict[str, str] = {
        "team.run": run_id,
        "team.agent": ctx.profile.slug,
        "team.harness": runtime["harness"],
        "team.model": runtime["model"],
        "team.bypass": "1" if runtime["bypass_permissions"] else "0",
    }
    if runtime["thinking"]:
        labels["team.thinking"] = runtime["thinking"]
    if ctx.profile.role:
        labels["team.role"] = ctx.profile.role
    if ctx.bead_id:
        labels["team.bead"] = ctx.bead_id
    if ctx.is_lead:
        labels["team.lead"] = "1"
        labels["team.persistent"] = "1"
    elif ctx.is_persistent:
        labels["team.persistent"] = "1"
    else:
        labels["team.temp"] = "1"
    if ctx.effective_parent:
        labels["team.parent"] = ctx.effective_parent
    if ctx.project:
        labels["team.project"] = ctx.project
    if ctx.title:
        labels["team.title"] = ctx.title
    elif not ctx.bead_id and ctx.profile.display_name and ctx.profile.display_name != ctx.profile.slug:
        labels["team.title"] = ctx.profile.display_name
    policy = resolve_capability_policy(ctx.profile.groups)
    if policy["restricted"]:
        labels["team.groups"] = ",".join(policy["group_names"]) or "none"
        labels["team.enforce_groups"] = "1" if enforce_groups else "0"
        if enforce_groups and not policy["edit"]:
            labels["team.readonly"] = "1"
        if policy["edit_file_regex"]:
            labels["team.edit_regex"] = policy["edit_file_regex"]
    elif enforce_groups:
        labels["team.enforce_groups"] = "1"
    return labels


def _ensure_harness_trust(ctx: _SpawnCtx, worktree_path: str | None) -> None:
    paths = [ctx.repo_path, ctx.worktree_root, worktree_path] if worktree_path is not None else [ctx.repo_path]
    ensure_harness_trust(ctx.profile.harness, paths, machine=ctx.hc_on, runner=ctx.cmd_runner)


def _resolve_spawn_ctx(req: SpawnRequest, identity_ctx: IdentityContext) -> _SpawnCtx:
    effective_project = validate_project_slug(req.project, allow_empty=True) if req.project is not None else ""
    effective_title = ""
    if req.title is not None:
        try:
            effective_title = validate_team_title(req.title)
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_title", "detail": str(exc)},
                exit_code=2,
            ) from exc
    profile = req.inline_profile or _load_agent_with_hub_fallback(
        req.agent, req.cfg, agent_dirs=req.agent_dirs, hub_client=req.hub_client
    )
    profile = apply_spawn_runtime_overrides(
        profile,
        harness_override=req.harness_override,
        model_override=req.model_override,
        thinking_override=req.thinking_override,
    )
    if req.keep_worktree is not None:
        clean_keep = req.keep_worktree.strip() if isinstance(req.keep_worktree, str) else ""
        if clean_keep not in VALID_KEEP_WORKTREE:
            raise CliError(
                f"Invalid keep_worktree '{req.keep_worktree}' (expected one of {sorted(VALID_KEEP_WORKTREE)})",
                payload={"error": "invalid_keep_worktree", "keep_worktree": req.keep_worktree},
                exit_code=2,
            )
        if profile.keep_worktree != clean_keep:
            profile = replace(profile, keep_worktree=clean_keep)
    if req.bypass_permissions and not profile.bypass_permissions:
        profile = replace(
            profile,
            bypass_permissions=True,
            extra_args=strip_bypass_and_sandbox_args(profile.harness, profile.extra_args),
        )

    raw_machine = req.on or profile.default_machine or req.cfg.default_machine or "local"
    target_machine, hc_on = resolve_observer_machine_route(raw_machine, identity_ctx)
    cfg_aliases = ("local",) if hc_on is None else tuple(dict.fromkeys((hc_on, str(raw_machine).strip())))
    repo_path = req.cfg.resolve_repo(req.repo, target_machine, aliases=cfg_aliases)
    if hc_on is None and repo_path.strip():
        repo_path = resolve_target_path(repo_path, machine=None)
    eff_cmd_runner = req.cmd_runner or (req.hc_runner if hc_on else None)
    ok_repo, repo_created, repo_err = ensure_repo_dir(repo_path, machine=hc_on, runner=eff_cmd_runner)
    if not ok_repo:
        raise CliError(
            repo_err,
            exit_code=1,
            payload={"error": "repo_not_found", "detail": repo_err, "machine": target_machine, "repo": repo_path},
        )
    raw_lead = (
        req.lead if req.lead is not None else ("" if req.is_lead else os.environ.get("HC_TERMINAL_ID", ""))
    ).strip()
    lead_addr = identity_ctx.normalize_terminal(raw_lead, allow_empty=True, allow_human=True)
    raw_parent = req.parent_addr.strip()
    if raw_parent:
        effective_parent = identity_ctx.normalize_terminal(raw_parent, allow_empty=False, allow_human=False)
    elif not req.is_lead and lead_addr and lead_addr != "human":
        effective_parent = lead_addr
    else:
        effective_parent = ""
    return _SpawnCtx(
        profile=profile,
        bead_id=(req.bead_id or "").strip(),
        machine_label=target_machine,
        hc_on=hc_on,
        repo_path=repo_path,
        repo_created=repo_created,
        worktree_root=req.cfg.resolve_worktree_root(target_machine, aliases=cfg_aliases),
        lead_addr=lead_addr,
        project=effective_project,
        is_lead=req.is_lead,
        is_persistent=req.is_persistent,
        effective_parent=effective_parent,
        cmd_runner=eff_cmd_runner,
        hub_client=req.hub_client,
        bd_client=req.bd_client,
        identity_ctx=identity_ctx,
        title=effective_title,
    )


def _resolve_spawn_pi_provider(req: SpawnRequest, ctx: _SpawnCtx) -> str | None:
    if ctx.profile.harness != "pi":
        return None
    model_check = resolve_pi_model(
        ctx.profile.model,
        extra_args=ctx.profile.extra_args,
        machine=ctx.hc_on or "local",
        hc_runner=req.hc_runner,
        cmd_runner=ctx.cmd_runner,
    )
    if model_check["status"] == "ambiguous":
        candidates = list(model_check.get("candidates") or [])
        msg = (
            f"Model '{model_check['model']}' is ambiguous on {ctx.machine_label} across providers: "
            f"{', '.join(candidates)}. Use a provider-qualified model ID or --provider."
        )
        raise CliError(
            msg,
            payload={
                "error": "ambiguous_model",
                "detail": msg,
                "harness": "pi",
                "model": model_check["model"],
                "machine": ctx.machine_label,
                "candidates": candidates,
            },
        )
    return model_check.get("provider")


def _prepare_spawn_preflight(req: SpawnRequest, ctx: _SpawnCtx) -> _SpawnPreflight:
    eff_extra_sections = _assemble_spawn_sections(ctx, req.extra_sections)
    pi_provider = _resolve_spawn_pi_provider(req, ctx)

    policy = resolve_capability_policy(ctx.profile.groups)
    enforce_groups = bool(
        getattr(ctx.profile, "enforce_groups", False) or getattr(req.cfg, "enforce_capability_groups", False)
    )
    try:
        validate_capability_enforcement(ctx.profile.harness, policy, enforce_groups=enforce_groups)
    except ValueError as exc:
        raise CliError(
            str(exc),
            payload={
                "error": "unsupported_capability_enforcement",
                "detail": str(exc),
                "harness": ctx.profile.harness,
                "groups": list(ctx.profile.groups),
            },
            exit_code=2,
        ) from exc

    effective_no_worktree = req.no_worktree or (enforce_groups and policy["restricted"] and not policy["edit"])
    bead: dict[str, Any] = {}
    bead_title = ""
    bead_labels: list[str] = []
    use_worktree = False
    if ctx.bead_id:
        if req.bd_client is None:
            raise ValueError("bd_client is required when bead_id is provided")
        bead = req.bd_client.get_issue(ctx.bead_id)
        bead_title = str(bead.get("title") or ctx.bead_id)
        bead_labels = list(bead.get("labels") or ())
        use_worktree = (not effective_no_worktree) and repo_has_tracked_files(
            ctx.repo_path, machine=ctx.hc_on, runner=ctx.cmd_runner
        )
        latest_handoff: dict[str, Any] | None = None
        list_handoffs_fn = getattr(ctx.hub_client, "list_handoffs", None)
        if callable(list_handoffs_fn):
            try:
                handoffs = list_handoffs_fn(bead_id=ctx.bead_id, limit=1)
                if isinstance(handoffs, list) and handoffs:
                    cand = handoffs[0]
                    if isinstance(cand, dict) and str(cand.get("bead_id") or ctx.bead_id).strip() == ctx.bead_id:
                        latest_handoff = cand
            except Exception:
                latest_handoff = None
        bead_state_section = _build_bead_state_prompt_section(
            ctx.bead_id,
            bead,
            latest_handoff=latest_handoff,
        )
        if bead_state_section:
            eff_extra_sections.append(bead_state_section)

    extra_clean = (req.task_extra or "").strip()
    resume_session_clean = (req.resume_session or "").strip()
    resume_prompt_clean = (req.resume_prompt or "").strip()
    if resume_session_clean:
        parts = [p for p in (resume_prompt_clean, extra_clean) if p]
        task_text: str | None = "\n\n".join(parts) if parts else None
    elif resume_prompt_clean:
        combined_extra = f"{resume_prompt_clean}\n\n{extra_clean}" if extra_clean else resume_prompt_clean
        task_text = build_spawn_brief(ctx.bead_id, bead, extra=combined_extra) if ctx.bead_id else combined_extra
    else:
        task_text = build_spawn_brief(ctx.bead_id, bead, extra=extra_clean) if ctx.bead_id else (extra_clean or None)
    return _SpawnPreflight(
        bead_title=bead_title,
        bead_labels=bead_labels,
        use_worktree=use_worktree,
        enforce_groups=enforce_groups,
        policy=policy,
        pi_provider=pi_provider,
        eff_extra_sections=eff_extra_sections,
        task_text=task_text,
        extra_clean=extra_clean,
        resume_session=resume_session_clean,
    )


def _create_spawn_run_intent(req: SpawnRequest, ctx: _SpawnCtx, preflight: _SpawnPreflight) -> str:
    runtime = effective_runtime_settings(ctx.profile)
    intent = req.hub_client.create_run_intent(
        bead_id=ctx.bead_id,
        agent=ctx.profile.slug,
        machine=ctx.machine_label,
        project=ctx.project,
        repo=ctx.repo_path,
        worktree="",
        branch="",
        lead_addr=ctx.lead_addr,
        max_hops=ctx.profile.max_hops,
        worktree_kept=False if not preflight.use_worktree else None,
        keep_worktree=ctx.profile.keep_worktree,
        is_temp=not (req.is_lead or req.is_persistent),
        harness=runtime["harness"],
        model=runtime["model"],
        thinking=runtime["thinking"],
        bypass_permissions=runtime["bypass_permissions"],
        groups=list(ctx.profile.groups),
        enforce_groups=preflight.enforce_groups,
    )
    return str(intent["id"])


def _build_spawn_launch_argv(
    ctx: _SpawnCtx,
    preflight: _SpawnPreflight,
    run_id: str,
    target_cwd: str,
    wt: dict[str, str] | None,
) -> list[str]:
    env_header = _format_env_header(
        run_id=run_id,
        bead_id=ctx.bead_id,
        agent_name=ctx.profile.slug,
        lead_addr=ctx.lead_addr,
        machine=ctx.machine_label,
        worktree=wt["worktree"] if wt is not None else "",
        repo=ctx.repo_path,
        project=ctx.project,
        is_lead=ctx.is_lead,
        is_persistent=ctx.is_persistent,
        read_only=bool(preflight.enforce_groups and preflight.policy["read_only"]),
    )
    repo_proc_section = _format_repo_proc_section(
        target_cwd=target_cwd,
        repo_path=ctx.repo_path,
        machine=ctx.hc_on,
        cmd_runner=ctx.cmd_runner,
    )
    final_extra_sections = (
        [*preflight.eff_extra_sections, repo_proc_section] if repo_proc_section else preflight.eff_extra_sections
    )
    system_prompt = build_system_prompt(
        ctx.profile,
        env_header=f"{env_header}\n\n{_format_herdr_runtime_override()}",
        extra_sections=final_extra_sections,
    )
    return build_harness_argv(
        ctx.profile,
        system_prompt,
        preflight.task_text,
        pi_provider=preflight.pi_provider,
        enforce_groups=preflight.enforce_groups,
        resume_session=preflight.resume_session or None,
    )


def _provision_and_launch_spawn(
    req: SpawnRequest,
    ctx: _SpawnCtx,
    preflight: _SpawnPreflight,
    run_id: str,
) -> tuple[dict[str, Any], dict[str, str] | None, _SpawnCtx]:
    term_name = (
        f"{ctx.profile.slug}-{ctx.bead_id}"
        if ctx.bead_id
        else sanitize_terminal_name(f"{ctx.profile.slug}-{run_id[:6]}")
    )
    wt: dict[str, str] | None = None
    wt_created = False
    bead_claimed = False
    label_added = False
    hc_run_attempted = False
    try:
        if preflight.use_worktree:
            abs_wt_root = resolve_target_path(
                ctx.worktree_root,
                machine=ctx.hc_on,
                runner=ctx.cmd_runner,
            )
            if abs_wt_root != ctx.worktree_root:
                ctx = replace(ctx, worktree_root=abs_wt_root)

            def _persist_planned_worktree(planned: dict[str, str]) -> None:
                nonlocal wt
                ctx.hub_client.update_run(
                    run_id,
                    worktree=planned["worktree"],
                    branch=planned["branch"],
                    base_commit=planned["base_commit"],
                    base_branch=planned["base_branch"],
                )
                wt = planned

            wt = create_worktree(
                ctx.repo_path,
                ctx.worktree_root,
                ctx.bead_id,
                run_id,
                machine=ctx.hc_on,
                runner=ctx.cmd_runner,
                on_planned=_persist_planned_worktree,
            )
            wt_created = True
        target_cwd = wt["worktree"] if wt is not None else ctx.repo_path
        _ensure_harness_trust(ctx, wt["worktree"] if wt is not None else None)
        if ctx.bead_id:
            assert req.bd_client is not None
            req.bd_client.claim_issue(ctx.bead_id, assignee=ctx.profile.slug)
            bead_claimed = True
            req.bd_client.add_label(ctx.bead_id, f"agent:{ctx.profile.slug}")
            label_added = True

        argv = _build_spawn_launch_argv(ctx, preflight, run_id, target_cwd, wt)
        hc_run_attempted = True
        run_res = hc_run(
            argv,
            name=term_name,
            cwd=target_cwd,
            on=ctx.hc_on,
            labels=_build_role_labels(ctx, run_id, enforce_groups=preflight.enforce_groups),
            bg=True,
            outlive_parent=True,
            no_parent=True,
            runner=req.hc_runner,
        )
        raw_run_addr = str(run_res.get("address") or "").strip()
        if not raw_run_addr:
            raise HerdrError(
                "hc run returned an empty terminal address",
                returncode=1,
                kind="invalid_snapshot",
                payload=run_res,
            )
        route_addr = _route_spawned_terminal(ctx, raw_run_addr)
        eff_probe_delay = (
            DEFAULT_LAUNCH_PROBE_DELAY_SEC if req.launch_probe_delay_sec is None else req.launch_probe_delay_sec
        )
        _probe_launch_health(
            route_addr,
            hc_runner=req.hc_runner,
            probe_delay_sec=eff_probe_delay,
        )
        return run_res, wt, ctx
    except Exception as exc:
        if hc_run_attempted and not isinstance(exc, _ImmediateLaunchCrashError):
            live_addr = _probe_live_run_terminal(ctx, run_id, hc_runner=req.hc_runner)
            if live_addr is not None:
                hub_sync_error = ""
                try:
                    ctx.hub_client.update_run(run_id, terminal=live_addr, status="running")
                except Exception as hub_exc:
                    hub_sync_error = str(hub_exc)
                payload: dict[str, Any] = {
                    "error": "spawn_ambiguous_launch",
                    "detail": str(exc),
                    "run_id": run_id,
                    "bead_id": ctx.bead_id,
                    "terminal": live_addr,
                    "worktree": wt["worktree"] if wt is not None else "",
                    "branch": wt["branch"] if wt is not None else "",
                    "live_terminal_preserved": True,
                    "rolled_back": False,
                }
                if hub_sync_error:
                    payload["hub_error"] = hub_sync_error
                raise CliError(
                    f"hc run failed after terminal '{live_addr}' launched for run {run_id}: {exc}",
                    payload=payload,
                ) from exc
        _rollback_spawn(
            exc,
            ctx,
            run_id=run_id,
            wt=wt,
            wt_created=wt_created,
            wt_preexisting_branch=(not wt_created and "already exists" in str(exc).lower()),
            bead_claimed=bead_claimed,
            label_added=label_added,
            remove_worktree_fn=remove_worktree,
            inspect_branch_status_fn=inspect_branch_status,
        )


def spawn_worker(
    request: SpawnRequest | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute worker spawn in bead-bound worktree/direct mode or ad-hoc standby mode."""
    req = _coerce_spawn_request(request, kwargs)
    if os.environ.get("TEAM_IS_TEMP") == "1":
        raise CliError(
            "Recursive spawn blocked: TEAM_IS_TEMP=1",
            payload={"error": "recursive_spawn_blocked", "reason": "TEAM_IS_TEMP=1"},
        )
    caller_ctx = req.identity_ctx or discover_identity_context(hc_runner=req.hc_runner)
    _check_not_recursive_temp(hc_runner=req.hc_runner, identity_ctx=caller_ctx)
    ctx = _resolve_spawn_ctx(req, caller_ctx)
    preflight = _prepare_spawn_preflight(req, ctx)
    run_id = _create_spawn_run_intent(req, ctx, preflight)
    run_res, wt, ctx = _provision_and_launch_spawn(req, ctx, preflight, run_id)
    return _finalize_spawn(
        ctx,
        run_id=run_id,
        run_res=run_res,
        bead_title=preflight.bead_title,
        bead_labels=preflight.bead_labels,
        task_text=preflight.task_text,
        extra_clean=preflight.extra_clean,
        wt=wt,
        log_dispatch_fn=_log_spawn_dispatch,
    )


spawn_agent = spawn_worker


def _build_inline_profile(args: argparse.Namespace) -> AgentProfile | None:
    if args.profile_markdown is not None:
        try:
            clean_agent = validate_agent_slug(args.agent)
            inline_profile = parse_agent_markdown(
                args.profile_markdown,
                source_path=f"inline:{clean_agent}",
            )
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_inline_profile", "detail": str(exc)},
                exit_code=2,
            ) from exc
        if inline_profile.slug != clean_agent:
            raise CliError(
                f"Inline profile slug '{inline_profile.slug}' does not match requested agent '{clean_agent}'",
                payload={
                    "error": "inline_slug_mismatch",
                    "expected": clean_agent,
                    "actual": inline_profile.slug,
                },
                exit_code=2,
            )
        if args.keep_worktree is not None and inline_profile.keep_worktree != args.keep_worktree:
            inline_profile = replace(inline_profile, keep_worktree=args.keep_worktree)
        return inline_profile

    if args.harness is not None:
        try:
            clean_agent = validate_agent_slug(args.agent)
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_agent_slug", "detail": str(exc)},
                exit_code=2,
            ) from exc
        if not args.model or not str(args.model).strip():
            raise CliError(
                "--model is required when spawning with --harness",
                payload={"error": "missing_model"},
                exit_code=2,
            )
        profile_data: dict[str, Any] = {
            "slug": clean_agent,
            "name": (args.display_name or "").strip() or clean_agent,
            "harness": args.harness,
            "model": str(args.model).strip(),
            "role": args.role,
            "thinking": args.thinking,
            "keep_worktree": args.keep_worktree or "on_dirty",
            "max_hops": args.max_hops,
            "body": args.system_prompt,
        }
        if (args.display_name or "").strip():
            profile_data["display_name"] = args.display_name.strip()
        try:
            return agent_from_dict(
                profile_data,
                source_path=f"inline:{clean_agent}",
            )
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_inline_profile", "detail": str(exc)},
                exit_code=2,
            ) from exc
    return None


def _cmd_spawn(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        inline_profile = _build_inline_profile(args)
        res = spawn_worker(
            agent=args.agent,
            bead_id=args.bead_id,
            cfg=ctx.cfg,
            hub_client=eff_hub,
            bd_client=eff_bd,
            on=args.machine,
            repo=args.repo,
            project=args.project,
            lead=args.lead,
            parent_addr=args.parent,
            task_extra=args.task,
            is_lead=args.as_lead,
            is_persistent=args.persistent,
            no_worktree=args.no_worktree,
            bypass_permissions=args.bypass_permissions,
            keep_worktree=args.keep_worktree,
            title=args.title,
            harness_override=args.override_harness,
            model_override=args.override_model,
            thinking_override=args.override_thinking,
            inline_profile=inline_profile,
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            agent_dirs=ctx.agent_dirs,
        )
        _print_output(res, as_json)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_spawn = subparsers.add_parser("spawn", help="Spawn an agent on a bead (worktree) or ad-hoc in a repo")
    p_spawn.add_argument("agent")
    p_spawn.add_argument("bead_id", nargs="?", default=None)
    p_spawn.add_argument("--on", dest="machine", default=None)
    p_spawn.add_argument("--repo", default=None)
    p_spawn.add_argument("--project", default=None)
    p_spawn.add_argument("--lead", default=None)
    p_spawn.add_argument("--parent", default="")
    p_spawn.add_argument("--task", default=None)
    p_spawn.add_argument("--as-lead", action="store_true")
    p_spawn.add_argument("--persistent", action="store_true")
    p_spawn.add_argument("--no-worktree", action="store_true")
    p_spawn.add_argument("--bypass-permissions", action="store_true")
    p_spawn.add_argument("--profile-markdown", default=None)
    p_spawn.add_argument("--harness", choices=sorted(VALID_HARNESSES), default=None)
    p_spawn.add_argument("--model", default=None)
    p_spawn.add_argument("--override-harness", choices=sorted(VALID_HARNESSES), default=None)
    p_spawn.add_argument("--override-model", default=None)
    p_spawn.add_argument("--override-thinking", default=None)
    p_spawn.add_argument("--role", default="Temp")
    p_spawn.add_argument("--display-name", default="")
    p_spawn.add_argument("--title", "--name", dest="title", default=None)
    p_spawn.add_argument("--thinking", default="")
    p_spawn.add_argument("--keep-worktree", choices=sorted(VALID_KEEP_WORKTREE), default=None)
    p_spawn.add_argument("--max-hops", type=int, default=20)
    p_spawn.add_argument("--system-prompt", default="")
    p_spawn.add_argument("--json", action="store_true")
    p_spawn.set_defaults(func=_cmd_spawn)
