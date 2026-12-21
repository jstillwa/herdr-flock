"""Local queued message drain commands (`team messages drain`)."""

from __future__ import annotations

import argparse
import json
import math
import random
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_hub_client,
)
from herdr_team.core.diag_log import (
    DEFAULT_HUB_LOG_BACKUPS,
    DEFAULT_HUB_LOG_MAX_BYTES,
    append_jsonl_event,
    build_diag_record,
    drain_log_paths,
    sanitize_diag_text,
)
from herdr_team.core.time import utc_iso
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
_DEFAULT_WATCH_BACKOFF_MAX_SEC = 60.0
_DEFAULT_IDENTITY_CACHE_TTL_SEC = 60.0
_DEFAULT_ERROR_SUMMARY_INTERVAL_SEC = 300.0
_STOP_WAIT_SLICE_SEC = 1.0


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
    cached_identity: bool = False,
    on_identity_refresh: Callable[[IdentityContext], None] | None = None,
) -> dict[str, Any]:
    """Drain queued hub messages addressed to this machine's core via the delivery engine."""
    eff_limit = max(1, int(limit))
    raw_queued = list(hub_client.list_messages(status="queued", limit=eff_limit, order="asc") or [])

    if identity_ctx is None:
        id_ctx = discover_identity_context(hc_runner=hc_runner)
        if on_identity_refresh is not None:
            on_identity_refresh(id_ctx)
    elif cached_identity:
        tentative_local, _ = _filter_local_canonical_messages(raw_queued, identity_ctx.own_machine)
        if tentative_local or bool(pending_acks):
            id_ctx = discover_identity_context(hc_runner=hc_runner)
            if on_identity_refresh is not None:
                on_identity_refresh(id_ctx)
        else:
            id_ctx = identity_ctx
    else:
        id_ctx = identity_ctx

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

    raw_delivering = list(hub_client.list_messages(status="delivering", limit=eff_limit, order="asc") or [])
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


def _default_watch_jitter(delay: float) -> float:
    return delay * random.uniform(0.9, 1.1)  # nosec B311  # non-cryptographic retry jitter


def _compute_watch_delay(
    interval_sec: float,
    backoff_max_sec: float,
    consecutive_errors: int,
    jitter_fn: Callable[[float], float],
) -> float:
    if consecutive_errors <= 0:
        return interval_sec
    eff_max = max(interval_sec, backoff_max_sec)
    raw_delay = min(eff_max, interval_sec * (2 ** min(consecutive_errors - 1, 10)))
    try:
        jittered = float(jitter_fn(raw_delay))
    except Exception:
        return raw_delay
    if not math.isfinite(jittered):
        return raw_delay
    return max(interval_sec, min(eff_max, jittered))


def _wait_watch_delay(
    delay: float,
    stop: threading.Event,
    sleep_fn: Callable[[float], Any] | None,
) -> bool:
    """Wait up to `delay` seconds; return True if stopped early."""
    if sleep_fn is not None:
        sleep_fn(delay)
        return stop.is_set()
    remaining = max(0.0, float(delay))
    while remaining > 0.0 and not stop.is_set():
        chunk = min(remaining, _STOP_WAIT_SLICE_SEC)
        if stop.wait(chunk):
            return True
        remaining -= chunk
    return stop.is_set()


