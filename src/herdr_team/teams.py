"""Saved team preset YAML parser, store helpers, and Lead roster formatter."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from herdr_team.agents import (
    AGENT_NAME_RE,
    AgentProfile,
    FileParseError,
    format_groups_summary,
)
from herdr_team.core.atomic_io import atomic_write_text as _atomic_write_text

logger = logging.getLogger(__name__)

TEAM_SLUG_RE = re.compile(r"^[a-z0-9-]{1,32}$")
PROJECT_SLUG_RE = re.compile(r"^[a-z0-9-]{1,64}$")
TEAM_TITLE_MAX_LEN = 60
_TEAM_TITLE_RE = re.compile(r"^[ -~]{1,60}$")
VALID_LAUNCH_MODES = frozenset({"team", "lead", "fanout"})


def validate_team_title(title: str) -> str:
    """Validate a custom team/terminal title: 1-60 printable ASCII characters."""
    if not isinstance(title, str):
        raise ValueError("Invalid title (must be a string)")
    cleaned = title.strip()
    if not cleaned or len(cleaned) > TEAM_TITLE_MAX_LEN or not _TEAM_TITLE_RE.fullmatch(cleaned):
        raise ValueError("Invalid title: must be 1-60 printable ASCII characters")
    return cleaned


def validate_project_slug(project: str, *, allow_empty: bool = False) -> str:
    """Validate that a project slug matches ^[a-z0-9-]{1,64}$ (or is empty when allow_empty=True)."""
    if not isinstance(project, str):
        raise ValueError(f"Invalid project slug '{project}' (must be a string)")
    cleaned = project.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("Invalid project slug '' (must match ^[a-z0-9-]{1,64}$)")
    if not PROJECT_SLUG_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid project slug '{cleaned}' (must match ^[a-z0-9-]{{1,64}}$)")
    return cleaned


@dataclass
class TeamMember:
    """Team member definition; `machine` is portable launch policy, not terminal identity."""

    agent: str
    role: str = ""
    count: int = 1
    auto_spawn: bool = False
    machine: str | None = None
    prompt: str = ""


@dataclass
class TeamPreset:
    """Portable team preset; `default_machine` is launch-time input policy."""

    slug: str
    name: str
    description: str = ""
    when_to_use: str = ""
    project: str = ""
    repo: str = ""
    default_machine: str | None = None
    launch_mode: str = "lead"
    lead: str | None = None
    members: list[TeamMember] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source_path: str | None = None


def _opt_str(data: dict[str, Any], *keys: str, origin: str) -> str:
    for key in keys:
        if key in data:
            val = data[key]
            if val is None:
                return ""
            if not isinstance(val, str):
                raise ValueError(f"{origin}: field '{key}' must be a string")
            return val.strip()
    return ""


def _opt_nullable_str(data: dict[str, Any], *keys: str, origin: str) -> str | None:
    for key in keys:
        if key in data:
            val = data[key]
            if val is None or val == "":
                return None
            if not isinstance(val, str):
                raise ValueError(f"{origin}: field '{key}' must be a string or null")
            cleaned = val.strip()
            return cleaned or None
    return None


def _parse_member(raw: Any, idx: int, origin: str) -> TeamMember:
    if not isinstance(raw, dict):
        raise ValueError(f"{origin}: members[{idx}] must be a mapping")
    agent_raw = raw.get("agent")
    if not isinstance(agent_raw, str) or not agent_raw.strip():
        raise ValueError(f"{origin}: members[{idx}].agent must be a non-empty string")
    agent = agent_raw.strip()
    if not AGENT_NAME_RE.fullmatch(agent):
        raise ValueError(f"{origin}: members[{idx}].agent '{agent}' must match ^[a-z0-9-]{{1,32}}$")

    role = _opt_str(raw, "role", origin=f"{origin}:members[{idx}]")

    count_raw = raw.get("count", 1)
    if isinstance(count_raw, bool) or not isinstance(count_raw, int) or count_raw < 1:
        raise ValueError(f"{origin}: members[{idx}].count must be an integer >= 1")

    auto_raw = raw.get("auto_spawn", raw.get("autoSpawn", False))
    if not isinstance(auto_raw, bool):
        raise ValueError(f"{origin}: members[{idx}].auto_spawn must be a boolean")

    machine = _opt_nullable_str(raw, "machine", origin=f"{origin}:members[{idx}]")
    prompt = _opt_str(raw, "prompt", origin=f"{origin}:members[{idx}]")
    return TeamMember(
        agent=agent,
        role=role,
        count=count_raw,
        auto_spawn=auto_raw,
        machine=machine,
        prompt=prompt,
    )


def validate_team_preset(preset: TeamPreset, origin: str = "<team>") -> TeamPreset:
    """Validate an in-memory TeamPreset."""
    if not isinstance(preset.slug, str) or not TEAM_SLUG_RE.fullmatch(preset.slug):
        raise ValueError(f"{origin}: invalid team slug '{preset.slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    if not isinstance(preset.name, str) or not preset.name.strip():
        raise ValueError(f"{origin}: field 'name' must be a non-empty string")
    if preset.project:
        try:
            preset.project = validate_project_slug(preset.project, allow_empty=True)
        except ValueError as exc:
            raise ValueError(f"{origin}: {exc}") from exc
    if not isinstance(preset.repo, str):
        raise ValueError(f"{origin}: field 'repo' must be a string")
    if preset.launch_mode not in VALID_LAUNCH_MODES:
        raise ValueError(
            f"{origin}: invalid launch_mode '{preset.launch_mode}' (expected one of {sorted(VALID_LAUNCH_MODES)})"
        )
    if preset.lead is not None and not AGENT_NAME_RE.fullmatch(preset.lead):
        raise ValueError(f"{origin}: invalid lead '{preset.lead}' (must match ^[a-z0-9-]{{1,32}}$)")
    if not preset.members:
        raise ValueError(f"{origin}: 'members' must be a non-empty list")
    for idx, member in enumerate(preset.members):
        if not isinstance(member.agent, str) or not AGENT_NAME_RE.fullmatch(member.agent):
            raise ValueError(f"{origin}: members[{idx}].agent '{member.agent}' is invalid")
        if isinstance(member.count, bool) or not isinstance(member.count, int) or member.count < 1:
            raise ValueError(f"{origin}: members[{idx}].count must be >= 1")
    return preset


def team_from_dict(data: dict[str, Any], source_path: str | Path | None = None) -> TeamPreset:
    """Build and validate a TeamPreset from a dict."""
    origin = str(source_path) if source_path is not None else "<dict>"
    if not isinstance(data, dict):
        raise ValueError(f"{origin}: team preset must be a mapping")

    slug_raw = data.get("slug")
    if not isinstance(slug_raw, str) or not slug_raw.strip():
        raise ValueError(f"{origin}: field 'slug' must be a non-empty string")
    slug = slug_raw.strip()

    name_raw = data.get("name")
    if not isinstance(name_raw, str) or not name_raw.strip():
        raise ValueError(f"{origin}: field 'name' must be a non-empty string")
    name = name_raw.strip()

    description = _opt_str(data, "description", origin=origin)
    when_to_use = _opt_str(data, "when_to_use", "whenToUse", origin=origin)
    project = _opt_str(data, "project", origin=origin)
    repo = _opt_str(data, "repo", origin=origin)
    default_machine = _opt_nullable_str(data, "default_machine", "defaultMachine", origin=origin)
    launch_mode = _opt_str(data, "launch_mode", "launchMode", origin=origin) or "lead"
    lead = _opt_nullable_str(data, "lead", origin=origin)

    members_raw = data.get("members")
    if not isinstance(members_raw, list) or not members_raw:
        raise ValueError(f"{origin}: 'members' must be a non-empty list")
    members = [_parse_member(item, idx, origin) for idx, item in enumerate(members_raw)]

    tags_raw = data.get("tags", [])
    if tags_raw is None:
        tags: list[str] = []
    elif isinstance(tags_raw, list) and all(isinstance(t, str) for t in tags_raw):
        tags = [t.strip() for t in tags_raw if t.strip()]
    else:
        raise ValueError(f"{origin}: 'tags' must be a list of strings")

    preset = TeamPreset(
        slug=slug,
        name=name,
        description=description,
        when_to_use=when_to_use,
        project=project,
        repo=repo,
        default_machine=default_machine,
        launch_mode=launch_mode,
        lead=lead,
        members=members,
        tags=tags,
        source_path=str(source_path) if source_path is not None else None,
    )
    return validate_team_preset(preset, origin=origin)


def team_to_dict(preset: TeamPreset) -> dict[str, Any]:
    """Serialize a TeamPreset to a JSON/YAML-compatible dictionary."""
    return {
        "slug": preset.slug,
        "name": preset.name,
        "description": preset.description,
        "when_to_use": preset.when_to_use,
        "project": preset.project,
        "repo": preset.repo,
        "default_machine": preset.default_machine,
        "launch_mode": preset.launch_mode,
        "lead": preset.lead,
        "members": [
            {
                "agent": m.agent,
                "role": m.role,
                "count": m.count,
                "auto_spawn": m.auto_spawn,
                "machine": m.machine,
                "prompt": m.prompt,
            }
            for m in preset.members
        ],
        "tags": list(preset.tags),
        "source_path": preset.source_path,
    }


def parse_team_yaml(text: str, source_path: str | Path | None = None) -> TeamPreset:
    """Parse and validate a team preset YAML document."""
    origin = str(source_path) if source_path is not None else "<string>"
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FileParseError(f"{origin}: invalid YAML: {exc}", path=source_path) from exc
    if not isinstance(loaded, dict):
        raise FileParseError(f"{origin}: team YAML root must be a mapping", path=source_path)
    try:
        return team_from_dict(loaded, source_path=source_path)
    except ValueError as exc:
        if isinstance(exc, FileParseError):
            raise
        raise FileParseError(str(exc), path=source_path) from exc


def _default_team_search_dirs() -> list[Path]:
    return [Path("teams"), Path("~/.config/herdr-team/teams")]


def load_team(slug: str, search_dirs: Iterable[str | Path] | None = None) -> TeamPreset:
    """Load a TeamPreset by slug from search_dirs (earlier dirs override later ones)."""
    if not TEAM_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid team slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")

    dirs = list(search_dirs) if search_dirs is not None else _default_team_search_dirs()
    for d in dirs:
        base = Path(d).expanduser()
        for ext in (".yaml", ".yml"):
            candidate = base / f"{slug}{ext}"
            if candidate.is_file():
                try:
                    raw = candidate.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise FileParseError(
                        f"{candidate}: failed to read team file: {exc}",
                        path=candidate,
                    ) from exc
                preset = parse_team_yaml(raw, source_path=candidate)
                if preset.slug != slug:
                    raise FileParseError(
                        f"{candidate}: team YAML slug '{preset.slug}' does not match filename '{slug}'",
                        path=candidate,
                    )
                return preset

    searched = ", ".join(str(Path(d).expanduser()) for d in dirs)
    raise FileNotFoundError(f"Team preset '{slug}' not found in: {searched}")


def list_teams(
    search_dirs: Iterable[str | Path] | None = None,
    *,
    diagnostics: list[dict[str, str]] | None = None,
) -> list[TeamPreset]:
    """List all valid team presets across search_dirs (earlier dirs override later ones by slug)."""
    dirs = list(search_dirs) if search_dirs is not None else _default_team_search_dirs()
    by_slug: dict[str, TeamPreset] = {}
    for d in dirs:
        dir_path = Path(d).expanduser()
        if not dir_path.is_dir():
            continue
        seen_in_dir: set[str] = set()
        files = sorted(list(dir_path.glob("*.yaml")) + list(dir_path.glob("*.yml")))
        for yaml_file in files:
            try:
                raw = yaml_file.read_text(encoding="utf-8")
                preset = parse_team_yaml(raw, source_path=yaml_file)
            except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
                logger.warning("Skipping invalid team file %s: %s", yaml_file, exc)
                if diagnostics is not None:
                    diagnostics.append({"path": str(yaml_file), "kind": "malformed", "error": str(exc)})
                continue
            if preset.slug in seen_in_dir:
                logger.warning("Skipping duplicate team slug '%s' in %s", preset.slug, yaml_file)
                if diagnostics is not None:
                    diagnostics.append(
                        {
                            "path": str(yaml_file),
                            "kind": "duplicate",
                            "slug": preset.slug,
                            "error": f"Duplicate team slug '{preset.slug}' in {dir_path}",
                        }
                    )
                continue
            seen_in_dir.add(preset.slug)
            if preset.slug not in by_slug:
                by_slug[preset.slug] = preset
            elif diagnostics is not None:
                diagnostics.append(
                    {
                        "path": str(yaml_file),
                        "kind": "shadowed",
                        "slug": preset.slug,
                        "error": f"Team slug '{preset.slug}' shadowed by higher-priority directory",
                    }
                )
    return [by_slug[k] for k in sorted(by_slug)]


def team_to_yaml(preset: TeamPreset) -> str:
    """Render a validated TeamPreset as clean ASCII YAML."""
    validate_team_preset(preset)
    doc: dict[str, Any] = {
        "slug": preset.slug,
        "name": preset.name,
    }
    if preset.description:
        doc["description"] = preset.description
    if preset.when_to_use:
        doc["when_to_use"] = preset.when_to_use
    if preset.project:
        doc["project"] = preset.project
    if preset.repo:
        doc["repo"] = preset.repo
    if preset.default_machine is not None:
        doc["default_machine"] = preset.default_machine
    doc["launch_mode"] = preset.launch_mode
    if preset.lead is not None:
        doc["lead"] = preset.lead
    doc["members"] = []
    for m in preset.members:
        entry: dict[str, Any] = {"agent": m.agent}
        if m.role:
            entry["role"] = m.role
        if m.count != 1:
            entry["count"] = m.count
        if m.auto_spawn:
            entry["auto_spawn"] = True
        if m.machine is not None:
            entry["machine"] = m.machine
        if m.prompt:
            entry["prompt"] = m.prompt
        doc["members"].append(entry)
    if preset.tags:
        doc["tags"] = list(preset.tags)

    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=False)


def save_team(preset: TeamPreset, target_dir: str | Path) -> Path:
    """Write a validated TeamPreset as clean ASCII YAML to <target_dir>/<slug>.yaml."""
    rendered = team_to_yaml(preset)
    dest_dir = Path(target_dir).expanduser()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"{preset.slug}.yaml"
    _atomic_write_text(out_path, rendered)
    preset.source_path = str(out_path)
    return out_path


def delete_team_file(slug: str, target_dir: str | Path) -> bool:
    """Validate slug and delete <target_dir>/<slug>.yaml (or .yml) if present."""
    if not isinstance(slug, str) or not TEAM_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid team slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    dest_dir = Path(target_dir).expanduser()
    deleted = False
    for ext in (".yaml", ".yml"):
        candidate = dest_dir / f"{slug}{ext}"
        if candidate.is_file():
            candidate.unlink()
            deleted = True
    return deleted


def format_team_roster_prompt(
    preset: TeamPreset,
    agents_by_slug: dict[str, AgentProfile],
) -> str:
    """Format a team preset roster summary for Lead prompt injection."""
    lines = [
        f"Team Preset: {preset.name} ({preset.slug})",
        f"Launch Mode: {preset.launch_mode}",
    ]
    if preset.launch_mode == "team":
        lines.append(
            "Floor Mode: Persistent team members run alongside the Lead; "
            "coordinate via `team send` and track work via `team beads`."
        )
    if preset.project:
        lines.append(f"Project: {preset.project}")
    if preset.repo:
        lines.append(f"Repo: {preset.repo}")
    if preset.description:
        lines.append(f"Description: {preset.description}")
    if preset.when_to_use:
        lines.append(f"When to use: {preset.when_to_use}")
    if preset.lead:
        lines.append(f"Lead agent: {preset.lead}")
    lines.append("Team Roster:")

    for member in preset.members:
        profile = agents_by_slug.get(member.agent)
        role_label = member.role or (profile.role if profile else "Member")
        harness_info = f"{profile.harness}/{profile.model}" if profile else "unknown harness"
        machine_info = (
            member.machine or preset.default_machine or (profile.default_machine if profile else None) or "default"
        )
        lines.append(
            f"- {member.agent} (role: {role_label}, count: {member.count}, "
            f"harness: {harness_info}, machine: {machine_info}, auto_spawn: {member.auto_spawn})"
        )
        if profile and profile.when_to_use:
            lines.append(f"  when_to_use: {profile.when_to_use}")
        if profile and profile.groups:
            summary = format_groups_summary(profile.groups).replace("\n", " | ")
            lines.append(f"  groups: {summary}")
        if member.prompt:
            lines.append(f"  member_prompt: {member.prompt}")

    return "\n".join(lines)
