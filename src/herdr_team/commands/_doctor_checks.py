"""Desktop mod and harness trust file checks for `team doctor`."""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from herdr_team import __version__
from herdr_team._install_meta import read_install_meta
from herdr_team.core import HUB_API_VERSION


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _add_problem(
    problems: list[dict[str, Any]],
    *,
    check: str,
    target: str,
    message: str,
    action: str,
) -> None:
    clean_msg = _one_line(message).rstrip(".;")
    clean_act = _one_line(action).rstrip(".")
    line = f"[{check}] {clean_msg}; {clean_act}."
    problems.append(
        {
            "check": check,
            "target": target,
            "message": clean_msg,
            "action": clean_act,
            "line": line,
        }
    )


def _expand_path(raw_path: str | Path, home_dir: Path) -> Path:
    raw = str(raw_path).strip()
    if raw == "~":
        return home_dir
    if raw.startswith("~/"):
        return home_dir / raw[2:]
    if os.name == "nt" and raw.startswith("~\\"):
        return home_dir / raw[2:]
    return Path(raw).expanduser()


def _resolve_mod_dir(mod_dir: str | Path | None, home_dir: Path) -> Path:
    if mod_dir is not None:
        return _expand_path(mod_dir, home_dir)
    env_home = (os.environ.get("HERDR_APP_HOME") or "").strip()
    if env_home:
        return _expand_path(env_home, home_dir) / "mods" / "team"
    return home_dir / ".config" / "herdr-app" / "mods" / "team"


def _check_mod(
    *,
    mod_dir: str | Path | None,
    home_dir: Path,
    hub_api_version: Any,
    problems: list[dict[str, Any]],
) -> dict[str, Any]:
    resolved_dir = _resolve_mod_dir(mod_dir, home_dir)
    manifest_path = resolved_dir / "mod.json"
    main_path = resolved_dir / "main.js"
    info: dict[str, Any] = {
        "dir": str(resolved_dir),
        "manifest": str(manifest_path),
        "ok": False,
        "version": "",
        "git_sha": read_install_meta(resolved_dir).get("git_sha", "").strip(),
        "hub_api_version": None,
    }
    if not manifest_path.is_file():
        info["error"] = "missing_manifest"
        _add_problem(
            problems,
            check="mod",
            target=str(manifest_path),
            message=f"Herdr team mod is not installed at {manifest_path}",
            action="run ./scripts/install_mod.sh",
        )
        return info

    if not main_path.is_file():
        info["error"] = "missing_main_js"
        _add_problem(
            problems,
            check="mod",
            target=str(main_path),
            message=f"Herdr team mod entrypoint is missing at {main_path}",
            action="run ./scripts/install_mod.sh",
        )
        return info

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        info["error"] = f"invalid_manifest: {exc}"
        _add_problem(
            problems,
            check="mod",
            target=str(manifest_path),
            message=f"Herdr team mod manifest {manifest_path} is invalid JSON ({exc})",
            action="reinstall the mod with ./scripts/install_mod.sh",
        )
        return info

    if not isinstance(manifest, dict):
        info["error"] = "invalid_manifest_type"
        _add_problem(
            problems,
            check="mod",
            target=str(manifest_path),
            message=f"Herdr team mod manifest {manifest_path} is not a JSON object",
            action="reinstall the mod with ./scripts/install_mod.sh",
        )
        return info

    mod_ver = str(manifest.get("version") or "").strip()
    mod_api_ver = manifest.get("hub_api_version")
    info["version"] = mod_ver
    info["hub_api_version"] = mod_api_ver
    ok = True

    if not mod_ver:
        ok = False
        _add_problem(
            problems,
            check="mod_version",
            target=str(manifest_path),
            message=f"installed mod at {manifest_path} has no version field (CLI is {__version__})",
            action="run ./scripts/install_mod.sh to update the mod",
        )
    elif mod_ver != __version__:
        ok = False
        _add_problem(
            problems,
            check="mod_version",
            target=str(manifest_path),
            message=f"version skew: installed mod is {mod_ver}, CLI is {__version__}",
            action="run ./scripts/install_mod.sh to update the mod",
        )

    if mod_api_ver is not None:
        if isinstance(mod_api_ver, bool) or mod_api_ver != HUB_API_VERSION:
            ok = False
            _add_problem(
                problems,
                check="mod_api_version",
                target=str(manifest_path),
                message=f"installed mod hub_api_version is {mod_api_ver!r}, CLI expects {HUB_API_VERSION}",
                action="run ./scripts/install_mod.sh to update the mod",
            )
        elif hub_api_version is not None and not isinstance(hub_api_version, bool) and mod_api_ver != hub_api_version:
            ok = False
            _add_problem(
                problems,
                check="mod_api_version",
                target=str(manifest_path),
                message=f"mod hub_api_version ({mod_api_ver}) differs from hub ({hub_api_version})",
                action="upgrade team-hub or reinstall the mod with ./scripts/install_mod.sh",
            )

    info["ok"] = ok
    return info


