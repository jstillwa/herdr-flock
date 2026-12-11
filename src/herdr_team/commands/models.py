"""Harness model discovery CLI commands (`models list`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.agents import VALID_HARNESSES
from herdr_team.commands._common import CliContext, _print_output
from herdr_team.identity import (
    discover_identity_context,
    is_canonical_machine,
    resolve_observer_machine_route,
)
from herdr_team.models import discover_all_models, discover_models


def _format_single_harness(res: dict[str, Any]) -> str:
    harness = res.get("harness", "")
    machine = res.get("machine", "local")
    cached_tag = "cached" if res.get("cached") else "fresh"
    models = res.get("models") or []
    header = f"{harness} @ {machine} ({len(models)} models, {cached_tag}, source={res.get('source', '')})"
    lines = [header]
    if res.get("error"):
        lines.append(f"  error: {res['error']}")
    for m in models:
        grp = m.get("group") or ""
        lbl = m.get("label") or m.get("id") or ""
        mid = m.get("id") or ""
        think = " [thinking]" if m.get("thinking") else ""
        detail = f"{mid} ({lbl})" if lbl and lbl != mid else mid
        lines.append(f"  {grp}\t{detail}{think}" if grp else f"  {detail}{think}")
    return "\n".join(lines)


def _format_models_output(res: dict[str, Any]) -> str:
    if "harnesses" in res and isinstance(res["harnesses"], dict):
        return "\n\n".join(_format_single_harness(item) for item in res["harnesses"].values())
    return _format_single_harness(res)


def _cmd_models_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    machine = args.on or ctx.cfg.default_machine or "local"
    if is_canonical_machine(machine) or (machine not in ("", "local") and ctx.hc_runner is not None):
        id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
        _, hc_on = resolve_observer_machine_route(machine, id_ctx)
        machine = hc_on or "local"
    if args.harness:
        res = discover_models(
            args.harness,
            machine=machine,
            refresh=bool(args.refresh),
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
        )
    else:
        res = discover_all_models(
            machine=machine,
            refresh=bool(args.refresh),
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
        )
    _print_output(res, as_json, _format_models_output)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_models = subparsers.add_parser("models", help="Discover available models per harness")
    models_sub = p_models.add_subparsers(dest="models_command", required=True)

    p_list = models_sub.add_parser("list", help="List available models for one or all harnesses")
    p_list.add_argument("--harness", choices=sorted(VALID_HARNESSES), default=None)
    p_list.add_argument("--on", default=None, help="Target machine name (default: config default_machine or local)")
    p_list.add_argument("--refresh", action="store_true", help="Bypass 10-minute model cache")
    p_list.add_argument("--json", action="store_true", help="Emit JSON output")
    p_list.set_defaults(func=_cmd_models_list)
