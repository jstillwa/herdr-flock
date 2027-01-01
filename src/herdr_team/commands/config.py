"""Configuration inspection, update, and health probe commands (`config show/set/test`)."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from herdr_team._config_upgrade import DEFAULT_UPGRADE_REPO
from herdr_team.agents import VALID_HARNESSES
from herdr_team.beads import BeadsHttpClient
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _make_bd_client,
    _make_hub_client,
    _parse_kv_assignment,
    _print_output,
    _resolve_config_path,
    open_hub_client,
)
from herdr_team.config import (
    ShepherdConfig,
    SummaryConfig,
    TeamConfig,
    UpgradeConfig,
    config_to_dict,
    load_config,
    resolve_token_path,
    save_config,
    shepherd_to_dict,
    validate_shepherd_config,
    validate_summary_config,
    validate_upgrade_config,
)
from herdr_team.herdr import HcRunner, hc_machine_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityUnavailableError, discover_identity_context


def _format_config_show(data: dict[str, Any]) -> str:
    bd_tok_state = "loaded" if data.get("bd_token_loaded") else "missing"
    hub_tok_state = "loaded" if data.get("hub_token_loaded") else "missing"
    lines = [
        f"bd_url: {data.get('bd_url', '')}",
        f"hub_url: {data.get('hub_url', '')}",
        f"bd_token_file: {data.get('bd_token_file', '')} ({bd_tok_state})",
        f"hub_token_file: {data.get('hub_token_file', '')} ({hub_tok_state})",
        f"default_machine: {data.get('default_machine', '')}",
        f"hub_machine: {data.get('hub_machine', '')}",
        f"worktree_root: {data.get('worktree_root', '')}",
        f"default_repo: {data.get('default_repo', '')}",
        f"agents_dir: {data.get('agents_dir', '')}",
        f"teams_dir: {data.get('teams_dir', '')}",
        f"db_path: {data.get('db_path', '')}",
        f"max_concurrent_runs: {data.get('max_concurrent_runs', '')}",
        f"idle_watchdog_sec: {data.get('idle_watchdog_sec', 60)}",
        f"working_watchdog_sec: {data.get('working_watchdog_sec', 1800)}",
        f"lead_working_watchdog_sec: {data.get('lead_working_watchdog_sec', 14400)}",
        f"loop_watchdog_count: {data.get('loop_watchdog_count', 5)}",
        f"lead_loop_watchdog_count: {data.get('lead_loop_watchdog_count', 0)}",
        f"bead_lease_sec: {data.get('bead_lease_sec', 300)}",
        f"breaker_interrupt_sec: {data.get('breaker_interrupt_sec', 0)}",
        f"breaker_release_sec: {data.get('breaker_release_sec', 0)}",
        f"stall_watchdog_sec: {data.get('stall_watchdog_sec', 300)}",
        f"stall_auto_interrupt: {data.get('stall_auto_interrupt', False)}",
        f"protocol_reinject_tokens: {data.get('protocol_reinject_tokens', 250_000)}",
        f"protocol_reinject_on_compact: {data.get('protocol_reinject_on_compact', True)}",
        f"enforce_capability_groups: {data.get('enforce_capability_groups', False)}",
    ]
    wt_roots = data.get("worktree_roots") or {}
    if wt_roots:
        lines.append("worktree_roots:")
        for k, v in sorted(wt_roots.items()):
            lines.append(f"  {k} = {v}")
    repos = data.get("repos") or {}
    if repos:
        lines.append("repos:")
        for k, v in sorted(repos.items()):
            lines.append(f"  {k} = {v}")
    repo_main_branches = data.get("repo_main_branches") or {}
    if repo_main_branches:
        lines.append("repo_main_branches:")
        for k, v in sorted(repo_main_branches.items()):
            lines.append(f"  {k} = {v}")
    shep = data.get("shepherd") or {}
    if shep:
        lines.append("shepherd:")
        lines.append(f"  enabled = {shep.get('enabled', True)}")
        lines.append(f"  harness = {shep.get('harness', 'pi')}")
        lines.append(f"  model = {shep.get('model', 'inception/mercury-3')}")
        lines.append(f"  thinking = {shep.get('thinking', '') or '(default)'}")
        lines.append(f"  machine = {shep.get('machine', '') or '(default)'}")
        lines.append(f"  bypass_permissions = {shep.get('bypass_permissions', False)}")
        if shep.get("custom_prompt"):
            lines.append(f"  custom_prompt = {shep['custom_prompt']!r}")
    summary = data.get("summary") or {}
    if summary:
        shep_model = (shep.get("model") if isinstance(shep, dict) else "") or "inception/mercury-3"
        sum_model = str(summary.get("model") or "").strip()
        lines.append("summary:")
        lines.append(f"  enabled = {summary.get('enabled', True)}")
        lines.append(f"  background_journal = {summary.get('background_journal', True)}")
        lines.append(f"  api_url = {summary.get('api_url', '') or '(unset)'}")
        lines.append(f"  model = {sum_model or f'(inherit shepherd: {shep_model})'}")
        lines.append(f"  api_key_file = {summary.get('api_key_file', '') or '(unset)'}")
        lines.append(f"  api_key_env = {summary.get('api_key_env', '') or '(unset)'}")
        lines.append(f"  auth_provider = {summary.get('auth_provider', '') or '(unset)'}")
        lines.append(f"  api_key_status = {summary.get('api_key_status', 'unconfigured')}")
        lines.append(f"  max_turns = {summary.get('max_turns', 3)}")
        lines.append(f"  timeout_sec = {summary.get('timeout_sec', 25)}")
    upgrade = data.get("upgrade") or {}
    if upgrade:
        lines.append("upgrade:")
        lines.append(f"  channel = {upgrade.get('channel', 'releases')}")
        lines.append(f"  repo = {upgrade.get('repo', DEFAULT_UPGRADE_REPO)}")
        lines.append(f"  auto_check = {upgrade.get('auto_check', True)}")
        lines.append(f"  check_interval_hours = {upgrade.get('check_interval_hours', 6)}")
    return "\n".join(lines)


def _format_config_test(data: dict[str, Any]) -> str:
    overall = "OK" if data.get("ok") else "FAILED"
    bd = data.get("bd") or {}
    hub = data.get("hub") or {}
    machines = data.get("machines") or {}
    lines = [
        f"Config Test: {overall}",
        f"config_path: {data.get('config_path', '')}",
        f"bd ({bd.get('url', '')}): {'ok' if bd.get('ok') else 'error - ' + str(bd.get('error', 'failed'))}",
        f"hub ({hub.get('url', '')}): {'ok' if hub.get('ok') else 'error - ' + str(hub.get('error', 'failed'))}",
        (
            f"machines: ok ({len(machines.get('items') or [])} found)"
            if machines.get("ok")
            else f"machines: error - {machines.get('error', 'failed')}"
        ),
    ]
    return "\n".join(lines)


def probe_config_health(
    cfg: TeamConfig,
    *,
    hub_client: HubClient | None = None,
    bd_client: BeadsHttpClient | None = None,
    hc_runner: HcRunner | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Probe bd serve, team-hub, and hc machines independently without failing on first error."""
    bd_status: dict[str, Any] = {"ok": False, "url": cfg.bd_url}
    try:
        probe_bd = bd_client or _make_bd_client(cfg)
        try:
            ctx = probe_bd.get_context()
            bd_status["ok"] = True
            bd_status["context"] = ctx
        finally:
            if bd_client is None:
                probe_bd.close()
    except Exception as exc:
        bd_status["error"] = str(exc)

    hub_status: dict[str, Any] = {"ok": False, "url": cfg.hub_url}
    try:
        probe_hub = hub_client or _make_hub_client(cfg)
        try:
            health = probe_hub.healthz()
            settings = probe_hub.get_settings()
            hub_status["ok"] = True
            hub_status["health"] = health
            hub_status["settings"] = settings
        finally:
            if hub_client is None:
                probe_hub.close()
    except Exception as exc:
        hub_status["error"] = str(exc)

    machines_status: dict[str, Any] = {"ok": False, "items": []}
    try:
        m_res = hc_machine_ls(runner=hc_runner)
        machines_status["ok"] = True
        machines_status["items"] = list(m_res.get("machines") or [])
    except Exception as exc:
        machines_status["error"] = str(exc)

    overall_ok = bool(bd_status["ok"] and hub_status["ok"] and machines_status["ok"])
    return {
        "ok": overall_ok,
        "config_path": str(_resolve_config_path(config_path)),
        "bd": bd_status,
        "hub": hub_status,
        "machines": machines_status,
    }


