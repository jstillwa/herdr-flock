"""Live subagent and background job activity command (`activity`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.activity import probe_terminals_activity
from herdr_team.commands._common import CliContext, _print_output, open_hub_client
from herdr_team.herdr import HerdrError, hc_ls
from herdr_team.identity import IdentityError, discover_identity_context


def _format_activity_output(res: dict[str, Any]) -> str:
    items = res.get("items") or {}
    if not items:
        return "(no live terminal activity)"
    lines: list[str] = []
    for addr in sorted(items):
        entry = items[addr] or {}
        sub = int(entry.get("subagents") or 0)
        bg = int(entry.get("bg_jobs") or 0)
        summary = str(entry.get("summary") or "").strip()
        sources = ",".join(str(s) for s in (entry.get("sources") or []))
        detail = f" ({summary})" if summary else ""
        src_txt = f" [{sources}]" if sources else ""
        lines.append(f"{addr}\tsubagents={sub}\tbg_jobs={bg}{src_txt}{detail}")
    return "\n".join(lines)


def _cmd_activity(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if args.local:
        snap = hc_ls(all_terminals=True, runner=ctx.hc_runner)
        id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
        enriched = id_ctx.enrich_snapshot(snap)
        local_items = probe_terminals_activity(
            list(enriched.get("terminals") or []),
            local_machine=id_ctx.own_machine,
            canonical_keys_only=True,
        )
        _print_output(
            {"items": local_items, "local_only": True, "machine": id_ctx.own_machine},
            as_json,
            _format_activity_output,
        )
        return 0

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        local_items: dict[str, Any] = {}
        id_ctx = None
        try:
            snap = hc_ls(all_terminals=True, runner=ctx.hc_runner)
            id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
            enriched = id_ctx.enrich_snapshot(snap)
            local_items = probe_terminals_activity(
                list(enriched.get("terminals") or []),
                local_machine=id_ctx.own_machine,
                canonical_keys_only=True,
            )
        except (HerdrError, IdentityError):
            local_items = {}
        hub_res = eff_hub.get_activity()
        raw_hub_items = hub_res.get("items")
        hub_items = dict(raw_hub_items) if isinstance(raw_hub_items, dict) else {}
        hub_machine = str(hub_res.get("hub_machine") or ctx.cfg.hub_machine or "").strip()
        if hub_machine and id_ctx is not None:
            try:
                hub_machine = id_ctx.normalize_machine(hub_machine)
            except IdentityError:
                pass
        merged: dict[str, Any] = {}
        for key, val in hub_items.items():
            clean_key = str(key or "").strip()
            if not clean_key:
                continue
            if "/" not in clean_key:
                if hub_machine:
                    merged.setdefault(f"{hub_machine}/{clean_key}", val)
                else:
                    merged.setdefault(clean_key, val)
            else:
                if id_ctx is not None:
                    mach_part, bare_part = clean_key.split("/", 1)
                    try:
                        clean_key = f"{id_ctx.normalize_machine(mach_part)}/{bare_part}"
                    except IdentityError:
                        pass
                merged[clean_key] = val
        for key, val in local_items.items():
            merged[key] = val
        _print_output(
            {
                "items": merged,
                "hub_machine": hub_res.get("hub_machine") or ctx.cfg.hub_machine,
                "updated_at": hub_res.get("updated_at"),
                "local_only": False,
            },
            as_json,
            _format_activity_output,
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_act = subparsers.add_parser("activity", help="Inspect cross-harness subagent and background job activity")
    p_act.add_argument("--local", action="store_true", help="Probe local terminals only without querying team-hub")
    p_act.add_argument("--json", action="store_true")
    p_act.set_defaults(func=_cmd_activity)
