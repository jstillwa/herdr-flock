"""Client upgrade orchestrator for editable git checkouts and standalone installs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from herdr_team import __version__, _install_meta
from herdr_team._config_upgrade import validate_github_repo_slug
from herdr_team._install_meta import resolve_herdr_home, resolve_user_home, write_install_meta
from herdr_team._mod_installer import install_mods_from_source, safe_extract_tarball
from herdr_team.config import TeamConfig
from herdr_team.core.atomic_io import atomic_write_text, write_temp_bytes
from herdr_team.core.time import utc_iso
from herdr_team.updates import GITHUB_ARCHIVE_HOSTS, safe_https_get, validate_sha256sums_url

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]

_GIT_REF_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
HEX_SHA_RE: re.Pattern[str] = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SHA256_HEX_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")
_GIT_PSEUDOREFS: frozenset[str] = frozenset(
    {"HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_HEAD"}
)
_CLI_REINSTALL_FILES: frozenset[str] = frozenset({"pyproject.toml", "uv.lock"})
_DRAIN_UNIT = "herdr-team-drain.service"
_MACOS_DRAIN_PLIST = "io.herdr.team-drain.plist"
_MAX_PREV_TREES = 3
_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
_MAX_SHA256SUMS_BYTES = 1 * 1024 * 1024
_DOWNLOAD_TIMEOUT_SEC = 60.0
_CMD_TIMEOUT_SEC = 120.0

# Static PowerShell helper reading all dynamic parameters from immutable per-run upgrade-handoff.json.
_WINDOWS_HANDOFF_PS1 = r"""
param([Parameter(Mandatory = $true)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
$cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$StatusPath = [string]$cfg.status_file
$Steps = [System.Collections.ArrayList]@(@($cfg.pre_steps) | Where-Object { $null -ne $_ })
function Write-Status([string]$State, [bool]$Ok, [string]$Err) {
  $payload = [ordered]@{ status = $State; ok = $Ok; target = [string]$cfg.target_ref; channel = [string]$cfg.channel; started_at = [string]$cfg.started_at; steps = @($Steps); error = $Err }
  if ($State -ne 'running') { $payload['finished_at'] = (Get-Date).ToUniversalTime().ToString('o') }
  [System.IO.File]::WriteAllText("$StatusPath.tmp", (($payload | ConvertTo-Json -Depth 8) + "`n"), $utf8NoBom)
  Move-Item -LiteralPath "$StatusPath.tmp" -Destination $StatusPath -Force
}
function Test-IsHerdrDrainProcess([string]$Name, [string]$ExecutablePath, [string]$CommandLine, [string]$UvToolDir, [string]$LocalBinDir) {
  $exeNorm = ([string]$ExecutablePath).Replace('/', '\'); $cmd = [string]$CommandLine; $procName = [string]$Name
  if ($UvToolDir) {
    $uvPrefix = $UvToolDir.TrimEnd('\', '/').Replace('/', '\') + '\'
    if ($exeNorm -and $exeNorm.StartsWith($uvPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
  }
  if ($procName -ieq 'team.exe' -and $cmd -match '\bmessages\s+drain\b' -and $cmd -match '--watch\b') {
    $localTeam = if ($LocalBinDir) { $LocalBinDir.TrimEnd('\', '/').Replace('/', '\') + '\team.exe' } else { '' }
    if (-not $exeNorm -or ($localTeam -and $exeNorm -ieq $localTeam)) { return $true }
  }
  return ($procName -in @('powershell.exe', 'pwsh.exe', 'pwsh') -and $cmd -match '(?i)-File\s+["'']?[^"'']*[/\\]herdr-team[/\\]drain-runner\.ps1["'']?(?:\s|$)')
}
function Stop-DrainProcesses {
  $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
  if (-not $procs) { return }
  $uvToolDir = if ($cfg.uv_tool_dir) { [string]$cfg.uv_tool_dir } elseif ($env:APPDATA) { Join-Path $env:APPDATA 'uv\tools\herdr-team' } else { '' }
  $localBinDir = if ($cfg.local_bin_dir) { [string]$cfg.local_bin_dir } else { Join-Path $env:USERPROFILE '.local\bin' }
  $targets = @()
  foreach ($p in $procs) {
    if ($p.ProcessId -eq $PID) { continue }
    if (Test-IsHerdrDrainProcess $p.Name $p.ExecutablePath $p.CommandLine $uvToolDir $localBinDir) {
      $targets += [int]$p.ProcessId; Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
  }
  for ($i = 0; $i -lt 20 -and $targets.Count -gt 0; $i++) {
    if (@($targets | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }).Count -eq 0) { break }
    Start-Sleep -Milliseconds 250
  }
}
$lockStream = $null; $lockPath = [string]$cfg.lock_file
if ($lockPath) {
  for ($i = 0; $i -lt 50; $i++) {
    try { $lockStream = [System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None'); break } catch [System.IO.IOException] { Start-Sleep -Milliseconds 100 }
  }
  if ($null -eq $lockStream) { exit 8 }
}
$localBin = if ($cfg.local_bin_dir) { [string]$cfg.local_bin_dir } else { Join-Path $env:USERPROFILE '.local\bin' }
if (Test-Path -LiteralPath $localBin) { $env:PATH = "$localBin;$env:PATH" }
$hadDrain = $null -ne (Get-ScheduledTask -TaskName 'HerdrTeamDrain' -ErrorAction SilentlyContinue)
try {
  for ($i = 0; $i -lt 60 -and (Get-Process -Id ([int]$cfg.parent_pid) -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
  if ($hadDrain) { Stop-ScheduledTask -TaskName 'HerdrTeamDrain' -ErrorAction SilentlyContinue; [void]$Steps.Add(@{ name = 'drain_stop'; ok = $true }) }
  Stop-DrainProcesses; Write-Status 'running' $true ''
  $srcDir = [string]$cfg.src_dir; $stagedDir = [string]$cfg.staged_dir
  if ($stagedDir -and (Test-Path -LiteralPath $stagedDir)) {
    $prevDir = "$srcDir.prev-$((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ'))"; $movedLive = $false
    try {
      if (Test-Path -LiteralPath $srcDir) { Move-Item -LiteralPath $srcDir -Destination $prevDir -Force; $movedLive = $true }
      Move-Item -LiteralPath $stagedDir -Destination $srcDir -Force
    } catch {
      if ($movedLive -and (Test-Path -LiteralPath $prevDir) -and -not (Test-Path -LiteralPath $srcDir)) { Move-Item -LiteralPath $prevDir -Destination $srcDir -Force }
      throw
    }
    $prevs = Get-ChildItem -LiteralPath (Split-Path $srcDir -Parent) -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$(Split-Path $srcDir -Leaf).prev*" } | Sort-Object Name -Descending
    foreach ($stale in ($prevs | Select-Object -Skip 3)) { Remove-Item -LiteralPath $stale.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    [void]$Steps.Add(@{ name = 'swap_source'; ok = $true; src_dir = $srcDir }); Write-Status 'running' $true ''
  }
  $uvArgs = @('tool', 'install', '--force') + $(if ($cfg.editable) { @('--editable') } else { @() }) + @($srcDir)
  & ([string]$cfg.uv_bin) @uvArgs; if ($LASTEXITCODE -ne 0) { throw "uv tool install failed with exit $LASTEXITCODE" }
  [void]$Steps.Add(@{ name = 'install_cli'; ok = $true }); Write-Status 'running' $true ''
  $modPy = 'import json, sys; from herdr_team._mod_installer import install_mods_from_source; c = json.loads(open(sys.argv[1], encoding="utf-8-sig").read()); install_mods_from_source(c["src_dir"], herdr_home=c["herdr_home"], backup_root=c["backup_root"], install_meta=c["meta"], run_check=True)'
  & ([string]$cfg.python_exe) -c $modPy $ConfigPath; if ($LASTEXITCODE -ne 0) { throw "mod install failed with exit $LASTEXITCODE" }
  [void]$Steps.Add(@{ name = 'install_mods'; ok = $true }); Write-Status 'completed' $true ''
} catch {
  $msg = $_.Exception.Message; [void]$Steps.Add(@{ name = 'error'; ok = $false; detail = $msg }); Write-Status 'failed' $false $msg; exit 1
} finally {
  if ($hadDrain) { Start-ScheduledTask -TaskName 'HerdrTeamDrain' -ErrorAction SilentlyContinue }
  if ($null -ne $lockStream) { $lockStream.Dispose() }
}
""".lstrip()


def effective_user_home() -> Path:
    """Resolve user home via ``_install_meta.resolve_user_home``, supporting simulated non-Windows tests on Win32."""
    if os.name == "nt" and sys.platform != "win32":
        env_home = (os.environ.get("HOME") or "").strip()
        if env_home and len(env_home) >= 3 and env_home[0].isalpha() and env_home[1] == ":":
            return Path(env_home)
    return resolve_user_home()


def default_upgrade_status_path(home_dir: Path | None = None) -> Path:
    """Return the canonical upgrade status JSON path under ``~/.local/state/herdr-team``."""
    base = home_dir if home_dir is not None else effective_user_home()
    return base / ".local" / "state" / "herdr-team" / "upgrade-status.json"


def read_upgrade_status(status_file: Path | str | None = None) -> dict[str, Any]:
    """Read the persisted upgrade status JSON file, returning an idle payload if absent."""
    path = Path(status_file).expanduser() if status_file is not None else default_upgrade_status_path()
    base: dict[str, Any] = {
        "status": "idle",
        "ok": True,
        "target": "",
        "steps": [],
        "error": "",
        "status_file": str(path),
    }
    if not path.is_file():
        return base
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return {**base, "status": "failed", "ok": False, "error": f"invalid_status_file: {exc}"}
    if not isinstance(loaded, dict):
        return {**base, "status": "failed", "ok": False, "error": "invalid_status_file"}
    return {**base, **loaded, "status_file": str(path)}


def validate_git_ref(ref: str) -> str:
    """Validate a git ref, tag, branch, or SHA against a strict allowlist."""
    if not isinstance(ref, str):
        raise ValueError("Git ref must be a string")
    clean = ref.strip()
    if not clean or not _GIT_REF_RE.fullmatch(clean):
        raise ValueError(f"Invalid git ref '{ref}'")
    if clean in _GIT_PSEUDOREFS or clean.startswith(("-", ".", "/")) or clean.endswith((".", "/", ".lock")):
        raise ValueError(f"Unsafe git ref '{ref}'")
    if ".." in clean or "//" in clean:
        raise ValueError(f"Unsafe git ref '{ref}'")
    segments = clean.split("/")
    if any(seg in ("", ".", "..") or seg.startswith(".") or seg.endswith(".lock") for seg in segments):
        raise ValueError(f"Unsafe git ref '{ref}'")
    return clean


def build_github_archive_url(repo: str, *, channel: str, target_ref: str) -> str:
    """Build a strictly allowlisted GitHub ``.tar.gz`` archive URL."""
    clean_repo = validate_github_repo_slug(repo)
    clean_ref = validate_git_ref(target_ref)
    if channel == "main":
        if HEX_SHA_RE.fullmatch(clean_ref):
            return f"https://github.com/{clean_repo}/archive/{clean_ref}.tar.gz"
        return f"https://github.com/{clean_repo}/archive/refs/heads/{clean_ref}.tar.gz"
    return f"https://github.com/{clean_repo}/archive/refs/tags/{clean_ref}.tar.gz"


def _run_cmd(runner: CmdRunner, argv: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "check": False, "timeout": _CMD_TIMEOUT_SEC}
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    return runner(argv, **kwargs)


def _fetch_expected_sha256(repo: str, sha256sums_url: str, archive_url: str) -> str | None:
    raw_url = (sha256sums_url or "").strip()
    if not raw_url:
        return None
    valid_url = validate_sha256sums_url(raw_url, repo)
    if not valid_url:
        raise ValueError(f"Disallowed SHA256SUMS URL: {raw_url!r}")
    headers = {"User-Agent": f"herdr-flock/{__version__}"}
    status, _, body = safe_https_get(
        valid_url,
        allowed_hosts=GITHUB_ARCHIVE_HOSTS,
        headers=headers,
        timeout=_DOWNLOAD_TIMEOUT_SEC,
        max_bytes=_MAX_SHA256SUMS_BYTES,
    )
    if status != 200:
        raise RuntimeError(f"Failed to fetch SHA256SUMS.txt (HTTP {status})")
    archive_name = PurePosixPath(urlparse(archive_url).path).name
    text = body.decode("utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        digest, fname = parts[0].lower(), parts[-1].lstrip("*")
        if PurePosixPath(fname).name == archive_name:
            if not _SHA256_HEX_RE.fullmatch(digest):
                raise ValueError(f"Invalid SHA-256 digest in SHA256SUMS.txt for {archive_name}")
            return digest
    raise ValueError(f"SHA256SUMS.txt did not contain a valid SHA-256 entry for {archive_name}")


def _detect_extracted_root(extract_dir: Path) -> Path:
    entries = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(entries) == 1 and (entries[0] / "pyproject.toml").is_file():
        return entries[0]
    if (extract_dir / "pyproject.toml").is_file():
        return extract_dir
    raise ValueError(f"Extracted archive under {extract_dir} is missing pyproject.toml")


def _read_source_version(src_root: Path, fallback_ref: str) -> str:
    mod_json = src_root / "herdr" / "mods" / "team" / "mod.json"
    if mod_json.is_file():
        try:
            parsed = json.loads(mod_json.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and str(parsed.get("version") or "").strip():
                return str(parsed["version"]).strip()
        except (OSError, ValueError, UnicodeDecodeError):
            pass
    pyproject = src_root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            ver = str((data.get("project") or {}).get("version") or "").strip()
            if ver:
                return ver
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            pass
    return fallback_ref.lstrip("v")


def _prune_prev_dirs(parent: Path, base_name: str, keep: int = _MAX_PREV_TREES) -> None:
    prefix = f"{base_name}.prev"
    prev_dirs = sorted(
        (p for p in parent.iterdir() if p.is_dir() and p.name.startswith(prefix)),
        key=lambda p: p.name,
        reverse=True,
    )
    for stale in prev_dirs[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


def download_and_extract_source(
    *,
    repo: str,
    channel: str,
    target_ref: str,
    git_sha: str,
    sha256sums_url: str,
    parent_dir: Path,
    staged_name: str,
) -> tuple[Path, dict[str, str]]:
    """Download, verify, safely extract, stamp metadata, and move source tree into ``parent_dir / staged_name``."""
    archive_url = build_github_archive_url(repo, channel=channel, target_ref=target_ref)
    headers = {"User-Agent": f"herdr-flock/{__version__}"}
    status, _, raw_bytes = safe_https_get(
        archive_url,
        allowed_hosts=GITHUB_ARCHIVE_HOSTS,
        headers=headers,
        timeout=_DOWNLOAD_TIMEOUT_SEC,
        max_bytes=_MAX_ARCHIVE_BYTES,
    )
    if status != 200 or not raw_bytes:
        raise RuntimeError(f"Failed to download archive {archive_url} (HTTP {status})")

    expected_sha256 = _fetch_expected_sha256(repo, sha256sums_url, archive_url)
    parent_dir.mkdir(parents=True, exist_ok=True)
    staged_dest = parent_dir / staged_name

    with tempfile.TemporaryDirectory(prefix="herdr-upgrade-", dir=str(parent_dir)) as tmp_dir:
        tmp_path = Path(tmp_dir)
        archive_path = write_temp_bytes(tmp_path, raw_bytes, prefix="archive-", suffix=".tar.gz", fsync=False)
        extract_dir = tmp_path / "extracted"
        safe_extract_tarball(archive_path, extract_dir, expected_sha256=expected_sha256)
        src_tree = _detect_extracted_root(extract_dir)
        version = _read_source_version(src_tree, target_ref)
        meta = {
            "version": version,
            "git_sha": git_sha,
            "channel": channel,
            "tag": target_ref if channel == "releases" else "",
            "source": "tarball",
        }
        write_install_meta(src_tree, **meta)
        shutil.move(str(src_tree), str(staged_dest))

    return staged_dest, meta


def _stage_tarball_source(
    *,
    repo: str,
    channel: str,
    target_ref: str,
    git_sha: str,
    sha256sums_url: str,
    home_dir: Path,
    swap_live: bool = True,
) -> tuple[Path, Path | None, dict[str, str]]:
    share_dir = home_dir / ".local" / "share"
    live_src = share_dir / "herdr-team-src"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    staged_new, meta = download_and_extract_source(
        repo=repo,
        channel=channel,
        target_ref=target_ref,
        git_sha=git_sha,
        sha256sums_url=sha256sums_url,
        parent_dir=share_dir,
        staged_name=f"herdr-team-src.new-{stamp}",
    )
    if not swap_live:
        return live_src, staged_new, meta

    prev_dir = share_dir / f"herdr-team-src.prev-{stamp}"
    moved_live = False
    try:
        if live_src.exists():
            os.rename(live_src, prev_dir)
            moved_live = True
        os.rename(staged_new, live_src)
    except OSError:
        if moved_live and prev_dir.exists() and not live_src.exists():
            os.rename(prev_dir, live_src)
        shutil.rmtree(staged_new, ignore_errors=True)
        raise

    _prune_prev_dirs(share_dir, "herdr-team-src")
    return live_src, None, meta


def _manage_drain_service(action: str, *, home_dir: Path, runner: CmdRunner) -> dict[str, Any] | None:
    if sys.platform.startswith("linux"):
        unit_file = home_dir / ".config" / "systemd" / "user" / _DRAIN_UNIT
        if not unit_file.is_file():
            return None
        proc = _run_cmd(runner, ["systemctl", "--user", action, "--", _DRAIN_UNIT])
        return {"name": f"drain_{action}", "ok": proc.returncode == 0, "detail": (proc.stderr or proc.stdout).strip()}
    if sys.platform == "darwin":
        plist = home_dir / "Library" / "LaunchAgents" / _MACOS_DRAIN_PLIST
        if not plist.is_file():
            return None
        sub = "unload" if action == "stop" else "load"
        proc = _run_cmd(runner, ["launchctl", sub, str(plist)])
        return {"name": f"drain_{action}", "ok": proc.returncode == 0, "detail": (proc.stderr or proc.stdout).strip()}
    return None


def _lock_fd_op(fd: int, *, unlock: bool = False) -> None:
    if os.name == "nt":
        import msvcrt

        if not unlock and os.fstat(fd).st_size == 0:
            os.write(fd, b" ")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK if unlock else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN if unlock else (fcntl.LOCK_EX | fcntl.LOCK_NB))


def _handoff_windows_upgrade(
    *,
    src_dir: Path,
    staged_dir: Path | None,
    editable: bool,
    herdr_home: Path,
    home_dir: Path,
    status_path: Path,
    target_ref: str,
    channel: str,
    meta: Mapping[str, str],
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    state_dir = status_path.parent
    lock_path = state_dir / "upgrade.lock"
    lock_fd: int | None = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        _lock_fd_op(lock_fd)
    except OSError:
        if lock_fd is not None:
            os.close(lock_fd)
        return {
            "ok": False,
            "error": "upgrade_in_progress",
            "detail": "Another client upgrade is already in progress",
            "handed_off": False,
            "status_file": str(status_path),
            "steps": steps,
        }
    try:
        backup_root = home_dir / ".local" / "state" / "herdr-team" / "mod-backups"
        started_at = utc_iso()
        runs_root = state_dir / "upgrade-runs"
        runs_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
        run_dir = next(p for n in range(1000) if not (p := runs_root / f"{stamp}-{os.getpid()}-{n}").exists())
        run_dir.mkdir(parents=True, exist_ok=False)
        script_path = run_dir / "upgrade-helper.ps1"
        handoff_cfg_path = run_dir / "upgrade-handoff.json"
        uv_base = os.environ.get("UV_TOOL_DIR") or (
            str(Path(os.environ["APPDATA"]) / "uv" / "tools") if os.environ.get("APPDATA") else ""
        )
        handoff_cfg = {
            "parent_pid": os.getpid(),
            "src_dir": str(src_dir),
            "staged_dir": str(staged_dir) if staged_dir is not None else "",
            "herdr_home": str(herdr_home),
            "backup_root": str(backup_root),
            "status_file": str(status_path),
            "lock_file": str(lock_path),
            "uv_tool_dir": str(Path(uv_base) / "herdr-team") if uv_base else "",
            "local_bin_dir": str(home_dir / ".local" / "bin"),
            "editable": editable,
            "target_ref": target_ref,
            "channel": channel,
            "started_at": started_at,
            "pre_steps": list(steps),
            "uv_bin": shutil.which("uv") or "uv",
            "python_exe": sys.executable,
            "meta": dict(meta),
        }
        atomic_write_text(handoff_cfg_path, json.dumps(handoff_cfg, indent=2) + "\n", mode=0o600)
        atomic_write_text(script_path, _WINDOWS_HANDOFF_PS1)
        initial_status = {
            "status": "running",
            "ok": True,
            "target": target_ref,
            "channel": channel,
            "steps": list(steps),
            "error": "",
            "started_at": started_at,
        }
        atomic_write_text(status_path, json.dumps(initial_status, indent=2) + "\n")
        ps_exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
        argv = [
            ps_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-ConfigPath",
            str(handoff_cfg_path),
        ]
        win_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        spawn_flag: dict[str, Any] = {"creationflags": win_flags} if win_flags else {"start_new_session": True}
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **spawn_flag,
        )
        steps.append({"name": "windows_handoff", "ok": True, "pid": proc.pid, "script": str(script_path)})
        return {
            "ok": True,
            "status": "handed_off",
            "handed_off": True,
            "status_file": str(status_path),
            "helper_script": str(script_path),
            "handoff_config": str(handoff_cfg_path),
            "helper_pid": proc.pid,
            "target": target_ref,
            "steps": steps,
        }
    finally:
        try:
            _lock_fd_op(lock_fd, unlock=True)
        except OSError:
            pass
        os.close(lock_fd)


def _upgrade_editable_git_source(
    *,
    repo_root: Path,
    cli_info: Mapping[str, Any],
    channel: str,
    target_ref: str,
    explicit_ref: bool,
    force_reinstall_cli: bool,
    runner: CmdRunner,
    steps: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool, dict[str, str]]:
    st_proc = (
        None
        if cli_info.get("dirty")
        else _run_cmd(runner, ["git", "-C", str(repo_root), "status", "--porcelain", "--untracked-files=no"])
    )
    if cli_info.get("dirty") or (st_proc is not None and (st_proc.returncode != 0 or (st_proc.stdout or "").strip())):
        return {"ok": False, "error": "dirty_checkout", "detail": f"Uncommitted changes in {repo_root}"}, False, {}

    _ = explicit_ref
    branch = str(cli_info.get("branch") or "").strip()
    if not branch:
        br_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"])
        branch = (br_proc.stdout or "").strip() if br_proc.returncode == 0 else ""
    if branch != "main":
        detail = f"Checkout at {repo_root} is on branch '{branch or 'detached'}', expected 'main'"
        return {"ok": False, "error": "non_main_branch", "detail": detail}, False, {}

    prev_sha = str(cli_info.get("git_sha") or "").strip()
    if not prev_sha:
        head_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "rev-parse", "HEAD"])
        prev_sha = (head_proc.stdout or "").strip()

    fetch_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "fetch", "--tags", "origin"])
    steps.append({"name": "git_fetch", "ok": fetch_proc.returncode == 0})
    if fetch_proc.returncode != 0:
        return (
            {"ok": False, "error": "git_fetch_failed", "detail": (fetch_proc.stderr or fetch_proc.stdout).strip()},
            False,
            {},
        )

    merge_ref = target_ref
    if HEX_SHA_RE.fullmatch(target_ref):
        cat_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "cat-file", "-e", f"{target_ref}^{{commit}}"])
        if cat_proc.returncode != 0:
            sha_fetch = _run_cmd(runner, ["git", "-C", str(repo_root), "fetch", "origin", target_ref])
            steps.append({"name": "git_fetch_sha", "ok": sha_fetch.returncode == 0, "ref": target_ref})
            if sha_fetch.returncode != 0:
                return (
                    {
                        "ok": False,
                        "error": "git_fetch_failed",
                        "detail": (sha_fetch.stderr or sha_fetch.stdout).strip(),
                    },
                    False,
                    {},
                )

    anc_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", "HEAD", merge_ref])
    if anc_proc.returncode != 0:
        return (
            {
                "ok": False,
                "error": "git_ff_failed",
                "detail": f"Local checkout is ahead of or diverged from {merge_ref}",
            },
            False,
            {},
        )

    merge_proc = _run_cmd(runner, ["git", "-C", str(repo_root), "merge", "--ff-only", merge_ref])
    steps.append({"name": "git_merge", "ok": merge_proc.returncode == 0, "ref": merge_ref})
    if merge_proc.returncode != 0:
        return (
            {"ok": False, "error": "git_ff_failed", "detail": (merge_proc.stderr or merge_proc.stdout).strip()},
            False,
            {},
        )

    new_head = _run_cmd(runner, ["git", "-C", str(repo_root), "rev-parse", "HEAD"])
    new_sha = (new_head.stdout or "").strip() or prev_sha
    diff_range = f"{prev_sha}..{new_sha}" if prev_sha and new_sha else "HEAD@{1}..HEAD"
    diff_proc = _run_cmd(
        runner,
        ["git", "-C", str(repo_root), "diff", "--name-only", diff_range, "--", "pyproject.toml", "uv.lock"],
    )
    if diff_proc.returncode != 0:
        needs_uv = True
    else:
        changed_files = {line.strip() for line in (diff_proc.stdout or "").splitlines() if line.strip()}
        needs_uv = force_reinstall_cli or bool(changed_files & _CLI_REINSTALL_FILES)
    meta = {
        "version": _read_source_version(repo_root, target_ref),
        "git_sha": new_sha,
        "channel": channel,
        "tag": target_ref if channel == "releases" else "",
        "source": "git",
    }
    return None, needs_uv, meta


def _apply_local_client_install(
    *,
    src_dir: Path,
    editable: bool,
    needs_uv: bool,
    mode: str,
    channel: str,
    target_ref: str,
    meta: Mapping[str, str],
    home_dir: Path,
    herdr_home: Path,
    runner: CmdRunner,
    raw_cmd_runner: CmdRunner | None,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    drain_stop = _manage_drain_service("stop", home_dir=home_dir, runner=runner)
    if drain_stop is not None:
        steps.append(drain_stop)
    try:
        if needs_uv:
            uv_argv = ["uv", "tool", "install", "--force", *(["--editable"] if editable else []), str(src_dir)]
            uv_proc = _run_cmd(runner, uv_argv)
            steps.append({"name": "install_cli", "ok": uv_proc.returncode == 0})
            if uv_proc.returncode != 0:
                return {
                    "ok": False,
                    "error": "uv_install_failed",
                    "detail": (uv_proc.stderr or uv_proc.stdout).strip(),
                    "mode": mode,
                    "target": target_ref,
                    "handed_off": False,
                    "steps": steps,
                }

        backup_root = home_dir / ".local" / "state" / "herdr-team" / "mod-backups"
        mod_res = install_mods_from_source(
            src_dir,
            herdr_home=herdr_home,
            backup_root=backup_root,
            install_meta=meta,
            run_check=True,
            cmd_runner=raw_cmd_runner,
        )
        steps.append({"name": "install_mods", "ok": True, "installed_mods": mod_res["installed_mods"]})
    finally:
        if drain_stop is not None:
            drain_restart = _manage_drain_service("restart", home_dir=home_dir, runner=runner)
            if drain_restart is not None:
                steps.append(drain_restart)

    return {
        "ok": True,
        "mode": mode,
        "channel": channel,
        "target": target_ref,
        "version": meta["version"],
        "git_sha": meta["git_sha"],
        "handed_off": False,
        "status_file": "",
        "mods": mod_res,
        "steps": steps,
    }


def upgrade_client(
    *,
    channel: str,
    target_ref: str,
    repo: str,
    cfg: TeamConfig | None = None,
    herdr_home: Path | str | None = None,
    force_reinstall_cli: bool = False,
    dry_run: bool = False,
    explicit_ref: bool = False,
    git_sha: str = "",
    sha256sums_url: str = "",
    status_file: Path | str | None = None,
    cli_info: Mapping[str, Any] | None = None,
    cmd_runner: CmdRunner | None = None,
) -> dict[str, Any]:
    """Upgrade the local Desktop client (CLI, bundled mods/layouts, and drain service)."""
    _ = cfg
    clean_repo = validate_github_repo_slug(repo)
    clean_ref = validate_git_ref(target_ref)
    eff_channel = "main" if str(channel or "").strip().lower() == "main" else "releases"
    runner: CmdRunner = cmd_runner or subprocess.run
    home_dir = effective_user_home()
    resolved_herdr_home = resolve_herdr_home(herdr_home)
    resolved_status = (
        Path(status_file).expanduser() if status_file is not None else default_upgrade_status_path(home_dir)
    )
    info = dict(cli_info) if cli_info is not None else _install_meta.detect_local_cli_install(cmd_runner=cmd_runner)
    mode = str(info.get("mode") or "uv_tool")
    steps: list[dict[str, Any]] = []

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": mode,
            "channel": eff_channel,
            "target": clean_ref,
            "handed_off": False,
            "status_file": "",
            "steps": [{"name": "dry_run", "ok": True, "mode": mode, "target": clean_ref}],
        }

    staged_dir: Path | None = None
    if mode == "editable_git" and str(info.get("repo_root") or "").strip():
        src_dir = Path(str(info["repo_root"])).expanduser()
        err, needs_uv, meta = _upgrade_editable_git_source(
            repo_root=src_dir,
            cli_info=info,
            channel=eff_channel,
            target_ref=clean_ref,
            explicit_ref=explicit_ref,
            force_reinstall_cli=force_reinstall_cli,
            runner=runner,
            steps=steps,
        )
        if err is not None:
            return {**err, "mode": mode, "target": clean_ref, "handed_off": False, "steps": steps}
        editable = True
    else:
        src_dir, staged_dir, meta = _stage_tarball_source(
            repo=clean_repo,
            channel=eff_channel,
            target_ref=clean_ref,
            git_sha=git_sha,
            sha256sums_url=sha256sums_url,
            home_dir=home_dir,
            swap_live=sys.platform != "win32",
        )
        steps.append({"name": "stage_tarball", "ok": True, "src_dir": str(staged_dir or src_dir)})
        needs_uv = True
        editable = False

    if sys.platform == "win32" and needs_uv:
        return _handoff_windows_upgrade(
            src_dir=src_dir,
            staged_dir=staged_dir,
            editable=editable,
            herdr_home=resolved_herdr_home,
            home_dir=home_dir,
            status_path=resolved_status,
            target_ref=clean_ref,
            channel=eff_channel,
            meta=meta,
            steps=steps,
        )

    return _apply_local_client_install(
        src_dir=src_dir,
        editable=editable,
        needs_uv=needs_uv,
        mode=mode,
        channel=eff_channel,
        target_ref=clean_ref,
        meta=meta,
        home_dir=home_dir,
        herdr_home=resolved_herdr_home,
        runner=runner,
        raw_cmd_runner=cmd_runner,
        steps=steps,
    )


__all__ = [
    "HEX_SHA_RE",
    "build_github_archive_url",
    "default_upgrade_status_path",
    "download_and_extract_source",
    "effective_user_home",
    "read_upgrade_status",
    "upgrade_client",
    "validate_git_ref",
]
