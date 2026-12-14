"""Install-identity detection, install-meta.json persistence, and semver helpers."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import herdr_team
from herdr_team.core.atomic_io import atomic_write_text
from herdr_team.core.time import utc_iso

INSTALL_META_FILENAME = "install-meta.json"
_SEMVER_RE: re.Pattern[str] = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]


def _is_windows_abs_path(raw: str) -> bool:
    if len(raw) >= 3 and raw[0].isascii() and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("\\", "/"):
        return True
    return raw.startswith("\\\\")


def resolve_user_home() -> Path:
    """Return the user home directory, honoring native Windows HOME overrides without MSYS2 POSIX paths."""
    if sys.platform == "win32":
        env_home = os.environ.get("HOME", "").strip()
        if env_home and _is_windows_abs_path(env_home):
            return Path(env_home)
    return Path.home()


def parse_semver(raw: str) -> tuple[int, int, int] | None:
    """Parse a strict stable semver string (``0.2.0`` or ``v0.2.0``) into ``(major, minor, patch)``."""
    if not isinstance(raw, str):
        return None
    match = _SEMVER_RE.fullmatch(raw.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def compare_versions(current: str, latest: str) -> int:
    """Compare two version strings, returning ``-1``, ``0``, or ``1``."""
    cur_sv = parse_semver(current)
    lat_sv = parse_semver(latest)
    if cur_sv is not None and lat_sv is not None:
        return (cur_sv > lat_sv) - (cur_sv < lat_sv)
    if cur_sv is None and lat_sv is not None:
        return -1
    if cur_sv is not None and lat_sv is None:
        return 1
    norm_cur = str(current or "").strip().lstrip("v")
    norm_lat = str(latest or "").strip().lstrip("v")
    return (norm_cur > norm_lat) - (norm_cur < norm_lat)


def resolve_herdr_home(herdr_home: Path | str | None = None) -> Path:
    """Resolve the active Herdr Desktop config directory."""
    if herdr_home is not None:
        return Path(herdr_home).expanduser()
    env_home = os.environ.get("HERDR_APP_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return resolve_user_home() / ".config" / "herdr-app"


def read_install_meta(target_dir: Path | str) -> dict[str, str]:
    """Read ``install-meta.json`` inside ``target_dir`` if present and valid."""
    meta_path = Path(target_dir) / INSTALL_META_FILENAME
    if not meta_path.is_file():
        return {}
    try:
        parsed = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items() if isinstance(k, str) and v is not None}


def write_install_meta(
    target_dir: Path | str,
    *,
    version: str,
    git_sha: str = "",
    channel: str = "releases",
    tag: str = "",
    source: str = "tarball",
) -> Path:
    """Atomically write ``install-meta.json`` into ``target_dir`` and return its path."""
    dest_dir = Path(target_dir)
    payload = {
        "version": str(version or "").strip(),
        "git_sha": str(git_sha or "").strip(),
        "channel": str(channel or "releases").strip(),
        "tag": str(tag or "").strip(),
        "source": str(source or "tarball").strip(),
        "installed_at": utc_iso(),
    }
    dest = dest_dir / INSTALL_META_FILENAME
    return atomic_write_text(dest, json.dumps(payload, indent=2) + "\n")


def detect_local_mod_install(herdr_home: Path | str | None = None) -> dict[str, Any]:
    """Inspect the installed Herdr Desktop ``team`` mod version and install metadata."""
    mod_dir = resolve_herdr_home(herdr_home) / "mods" / "team"
    mod_json = mod_dir / "mod.json"
    if not mod_json.is_file():
        return {
            "installed": False,
            "path": str(mod_dir),
            "version": "",
            "git_sha": "",
            "short_sha": "",
            "tag": "",
            "channel": "",
            "source": "",
            "installed_at": "",
        }

    manifest_version = ""
    try:
        manifest = json.loads(mod_json.read_text(encoding="utf-8"))
        if isinstance(manifest, dict):
            manifest_version = str(manifest.get("version") or "").strip()
    except (OSError, ValueError, UnicodeDecodeError):
        manifest_version = ""

    meta = read_install_meta(mod_dir)
    meta_version = meta.get("version", "").strip()
    if meta_version and manifest_version and meta_version != manifest_version:
        # Discard stale install-meta.json left behind when install_mod.sh updates mod.json out-of-band.
        is_older = compare_versions(meta_version, manifest_version) < 0
        mod_newer = False
        if not is_older:
            try:
                mod_newer = mod_json.stat().st_mtime_ns > (mod_dir / INSTALL_META_FILENAME).stat().st_mtime_ns
            except OSError:
                mod_newer = False
        if is_older or mod_newer:
            meta = {}
            meta_version = ""

    version = meta_version or manifest_version
    git_sha = meta.get("git_sha", "").strip()
    return {
        "installed": True,
        "path": str(mod_dir),
        "version": version,
        "git_sha": git_sha,
        "short_sha": git_sha[:7] if git_sha else "",
        "tag": meta.get("tag", "").strip(),
        "channel": meta.get("channel", "").strip(),
        "source": meta.get("source", "").strip(),
        "installed_at": meta.get("installed_at", "").strip(),
    }


def _find_source_root(pkg_dir: Path | None) -> Path | None:
    if pkg_dir is None:
        return None
    candidates = [pkg_dir.parent]
    if pkg_dir.parent.name == "src":
        candidates.insert(0, pkg_dir.parent.parent)
    for candidate in candidates:
        if (candidate / "pyproject.toml").is_file() or (candidate / ".git").exists():
            return candidate
    return None


def _venv_parent_dir(pkg_dir: Path | None) -> Path | None:
    if pkg_dir is None:
        return None
    for ancestor in pkg_dir.parents:
        if ancestor.name == ".venv":
            return ancestor.parent
    return None


def _probe_git_checkout(repo_root: Path, runner: CmdRunner) -> tuple[str, str, bool]:
    git_sha = ""
    branch = ""
    dirty = False
    try:
        sha_proc = runner(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if sha_proc.returncode == 0:
            git_sha = (sha_proc.stdout or "").strip()
        br_proc = runner(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if br_proc.returncode == 0:
            branch = (br_proc.stdout or "").strip()
        st_proc = runner(
            ["git", "-C", str(repo_root), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if st_proc.returncode == 0:
            dirty = bool((st_proc.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return git_sha, branch, dirty


def detect_local_cli_install(
    *,
    pkg_file: Path | str | None = None,
    cmd_runner: CmdRunner | None = None,
) -> dict[str, Any]:
    """Detect whether the running ``herdr_team`` package is an editable git, standalone, or uv tool install."""
    raw_pkg = pkg_file if pkg_file is not None else getattr(herdr_team, "__file__", None)
    pkg_dir = Path(raw_pkg).resolve().parent if raw_pkg is not None else None
    src_root = _find_source_root(pkg_dir)

    git_sha = ""
    branch = ""
    dirty = False
    meta: dict[str, str] = {}

    if src_root is not None and (src_root / ".git").exists():
        mode = "editable_git"
        repo_root = str(src_root)
        runner = cmd_runner or subprocess.run
        git_sha, branch, dirty = _probe_git_checkout(src_root, runner)
    elif src_root is not None and (src_root / "pyproject.toml").is_file():
        mode = "standalone_src"
        repo_root = str(src_root)
        meta = read_install_meta(src_root) or (read_install_meta(pkg_dir) if pkg_dir is not None else {})
        git_sha = meta.get("git_sha", "").strip()
    else:
        mode = "uv_tool"
        repo_root = ""
        probe_dirs: list[Path] = []
        if pkg_dir is not None:
            probe_dirs.append(pkg_dir)
            venv_parent = _venv_parent_dir(pkg_dir)
            if venv_parent is not None:
                probe_dirs.append(venv_parent)
        if pkg_file is None:
            probe_dirs.append(Path.cwd())
            probe_dirs.append(resolve_user_home() / ".local" / "share" / "herdr-team-src")
        for probe in probe_dirs:
            meta = read_install_meta(probe)
            if meta:
                break
        git_sha = meta.get("git_sha", "").strip()

    return {
        "mode": mode,
        "repo_root": repo_root,
        "version": herdr_team.__version__,
        "git_sha": git_sha,
        "short_sha": git_sha[:7] if git_sha else "",
        "dirty": dirty,
        "branch": branch,
        "tag": meta.get("tag", "").strip(),
        "channel": meta.get("channel", "").strip(),
    }


__all__ = [
    "INSTALL_META_FILENAME",
    "compare_versions",
    "detect_local_cli_install",
    "detect_local_mod_install",
    "parse_semver",
    "read_install_meta",
    "resolve_herdr_home",
    "resolve_user_home",
    "write_install_meta",
]
