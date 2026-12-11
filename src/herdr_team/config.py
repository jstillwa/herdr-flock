"""Configuration and token loading for herdr-team."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from herdr_team.agents import VALID_HARNESSES, VALID_THINKING_LEVELS, FileParseError
from herdr_team.core.atomic_io import atomic_write_text

DEFAULT_CONFIG_PATH = "~/.config/herdr-team/config.toml"
_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_AUTH_PROVIDER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@dataclass
class ShepherdConfig:
    """Shared Shepherd launch-policy configuration.

    `machine` is an input launch policy evaluated by the invoking client at
    `shepherd ensure`/`status` time ("" inherits client default_machine/local,
    "local" targets the invoking client's own core, an alias resolves on the
    invoking client, and "core:<id>" pins a specific core). It is not a stored
    runtime terminal identity.
    """

    enabled: bool = True
    harness: str = "pi"
    model: str = "inception/mercury-3"
    thinking: str = ""
    machine: str = ""
    bypass_permissions: bool = False
    custom_prompt: str = ""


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


def validate_shepherd_config(shepherd: ShepherdConfig) -> ShepherdConfig:
    """Validate ShepherdConfig fields and return a normalized ShepherdConfig."""
    if not isinstance(shepherd, ShepherdConfig):
        raise ValueError("Config 'shepherd' must be a ShepherdConfig")
    enabled = _req_bool(shepherd.enabled, "Shepherd", "enabled")
    harness = _req_str(shepherd.harness, "Shepherd", "harness", strip=True, non_empty=True)
    if harness not in VALID_HARNESSES:
        raise ValueError(f"Shepherd invalid harness '{harness}' (expected one of {sorted(VALID_HARNESSES)})")
    model = _req_str(shepherd.model, "Shepherd", "model", strip=True, non_empty=True)
    thinking = _req_str(shepherd.thinking, "Shepherd", "thinking", strip=True).lower()
    if thinking == "default":
        thinking = ""
    if thinking not in VALID_THINKING_LEVELS:
        raise ValueError(
            f"Shepherd invalid thinking '{thinking}' (expected one of {sorted(x for x in VALID_THINKING_LEVELS if x)})"
        )
    machine = _req_str(shepherd.machine, "Shepherd", "machine", strip=True)
    if machine == "default":
        machine = ""
    bypass = _req_bool(shepherd.bypass_permissions, "Shepherd", "bypass_permissions")
    custom_prompt = _req_str(shepherd.custom_prompt, "Shepherd", "custom_prompt")
    return ShepherdConfig(
        enabled=enabled,
        harness=harness,
        model=model,
        thinking=thinking,
        machine=machine,
        bypass_permissions=bypass,
        custom_prompt=custom_prompt,
    )


def shepherd_from_dict(data: dict[str, Any], *, base: ShepherdConfig | None = None) -> ShepherdConfig:
    """Parse and validate a ShepherdConfig from a mapping (optionally merging onto base)."""
    return _section_from_dict(ShepherdConfig, validate_shepherd_config, data, base, "shepherd")


def shepherd_to_dict(shepherd: ShepherdConfig) -> dict[str, Any]:
    """Serialize a validated ShepherdConfig to a JSON-safe dictionary."""
    return asdict(validate_shepherd_config(shepherd))


@dataclass
class SummaryConfig:
    enabled: bool = True
    background_journal: bool = True
    api_url: str = ""
    model: str = ""
    api_key_file: str = ""
    api_key_env: str = ""
    auth_provider: str = ""
    max_turns: int = 3
    timeout_sec: int = 25


def validate_summary_config(summary: SummaryConfig) -> SummaryConfig:
    """Validate SummaryConfig fields and return a normalized SummaryConfig."""
    if not isinstance(summary, SummaryConfig):
        raise ValueError("Config 'summary' must be a SummaryConfig")
    enabled = _req_bool(summary.enabled, "Summary", "enabled")
    background_journal = _req_bool(summary.background_journal, "Summary", "background_journal")
    raw_url = _req_str(summary.api_url, "Summary", "api_url", strip=True)
    api_url = _validate_http_url(raw_url) if raw_url else ""
    model = _req_str(summary.model, "Summary", "model", strip=True)
    api_key_file = _req_str(summary.api_key_file, "Summary", "api_key_file", strip=True)
    api_key_env = _req_str(summary.api_key_env, "Summary", "api_key_env", strip=True)
    if api_key_env and not _ENV_VAR_RE.fullmatch(api_key_env):
        raise ValueError(f"Summary invalid api_key_env '{api_key_env}' (must match ^[A-Za-z_][A-Za-z0-9_]*$)")
    auth_provider = _req_str(summary.auth_provider, "Summary", "auth_provider", strip=True)
    if auth_provider and not _AUTH_PROVIDER_RE.fullmatch(auth_provider):
        raise ValueError(f"Summary invalid auth_provider '{auth_provider}' (must match ^[A-Za-z0-9_.-]{{1,64}}$)")
    max_turns = summary.max_turns
    if isinstance(max_turns, bool) or not isinstance(max_turns, int) or not (1 <= max_turns <= 10):
        raise ValueError("Summary 'max_turns' must be an integer between 1 and 10")
    timeout_sec = summary.timeout_sec
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, int) or not (5 <= timeout_sec <= 120):
        raise ValueError("Summary 'timeout_sec' must be an integer between 5 and 120")
    return SummaryConfig(
        enabled=enabled,
        background_journal=background_journal,
        api_url=api_url,
        model=model,
        api_key_file=api_key_file,
        api_key_env=api_key_env,
        auth_provider=auth_provider,
        max_turns=max_turns,
        timeout_sec=timeout_sec,
    )


def summary_from_dict(data: dict[str, Any], *, base: SummaryConfig | None = None) -> SummaryConfig:
    """Parse and validate a SummaryConfig from a mapping (optionally merging onto base)."""
    return _section_from_dict(SummaryConfig, validate_summary_config, data, base, "summary")


def summary_to_dict(summary: SummaryConfig) -> dict[str, Any]:
    """Serialize a validated SummaryConfig to a JSON-safe dictionary."""
    return asdict(validate_summary_config(summary))


def resolve_summary_api_key(
    summary: SummaryConfig,
    *,
    auth_json_path: Path | None = None,
) -> tuple[str, str]:
    """Resolve the summary LLM API key and status ('loaded', 'missing', or 'unconfigured')."""
    key_file = (summary.api_key_file or "").strip()
    if key_file:
        try:
            token = read_token(key_file)
            return (token, "loaded") if token else ("", "missing")
        except (FileNotFoundError, ValueError, OSError, UnicodeDecodeError):
            return ("", "missing")

    key_env = (summary.api_key_env or "").strip()
    if key_env:
        val = os.environ.get(key_env, "").strip()
        return (val, "loaded") if val else ("", "missing")

    provider = (summary.auth_provider or "").strip()
    if provider:
        path = (auth_json_path if auth_json_path is not None else Path("~/.pi/agent/auth.json")).expanduser()
        try:
            if not path.is_file():
                return ("", "missing")
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return ("", "missing")
            entry = raw.get(provider)
            if not isinstance(entry, dict):
                return ("", "missing")
            key_val = entry.get("key")
            if isinstance(key_val, str) and key_val.strip():
                return (key_val.strip(), "loaded")
            return ("", "missing")
        except (OSError, ValueError, UnicodeDecodeError):
            return ("", "missing")

    return ("", "unconfigured")


@dataclass(frozen=True)
class IntSettingSpec:
    """Declarative specification for an integer runtime setting."""

    name: str
    db_key: str
    default: int
    min_value: int
    max_value: int
    allow_zero: bool = False
    enforce_max_on_db: bool = True
    on_team_config: bool = True

    def validate(self, raw: Any, *, context: str = "http") -> int:
        if isinstance(raw, bool) or not isinstance(raw, int):
            if context == "config":
                raise ValueError(self._config_error())
            raise ValueError(f"{self.name}_must_be_int")
        in_range = (self.allow_zero and raw == 0) or (self.min_value <= raw <= self.max_value)
        if not in_range:
            if context == "config":
                raise ValueError(self._config_error())
            if self.allow_zero and self.min_value > 0:
                raise ValueError(f"{self.name}_must_be_0_or_between_{self.min_value}_and_{self.max_value}")
            raise ValueError(f"{self.name}_must_be_between_{self.min_value}_and_{self.max_value}")
        return raw

    def _config_error(self) -> str:
        if self.allow_zero and self.min_value > 0:
            return f"Config '{self.name}' must be 0 or an integer between {self.min_value} and {self.max_value}"
        return f"Config '{self.name}' must be an integer between {self.min_value} and {self.max_value}"

    def parse_db(self, raw: str | None, *, fallback: int | None = None) -> int:
        fb = self.default if fallback is None else fallback
        if raw is None:
            return fb
        try:
            val = int(str(raw).strip())
        except ValueError:
            return fb
        if self.allow_zero and val == 0:
            return 0
        if val >= self.min_value and (not self.enforce_max_on_db or val <= self.max_value):
            return val
        return fb

    def serialize_db(self, value: int) -> str:
        return str(value)


@dataclass(frozen=True)
class BoolSettingSpec:
    """Declarative specification for a boolean runtime setting."""

    name: str
    db_key: str
    default: bool
    on_team_config: bool = True

    def validate(self, raw: Any, *, context: str = "http") -> bool:
        if context == "config":
            if not isinstance(raw, bool):
                raise ValueError(f"Config '{self.name}' must be a boolean")
            return raw
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int) and raw in (0, 1):
            return bool(raw)
        raise ValueError(f"{self.name}_must_be_bool")

    def parse_db(self, raw: str | None) -> bool:
        if raw is None:
            return self.default
        return str(raw).strip().lower() in ("1", "true", "yes", "on")

    def serialize_db(self, value: bool) -> str:
        return "1" if value else "0"


@dataclass(frozen=True)
class JsonObjectSettingSpec:
    """Declarative specification for a JSON-object runtime setting."""

    name: str
    db_key: str
    kind: str  # "shepherd" | "str_map"
    on_team_config: bool = True

    def default_value(self) -> dict[str, Any]:
        if self.kind == "shepherd":
            return shepherd_to_dict(ShepherdConfig())
        return {}

    def parse_db(self, raw: str | None) -> dict[str, Any]:
        if raw is not None:
            try:
                parsed = json.loads(str(raw))
                if isinstance(parsed, dict):
                    if self.kind == "shepherd":
                        return shepherd_to_dict(shepherd_from_dict(parsed))
                    return {
                        str(k): str(v)
                        for k, v in parsed.items()
                        if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                    }
            except (ValueError, TypeError):
                pass
        return self.default_value()


RuntimeSettingSpec = IntSettingSpec | BoolSettingSpec | JsonObjectSettingSpec

RUNTIME_SETTINGS_SCHEMA: tuple[RuntimeSettingSpec, ...] = (
    IntSettingSpec("max_concurrent_runs", "max_concurrent_runs", 8, 1, 64, enforce_max_on_db=False),
    IntSettingSpec("idle_watchdog_sec", "idle_watchdog_sec", 60, 0, 3600),
    IntSettingSpec("working_watchdog_sec", "working_watchdog_sec", 1800, 0, 86400),
    IntSettingSpec("lead_working_watchdog_sec", "lead_working_watchdog_sec", 14400, 0, 86400),
    IntSettingSpec("loop_watchdog_count", "loop_watchdog_count", 5, 2, 100, allow_zero=True),
    IntSettingSpec("lead_loop_watchdog_count", "lead_loop_watchdog_count", 0, 2, 500, allow_zero=True),
    IntSettingSpec("bead_lease_sec", "bead_lease_sec", 300, 10, 86400, allow_zero=True),
    IntSettingSpec("breaker_interrupt_sec", "breaker_interrupt_sec", 0, 10, 86400, allow_zero=True),
    IntSettingSpec("breaker_release_sec", "breaker_release_sec", 0, 10, 86400, allow_zero=True),
    IntSettingSpec("stall_watchdog_sec", "stall_watchdog_sec", 300, 10, 86400, allow_zero=True),
    BoolSettingSpec("stall_auto_interrupt", "stall_auto_interrupt", False),
    BoolSettingSpec("batch_watchdog_reports", "batch_watchdog_reports", False, on_team_config=False),
    BoolSettingSpec("lead_bead_notices", "lead_bead_notices", True, on_team_config=False),
    IntSettingSpec("triage_escalate_after_sec", "triage_escalate_after_sec", 1800, 0, 86400, on_team_config=False),
    JsonObjectSettingSpec("shepherd", "shepherd_json", "shepherd"),
    JsonObjectSettingSpec("repo_verify_cmds", "repo_verify_cmds_json", "str_map", on_team_config=False),
    JsonObjectSettingSpec("repo_main_branches", "repo_main_branches_json", "str_map"),
)


@dataclass(frozen=True)
class RuntimeSettings:
    """Typed snapshot of all hub runtime settings stored in `hub_settings`."""

    max_concurrent_runs: int = 8
    idle_watchdog_sec: int = 60
    working_watchdog_sec: int = 1800
    lead_working_watchdog_sec: int = 14400
    loop_watchdog_count: int = 5
    lead_loop_watchdog_count: int = 0
    bead_lease_sec: int = 300
    breaker_interrupt_sec: int = 0
    breaker_release_sec: int = 0
    stall_watchdog_sec: int = 300
    stall_auto_interrupt: bool = False
    batch_watchdog_reports: bool = False
    lead_bead_notices: bool = True
    triage_escalate_after_sec: int = 1800
    shepherd: dict[str, Any] = field(default_factory=lambda: shepherd_to_dict(ShepherdConfig()))
    repo_verify_cmds: dict[str, str] = field(default_factory=dict)
    repo_main_branches: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            spec.name: dict(getattr(self, spec.name))
            if isinstance(spec, JsonObjectSettingSpec)
            else getattr(self, spec.name)
            for spec in RUNTIME_SETTINGS_SCHEMA
        }


def parse_runtime_settings_rows(
    rows: Mapping[str, str],
    *,
    max_concurrent_runs_default: int = 8,
) -> RuntimeSettings:
    """Parse raw `hub_settings` key/value rows into a typed RuntimeSettings."""
    values: dict[str, Any] = {}
    for spec in RUNTIME_SETTINGS_SCHEMA:
        raw = rows.get(spec.db_key)
        if isinstance(spec, IntSettingSpec):
            fallback = max_concurrent_runs_default if spec.name == "max_concurrent_runs" else spec.default
            values[spec.name] = spec.parse_db(raw, fallback=fallback)
        else:
            values[spec.name] = spec.parse_db(raw)
    return RuntimeSettings(**values)


def validate_runtime_settings_patch(
    body: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, dict[str, Any] | None]]:
    """Validate a PATCH/POST /settings body against RUNTIME_SETTINGS_SCHEMA."""
    scalar_updates: dict[str, str] = {}
    object_updates: dict[str, dict[str, Any] | None] = {
        spec.name: None for spec in RUNTIME_SETTINGS_SCHEMA if isinstance(spec, JsonObjectSettingSpec)
    }
    for spec in RUNTIME_SETTINGS_SCHEMA:
        if isinstance(spec, JsonObjectSettingSpec):
            raw = body.get(spec.name)
            if raw is not None:
                if not isinstance(raw, dict):
                    raise ValueError(f"{spec.name}_must_be_object")
                object_updates[spec.name] = raw
        elif spec.name in body:
            clean_val = spec.validate(body[spec.name], context="http")
            scalar_updates[spec.db_key] = spec.serialize_db(clean_val)  # type: ignore[arg-type]
    return scalar_updates, object_updates


_TEAM_URL_FIELDS: tuple[str, ...] = ("bd_url", "hub_url")
_TEAM_STR_FIELDS: tuple[str, ...] = (
    "bd_token_file",
    "hub_token_file",
    "default_machine",
    "hub_machine",
    "worktree_root",
    "default_repo",
    "agents_dir",
    "teams_dir",
    "runbooks_dir",
    "db_path",
)
_TEAM_STR_MAP_FIELDS: tuple[tuple[str, str], ...] = (
    ("worktree_roots", "machine names to paths"),
    ("repos", "names to paths"),
    ("repo_main_branches", "repo paths to branch names"),
)
_TEAM_SCALAR_RUNTIME_SPECS: tuple[IntSettingSpec | BoolSettingSpec, ...] = tuple(
    spec
    for spec in RUNTIME_SETTINGS_SCHEMA
    if isinstance(spec, (IntSettingSpec, BoolSettingSpec)) and spec.on_team_config
)
_TEAM_EXTRA_BOOL_FIELDS: tuple[str, ...] = ("enforce_capability_groups",)


@dataclass
class TeamConfig:
    """Client/hub configuration.

    `default_machine` is an input launch-policy default evaluated in the
    invoking client's identity context. `hub_machine` is retained only as
    legacy display/configuration metadata; `team-hub` discovers its own
    execution core ID from local `hc server status --json`.
    """

    bd_url: str = "http://127.0.0.1:8420"
    hub_url: str = "http://127.0.0.1:8421"
    bd_token_file: str = "~/.config/herdr-team/bd-token"
    hub_token_file: str = "~/.config/herdr-team/hub-token"
    default_machine: str = "local"
    hub_machine: str = "local"
    worktree_root: str = "~/.herdr/worktrees"
    worktree_roots: dict[str, str] = field(default_factory=dict)
    default_repo: str = ""
    repos: dict[str, str] = field(default_factory=dict)
    repo_main_branches: dict[str, str] = field(default_factory=dict)
    agents_dir: str = "~/.config/herdr-team/agents"
    teams_dir: str = "~/.config/herdr-team/teams"
    runbooks_dir: str = "~/.config/herdr-team/runbooks"
    db_path: str = "~/.local/state/herdr-team/hub.db"
    max_concurrent_runs: int = 8
    idle_watchdog_sec: int = 60
    working_watchdog_sec: int = 1800
    lead_working_watchdog_sec: int = 14400
    loop_watchdog_count: int = 5
    lead_loop_watchdog_count: int = 0
    bead_lease_sec: int = 300
    breaker_interrupt_sec: int = 0
    breaker_release_sec: int = 0
    stall_watchdog_sec: int = 300
    stall_auto_interrupt: bool = False
    enforce_capability_groups: bool = False
    shepherd: ShepherdConfig = field(default_factory=ShepherdConfig)
    summary: SummaryConfig = field(default_factory=SummaryConfig)

    def resolve_repo(
        self,
        repo: str | None = None,
        machine: str | None = None,
        *,
        aliases: tuple[str, ...] = (),
    ) -> str:
        """Resolve a repo alias, machine key, or explicit path."""
        if repo:
            return self.repos.get(repo, repo)
        for key in (machine, *aliases):
            if key and key in self.repos:
                return self.repos[key]
        return self.default_repo

    def resolve_worktree_root(
        self,
        machine: str | None = None,
        *,
        aliases: tuple[str, ...] = (),
    ) -> str:
        """Resolve per-machine worktree root with safe macOS local fallback."""
        keys = [k for k in (machine, *aliases) if k]
        for key in keys:
            if key in self.worktree_roots:
                raw = self.worktree_roots[key]
                is_loc = key == "local" or ("local" in keys and key == machine)
                return os.path.abspath(os.path.expanduser(raw)) if is_loc else raw
        is_local = not keys or "local" in keys
        if is_local and sys.platform == "darwin" and self.worktree_root.startswith("/home/"):
            return str(Path.home() / ".herdr" / "worktrees")
        if is_local:
            return os.path.abspath(os.path.expanduser(self.worktree_root))
        return self.worktree_root


def effective_summary_model(cfg: TeamConfig) -> str:
    """Return the effective summary model, inheriting shepherd.model when summary.model is blank."""
    return cfg.summary.model.strip() or cfg.shepherd.model.strip() or "inception/mercury-3"


def read_token(path: str | Path) -> str:
    """Read a Bearer token from disk without logging or echoing its value."""
    expanded = Path(path).expanduser()
    if not expanded.is_file():
        raise FileNotFoundError(f"Token file not found: {expanded}")
    token = expanded.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError(f"Token file is empty: {expanded}")
    return token


def _validate_str_map(raw: Any, field_name: str, desc: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"Config '{field_name}' must be a table mapping {desc}")
    clean: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Config '{field_name}' keys and values must be non-empty strings")
        clean[k.strip()] = v.strip()
    return clean


def validate_team_config(cfg: TeamConfig) -> TeamConfig:
    """Validate TeamConfig fields and return a normalized copy."""
    if not isinstance(cfg, TeamConfig):
        raise ValueError("Config must be a TeamConfig")

    validated: dict[str, Any] = {}
    for name in _TEAM_URL_FIELDS:
        validated[name] = _validate_http_url(getattr(cfg, name))
    for name in _TEAM_STR_FIELDS:
        val = getattr(cfg, name)
        if not isinstance(val, str):
            raise ValueError(f"Config '{name}' must be a string")
        validated[name] = val
    for spec in _TEAM_SCALAR_RUNTIME_SPECS:
        validated[spec.name] = spec.validate(getattr(cfg, spec.name), context="config")
    for name in _TEAM_EXTRA_BOOL_FIELDS:
        val = getattr(cfg, name)
        if not isinstance(val, bool):
            raise ValueError(f"Config '{name}' must be a boolean")
        validated[name] = val
    for name, desc in _TEAM_STR_MAP_FIELDS:
        validated[name] = _validate_str_map(getattr(cfg, name), name, desc)
    validated["shepherd"] = validate_shepherd_config(cfg.shepherd)
    validated["summary"] = validate_summary_config(cfg.summary)
    return TeamConfig(**validated)


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise FileParseError(f"{path}: invalid TOML config: {exc}", path=path) from exc
    if not isinstance(data, dict):
        raise FileParseError(f"{path}: invalid TOML config structure", path=path)
    return data


def apply_env_overrides(cfg: TeamConfig) -> TeamConfig:
    """Return a validated copy of `cfg` with `HERDR_TEAM_*` environment overlays applied."""
    out = replace(
        cfg,
        **{name: dict(getattr(cfg, name)) for name, _ in _TEAM_STR_MAP_FIELDS},
        shepherd=replace(cfg.shepherd),
        summary=replace(cfg.summary),
    )
    env_str_fields = (
        ("HERDR_TEAM_BD_URL", "bd_url"),
        ("HERDR_TEAM_HUB_URL", "hub_url"),
        ("HERDR_TEAM_BD_TOKEN_FILE", "bd_token_file"),
        ("HERDR_TEAM_HUB_TOKEN_FILE", "hub_token_file"),
        ("HERDR_TEAM_DEFAULT_MACHINE", "default_machine"),
        ("HERDR_TEAM_HUB_MACHINE", "hub_machine"),
        ("HERDR_TEAM_AGENTS_DIR", "agents_dir"),
        ("HERDR_TEAM_TEAMS_DIR", "teams_dir"),
        ("HERDR_TEAM_RUNBOOKS_DIR", "runbooks_dir"),
        ("HERDR_TEAM_DB_PATH", "db_path"),
    )
    for env_key, attr in env_str_fields:
        val = os.environ.get(env_key)
        if val is not None and val != "":
            setattr(out, attr, val)

    summary_env_fields = (
        ("HERDR_TEAM_SUMMARY_API_URL", "api_url"),
        ("HERDR_TEAM_SUMMARY_MODEL", "model"),
        ("HERDR_TEAM_SUMMARY_API_KEY_FILE", "api_key_file"),
        ("HERDR_TEAM_SUMMARY_API_KEY_ENV", "api_key_env"),
        ("HERDR_TEAM_SUMMARY_AUTH_PROVIDER", "auth_provider"),
    )
    for env_key, attr in summary_env_fields:
        val = os.environ.get(env_key)
        if val is not None and val != "":
            setattr(out.summary, attr, val)

    raw_bg = os.environ.get("HERDR_TEAM_SUMMARY_BACKGROUND_JOURNAL")
    if raw_bg is not None and raw_bg.strip() != "":
        norm_bg = raw_bg.strip().lower()
        if norm_bg in ("1", "true", "yes", "on"):
            out.summary.background_journal = True
        elif norm_bg in ("0", "false", "no", "off"):
            out.summary.background_journal = False
        else:
            raise ValueError(f"HERDR_TEAM_SUMMARY_BACKGROUND_JOURNAL must be true/false (got {raw_bg!r})")

    return validate_team_config(out)


def load_config(path: str | Path | None = None, *, apply_env: bool = True) -> TeamConfig:
    """Load TeamConfig from TOML file (if present) and optionally apply env overrides."""
    cfg_raw_path = path if path is not None else os.environ.get("HERDR_TEAM_CONFIG", DEFAULT_CONFIG_PATH)
    cfg_path = Path(cfg_raw_path).expanduser()
    data = _load_toml(cfg_path)

    try:
        raw_kwargs: dict[str, Any] = {}
        for name, desc in _TEAM_STR_MAP_FIELDS:
            raw_map = data.get(name, {})
            if not isinstance(raw_map, dict):
                raise ValueError(f"Config '{name}' must be a table mapping {desc}")
            raw_kwargs[name] = raw_map
        for name in (*_TEAM_URL_FIELDS, *_TEAM_STR_FIELDS, *_TEAM_EXTRA_BOOL_FIELDS):
            raw_kwargs[name] = data.get(name, getattr(TeamConfig, name))
        for spec in _TEAM_SCALAR_RUNTIME_SPECS:
            raw_kwargs[spec.name] = data.get(spec.name, spec.default)

        shepherd_raw = data.get("shepherd")
        raw_kwargs["shepherd"] = ShepherdConfig() if shepherd_raw is None else shepherd_from_dict(shepherd_raw)

        summary_raw = data.get("summary")
        raw_kwargs["summary"] = SummaryConfig() if summary_raw is None else summary_from_dict(summary_raw)

        file_cfg = validate_team_config(TeamConfig(**raw_kwargs))
    except ValueError as exc:
        if isinstance(exc, FileParseError):
            raise
        if cfg_path.is_file():
            raise FileParseError(f"{cfg_path}: {exc}", path=cfg_path) from exc
        raise

    return apply_env_overrides(file_cfg) if apply_env else file_cfg


def _toml_str(s: str) -> str:
    """Format a Python string as a valid TOML 1.0 basic string."""
    if not isinstance(s, str):
        raise ValueError("TOML string value must be str")
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        elif 0xD800 <= code <= 0xDFFF:
            out.append("\\ufffd")
        elif code > 0xFFFF:
            out.append(f"\\U{code:08x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_key(key: str) -> str:
    if _BARE_KEY_RE.fullmatch(key):
        return key
    return _toml_str(key)


def _validate_http_url(url: str) -> str:
    """Validate an http:// or https:// URL with a non-empty host."""
    if not isinstance(url, str):
        raise ValueError("URL must be a string")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL must be non-empty")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid URL '{url}': whitespace is not allowed")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid HTTP(S) URL '{url}': expected http:// or https:// with host")
    return cleaned