def _cmd_config_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    _print_output(config_to_dict(ctx.cfg), as_json, _format_config_show)
    return 0


def _summary_from_args(args: argparse.Namespace, base: SummaryConfig) -> SummaryConfig:
    return validate_summary_config(
        SummaryConfig(
            enabled=args.summary_enabled if args.summary_enabled is not None else base.enabled,
            background_journal=(
                args.summary_background_journal
                if args.summary_background_journal is not None
                else base.background_journal
            ),
            api_url=args.summary_api_url if args.summary_api_url is not None else base.api_url,
            model=args.summary_model if args.summary_model is not None else base.model,
            api_key_file=(args.summary_api_key_file if args.summary_api_key_file is not None else base.api_key_file),
            api_key_env=(args.summary_api_key_env if args.summary_api_key_env is not None else base.api_key_env),
            auth_provider=(
                args.summary_auth_provider if args.summary_auth_provider is not None else base.auth_provider
            ),
            max_turns=(args.summary_max_turns if args.summary_max_turns is not None else base.max_turns),
            timeout_sec=(args.summary_timeout_sec if args.summary_timeout_sec is not None else base.timeout_sec),
        )
    )


def _upgrade_from_args(args: argparse.Namespace, base: UpgradeConfig) -> UpgradeConfig:
    return validate_upgrade_config(
        UpgradeConfig(
            channel=args.upgrade_channel if args.upgrade_channel is not None else base.channel,
            repo=args.upgrade_repo if args.upgrade_repo is not None else base.repo,
            auto_check=args.upgrade_auto_check if args.upgrade_auto_check is not None else base.auto_check,
            check_interval_hours=(
                args.upgrade_check_interval_hours
                if args.upgrade_check_interval_hours is not None
                else base.check_interval_hours
            ),
        )
    )


