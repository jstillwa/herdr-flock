"""Setup and version-skew diagnostics command (`team doctor`)."""

from __future__ import annotations

import argparse
import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from herdr_team import __version__
from herdr_team._install_meta import detect_local_cli_install
from herdr_team.commands._common import CliContext, _print_output, _resolve_config_path
from herdr_team.commands._doctor_checks import (
    _add_problem,
    _check_mod,
    _check_trust_files,
    _expand_path,
    _nearest_existing_dir,
    _one_line,
    _read_json_dict,
    _resolve_mod_dir,
    _validate_agy_settings_trust,
    _validate_claude_trust,
    _validate_codex_trust,
    _validate_dict_json_trust,
)
from herdr_team.config import TeamConfig
from herdr_team.core import HUB_API_VERSION
from herdr_team.herdr import (
    HcRunner,
    HerdrError,
    hc_exec,
    hc_machine_ls,
    hc_server_status,
)
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IDENTITY_VERSION,
    IdentityContext,
    IdentityError,
    IdentityUnavailableError,
)


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(str(url or "").strip()).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _check_token_file(
    name: str,
    raw_path: str,
    *,
    required: bool,
    home_dir: Path,
    problems: list[dict[str, Any]],
) -> tuple[dict[str, Any], str | None]:
    path = _expand_path(raw_path, home_dir)
    entry: dict[str, Any] = {
        "name": name,
        "path": str(path),
        "required": required,
        "ok": True,
        "exists": False,
    }
    if not os.path.lexists(path):
        if required:
            entry["ok"] = False
            entry["error"] = "missing"
            _add_problem(
                problems,
                check="token",
                target=name,
                message=f"{name} file is missing at {path}",
                action=f"create {path} with chmod 600 or update {name} in config",
            )
        return entry, None

    entry["exists"] = True
    try:
        st = os.lstat(path)
    except OSError as exc:
        entry["ok"] = False
        entry["error"] = str(exc)
        _add_problem(
            problems,
            check="token",
            target=name,
            message=f"{name} file {path} cannot be stat'd ({exc})",
            action=f"verify permissions on {path}",
        )
        return entry, None

    if stat.S_ISLNK(st.st_mode):
        entry["ok"] = False
        entry["error"] = "symlink"
        _add_problem(
            problems,
            check="token",
            target=name,
            message=f"{name} file {path} is a symlink",
            action=f"replace {path} with a regular 0600 file",
        )
        return entry, None

    if not stat.S_ISREG(st.st_mode):
        entry["ok"] = False
        entry["error"] = "not_regular_file"
        _add_problem(
            problems,
            check="token",
            target=name,
            message=f"{name} path {path} is not a regular file",
            action=f"replace {path} with a regular 0600 file",
        )
        return entry, None

    if os.name == "posix":
        mode = stat.S_IMODE(st.st_mode)
        entry["mode"] = f"{mode:04o}"
        if (mode & 0o077) != 0:
            entry["ok"] = False
            entry["error"] = "bad_permissions"
            _add_problem(
                problems,
                check="token",
                target=name,
                message=f"{name} file {path} has permissions {mode:04o} (expected 0600)",
                action=f"run chmod 600 {path}",
            )

    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        entry["ok"] = False
        entry["error"] = str(exc)
        _add_problem(
            problems,
            check="token",
            target=name,
            message=f"{name} file {path} is unreadable ({exc})",
            action=f"fix ownership/permissions with chmod 600 {path}",
        )
        return entry, None

    if not token:
        entry["ok"] = False
        entry["error"] = "empty"
        _add_problem(
            problems,
            check="token",
            target=name,
            message=f"{name} file {path} is empty",
            action=f"write a valid token to {path} with chmod 600",
        )
        return entry, None

    return entry, token


