"""`team` CLI facade, parser assembly, and command entrypoint."""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="team", description="Herdr Team Manager CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    for mod in COMMAND_MODULES:
        mod.register(sub)
    return parser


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
        return int(handler(args, ctx))
    except CliError as exc:
        print(json.dumps(exc.payload), file=sys.stderr if not as_json else sys.stdout)
        return exc.exit_code
    except FileParseError as exc:
        payload: dict[str, Any] = {"error": "parse_error", "detail": str(exc)}
        if exc.path:
            payload["path"] = exc.path
        cli_err = CliError(str(exc), payload=payload, exit_code=1)
        print(json.dumps(cli_err.payload), file=sys.stderr if not as_json else sys.stdout)
        return cli_err.exit_code
    except (tomllib.TOMLDecodeError, yaml.YAMLError) as exc:
        cli_err = CliError(
            str(exc),
            payload={"error": "parse_error", "detail": str(exc)},
            exit_code=1,
        )
        print(json.dumps(cli_err.payload), file=sys.stderr if not as_json else sys.stdout)
        return cli_err.exit_code
    except subprocess.TimeoutExpired as exc:
        cli_err = timeout_to_cli_error(exc)
        print(json.dumps(cli_err.payload), file=sys.stderr if not as_json else sys.stdout)
        return cli_err.exit_code
    except HerdrError as exc:
        if exc.kind == "timeout":
            print(
                json.dumps({"error": "timeout", "detail": str(exc)}),
                file=sys.stderr if not as_json else sys.stdout,
            )
            return 1
        print(json.dumps({"error": str(exc)}), file=sys.stderr if not as_json else sys.stdout)
        return 1
    except BeadsError as exc:
        if exc.code == "timeout":
            print(
                json.dumps({"error": "timeout", "detail": str(exc)}),
                file=sys.stderr if not as_json else sys.stdout,
            )
            return 1
        print(json.dumps({"error": str(exc)}), file=sys.stderr if not as_json else sys.stdout)
        return 1
    except WorktreeError as exc:
        if exc.kind == "timeout":
            print(
                json.dumps({"error": "timeout", "detail": str(exc)}),
                file=sys.stderr if not as_json else sys.stdout,
            )
            return 1
        print(json.dumps({"error": str(exc)}), file=sys.stderr if not as_json else sys.stdout)
        return 1
    except IdentityError as exc:
        print(json.dumps(exc.payload), file=sys.stderr if not as_json else sys.stdout)
        return 1
    except (ValueError, FileNotFoundError, HubError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr if not as_json else sys.stdout)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