def _token_is_loaded(path: str | Path) -> bool:
    try:
        expanded = Path(path).expanduser()
        if not expanded.is_file():
            return False
        return bool(expanded.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return False


def config_to_dict(cfg: TeamConfig, *, include_token_status: bool = True) -> dict[str, Any]:
    """Serialize TeamConfig to a JSON-safe dictionary without exposing raw secrets."""
    summary_dict = summary_to_dict(cfg.summary)
    if include_token_status:
        _, key_status = resolve_summary_api_key(cfg.summary)
        summary_dict["api_key_status"] = key_status
    out: dict[str, Any] = {}
    for name in (*_TEAM_URL_FIELDS, *_TEAM_STR_FIELDS):
        out[name] = getattr(cfg, name)
    for name, _ in _TEAM_STR_MAP_FIELDS:
        out[name] = dict(getattr(cfg, name))
    for spec in _TEAM_SCALAR_RUNTIME_SPECS:
        val = getattr(cfg, spec.name)
        out[spec.name] = bool(val) if isinstance(spec, BoolSettingSpec) else val
    for name in _TEAM_EXTRA_BOOL_FIELDS:
        out[name] = bool(getattr(cfg, name))
    out["shepherd"] = shepherd_to_dict(cfg.shepherd)
    out["summary"] = summary_dict
    if include_token_status:
        out["bd_token_loaded"] = _token_is_loaded(cfg.bd_token_file)
        out["hub_token_loaded"] = _token_is_loaded(cfg.hub_token_file)
    return out


def _toml_assign(key: str, val: Any, *, raw_key: bool = False) -> str:
    rendered_key = key if raw_key else _toml_key(key)
    if isinstance(val, bool):
        return f"{rendered_key} = {'true' if val else 'false'}"
    if isinstance(val, int):
        return f"{rendered_key} = {val}"
    return f"{rendered_key} = {_toml_str(str(val))}"


def save_config(cfg: TeamConfig, path: str | Path | None = None) -> Path:
    """Validate, serialize, and atomically write TeamConfig to TOML."""
    clean = validate_team_config(cfg)
    scalar_names = (
        *_TEAM_URL_FIELDS,
        *_TEAM_STR_FIELDS,
        *(s.name for s in _TEAM_SCALAR_RUNTIME_SPECS),
        *_TEAM_EXTRA_BOOL_FIELDS,
    )
    lines = [_toml_assign(name, getattr(clean, name), raw_key=True) for name in scalar_names]

    for sec_name, sec_obj in (("shepherd", clean.shepherd), ("summary", clean.summary)):
        lines.extend(["", f"[{sec_name}]"])
        for f in fields(sec_obj):
            lines.append(_toml_assign(f.name, getattr(sec_obj, f.name), raw_key=True))

    for name, _ in _TEAM_STR_MAP_FIELDS:
        mapping = getattr(clean, name)
        if mapping:
            lines.extend(["", f"[{name}]"])
            for k in sorted(mapping):
                lines.append(_toml_assign(k, mapping[k]))

    text = "\n".join(lines) + "\n"
    tomllib.loads(text)

    cfg_raw_path = path if path is not None else os.environ.get("HERDR_TEAM_CONFIG", DEFAULT_CONFIG_PATH)
    dest = Path(cfg_raw_path).expanduser()
    return atomic_write_text(dest, text, prefix=".config-", suffix=".toml.tmp", fsync=True)