def _safe_callback(fn: Callable[..., Any] | None, *args: Any) -> None:
    if fn is None:
        return
    try:
        fn(*args)
    except OSError:
        pass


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
    on_error_event: Callable[[dict[str, Any]], None] | None = None,
    on_recovery: Callable[[dict[str, Any]], None] | None = None,
    backoff_max_sec: float = _DEFAULT_WATCH_BACKOFF_MAX_SEC,
    identity_cache_ttl_sec: float = _DEFAULT_IDENTITY_CACHE_TTL_SEC,
    jitter_fn: Callable[[float], float] | None = None,
    monotonic_fn: Callable[[], float] | None = None,
    collect_ticks: bool | None = None,
) -> list[dict[str, Any]]:
    """Continuously drain queued messages for this core with idle identity cache and backoff."""
    if not math.isfinite(interval_sec) or interval_sec < _MIN_DRAIN_INTERVAL_SEC:
        raise CliError(
            f"Interval must be a finite number >= {_MIN_DRAIN_INTERVAL_SEC}s, got {interval_sec}",
            payload={"error": "invalid_interval", "interval_sec": interval_sec},
        )
    if not math.isfinite(backoff_max_sec) or backoff_max_sec < 0:
        raise CliError(
            f"Backoff max must be a finite number >= 0, got {backoff_max_sec}",
            payload={"error": "invalid_backoff", "backoff_max_sec": backoff_max_sec},
        )
    if not math.isfinite(identity_cache_ttl_sec) or identity_cache_ttl_sec < 0:
        raise CliError(
            f"Identity cache TTL must be a finite number >= 0, got {identity_cache_ttl_sec}",
            payload={"error": "invalid_identity_cache_ttl", "identity_cache_ttl_sec": identity_cache_ttl_sec},
        )

    stop = stop_event or threading.Event()
    mono = monotonic_fn or time.monotonic
    eff_jitter = jitter_fn or _default_watch_jitter
    should_collect = (max_ticks is not None) if collect_ticks is None else bool(collect_ticks)
    pending_acks: dict[str, dict[str, Any]] = {}
    ticks: list[dict[str, Any]] = []
    tick_count = 0

    cached_id_ctx: IdentityContext | None = None
    cached_id_at = 0.0
    consecutive_errors = 0
    outage_started_at: float | None = None
    last_error_text = ""

    def _remember_identity(ctx_obj: IdentityContext) -> None:
        nonlocal cached_id_ctx, cached_id_at
        cached_id_ctx = ctx_obj
        cached_id_at = mono()

    while not stop.is_set():
        tick_count += 1
        now_m = mono()
        use_cached = (
            cached_id_ctx is not None
            and identity_cache_ttl_sec > 0
            and 0.0 <= (now_m - cached_id_at) < identity_cache_ttl_sec
        )
        res: dict[str, Any] | None = None
        tick_exc: Exception | None = None
        try:
            res = drain_local_messages_once(
                hub_client,
                hc_runner=hc_runner,
                hc_sender=hc_sender,
                dry_run=dry_run,
                limit=limit,
                pending_acks=pending_acks,
                identity_ctx=cached_id_ctx if use_cached else None,
                cached_identity=use_cached,
                on_identity_refresh=_remember_identity,
            )
        except (HubError, HerdrError, IdentityError, OSError, subprocess.TimeoutExpired) as exc:
            tick_exc = exc
            if isinstance(exc, (IdentityError, HerdrError, subprocess.TimeoutExpired, OSError)):
                cached_id_ctx = None

        if tick_exc is None and res is not None:
            if should_collect:
                ticks.append(res)
            if consecutive_errors > 0:
                outage_sec = max(0.0, mono() - (outage_started_at if outage_started_at is not None else now_m))
                recovery_info = {
                    "error_count": consecutive_errors,
                    "outage_sec": round(outage_sec, 1),
                    "last_error": last_error_text,
                }
                consecutive_errors = 0
                outage_started_at = None
                last_error_text = ""
                _safe_callback(on_recovery, recovery_info)
            _safe_callback(on_tick, res)
            delay = interval_sec
        elif tick_exc is not None:
            if consecutive_errors == 0:
                outage_started_at = mono()
            consecutive_errors += 1
            last_error_text = str(tick_exc)
            delay = _compute_watch_delay(interval_sec, backoff_max_sec, consecutive_errors, eff_jitter)
            _safe_callback(on_error, tick_exc)
            _safe_callback(
                on_error_event,
                {
                    "exc": tick_exc,
                    "consecutive_errors": consecutive_errors,
                    "backoff_sec": round(delay, 2),
                    "now_mono": mono(),
                },
            )
        else:
            delay = interval_sec

        if max_ticks is not None and tick_count >= max_ticks:
            break
        if stop.is_set():
            break
        if _wait_watch_delay(delay, stop, sleep_fn):
            break

    return ticks


