"""Upgrade-channel configuration schema and shared section validation helpers."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields
from typing import Any

VALID_UPGRADE_CHANNELS: frozenset[str] = frozenset({"releases", "main"})
DEFAULT_UPGRADE_REPO = "jstillwa/herdr-flock"
GITHUB_REPO_SLUG_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _req_bool(val: Any, prefix: str, name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{prefix} '{name}' must be a boolean")
    return val


def _req_str(val: Any, prefix: str, name: str, *, strip: bool = False, non_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise ValueError(f"{prefix} '{name}' must be a{' non-empty' if non_empty else ''} string")
    out = val.strip() if strip else val
    if non_empty and not out:
        raise ValueError(f"{prefix} '{name}' must be a non-empty string")
    return out


def _section_from_dict(cls: type[Any], validate_fn: Any, data: dict[str, Any], base: Any, label: str) -> Any:
    if not isinstance(data, dict):
        raise ValueError(f"Config '{label}' must be a table/object")
    cur = base or cls()
    return validate_fn(cls(**{f.name: data.get(f.name, getattr(cur, f.name)) for f in fields(cls)}))


def validate_github_repo_slug(repo: Any) -> str:
    """Validate and return a GitHub ``owner/repo`` slug without traversal or URL components."""
    cleaned = _req_str(repo, "Upgrade", "repo", strip=True, non_empty=True)
    if not GITHUB_REPO_SLUG_RE.fullmatch(cleaned):
        raise ValueError(f"Upgrade invalid repo '{cleaned}' (expected owner/repo)")
    owner, name = cleaned.split("/", 1)
    if owner == "." or name == "." or ".." in cleaned:
        raise ValueError(f"Upgrade invalid repo '{cleaned}' (path traversal is not allowed)")
    return cleaned


@dataclass
class UpgradeConfig:
    """Update-check and upgrade channel preferences."""

    channel: str = "releases"
    repo: str = DEFAULT_UPGRADE_REPO
    auto_check: bool = True
    check_interval_hours: int = 6


def validate_upgrade_config(upgrade: UpgradeConfig) -> UpgradeConfig:
    """Validate UpgradeConfig fields and return a normalized UpgradeConfig."""
    if not isinstance(upgrade, UpgradeConfig):
        raise ValueError("Config 'upgrade' must be an UpgradeConfig")
    channel = _req_str(upgrade.channel, "Upgrade", "channel", strip=True, non_empty=True)
    if channel not in VALID_UPGRADE_CHANNELS:
        raise ValueError(f"Upgrade invalid channel '{channel}' (expected one of {sorted(VALID_UPGRADE_CHANNELS)})")
    repo = validate_github_repo_slug(upgrade.repo)
    auto_check = _req_bool(upgrade.auto_check, "Upgrade", "auto_check")
    hours = upgrade.check_interval_hours
    if isinstance(hours, bool) or not isinstance(hours, int) or not (1 <= hours <= 168):
        raise ValueError("Upgrade 'check_interval_hours' must be an integer between 1 and 168")
    return UpgradeConfig(
        channel=channel,
        repo=repo,
        auto_check=auto_check,
        check_interval_hours=hours,
    )


def upgrade_from_dict(data: dict[str, Any], *, base: UpgradeConfig | None = None) -> UpgradeConfig:
    """Parse and validate an UpgradeConfig from a mapping (optionally merging onto base)."""
    return _section_from_dict(UpgradeConfig, validate_upgrade_config, data, base, "upgrade")


def upgrade_to_dict(upgrade: UpgradeConfig) -> dict[str, Any]:
    """Serialize a validated UpgradeConfig to a JSON-safe dictionary."""
    return asdict(validate_upgrade_config(upgrade))


__all__ = [
    "DEFAULT_UPGRADE_REPO",
    "GITHUB_REPO_SLUG_RE",
    "VALID_UPGRADE_CHANNELS",
    "UpgradeConfig",
    "_req_bool",
    "_req_str",
    "_section_from_dict",
    "upgrade_from_dict",
    "upgrade_to_dict",
    "validate_github_repo_slug",
    "validate_upgrade_config",
]
