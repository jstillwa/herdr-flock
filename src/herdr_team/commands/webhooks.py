"""Inbound webhooks and approval queue commands (`webhooks list/create/update/rotate-secret/delete/events/approve/reject`)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.identity import discover_identity_context


def _fmt_webhooks(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no webhooks)"
    out_lines: list[str] = []
    for w in rows:
        st = "enabled" if w.get("enabled") else "disabled"
        appr = "hold" if w.get("require_approval") else "auto"
        t_mode = str(w.get("target_mode") or "persistent")
        target = str(w.get("team_slug") or "") if t_mode == "team" else str(w.get("agent") or "")
        mach = str(w.get("machine") or "").strip()
        id_tag = " [unresolved]" if w.get("identity_state") == "unresolved" else ""
        mach_part = f"\tmachine={mach}" if mach else ""
        out_lines.append(
            f"{w.get('id', '')}\t{w.get('slug', '')}\t{st}\t{appr}\t{t_mode}:{target}{mach_part}\theld={w.get('held_count', 0)}\t{w.get('name', '')}{id_tag}"
        )
    return "\n".join(out_lines)


def _fmt_wh_events(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no webhook events)"
    out_lines: list[str] = []
    for ev in rows:
        out_lines.append(
            f"{ev.get('id', '')}\t{ev.get('status', '')}\t{ev.get('webhook_slug', '')}\t{ev.get('event_type', '')}\t{ev.get('received_at', '')}"
        )
    return "\n".join(out_lines)


def _cmd_webhooks_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        items = eff_hub.list_webhooks()
        _print_output(items, as_json, _fmt_webhooks)
        return 0


def _parse_filter_arg(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise CliError(f"Invalid --filter JSON: {exc}", payload={"error": "invalid_filter_json"}) from exc
    if not isinstance(parsed, dict):
        raise CliError("--filter must decode to a JSON object", payload={"error": "invalid_filter_json"})
    return parsed


def _cmd_webhooks_create(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    raw_machine = (args.machine or "").strip()
    canon_machine = ""
    if raw_machine:
        id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
        canon_machine = id_ctx.normalize_machine(raw_machine)
    payload_filter = _parse_filter_arg(getattr(args, "payload_filter", None))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        created = eff_hub.create_webhook(
            args.slug,
            args.name.strip() or args.slug,
            target_mode=args.target_mode,
            agent=args.agent,
            team_slug=args.team_slug,
            project=args.project,
            machine=canon_machine,
            repo=args.repo,
            bypass_permissions=bool(args.bypass_permissions),
            allow_unscoped=bool(args.allow_unscoped),
            ci_loop=bool(args.ci_loop),
            ci_max_retries=int(args.max_retries),
            payload_filter=payload_filter,
            require_approval=bool(args.require_approval),
            enabled=not args.disabled,
            prompt_template=args.prompt_template,
        )

        def _fmt_wh_created(res: dict[str, Any]) -> str:
            wh = res.get("webhook") or {}
            return (
                f"Created webhook {wh.get('id', '')} ({wh.get('slug', '')}) -> {wh.get('hook_path', '')}\n"
                f"Secret (shown once): {res.get('secret', '')}"
            )

        _print_output(created, as_json, _fmt_wh_created)
        return 0


def _cmd_webhooks_update(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    patch: dict[str, Any] = {}
    if args.name is not None:
        patch["name"] = args.name
    if args.target_mode is not None:
        patch["target_mode"] = args.target_mode
    if args.agent is not None:
        patch["agent"] = args.agent
    if args.team_slug is not None:
        patch["team_slug"] = args.team_slug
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
    if args.prompt_template is not None:
        patch["prompt_template"] = args.prompt_template
    if args.bypass_permissions is not None:
        patch["bypass_permissions"] = bool(args.bypass_permissions)
    if args.allow_unscoped is not None:
        patch["allow_unscoped"] = bool(args.allow_unscoped)
    if args.ci_loop is not None:
        patch["ci_loop"] = bool(args.ci_loop)
    if args.max_retries is not None:
        patch["ci_max_retries"] = int(args.max_retries)
    if args.payload_filter is not None:
        patch["payload_filter"] = _parse_filter_arg(args.payload_filter)
    if args.require_approval is not None:
        patch["require_approval"] = bool(args.require_approval)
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
        updated = eff_hub.update_webhook(args.webhook_id, **patch)
        _print_output(
            updated,
            as_json,
            lambda w: f"Updated webhook {w['id']}: {w['slug']} ({w['name']})",
        )
        return 0


def _cmd_webhooks_rotate_secret(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        rotated = eff_hub.rotate_webhook_secret(args.webhook_id)

        def _fmt_wh_rotated(res: dict[str, Any]) -> str:
            wh = res.get("webhook") or {}
            return (
                f"Rotated secret for webhook {wh.get('id', '')} ({wh.get('slug', '')})\n"
                f"New secret (shown once): {res.get('secret', '')}"
            )

        _print_output(rotated, as_json, _fmt_wh_rotated)
        return 0


def _cmd_webhooks_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        deleted = eff_hub.delete_webhook(args.webhook_id)
        _print_output(
            deleted,
            as_json,
            lambda w: f"Deleted webhook {w.get('id', args.webhook_id)}",
        )
        return 0


def _cmd_webhooks_events(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        events = eff_hub.list_webhook_events(
            webhook_id=args.webhook_id,
            status=args.status,
            limit=args.limit,
        )
        _print_output(events, as_json, _fmt_wh_events)
        return 0


def _cmd_webhooks_approve(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        approved = eff_hub.approve_webhook_event(args.event_id)
        _print_output(
            approved,
            as_json,
            lambda ev: (
                f"Event {ev.get('id', args.event_id)}: {ev.get('status', '')}"
                + (f" ({ev['summary']})" if ev.get("summary") else "")
            ),
        )
        return 0


def _cmd_webhooks_reject(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        rejected = eff_hub.reject_webhook_event(args.event_id)
        _print_output(
            rejected,
            as_json,
            lambda ev: f"Event {ev.get('id', args.event_id)}: {ev.get('status', '')}",
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_webhooks = subparsers.add_parser("webhooks", help="Manage inbound webhooks and approval queue")
    webhooks_sub = p_webhooks.add_subparsers(dest="webhooks_command", required=True)

    p_whlist = webhooks_sub.add_parser("list", help="List configured inbound webhooks")
    p_whlist.add_argument("--json", action="store_true")
    p_whlist.set_defaults(func=_cmd_webhooks_list)

    p_whcreate = webhooks_sub.add_parser("create", help="Create an inbound webhook and print its one-time secret")
    p_whcreate.add_argument("slug")
    p_whcreate.add_argument("--name", default="")
    p_whcreate.add_argument(
        "--mode", "--target-mode", dest="target_mode", choices=["persistent", "temp", "team"], default="persistent"
    )
    p_whcreate.add_argument("--agent", default="")
    p_whcreate.add_argument("--team", "--team-slug", dest="team_slug", default="")
    p_whcreate.add_argument("--project", default="")
    p_whcreate.add_argument("--on", "--machine", dest="machine", default="")
    p_whcreate.add_argument("--repo", default="")
    p_whcreate.add_argument("--template", "--prompt-template", dest="prompt_template", default="")
    p_whcreate.add_argument("--bypass-permissions", action="store_true")
    p_whcreate.add_argument("--allow-unscoped", action="store_true")
    p_whcreate.add_argument(
        "--ci-loop",
        action="store_true",
        help="Route CI check_run failures to owning agent with retries before escalation",
    )
    p_whcreate.add_argument(
        "--max-retries", type=int, default=3, help="Max automated CI retries before escalation (default: 3)"
    )
    p_whcreate.add_argument(
        "--filter", dest="payload_filter", default=None, help="JSON object of payload filter conditions"
    )
    p_whcreate.add_argument("--require-approval", action=argparse.BooleanOptionalAction, default=True)
    p_whcreate.add_argument("--disabled", action="store_true")
    p_whcreate.add_argument("--json", action="store_true")
    p_whcreate.set_defaults(func=_cmd_webhooks_create)

    p_whupdate = webhooks_sub.add_parser("update", help="Update an inbound webhook")
    p_whupdate.add_argument("webhook_id")
    p_whupdate.add_argument("--name", default=None)
    p_whupdate.add_argument(
        "--mode", "--target-mode", dest="target_mode", choices=["persistent", "temp", "team"], default=None
    )
    p_whupdate.add_argument("--agent", default=None)
    p_whupdate.add_argument("--team", "--team-slug", dest="team_slug", default=None)
    p_whupdate.add_argument("--project", default=None)
    p_whupdate.add_argument("--on", "--machine", dest="machine", default=None)
    p_whupdate.add_argument("--repo", default=None)
    p_whupdate.add_argument("--template", "--prompt-template", dest="prompt_template", default=None)
    p_whupdate.add_argument("--bypass-permissions", action=argparse.BooleanOptionalAction, default=None)
    p_whupdate.add_argument("--allow-unscoped", action=argparse.BooleanOptionalAction, default=None)
    p_whupdate.add_argument("--ci-loop", action=argparse.BooleanOptionalAction, default=None)
    p_whupdate.add_argument("--max-retries", type=int, default=None)
    p_whupdate.add_argument("--filter", dest="payload_filter", default=None)
    p_whupdate.add_argument("--require-approval", action=argparse.BooleanOptionalAction, default=None)
    p_whupdate_en = p_whupdate.add_mutually_exclusive_group()
    p_whupdate_en.add_argument("--enable", action="store_true", default=False)
    p_whupdate_en.add_argument("--disable", action="store_true", default=False)
    p_whupdate.add_argument("--json", action="store_true")
    p_whupdate.set_defaults(func=_cmd_webhooks_update)

    p_whrotate = webhooks_sub.add_parser(
        "rotate-secret", help="Rotate a webhook secret and print the new one-time secret"
    )
    p_whrotate.add_argument("webhook_id")
    p_whrotate.add_argument("--json", action="store_true")
    p_whrotate.set_defaults(func=_cmd_webhooks_rotate_secret)

    p_whdelete = webhooks_sub.add_parser("delete", help="Delete a webhook and its event history")
    p_whdelete.add_argument("webhook_id")
    p_whdelete.add_argument("--json", action="store_true")
    p_whdelete.set_defaults(func=_cmd_webhooks_delete)

    p_whevents = webhooks_sub.add_parser("events", help="List inbound webhook events")
    p_whevents.add_argument("--webhook", dest="webhook_id", default=None)
    p_whevents.add_argument(
        "--status",
        choices=["held", "approved", "dispatching", "dispatched", "rejected", "failed", "filtered"],
        default=None,
    )
    p_whevents.add_argument("--limit", type=int, default=100)
    p_whevents.add_argument("--json", action="store_true")
    p_whevents.set_defaults(func=_cmd_webhooks_events)

    p_whapprove = webhooks_sub.add_parser("approve", help="Approve and dispatch a held webhook event")
    p_whapprove.add_argument("event_id")
    p_whapprove.add_argument("--json", action="store_true")
    p_whapprove.set_defaults(func=_cmd_webhooks_approve)

    p_whreject = webhooks_sub.add_parser("reject", help="Reject a held webhook event")
    p_whreject.add_argument("event_id")
    p_whreject.add_argument("--json", action="store_true")
    p_whreject.set_defaults(func=_cmd_webhooks_reject)
