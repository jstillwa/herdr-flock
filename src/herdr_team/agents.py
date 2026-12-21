"""Agent profile parser, Roo Code .roomodes interop, and system prompt builder."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from herdr_team._agent_prompts import (
    VALID_GROUPS,
    build_context_rules_prompt_section,
    build_system_prompt,
    format_groups_summary,
    resolve_capability_policy,
)
from herdr_team.core.atomic_io import atomic_write_text as _atomic_write_text

logger = logging.getLogger(__name__)


class FileParseError(ValueError):
    """Normalized TOML/YAML/file parse error carrying the optional source path."""

    def __init__(self, message: str, *, path: str | Path | None = None) -> None:
        super().__init__(message)
        raw = str(path) if path is not None else ""
        self.path = "" if raw in ("", "<string>", "<dict>", "<cli>") else raw


AGENT_NAME_RE = re.compile(r"^[a-z0-9-]{1,32}$")
AGENT_FOLDER_RE = re.compile(r"^[A-Za-z0-9 _&./-]{0,48}$")
ROLE_MEMORY_CHAR_LIMIT = 4000
VALID_HARNESSES = frozenset({"claude", "codex", "pi", "agy"})
VALID_KEEP_WORKTREE = frozenset({"on_dirty", "always"})
VALID_THINKING_LEVELS = frozenset({"", "off", "minimal", "low", "medium", "high", "xhigh", "max"})


def validate_agent_slug(slug: str) -> str:
    """Validate that an agent slug matches ^[a-z0-9-]{1,32}$ without path separators or trailing newlines."""
    if not isinstance(slug, str) or not AGENT_NAME_RE.fullmatch(slug):
        raise ValueError(f"Invalid agent slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    return slug


def validate_agent_folder(folder: Any) -> str:
    """Validate and normalize an optional agent folder name."""
    if folder is None or folder == "":
        return ""
    if not isinstance(folder, str):
        raise ValueError("Invalid agent folder: must be a string")
    val = folder.strip()
    if not val:
        return ""
    if len(val) > 48:
        raise ValueError(f"Invalid agent folder '{val}' (must be at most 48 characters)")
    if ".." in val:
        raise ValueError(f"Invalid agent folder '{val}' (must not contain '..')")
    if val.startswith("/") or val.endswith("/"):
        raise ValueError(f"Invalid agent folder '{val}' (must not start or end with '/')")
    if not AGENT_FOLDER_RE.fullmatch(val):
        raise ValueError(f"Invalid agent folder '{val}' (must match ^[A-Za-z0-9 _&./-]{{0,48}}$)")
    return val


@dataclass
class AgentProfile:
    name: str
    harness: str
    model: str
    role: str
    thinking: str = ""
    slug: str = ""
    display_name: str = ""
    folder: str = ""
    description: str = ""
    role_definition: str = ""
    when_to_use: str = ""
    groups: list[Any] = field(default_factory=list)
    custom_instructions: str = ""
    default_machine: str | None = None
    keep_worktree: str = "on_dirty"
    max_hops: int = 20
    policy: str = "none"
    bypass_permissions: bool = False
    enforce_groups: bool = False
    extra_args: list[str] = field(default_factory=list)
    body: str = ""
    source_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.slug:
            self.slug = self.name
        if not self.display_name:
            self.display_name = self.name


def _require_non_empty_str(meta: dict[str, Any], key: str, origin: str) -> str:
    val = meta.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{origin}: field '{key}' must be a non-empty string")
    return val.strip()


def _optional_str(meta: dict[str, Any], *keys: str, origin: str) -> str:
    for key in keys:
        if key in meta:
            val = meta[key]
            if val is None:
                return ""
            if not isinstance(val, str):
                raise ValueError(f"{origin}: field '{key}' must be a string")
            return val.strip()
    return ""


def _validate_groups(raw_groups: Any, origin: str) -> list[Any]:
    if raw_groups is None:
        return []
    if not isinstance(raw_groups, list):
        raise ValueError(f"{origin}: 'groups' must be a list")

    validated: list[Any] = []
    for idx, entry in enumerate(raw_groups):
        if isinstance(entry, str):
            if entry not in VALID_GROUPS:
                raise ValueError(
                    f"{origin}: groups[{idx}] invalid group '{entry}' (expected one of {sorted(VALID_GROUPS)})"
                )
            validated.append(entry)
        elif isinstance(entry, list) and len(entry) == 2:
            group_name, opts = entry
            if not isinstance(group_name, str) or group_name not in VALID_GROUPS:
                raise ValueError(
                    f"{origin}: groups[{idx}][0] invalid group '{group_name}' (expected one of {sorted(VALID_GROUPS)})"
                )
            if not isinstance(opts, dict):
                raise ValueError(f"{origin}: groups[{idx}][1] must be a mapping")
            normalized_opts: dict[str, Any] = {}
            if "fileRegex" in opts:
                regex_val = opts["fileRegex"]
                if not isinstance(regex_val, str) or not regex_val:
                    raise ValueError(f"{origin}: groups[{idx}][1].fileRegex must be a non-empty string")
                try:
                    re.compile(regex_val)
                except re.error as exc:
                    raise ValueError(
                        f"{origin}: groups[{idx}][1].fileRegex invalid regex '{regex_val}': {exc}"
                    ) from exc
                normalized_opts["fileRegex"] = regex_val
            if "description" in opts:
                desc_val = opts["description"]
                if not isinstance(desc_val, str):
                    raise ValueError(f"{origin}: groups[{idx}][1].description must be a string")
                normalized_opts["description"] = desc_val
            for k, v in opts.items():
                if k not in ("fileRegex", "description"):
                    normalized_opts[str(k)] = v
            validated.append([group_name, normalized_opts])
        else:
            raise ValueError(f"{origin}: groups[{idx}] must be a group string or [group, {{fileRegex, description}}]")
    return validated


def _profile_from_mapping(
    loaded: dict[str, Any],
    *,
    body: str = "",
    source_path: str | Path | None = None,
    default_harness: str | None = None,
    default_model: str | None = None,
    require_role: bool = True,
) -> AgentProfile:
    origin = str(source_path) if source_path is not None else "<string>"

    raw_slug = loaded.get("slug")
    if raw_slug is not None and raw_slug != "":
        if not isinstance(raw_slug, str) or not raw_slug.strip():
            raise ValueError(f"{origin}: field 'slug' must be a non-empty string")
        slug = raw_slug.strip()
        if not AGENT_NAME_RE.fullmatch(slug):
            raise ValueError(f"{origin}: invalid agent slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    else:
        slug = _require_non_empty_str(loaded, "name", origin)
        if not AGENT_NAME_RE.fullmatch(slug):
            raise ValueError(f"{origin}: invalid agent name '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")

    raw_display_name = loaded.get("display_name")
    dn: str | None = None
    if "display_name" in loaded and raw_display_name is not None:
        if not isinstance(raw_display_name, str) or not raw_display_name.strip():
            raise ValueError(f"{origin}: field 'display_name' must be a non-empty string")
        dn = raw_display_name.strip()

    nm: str | None = None
    if "name" in loaded and loaded["name"] is not None:
        raw_name = loaded["name"]
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError(f"{origin}: field 'name' must be a non-empty string")
        nm = raw_name.strip()

    if dn is not None and (nm is None or dn != slug or nm == slug):
        display_name = dn
    elif nm is not None:
        display_name = nm
    else:
        display_name = slug

    if "harness" in loaded and loaded["harness"] is not None:
        harness = _require_non_empty_str(loaded, "harness", origin)
    elif default_harness is not None:
        harness = default_harness
    else:
        harness = _require_non_empty_str(loaded, "harness", origin)
    if harness not in VALID_HARNESSES:
        raise ValueError(f"{origin}: invalid harness '{harness}' (expected one of {sorted(VALID_HARNESSES)})")

    if "model" in loaded and loaded["model"] is not None:
        model = _require_non_empty_str(loaded, "model", origin)
    elif default_model is not None:
        model = default_model
    else:
        model = _require_non_empty_str(loaded, "model", origin)

    thinking = ""
    for thinking_key in ("thinking", "effort", "reasoning_effort"):
        if thinking_key in loaded:
            raw_thinking = loaded[thinking_key]
            if raw_thinking is None:
                thinking = ""
            elif isinstance(raw_thinking, bool):
                raise ValueError(f"{origin}: field '{thinking_key}' must be a string, not bool")
            else:
                thinking = str(raw_thinking).strip().lower()
            break
    if thinking not in VALID_THINKING_LEVELS:
        raise ValueError(
            f"{origin}: invalid thinking '{thinking}' (expected one of {sorted(x for x in VALID_THINKING_LEVELS if x)})"
        )

    if require_role:
        role = _require_non_empty_str(loaded, "role", origin)
    else:
        raw_role = loaded.get("role")
        if isinstance(raw_role, str) and raw_role.strip():
            role = raw_role.strip()
        else:
            role = display_name

    folder = ""
    if "folder" in loaded:
        try:
            folder = validate_agent_folder(loaded["folder"])
        except ValueError as exc:
            raise ValueError(f"{origin}: {exc}") from exc

    description = _optional_str(loaded, "description", origin=origin)
    role_definition = _optional_str(loaded, "role_definition", "roleDefinition", origin=origin)
    when_to_use = _optional_str(loaded, "when_to_use", "whenToUse", origin=origin)
    groups = _validate_groups(loaded.get("groups"), origin)
    custom_instructions = _optional_str(loaded, "custom_instructions", "customInstructions", origin=origin)

    raw_machine = loaded.get("default_machine", loaded.get("defaultMachine", None))
    if raw_machine is None or raw_machine == "":
        default_machine: str | None = None
    elif isinstance(raw_machine, str):
        default_machine = raw_machine.strip() or None
    else:
        raise ValueError(f"{origin}: 'default_machine' must be a string or null")

    raw_keep = loaded.get("keep_worktree", "on_dirty")
    if not isinstance(raw_keep, str) or raw_keep not in VALID_KEEP_WORKTREE:
        raise ValueError(
            f"{origin}: invalid keep_worktree '{raw_keep}' (expected one of {sorted(VALID_KEEP_WORKTREE)})"
        )

    raw_hops = loaded.get("max_hops", 20)
    if isinstance(raw_hops, bool) or not isinstance(raw_hops, int) or raw_hops < 0:
        raise ValueError(f"{origin}: 'max_hops' must be an integer >= 0")

    raw_policy = loaded.get("policy", "none")
    if raw_policy is None:
        policy = "none"
    elif isinstance(raw_policy, str) and raw_policy.strip():
        policy = raw_policy.strip()
    else:
        raise ValueError(f"{origin}: 'policy' must be a non-empty string")

    raw_extra = loaded.get("extra_args", [])
    if raw_extra is None:
        extra_args: list[str] = []
    elif isinstance(raw_extra, list) and all(isinstance(x, str) for x in raw_extra):
        extra_args = list(raw_extra)
    else:
        raise ValueError(f"{origin}: 'extra_args' must be a list of strings")

    raw_bypass: Any = False
    for bypass_key in ("bypass_permissions", "bypassPermissions"):
        if bypass_key in loaded:
            raw_bypass = loaded[bypass_key]
            break
    if raw_bypass is None:
        bypass_permissions = False
    elif not isinstance(raw_bypass, bool):
        raise ValueError("bypass_permissions must be a boolean")
    else:
        bypass_permissions = raw_bypass

    raw_enforce: Any = False
    for enforce_key in ("enforce_groups", "enforceGroups"):
        if enforce_key in loaded:
            raw_enforce = loaded[enforce_key]
            break
    if raw_enforce is None:
        enforce_groups = False
    elif not isinstance(raw_enforce, bool):
        raise ValueError("enforce_groups must be a boolean")
    else:
        enforce_groups = raw_enforce

    resolved_body = body if body else _optional_str(loaded, "body", origin=origin)
    src = Path(source_path) if source_path is not None else None
    return AgentProfile(
        name=slug,
        slug=slug,
        display_name=display_name,
        harness=harness,
        model=model,
        thinking=thinking,
        role=role,
        folder=folder,
        description=description,
        role_definition=role_definition,
        when_to_use=when_to_use,
        groups=groups,
        custom_instructions=custom_instructions,
        default_machine=default_machine,
        keep_worktree=raw_keep,
        max_hops=raw_hops,
        policy=policy,
        bypass_permissions=bypass_permissions,
        enforce_groups=enforce_groups,
        extra_args=extra_args,
        body=resolved_body,
        source_path=src,
    )


def agent_from_dict(data: dict[str, Any], source_path: str | None = None) -> AgentProfile:
    """Build and validate an AgentProfile from a JSON/YAML dictionary."""
    origin = str(source_path) if source_path is not None else "<dict>"
    if not isinstance(data, dict):
        raise ValueError(f"{origin}: agent definition must be a mapping")
    return _profile_from_mapping(data, source_path=source_path, require_role=True)


def parse_agent_markdown(text: str, source_path: str | Path | None = None) -> AgentProfile:
    """Parse an agent markdown definition with YAML frontmatter."""
    origin = str(source_path) if source_path is not None else "<string>"
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise FileParseError(f"{origin}: missing YAML frontmatter opening '---'", path=source_path)

    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            raw_yaml = normalized[4:-4]
            body = ""
        else:
            raise FileParseError(f"{origin}: missing YAML frontmatter closing '---'", path=source_path)
    else:
        raw_yaml = normalized[4:end_idx]
        body = normalized[end_idx + 5 :].strip()

    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise FileParseError(f"{origin}: invalid YAML frontmatter: {exc}", path=source_path) from exc
    if not isinstance(loaded, dict):
        raise FileParseError(f"{origin}: frontmatter must be a YAML mapping", path=source_path)

    try:
        return _profile_from_mapping(loaded, body=body, source_path=source_path, require_role=True)
    except ValueError as exc:
        if isinstance(exc, FileParseError):
            raise
        raise FileParseError(str(exc), path=source_path) from exc


def parse_roomodes_yaml(
    text: str,
    default_harness: str = "claude",
    default_model: str = "sonnet",
    *,
    source_path: str | Path | None = None,
) -> list[AgentProfile]:
    """Parse a Roo Code .roomodes YAML or JSON document into AgentProfile objects."""
    origin = str(source_path) if source_path is not None else ".roomodes"
    if default_harness not in VALID_HARNESSES:
        raise ValueError(f"Invalid default_harness '{default_harness}'")
    if not isinstance(default_model, str) or not default_model.strip():
        raise ValueError("default_model must be a non-empty string")

    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FileParseError(f"{origin}: invalid YAML: {exc}", path=source_path) from exc
    if loaded is None:
        return []

    if isinstance(loaded, dict):
        raw_modes = loaded.get("customModes", loaded.get("custom_modes"))
        if raw_modes is None:
            raise FileParseError(f"{origin}: mapping must contain 'customModes'", path=source_path)
    elif isinstance(loaded, list):
        raw_modes = loaded
    else:
        raise FileParseError(
            f"{origin}: root must be a mapping with 'customModes' or a list",
            path=source_path,
        )

    if not isinstance(raw_modes, list):
        raise FileParseError(f"{origin}: 'customModes' must be a list", path=source_path)

    profiles: list[AgentProfile] = []
    for idx, item in enumerate(raw_modes):
        if not isinstance(item, dict):
            raise FileParseError(f"{origin} customModes[{idx}] must be a mapping", path=source_path)
        try:
            profile = _profile_from_mapping(
                item,
                source_path=f"{origin}[{idx}]",
                default_harness=default_harness,
                default_model=default_model.strip(),
                require_role=False,
            )
        except ValueError as exc:
            if isinstance(exc, FileParseError):
                raise
            raise FileParseError(str(exc), path=source_path) from exc
        profiles.append(profile)
    return profiles


def export_roomodes_yaml(profiles: Iterable[AgentProfile]) -> str:
    """Export AgentProfile objects to Roo Code .roomodes YAML format."""
    modes: list[dict[str, Any]] = []
    for profile in profiles:
        entry: dict[str, Any] = {
            "slug": profile.slug,
            "name": profile.display_name or profile.slug,
        }
        if profile.description:
            entry["description"] = profile.description
        if profile.role_definition:
            entry["roleDefinition"] = profile.role_definition
        elif profile.body:
            entry["roleDefinition"] = profile.body
        if profile.when_to_use:
            entry["whenToUse"] = profile.when_to_use
        if profile.groups:
            entry["groups"] = profile.groups
        if profile.custom_instructions:
            entry["customInstructions"] = profile.custom_instructions
        modes.append(entry)
    return yaml.safe_dump({"customModes": modes}, sort_keys=False, allow_unicode=False)


def agent_to_dict(profile: AgentProfile) -> dict[str, Any]:
    """Serialize an AgentProfile to a JSON-friendly dictionary."""
    return {
        "slug": profile.slug,
        "name": profile.name,
        "display_name": profile.display_name,
        "harness": profile.harness,
        "model": profile.model,
        "thinking": profile.thinking,
        "role": profile.role,
        "folder": profile.folder,
        "description": profile.description,
        "role_definition": profile.role_definition,
        "when_to_use": profile.when_to_use,
        "groups": profile.groups,
        "custom_instructions": profile.custom_instructions,
        "default_machine": profile.default_machine,
        "keep_worktree": profile.keep_worktree,
        "max_hops": profile.max_hops,
        "policy": profile.policy,
        "bypass_permissions": bool(profile.bypass_permissions),
        "enforce_groups": bool(profile.enforce_groups),
        "extra_args": list(profile.extra_args),
        "body": profile.body,
        "source_path": str(profile.source_path) if profile.source_path is not None else None,
    }


def agent_to_markdown(profile: AgentProfile) -> str:
    """Render an AgentProfile as Herdr frontmatter markdown."""
    slug = profile.slug or profile.name
    meta: dict[str, Any] = {
        "slug": slug,
        "name": profile.display_name or slug,
        "harness": profile.harness,
        "model": profile.model,
        "role": profile.role,
    }
    if profile.thinking:
        meta["thinking"] = profile.thinking
    folder = validate_agent_folder(profile.folder)
    if folder:
        meta["folder"] = folder
    if profile.description:
        meta["description"] = profile.description
    if profile.role_definition:
        meta["role_definition"] = profile.role_definition
    if profile.when_to_use:
        meta["when_to_use"] = profile.when_to_use
    if profile.groups:
        meta["groups"] = profile.groups
    if profile.custom_instructions:
        meta["custom_instructions"] = profile.custom_instructions
    if profile.default_machine and profile.default_machine.strip():
        meta["default_machine"] = profile.default_machine.strip()
    if profile.keep_worktree != "on_dirty":
        meta["keep_worktree"] = profile.keep_worktree
    if profile.max_hops != 20:
        meta["max_hops"] = profile.max_hops
    if profile.policy != "none":
        meta["policy"] = profile.policy
    if profile.bypass_permissions:
        meta["bypass_permissions"] = True
    if profile.enforce_groups:
        meta["enforce_groups"] = True
    if profile.extra_args:
        meta["extra_args"] = list(profile.extra_args)

    fm = yaml.safe_dump(meta, sort_keys=False, allow_unicode=False).strip()
    body = profile.body.strip()
    if body:
        return f"---\n{fm}\n---\n\n{body}\n"
    return f"---\n{fm}\n---\n"


def save_agent(
    profile: AgentProfile,
    target_dir: str | Path,
    raw_markdown: str | None = None,
) -> Path:
    """Validate and atomically write an agent profile to <target_dir>/<slug>.md."""
    slug = validate_agent_slug(profile.slug)
    dest_dir = Path(target_dir).expanduser()
    dest = dest_dir / f"{slug}.md"

    if raw_markdown is not None:
        parsed = parse_agent_markdown(raw_markdown, source_path=dest)
        if parsed.slug != slug:
            raise ValueError(f"Agent markdown slug '{parsed.slug}' does not match profile slug '{slug}'")
        content = raw_markdown
    else:
        validated = agent_from_dict(agent_to_dict(profile), source_path=str(dest))
        content = agent_to_markdown(validated)

    _atomic_write_text(dest, content)
    profile.source_path = dest
    return dest


def delete_agent(slug: str, target_dir: str | Path) -> bool:
    """Validate slug and delete <target_dir>/<slug>.md if it exists."""
    clean_slug = validate_agent_slug(slug)
    target = Path(target_dir).expanduser() / f"{clean_slug}.md"
    if target.is_file():
        target.unlink()
        return True
    return False


def validate_groups(raw_groups: Any, origin: str = "<groups>") -> list[Any]:
    """Validate and normalize a Roo Code capability groups list."""
    return _validate_groups(raw_groups, origin)


def _default_search_dirs() -> list[Path]:
    return [Path("agents"), Path("~/.config/herdr-team/agents")]


def _load_validated_agent_file(md_file: Path, *, expected_slug: str | None = None) -> AgentProfile:
    """Read, parse, and verify that an agent file's frontmatter slug matches its filename."""
    target_slug = expected_slug if expected_slug is not None else md_file.stem
    try:
        raw = md_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FileParseError(
            f"{md_file}: failed to read agent file: {exc}",
            path=md_file,
        ) from exc
    profile = parse_agent_markdown(raw, source_path=md_file)
    if profile.slug != target_slug:
        raise FileParseError(
            f"{md_file}: agent frontmatter slug '{profile.slug}' does not match filename '{target_slug}'",
            path=md_file,
        )
    return profile


