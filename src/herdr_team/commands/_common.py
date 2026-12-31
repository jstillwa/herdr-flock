"""Shared CLI utilities and execution context helpers."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, AgentProfile
from herdr_team.beads import BeadsHttpClient
from herdr_team.config import DEFAULT_CONFIG_PATH, TeamConfig, read_token, resolve_token_path
from herdr_team.core import MAX_QUESTION_CHARS
from herdr_team.core.errors import CliError
from herdr_team.core.stage_labels import (
    ALL_STAGE_LABELS,
    LEGACY_STAGE_LABELS,
    STAGE_FAILED,
    STAGE_NEEDS_HUMAN,
    STAGE_REVIEW,
    WORKFLOW_LABELS,
    _collect_stage_labels,
    _strip_stage_labels,
    is_reserved_stage_label,
)
from herdr_team.herdr import HcRunner, describe_command, format_timeout_error, hc_get, hc_ls
from herdr_team.hub_client import HubClient
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityContext,
    IdentityError,
    format_canonical_terminal,
    is_canonical_terminal,
    parse_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex

STATE_PROMPT_CHAR_LIMIT = ROLE_MEMORY_CHAR_LIMIT


def timeout_to_cli_error(
    exc: subprocess.TimeoutExpired,
    *,
    cmd: Sequence[str] | None = None,
    timeout: float | None = None,
) -> CliError:
    """Convert a subprocess.TimeoutExpired into a CliError naming the command."""
    raw_cmd = (
        [str(x) for x in cmd]
        if cmd is not None
        else ([str(x) for x in exc.cmd] if isinstance(exc.cmd, (list, tuple)) else [str(exc.cmd)])
    )
    cmd_name = describe_command(raw_cmd)
    eff_timeout = timeout if timeout is not None else exc.timeout
    detail = format_timeout_error(exc, cmd=raw_cmd, timeout=eff_timeout)
    payload: dict[str, Any] = {
        "error": "timeout",
        "command": cmd_name,
        "detail": detail,
    }
    if eff_timeout is not None:
        payload["timeout_sec"] = eff_timeout
    return CliError(detail, payload=payload, exit_code=1)


@dataclass
class CliContext:
    """Dependency-injection context passed from main() to command handlers."""

    cfg: TeamConfig
    file_cfg: TeamConfig | None = None
    hub_client: HubClient | None = None
    bd_client: BeadsHttpClient | None = None
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    agent_dirs: list[str | Path] | None = None
    team_dirs: list[str | Path] | None = None
    runbook_dirs: list[str | Path] | None = None
    config_path: str | Path | None = None


def _agent_search_dirs(cfg: TeamConfig, override: list[str | Path] | None = None) -> list[str | Path]:
    if override is not None:
        return list(override)
    return [Path("agents"), Path(cfg.agents_dir).expanduser()]


def _team_search_dirs(cfg: TeamConfig, override: list[str | Path] | None = None) -> list[str | Path]:
    if override is not None:
        return list(override)
    return [Path("teams"), Path(cfg.teams_dir).expanduser()]


def _runbook_search_dirs(cfg: TeamConfig, override: list[str | Path] | None = None) -> list[str | Path]:
    if override is not None:
        return list(override)
    from herdr_team.runbooks import builtin_runbooks_dir

    return [Path("runbooks"), Path(cfg.runbooks_dir).expanduser(), builtin_runbooks_dir()]


def _make_bd_client(cfg: TeamConfig) -> BeadsHttpClient:
    token: str | None = None
    token_path = resolve_token_path(cfg.bd_token_file)
    if token_path.is_file():
        token = read_token(token_path)
    return BeadsHttpClient(cfg.bd_url, token=token, actor="team-cli")


def _make_hub_client(cfg: TeamConfig, *, timeout: float = 15.0) -> HubClient:
    token = read_token(cfg.hub_token_file)
    return HubClient(cfg.hub_url, token=token, timeout=timeout)


@contextmanager
def open_hub_client(
    cfg: TeamConfig,
    hub_client: HubClient | None = None,
    *,
    timeout: float = 15.0,
) -> Iterator[HubClient]:
    eff = hub_client or _make_hub_client(cfg, timeout=timeout)
    try:
        yield eff
    finally:
        if hub_client is None:
            eff.close()


@contextmanager
def open_bd_client(
    cfg: TeamConfig,
    bd_client: BeadsHttpClient | None = None,
) -> Iterator[BeadsHttpClient]:
    eff = bd_client or _make_bd_client(cfg)
    try:
        yield eff
    finally:
        if bd_client is None:
            eff.close()


def _print_output(data: Any, as_json: bool, text_fn: Callable[[Any], str] | None = None) -> None:
    if as_json or text_fn is None:
        print(json.dumps(data, indent=2))
    else:
        print(text_fn(data))


def _resolve_config_path(path: str | Path | None = None) -> Path:
    raw = path if path is not None else os.environ.get("HERDR_TEAM_CONFIG", DEFAULT_CONFIG_PATH)
    return Path(raw).expanduser()


def _parse_kv_assignment(spec: str, flag_name: str) -> tuple[str, str]:
    if "=" not in spec:
        raise CliError(
            f"Invalid {flag_name} '{spec}' (expected KEY=VALUE)",
            payload={"error": "invalid_assignment", "flag": flag_name, "value": spec},
        )
    key, val = spec.split("=", 1)
    key = key.strip()
    val = val.strip()
    if not key or not val:
        raise CliError(
            f"Invalid {flag_name} '{spec}' (key and value must be non-empty)",
            payload={"error": "invalid_assignment", "flag": flag_name, "value": spec},
        )
    return key, val


def _resolve_machine_label(
    explicit_on: str | None,
    profile: AgentProfile | None,
    cfg: TeamConfig,
) -> str:
    raw = explicit_on or (profile.default_machine if profile else None) or cfg.default_machine or "local"
    return "local" if raw in ("", "local") else raw


def _run_matches_bead(run: dict[str, Any] | None, bead_id: str | None) -> bool:
    """Return True if `run` is bound to the non-empty `bead_id`."""
    if run is None:
        return False
    clean_bead = (bead_id or "").strip()
    if not clean_bead:
        return False
    return str(run.get("bead_id") or "").strip() == clean_bead


def _resolve_active_run(
    hub_client: HubClient,
    *,
    run_id: str | None = None,
    bead_id: str | None = None,
    require_bead_match: bool = False,
) -> dict[str, Any] | None:
    clean_bead = (bead_id or "").strip()
    if run_id:
        run = hub_client.get_run(run_id)
        if require_bead_match and not _run_matches_bead(run, clean_bead):
            run_bead = str(run.get("bead_id") or "").strip()
            raise CliError(
                f"Run '{run_id}' belongs to bead '{run_bead or '(none)'}', not '{clean_bead}'",
                payload={
                    "error": "run_bead_mismatch",
                    "run_id": str(run.get("id") or run_id),
                    "run_bead_id": run_bead,
                    "bead_id": clean_bead,
                },
            )
        return run
    if clean_bead:
        runs = [r for r in hub_client.list_runs(bead_id=clean_bead, limit=20) if _run_matches_bead(r, clean_bead)]
        for r in runs:
            if r.get("status") in ("starting", "running"):
                return r
        return runs[0] if runs else None
    return None


def _resolve_message_metadata(
    hub_client: HubClient,
    *,
    from_addr: str,
    to_addr: str,
    run: dict[str, Any] | None = None,
    bead_id: str = "",
    project: str = "",
    identity_ctx: IdentityContext | None = None,
) -> dict[str, str]:
    clean_from = (from_addr or "").strip()
    clean_to = (to_addr or "").strip()
    env_agent = os.environ.get("TEAM_AGENT_NAME", "").strip()
    env_term = os.environ.get("HC_TERMINAL_ID", "").strip()
    env_project = os.environ.get("TEAM_PROJECT", "").strip()

    active_runs: list[dict[str, Any]] = []
    try:
        active_runs = hub_client.list_runs(status="running", limit=200) + hub_client.list_runs(
            status="starting", limit=200
        )
    except Exception:
        active_runs = []

    idx = TerminalIndex.from_snapshot(
        {"local_machine": identity_ctx.own_machine if identity_ctx else "local"},
        active_runs=active_runs,
        identity_ctx=identity_ctx,
    )
    from_run = idx.match_run(clean_from, runs=active_runs)
    to_run = idx.match_run(clean_to, runs=active_runs)
    if to_run is None and run is not None and idx.match_run(clean_to, runs=[run]) is not None:
        to_run = run

    norm_env_term = env_term
    if identity_ctx is not None and env_term:
        try:
            norm_env_term = identity_ctx.normalize_terminal(env_term)
        except Exception:
            norm_env_term = env_term

    if clean_from == "human":
        from_agent = "human"
    elif from_run is not None and from_run.get("agent"):
        from_agent = str(from_run["agent"]).strip()
    elif env_agent and (not env_term or clean_from in (env_term, norm_env_term)):
        from_agent = env_agent
    elif run is not None and idx.match_run(clean_from, runs=[run]) is not None:
        from_agent = str(run.get("agent") or "").strip()
    else:
        from_agent = ""

    if clean_to == "human":
        to_agent = "human"
    elif to_run is not None and to_run.get("agent"):
        to_agent = str(to_run["agent"]).strip()
    else:
        to_agent = ""

    normalized_to_addr = clean_to
    if (
        clean_to
        and clean_to != "human"
        and not is_canonical_terminal(clean_to)
        and "/" not in clean_to
        and to_run is not None
    ):
        r_term = str(to_run.get("terminal") or "").strip()
        r_mach = str(to_run.get("machine") or "").strip()
        if "/" in r_term:
            normalized_to_addr = r_term
        elif r_mach and r_mach != "local":
            normalized_to_addr = f"{r_mach}/{clean_to}"

    resolved_project = (
        (project or "").strip()
        or str((run or {}).get("project") or "").strip()
        or str((to_run or {}).get("project") or "").strip()
        or str((from_run or {}).get("project") or "").strip()
        or env_project
    )
    return {
        "from_agent": from_agent,
        "to_agent": to_agent,
        "to_addr": normalized_to_addr,
        "project": resolved_project,
    }


@dataclass
class CallerTerminalContext:
    """Caller terminal metadata and matched active run resolved from hc + hub."""

    index: TerminalIndex | None = None
    run: dict[str, Any] | None = None
    caller_parent: str = ""
    caller_project: str = ""
    caller_agent: str = ""
    caller_cwd: str = ""


def _normalize_caller_parent(
    raw_parent: str,
    *,
    sender_canon: str,
    caller_ctx: IdentityContext,
    index: TerminalIndex | None,
) -> str:
    clean = (raw_parent or "").strip()
    if not clean:
        return ""
    if clean == HUMAN_SENTINEL:
        return HUMAN_SENTINEL
    if is_canonical_terminal(clean) or "/" in clean:
        try:
            return caller_ctx.normalize_terminal(clean)
        except IdentityError:
            return ""
    try:
        sender_mach, _ = parse_canonical_terminal(sender_canon)
    except IdentityError:
        sender_mach = caller_ctx.own_machine
    if sender_mach != caller_ctx.own_machine:
        cand = format_canonical_terminal(sender_mach, clean)
        if index is not None and index.match_all(cand, live_only=True, allow_name=False):
            return cand
    try:
        return caller_ctx.normalize_terminal(clean)
    except IdentityError:
        return ""


def _resolve_caller_terminal_context(
    *,
    sender: str,
    hub_client: HubClient,
    caller_ctx: IdentityContext,
    hc_runner: HcRunner | None = None,
    hub_machine: str = "",
    index: TerminalIndex | None = None,
) -> CallerTerminalContext:
    """Resolve caller terminal run, labels (`team.parent`/`project`/`run`), and cwd."""
    eff_index = index
    if eff_index is None:
        try:
            snapshot = hc_ls(all_terminals=True, runner=hc_runner)
        except Exception:
            snapshot = None
        if snapshot is not None:
            eff_index = TerminalIndex.from_snapshot(
                snapshot,
                local_machine_hint=hub_machine,
                hub_machine=hub_machine,
                identity_ctx=caller_ctx,
            )

    active_runs: list[dict[str, Any]] = []
    if eff_index is not None:
        active_runs = eff_index._ensure_active_runs(hub_client)
    else:
        try:
            active_runs = list(
                hub_client.list_runs(status="running", limit=200) + hub_client.list_runs(status="starting", limit=200)
            )
        except Exception:
            active_runs = []

    caller_term = eff_index.match(sender, live_only=False, allow_name=False) if eff_index is not None else None
    term_detail: dict[str, Any] | None = None
    try:
        routed_sender = caller_ctx.route_for_terminal(sender)
        fetched = hc_get(routed_sender, runner=hc_runner)
        if isinstance(fetched, dict):
            term_detail = fetched
    except Exception:
        term_detail = None

    labels: dict[str, Any] = {}
    if isinstance(caller_term, dict) and isinstance(caller_term.get("labels"), dict):
        labels.update(caller_term["labels"])
    if isinstance(term_detail, dict) and isinstance(term_detail.get("labels"), dict):
        labels.update(term_detail["labels"])

    caller_cwd = str((term_detail or {}).get("cwd") or (caller_term or {}).get("cwd") or "").strip()
    caller_project = str(labels.get("team.project") or "").strip()
    caller_agent = str(labels.get("team.agent") or "").strip()
    label_run_id = str(labels.get("team.run") or "").strip()
    caller_parent = _normalize_caller_parent(
        str(labels.get("team.parent") or ""),
        sender_canon=sender,
        caller_ctx=caller_ctx,
        index=eff_index,
    )

    matched_run: dict[str, Any] | None = None
    if eff_index is not None:
        matched_run = eff_index.match_run(sender, runs=active_runs)
    else:
        matched_run = TerminalIndex.from_snapshot(
            {"local_machine": caller_ctx.own_machine},
            active_runs=active_runs,
            identity_ctx=caller_ctx,
        ).match_run(sender, runs=active_runs)

    if matched_run is None and label_run_id:
        matched_run = next((r for r in active_runs if str(r.get("id") or "").strip() == label_run_id), None)
        if matched_run is None:
            try:
                fetched_run = hub_client.get_run(label_run_id)
                if isinstance(fetched_run, dict):
                    if fetched_run.get("status") in ("starting", "running"):
                        matched_run = fetched_run
                    else:
                        if not caller_parent:
                            caller_parent = _normalize_caller_parent(
                                str(fetched_run.get("lead_addr") or ""),
                                sender_canon=sender,
                                caller_ctx=caller_ctx,
                                index=eff_index,
                            )
                        if not caller_project:
                            caller_project = str(fetched_run.get("project") or "").strip()
                        if not caller_agent:
                            caller_agent = str(fetched_run.get("agent") or "").strip()
            except Exception:
                matched_run = None

    return CallerTerminalContext(
        index=eff_index,
        run=matched_run,
        caller_parent=caller_parent,
        caller_project=caller_project,
        caller_agent=caller_agent,
        caller_cwd=caller_cwd,
    )


def _extract_project_from_labels(labels: Iterable[str]) -> str:
    for raw_label in labels:
        label = str(raw_label or "").strip()
        if label.startswith("project:"):
            project = label.split(":", 1)[1].strip()
            if project:
                return project
    return ""


__all__ = [
    "ALL_STAGE_LABELS",
    "LEGACY_STAGE_LABELS",
    "MAX_QUESTION_CHARS",
    "STAGE_FAILED",
    "STAGE_NEEDS_HUMAN",
    "STAGE_REVIEW",
    "STATE_PROMPT_CHAR_LIMIT",
    "WORKFLOW_LABELS",
    "CallerTerminalContext",
    "CliContext",
    "CliError",
    "_agent_search_dirs",
    "_collect_stage_labels",
    "_extract_project_from_labels",
    "_make_bd_client",
    "_make_hub_client",
    "_parse_kv_assignment",
    "_print_output",
    "_resolve_active_run",
    "_resolve_caller_terminal_context",
    "_resolve_config_path",
    "_resolve_machine_label",
    "_resolve_message_metadata",
    "_run_matches_bead",
    "_runbook_search_dirs",
    "_strip_stage_labels",
    "_team_search_dirs",
    "is_reserved_stage_label",
    "open_bd_client",
    "open_hub_client",
    "timeout_to_cli_error",
]
