"""Conditional workflow chain commands (`chains list/create/update/delete/trigger/runs/advance/stop`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.identity import discover_identity_context


def _parse_steps_arg(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    if text.startswith("@"):
        path = Path(text[1:]).expanduser()
        if not path.is_file():
            raise CliError(
                f"Steps file not found: {path}",
                payload={"error": "steps_file_not_found"},
            )
        text = path.read_text(encoding="utf-8")
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise CliError(
            f"Invalid --steps JSON: {exc}",
            payload={"error": "invalid_steps_json"},
        ) from exc
    if not isinstance(parsed, list):
        raise CliError("--steps must decode to a JSON array", payload={"error": "invalid_steps_json"})
    return parsed


def _fmt_chains(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no chains)"
    lines: list[str] = []
    for c in rows:
        st = "enabled" if c.get("enabled") else "disabled"
        steps_str = " -> ".join(str(s.get("id") or "?") for s in (c.get("steps") or []))
        lines.append(
            f"{c.get('id', '')}\t{st}\t{c.get('trigger_event', '')}\t"
            f"hops<={c.get('max_hops', 5)}\tcycles<={c.get('max_cycles', 2)}\t"
            f"{c.get('name', '')}\t[{steps_str}]"
        )
    return "\n".join(lines)


def _fmt_chain_runs(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no chain runs)"
    lines: list[str] = []
    for cr in rows:
        lines.append(
            f"{cr.get('id', '')}\t{cr.get('status', '')}\tstep={cr.get('current_step_id', '')}\t"
            f"hops={cr.get('hops', 0)}/{cr.get('max_hops', 5)}\tbead={cr.get('bead_id', '')}\t"
            f"{cr.get('chain_name', '')}" + (f"\t{cr['error']}" if cr.get("error") else "")
        )
    return "\n".join(lines)


def _cmd_chains_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        _print_output(eff_hub.list_chains(), as_json, _fmt_chains)
        return 0


def _cmd_chains_create(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    steps = _parse_steps_arg(args.steps)
    raw_machine = (args.machine or "").strip()
    canon_machine = ""
    if raw_machine:
        id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
        canon_machine = id_ctx.normalize_machine(raw_machine)
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        created = eff_hub.create_chain(
            args.name.strip(),
            steps,
            trigger_event=args.trigger,
            project=args.project,
            machine=canon_machine,
            repo=args.repo,
            max_hops=args.max_hops,
            max_cycles=args.max_cycles,
            enabled=not args.disabled,
        )
        _print_output(created, as_json, lambda c: f"Created chain {c['id']}: {c['name']}")
        return 0


def _cmd_chains_update(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    patch: dict[str, Any] = {}
    if args.name is not None:
        patch["name"] = args.name
    if args.trigger is not None:
        patch["trigger_event"] = args.trigger
    if args.project is not None:
        patch["project"] = args.project
    if args.machine is not None:
        raw_machine = args.machine.strip()
        if raw_machine:
            id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
            patch["machine"] = id_ctx.normalize_machine(raw_machine)
        else:
            patch["machine"] = ""
    if args.repo is not None:
        patch["repo"] = args.repo
    if args.max_hops is not None:
        patch["max_hops"] = args.max_hops
    if args.max_cycles is not None:
        patch["max_cycles"] = args.max_cycles
    if args.steps is not None:
        patch["steps"] = _parse_steps_arg(args.steps)
    if args.enable:
        patch["enabled"] = True
    if args.disable:
        patch["enabled"] = False
    if not patch:
        raise CliError("At least one update field is required", payload={"error": "empty_update"})
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        updated = eff_hub.update_chain(args.chain_id, **patch)
        _print_output(updated, as_json, lambda c: f"Updated chain {c['id']}: {c['name']}")
        return 0


def _cmd_chains_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        deleted = eff_hub.delete_chain(args.chain_id)
        _print_output(deleted, as_json, lambda c: f"Deleted chain {c.get('id', args.chain_id)}")
        return 0


def _cmd_chains_trigger(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        cr = eff_hub.trigger_chain(
            args.chain_id,
            bead_id=args.bead_id or "",
            branch=args.branch,
            repo=args.repo,
            project=args.project,
            outcome=args.outcome,
        )
        _print_output(
            cr,
            as_json,
            lambda r: (
                f"Triggered chain run {r.get('id', '')} (step={r.get('current_step_id', '')}, status={r.get('status', '')})"
            ),
        )
        return 0


def _cmd_chains_runs(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        runs = eff_hub.list_chain_runs(
            chain_id=args.chain_id,
            bead_id=args.bead_id,
            status=args.status,
            limit=args.limit,
        )
        _print_output(runs, as_json, _fmt_chain_runs)
        return 0


def _cmd_chains_advance(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        cr = eff_hub.advance_chain_run(
            args.chain_run_id,
            verdict=args.verdict,
            outcome=args.outcome,
            note=args.note,
        )
        _print_output(
            cr,
            as_json,
            lambda r: (
                f"Chain run {r.get('id', '')}: {r.get('status', '')} (step={r.get('current_step_id', '')}, hops={r.get('hops', 0)}/{r.get('max_hops', 5)})"
            ),
        )
        return 0


def _cmd_chains_stop(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        cr = eff_hub.stop_chain_run(args.chain_run_id)
        _print_output(cr, as_json, lambda r: f"Stopped chain run {r.get('id', args.chain_run_id)}")
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_chains = subparsers.add_parser("chains", help="Manage conditional workflow chains")
    chains_sub = p_chains.add_subparsers(dest="chains_command", required=True)

    p_clist = chains_sub.add_parser("list", help="List configured conditional chains")
    p_clist.add_argument("--json", action="store_true")
    p_clist.set_defaults(func=_cmd_chains_list)

    p_ccreate = chains_sub.add_parser("create", help="Create a conditional workflow chain")
    p_ccreate.add_argument("name")
    p_ccreate.add_argument(
        "--trigger", choices=["bead.review", "bead.done", "bead.failed", "ci.failed", "manual"], default="bead.review"
    )
    p_ccreate.add_argument("--steps", required=True, help="JSON array of step objects or @path.json")
    p_ccreate.add_argument("--project", default="")
    p_ccreate.add_argument("--on", "--machine", dest="machine", default="")
    p_ccreate.add_argument("--repo", default="")
    p_ccreate.add_argument("--max-hops", type=int, default=5)
    p_ccreate.add_argument("--max-cycles", type=int, default=2)
    p_ccreate.add_argument("--disabled", action="store_true")
    p_ccreate.add_argument("--json", action="store_true")
    p_ccreate.set_defaults(func=_cmd_chains_create)

    p_cupdate = chains_sub.add_parser("update", help="Update a conditional workflow chain")
    p_cupdate.add_argument("chain_id")
    p_cupdate.add_argument("--name", default=None)
    p_cupdate.add_argument(
        "--trigger", choices=["bead.review", "bead.done", "bead.failed", "ci.failed", "manual"], default=None
    )
    p_cupdate.add_argument("--steps", default=None)
    p_cupdate.add_argument("--project", default=None)
    p_cupdate.add_argument("--on", "--machine", dest="machine", default=None)
    p_cupdate.add_argument("--repo", default=None)
    p_cupdate.add_argument("--max-hops", type=int, default=None)
    p_cupdate.add_argument("--max-cycles", type=int, default=None)
    p_cupdate_en = p_cupdate.add_mutually_exclusive_group()
    p_cupdate_en.add_argument("--enable", action="store_true", default=False)
    p_cupdate_en.add_argument("--disable", action="store_true", default=False)
    p_cupdate.add_argument("--json", action="store_true")
    p_cupdate.set_defaults(func=_cmd_chains_update)

    p_cdel = chains_sub.add_parser("delete", help="Delete a conditional workflow chain")
    p_cdel.add_argument("chain_id")
    p_cdel.add_argument("--json", action="store_true")
    p_cdel.set_defaults(func=_cmd_chains_delete)

    p_ctrig = chains_sub.add_parser("trigger", help="Manually start a chain run")
    p_ctrig.add_argument("chain_id")
    p_ctrig.add_argument("bead_id", nargs="?", default="")
    p_ctrig.add_argument("--branch", default="")
    p_ctrig.add_argument("--repo", default="")
    p_ctrig.add_argument("--project", default="")
    p_ctrig.add_argument("--outcome", default="review")
    p_ctrig.add_argument("--json", action="store_true")
    p_ctrig.set_defaults(func=_cmd_chains_trigger)

    p_cruns = chains_sub.add_parser("runs", help="List chain run executions")
    p_cruns.add_argument("--chain", dest="chain_id", default=None)
    p_cruns.add_argument("--bead", dest="bead_id", default=None)
    p_cruns.add_argument(
        "--status", choices=["running", "completed", "escalated", "halted", "failed", "stopped"], default=None
    )
    p_cruns.add_argument("--limit", type=int, default=100)
    p_cruns.add_argument("--json", action="store_true")
    p_cruns.set_defaults(func=_cmd_chains_runs)

    p_cadv = chains_sub.add_parser("advance", help="Advance an active chain run with a pass/fail verdict")
    p_cadv.add_argument("chain_run_id")
    p_cadv.add_argument("--verdict", choices=["pass", "fail"], required=True)
    p_cadv.add_argument("--outcome", default="")
    p_cadv.add_argument("--note", default="")
    p_cadv.add_argument("--json", action="store_true")
    p_cadv.set_defaults(func=_cmd_chains_advance)

    p_cstop = chains_sub.add_parser("stop", help="Stop an active or escalated chain run")
    p_cstop.add_argument("chain_run_id")
    p_cstop.add_argument("--json", action="store_true")
    p_cstop.set_defaults(func=_cmd_chains_stop)
