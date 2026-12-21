"""Upgrade check, status, and client/server execution CLI (`team upgrade`)."""

from __future__ import annotations

import argparse
import tarfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from herdr_team._config_upgrade import validate_github_repo_slug
from herdr_team._install_meta import detect_local_cli_install, detect_local_mod_install
from herdr_team._upgrade_client import (
    HEX_SHA_RE,
    effective_user_home,
    read_upgrade_status,
    upgrade_client,
    validate_git_ref,
)
from herdr_team._upgrade_server import probe_hub_upgrade_support, upgrade_server
from herdr_team.commands._common import CliContext, _make_hub_client, _print_output
from herdr_team.config import TeamConfig
from herdr_team.herdr import HerdrError
from herdr_team.hub_client import HubClient
from herdr_team.updates import empty_updates_payload, evaluate_update_status, fetch_github_updates


@contextmanager
def _try_open_hub_client(cfg: TeamConfig, injected: HubClient | None) -> Iterator[HubClient | None]:
    if injected is not None:
        yield injected
        return
    try:
        client = _make_hub_client(cfg, timeout=10.0)
    except (OSError, ValueError):
        yield None
        return
    try:
        yield client
    finally:
        client.close()


def _local_update_cache_path() -> Path:
    return effective_user_home() / ".local" / "state" / "herdr-team" / "update-cache.json"


