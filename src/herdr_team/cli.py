"""`team` CLI facade, parser assembly, and command entrypoint."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import yaml

from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, FileParseError
from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.commands import COMMAND_MODULES
from herdr_team.commands._common import (
    MAX_QUESTION_CHARS,
    STATE_PROMPT_CHAR_LIMIT,
    WORKFLOW_LABELS,
    CliContext,
    CliError,
    timeout_to_cli_error,
)
from herdr_team.commands._spawn_prompt import (
    _format_herdr_runtime_override,  # noqa: F401
    _format_lead_instructions,  # noqa: F401
)
from herdr_team.commands.agents import sync_agents
from herdr_team.commands.assign import assign_bead
from herdr_team.commands.clean import clean_all_runs, clean_run
from herdr_team.commands.complete import (
    CompleteRequest,
    complete_bead,
    reconcile_runs,
)
from herdr_team.commands.config import probe_config_health
from herdr_team.commands.doctor import run_doctor
from herdr_team.commands.merge import merge_run
from herdr_team.commands.messaging import (
    _is_queueable_send_error,  # noqa: F401
    _resolve_send_target,  # noqa: F401
    _snapshot_terminal_status,  # noqa: F401
    _target_terminal_status,  # noqa: F401
    answer_question,
    ask_question,
    send_message,
)
from herdr_team.commands.move import (
    MoveRequest,
    ResumeRequest,
    SwapRequest,
    move_agent,
    move_target,
    resume_agent,
    swap_agent,
)
from herdr_team.commands.spawn import SpawnRequest, spawn_worker
from herdr_team.commands.teams import launch_team, sync_teams
from herdr_team.config import TeamConfig, apply_env_overrides, load_config
from herdr_team.core.diag_log import append_jsonl_event, build_diag_record, diag_log_paths
from herdr_team.herdr import HcRunner, HerdrError
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityError
from herdr_team.worktrees import WorktreeError

__all__ = [
    "MAX_QUESTION_CHARS",
    "ROLE_MEMORY_CHAR_LIMIT",
    "STATE_PROMPT_CHAR_LIMIT",
    "WORKFLOW_LABELS",
    "CliContext",
    "CliError",
    "CompleteRequest",
    "HubClient",
    "HubError",
    "MoveRequest",
    "ResumeRequest",
    "SpawnRequest",
    "SwapRequest",
    "answer_question",
    "ask_question",
    "assign_bead",
    "build_parser",
    "clean_all_runs",
    "clean_run",
    "complete_bead",
    "launch_team",
    "main",
    "merge_run",
    "move_agent",
    "move_target",
    "probe_config_health",
    "reconcile_runs",
    "resume_agent",
    "run_doctor",
    "send_message",
    "socket",
    "spawn_worker",
    "swap_agent",
    "sync_agents",
    "sync_teams",
]


_CLI_SLOW_MS = 10_000.0
_CLI_LOG_DISABLED: frozenset[str] = frozenset({"", "none", "off", "false", "0"})


def _resolve_cli_log_path(*, injected: bool) -> Path | None:
    env_val = os.environ.get("HERDR_TEAM_CLI_LOG_FILE")
    if env_val is not None:
        clean = env_val.strip()
        return None if clean.lower() in _CLI_LOG_DISABLED else Path(clean).expanduser()
    if injected or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return diag_log_paths()["cli"]


def _cli_command_label(args: argparse.Namespace) -> str:
    cmd = str(getattr(args, "command", "") or "").strip()
    if not cmd:
        return "team"
    sub_attr = f"{cmd.replace('-', '_')}_command"
    sub = str(getattr(args, sub_attr, "") or "").strip()
    return f"team {cmd} {sub}".strip() if sub else f"team {cmd}"


def _record_cli_diag(
    log_path: Path | None,
    *,
    level: str,
    event: str,
    command: str,
    duration_ms: float,
    status: int | None = None,
    error: str = "",
    detail: str = "",
) -> None:
    if log_path is None:
        return
    append_jsonl_event(
        log_path,
        build_diag_record(
            source="cli",
            level=level,
            event=event,
            command=command,
            status=status,
            duration_ms=duration_ms,
            error=error,
            detail=detail,
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="team", description="Herdr Team Manager CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    for mod in COMMAND_MODULES:
        mod.register(sub)
    return parser


def _handle_cli_exception(
    exc: Exception,
    *,
    as_json: bool,
    log_path: Path | None,
    command: str,
    duration_ms: float,
) -> int:
    stream = sys.stdout if as_json else sys.stderr
    payload: dict[str, Any]
    exit_code = 1
    status: int | None = 1
    err_kind = type(exc).__name__
    is_timeout = False
    detail = str(exc)

    if isinstance(exc, CliError):
        payload = exc.payload
        exit_code = exc.exit_code
        status = exc.exit_code
        err_kind = str(payload.get("error") or "cli_error") if isinstance(payload, dict) else "cli_error"
        is_timeout = err_kind == "timeout"
    elif isinstance(exc, FileParseError):
        payload = {"error": "parse_error", "detail": str(exc)}
        if exc.path:
            payload["path"] = exc.path
        err_kind = "parse_error"
    elif isinstance(exc, (tomllib.TOMLDecodeError, yaml.YAMLError)):
        payload = {"error": "parse_error", "detail": str(exc)}
        err_kind = "parse_error"
    elif isinstance(exc, subprocess.TimeoutExpired):
        cli_err = timeout_to_cli_error(exc)
        payload = cli_err.payload
        exit_code = cli_err.exit_code
        status = cli_err.exit_code
        err_kind = "timeout"
        is_timeout = True
        detail = str(payload.get("detail") or exc)
    elif isinstance(exc, HerdrError):
        status = exc.returncode
        err_kind = exc.kind
        is_timeout = exc.kind == "timeout"
        payload = {"error": "timeout", "detail": str(exc)} if is_timeout else {"error": str(exc)}
    elif isinstance(exc, BeadsError):
        status = exc.status_code
        err_kind = exc.code
        is_timeout = exc.code == "timeout"
        payload = {"error": "timeout", "detail": str(exc)} if is_timeout else {"error": str(exc)}
    elif isinstance(exc, WorktreeError):
        err_kind = exc.kind
        is_timeout = exc.kind == "timeout"
        payload = {"error": "timeout", "detail": str(exc)} if is_timeout else {"error": str(exc)}
    elif isinstance(exc, IdentityError):
        payload = exc.payload
        status = exc.status_code
        err_kind = str(exc.payload.get("error") or "identity_error")
        detail = str(exc.payload.get("detail") or exc)
    else:
        status = getattr(exc, "status_code", None)
        is_timeout = status == 504 or "timed out" in detail.lower()
        err_kind = "timeout" if is_timeout else type(exc).__name__
        payload = {"error": str(exc)}

    _record_cli_diag(
        log_path,
        level="error",
        event="cli_timeout" if is_timeout else "cli_error",
        command=command,
        duration_ms=duration_ms,
        status=status,
        error=err_kind,
        detail=detail,
    )
    print(json.dumps(payload), file=stream)
    return exit_code


def main(
    argv: list[str] | None = None,
    *,
    cfg: TeamConfig | None = None,
    hub_client: HubClient | None = None,
    bd_client: BeadsHttpClient | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    agent_dirs: list[str | Path] | None = None,
    team_dirs: list[str | Path] | None = None,
    runbook_dirs: list[str | Path] | None = None,
    config_path: str | Path | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    started = time.monotonic()
    cmd_label = _cli_command_label(args)
    cli_log_path = _resolve_cli_log_path(
        injected=(cfg is not None or hub_client is not None or bd_client is not None or hc_runner is not None)
    )

    try:
        if cfg is None:
            file_cfg = load_config(config_path, apply_env=False)
            eff_cfg = apply_env_overrides(file_cfg)
        else:
            file_cfg = None
            eff_cfg = cfg
        ctx = CliContext(
            cfg=eff_cfg,
            file_cfg=file_cfg,
            hub_client=hub_client,
            bd_client=bd_client,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            agent_dirs=agent_dirs,
            team_dirs=team_dirs,
            runbook_dirs=runbook_dirs,
            config_path=config_path,
        )
        handler = getattr(args, "func", None)
        if handler is None:
            raise CliError(f"Unhandled command: {args.command}")
        rc = int(handler(args, ctx))
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        if rc != 0:
            _record_cli_diag(
                cli_log_path,
                level="error",
                event="cli_exit_error",
                command=cmd_label,
                duration_ms=elapsed,
                status=rc,
                error=f"exit_{rc}",
            )
        elif elapsed >= _CLI_SLOW_MS and not getattr(args, "watch", False) and args.command != "logs":
            _record_cli_diag(
                cli_log_path,
                level="warn",
                event="cli_slow",
                command=cmd_label,
                duration_ms=elapsed,
                status=0,
            )
        return rc
    except (
        CliError,
        FileParseError,
        tomllib.TOMLDecodeError,
        yaml.YAMLError,
        subprocess.TimeoutExpired,
        HerdrError,
        BeadsError,
        WorktreeError,
        IdentityError,
        ValueError,
        FileNotFoundError,
        HubError,
    ) as exc:
        return _handle_cli_exception(
            exc,
            as_json=as_json,
            log_path=cli_log_path,
            command=cmd_label,
            duration_ms=round((time.monotonic() - started) * 1000.0, 1),
        )


if __name__ == "__main__":
    raise SystemExit(main())
