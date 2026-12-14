"""Hub server (`team-hub`) upgrade probe, atomic systemd swap, and rollback."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sqlite3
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
    _prune_prev_dirs,
    build_github_archive_url,
    download_and_extract_source,
    effective_user_home,
    validate_git_ref,
)
from herdr_team._upgrade_server_scripts import REMOTE_DETECT_SCRIPT, REMOTE_SWAP_SCRIPT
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
_MAX_DB_BACKUPS = 5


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


def _backup_sqlite_db(db_path: Path, stamp: str) -> Path | None:
    if not db_path.is_file():
        return None
    backup_path = db_path.parent / f"{db_path.name}.bak-{stamp}"
    if os.name == "posix":
        # Create with 0600 before sqlite3 opens the file so backups are never world-readable.
        fd = os.open(str(backup_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(str(db_path))
        dst_conn = sqlite3.connect(str(backup_path))
        src_conn.backup(dst_conn)
    except Exception:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()
        backup_path.unlink(missing_ok=True)
        raise
    else:
        dst_conn.close()
        src_conn.close()
    if os.name == "posix":
        os.chmod(backup_path, 0o600)
    baks = sorted(
        (p for p in db_path.parent.iterdir() if p.is_file() and p.name.startswith(f"{db_path.name}.bak-")),
        key=lambda p: p.name,
        reverse=True,
    )
    for stale in baks[_MAX_DB_BACKUPS:]:
        stale.unlink(missing_ok=True)
    return backup_path


def _unique_sibling(parent: Path, base_name: str, suffix: str) -> Path:
    candidate = parent / f"{base_name}.{suffix}"
    counter = 1
    while candidate.exists():
        candidate = parent / f"{base_name}.{suffix}-{counter:03d}"
        counter += 1
    return candidate


def _run_step(
    runner: CmdRunner,
    argv: list[str],
    *,
    timeout: int = 30,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "check": False, "timeout": timeout}
    if env is not None:
        kwargs["env"] = env
    return runner(argv, **kwargs)


def _rollback_systemd_swap(
    *,
    live: Path,
    prev_dir: Path,
    moved_live: bool,
    stamp: str,
    unit_name: str,
    mode: str,
    error_code: str,
    backup_path: Path | None,
    runner: CmdRunner,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    failed_dir = _unique_sibling(live.parent, live.name, f"failed-{stamp}")
    if live.exists():
        os.rename(live, failed_dir)
    if moved_live and prev_dir.exists():
        os.rename(prev_dir, live)
        if mode == "systemd_uv":
            _run_step(runner, ["uv", "tool", "install", "--force", str(live)], timeout=120)
    rb_proc = _run_step(runner, ["systemctl", "--user", "restart", "--", unit_name])
    journal_proc = _run_step(runner, ["journalctl", "--user", "-u", unit_name, "-n", "30", "--no-pager"], timeout=15)
    steps.append({"name": "rollback", "ok": rb_proc.returncode == 0, "restored": str(prev_dir)})
    return {
        "ok": False,
        "error": error_code,
        "rolled_back": True,
        "rollback": {"ok": rb_proc.returncode == 0, "restored": str(prev_dir)},
        "backup_db": str(backup_path) if backup_path else "",
        "journal": (journal_proc.stdout or journal_proc.stderr or "").strip(),
        "steps": steps,
    }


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
) -> dict[str, Any]:
    """Run cold-import validation, SQLite backup, atomic directory swap, restart, and auto-rollback."""
    clean_unit = validate_systemd_unit(unit_name)
    live, staged, db, py_exe = Path(live_dir), Path(staged_dir), Path(db_path), Path(venv_python)
    runner: CmdRunner = cmd_runner or subprocess.run
    steps: list[dict[str, Any]] = []

    cold_env = {**os.environ, "PYTHONPATH": str(staged / "src")}
    imp_proc = _run_step(runner, [str(py_exe), "-c", "import herdr_team.hub_server, herdr_team.cli"], env=cold_env)
    steps.append({"name": "cold_import", "ok": imp_proc.returncode == 0})
    if imp_proc.returncode != 0:
        return {
            "ok": False,
            "error": "cold_import_failed",
            "detail": (imp_proc.stderr or imp_proc.stdout).strip(),
            "rolled_back": False,
            "steps": steps,
        }

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    backup_path = _backup_sqlite_db(db, stamp)
    steps.append({"name": "backup_db", "ok": True, "path": str(backup_path) if backup_path else ""})

    prev_dir = _unique_sibling(live.parent, live.name, f"prev-{stamp}")
    moved_live = False
    try:
        if live.exists():
            os.rename(live, prev_dir)
            moved_live = True
        os.rename(staged, live)
    except OSError as exc:
        if moved_live and prev_dir.exists() and not live.exists():
            os.rename(prev_dir, live)
        return {
            "ok": False,
            "error": "swap_failed",
            "detail": str(exc),
            "rolled_back": moved_live,
            "backup_db": str(backup_path) if backup_path else "",
            "steps": steps,
        }
    steps.append({"name": "atomic_swap", "ok": True, "prev_dir": str(prev_dir) if moved_live else ""})

    if mode == "systemd_uv":
        uv_proc = _run_step(runner, ["uv", "tool", "install", "--force", str(live)], timeout=120)
        steps.append({"name": "install_uv_tool", "ok": uv_proc.returncode == 0})
        if uv_proc.returncode != 0:
            return _rollback_systemd_swap(
                live=live,
                prev_dir=prev_dir,
                moved_live=moved_live,
                stamp=stamp,
                unit_name=clean_unit,
                mode=mode,
                error_code="uv_install_failed",
                backup_path=backup_path,
                runner=runner,
                steps=steps,
            )

    restart_ok = _run_step(runner, ["systemctl", "--user", "restart", "--", clean_unit]).returncode == 0
    steps.append({"name": "restart_unit", "ok": restart_ok})

    healthy = False
    if restart_ok:
        try:
            healthy = bool(health_check()) if health_check is not None else True
        except Exception:
            healthy = False
    steps.append({"name": "healthz", "ok": healthy})

    if not healthy:
        return _rollback_systemd_swap(
            live=live,
            prev_dir=prev_dir,
            moved_live=moved_live,
            stamp=stamp,
            unit_name=clean_unit,
            mode=mode,
            error_code="healthz_failed" if restart_ok else "restart_failed",
            backup_path=backup_path,
            runner=runner,
            steps=steps,
        )

    _prune_prev_dirs(live.parent, live.name, keep=max_prev)
    return {
        "ok": True,
        "rolled_back": False,
        "backup_db": str(backup_path) if backup_path else "",
        "prev_dir": str(prev_dir) if moved_live else "",
        "live_dir": str(live),
        "cold_import_ok": True,
        "restarted": True,
        "healthz_ok": True,
        "steps": steps,
    }


def _parse_exec_start(exec_raw: str) -> tuple[str, str, str, str]:
    match = re.search(r"argv\[\]=([^;]+)", exec_raw)
    argv_str = match.group(1).strip() if match else exec_raw
    try:
        tokens = shlex.split(argv_str)
    except ValueError:
        tokens = argv_str.split()
    exe_path = tokens[0] if tokens else ""
    exec_host, exec_port, token_file = "", "", ""
    for idx, tok in enumerate(tokens):
        if tok == "--host" and idx + 1 < len(tokens):
            exec_host = tokens[idx + 1]
        elif tok.startswith("--host="):
            exec_host = tok.split("=", 1)[1]
        elif tok == "--port" and idx + 1 < len(tokens):
            exec_port = tokens[idx + 1]
        elif tok.startswith("--port="):
            exec_port = tok.split("=", 1)[1]
        elif tok == "--token-file" and idx + 1 < len(tokens):
            token_file = tokens[idx + 1]
        elif tok.startswith("--token-file="):
            token_file = tok.split("=", 1)[1]
    return exe_path, exec_host, exec_port, token_file


def _probe_local_systemd(unit_name: str) -> dict[str, Any]:
    clean_unit = validate_systemd_unit(unit_name)
    if not sys.platform.startswith("linux"):
        return {"os": sys.platform, "layout": "unsupported", "reason": f"Non-Linux hub OS: {sys.platform}"}
    show_cmd = [
        "systemctl",
        "--user",
        "show",
        "-p",
        "LoadState",
        "-p",
        "WorkingDirectory",
        "-p",
        "ExecStart",
        "-p",
        "EnvironmentFile",
        "--",
        clean_unit,
    ]
    proc = _run_step(subprocess.run, show_cmd, timeout=15)
    if proc.returncode != 0:
        return {"os": "Linux", "layout": "unsupported", "reason": "systemctl --user unavailable"}
    props = {
        k.strip(): v.strip()
        for line in (proc.stdout or "").splitlines()
        if "=" in line
        for k, v in [line.split("=", 1)]
    }
    if props.get("LoadState") != "loaded":
        return {"os": "Linux", "layout": "unsupported", "reason": f"Unit {clean_unit} is not loaded"}

    home = effective_user_home()
    exe_path, exec_host, exec_port, token_file = _parse_exec_start(props.get("ExecStart", ""))
    is_uv_exec = ("uv/tools/herdr-team" in exe_path) or exe_path.endswith("/.local/bin/team-hub")
    default_src = home / ".local" / "share" / "herdr-team-src"
    uv_tool_venv = home / ".local" / "share" / "uv" / "tools" / "herdr-team"

    src_dir, venv_dir, layout = "", "", "systemd_uv"
    if is_uv_exec:
        src_dir = str(default_src)
        venv_dir = str(uv_tool_venv) if uv_tool_venv.is_dir() else ""
    else:
        cands: list[Path] = []
        if exe_path and "/.venv/bin/" in exe_path:
            cands.append(Path(exe_path).parent.parent.parent)
        if props.get("WorkingDirectory"):
            cands.append(Path(props["WorkingDirectory"]))
        cands.append(default_src)
        for cand in cands:
            if (cand / "pyproject.toml").is_file():
                src_dir = str(cand)
                venv_dir = str(cand / ".venv") if (cand / ".venv").is_dir() else ""
                layout = "systemd_src"
                break
        if layout == "systemd_uv" and uv_tool_venv.is_dir():
            venv_dir = str(uv_tool_venv)

    return {
        "os": "Linux",
        "layout": layout,
        "unit": clean_unit,
        "src_dir": src_dir,
        "venv_dir": venv_dir,
        "db_path": str(home / ".local" / "state" / "herdr-team" / "hub.db"),
        "exec_host": exec_host,
        "exec_port": exec_port,
        "token_file": token_file,
    }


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
    hub_client: HubClient | None,
    cmd_runner: CmdRunner | None,
) -> dict[str, Any]:
    home = effective_user_home()
    live_dir = Path(probe["src_dir"] or (home / ".local" / "share" / "herdr-team-src"))
    venv_dir = Path(probe["venv_dir"] or (live_dir / ".venv"))
    db_path = Path(probe["db_path"] or (home / ".local" / "state" / "herdr-team" / "hub.db"))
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

    if probe["mode"] == "systemd_src" and (live_dir / ".venv").is_dir() and not (staged_dir / ".venv").exists():
        try:
            shutil.copytree(live_dir / ".venv", staged_dir / ".venv", symlinks=True)
        except OSError as exc:
            shutil.rmtree(staged_dir, ignore_errors=True)
            return {"ok": False, "error": "venv_copy_failed", "detail": str(exc), "rolled_back": False, "steps": []}

    py_cands = [
        staged_dir / ".venv" / "bin" / "python",
        venv_dir / "bin" / "python",
        home / ".local" / "share" / "uv" / "tools" / "herdr-team" / "bin" / "python",
        Path(sys.executable),
    ]
    venv_python = next((c for c in py_cands if c.is_file()), Path(sys.executable))

    health_holder: dict[str, Any] = {}

    def _health() -> bool:
        if hub_client is None:
            return True
        found = _poll_client_healthz(hub_client, timeout_sec=30.0)
        if found is not None:
            health_holder.update(found)
            return True
        return False

    res = execute_systemd_hub_swap(
        live_dir,
        staged_dir,
        db_path=db_path,
        venv_python=venv_python,
        unit_name=probe["unit"],
        mode=probe["mode"],
        cmd_runner=cmd_runner,
        health_check=_health,
    )
    if not res.get("ok") and res.get("error") in ("cold_import_failed", "swap_failed") and staged_dir.exists():
        shutil.rmtree(staged_dir, ignore_errors=True)
    if res.get("ok"):
        res["hub_version"] = str(health_holder.get("version") or "")
        res["hub_git_sha"] = str(health_holder.get("git_sha") or "")
    return res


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
