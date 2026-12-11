"""Persistent role memory commands (`state show/memory`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT, validate_agent_slug
from herdr_team.commands._common import CliContext, CliError, _print_output, open_hub_client


def _read_memory_source(raw_source: str) -> str:
    if raw_source == "-":
        return sys.stdin.read()
    path = Path(raw_source).expanduser()
    if not path.exists():
        raise CliError(
            f"Role memory file not found: {path}",
            payload={"error": "file_not_found", "path": str(path)},
            exit_code=2,
        )
    if not path.is_file():
        raise CliError(
            f"Role memory path is not a file: {path}",
            payload={"error": "not_a_file", "path": str(path)},
            exit_code=2,
        )
    return path.read_text(encoding="utf-8")


def _cmd_state_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_agent = validate_agent_slug(args.agent)
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.get_agent_state(clean_agent, project="global")
        _print_output(
            res,
            as_json,
            lambda item: f"# Memory: {item['agent']}\n\n{item.get('memory_md') or '(no memory)'}",
        )
        return 0


def _cmd_state_memory(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_agent = validate_agent_slug(args.agent)
    memory_text = _read_memory_source(args.set_source)
    if len(memory_text) > ROLE_MEMORY_CHAR_LIMIT:
        raise CliError(
            f"Role memory exceeds budget ({len(memory_text)} > {ROLE_MEMORY_CHAR_LIMIT} chars); "
            "rewrite tighter instead of appending",
            payload={
                "error": "role_memory_too_large",
                "length": len(memory_text),
                "limit": ROLE_MEMORY_CHAR_LIMIT,
            },
            exit_code=1,
        )
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.update_agent_state(
            clean_agent,
            project="global",
            memory_md=memory_text,
        )
        _print_output(res, as_json)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_state = subparsers.add_parser("state", help="Inspect or rewrite global role memory")
    state_sub = p_state.add_subparsers(dest="state_command", required=True)

    p_sshow = state_sub.add_parser("show", help="Show global role memory for an agent")
    p_sshow.add_argument("agent")
    p_sshow.add_argument("--json", action="store_true")
    p_sshow.set_defaults(func=_cmd_state_show)

    p_smem = state_sub.add_parser("memory", help="Rewrite global role memory for an agent")
    p_smem.add_argument("agent")
    p_smem.add_argument(
        "--set",
        dest="set_source",
        required=True,
        metavar="FILE|-",
        help="Path to markdown file or '-' to read from stdin",
    )
    p_smem.add_argument("--json", action="store_true")
    p_smem.set_defaults(func=_cmd_state_memory)
