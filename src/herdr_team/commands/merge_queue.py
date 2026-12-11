"""Serialized worktree merge queue CLI commands (`team merge-queue`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)


def _fmt_merge_queue_item(item: dict[str, Any]) -> str:
    iid = item.get("id", "")
    status = item.get("status", "")
    phase = item.get("phase", "")
    branch = item.get("branch", "")
    base_branch = item.get("base_branch", "main")
    bead = item.get("bead_id", "")
    repo = item.get("repo", "")
    st = status if status == phase else f"{status}/{phase}"
    parts = [f"{iid}\t{st}\t{branch} -> {base_branch}"]
    if bead:
        parts.append(f"bead={bead}")
    if item.get("verify_cmd"):
        parts.append(f"verify={item['verify_cmd']}")
    if item.get("merge_commit"):
        parts.append(f"commit={str(item['merge_commit'])[:12]}")
    if item.get("error_code"):
        parts.append(f"err={item['error_code']}")
    if item.get("bounced_to"):
        parts.append(f"bounced_to={item['bounced_to']}")
    if repo:
        parts.append(repo)
    return "\t".join(parts)


def _fmt_merge_queue_list(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(merge queue empty)"
    return "\n".join(_fmt_merge_queue_item(item) for item in rows)


def _fmt_verify_cmds(cmds: dict[str, str]) -> str:
    if not cmds:
        return "(no repo verify commands configured)"
    return "\n".join(f"{repo}\t{cmd}" for repo, cmd in sorted(cmds.items()))


def _cmd_mq_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        rows = eff_hub.list_merge_queue(
            repo=args.repo,
            status=args.status,
            bead_id=args.bead,
            limit=args.limit,
        )
        _print_output(rows, as_json, _fmt_merge_queue_list)
        return 0


def _cmd_mq_enqueue(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        item = eff_hub.enqueue_merge_queue(
            target_id=args.target_id,
            base_branch=args.into or "",
            verify_cmd=args.verify_cmd or "",
            allow_unverified=bool(args.allow_unverified),
            close_on_merge=bool(args.close),
            yes=bool(args.yes),
            auto_process=not bool(args.no_auto),
        )
        _print_output(item, as_json, lambda it: f"Queued merge {it['id']}: {_fmt_merge_queue_item(it)}")
        return 0


def _cmd_mq_process(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.process_merge_queue(
            item_id=args.item_id,
            repo=args.repo,
            verify_timeout_sec=args.timeout,
        )
        if as_json:
            _print_output(res, True)
        elif not res.get("processed"):
            _print_output(res, False, lambda d: f"Nothing processed ({d.get('reason', 'empty')})")
        else:
            item = res.get("item") or {}
            _print_output(res, False, lambda _: f"Processed: {_fmt_merge_queue_item(item)}")
        return 0


def _cmd_mq_retry(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        item = eff_hub.retry_merge_queue_item(
            args.item_id,
            verify_cmd=args.verify_cmd,
            allow_unverified=(True if args.allow_unverified else None),
            auto_process=not bool(args.no_auto),
        )
        _print_output(item, as_json, lambda it: f"Re-queued merge {it['id']}: {_fmt_merge_queue_item(it)}")
        return 0


def _cmd_mq_cancel(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        item = eff_hub.cancel_merge_queue_item(args.item_id)
        _print_output(item, as_json, lambda it: f"Cancelled merge {it['id']}: {_fmt_merge_queue_item(it)}")
        return 0


def _cmd_mq_verify_cmd(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    repo = (args.repo or "").strip()
    cmd = args.cmd
    clear = bool(args.clear)
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        if clear:
            if not repo:
                raise CliError("repo argument is required with --clear", payload={"error": "missing_repo"})
            updated = eff_hub.set_repo_verify_cmds({repo: None})
            cmds = dict(updated.get("repo_verify_cmds") or {})
            _print_output(cmds, as_json, _fmt_verify_cmds)
            return 0
        if repo and cmd is not None:
            clean_cmd = cmd.strip()
            if not clean_cmd:
                raise CliError(
                    "Verification command cannot be empty (use --clear to remove)",
                    payload={"error": "empty_verify_cmd"},
                )
            updated = eff_hub.set_repo_verify_cmds({repo: clean_cmd})
            cmds = dict(updated.get("repo_verify_cmds") or {})
            _print_output(cmds, as_json, _fmt_verify_cmds)
            return 0
        settings = eff_hub.get_settings()
        cmds = dict(settings.get("repo_verify_cmds") or {})
        _print_output(cmds, as_json, _fmt_verify_cmds)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_mq = subparsers.add_parser("merge-queue", help="Manage hub-serialized worktree merge queue")
    mq_sub = p_mq.add_subparsers(dest="mq_command", required=True)

    p_list = mq_sub.add_parser("list", help="List merge queue items")
    p_list.add_argument("--repo", default=None)
    p_list.add_argument(
        "--status", default=None, help="Filter by status (queued, processing, merged, bounced, cancelled)"
    )
    p_list.add_argument("--bead", default=None)
    p_list.add_argument("--limit", type=int, default=200)
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_mq_list)

    p_enq = mq_sub.add_parser("enqueue", help="Enqueue a run or bead branch into the merge queue")
    p_enq.add_argument("target_id", help="Run ID or bead ID to enqueue")
    p_enq.add_argument("--into", default=None, help="Target base branch (default: run base_branch or main)")
    p_enq.add_argument(
        "--verify-cmd", default=None, help="Verification command to run after rebasing onto base ('none' to opt out)"
    )
    p_enq.add_argument(
        "--allow-unverified", action="store_true", help="Allow fast-forward when no verification command is configured"
    )
    p_enq.add_argument("--close", action="store_true", help="Close linked bead as done after verified merge")
    p_enq.add_argument("--yes", action="store_true", help="Proceed even when the run worktree has uncommitted changes")
    p_enq.add_argument(
        "--no-auto", action="store_true", help="Enqueue without immediately starting background processing"
    )
    p_enq.add_argument("--json", action="store_true")
    p_enq.set_defaults(func=_cmd_mq_enqueue)

    p_proc = mq_sub.add_parser("process", help="Process the next ready merge queue item (or a specific ID)")
    p_proc.add_argument("item_id", nargs="?", default=None)
    p_proc.add_argument("--repo", default=None)
    p_proc.add_argument("--timeout", type=float, default=None, help="Verification timeout in seconds")
    p_proc.add_argument("--json", action="store_true")
    p_proc.set_defaults(func=_cmd_mq_process)

    p_retry = mq_sub.add_parser("retry", help="Re-queue a bounced or cancelled merge queue item")
    p_retry.add_argument("item_id")
    p_retry.add_argument(
        "--verify-cmd", default=None, help="Optional override verification command ('none' to opt out)"
    )
    p_retry.add_argument(
        "--allow-unverified", action="store_true", help="Allow fast-forward when no verification command is configured"
    )
    p_retry.add_argument("--no-auto", action="store_true")
    p_retry.add_argument("--json", action="store_true")
    p_retry.set_defaults(func=_cmd_mq_retry)

    p_cancel = mq_sub.add_parser("cancel", help="Cancel a queued or bounced merge queue item")
    p_cancel.add_argument("item_id")
    p_cancel.add_argument("--json", action="store_true")
    p_cancel.set_defaults(func=_cmd_mq_cancel)

    p_vc = mq_sub.add_parser("verify-cmd", help="List or set per-repo verification commands on the hub")
    p_vc.add_argument("repo", nargs="?", default=None, help="Repository path (or 'default')")
    p_vc.add_argument("cmd", nargs="?", default=None, help="Shell verification command to run after rebase")
    p_vc.add_argument("--clear", action="store_true", help="Remove configured verification command for repo")
    p_vc.add_argument("--json", action="store_true")
    p_vc.set_defaults(func=_cmd_mq_verify_cmd)
