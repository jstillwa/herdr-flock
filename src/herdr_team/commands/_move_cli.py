"""CLI argument parsing and output formatting for `team move`, `team resume`, and `team swap`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from herdr_team.agents import VALID_HARNESSES
from herdr_team.commands._common import (
    CliContext,
    _print_output,
    open_bd_client,
    open_hub_client,
)


def format_transfer_text(res: dict[str, Any], verb: str = "move") -> str:
    """Format human-readable output for `team move`, `team resume`, or `team swap`."""
    past = {"resume": "Resumed", "swap": "Swapped"}.get(verb, "Moved")
    if res.get("dry_run"):
        if res.get("team"):
            lead = res["lead"]
            return (
                f"[dry-run] Would {verb} team ({res['member_count']} member(s)): "
                f"{lead['source']['terminal']} -> {lead['destination']['machine']} "
                f"({lead['destination']['harness']}, mode={lead['destination']['planned_mode']})"
            )
        return (
            f"[dry-run] Would {verb} {res['source']['terminal']} -> {res['destination']['machine']} "
            f"({res['destination']['harness']}, mode={res['destination']['planned_mode']}, "
            f"turns={res['turns_extracted']})"
        )
    if res.get("team"):
        lead = res["lead"]
        return (
            f"{past} team ({res['moved_count']} member(s)) to {res['destination']['machine']}: "
            f"lead {lead['source']['terminal']} -> {lead['terminal']}"
        )
    return (
        f"{past} {res['source']['terminal']} -> {res['terminal']} "
        f"({res['destination']['harness']}, mode={res['destination']['mode']})"
    )


def _add_transfer_flags(parser: argparse.ArgumentParser, *, on_required: bool, verb: str) -> None:
    parser.add_argument("target", help=f"Run ID, terminal address/name, or agent slug to {verb}")
    parser.add_argument(
        "--on",
        dest="machine",
        required=on_required,
        default=None,
        help="Destination machine (local, alias, or core:<id>)"
        + ("" if on_required else "; defaults to source agent machine"),
    )
    parser.add_argument("--repo", default=None, help="Destination workspace/repo path")
    parser.add_argument("--override-harness", choices=sorted(VALID_HARNESSES), default=None)
    parser.add_argument("--override-model", default=None)
    parser.add_argument("--override-thinking", default=None)
    parser.add_argument("--bypass-permissions", action="store_true")
    parser.add_argument("--team", action="store_true", help=f"{verb.capitalize()} Lead and all live children together")
    parser.add_argument("--force", action="store_true", help="Do not wait for an active working turn to finish")
    parser.add_argument("--wait-timeout", type=float, default=90.0, help="Seconds to wait for idle turn (default: 90)")
    parser.add_argument("--title", default=None, help=f"Override title for {verb}d agent (or Lead in --team mode)")
    parser.add_argument("--dry-run", action="store_true", help="Preflight and extract without modifying anything")
    parser.add_argument("--json", action="store_true")


def _add_swap_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("target", help="Run ID, terminal address/name, or agent slug to swap")
    parser.add_argument(
        "--harness",
        required=True,
        choices=sorted(VALID_HARNESSES),
        help="Target harness to relaunch into",
    )
    parser.add_argument("--model", default=None, help="Target model ID for the new harness")
    parser.add_argument("--thinking", default=None, help="Target thinking / effort level")
    parser.add_argument("--bypass-permissions", action="store_true")
    parser.add_argument("--repo", default=None, help="Override workspace/repo path (defaults to source cwd)")
    parser.add_argument("--force", action="store_true", help="Do not wait for an active working turn to finish")
    parser.add_argument("--wait-timeout", type=float, default=90.0, help="Seconds to wait for idle turn (default: 90)")
    parser.add_argument("--title", default=None, help="Override title for swapped agent")
    parser.add_argument("--dry-run", action="store_true", help="Preflight and extract without modifying anything")
    parser.add_argument("--json", action="store_true")


def register_move_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    move_fn: Callable[..., dict[str, Any]],
    resume_fn: Callable[..., dict[str, Any]],
    swap_fn: Callable[..., dict[str, Any]],
) -> None:
    """Register `team move`, `team resume`, and `team swap` subcommands."""

    def _run_transfer(args: argparse.Namespace, ctx: CliContext, *, is_resume: bool) -> int:
        as_json = bool(getattr(args, "json", False))
        with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
            kwargs: dict[str, Any] = {
                "target": args.target,
                "on": args.machine,
                "cfg": ctx.cfg,
                "hub_client": eff_hub,
                "bd_client": eff_bd,
                "repo": args.repo,
                "override_harness": args.override_harness,
                "override_model": args.override_model,
                "override_thinking": args.override_thinking,
                "bypass_permissions": bool(args.bypass_permissions),
                "team": bool(args.team),
                "force": bool(args.force),
                "wait_timeout_sec": float(args.wait_timeout),
                "title": args.title,
                "dry_run": bool(args.dry_run),
                "hc_runner": ctx.hc_runner,
                "cmd_runner": ctx.cmd_runner,
                "agent_dirs": ctx.agent_dirs,
            }
            res = resume_fn(**kwargs) if is_resume else move_fn(**kwargs)
            verb = "resume" if is_resume else "move"
            _print_output(res, as_json, lambda r: format_transfer_text(r, verb))
            return 0

    def _run_swap(args: argparse.Namespace, ctx: CliContext) -> int:
        as_json = bool(getattr(args, "json", False))
        with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
            res = swap_fn(
                target=args.target,
                harness=args.harness,
                cfg=ctx.cfg,
                hub_client=eff_hub,
                bd_client=eff_bd,
                model=args.model,
                thinking=args.thinking,
                bypass_permissions=bool(args.bypass_permissions),
                repo=args.repo,
                force=bool(args.force),
                wait_timeout_sec=float(args.wait_timeout),
                title=args.title,
                dry_run=bool(args.dry_run),
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
                agent_dirs=ctx.agent_dirs,
            )
            _print_output(res, as_json, lambda r: format_transfer_text(r, "swap"))
            return 0

    p_move = subparsers.add_parser(
        "move",
        help="Move a live agent (or whole --team) to another host or harness, preserving conversation",
    )
    _add_transfer_flags(p_move, on_required=True, verb="move")
    p_move.set_defaults(func=lambda args, ctx: _run_transfer(args, ctx, is_resume=False))

    p_resume = subparsers.add_parser(
        "resume",
        help="Restart and resume a live or recently exited/orphaned agent (or whole --team), preserving conversation",
    )
    _add_transfer_flags(p_resume, on_required=False, verb="resume")
    p_resume.set_defaults(func=lambda args, ctx: _run_transfer(args, ctx, is_resume=True))

    p_swap = subparsers.add_parser(
        "swap",
        help="Relaunch a live or recently exited/orphaned agent into a new harness on its current host",
    )
    _add_swap_flags(p_swap)
    p_swap.set_defaults(func=_run_swap)