class _DrainWatchEmitter:
    """Coalesce repeated watch errors and fan out structured events to text/JSON and drain.log.jsonl."""

    def __init__(
        self,
        *,
        as_json: bool = False,
        jsonl_path: Path | None = None,
        summary_interval_sec: float = _DEFAULT_ERROR_SUMMARY_INTERVAL_SEC,
    ) -> None:
        self.as_json = as_json
        self.jsonl_path = jsonl_path
        self.summary_interval_sec = max(1.0, float(summary_interval_sec))
        self._last_sig: tuple[str, int] | None = None
        self._suppressed = 0
        self._last_emit_mono = 0.0

    @staticmethod
    def _error_signature(exc: Exception) -> tuple[str, int]:
        raw_status = getattr(exc, "status_code", 0)
        status = int(raw_status) if isinstance(raw_status, int) else 0
        return (type(exc).__name__, status)

    def _write_jsonl(
        self,
        *,
        ts: str,
        level: str,
        event: str,
        detail: str,
        error: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        if self.jsonl_path is None:
            return
        record = build_diag_record(
            source="drain",
            level=level,
            event=event,
            ts=ts,
            error=error,
            detail=detail,
            extra=extra,
        )
        try:
            append_jsonl_event(
                self.jsonl_path,
                record,
                max_bytes=DEFAULT_HUB_LOG_MAX_BYTES,
                backup_count=DEFAULT_HUB_LOG_BACKUPS,
            )
        except OSError:
            pass

    @staticmethod
    def _safe_print(text: str, *, err: bool = False) -> None:
        try:
            print(text, file=sys.stderr if err else sys.stdout, flush=True)
        except OSError:
            pass

    def emit_tick(self, res: dict[str, Any]) -> None:
        if not (res.get("dry_run") or res.get("delivered") or res.get("failed") or res.get("errors")):
            return
        ts = utc_iso()
        failed_cnt = len(res.get("failed") or [])
        err_list = list(res.get("errors") or [])
        delivered_cnt = len(res.get("delivered") or [])
        has_err = failed_cnt > 0 or bool(err_list)
        level = "error" if has_err else "info"
        summary_line = (
            f"own={res.get('own_machine', '')} checked={res.get('checked', 0)} "
            f"delivered={delivered_cnt} failed={failed_cnt} deferred={res.get('deferred', 0)}"
        )
        if err_list:
            summary_line += f" errors={len(err_list)}"
        if self.as_json:
            payload = {**res, "ts": ts, "event": "drain_tick"}
            self._safe_print(json.dumps(payload), err=False)
        else:
            formatted = _format_drain_summary(res)
            prefix = f"{ts} {'ERROR' if has_err else 'INFO'} "
            lines = formatted.splitlines()
            out_lines = [f"{prefix}{lines[0]}", *lines[1:]] if lines else [prefix.strip()]
            self._safe_print("\n".join(out_lines), err=False)
        detail = sanitize_diag_text(f"{summary_line}; {err_list[0]}" if err_list else summary_line)
        self._write_jsonl(
            ts=ts,
            level=level,
            event="drain_tick",
            detail=detail,
            error="delivery_error" if has_err else "",
            extra={
                "delivered": delivered_cnt,
                "failed": failed_cnt,
                "deferred": int(res.get("deferred", 0) or 0),
                "errors": len(err_list),
            },
        )

    def emit_error_event(self, info: dict[str, Any]) -> None:
        exc = info["exc"]
        now_m = float(info.get("now_mono") or time.monotonic())
        backoff_sec = float(info.get("backoff_sec") or 0.0)
        sig = self._error_signature(exc)
        exc_text = sanitize_diag_text(str(exc) or type(exc).__name__)
        is_timeout = "timed out" in exc_text.lower() or "timeout" in exc_text.lower()

        if self._last_sig == sig:
            if (now_m - self._last_emit_mono) < self.summary_interval_sec:
                self._suppressed += 1
                return
            suppressed = self._suppressed
            self._suppressed = 0
            self._last_emit_mono = now_m
            ts = utc_iso()
            event_name = "drain_error_summary"
            detail = (
                f"drain tick still failing ({suppressed} suppressed in last "
                f"{int(self.summary_interval_sec)}s; backoff={backoff_sec:g}s): {exc_text}"
            )
            if self.as_json:
                self._safe_print(
                    json.dumps(
                        {
                            "ts": ts,
                            "event": event_name,
                            "error": str(exc),
                            "suppressed": suppressed,
                            "backoff_sec": backoff_sec,
                        }
                    ),
                    err=True,
                )
            else:
                self._safe_print(f"{ts} ERROR {detail}", err=True)
            self._write_jsonl(
                ts=ts,
                level="error",
                event=event_name,
                error="timeout" if is_timeout else sig[0],
                detail=detail,
                extra={"suppressed": suppressed, "backoff_sec": backoff_sec},
            )
            return

        prev_suppressed = self._suppressed
        self._last_sig = sig
        self._suppressed = 0
        self._last_emit_mono = now_m
        ts = utc_iso()
        event_name = "drain_timeout" if is_timeout else "drain_error"
        suffix = f" ({prev_suppressed} prior suppressed)" if prev_suppressed > 0 else ""
        detail = f"drain tick error{suffix} (backoff={backoff_sec:g}s): {exc_text}"
        if self.as_json:
            self._safe_print(
                json.dumps(
                    {
                        "ts": ts,
                        "event": event_name,
                        "error": str(exc),
                        "suppressed": prev_suppressed,
                        "backoff_sec": backoff_sec,
                    }
                ),
                err=True,
            )
        else:
            self._safe_print(f"{ts} ERROR {detail}", err=True)
        self._write_jsonl(
            ts=ts,
            level="error",
            event=event_name,
            error="timeout" if is_timeout else sig[0],
            detail=detail,
            extra={"suppressed": prev_suppressed, "backoff_sec": backoff_sec},
        )

    def emit_recovery(self, info: dict[str, Any]) -> None:
        ts = utc_iso()
        err_cnt = int(info.get("error_count") or 0)
        outage_sec = float(info.get("outage_sec") or 0.0)
        suppressed = self._suppressed
        self._last_sig = None
        self._suppressed = 0
        self._last_emit_mono = 0.0
        detail = f"drain recovered after {err_cnt} consecutive errors over {outage_sec:g}s"
        if self.as_json:
            self._safe_print(
                json.dumps(
                    {
                        "ts": ts,
                        "event": "drain_recovered",
                        "error_count": err_cnt,
                        "outage_sec": outage_sec,
                        "suppressed": suppressed,
                    }
                ),
                err=False,
            )
        else:
            self._safe_print(f"{ts} INFO {detail}", err=False)
        self._write_jsonl(
            ts=ts,
            level="info",
            event="drain_recovered",
            detail=detail,
            extra={"error_count": err_cnt, "outage_sec": outage_sec, "suppressed": suppressed},
        )


def _cmd_messages_drain(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    interval = float(args.interval)
    if not math.isfinite(interval) or interval < _MIN_DRAIN_INTERVAL_SEC:
        raise CliError(
            f"--interval must be a finite number >= {_MIN_DRAIN_INTERVAL_SEC}s, got {interval}",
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

        _, jsonl_path = drain_log_paths()
        emitter = _DrainWatchEmitter(as_json=as_json, jsonl_path=jsonl_path)

        try:
            watch_local_messages(
                eff_hub,
                interval_sec=interval,
                hc_runner=ctx.hc_runner,
                dry_run=bool(args.dry_run),
                limit=limit,
                stop_event=stop_event,
                on_tick=emitter.emit_tick,
                on_error_event=emitter.emit_error_event,
                on_recovery=emitter.emit_recovery,
                collect_ticks=False,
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
