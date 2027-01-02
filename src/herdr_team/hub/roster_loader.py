"""Filesystem roster caches and loaders for agents, teams, and runbooks."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TypeVar

import yaml

from herdr_team.agents import AgentProfile, agent_to_dict, parse_agent_markdown
from herdr_team.herdr import compute_effective_permissions_for_profile
from herdr_team.runbooks import (
    builtin_runbooks_dir,
    parse_runbook_yaml,
    runbook_to_dict,
)
from herdr_team.teams import (
    parse_team_yaml,
    team_to_dict,
)

logger = logging.getLogger("herdr_team.hub_server")

_Entry = TypeVar("_Entry")
_FileCache = dict[Path, tuple[tuple[int, ...], _Entry | None]]
_AgentEntry = tuple[AgentProfile, str, Path]

_BUILTIN_RUNBOOKS_CACHE: dict[str, dict[str, Any]] | None = None


def _read_roster_files(
    paths: Iterable[Path],
    load: Callable[[Path], _Entry],
    cache: _FileCache[_Entry] | None,
) -> list[_Entry]:
    paths = sorted(paths)
    if cache is None:
        cache = {}
    for removed in cache.keys() - set(paths):
        del cache[removed]
    entries = []
    for path in paths:
        try:
            stat = path.stat()
            signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            cached = cache.get(path)
            if cached is None or cached[0] != signature:
                try:
                    entry = load(path)
                except (ValueError, yaml.YAMLError) as exc:
                    logger.warning("Skipping invalid roster file %s: %s", path, exc)
                    entry = None
                cache[path] = (signature, entry)
            else:
                entry = cached[1]
        except OSError as exc:
            logger.warning("Skipping unreadable roster file %s: %s", path, exc)
            continue
        if entry is not None:
            entries.append(entry)
    return entries


def _load_readonly_file_teams(
    teams_dir: str | Path | None,
    cache: _FileCache[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    def load(path: Path) -> dict[str, Any]:
        preset = parse_team_yaml(path.read_text(encoding="utf-8"), source_path=path)
        return {**team_to_dict(preset), "source": "file"}

    paths = (
        [] if teams_dir is None else [p for ext in ("*.yaml", "*.yml") for p in Path(teams_dir).expanduser().glob(ext)]
    )
    teams = {}
    for item in _read_roster_files(paths, load, cache):
        teams.setdefault(item["slug"], item)
    return teams


def _cached_builtin_runbooks() -> dict[str, dict[str, Any]]:
    global _BUILTIN_RUNBOOKS_CACHE
    if _BUILTIN_RUNBOOKS_CACHE is None:
        bdir = builtin_runbooks_dir()
        items: dict[str, dict[str, Any]] = {}
        if bdir.is_dir():
            for path in sorted(list(bdir.glob("*.yaml")) + list(bdir.glob("*.yml"))):
                try:
                    rb = parse_runbook_yaml(path.read_text(encoding="utf-8"), source_path=path)
                    if rb.slug != path.stem:
                        continue
                    data = runbook_to_dict(rb)
                    data["source"] = "builtin"
                    items.setdefault(rb.slug, data)
                except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
                    logger.warning("Skipping invalid builtin runbook %s: %s", path, exc)
        _BUILTIN_RUNBOOKS_CACHE = items
    return {k: dict(v) for k, v in _BUILTIN_RUNBOOKS_CACHE.items()}


def _load_readonly_file_runbooks(
    runbooks_dir: str | Path | None,
    cache: _FileCache[dict[str, Any]] | None = None,
    *,
    include_builtin: bool = True,
) -> dict[str, dict[str, Any]]:
    def load(path: Path) -> dict[str, Any]:
        rb = parse_runbook_yaml(path.read_text(encoding="utf-8"), source_path=path)
        if rb.slug != path.stem:
            raise ValueError(f"slug '{rb.slug}' differs from filename stem")
        data = runbook_to_dict(rb)
        data["source"] = "file"
        return data

    runbooks: dict[str, dict[str, Any]] = {}
    if runbooks_dir is not None:
        paths = [p for ext in ("*.yaml", "*.yml") for p in Path(runbooks_dir).expanduser().glob(ext)]
        for item in _read_roster_files(paths, load, cache):
            runbooks.setdefault(item["slug"], item)
    if include_builtin:
        for slug, item in _cached_builtin_runbooks().items():
            runbooks.setdefault(slug, item)
    return runbooks


def _list_agent_entries(
    agents_dir: str | Path | None,
    cache: _FileCache[_AgentEntry] | None = None,
) -> list[_AgentEntry]:
    def load(path: Path) -> _AgentEntry:
        raw = path.read_text(encoding="utf-8")
        profile = parse_agent_markdown(raw, source_path=path)
        if profile.slug != path.stem:
            raise ValueError(f"slug '{profile.slug}' differs from filename stem")
        return profile, raw, path

    paths = Path(agents_dir).expanduser().glob("*.md") if agents_dir is not None else ()
    entries = _read_roster_files(paths, load, cache)
    return sorted(entries, key=lambda entry: entry[0].slug)


def _agent_payload(profile: AgentProfile, raw_text: str, path: Path | None) -> dict[str, Any]:
    payload = agent_to_dict(profile)
    payload["markdown"] = raw_text
    payload["content_hash"] = hashlib.sha256(str(raw_text).encode("utf-8")).hexdigest()[:16]
    payload["source_path"] = str(path) if path is not None else None
    payload["effective_permissions"] = compute_effective_permissions_for_profile(profile)
    return payload


__all__ = [
    "_AgentEntry",
    "_FileCache",
    "_agent_payload",
    "_cached_builtin_runbooks",
    "_list_agent_entries",
    "_load_readonly_file_runbooks",
    "_load_readonly_file_teams",
    "_read_roster_files",
]