def _check_tokens(
    cfg: TeamConfig,
    *,
    home_dir: Path,
    problems: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    results: list[dict[str, Any]] = []
    hub_tok_info, hub_token = _check_token_file(
        "hub_token_file",
        cfg.hub_token_file,
        required=True,
        home_dir=home_dir,
        problems=problems,
    )
    results.append(hub_tok_info)

    bd_required = not _is_loopback_url(cfg.bd_url)
    bd_tok_info, _ = _check_token_file(
        "bd_token_file",
        cfg.bd_token_file,
        required=bd_required,
        home_dir=home_dir,
        problems=problems,
    )
    results.append(bd_tok_info)

    summary_key_file = (cfg.summary.api_key_file or "").strip()
    if summary_key_file:
        sum_tok_info, _ = _check_token_file(
            "summary.api_key_file",
            summary_key_file,
            required=True,
            home_dir=home_dir,
            problems=problems,
        )
        results.append(sum_tok_info)

    return results, hub_token


def _apply_hub_healthz_fields(info: dict[str, Any], health: dict[str, Any]) -> tuple[str, Any, Any]:
    hub_ver = str(health.get("version") or "").strip()
    hub_api_ver = health.get("api_version")
    hub_id_ver = health.get("identity_version")
    info["version"] = hub_ver
    info["git_sha"] = str(health.get("git_sha") or "").strip()
    info["api_version"] = hub_api_ver
    info["identity_version"] = hub_id_ver
    info["ok"] = True
    return hub_ver, hub_api_ver, hub_id_ver


def _check_hub(
    cfg: TeamConfig,
    *,
    hub_token: str | None,
    hub_client: HubClient | None,
    http_transport: httpx.BaseTransport | None,
    problems: list[dict[str, Any]],
) -> dict[str, Any]:
    raw_url = (cfg.hub_url or "").strip()
    parsed = urlparse(raw_url)
    info: dict[str, Any] = {
        "url": raw_url,
        "ok": False,
        "version": "",
        "git_sha": "",
        "api_version": None,
        "identity_version": None,
    }
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        info["error"] = "invalid_url"
        _add_problem(
            problems,
            check="hub_url",
            target=raw_url or "hub_url",
            message=f"hub_url '{raw_url}' is not a valid http/https URL",
            action="set a valid URL with 'team config set --hub-url <url>'",
        )
        return info

    health: dict[str, Any] | None = None
    if hub_client is not None:
        try:
            health = hub_client.healthz()
        except HubError as exc:
            info["error"] = str(exc)
            if exc.status_code in (401, 403):
                _add_problem(
                    problems,
                    check="hub_auth",
                    target=raw_url,
                    message=f"hub at {raw_url} rejected Bearer token (HTTP {exc.status_code})",
                    action=f"verify {cfg.hub_token_file} matches team-hub",
                )
            else:
                _add_problem(
                    problems,
                    check="hub_url",
                    target=raw_url,
                    message=f"hub URL {raw_url} is unreachable ({exc})",
                    action="start team-hub or update hub_url with 'team config set --hub-url <url>'",
                )
            return info
        except Exception as exc:
            info["error"] = str(exc)
            _add_problem(
                problems,
                check="hub_url",
                target=raw_url,
                message=f"hub URL {raw_url} is unreachable ({exc})",
                action="start team-hub or update hub_url with 'team config set --hub-url <url>'",
            )
            return info
    else:
        headers: dict[str, str] = {"Accept": "application/json"}
        if hub_token:
            headers["Authorization"] = f"Bearer {hub_token}"
        client = httpx.Client(
            base_url=raw_url.rstrip("/"),
            headers=headers,
            timeout=5.0,
            transport=http_transport,
        )
        try:
            resp = client.get("/healthz")
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            info["error"] = str(exc) or exc.__class__.__name__
            _add_problem(
                problems,
                check="hub_url",
                target=raw_url,
                message=f"hub URL {raw_url} is unreachable ({info['error']})",
                action="start team-hub or update hub_url with 'team config set --hub-url <url>'",
            )
            return info
        finally:
            client.close()

        if resp.status_code in (401, 403):
            info["error"] = f"http_{resp.status_code}"
            if hub_token:
                _add_problem(
                    problems,
                    check="hub_auth",
                    target=raw_url,
                    message=f"hub at {raw_url} rejected Bearer token (HTTP {resp.status_code})",
                    action=f"verify {cfg.hub_token_file} matches team-hub",
                )
            return info
        if resp.status_code >= 400:
            info["error"] = f"http_{resp.status_code}"
            _add_problem(
                problems,
                check="hub_url",
                target=raw_url,
                message=f"hub URL {raw_url} returned HTTP {resp.status_code} on /healthz",
                action="verify hub_url points to a running team-hub server",
            )
            return info
        try:
            health = resp.json()
        except ValueError as exc:
            info["error"] = f"invalid_json: {exc}"
            _add_problem(
                problems,
                check="hub_url",
                target=raw_url,
                message=f"hub URL {raw_url} returned non-JSON /healthz ({exc})",
                action="verify hub_url points to team-hub",
            )
            return info

    if not isinstance(health, dict) or health.get("status") != "ok":
        info["error"] = "invalid_healthz"
        _add_problem(
            problems,
            check="hub_url",
            target=raw_url,
            message=f"hub URL {raw_url} returned unexpected /healthz payload",
            action="verify hub_url points to a compatible team-hub",
        )
        return info

    hub_ver, hub_api_ver, hub_id_ver = _apply_hub_healthz_fields(info, health)

    if not hub_ver:
        info["ok"] = False
        _add_problem(
            problems,
            check="hub_version",
            target=raw_url,
            message=f"hub at {raw_url} did not report a version (CLI is {__version__})",
            action="upgrade team-hub to match the CLI version",
        )
    elif hub_ver != __version__:
        info["ok"] = False
        _add_problem(
            problems,
            check="hub_version",
            target=raw_url,
            message=f"version skew: CLI is {__version__}, hub at {raw_url} is {hub_ver}",
            action="upgrade CLI and team-hub to matching versions",
        )

    if isinstance(hub_api_ver, bool) or hub_api_ver != HUB_API_VERSION:
        info["ok"] = False
        _add_problem(
            problems,
            check="hub_api_version",
            target=raw_url,
            message=f"hub api_version is {hub_api_ver!r}, CLI expects {HUB_API_VERSION}",
            action="upgrade team-hub and CLI to compatible API versions",
        )

    if isinstance(hub_id_ver, bool) or hub_id_ver != IDENTITY_VERSION:
        info["ok"] = False
        _add_problem(
            problems,
            check="hub_identity_version",
            target=raw_url,
            message=f"hub identity_version is {hub_id_ver!r}, CLI expects {IDENTITY_VERSION}",
            action="upgrade team-hub and CLI to compatible identity versions",
        )

    return info


def _check_hc(
    cfg: TeamConfig,
    *,
    hc_runner: HcRunner | None,
    problems: list[dict[str, Any]],
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "ok": False,
        "own_machine": "",
        "own_name": "",
        "machines": [],
    }
    try:
        status_payload = hc_server_status(runner=hc_runner)
    except (HerdrError, OSError, ValueError) as exc:
        info["error"] = str(exc)
        _add_problem(
            problems,
            check="hc_local",
            target="local",
            message=f"local hc server is unreachable ({exc})",
            action="start herdr-core (hc) and verify 'hc server status --json'",
        )
        return info

    try:
        machines_payload = hc_machine_ls(runner=hc_runner)
    except (HerdrError, OSError, ValueError) as exc:
        info["error"] = str(exc)
        _add_problem(
            problems,
            check="hc_machines",
            target="hc machine ls",
            message=f"hc machine ls failed ({exc})",
            action="verify local hc server status and machine pairing",
        )
        return info

    try:
        id_ctx = IdentityContext.from_discovery(status_payload, machines_payload)
    except IdentityUnavailableError as exc:
        info["error"] = str(exc)
        _add_problem(
            problems,
            check="hc_identity",
            target="local",
            message=f"hc identity discovery failed ({exc})",
            action="verify 'hc server status --json' and 'hc machine ls --json' return valid IDs",
        )
        return info

    info["own_machine"] = id_ctx.own_machine
    info["own_name"] = id_ctx.own_name

    hc_ok = True
    machine_results: list[dict[str, Any]] = [
        {
            "alias": id_ctx.own_name or "local",
            "canonical_machine": id_ctx.own_machine,
            "local": True,
            "state": "connected",
            "reachable": True,
            "ok": True,
        }
    ]

    for binding in sorted(id_ctx.machines_by_id.values(), key=lambda b: b.alias):
        m_entry: dict[str, Any] = {
            "alias": binding.alias,
            "canonical_machine": binding.canonical_machine,
            "local": False,
            "state": binding.state or "unknown",
            "reachable": False,
            "ok": False,
        }
        if binding.state != "connected":
            hc_ok = False
            m_entry["error"] = f"state={binding.state or 'disconnected'}"
            _add_problem(
                problems,
                check="hc_machine",
                target=binding.alias,
                message=(
                    f"hc machine '{binding.alias}' ({binding.canonical_machine}) is {binding.state or 'disconnected'}"
                ),
                action=f"reconnect herdr-core on '{binding.alias}' and verify 'hc machine ls'",
            )
            machine_results.append(m_entry)
            continue

        try:
            # "true" does not exist on Windows hosts; hc itself is on every bound machine.
            proc = hc_exec(["hc", "--version"], on=binding.alias, runner=hc_runner)
            rc = int(getattr(proc, "returncode", 1))
            if rc != 0:
                stderr = (getattr(proc, "stderr", "") or "").strip()
                detail = stderr or f"exit {rc}"
                hc_ok = False
                m_entry["error"] = detail
                _add_problem(
                    problems,
                    check="hc_machine",
                    target=binding.alias,
                    message=(
                        f"hc machine '{binding.alias}' ({binding.canonical_machine}) "
                        f"failed reachability probe ({detail})"
                    ),
                    action=f"verify connectivity with 'hc exec --on {binding.alias} -- hc --version'",
                )
            else:
                m_entry["reachable"] = True
                m_entry["ok"] = True
        except (HerdrError, OSError, ValueError) as exc:
            hc_ok = False
            m_entry["error"] = str(exc)
            _add_problem(
                problems,
                check="hc_machine",
                target=binding.alias,
                message=(
                    f"hc machine '{binding.alias}' ({binding.canonical_machine}) failed reachability probe ({exc})"
                ),
                action=f"verify connectivity with 'hc exec --on {binding.alias} -- hc --version'",
            )
        machine_results.append(m_entry)

    configured_targets: list[tuple[str, str]] = [("default_machine", cfg.default_machine)]
    if cfg.shepherd.enabled:
        configured_targets.append(("shepherd.machine", cfg.shepherd.machine))
    for field_name, raw_target in configured_targets:
        clean = (raw_target or "").strip()
        if not clean or clean == "local":
            continue
        try:
            canon = id_ctx.normalize_machine(clean)
            id_ctx.route_for_machine(canon)
        except IdentityError as exc:
            hc_ok = False
            _add_problem(
                problems,
                check="hc_config_machine",
                target=field_name,
                message=f"configured {field_name} '{clean}' is not reachable ({exc})",
                action=f"pair '{clean}' with hc or update {field_name} in config",
            )

    info["machines"] = machine_results
    info["ok"] = hc_ok
    return info


def run_doctor(
    cfg: TeamConfig,
    *,
    hub_client: HubClient | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    config_path: str | Path | None = None,
    mod_dir: str | Path | None = None,
    home_dir: str | Path | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Run all version-skew, token, trust, hub URL, and hc reachability checks."""
    eff_home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    problems: list[dict[str, Any]] = []

    tokens, hub_token = _check_tokens(cfg, home_dir=eff_home, problems=problems)
    hub_info = _check_hub(
        cfg,
        hub_token=hub_token,
        hub_client=hub_client,
        http_transport=http_transport,
        problems=problems,
    )
    mod_info = _check_mod(
        mod_dir=mod_dir,
        home_dir=eff_home,
        hub_api_version=hub_info.get("api_version"),
        problems=problems,
    )
    trust_files = _check_trust_files(home_dir=eff_home, problems=problems)
    hc_info = _check_hc(cfg, hc_runner=hc_runner, problems=problems)
    cli_info = detect_local_cli_install(cmd_runner=cmd_runner)

    return {
        "ok": len(problems) == 0,
        "problem_count": len(problems),
        "problems": problems,
        "config_path": str(_resolve_config_path(config_path)),
        "versions": {
            "cli": __version__,
            "cli_git_sha": str(cli_info.get("git_sha") or ""),
            "cli_api_version": HUB_API_VERSION,
            "cli_identity_version": IDENTITY_VERSION,
            "hub": hub_info.get("version") or None,
            "hub_git_sha": str(hub_info.get("git_sha") or ""),
            "hub_api_version": hub_info.get("api_version"),
            "hub_identity_version": hub_info.get("identity_version"),
            "mod": mod_info.get("version") or None,
            "mod_git_sha": str(mod_info.get("git_sha") or ""),
            "mod_hub_api_version": mod_info.get("hub_api_version"),
            "mod_dir": mod_info.get("dir"),
        },
        "hub": hub_info,
        "mod": mod_info,
        "tokens": tokens,
        "trust_files": trust_files,
        "hc": hc_info,
    }


def _format_doctor(data: dict[str, Any]) -> str:
    problems = data.get("problems") or []
    if problems:
        return "\n".join(str(p.get("line") or "") for p in problems if p.get("line"))
    versions = data.get("versions") or {}
    hc_info = data.get("hc") or {}
    machines = hc_info.get("machines") or []
    return (
        f"OK: CLI {versions.get('cli', '')}, "
        f"hub {versions.get('hub', '')}, "
        f"mod {versions.get('mod', '')}, "
        f"hc {len(machines)} machine(s) reachable"
    )


def _cmd_doctor(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = run_doctor(
        ctx.cfg,
        hub_client=ctx.hub_client,
        hc_runner=ctx.hc_runner,
        cmd_runner=ctx.cmd_runner,
        config_path=ctx.config_path,
    )
    _print_output(res, as_json, _format_doctor)
    return 0 if res["ok"] else 1


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_doctor = subparsers.add_parser(
        "doctor",
        help="Check CLI/hub/mod versions, token permissions, trust files, hub URL, and hc reachability",
    )
    p_doctor.add_argument("--json", action="store_true")
    p_doctor.set_defaults(func=_cmd_doctor)


__all__ = [
    "_add_problem",
    "_check_hc",
    "_check_hub",
    "_check_mod",
    "_check_token_file",
    "_check_tokens",
    "_check_trust_files",
    "_expand_path",
    "_format_doctor",
    "_is_loopback_url",
    "_nearest_existing_dir",
    "_one_line",
    "_read_json_dict",
    "_resolve_mod_dir",
    "_validate_agy_settings_trust",
    "_validate_claude_trust",
    "_validate_codex_trust",
    "_validate_dict_json_trust",
    "register",
    "run_doctor",
]
