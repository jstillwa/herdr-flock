"""Fleet-wide coding-agent summary command (`summary`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.commands._common import CliContext, CliError, _print_output
from herdr_team.summaries import summarize_fleet


def _format_summary_output(res: dict[str, Any]) -> str:
    items = res.get("items") or []
    if not items:
        return "(no cached agent summaries)" if res.get("cached_only") else "(no live coding agents found)"
    blocks: list[str] = []
    for item in items:
        status = str(item.get("status") or "").strip() or "live"
        name = str(item.get("name") or item.get("address") or "").strip()
        where = str(item.get("where") or item.get("machine") or "local").strip()
        harness = str(item.get("harness") or "").strip()
        addr = str(item.get("address") or "").strip()
        header = f"[{status}] {name} ({where}) | {harness} | {addr}"
        task = str(item.get("task") or "").strip() or "-"
        done = str(item.get("done") or "").strip() or "-"
        now = str(item.get("now") or "").strip() or "-"
        blocks.append(f"{header}\n  Task: {task}\n  Done: {done}\n  Now: {now}")
    return "\n\n".join(blocks)


def _cmd_summary(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clear_journal = bool(getattr(args, "clear_journal", False))
    if clear_journal and not (args.terminal or "").strip():
        raise CliError("--clear-journal requires --terminal <ADDR>")
    res = summarize_fleet(
        ctx.cfg,
        cached_only=bool(args.cached),
        force=bool(args.force),
        background=bool(getattr(args, "background", False)),
        clear_journal=clear_journal,
        machine=args.machine,
        local_only=bool(args.local),
        terminal=args.terminal,
        no_llm=bool(args.no_llm),
        hc_runner=ctx.hc_runner,
    )
    _print_output(res, as_json, _format_summary_output)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_sum = subparsers.add_parser("summary", help="Summarize what live coding agents are doing across machines")
    p_sum.add_argument(
        "--cached", action="store_true", help="Return cached summaries without re-extracting or calling LLM"
    )
    p_sum.add_argument("--force", action="store_true", help="Bypass transcript signature cache and recompute summaries")
    p_sum.add_argument(
        "--background",
        action="store_true",
        help="Run in background tick mode (60s per-session LLM cooldown and verified-session journal gate)",
    )
    p_sum.add_argument(
        "--clear-journal",
        action="store_true",
        help="Clear cached session journal for --terminal without calling LLM or extractors",
    )
    p_sum.add_argument("--machine", default=None, help="Filter to terminals on a specific machine")
    p_sum.add_argument("--local", action="store_true", help="Filter to local terminals only")
    p_sum.add_argument("--terminal", default=None, help="Filter to a single live terminal address")
    p_sum.add_argument(
        "--no-llm", action="store_true", help="Use local transcript heuristics instead of calling an LLM"
    )
    p_sum.add_argument("--json", action="store_true", help="Emit JSON output")
    p_sum.set_defaults(func=_cmd_summary)