def _parse_cli_bool(raw: str) -> bool:
    norm = (raw or "").strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"expected true or false (got {raw!r})")


def _sync_hub_after_config_set(
    args: argparse.Namespace,
    ctx: CliContext,
    updated_cfg: TeamConfig,
    saved_path: Path,
    *,
    shepherd_changed: bool,
) -> tuple[bool, dict[str, Any] | None]:
    if args.sync_hub and (
        args.max_concurrent_runs is not None
        or args.idle_watchdog_sec is not None
        or args.working_watchdog_sec is not None
        or args.lead_working_watchdog_sec is not None
        or args.loop_watchdog_count is not None
        or args.lead_loop_watchdog_count is not None
        or args.bead_lease_sec is not None
        or args.breaker_interrupt_sec is not None
        or args.breaker_release_sec is not None
        or args.stall_watchdog_sec is not None
        or args.stall_auto_interrupt is not None
        or args.protocol_reinject_tokens is not None
        or args.protocol_reinject_on_compact is not None
        or shepherd_changed
    ):
        sync_hub = ctx.hub_client or _make_hub_client(updated_cfg)
        own_sync_hub = ctx.hub_client is None
        try:
            hub_settings = sync_hub.update_settings(
                max_concurrent_runs=args.max_concurrent_runs,
                idle_watchdog_sec=args.idle_watchdog_sec,
                working_watchdog_sec=args.working_watchdog_sec,
                lead_working_watchdog_sec=args.lead_working_watchdog_sec,
                loop_watchdog_count=args.loop_watchdog_count,
                lead_loop_watchdog_count=args.lead_loop_watchdog_count,
                bead_lease_sec=args.bead_lease_sec,
                breaker_interrupt_sec=args.breaker_interrupt_sec,
                breaker_release_sec=args.breaker_release_sec,
                stall_watchdog_sec=args.stall_watchdog_sec,
                stall_auto_interrupt=args.stall_auto_interrupt,
                protocol_reinject_tokens=args.protocol_reinject_tokens,
                protocol_reinject_on_compact=args.protocol_reinject_on_compact,
                shepherd=shepherd_to_dict(updated_cfg.shepherd) if shepherd_changed else None,
            )
            return True, hub_settings
        except (HubError, FileNotFoundError, ValueError, httpx.HTTPError, OSError) as exc:
            raise CliError(
                f"Saved config to {saved_path}, but failed to sync settings to team-hub: {exc}",
                payload={
                    "error": "hub_sync_failed",
                    "detail": str(exc),
                    "saved": str(saved_path),
                    "hub_synced": False,
                },
            ) from exc
        finally:
            if own_sync_hub:
                sync_hub.close()
    if shepherd_changed:
        best_hub = ctx.hub_client
        own_best_hub = False
        try:
            if best_hub is None:
                token_path = resolve_token_path(updated_cfg.hub_token_file)
                if token_path.is_file():
                    best_hub = _make_hub_client(updated_cfg, timeout=2.0)
                    own_best_hub = True
            if best_hub is not None:
                hub_settings = best_hub.update_settings(shepherd=shepherd_to_dict(updated_cfg.shepherd))
                return True, hub_settings
        except Exception:
            pass
        finally:
            if own_best_hub and best_hub is not None:
                best_hub.close()
    return False, None


