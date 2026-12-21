"""Hub server (`team-hub`) upgrade probe, unified systemd swap, and rollback."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from herdr_team._config_upgrade import validate_github_repo_slug
from herdr_team._upgrade_client import (
    build_github_archive_url,
    download_and_extract_source,
    effective_user_home,
    validate_git_ref,
)
from herdr_team._upgrade_server_scripts import (
    REMOTE_DETECT_SCRIPT,
    REMOTE_SWAP_SCRIPT,
    load_detect_namespace,
    load_swap_namespace,
)
from herdr_team.config import TeamConfig
from herdr_team.herdr import HcRunner, HerdrError, hc_exec_python_script, hc_machine_ls, hc_server_status
from herdr_team.hub_client import HubClient
from herdr_team.identity import IdentityContext, IdentityError, is_canonical_machine

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]
HealthCheckFn = Callable[[], bool]

DEFAULT_HUB_UNIT = "herdr-team-hub.service"
_UNIT_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}\.service$")
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", ""})
_REMOTE_UPGRADE_TIMEOUT_SEC = 240.0
_MAX_PREV_TREES = 3


def validate_systemd_unit(unit_name: str) -> str:
    """Validate a systemd service unit name against a strict allowlist."""
    clean = str(unit_name or "").strip()
    if not _UNIT_NAME_RE.fullmatch(clean):
        raise ValueError(f"Invalid systemd unit name: {unit_name!r}")
    return clean


def _is_loopback_hub_url(url: str) -> bool:
    host = (urlparse(str(url or "").strip()).hostname or "").lower()
    return host in _LOOPBACK_HOSTS


def _manual_upgrade_steps(machine: str, repo: str, target_ref: str = "") -> list[str]:
    ref_hint = target_ref or "latest release tag"
    prefix = f"On hub host '{machine}'" if machine and machine != "local" else "On the hub host"
    return [
        f"{prefix}, back up ~/.local/state/herdr-team/hub.db before upgrading.",
        f"Fetch and install {repo} ({ref_hint}) with `uv tool install --force` or `git pull --ff-only`.",
        "Restart the `team-hub` service and verify GET /healthz returns 200 OK.",
    ]


def execute_systemd_hub_swap(
    live_dir: Path | str,
    staged_dir: Path | str,
    *,
    db_path: Path | str,
    venv_python: Path | str,
    unit_name: str = DEFAULT_HUB_UNIT,
    mode: str = "systemd_src",
    cmd_runner: CmdRunner | None = None,
    health_check: HealthCheckFn | None = None,
    max_prev: int = _MAX_PREV_TREES,
    hub_url: str = "http://127.0.0.1:8421",
    exec_host: str = "",
    exec_port: str = "",
    token_file: str = "",
    git_sha: str = "",
    healthz_timeout_sec: float = 30.0,
    copy_fn: Callable[[str, str], Any] | None = None,
    _lock_held: bool = False,
) -> dict[str, Any]:
    """Run the unified transactional hub swap engine on a local systemd unit."""
    clean_unit = validate_systemd_unit(unit_name)
    home = effective_user_home()
    cfg = {
        "mode": mode,
        "unit": clean_unit,
        "src_dir": str(live_dir),
        "staged_dir": str(staged_dir),
        "venv_dir": str(Path(venv_python).parent.parent) if venv_python else "",
        "venv_python": str(venv_python),
        "db_path": str(db_path),
        "hub_url": hub_url,
        "exec_host": exec_host,
        "exec_port": exec_port,
        "token_file": token_file,
        "git_sha": git_sha,
        "healthz_timeout_sec": healthz_timeout_sec,
        "max_prev": max_prev,
    }
    swap_ns = load_swap_namespace()
    return swap_ns["run_swap_transaction"](
        cfg,
        run_cmd=cmd_runner,
        health_check=health_check,
        copy_fn=copy_fn,
        home=home,
        lock_held=_lock_held,
    )


def _probe_local_systemd(unit_name: str) -> dict[str, Any]:
    clean_unit = validate_systemd_unit(unit_name)
    os_name = "Linux" if sys.platform.startswith("linux") else sys.platform
    detect_ns = load_detect_namespace()
    return detect_ns["detect_systemd_unit"](clean_unit, home=effective_user_home(), os_name=os_name)


def _resolve_hub_machine_target(raw_machine: str, hc_runner: HcRunner | None) -> tuple[str, str | None]:
    """Resolve ``cfg.hub_machine`` into ``(display_machine, routed_on_or_none)``."""
    machine = (raw_machine or "").strip() or "local"
    if machine == "local":
        return "local", None
    if is_canonical_machine(machine):
        try:
            id_ctx = IdentityContext.from_discovery(
                hc_server_status(runner=hc_runner),
                hc_machine_ls(runner=hc_runner),
            )
            routed = id_ctx.route_for_machine(machine)
            return ("local", None) if routed is None else (routed, routed)
        except (HerdrError, IdentityError, OSError, ValueError):
            return machine, machine
    return machine, machine


def probe_hub_upgrade_support(
    *,
    cfg: TeamConfig,
    hc_runner: HcRunner | None = None,
    unit_name: str = DEFAULT_HUB_UNIT,
) -> dict[str, Any]:
    """Probe whether the configured `team-hub` host supports automated systemd upgrades."""
    clean_unit = validate_systemd_unit(unit_name)
    repo = cfg.upgrade.repo
    machine, on_target = _resolve_hub_machine_target(cfg.hub_machine, hc_runner)

    if machine == "local" and not _is_loopback_hub_url(cfg.hub_url):
        reason = "hub_machine is 'local' while hub_url points to a non-loopback host; set hub_machine in config"
        return {
            "supported": False,
            "mode": "unsupported",
            "reason": reason,
            "manual_steps": _manual_upgrade_steps(machine, repo),
            "os": "",
            "unit": clean_unit,
            "src_dir": "",
            "venv_dir": "",
            "db_path": "",
            "exec_host": "",
            "exec_port": "",
            "token_file": "",
            "machine": machine,
        }

    raw: dict[str, Any] = {}
    try:
        if machine == "local" and hc_runner is None:
            raw = _probe_local_systemd(clean_unit)
        else:
            proc = hc_exec_python_script(REMOTE_DETECT_SCRIPT, [clean_unit], on=on_target, runner=hc_runner)
            if int(getattr(proc, "returncode", 1)) != 0:
                detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
                raw = {"os": "", "layout": "unsupported", "reason": detail or "remote hub probe failed"}
            else:
                parsed = json.loads((getattr(proc, "stdout", "") or "").strip() or "{}")
                raw = parsed if isinstance(parsed, dict) else {"layout": "unsupported", "reason": "invalid probe JSON"}
    except (HerdrError, OSError, ValueError, subprocess.SubprocessError) as exc:
        raw = {"os": "", "layout": "unsupported", "reason": str(exc)}

    mode = str(raw.get("layout") or raw.get("mode") or "unsupported").strip()
    supported = mode in ("systemd_src", "systemd_uv")
    reason = str(raw.get("reason") or ("" if supported else f"Hub layout '{mode}' requires manual upgrade"))
    return {
        "supported": supported,
        "mode": mode if supported else "unsupported",
        "reason": reason,
        "manual_steps": [] if supported else _manual_upgrade_steps(machine, repo),
        "os": str(raw.get("os") or ""),
        "unit": str(raw.get("unit") or clean_unit),
        "src_dir": str(raw.get("src_dir") or ""),
        "venv_dir": str(raw.get("venv_dir") or ""),
        "db_path": str(raw.get("db_path") or ""),
        "exec_host": str(raw.get("exec_host") or ""),
        "exec_port": str(raw.get("exec_port") or ""),
        "token_file": str(raw.get("token_file") or ""),
        "machine": machine,
    }


def _poll_client_healthz(hub_client: HubClient, *, timeout_sec: float = 10.0) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_sec
    while True:
        try:
            health = hub_client.healthz()
            if isinstance(health, dict) and health.get("status") == "ok":
                return health
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def _upgrade_local_systemd_hub(
    *,
    probe: dict[str, Any],
    repo: str,
    channel: str,
    target_ref: str,
    git_sha: str,
    sha256sums_url: str,
    hub_url: str,
    hub_client: HubClient | None,
    cmd_runner: CmdRunner | None,
) -> dict[str, Any]:
    home = effective_user_home()
    live_dir = Path(probe["src_dir"] or (home / ".local" / "share" / "herdr-team-src"))
    venv_dir = Path(probe["venv_dir"] or (live_dir / ".venv"))
    db_path = Path(probe["db_path"] or (home / ".local" / "state" / "herdr-team" / "hub.db"))
    lock_path = home / ".local" / "state" / "herdr-team" / "deploy.lock"
    swap_ns = load_swap_namespace()
    try:
        with swap_ns["deploy_lock"](lock_path):
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
            staged_dir, _ = download_and_extract_source(
                repo=repo,
                channel=channel,
                target_ref=target_ref,
                git_sha=git_sha,
                sha256sums_url=sha256sums_url,
                parent_dir=live_dir.parent,
                staged_name=f"{live_dir.name}.new-{stamp}",
            )
            py_cands = [
                staged_dir / ".venv" / "bin" / "python",
                venv_dir / "bin" / "python",
                home / ".local" / "share" / "uv" / "tools" / "herdr-team" / "bin" / "python",
                Path(sys.executable),
            ]
            venv_python = next((c for c in py_cands if c.is_file()), Path(sys.executable))

            health_holder: dict[str, Any] = {}
            health_cb: HealthCheckFn | None = None
            if hub_client is not None:

                def _health(*, is_rollback: bool = False) -> bool:
                    found = _poll_client_healthz(hub_client, timeout_sec=30.0)
                    if found is None:
                        return False
                    if not is_rollback and not swap_ns["sha_matches"](found.get("git_sha"), git_sha):
                        return False
                    health_holder.update(found)
                    return True

                _health._supports_is_rollback = True  # type: ignore[attr-defined]
                health_cb = _health

            res = execute_systemd_hub_swap(
                live_dir,
                staged_dir,
                db_path=db_path,
                venv_python=venv_python,
                unit_name=probe["unit"],
                mode=probe["mode"],
                cmd_runner=cmd_runner,
                health_check=health_cb,
                hub_url=hub_url,
                exec_host=probe.get("exec_host", ""),
                exec_port=probe.get("exec_port", ""),
                token_file=probe.get("token_file", ""),
                git_sha=git_sha,
                _lock_held=True,
            )
            if not res.get("ok") and staged_dir.exists():
                shutil.rmtree(staged_dir, ignore_errors=True)
            if res.get("ok"):
                hz_data = health_holder or (res.get("healthz") if isinstance(res.get("healthz"), dict) else {})
                res["hub_version"] = str(hz_data.get("version") or "")
                res["hub_git_sha"] = str(hz_data.get("git_sha") or "")
            return res
    except BlockingIOError as exc:
        return {
            "ok": False,
            "error": "deploy_in_progress",
            "detail": str(exc) or "another hub deploy is already in progress",
            "rolled_back": False,
            "steps": [],
        }


def _execute_remote_hub_upgrade(
    *,
    probe: dict[str, Any],
    repo: str,
    channel: str,
    target_ref: str,
    git_sha: str,
    sha256sums_url: str,
    hub_url: str,
    hub_client: HubClient | None,
    hc_runner: HcRunner | None,
) -> dict[str, Any]:
    payload = {
        "mode": probe["mode"],
        "unit": probe["unit"],
        "src_dir": probe["src_dir"],
        "venv_dir": probe["venv_dir"],
        "db_path": probe["db_path"],
        "exec_host": probe.get("exec_host", ""),
        "exec_port": probe.get("exec_port", ""),
        "token_file": probe.get("token_file", ""),
        "archive_url": build_github_archive_url(repo, channel=channel, target_ref=target_ref),
        "repo": repo,
        "channel": channel,
        "target_ref": target_ref,
        "git_sha": git_sha,
        "sha256sums_url": sha256sums_url,
        "hub_url": hub_url,
    }
    on_target = None if probe["machine"] == "local" else probe["machine"]
    try:
        proc = hc_exec_python_script(
            REMOTE_SWAP_SCRIPT,
            [],
            on=on_target,
            input_text=json.dumps(payload),
            runner=hc_runner,
            timeout=_REMOTE_UPGRADE_TIMEOUT_SEC,
        )
    except HerdrError as exc:
        return {
            "ok": False,
            "error": "timeout" if exc.kind == "timeout" else "remote_exec_failed",
            "detail": str(exc),
            "rolled_back": False,
            "machine": probe["machine"],
            "mode": probe["mode"],
            "steps": [{"name": "remote_hub_swap", "ok": False, "detail": str(exc)}],
        }

    stdout = (getattr(proc, "stdout", "") or "").strip()
    stderr = (getattr(proc, "stderr", "") or "").strip()
    try:
        remote_res = json.loads(stdout) if stdout else {}
    except ValueError:
        remote_res = {}
    if not isinstance(remote_res, dict):
        remote_res = {}

    if int(getattr(proc, "returncode", 1)) != 0 or not remote_res.get("ok"):
        return {
            "ok": False,
            "error": str(remote_res.get("error") or "server_upgrade_failed"),
            "detail": str(remote_res.get("detail") or stderr or stdout),
            "rolled_back": bool(remote_res.get("rolled_back")),
            "rollback": remote_res.get("rollback"),
            "backup_db": str(remote_res.get("backed_up_db") or remote_res.get("backup_db") or ""),
            "journal": str(remote_res.get("journal") or ""),
            "machine": probe["machine"],
            "mode": probe["mode"],
            "steps": [{"name": "remote_hub_swap", "ok": False, "rolled_back": bool(remote_res.get("rolled_back"))}],
        }

    health_after: dict[str, Any] | None = None
    if hub_client is not None:
        health_after = _poll_client_healthz(hub_client, timeout_sec=10.0)
        if health_after is None:
            return {
                "ok": False,
                "error": "healthz_unreachable",
                "detail": "Hub restarted remotely but /healthz did not respond from client",
                "rolled_back": False,
                "machine": probe["machine"],
                "mode": probe["mode"],
                "steps": [
                    {"name": "remote_hub_swap", "ok": True},
                    {"name": "verify_healthz", "ok": False},
                ],
            }

    return {
        "ok": True,
        "rolled_back": False,
        "mode": str(remote_res.get("layout") or probe["mode"]),
        "machine": probe["machine"],
        "target": target_ref,
        "backup_db": str(remote_res.get("backed_up_db") or remote_res.get("backup_db") or ""),
        "cold_import_ok": bool(remote_res.get("cold_import_ok", True)),
        "restarted": bool(remote_res.get("restarted", True)),
        "healthz_ok": bool(remote_res.get("healthz_ok", True)),
        "hub_version": str((health_after or {}).get("version") or ""),
        "hub_git_sha": str((health_after or {}).get("git_sha") or ""),
        "steps": [
            {"name": "remote_hub_swap", "ok": True},
            {"name": "verify_healthz", "ok": True},
        ],
    }


def upgrade_server(
    *,
    channel: str,
    target_ref: str,
    repo: str,
    cfg: TeamConfig,
    dry_run: bool = False,
    git_sha: str = "",
    sha256sums_url: str = "",
    hub_client: HubClient | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: CmdRunner | None = None,
    unit_name: str = DEFAULT_HUB_UNIT,
) -> dict[str, Any]:
    """Upgrade the local or remote `team-hub` systemd service with `/healthz` rollback."""
    clean_repo = validate_github_repo_slug(repo)
    clean_ref = validate_git_ref(target_ref)
    clean_unit = validate_systemd_unit(unit_name)
    eff_channel = "main" if str(channel or "").strip().lower() == "main" else "releases"
    probe = probe_hub_upgrade_support(cfg=cfg, hc_runner=hc_runner, unit_name=clean_unit)

    if not probe["supported"]:
        return {
            "ok": False,
            "error": "unsupported_hub_layout",
            "layout": "unsupported_hub_layout",
            "reason": probe["reason"],
            "manual_steps": _manual_upgrade_steps(probe["machine"], clean_repo, clean_ref),
            "machine": probe["machine"],
            "steps": [],
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": probe["mode"],
            "machine": probe["machine"],
            "target": clean_ref,
            "steps": [{"name": "dry_run", "ok": True, "mode": probe["mode"], "machine": probe["machine"]}],
        }

    if probe["machine"] == "local" and hc_runner is None:
        return _upgrade_local_systemd_hub(
            probe=probe,
            repo=clean_repo,
            channel=eff_channel,
            target_ref=clean_ref,
            git_sha=git_sha,
            sha256sums_url=sha256sums_url,
            hub_url=cfg.hub_url,
            hub_client=hub_client,
            cmd_runner=cmd_runner,
        )

    return _execute_remote_hub_upgrade(
        probe=probe,
        repo=clean_repo,
        channel=eff_channel,
        target_ref=clean_ref,
        git_sha=git_sha,
        sha256sums_url=sha256sums_url,
        hub_url=cfg.hub_url,
        hub_client=hub_client,
        hc_runner=hc_runner,
    )


__all__ = [
    "DEFAULT_HUB_UNIT",
    "REMOTE_DETECT_SCRIPT",
    "REMOTE_SWAP_SCRIPT",
    "execute_systemd_hub_swap",
    "probe_hub_upgrade_support",
    "upgrade_server",
    "validate_systemd_unit",
]