def _read_json_dict(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise TypeError(f"expected JSON object, got {type(loaded).__name__}")
    return loaded


def _validate_claude_trust(path: Path) -> None:
    data = _read_json_dict(path)
    if "projects" in data:
        projects = data["projects"]
        if not isinstance(projects, dict):
            raise TypeError(f"'projects' must be a JSON object, got {type(projects).__name__}")
        for key, entry in projects.items():
            if not isinstance(entry, dict):
                raise TypeError(f"'projects[{key!r}]' must be a JSON object")


def _validate_codex_trust(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    data = tomllib.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise TypeError("expected TOML table at root")
    if "projects" in data and not isinstance(data["projects"], dict):
        raise TypeError(f"'projects' must be a TOML table, got {type(data['projects']).__name__}")


def _validate_agy_settings_trust(path: Path) -> None:
    data = _read_json_dict(path)
    if "trustedWorkspaces" in data and not isinstance(data["trustedWorkspaces"], list):
        raise TypeError(f"'trustedWorkspaces' must be a JSON array, got {type(data['trustedWorkspaces']).__name__}")


def _validate_dict_json_trust(path: Path) -> None:
    _read_json_dict(path)


def _nearest_existing_dir(path: Path) -> Path | None:
    cur = path.parent
    while True:
        if cur.exists():
            return cur if cur.is_dir() else None
        if cur.parent == cur:
            return None
        cur = cur.parent


def _check_trust_files(
    *,
    home_dir: Path,
    problems: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    specs: tuple[tuple[str, Path, Callable[[Path], None]], ...] = (
        ("claude", home_dir / ".claude.json", _validate_claude_trust),
        ("codex", home_dir / ".codex" / "config.toml", _validate_codex_trust),
        (
            "agy",
            home_dir / ".gemini" / "antigravity-cli" / "settings.json",
            _validate_agy_settings_trust,
        ),
        ("agy", home_dir / ".gemini" / "trustedFolders.json", _validate_dict_json_trust),
        ("pi", home_dir / ".pi" / "agent" / "trust.json", _validate_dict_json_trust),
    )
    entries: list[dict[str, Any]] = []
    for harness, path, validator in specs:
        entry: dict[str, Any] = {
            "harness": harness,
            "path": str(path),
            "exists": False,
            "ok": True,
        }
        if not os.path.lexists(path):
            ancestor = _nearest_existing_dir(path)
            if ancestor is not None and not os.access(ancestor, os.W_OK):
                entry["ok"] = False
                entry["error"] = "parent_not_writable"
                _add_problem(
                    problems,
                    check="trust",
                    target=str(path),
                    message=f"cannot create {harness} trust file {path}: directory {ancestor} is not writable",
                    action=f"fix write permissions on {ancestor}",
                )
            entries.append(entry)
            continue

        entry["exists"] = True
        if not path.is_file():
            entry["ok"] = False
            entry["error"] = "not_regular_file"
            _add_problem(
                problems,
                check="trust",
                target=str(path),
                message=f"{harness} trust path {path} is not a regular file",
                action=f"remove or replace {path} so team spawn can manage {harness} trust",
            )
            entries.append(entry)
            continue

        if not os.access(path, os.R_OK):
            entry["ok"] = False
            entry["error"] = "not_readable"
            _add_problem(
                problems,
                check="trust",
                target=str(path),
                message=f"{harness} trust file {path} is not readable",
                action=f"run chmod u+rw {path}",
            )
            entries.append(entry)
            continue

        if not os.access(path, os.W_OK):
            entry["ok"] = False
            entry["error"] = "not_writable"
            _add_problem(
                problems,
                check="trust",
                target=str(path),
                message=f"{harness} trust file {path} is not writable",
                action=f"run chmod u+w {path}",
            )
            entries.append(entry)
            continue

        try:
            validator(path)
        except (TypeError, ValueError, tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            _add_problem(
                problems,
                check="trust",
                target=str(path),
                message=f"{harness} trust file {path} is invalid ({exc})",
                action=f"fix or move aside {path} so team spawn can re-seed {harness} trust",
            )
        entries.append(entry)
    return entries
