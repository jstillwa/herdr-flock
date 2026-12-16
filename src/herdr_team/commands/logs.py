"""Local diagnostic log inspection, summary, and cleanup (`team logs`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from herdr_team.commands._common import CliContext, CliError, _print_output
from herdr_team.core.diag_log import (
    VALID_DIAG_SOURCES,
    diag_log_paths,
    parse_since_arg,
    read_diag_logs,
    summarize_diag_logs,
)

_SOURCE_CHOICES = ("all", "client", "hub", "cli", "drain")
_LEVEL_CHOICES = ("debug", "info", "warn", "error")


def _resolve_sources(raw: str) -> list[str]:
    clean = str(raw or "all").strip().lower()
    if clean == "all":
        return ["hub", "client", "cli", "drain"]
    if clean in VALID_DIAG_SOURCES:
        return [clean]
    raise CliError(f"Invalid --source '{raw}' (expected one of {', '.join(_SOURCE_CHOICES)})")


def _clear_log_files(state_dir: Path | str | None, sources: list[str]) -> list[str]:
    paths = diag_log_paths(state_dir)
    cleared: list[str] = []
    for src in sources:
        path = paths.get(src)
        if path is None:
            continue
        if path.is_file():
            path.write_text("", encoding="utf-8")
            cleared.append(str(path))
        for idx in (1, 2, 3, 4, 5):
            backup = Path(f"{path}.{idx}")
            if backup.is_file():
                backup.unlink()
                cleared.append(str(backup))
    return cleared


def _format_log_line(entry: dict[str, Any]) -> str:
    ts = str(entry.get("ts") or "-")
    src = str(entry.get("source") or "?")
    lvl = str(entry.get("level") or "info").upper()
    ev = str(entry.get("event") or "log")
    parts = [ts, f"[{src}]", lvl, ev]
    method = str(entry.get("method") or "")
    target = str(entry.get("target") or "")
    cmd = str(entry.get("command") or "")
    if method and target:
        parts.append(f"{method} {target}")
    elif target:
        parts.append(target)
    if cmd and cmd != target:
        parts.append(f"cmd={cmd}")
    if entry.get("status") is not None:
        parts.append(f"status={entry['status']}")
    if entry.get("duration_ms") is not None:
        parts.append(f"{entry['duration_ms']}ms")
    if entry.get("timeout_ms") is not None:
        parts.append(f"(timeout={entry['timeout_ms']}ms)")
    detail = str(entry.get("detail") or "")
    if detail:
        parts.append(f"- {detail}")
    return " ".join(parts)


def _format_paths_text(data: dict[str, Any]) -> str:
    lines = ["Local diagnostic log files:"]
    for src, info in (data.get("files") or {}).items():
        status = f"{info['bytes']} B" if info.get("exists") else "missing"
        lines.append(f"  {src:6s} {info['path']} ({status})")
    return "\n".join(lines)


def _format_summary_text(data: dict[str, Any]) -> str:
    lines = [
        f"Diagnostic log summary: {data.get('total', 0)} matching event(s), {data.get('timeouts', 0)} timeout(s)",
    ]
    by_src = data.get("by_source") or {}
    if by_src:
        lines.append("  by source: " + ", ".join(f"{k}={v}" for k, v in by_src.items()))
    by_lvl = data.get("by_level") or {}
    if by_lvl:
        lines.append("  by level:  " + ", ".join(f"{k}={v}" for k, v in by_lvl.items()))
    by_ev = data.get("by_event") or {}
    if by_ev:
        lines.append("  by event:  " + ", ".join(f"{k}={v}" for k, v in by_ev.items()))
    top = data.get("top_targets") or []
    if top:
        lines.append("  top targets/commands:")
        for row in top:
            lines.append(f"    {row['count']:4d}  {row['target']}")
    lines.append(_format_paths_text(data))
    return "\n".join(lines)


def _format_logs_text(data: dict[str, Any]) -> str:
    items = data.get("items") or []
    if not items:
        return "No matching diagnostic log entries."
    return "\n".join(_format_log_line(item) for item in items)


def _cmd_logs(args: argparse.Namespace, _ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    sources = _resolve_sources(args.source)
    state_dir = args.state_dir or None

    if args.paths:
        summary = summarize_diag_logs([], state_dir=state_dir)
        payload = {"files": summary["files"]}
        _print_output(payload, as_json, _format_paths_text)
        return 0

    if args.clear:
        cleared = _clear_log_files(state_dir, sources)
        payload = {"cleared": cleared, "sources": sources}
        _print_output(
            payload,
            as_json,
            lambda d: (
                f"Cleared {len(d['cleared'])} log file(s)." if d["cleared"] else "No diagnostic log files to clear."
            ),
        )
        return 0

    try:
        since_dt = parse_since_arg(args.since) if args.since else None
    except ValueError as exc:
        raise CliError(
            f"Invalid --since value '{args.since}': expected duration like 15m/2h/7d or ISO timestamp"
        ) from exc

    read_limit = 0 if args.summary else max(1, int(args.limit))
    entries = read_diag_logs(
        state_dir=state_dir,
        sources=sources,
        min_level=args.level,
        since=since_dt,
        grep=args.grep or "",
        event_filter=args.event or "",
        limit=read_limit,
    )

    if args.summary:
        summary = summarize_diag_logs(entries, state_dir=state_dir)
        _print_output(summary, as_json, _format_summary_text)
        return 0

    payload = {
        "count": len(entries),
        "sources": sources,
        "level": args.level,
        "items": entries,
    }
    _print_output(payload, as_json, _format_logs_text)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_logs = subparsers.add_parser(
        "logs",
        help="Inspect or summarize local client, hub, CLI, and drain diagnostic logs",
    )
    p_logs.add_argument(
        "--source",
        choices=_SOURCE_CHOICES,
        default="all",
        help="Log source to read (default: all)",
    )
    p_logs.add_argument(
        "--level",
        choices=_LEVEL_CHOICES,
        default="warn",
        help="Minimum log level to include (default: warn)",
    )
    p_logs.add_argument(
        "--since",
        default="",
        help="Only include entries since a relative duration (e.g. 15m, 2h, 7d) or ISO timestamp",
    )
    p_logs.add_argument(
        "--event",
        default="",
        help="Substring filter on event type (e.g. timeout, http_, sse_)",
    )
    p_logs.add_argument(
        "--grep",
        default="",
        help="Case-insensitive substring filter across log entries",
    )
    p_logs.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum recent entries to show (default: 50)",
    )
    p_logs.add_argument(
        "--summary",
        action="store_true",
        help="Summarize counts, timeouts, and top failing targets/commands",
    )
    p_logs.add_argument(
        "--paths",
        action="store_true",
        help="Print canonical local diagnostic log paths and sizes",
    )
    p_logs.add_argument(
        "--clear",
        action="store_true",
        help="Truncate local diagnostic log files for the selected --source",
    )
    p_logs.add_argument(
        "--state-dir",
        default="",
        help="Override diagnostic state directory (default: ~/.local/state/herdr-team)",
    )
    p_logs.add_argument("--json", action="store_true")
    p_logs.set_defaults(func=_cmd_logs)