def _probe_hub_and_fetch_updates(
    cfg: TeamConfig,
    hub_client: HubClient | None,
    *,
    repo: str,
    force: bool,
    persist_cache: bool = True,
    fetch_updates: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    hub_info: dict[str, Any] = {"reachable": False, "version": "", "git_sha": ""}
    cached: dict[str, Any] | None = None

    if hub_client is not None:
        try:
            health = hub_client.healthz()
            if isinstance(health, dict) and health.get("status") == "ok":
                hub_info["reachable"] = True
                hub_info["version"] = str(health.get("version") or "").strip()
                hub_info["git_sha"] = str(health.get("git_sha") or "").strip()
        except Exception:
            hub_info["reachable"] = False

    if hub_client is not None and hub_info["reachable"] and fetch_updates:
        try:
            if force:
                check_fn = getattr(hub_client, "check_updates", None)
                resp = check_fn(force=True) if callable(check_fn) else None
            else:
                get_fn = getattr(hub_client, "get_updates", None)
                resp = get_fn() if callable(get_fn) else None
            if isinstance(resp, dict):
                if not hub_info["version"] and resp.get("hub_version"):
                    hub_info["version"] = str(resp["hub_version"]).strip()
                if not hub_info["git_sha"] and resp.get("hub_git_sha"):
                    hub_info["git_sha"] = str(resp["hub_git_sha"]).strip()
                cand = resp.get("updates")
                if (
                    isinstance(cand, dict)
                    and cand.get("repo") == repo
                    and (cand.get("checked_at") or cand.get("releases") or cand.get("main"))
                ):
                    cached = cand
        except Exception:
            cached = None

    if cached is None:
        if fetch_updates:
            cached = fetch_github_updates(
                repo=repo,
                cache_path=_local_update_cache_path(),
                force=force,
                interval_hours=cfg.upgrade.check_interval_hours,
                persist_cache=persist_cache,
            )
        else:
            cached = empty_updates_payload(repo)
    return hub_info, cached


def _resolve_target_from_cache(
    cached: Mapping[str, Any],
    *,
    channel: str,
    explicit_ref: str | None,
) -> tuple[str, str, str]:
    releases = [r for r in (cached.get("releases") or []) if isinstance(r, Mapping)]
    main_info = cached.get("main") if isinstance(cached.get("main"), Mapping) else {}
    main_sha = str(main_info.get("sha") or "").strip()

    if explicit_ref:
        ref = validate_git_ref(explicit_ref)
        if channel == "main" and not HEX_SHA_RE.fullmatch(ref):
            raise ValueError(f"Channel 'main' requires a 7-40 hex commit SHA for --ref, got '{ref}'")
        sha256_url = ""
        for rel in releases:
            if str(rel.get("tag_name") or "").strip() == ref:
                sha256_url = str(rel.get("sha256sums_url") or "").strip()
                break
        git_sha = ref if channel == "main" else ""
        return ref, git_sha, sha256_url

    if channel == "main":
        if not main_sha or not HEX_SHA_RE.fullmatch(main_sha):
            raise ValueError("Could not resolve latest 'main' commit SHA; retry with --force or pass --ref <sha>")
        return main_sha, main_sha, ""

    if releases:
        latest = releases[0]
        tag = validate_git_ref(str(latest.get("tag_name") or ""))
        return tag, "", str(latest.get("sha256sums_url") or "").strip()
    raise ValueError("No published GitHub release found; pass --ref <tag> or use --channel main")


def _snapshot_versions(
    cli_info: Mapping[str, Any],
    mod_info: Mapping[str, Any],
    hub_info: Mapping[str, Any],
) -> dict[str, str]:
    return {
        "cli": str(cli_info.get("version") or ""),
        "cli_git_sha": str(cli_info.get("git_sha") or ""),
        "mod": str(mod_info.get("version") or ""),
        "mod_git_sha": str(mod_info.get("git_sha") or ""),
        "hub": str(hub_info.get("version") or ""),
        "hub_git_sha": str(hub_info.get("git_sha") or ""),
    }


def _compute_versions_after(
    cli_info: Mapping[str, Any],
    hub_info: Mapping[str, Any],
    server_res: Mapping[str, Any] | None,
    client_res: Mapping[str, Any] | None,
) -> dict[str, str]:
    mod_after = detect_local_mod_install()
    hub_after = dict(hub_info)
    if server_res and server_res.get("ok") and server_res.get("hub_version"):
        hub_after["version"] = str(server_res["hub_version"])
        hub_after["git_sha"] = str(server_res.get("hub_git_sha") or hub_after.get("git_sha") or "")
    cli_after = dict(cli_info)
    if client_res and client_res.get("ok") and client_res.get("version"):
        cli_after["version"] = str(client_res["version"])
        if client_res.get("git_sha"):
            cli_after["git_sha"] = str(client_res["git_sha"])
    return _snapshot_versions(cli_after, mod_after, hub_after)


def _format_check(data: dict[str, Any]) -> str:
    if not data.get("update_available"):
        return f"Installation is up to date on channel '{data.get('channel', 'releases')}'."
    return (
        f"Update available: {data.get('target_label') or data.get('target_id')} "
        f"(client_behind={data.get('client_behind')}, hub_behind={data.get('hub_behind')})"
    )


def _format_status(data: dict[str, Any]) -> str:
    status = data.get("status", "idle")
    target = data.get("target") or "-"
    err = data.get("error") or ""
    return f"Upgrade status: {status} (target={target})" + (f" error={err}" if err else "")


def _format_upgrade(data: dict[str, Any]) -> str:
    if data.get("dry_run"):
        return f"Prepared dry-run upgrade plan for {data.get('target', '')}."
    if data.get("handed_off"):
        return f"Handed off upgrade to detached helper (status_file={data.get('status_file', '')})."
    if data.get("ok"):
        return f"Completed upgrade to {data.get('target', '')}."
    return f"Upgrade failed: {data.get('error', 'unknown_error')} {data.get('detail', '')}".strip()


def _cmd_upgrade_check(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(args.json)
    channel = str(args.channel or ctx.cfg.upgrade.channel).strip() or "releases"
    repo = validate_github_repo_slug(ctx.cfg.upgrade.repo)
    force = bool(args.force)

    cli_info = detect_local_cli_install(cmd_runner=ctx.cmd_runner)
    mod_info = detect_local_mod_install()
    with _try_open_hub_client(ctx.cfg, ctx.hub_client) as hub:
        hub_info, cached = _probe_hub_and_fetch_updates(ctx.cfg, hub, repo=repo, force=force)

    evaluated = evaluate_update_status(
        cached=cached,
        channel=channel,
        cli_info=cli_info,
        mod_info=mod_info,
        hub_info=hub_info if hub_info["reachable"] else {},
    )
    hub_support = probe_hub_upgrade_support(cfg=ctx.cfg, hc_runner=ctx.hc_runner)

    cli_sha = str(cli_info.get("git_sha") or "").strip()
    mod_sha = str(mod_info.get("git_sha") or "").strip()
    eff_client_sha = cli_sha or mod_sha
    hub_sha = str(hub_info.get("git_sha") or "").strip()

    payload: dict[str, Any] = {
        "ok": True,
        "channel": evaluated["channel"],
        "repo": repo,
        "update_available": evaluated["update_available"],
        "target_id": evaluated["target_id"],
        "target_label": evaluated["target_label"],
        "client_behind": evaluated["client_behind"],
        "mod_behind": evaluated["mod_behind"],
        "cli_behind": evaluated["cli_behind"],
        "hub_behind": evaluated["hub_behind"],
        "skew_only": evaluated["skew_only"],
        "skipped": evaluated["skipped"],
        "checked_at": str(cached.get("checked_at") or ""),
        "last_error": str(cached.get("last_error") or ""),
        "releases": list(cached.get("releases") or []),
        "main": dict(cached.get("main") or {}),
        "unreleased_changelog": str(cached.get("unreleased_changelog") or ""),
        "changelog": list(evaluated.get("changelog") or []),
        "client": {
            "mode": str(cli_info.get("mode") or "uv_tool"),
            "repo_root": str(cli_info.get("repo_root") or ""),
            "version": str(cli_info.get("version") or ""),
            "mod_version": str(mod_info.get("version") or ""),
            "cli_version": str(cli_info.get("version") or ""),
            "git_sha": eff_client_sha,
            "short_sha": eff_client_sha[:7],
            "mod_git_sha": mod_sha,
            "mod_short_sha": mod_sha[:7],
            "mod_installed": bool(mod_info.get("installed")),
            "dirty": bool(cli_info.get("dirty")),
            "branch": str(cli_info.get("branch") or ""),
            "behind": bool(evaluated["client_behind"]),
        },
        "server": {
            "version": str(hub_info.get("version") or ""),
            "git_sha": hub_sha,
            "short_sha": hub_sha[:7],
            "behind": bool(evaluated["hub_behind"]),
            "reachable": bool(hub_info["reachable"]),
            "machine": str(ctx.cfg.hub_machine or "local"),
            "url": str(ctx.cfg.hub_url or ""),
        },
        "hub_support": hub_support,
    }
    _print_output(payload, as_json, _format_check)
    return 0


def _cmd_upgrade_status(args: argparse.Namespace, ctx: CliContext) -> int:
    _ = ctx
    status = read_upgrade_status(args.status_file)
    _print_output(status, bool(args.json), _format_status)
    return 0


def _build_upgrade_error_payload(
    *,
    error: str,
    detail: str,
    dry_run: bool,
    target_ref: str,
    channel: str,
    server_res: dict[str, Any] | None,
    client_res: dict[str, Any] | None,
    steps: list[dict[str, Any]],
    versions_before: dict[str, str],
    versions_after: dict[str, str],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": error,
        "detail": detail,
        "dry_run": dry_run,
        "target": target_ref,
        "channel": channel,
        "server": server_res,
        "client": client_res,
        "steps": steps,
        "handed_off": False,
        "status_file": "",
        "versions_before": versions_before,
        "versions_after": versions_after,
    }
    if server_res is not None and not server_res.get("ok"):
        payload["rolled_back"] = bool(server_res.get("rolled_back"))
        payload["rollback"] = server_res.get("rollback")
        payload["manual_steps"] = list(server_res.get("manual_steps") or [])
    return payload


def _cmd_upgrade(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(args.json)
    do_all = bool(args.all)
    do_server = do_all or bool(args.server)
    do_client = do_all or bool(args.client) or not do_server

    channel = str(args.channel or ctx.cfg.upgrade.channel).strip() or "releases"
    repo = validate_github_repo_slug(ctx.cfg.upgrade.repo)
    dry_run = bool(args.dry_run)
    explicit_ref = args.ref
    force_cli = bool(args.force_cli)

    cli_info = detect_local_cli_install(cmd_runner=ctx.cmd_runner)
    mod_info = detect_local_mod_install()
    steps: list[dict[str, Any]] = []
    server_res: dict[str, Any] | None = None
    client_res: dict[str, Any] | None = None
    target_ref = str(explicit_ref or "")
    hub_info: dict[str, Any] = {"reachable": False, "version": "", "git_sha": ""}
    versions_before = _snapshot_versions(cli_info, mod_info, hub_info)

    try:
        with _try_open_hub_client(ctx.cfg, ctx.hub_client) as hub:
            hub_info, cached = _probe_hub_and_fetch_updates(
                ctx.cfg,
                hub,
                repo=repo,
                force=False,
                persist_cache=not dry_run,
                fetch_updates=not (dry_run and bool(explicit_ref)),
            )
            versions_before = _snapshot_versions(cli_info, mod_info, hub_info)
            target_ref, git_sha, sha256_url = _resolve_target_from_cache(
                cached,
                channel=channel,
                explicit_ref=explicit_ref,
            )

            # Upgrade Hub Server before Desktop Client so routes exist before mod hot-reload.
            if do_server:
                server_res = upgrade_server(
                    channel=channel,
                    target_ref=target_ref,
                    repo=repo,
                    cfg=ctx.cfg,
                    dry_run=dry_run,
                    git_sha=git_sha,
                    sha256sums_url=sha256_url,
                    hub_client=hub,
                    hc_runner=ctx.hc_runner,
                    cmd_runner=ctx.cmd_runner,
                )
                steps.extend(server_res.get("steps") or [])
                if not server_res.get("ok"):
                    err_out = _build_upgrade_error_payload(
                        error=str(server_res.get("error") or "server_upgrade_failed"),
                        detail=str(server_res.get("detail") or server_res.get("reason") or ""),
                        dry_run=dry_run,
                        target_ref=target_ref,
                        channel=channel,
                        server_res=server_res,
                        client_res=None,
                        steps=steps,
                        versions_before=versions_before,
                        versions_after=versions_before,
                    )
                    _print_output(err_out, as_json, _format_upgrade)
                    return 1

            if do_client:
                client_res = upgrade_client(
                    channel=channel,
                    target_ref=target_ref,
                    repo=repo,
                    cfg=ctx.cfg,
                    force_reinstall_cli=force_cli,
                    dry_run=dry_run,
                    explicit_ref=bool(explicit_ref),
                    git_sha=git_sha,
                    sha256sums_url=sha256_url,
                    cli_info=cli_info,
                    cmd_runner=ctx.cmd_runner,
                )
                steps.extend(client_res.get("steps") or [])
                if not client_res.get("ok"):
                    versions_after = _compute_versions_after(cli_info, hub_info, server_res, client_res)
                    err_out = _build_upgrade_error_payload(
                        error=str(client_res.get("error") or "client_upgrade_failed"),
                        detail=str(client_res.get("detail") or ""),
                        dry_run=dry_run,
                        target_ref=target_ref,
                        channel=channel,
                        server_res=server_res,
                        client_res=client_res,
                        steps=steps,
                        versions_before=versions_before,
                        versions_after=versions_after,
                    )
                    _print_output(err_out, as_json, _format_upgrade)
                    return 1

            versions_after = _compute_versions_after(cli_info, hub_info, server_res, client_res)
    except (RuntimeError, httpx.HTTPError, tarfile.TarError, OSError, HerdrError, ValueError) as exc:
        versions_after = _compute_versions_after(cli_info, hub_info, server_res, client_res)
        err_out = _build_upgrade_error_payload(
            error="upgrade_failed",
            detail=str(exc),
            dry_run=dry_run,
            target_ref=target_ref,
            channel=channel,
            server_res=server_res,
            client_res=client_res,
            steps=steps,
            versions_before=versions_before,
            versions_after=versions_after,
        )
        _print_output(err_out, as_json, _format_upgrade)
        return 1

    payload = {
        "ok": True,
        "dry_run": dry_run,
        "target": target_ref,
        "channel": channel,
        "server": server_res,
        "client": client_res,
        "steps": steps,
        "handed_off": bool((client_res or {}).get("handed_off")),
        "status_file": str((client_res or {}).get("status_file") or ""),
        "versions_before": versions_before,
        "versions_after": versions_after,
    }
    _print_output(payload, as_json, _format_upgrade)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_up = subparsers.add_parser(
        "upgrade",
        help="Check for updates and upgrade This Desktop client and/or team-hub server",
    )
    p_up.add_argument("--client", action="store_true", help="Upgrade local CLI, mods, layouts, and drain service")
    p_up.add_argument("--server", action="store_true", help="Upgrade local or remote team-hub systemd service")
    p_up.add_argument("--all", action="store_true", help="Upgrade Hub Server first, then This Desktop client")
    p_up.add_argument("--channel", choices=("releases", "main"), default=None)
    p_up.add_argument("--ref", default=None, help="Target release tag or commit SHA")
    p_up.add_argument("--dry-run", action="store_true", help="Preview upgrade plan without modifying files")
    p_up.add_argument("--force-cli", action="store_true", help="Force uv tool reinstall even for editable checkouts")
    p_up.add_argument("--json", action="store_true")
    p_up.set_defaults(func=_cmd_upgrade)

    up_sub = p_up.add_subparsers(dest="upgrade_action")

    p_check = up_sub.add_parser("check", help="Check installed vs latest GitHub release/main versions")
    p_check.add_argument("--force", action="store_true", help="Bypass update cache and re-query GitHub")
    p_check.add_argument("--channel", choices=("releases", "main"), default=None)
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=_cmd_upgrade_check)

    p_status = up_sub.add_parser("status", help="Read detached Windows upgrade helper status")
    p_status.add_argument("--status-file", default=None)
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=_cmd_upgrade_status)


__all__ = ["register"]