def load_agent(name: str, search_dirs: Iterable[str | Path] | None = None) -> AgentProfile:
    """Load and validate an agent profile by slug/name from search_dirs (first dir wins)."""
    if not AGENT_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid agent name '{name}' (must match ^[a-z0-9-]{{1,32}}$)")

    dirs = list(search_dirs) if search_dirs is not None else _default_search_dirs()
    for d in dirs:
        candidate = Path(d).expanduser() / f"{name}.md"
        if candidate.is_file():
            return _load_validated_agent_file(candidate, expected_slug=name)

    searched = ", ".join(str(Path(d).expanduser()) for d in dirs)
    raise FileNotFoundError(f"Agent profile '{name}' not found in: {searched}")


def list_agents(
    search_dirs: Iterable[str | Path] | None = None,
    *,
    diagnostics: list[dict[str, str]] | None = None,
) -> list[AgentProfile]:
    """List all valid agent profiles across search_dirs (earlier dirs override later ones by slug)."""
    dirs = list(search_dirs) if search_dirs is not None else _default_search_dirs()
    by_slug: dict[str, AgentProfile] = {}
    for d in dirs:
        dir_path = Path(d).expanduser()
        if not dir_path.is_dir():
            continue
        seen_in_dir: set[str] = set()
        for md_file in sorted(dir_path.glob("*.md")):
            try:
                profile = _load_validated_agent_file(md_file)
            except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
                logger.warning("Skipping invalid agent file %s: %s", md_file, exc)
                if diagnostics is not None:
                    diagnostics.append({"path": str(md_file), "kind": "malformed", "error": str(exc)})
                continue
            if profile.slug in seen_in_dir:
                logger.warning("Skipping duplicate agent slug '%s' in %s", profile.slug, md_file)
                if diagnostics is not None:
                    diagnostics.append(
                        {
                            "path": str(md_file),
                            "kind": "duplicate",
                            "slug": profile.slug,
                            "error": f"Duplicate agent slug '{profile.slug}' in {dir_path}",
                        }
                    )
                continue
            seen_in_dir.add(profile.slug)
            if profile.slug not in by_slug:
                by_slug[profile.slug] = profile
            elif diagnostics is not None:
                diagnostics.append(
                    {
                        "path": str(md_file),
                        "kind": "shadowed",
                        "slug": profile.slug,
                        "error": f"Agent slug '{profile.slug}' shadowed by higher-priority directory",
                    }
                )
    return [by_slug[k] for k in sorted(by_slug)]


__all__ = [
    "AGENT_FOLDER_RE",
    "AGENT_NAME_RE",
    "ROLE_MEMORY_CHAR_LIMIT",
    "VALID_GROUPS",
    "VALID_HARNESSES",
    "VALID_KEEP_WORKTREE",
    "VALID_THINKING_LEVELS",
    "AgentProfile",
    "FileParseError",
    "_atomic_write_text",
    "agent_from_dict",
    "agent_to_dict",
    "agent_to_markdown",
    "build_context_rules_prompt_section",
    "build_system_prompt",
    "delete_agent",
    "export_roomodes_yaml",
    "format_groups_summary",
    "list_agents",
    "load_agent",
    "parse_agent_markdown",
    "parse_roomodes_yaml",
    "resolve_capability_policy",
    "save_agent",
    "validate_agent_folder",
    "validate_agent_slug",
    "validate_groups",
]