def _shepherd_from_args(args: argparse.Namespace, base: ShepherdConfig) -> tuple[bool, ShepherdConfig]:
    changed = any(
        val is not None
        for val in (
            args.shepherd_harness,
            args.shepherd_model,
            args.shepherd_thinking,
            args.shepherd_machine,
            args.shepherd_bypass,
            args.shepherd_prompt,
            args.shepherd_enabled,
        )
    )
    updated = validate_shepherd_config(
        ShepherdConfig(
            enabled=(args.shepherd_enabled if args.shepherd_enabled is not None else base.enabled),
            harness=(args.shepherd_harness if args.shepherd_harness is not None else base.harness),
            model=(args.shepherd_model if args.shepherd_model is not None else base.model),
            thinking=(
                ("" if args.shepherd_thinking.strip().lower() == "default" else args.shepherd_thinking)
                if args.shepherd_thinking is not None
                else base.thinking
            ),
            machine=(
                ("" if args.shepherd_machine.strip().lower() == "default" else args.shepherd_machine)
                if args.shepherd_machine is not None
                else base.machine
            ),
            bypass_permissions=(args.shepherd_bypass if args.shepherd_bypass is not None else base.bypass_permissions),
            custom_prompt=(args.shepherd_prompt if args.shepherd_prompt is not None else base.custom_prompt),
        )
    )
    return changed, updated


