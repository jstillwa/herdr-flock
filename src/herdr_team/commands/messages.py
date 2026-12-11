"""Local queued message drain commands (`team messages drain`)."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.delivery import (
    DEFAULT_BACKOFF_BASE_SEC as _DEFAULT_BACKOFF_BASE_SEC,
)
from herdr_team.delivery import (
    DEFAULT_BACKOFF_MAX_SEC as _DEFAULT_BACKOFF_MAX_SEC,
)
from herdr_team.delivery import (
    DEFAULT_MAX_ATTEMPTS as _DEFAULT_MAX_ATTEMPTS,
)
from herdr_team.delivery import (
    DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_LEASE_SEC,
)
from herdr_team.delivery import HubClientStoreAdapter, drain_batch, flush_pending_message_acks
from herdr_team.herdr import HcRunner, HerdrError, hc_ls, hc_send
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    discover_identity_context,
    is_canonical_terminal,
    parse_canonical_terminal,
)

_DEFAULT_DRAIN_INTERVAL_SEC = 5.0
_MIN_DRAIN_INTERVAL_SEC = 0.5


def _filter_local_canonical_messages(
    rows: Sequence[Any],
    own_machine: str,
) -> tuple[list[dict[str, Any]], int]:
    matched: list[dict[str, Any]] = []
    skipped = 0
    for msg in rows:
        if not isinstance(msg, dict):
            continue
        if msg.get("identity_state", "canonical") != "canonical":
            skipped += 1
            continue
        to_addr = str(msg.get("to_addr") or "").strip()
        if not is_canonical_terminal(to_addr):
            skipped += 1
            continue
        target_machine, _ = parse_canonical_terminal(to_addr)
        if target_machine != own_machine:
            skipped += 1
            continue
        matched.append(msg)
    matched.sort(key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))
    return matched, skipped


def drain_local_messages_once(
    hub_client: HubClient,
    *,
    hc_runner: HcRunner | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    dry_run: bool = False,
    limit: int = 500,
    lease_sec: float = _DEFAULT_LEASE_SEC,
    ack_retries: int = 3,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    backoff_base_sec: float = _DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = _DEFAULT_BACKOFF_MAX_SEC,
    now_ts: datetime | None = None,
    pending_acks: dict[str, dict[str, Any]] | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Drain queued hub messages addressed to this machine's core via the delivery engine."""
    eff_limit = max(1, int(limit))
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    own_machine = id_ctx.own_machine

    adapter = HubClientStoreAdapter(
        hub_client,
        strict_identity=True,
        pending_acks=pending_acks,
        owner=f"cli-drain:{own_machine}",
        lease_sec=lease_sec,
        max_attempts=max_attempts,
        ack_retries=ack_retries,
    )

    raw_queued = list(hub_client.list_messages(status="queued", limit=eff_limit) or [])
    local_queued, pre_skipped = _filter_local_canonical_messages(raw_queued, own_machine)

    if dry_run:
        delivered, failed, errors = flush_pending_message_acks(adapter, local_machine=own_machine)
        return {
            "own_machine": own_machine,
            "dry_run": True,
            "checked": len(local_queued),
            "queued": [
                {
                    "id": str(m.get("id") or ""),
                    "to_addr": str(m.get("to_addr") or ""),
                    "to_agent": str(m.get("to_agent") or ""),
                    "from_addr": str(m.get("from_addr") or ""),
                    "from_agent": str(m.get("from_agent") or ""),
                    "mode": str(m.get("mode") or "send"),
                    "kind": str(m.get("kind") or "request"),
                    "attempts": int(m.get("attempts") or 0),
                    "created_at": str(m.get("created_at") or ""),
                    "body_preview": str(m.get("body") or "")[:120],
                }
                for m in local_queued
            ],
            "delivered": delivered,
            "failed": failed,
            "deferred": 0,
            "skipped": pre_skipped,
            "errors": errors,
        }

    if not local_queued:
        delivered, failed, errors = flush_pending_message_acks(adapter, local_machine=own_machine)
        return {
            "own_machine": own_machine,
            "dry_run": False,
            "checked": 0,
            "delivered": delivered,
            "failed": failed,
            "deferred": 0,
            "skipped": pre_skipped,
            "errors": errors,
        }

    raw_delivering = list(hub_client.list_messages(status="delivering", limit=eff_limit) or [])
    local_delivering, _ = _filter_local_canonical_messages(raw_delivering, own_machine)
    adapter._queued_messages = local_queued
    adapter._delivering_messages = local_delivering
    for m in local_queued:
        if m.get("id"):
            adapter._messages_by_id[str(m["id"])] = m

    snapshot = hc_ls(all_terminals=True, runner=hc_runner)
    enriched_snapshot = id_ctx.enrich_snapshot(snapshot, complete_machines=[own_machine])

    def _make_local_sender(claimed_msgs: Sequence[dict[str, Any]], term_status: str) -> Callable[[str, str], Any]:
        mode = str(claimed_msgs[0].get("mode") or "send") if claimed_msgs else "send"
        if_status = "idle" if (term_status == "idle" and mode != "steer") else None
        return lambda addr, text, _if=if_status: hc_send(addr, text, if_status=_if, runner=hc_runner)

    batch_res = drain_batch(
        adapter,
        enriched_snapshot,
        hc_sender=hc_sender,
        hc_sender_factory=_make_local_sender,
        hub_machine=own_machine,
        identity_ctx=id_ctx,
        strict_identity=True,
        max_attempts=max_attempts,
        lease_sec=lease_sec,
        ack_retries=ack_retries,
        now_ts=now_ts,
        backoff_base_sec=backoff_base_sec,
        backoff_max_sec=backoff_max_sec,
        batch_reports=False,
    )
    return {
        "own_machine": own_machine,
        "dry_run": False,
        "checked": batch_res["checked"],
        "delivered": batch_res["delivered"],
        "failed": batch_res["failed"],
        "deferred": batch_res["deferred"],
        "skipped": pre_skipped + batch_res["skipped"],
        "errors": [*batch_res["errors"], *adapter.claim_errors],
    }


