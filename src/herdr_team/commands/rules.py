"""Standing context rules commands (`rules list/create/update/delete`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.commands._common import CliContext, CliError, _print_output, open_hub_client


def _fmt_rules(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no rules)"
    out_lines: list[str] = []
    for r in rows:
        st = "enabled" if r.get("enabled") else "disabled"
        sc_type = str(r.get("scope_type") or "global")
        sc_val = str(r.get("scope_value") or "")
        scope_lbl = "global" if sc_type == "global" or not sc_val else f"{sc_type}:{sc_val}"
        out_lines.append(f"{r.get('id', '')}\t{st}\tP{r.get('priority', 100)}\t{scope_lbl}\t{r.get('name', '')}")
    return "\n".join(out_lines)


def _cmd_rules_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        items = eff_hub.list_context_rules(
            enabled=(True if args.enabled else None),
            project=args.project,
            folder=args.folder,
            agent=args.agent,
        )
        _print_output(items, as_json, _fmt_rules)
        return 0


def _cmd_rules_create(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        created = eff_hub.create_context_rule(
            args.name,
            args.body,
            scope_type=args.scope,
            scope_value=args.target,
            priority=args.priority,
            enabled=not args.disabled,
        )
        _print_output(
            created,
            as_json,
            lambda r: f"Created rule {r['id']}: {r['name']} ({r['scope_type']})",
        )
        return 0


def _cmd_rules_update(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    patch: dict[str, Any] = {}
    if args.name is not None:
        patch["name"] = args.name
    if args.body is not None:
        patch["body"] = args.body
    if args.scope is not None:
        patch["scope_type"] = args.scope
    if args.target is not None:
        patch["scope_value"] = args.target
    if args.priority is not None:
        patch["priority"] = args.priority
    if args.enable:
        patch["enabled"] = True
    if args.disable:
        patch["enabled"] = False
    if not patch:
        raise CliError(
            "At least one update field is required",
            payload={"error": "empty_update"},
        )
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        updated = eff_hub.update_context_rule(args.rule_id, **patch)
        _print_output(
            updated,
            as_json,
            lambda r: f"Updated rule {r['id']}: {r['name']}",
        )
        return 0


def _cmd_rules_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        deleted = eff_hub.delete_context_rule(args.rule_id)
        _print_output(
            deleted,
            as_json,
            lambda r: f"Deleted rule {r.get('id', args.rule_id)}",
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_rules = subparsers.add_parser("rules", help="Manage standing context rules injected at spawn time")
    rules_sub = p_rules.add_subparsers(dest="rules_command", required=True)

    p_rlist = rules_sub.add_parser("list", help="List standing context rules")
    p_rlist.add_argument("--enabled", action="store_true")
    p_rlist.add_argument("--project", default=None)
    p_rlist.add_argument("--folder", default=None)
    p_rlist.add_argument("--agent", default=None)
    p_rlist.add_argument("--json", action="store_true")
    p_rlist.set_defaults(func=_cmd_rules_list)

    p_rcreate = rules_sub.add_parser("create", help="Create a standing context rule")
    p_rcreate.add_argument("name")
    p_rcreate.add_argument("--body", required=True)
    p_rcreate.add_argument("--scope", choices=["global", "project", "folder", "agent"], default="global")
    p_rcreate.add_argument("--target", default="")
    p_rcreate.add_argument("--priority", type=int, default=100)
    p_rcreate.add_argument("--disabled", action="store_true")
    p_rcreate.add_argument("--json", action="store_true")
    p_rcreate.set_defaults(func=_cmd_rules_create)

    p_rupdate = rules_sub.add_parser("update", help="Update a standing context rule")
    p_rupdate.add_argument("rule_id")
    p_rupdate.add_argument("--name", default=None)
    p_rupdate.add_argument("--body", default=None)
    p_rupdate.add_argument("--scope", choices=["global", "project", "folder", "agent"], default=None)
    p_rupdate.add_argument("--target", default=None)
    p_rupdate.add_argument("--priority", type=int, default=None)
    p_rupdate_en = p_rupdate.add_mutually_exclusive_group()
    p_rupdate_en.add_argument("--enable", action="store_true", default=False)
    p_rupdate_en.add_argument("--disable", action="store_true", default=False)
    p_rupdate.add_argument("--json", action="store_true")
    p_rupdate.set_defaults(func=_cmd_rules_update)

    p_rdelete = rules_sub.add_parser("delete", help="Delete a standing context rule")
    p_rdelete.add_argument("rule_id")
    p_rdelete.add_argument("--json", action="store_true")
    p_rdelete.set_defaults(func=_cmd_rules_delete)