def _cmd_config_set(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    cfg_path = _resolve_config_path(ctx.config_path)
    if cfg_path.is_file():
        eff_cfg = load_config(ctx.config_path, apply_env=False)
    elif ctx.file_cfg is not None:
        eff_cfg = ctx.file_cfg
    else:
        eff_cfg = ctx.cfg

    new_wt_roots = dict(eff_cfg.worktree_roots)
    for m_key in args.remove_worktree_root_machine:
        new_wt_roots.pop(m_key.strip(), None)
    for spec in args.worktree_root_machine:
        k, v = _parse_kv_assignment(spec, "--worktree-root-machine")
        new_wt_roots[k] = v

    new_repos = dict(eff_cfg.repos)
    for r_key in args.remove_repo_alias:
        new_repos.pop(r_key.strip(), None)
    for spec in args.repo_alias:
        k, v = _parse_kv_assignment(spec, "--repo-alias")
        new_repos[k] = v

    new_repo_main_branches = dict(eff_cfg.repo_main_branches)
    for r_key in args.remove_repo_main_branch:
        new_repo_main_branches.pop(r_key.strip(), None)
    for spec in args.repo_main_branch:
        k, v = _parse_kv_assignment(spec, "--repo-main-branch")
        new_repo_main_branches[k] = v

    shepherd_changed, new_shepherd = _shepherd_from_args(args, eff_cfg.shepherd)

    new_summary = _summary_from_args(args, eff_cfg.summary)
    new_upgrade = _upgrade_from_args(args, eff_cfg.upgrade)

    updated_cfg = replace(
        eff_cfg,
        bd_url=args.bd_url if args.bd_url is not None else eff_cfg.bd_url,
        hub_url=args.hub_url if args.hub_url is not None else eff_cfg.hub_url,
        bd_token_file=args.bd_token_file if args.bd_token_file is not None else eff_cfg.bd_token_file,
        hub_token_file=args.hub_token_file if args.hub_token_file is not None else eff_cfg.hub_token_file,
        default_machine=args.default_machine if args.default_machine is not None else eff_cfg.default_machine,
        hub_machine=args.hub_machine if args.hub_machine is not None else eff_cfg.hub_machine,
        default_repo=args.default_repo if args.default_repo is not None else eff_cfg.default_repo,
        worktree_root=args.worktree_root if args.worktree_root is not None else eff_cfg.worktree_root,
        worktree_roots=new_wt_roots,
        repos=new_repos,
        repo_main_branches=new_repo_main_branches,
        max_concurrent_runs=(
            args.max_concurrent_runs if args.max_concurrent_runs is not None else eff_cfg.max_concurrent_runs
        ),
        idle_watchdog_sec=(args.idle_watchdog_sec if args.idle_watchdog_sec is not None else eff_cfg.idle_watchdog_sec),
        working_watchdog_sec=(
            args.working_watchdog_sec if args.working_watchdog_sec is not None else eff_cfg.working_watchdog_sec
        ),
        lead_working_watchdog_sec=(
            args.lead_working_watchdog_sec
            if args.lead_working_watchdog_sec is not None
            else eff_cfg.lead_working_watchdog_sec
        ),
        loop_watchdog_count=(
            args.loop_watchdog_count if args.loop_watchdog_count is not None else eff_cfg.loop_watchdog_count
        ),
        lead_loop_watchdog_count=(
            args.lead_loop_watchdog_count
            if args.lead_loop_watchdog_count is not None
            else eff_cfg.lead_loop_watchdog_count
        ),
        bead_lease_sec=(args.bead_lease_sec if args.bead_lease_sec is not None else eff_cfg.bead_lease_sec),
        breaker_interrupt_sec=(
            args.breaker_interrupt_sec if args.breaker_interrupt_sec is not None else eff_cfg.breaker_interrupt_sec
        ),
        breaker_release_sec=(
            args.breaker_release_sec if args.breaker_release_sec is not None else eff_cfg.breaker_release_sec
        ),
        stall_watchdog_sec=(
            args.stall_watchdog_sec if args.stall_watchdog_sec is not None else eff_cfg.stall_watchdog_sec
        ),
        stall_auto_interrupt=(
            args.stall_auto_interrupt if args.stall_auto_interrupt is not None else eff_cfg.stall_auto_interrupt
        ),
        protocol_reinject_tokens=(
            args.protocol_reinject_tokens
            if args.protocol_reinject_tokens is not None
            else eff_cfg.protocol_reinject_tokens
        ),
        protocol_reinject_on_compact=(
            args.protocol_reinject_on_compact
            if args.protocol_reinject_on_compact is not None
            else eff_cfg.protocol_reinject_on_compact
        ),
        enforce_capability_groups=(
            args.enforce_capability_groups
            if args.enforce_capability_groups is not None
            else eff_cfg.enforce_capability_groups
        ),
        shepherd=new_shepherd,
        summary=new_summary,
        upgrade=new_upgrade,
    )
    saved_path = save_config(updated_cfg, path=ctx.config_path)

    hub_conn_cfg = replace(
        updated_cfg,
        hub_url=updated_cfg.hub_url if args.hub_url is not None else ctx.cfg.hub_url,
        hub_token_file=(updated_cfg.hub_token_file if args.hub_token_file is not None else ctx.cfg.hub_token_file),
    )
    hub_synced, hub_settings = _sync_hub_after_config_set(
        args,
        ctx,
        hub_conn_cfg,
        saved_path,
        shepherd_changed=shepherd_changed,
    )

    payload: dict[str, Any] = {
        "saved": str(saved_path),
        "config": config_to_dict(updated_cfg),
        "hub_synced": hub_synced,
    }
    if hub_settings is not None:
        payload["hub_settings"] = hub_settings
    _print_output(
        payload,
        as_json,
        lambda res: f"Saved config to {res['saved']}" + (" (synced hub settings)" if res.get("hub_synced") else ""),
    )
    return 0


def _format_identity_report(data: dict[str, Any]) -> str:
    lines = [
        f"own_machine: {data.get('own_machine', '')}",
        f"own_core_id: {data.get('own_core_id', '')}",
        f"own_name: {data.get('own_name', '')}",
        f"configured_hub_machine_display: {data.get('configured_hub_machine_display', '')} (display/config only)",
        f"discovered_at: {data.get('discovered_at', '')}",
        "machines:",
    ]
    machines = data.get("machines") or []
    if not machines:
        lines.append("  (none)")
    for m in machines:
        lines.append(f"  {m.get('name', '')} -> {m.get('id', '')} (state={m.get('state', '') or 'unknown'})")
    return "\n".join(lines)


def _format_identity_repair_result(data: dict[str, Any]) -> str:
    if "items" in data and "changes" not in data:
        summary = data.get("summary") or {}
        lines = [f"Identity repairs: unresolved={summary.get('unresolved', 0)}, repaired={summary.get('repaired', 0)}"]
        for item in data.get("items") or []:
            lines.append(
                f"  [{item.get('status')}] {item.get('entity_type')}.{item.get('row_id')}.{item.get('field')}: "
                f"old={item.get('old_value')!r} -> {item.get('replacement_value')!r} ({item.get('reason')})"
            )
        return "\n".join(lines)
    mode = "PREVIEW (dry-run)" if data.get("dry_run") else "APPLIED"
    lines = [f"Identity repair {mode}:"]
    if data.get("dry_run"):
        lines.append(
            f"  would_apply={data.get('would_apply', 0)}, "
            f"already_applied={data.get('already_applied', 0)}, "
            f"conflict={data.get('conflict', 0)}, "
            f"invalid={data.get('invalid', 0)}, "
            f"not_found={data.get('not_found', 0)}"
        )
    else:
        lines.append(f"  applied={data.get('applied', 0)}, already_applied={data.get('already_applied', 0)}")
    for ch in data.get("changes") or []:
        lines.append(
            f"  [{ch.get('status')}] {ch.get('entity_type')}.{ch.get('row_id')}.{ch.get('field')}: "
            f"{ch.get('expected_old_value')!r} -> {ch.get('replacement')!r}"
            + (f" ({ch.get('reason')})" if ch.get("reason") else "")
        )
    return "\n".join(lines)


def _cmd_config_identity(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    try:
        id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
    except IdentityUnavailableError as exc:
        raise CliError(str(exc), payload=exc.payload, exit_code=1) from exc
    payload = id_ctx.to_dict()
    payload["configured_hub_machine_display"] = ctx.cfg.hub_machine
    _print_output(payload, as_json, _format_identity_report)
    return 0


def _load_repair_mappings_file(file_path: str) -> list[dict[str, Any]]:
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise CliError(
            f"Repair mapping file not found: {path}",
            payload={"error": "file_not_found", "path": str(path)},
        )
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(
            f"Failed to parse repair mapping JSON '{path}': {exc}",
            payload={"error": "invalid_json", "path": str(path)},
        ) from exc
    if isinstance(parsed, dict) and isinstance(parsed.get("mappings"), list):
        return list(parsed["mappings"])
    if isinstance(parsed, list):
        return list(parsed)
    raise CliError(
        "Repair mapping file must be a JSON list or an object with a 'mappings' list",
        payload={"error": "invalid_mapping_file", "path": str(path)},
    )


def _cmd_config_identity_repair(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    apply_flag = bool(getattr(args, "apply", False))
    auto_prove = bool(getattr(args, "auto_prove", False))
    file_path = getattr(args, "file", None)

    mappings: list[dict[str, Any]] = []
    if file_path:
        mappings = _load_repair_mappings_file(file_path)

    with open_hub_client(ctx.cfg, ctx.hub_client) as hub:
        if not file_path and not auto_prove and not apply_flag:
            res = hub.list_identity_repairs()
            _print_output(res, as_json, _format_identity_repair_result)
            return 0
        if apply_flag:
            res = hub.apply_identity_repairs(mappings, auto_prove=auto_prove)
        else:
            res = hub.preview_identity_repairs(mappings, auto_prove=auto_prove)
    _print_output(res, as_json, _format_identity_repair_result)
    return 0


def _cmd_config_test(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = probe_config_health(
        ctx.cfg,
        hub_client=ctx.hub_client,
        bd_client=ctx.bd_client,
        hc_runner=ctx.hc_runner,
        config_path=ctx.config_path,
    )
    _print_output(res, as_json, _format_config_test)
    return 0 if res["ok"] else 1


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_config = subparsers.add_parser("config", help="Inspect, update, and test herdr-team configuration")
    config_sub = p_config.add_subparsers(dest="config_command", required=True)

    p_cfg_show = config_sub.add_parser("show", help="Show active configuration without raw tokens")
    p_cfg_show.add_argument("--json", action="store_true")
    p_cfg_show.set_defaults(func=_cmd_config_show)

    p_cfg_set = config_sub.add_parser("set", help="Update and atomically save configuration")
    p_cfg_set.add_argument("--bd-url", default=None)
    p_cfg_set.add_argument("--hub-url", default=None)
    p_cfg_set.add_argument("--bd-token-file", default=None)
    p_cfg_set.add_argument("--hub-token-file", default=None)
    p_cfg_set.add_argument("--default-machine", default=None)
    p_cfg_set.add_argument("--hub-machine", default=None)
    p_cfg_set.add_argument("--default-repo", default=None)
    p_cfg_set.add_argument("--worktree-root", default=None)
    p_cfg_set.add_argument(
        "--worktree-root-machine",
        action="extend",
        nargs="+",
        default=[],
        metavar="M=PATH",
    )
    p_cfg_set.add_argument(
        "--remove-worktree-root-machine",
        action="extend",
        nargs="+",
        default=[],
        metavar="M",
    )
    p_cfg_set.add_argument(
        "--repo-alias",
        action="extend",
        nargs="+",
        default=[],
        metavar="K=PATH",
    )
    p_cfg_set.add_argument(
        "--remove-repo-alias",
        action="extend",
        nargs="+",
        default=[],
        metavar="K",
    )
    p_cfg_set.add_argument(
        "--repo-main-branch",
        action="extend",
        nargs="+",
        default=[],
        metavar="REPO=BRANCH",
    )
    p_cfg_set.add_argument(
        "--remove-repo-main-branch",
        action="extend",
        nargs="+",
        default=[],
        metavar="REPO",
    )
    p_cfg_set.add_argument("--max-concurrent-runs", type=int, default=None)
    p_cfg_set.add_argument("--idle-watchdog-sec", type=int, default=None)
    p_cfg_set.add_argument("--working-watchdog-sec", type=int, default=None)
    p_cfg_set.add_argument("--lead-working-watchdog-sec", type=int, default=None)
    p_cfg_set.add_argument("--loop-watchdog-count", type=int, default=None)
    p_cfg_set.add_argument("--lead-loop-watchdog-count", type=int, default=None)
    p_cfg_set.add_argument("--bead-lease-sec", type=int, default=None)
    p_cfg_set.add_argument("--breaker-interrupt-sec", type=int, default=None)
    p_cfg_set.add_argument("--breaker-release-sec", type=int, default=None)
    p_cfg_set.add_argument("--stall-watchdog-sec", type=int, default=None)
    p_cfg_set.add_argument("--stall-auto-interrupt", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--protocol-reinject-tokens", type=int, default=None)
    p_cfg_set.add_argument("--protocol-reinject-on-compact", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--enforce-capability-groups", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--shepherd-harness", choices=sorted(VALID_HARNESSES), default=None)
    p_cfg_set.add_argument("--shepherd-model", default=None)
    p_cfg_set.add_argument("--shepherd-thinking", default=None)
    p_cfg_set.add_argument("--shepherd-machine", default=None)
    p_cfg_set.add_argument("--shepherd-bypass", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--shepherd-prompt", default=None)
    p_cfg_set.add_argument("--shepherd-enabled", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--summary-enabled", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument(
        "--summary-background-journal",
        type=_parse_cli_bool,
        default=None,
        metavar="BOOL",
        help="Enable or disable background session journaling (true|false)",
    )
    p_cfg_set.add_argument("--summary-api-url", default=None)
    p_cfg_set.add_argument("--summary-model", default=None)
    p_cfg_set.add_argument("--summary-api-key-file", default=None)
    p_cfg_set.add_argument("--summary-api-key-env", default=None)
    p_cfg_set.add_argument("--summary-auth-provider", default=None)
    p_cfg_set.add_argument("--summary-max-turns", type=int, default=None)
    p_cfg_set.add_argument("--summary-timeout-sec", type=int, default=None)
    p_cfg_set.add_argument("--upgrade-channel", choices=["releases", "main"], default=None)
    p_cfg_set.add_argument("--upgrade-repo", default=None)
    p_cfg_set.add_argument("--upgrade-auto-check", action=argparse.BooleanOptionalAction, default=None)
    p_cfg_set.add_argument("--upgrade-check-interval-hours", type=int, default=None)
    p_cfg_set.add_argument("--sync-hub", action="store_true")
    p_cfg_set.add_argument("--json", action="store_true")
    p_cfg_set.set_defaults(func=_cmd_config_set)

    p_cfg_test = config_sub.add_parser("test", help="Probe bd serve, team-hub, and hc machines")
    p_cfg_test.add_argument("--json", action="store_true")
    p_cfg_test.set_defaults(func=_cmd_config_test)

    p_cfg_id = config_sub.add_parser(
        "identity",
        help="Discover local permanent core identity and observer alias bindings",
    )
    p_cfg_id.add_argument("--json", action="store_true")
    p_cfg_id.set_defaults(func=_cmd_config_identity)

    p_cfg_repair = config_sub.add_parser(
        "identity-repair",
        help="Preview or apply legacy identity repairs (preview by default; --apply to commit)",
    )
    p_cfg_repair.add_argument("--file", default=None, help="JSON mapping file path")
    p_cfg_repair.add_argument("--auto-prove", action="store_true", help="Propose repairs backed by hc get run-ID proof")
    repair_mode = p_cfg_repair.add_mutually_exclusive_group()
    repair_mode.add_argument("--dry-run", action="store_true", help="Preview changes without mutating (default)")
    repair_mode.add_argument("--apply", action="store_true", help="Apply validated repairs in one transaction")
    p_cfg_repair.add_argument("--json", action="store_true")
    p_cfg_repair.set_defaults(func=_cmd_config_identity_repair)
