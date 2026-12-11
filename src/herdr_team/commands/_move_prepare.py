"""Destination profile, repo, trust, and model preflight for `team move`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from herdr_team._herdr_harness import _parse_groups_from_labels, _parse_optional_label_bool
from herdr_team._runtime_fingerprint import strip_bypass_and_sandbox_args
from herdr_team.agents import (
    VALID_HARNESSES,
    AgentProfile,
    agent_from_dict,
    resolve_capability_policy,
)
from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands._common import CliError
from herdr_team.commands._move_preflight import PreparedMove, ResolvedTarget
from herdr_team.commands._spawn_prompt import apply_spawn_runtime_overrides
from herdr_team.commands.spawn import _load_agent_with_hub_fallback
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner, sanitize_terminal_name, validate_capability_enforcement
from herdr_team.hub_client import HubClient
from herdr_team.models import resolve_pi_model
from herdr_team.teams import validate_team_title
from herdr_team.worktrees import (
    check_repo_exists,
    ensure_harness_trust,
    ensure_repo_dir,
    resolve_target_path,
)


def _extract_model_from_argv(fg_argv: Sequence[str]) -> str:
    args = [str(a).strip() for a in fg_argv]
    i = 0
    while i < len(args):
        s = args[i]
        if s in ("--model", "-m") and i + 1 < len(args):
            if args[i + 1]:
                return args[i + 1]
            i += 2
            continue
        if s.startswith(("--model=", "-m=")):
            val = s.split("=", 1)[1].strip()
            if val:
                return val
        i += 1
    return ""


def _resolve_member_profile(
    target: ResolvedTarget,
    *,
    cfg: TeamConfig,
    hub_client: HubClient,
    agent_dirs: list[str | Path] | None,
    override_harness: str | None,
    override_model: str | None,
    override_thinking: str | None,
    cli_bypass: bool,
) -> tuple[AgentProfile, str, str, str, bool]:
    base_profile: AgentProfile | None = None
    if target.agent_slug:
        try:
            base_profile = _load_agent_with_hub_fallback(
                target.agent_slug,
                cfg,
                agent_dirs=agent_dirs,
                hub_client=hub_client,
            )
        except FileNotFoundError:
            base_profile = None

    run = target.run or {}
    labels = target.labels
    live_harness = target.src_harness
    live_model = (
        str(run.get("model") or "").strip()
        or str(labels.get("team.model") or "").strip()
        or (base_profile.model if base_profile is not None else "")
        or _extract_model_from_argv(target.fg_argv)
    )
    cand_harness = override_harness.strip().lower() if (override_harness and override_harness.strip()) else live_harness
    if cand_harness not in VALID_HARNESSES:
        raise CliError(
            f"Unsupported destination harness '{cand_harness}' (expected one of {sorted(VALID_HARNESSES)}; "
            "pass --override-harness)",
            payload={"error": "unsupported_target_harness", "harness": cand_harness, "terminal": target.canon_terminal},
            exit_code=2,
        )

    has_model_override = bool(override_model and override_model.strip())
    if not live_model and not has_model_override:
        raise CliError(
            f"Cannot determine model for '{target.canon_terminal}'; pass --override-model",
            payload={"error": "missing_model", "terminal": target.canon_terminal},
            exit_code=2,
        )

    live_thinking = (
        str(run.get("thinking") or "").strip()
        or str(labels.get("team.thinking") or "").strip()
        or (base_profile.thinking if base_profile is not None and live_harness == base_profile.harness else "")
    )
    lbl_bp = _parse_optional_label_bool(labels, "team.bypass")
    if cli_bypass:
        live_bypass = True
    elif run.get("bypass_permissions") is not None:
        live_bypass = bool(run["bypass_permissions"])
    elif lbl_bp is not None:
        live_bypass = bool(lbl_bp)
    elif base_profile is not None:
        live_bypass = bool(base_profile.bypass_permissions)
    else:
        live_bypass = False

    if isinstance(run.get("groups"), list):
        live_groups = list(run["groups"])
    elif (lbl_groups := _parse_groups_from_labels(labels)) is not None:
        live_groups = list(lbl_groups)
    elif base_profile is not None:
        live_groups = list(base_profile.groups)
    else:
        live_groups = []

    lbl_eg = _parse_optional_label_bool(labels, "team.enforce_groups")
    if run.get("enforce_groups") is not None:
        live_enforce = bool(run["enforce_groups"])
    elif lbl_eg is not None:
        live_enforce = bool(lbl_eg)
    elif str(labels.get("team.readonly") or "").strip() == "1":
        live_enforce = True
    elif base_profile is not None:
        live_enforce = bool(base_profile.enforce_groups)
    else:
        live_enforce = False

    eff_slug = target.agent_slug or sanitize_terminal_name(str(target.detail.get("name") or f"moved-{cand_harness}"))
    eff_role = str(labels.get("team.role") or (base_profile.role if base_profile else "") or "").strip() or (
        "Lead" if target.is_lead else "Worker"
    )
    if (
        not has_model_override
        and cand_harness != live_harness
        and base_profile is not None
        and base_profile.harness == cand_harness
        and base_profile.model
    ):
        seed_model = base_profile.model
    else:
        seed_model = live_model or str(override_model).strip()
    if base_profile is not None:
        extra_args = list(base_profile.extra_args) if cand_harness == base_profile.harness else []
        if live_bypass and extra_args:
            extra_args = strip_bypass_and_sandbox_args(base_profile.harness, extra_args)
        seed_profile = replace(
            base_profile,
            harness=live_harness if live_harness in VALID_HARNESSES else cand_harness,
            model=seed_model,
            thinking=live_thinking,
            bypass_permissions=live_bypass,
            groups=live_groups,
            enforce_groups=live_enforce,
            extra_args=extra_args,
        )
    else:
        seed_profile = agent_from_dict(
            {
                "slug": eff_slug,
                "name": str(target.title or eff_slug),
                "harness": live_harness if live_harness in VALID_HARNESSES else cand_harness,
                "model": seed_model,
                "thinking": live_thinking,
                "role": eff_role,
                "groups": live_groups,
                "bypass_permissions": live_bypass,
                "enforce_groups": live_enforce,
            },
            source_path=f"move:{eff_slug}",
        )

    final_profile = apply_spawn_runtime_overrides(
        seed_profile,
        harness_override=override_harness if cand_harness != seed_profile.harness or override_harness else None,
        model_override=override_model,
        thinking_override=override_thinking,
    )
    if final_profile.harness != cand_harness:
        final_profile = replace(final_profile, harness=cand_harness)
    return (
        final_profile,
        final_profile.harness,
        final_profile.model,
        final_profile.thinking,
        bool(final_profile.bypass_permissions),
    )


def _prepare_dest_repo_and_trust(
    *,
    target: ResolvedTarget,
    target_harness: str,
    dest_machine: str,
    dest_hc_on: str | None,
    cfg_aliases: tuple[str, ...],
    explicit_repo: str | None,
    dry_run: bool,
    cfg: TeamConfig,
    eff_cmd_runner: HcRunner | None,
    checked_repos: dict[str, bool],
    trusted_pairs: set[tuple[str, str]],
) -> tuple[str, bool]:
    if explicit_repo:
        dest_repo = cfg.resolve_repo(explicit_repo, dest_machine, aliases=cfg_aliases)
    elif dest_machine == target.src_machine and target.source_cwd:
        dest_repo = target.source_cwd
    else:
        dest_repo = cfg.resolve_repo(None, dest_machine, aliases=cfg_aliases)
    if dest_hc_on is None and dest_repo.strip():
        dest_repo = resolve_target_path(dest_repo, machine=None)

    if dry_run:
        if dest_repo in checked_repos:
            repo_exists = checked_repos[dest_repo]
        else:
            repo_exists, check_err = check_repo_exists(dest_repo, machine=dest_hc_on, runner=eff_cmd_runner)
            if not repo_exists and "does not exist on" not in check_err:
                raise CliError(
                    check_err,
                    payload={
                        "error": "repo_not_found",
                        "detail": check_err,
                        "machine": dest_machine,
                        "repo": dest_repo,
                    },
                    exit_code=1,
                )
            checked_repos[dest_repo] = repo_exists
        return dest_repo, repo_exists

    if dest_repo not in checked_repos:
        ok_repo, _, repo_err = ensure_repo_dir(dest_repo, machine=dest_hc_on, runner=eff_cmd_runner)
        if not ok_repo:
            raise CliError(
                repo_err,
                payload={"error": "repo_not_found", "detail": repo_err, "machine": dest_machine, "repo": dest_repo},
                exit_code=1,
            )
        checked_repos[dest_repo] = True
    trust_key = (target_harness, dest_repo)
    if trust_key not in trusted_pairs:
        ensure_harness_trust(target_harness, [dest_repo], machine=dest_hc_on, runner=eff_cmd_runner)
        trusted_pairs.add(trust_key)
    return dest_repo, True


def prepare_move_member(
    target: ResolvedTarget,
    *,
    dest_machine: str,
    dest_hc_on: str | None,
    dest_display: str,
    cfg_aliases: tuple[str, ...],
    explicit_repo: str | None,
    override_harness: str | None,
    override_model: str | None,
    override_thinking: str | None,
    cli_bypass: bool,
    explicit_title: str | None,
    bound_lead_addr: str | None,
    dry_run: bool,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    agent_dirs: list[str | Path] | None,
    checked_repos: dict[str, bool],
    trusted_pairs: set[tuple[str, str]],
) -> PreparedMove:
    """Validate destination repo, trust, capabilities, Pi model, and bead for one member."""
    eff_title: str | None = None
    raw_title = explicit_title if explicit_title is not None else (target.title or None)
    if raw_title is not None and str(raw_title).strip():
        try:
            eff_title = validate_team_title(str(raw_title))
        except ValueError as exc:
            raise CliError(str(exc), payload={"error": "invalid_title", "detail": str(exc)}, exit_code=2) from exc

    profile, target_harness, target_model, target_thinking, bypass = _resolve_member_profile(
        target,
        cfg=cfg,
        hub_client=hub_client,
        agent_dirs=agent_dirs,
        override_harness=override_harness,
        override_model=override_model,
        override_thinking=override_thinking,
        cli_bypass=cli_bypass,
    )

    policy = resolve_capability_policy(profile.groups)
    enforce_groups = bool(profile.enforce_groups or getattr(cfg, "enforce_capability_groups", False))
    try:
        validate_capability_enforcement(target_harness, policy, enforce_groups=enforce_groups)
    except ValueError as exc:
        raise CliError(
            str(exc),
            payload={
                "error": "unsupported_capability_enforcement",
                "detail": str(exc),
                "harness": target_harness,
                "groups": list(profile.groups),
            },
            exit_code=2,
        ) from exc

    eff_cmd_runner = cmd_runner or (hc_runner if dest_hc_on else None)
    dest_repo, repo_exists = _prepare_dest_repo_and_trust(
        target=target,
        target_harness=target_harness,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        cfg_aliases=cfg_aliases,
        explicit_repo=explicit_repo,
        dry_run=dry_run,
        cfg=cfg,
        eff_cmd_runner=eff_cmd_runner,
        checked_repos=checked_repos,
        trusted_pairs=trusted_pairs,
    )

    pi_provider: str | None = None
    if target_harness == "pi":
        model_check = resolve_pi_model(
            target_model,
            extra_args=profile.extra_args,
            machine=dest_hc_on or "local",
            hc_runner=hc_runner,
            cmd_runner=eff_cmd_runner,
        )
        if model_check["status"] == "ambiguous":
            candidates = list(model_check.get("candidates") or [])
            msg = (
                f"Model '{model_check['model']}' is ambiguous on {dest_display} across providers: "
                f"{', '.join(candidates)}. Use a provider-qualified model ID or --provider."
            )
            raise CliError(
                msg,
                payload={
                    "error": "ambiguous_model",
                    "detail": msg,
                    "harness": "pi",
                    "model": model_check["model"],
                    "machine": dest_machine,
                    "candidates": candidates,
                },
                exit_code=1,
            )
        pi_provider = model_check.get("provider")

    if target.bead_id:
        if bd_client is None:
            raise ValueError("bd_client is required when moving a bead-bound agent")
        try:
            bd_client.get_issue(target.bead_id, include_comments=False)
        except BeadsError as exc:
            raise CliError(
                f"Failed to verify bead '{target.bead_id}': {exc}",
                payload={"error": "bead_lookup_failed", "bead_id": target.bead_id, "detail": str(exc)},
                exit_code=1,
            ) from exc

    if target.is_lead:
        lead_for_spawn = ""
        parent_for_spawn = ""
    else:
        eff_lead = bound_lead_addr if bound_lead_addr is not None else target.lead_addr
        lead_for_spawn = eff_lead
        parent_for_spawn = eff_lead if eff_lead and eff_lead != "human" else ""

    return PreparedMove(
        target=target,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_machine_display=dest_display,
        dest_repo=dest_repo,
        repo_exists=repo_exists,
        profile=profile,
        target_harness=target_harness,
        target_model=target_model,
        target_thinking=target_thinking,
        bypass_permissions=bypass,
        title=eff_title,
        lead_addr_for_spawn=lead_for_spawn,
        parent_addr_for_spawn=parent_for_spawn,
        is_lead=target.is_lead,
        is_persistent=target.is_persistent,
        bead_id=target.bead_id or None,
        project=target.project or None,
        pi_provider=pi_provider,
        policy=policy,
        enforce_groups=enforce_groups,
    )


def prepare_team_members(
    lead_target: ResolvedTarget,
    children: list[ResolvedTarget],
    *,
    dest_machine: str,
    dest_hc_on: str | None,
    dest_display: str,
    cfg_aliases: tuple[str, ...],
    explicit_repo: str | None,
    override_harness: str | None,
    override_model: str | None,
    override_thinking: str | None,
    cli_bypass: bool,
    explicit_title: str | None,
    dry_run: bool,
    cfg: TeamConfig,
    hub_client: HubClient,
    bd_client: BeadsHttpClient | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    agent_dirs: list[str | Path] | None,
) -> tuple[PreparedMove, list[PreparedMove]]:
    """Prepare Lead and all live child targets for team move/resume."""
    checked_repos: dict[str, bool] = {}
    trusted_pairs: set[tuple[str, str]] = set()
    lead_prep = prepare_move_member(
        lead_target,
        dest_machine=dest_machine,
        dest_hc_on=dest_hc_on,
        dest_display=dest_display,
        cfg_aliases=cfg_aliases,
        explicit_repo=explicit_repo,
        override_harness=override_harness,
        override_model=override_model,
        override_thinking=override_thinking,
        cli_bypass=cli_bypass,
        explicit_title=explicit_title,
        bound_lead_addr=None,
        dry_run=dry_run,
        cfg=cfg,
        hub_client=hub_client,
        bd_client=bd_client,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        agent_dirs=agent_dirs,
        checked_repos=checked_repos,
        trusted_pairs=trusted_pairs,
    )
    child_preps = [
        prepare_move_member(
            child,
            dest_machine=dest_machine,
            dest_hc_on=dest_hc_on,
            dest_display=dest_display,
            cfg_aliases=cfg_aliases,
            explicit_repo=explicit_repo,
            override_harness=None,
            override_model=None,
            override_thinking=None,
            cli_bypass=cli_bypass,
            explicit_title=None,
            bound_lead_addr=lead_target.canon_terminal,
            dry_run=dry_run,
            cfg=cfg,
            hub_client=hub_client,
            bd_client=bd_client,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            agent_dirs=agent_dirs,
            checked_repos=checked_repos,
            trusted_pairs=trusted_pairs,
        )
        for child in children
    ]
    return lead_prep, child_preps