def _format_drain_summary(data: dict[str, Any]) -> str:
    own = data.get("own_machine", "")
    if data.get("dry_run"):
        queued = data.get("queued") or []
        lines = [f"own={own} queued_for_us={len(queued)} (dry-run)"]
        for item in queued:
            lines.append(f"  {item.get('id', '')} -> {item.get('to_addr', '')} | {item.get('body_preview', '')}")
        return "\n".join(lines)
    delivered = data.get("delivered") or []
    failed = data.get("failed") or []
    errors = data.get("errors") or []
    parts = [
        f"own={own}",
        f"checked={data.get('checked', 0)}",
        f"delivered={len(delivered)}",
        f"failed={len(failed)}",
        f"deferred={data.get('deferred', 0)}",
    ]
    if errors:
        parts.append(f"errors={len(errors)}")
    lines = [" ".join(parts)]
    for err in errors:
        lines.append(f"  error: {err}")
    return "\n".join(lines)


def watch_local_messages(
    hub_client: HubClient,
    *,
    interval_sec: float = _DEFAULT_DRAIN_INTERVAL_SEC,
    hc_runner: HcRunner | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    dry_run: bool = False,
    limit: int = 500,
    stop_event: threading.Event | None = None,
    sleep_fn: Callable[[float], Any] | None = None,
    max_ticks: int | None = None,
    on_tick: Callable[[dict[str, Any]], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
) -> list[dict[str, Any]]:
    """Continuously drain queued messages for this core every `interval_sec` seconds."""
    if interval_sec < _MIN_DRAIN_INTERVAL_SEC:
        raise CliError(
            f"Interval must be at least {_MIN_DRAIN_INTERVAL_SEC}s, got {interval_sec}",
            payload={"error": "invalid_interval", "interval_sec": interval_sec},
        )
    stop = stop_event or threading.Event()
    pending_acks: dict[str, dict[str, Any]] = {}
    ticks: list[dict[str, Any]] = []
    tick_count = 0

    while not stop.is_set():
        tick_count += 1
        try:
            res = drain_local_messages_once(
                hub_client,
                hc_runner=hc_runner,
                hc_sender=hc_sender,
                dry_run=dry_run,
                limit=limit,
                pending_acks=pending_acks,
            )
            ticks.append(res)
            if on_tick is not None:
                on_tick(res)
        except (HubError, HerdrError, IdentityError, OSError, subprocess.TimeoutExpired) as exc:
            if on_error is not None:
                on_error(exc)

        if max_ticks is not None and tick_count >= max_ticks:
            break
        if stop.is_set():
            break
        if sleep_fn is not None:
            sleep_fn(interval_sec)
        elif stop.wait(interval_sec):
            break

    return ticks


def _cmd_messages_drain(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    interval = float(args.interval)
    if interval < _MIN_DRAIN_INTERVAL_SEC:
        raise CliError(
            f"--interval must be at least {_MIN_DRAIN_INTERVAL_SEC}s, got {interval}",
            payload={"error": "invalid_interval", "interval": interval},
        )
    limit = max(1, int(args.limit))

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        if not args.watch:
            res = drain_local_messages_once(
                eff_hub,
                hc_runner=ctx.hc_runner,
                dry_run=bool(args.dry_run),
                limit=limit,
            )
            _print_output(res, as_json, _format_drain_summary)
            return 0

        stop_event = threading.Event()

        def _handle_sig(_signum: int, _frame: Any) -> None:
            stop_event.set()

        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM)
        in_main = threading.current_thread() is threading.main_thread()
        if in_main:
            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)

        def _emit_tick(res: dict[str, Any]) -> None:
            if res.get("dry_run") or res.get("delivered") or res.get("failed") or res.get("errors"):
                if as_json:
                    print(json.dumps(res), flush=True)
                else:
                    print(_format_drain_summary(res), flush=True)

        def _emit_err(exc: Exception) -> None:
            if as_json:
                print(json.dumps({"error": str(exc)}), file=sys.stderr, flush=True)
            else:
                print(f"drain tick error: {exc}", file=sys.stderr, flush=True)

        try:
            watch_local_messages(
                eff_hub,
                interval_sec=interval,
                hc_runner=ctx.hc_runner,
                dry_run=bool(args.dry_run),
                limit=limit,
                stop_event=stop_event,
                on_tick=_emit_tick,
                on_error=_emit_err,
            )
        finally:
            if in_main:
                signal.signal(signal.SIGINT, prev_int)
                signal.signal(signal.SIGTERM, prev_term)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_msgs = subparsers.add_parser(
        "messages",
        help="Drain queued messages addressed to this machine's core",
    )
    msg_sub = p_msgs.add_subparsers(dest="messages_command", required=True)
    p_drain = msg_sub.add_parser(
        "drain",
        help="Deliver queued hub messages addressed to this machine's local core",
    )
    p_drain.add_argument(
        "--watch",
        action="store_true",
        help="Poll continuously until interrupted (for per-machine background drain)",
    )
    p_drain.add_argument(
        "--interval",
        type=float,
        default=_DEFAULT_DRAIN_INTERVAL_SEC,
        help=f"Poll interval in seconds when --watch is set (default: {_DEFAULT_DRAIN_INTERVAL_SEC:g})",
    )
    p_drain.add_argument(
        "--dry-run",
        action="store_true",
        help="List queued messages targeting this core without claiming or sending",
    )
    p_drain.add_argument(
        "--limit",
        type=int,
        default=500,
        help="Maximum queued messages to inspect per tick (default: 500)",
    )
    p_drain.add_argument("--json", action="store_true")
    p_drain.set_defaults(func=_cmd_messages_drain)
