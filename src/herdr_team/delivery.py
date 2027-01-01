"""Canonical queued message delivery engine (hub-free core)."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from herdr_team._delivery_helpers import (
    BOUNCE_BODY_PREFIX,
    BOUNCE_REPORT_PREFIX,
    DEFAULT_BACKOFF_BASE_SEC,
    DEFAULT_BACKOFF_MAX_SEC,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MESSAGE_LEASE_SEC,
    MAX_BATCH_BYTES,
    UNDELIVERABLE_EXITED_ERROR,
    HubClientStoreAdapter,
    ack_delivery_with_retry,
    compute_next_retry_at,
    compute_retry_delay_sec,
    flush_pending_message_acks,
    format_batched_report_body,
    format_exited_bounce_body,
    is_bounce_message,
    post_exited_bounce_message,
    prepare_queued_delivery_batch,
    record_pending_ack,
    resolve_exited_bounce_plan,
)
from herdr_team.core.time import (
    normalize_utc as _normalize_utc,
)
from herdr_team.core.time import (
    parse_iso as _parse_iso_utc,
)
from herdr_team.core.time import (
    utc_iso as _format_utc_iso,
)
from herdr_team.dispatch import invoke_hc_sender_result
from herdr_team.herdr import format_timeout_error, hc_send
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    IdentityContext,
    UnreachableMachineError,
    is_canonical_terminal,
    validate_snapshot_envelope,
)
from herdr_team.protocol_refresh import apply_refresh_to_send
from herdr_team.terminals import (
    TerminalIndex,
    extract_status,
    resolve_message_target,
)

__all__ = [
    "BOUNCE_BODY_PREFIX",
    "BOUNCE_REPORT_PREFIX",
    "DEFAULT_BACKOFF_BASE_SEC",
    "DEFAULT_BACKOFF_MAX_SEC",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MESSAGE_LEASE_SEC",
    "MAX_BATCH_BYTES",
    "UNDELIVERABLE_EXITED_ERROR",
    "ClaimedSendOutcome",
    "HubClientStoreAdapter",
    "MessageStorePort",
    "RefreshAckFn",
    "RefreshPrepareFn",
    "ack_delivery_with_retry",
    "build_hub_client_refresh_callbacks",
    "compute_next_retry_at",
    "compute_retry_delay_sec",
    "deliver_claimed_messages",
    "deliver_one",
    "drain_batch",
    "flush_pending_message_acks",
    "format_batched_report_body",
    "format_exited_bounce_body",
    "is_bounce_message",
    "post_exited_bounce_message",
    "prepare_queued_delivery_batch",
    "record_pending_ack",
    "resolve_exited_bounce_plan",
    "send_with_client_refresh",
]

logger = logging.getLogger("herdr_team.delivery")
RefreshPrepareFn = Callable[[str], Mapping[str, Any] | None]
RefreshAckFn = Callable[[str, int, int, str, int], Any]


@runtime_checkable
class MessageStorePort(Protocol):
    """Persistence port required by the unified message delivery engine."""

    strict_identity: bool

    def reclaim_expired_message_leases(self, now_iso: str | None = None) -> list[str]: ...
    def list_delivering_messages(self, limit: int = 200) -> list[dict[str, Any]]: ...
    def list_queued_messages(self, limit: int = 200) -> list[dict[str, Any]]: ...
    def queued_delivery_heads(self, index: TerminalIndex, limit: int = 200) -> list[dict[str, Any]]: ...
    def list_active_runs(self) -> list[dict[str, Any]]: ...
    def list_runs(self, limit: int = 200) -> list[dict[str, Any]]: ...
    def get_message(self, msg_id: str) -> dict[str, Any] | None: ...
    def post_message(
        self,
        *,
        from_addr: str,
        to_addr: str,
        body: str,
        bead_id: str = "",
        run_id: str = "",
        kind: str = "request",
        mode: str = "send",
        status: str = "delivered",
        from_agent: str = "",
        to_agent: str = "",
        project: str = "",
    ) -> dict[str, Any]: ...
    def update_message(
        self, msg_id: str, fields: dict[str, Any], *, only_if_queued: bool = False
    ) -> dict[str, Any] | None: ...
    def claim_message(
        self,
        msg_id: str,
        *,
        owner: str = "hub",
        lease_sec: float = DEFAULT_MESSAGE_LEASE_SEC,
        require_fifo: bool = False,
        target_aliases: Sequence[str] | None = None,
        now_iso: str | None = None,
    ) -> tuple[int, dict[str, Any]]: ...
    def ack_message_delivery(
        self,
        msg_id: str,
        *,
        status: str = "delivered",
        claim_token: str = "",
        last_error: str | None = None,
        recipient_addr: str | None = None,
        local_machine: str = "local",
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        consume_attempt: bool = True,
        next_retry_at: str | None = None,
        bounced_to: str | None = None,
    ) -> tuple[int, dict[str, Any]]: ...


@dataclass(frozen=True)
class ClaimedSendOutcome:
    """Result of invoking hc_sender and acknowledging a claimed message or batch."""

    kind: str  # "ok" | "busy" | "dead" | "error"
    err_msg: str
    delivered: list[dict[str, Any]]
    failed: list[dict[str, Any]]
    errors: list[str]
    any_requeued: bool
    last_ack_code: int | None
    last_updated: dict[str, Any] | None
    last_ack_exc: Exception | None


def _delivery_lock_cm(store: Any) -> AbstractContextManager[Any]:
    lock_fn = getattr(store, "delivery_lock", None)
    return lock_fn() if callable(lock_fn) else (getattr(store, "_delivery_lock", None) or nullcontext())


def _invoke_sender(sender: Callable[[str, str], Any], send_addr: str, send_body: str) -> tuple[bool, str, str]:
    try:
        return invoke_hc_sender_result(sender, send_addr, send_body)
    except subprocess.TimeoutExpired as exc:
        return False, format_timeout_error(exc, cmd=["hc", "send", send_addr]), "error"
    except Exception as exc:
        return False, str(exc), "error"


def build_hub_client_refresh_callbacks(hub_client: Any) -> tuple[RefreshPrepareFn | None, RefreshAckFn | None]:
    """Return `(prepare_fn, ack_fn)` wrappers for a HubClient, or `(None, None)` if unavailable."""
    prep, ack = getattr(hub_client, "prepare_protocol_refresh", None), getattr(hub_client, "ack_protocol_refresh", None)
    if not (callable(prep) and callable(ack)):
        return None, None
    return prep, lambda rid, tok, cmp, rsn, rb: ack(
        rid, target_tokens=tok, target_compactions=cmp, reason=rsn, refresh_bytes=rb
    )


def _apply_safe_refresh(run: Any, mode: str, body: str, prep: Any, ack: Any, send_fn: Any) -> tuple[bool, Any]:
    if run is None or prep is None or ack is None or not run.get("protocol_refresh_pending"):
        return send_fn(body)

    def _prep(rid: str) -> Any:
        try:
            return prep(rid)
        except Exception as exc:
            logger.warning("protocol refresh prepare failed for %s: %s", rid, exc)
            return None

    def _ack(rid: str, tok: int, cmp: int, rsn: str, rb: int) -> None:
        try:
            ack(rid, tok, cmp, rsn, rb)
        except Exception as exc:
            logger.warning("protocol refresh ack failed for %s: %s", rid, exc)

    ok, res, _ = apply_refresh_to_send(run, mode=mode, wire_body=body, prepare_fn=_prep, ack_fn=_ack, send_fn=send_fn)
    return ok, res


def send_with_client_refresh(
    run: Any, hub_client: Any, mode: str, body: str, send_fn: Any, *, prepare_fn: Any = None, ack_fn: Any = None
) -> tuple[bool, Any]:
    """Wrap a direct HubClient-backed send with protocol refresh prepare/ack."""
    if run is None or not run.get("protocol_refresh_pending"):
        return send_fn(body)
    if prepare_fn is None or ack_fn is None:
        prepare_fn, ack_fn = build_hub_client_refresh_callbacks(hub_client)
    return _apply_safe_refresh(run, mode, body, prepare_fn, ack_fn, send_fn)


def _invoke_with_refresh(
    sender: Any, addr: str, body: str, store: Any, idx: Any, key: str, run: Any, mode: str, prep: Any, ack: Any
) -> tuple[bool, str, str]:
    if prep is None and ack is None:
        hooks = getattr(store, "protocol_refresh_hooks", None)
        prep, ack = hooks or build_hub_client_refresh_callbacks(getattr(store, "hub_client", None))
    if run is None and prep is not None and ack is not None and key:
        try:
            active_runs = list(idx.active_runs or store.list_active_runs() or [])
        except Exception as exc:
            logger.warning("protocol refresh run lookup failed for %s: %s", key, exc)
            active_runs = []
        run = idx.match_run(key, runs=active_runs) if active_runs else None
    if run is None or prep is None or ack is None or not run.get("protocol_refresh_pending"):
        return _invoke_sender(sender, addr, body)
    holder: list[tuple[bool, str, str]] = []

    def _do_send(wire_body: str) -> tuple[bool, Any]:
        res = _invoke_sender(sender, addr, wire_body)
        holder.append(res)
        return res[0], res

    ok, _ = _apply_safe_refresh(run, mode, body, prep, ack, _do_send)
    return holder[-1] if holder else (ok, "", "error")


def _should_skip_head(head_to: str, strict_identity: bool) -> bool:
    return (
        head_to == HUMAN_SENTINEL
        or head_to in SERVICE_SENDERS
        or (strict_identity and not is_canonical_terminal(head_to))
    )


def deliver_claimed_messages(
    store: MessageStorePort | Any,
    index: TerminalIndex,
    *,
    claimed_msgs: list[dict[str, Any]],
    claim_token: str,
    send_addr: str,
    send_body: str,
    target_key: str,
    local_machine: str,
    sender: Callable[[str, str], Any],
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ack_retries: int = 3,
    now_dt: datetime | None = None,
    backoff_base_sec: float = DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = DEFAULT_BACKOFF_MAX_SEC,
    bounce_on_dead: bool = True,
    to_addr: str | None = None,
    to_agent: str | None = None,
    project: str | None = None,
    target_run: Mapping[str, Any] | None = None,
    send_mode: str = "",
    prepare_refresh_fn: RefreshPrepareFn | None = None,
    ack_refresh_fn: RefreshAckFn | None = None,
) -> ClaimedSendOutcome:
    """Invoke `sender` once for already-claimed message(s) and ack/backoff/bounce uniformly."""
    ref_dt = _normalize_utc(now_dt)
    eff_mode = send_mode or str((claimed_msgs[0].get("mode") if claimed_msgs else "") or "send")
    ok, err_msg, err_kind = _invoke_with_refresh(
        sender, send_addr, send_body, store, index, target_key, target_run, eff_mode, prepare_refresh_fn, ack_refresh_fn
    )
    outcome_kind = "ok" if ok else (err_kind if err_kind in ("busy", "dead") else "error")

    delivered: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    errors: list[str] = []
    any_requeued = False
    last_ack_code: int | None = None
    last_updated: dict[str, Any] | None = None
    last_ack_exc: Exception | None = None

    for c_msg in claimed_msgs:
        cid = str(c_msg["id"])
        bounce_to = ""
        bounce_agent = ""
        ack_kwargs: dict[str, Any] = {
            "claim_token": claim_token,
            "local_machine": local_machine,
            "max_attempts": max_attempts,
            "ack_retries": ack_retries,
            "pending_target": target_key or str(c_msg.get("to_addr") or "").strip() or None,
        }
        if outcome_kind == "ok":
            ack_kwargs.update(status="delivered", last_error="", recipient_addr=target_key)
            for k, v in (("to_addr", to_addr), ("to_agent", to_agent), ("project", project)):
                if v is not None:
                    ack_kwargs[k] = v
        elif outcome_kind == "busy":
            ack_kwargs.update(status="queued", last_error=err_msg, consume_attempt=False, next_retry_at=None)
        elif outcome_kind == "dead":
            if bounce_on_dead:
                bounce_to, bounce_agent, eff_err = resolve_exited_bounce_plan(
                    store, c_msg, index, default_error=err_msg
                )
                bounced_to_arg: str | None = bounce_to
            else:
                eff_err = err_msg
                bounced_to_arg = None
            ack_kwargs.update(
                status="failed",
                last_error=eff_err,
                consume_attempt=True,
                next_retry_at=None,
                bounced_to=bounced_to_arg,
                bounce_agent=bounce_agent,
            )
            errors.append(f"{cid}: {err_msg}")
        else:
            attempts_now = int(c_msg.get("attempts") or 1)
            max_hit = max_attempts > 0 and attempts_now >= max_attempts
            next_retry = (
                None
                if max_hit
                else compute_next_retry_at(
                    attempts_now, now_ts=ref_dt, base_sec=backoff_base_sec, max_sec=backoff_max_sec
                )
            )
            ack_kwargs.update(status="queued", last_error=err_msg, consume_attempt=True, next_retry_at=next_retry)
            errors.append(f"{cid}: {err_msg}")

        last_ack_code, last_updated, last_ack_exc = ack_delivery_with_retry(store, cid, **ack_kwargs)
        if last_ack_exc is not None:
            verb = "ack failed" if outcome_kind == "ok" else "release ack failed"
            errors.append(f"{cid}: {verb}: {last_ack_exc}")
            continue
        if last_ack_code == 200 and last_updated is not None:
            if outcome_kind == "ok":
                delivered.append(last_updated)
            elif last_updated.get("status") == "failed":
                if outcome_kind == "dead" and bounce_on_dead and bounce_to:
                    post_exited_bounce_message(
                        store, last_updated, bounce_to_addr=bounce_to, bounce_to_agent=bounce_agent
                    )
                failed.append(last_updated)
            elif outcome_kind == "error":
                any_requeued = True

    return ClaimedSendOutcome(
        kind=outcome_kind,
        err_msg="" if outcome_kind == "ok" else err_msg,
        delivered=delivered,
        failed=failed,
        errors=errors,
        any_requeued=any_requeued,
        last_ack_code=last_ack_code,
        last_updated=last_updated,
        last_ack_exc=last_ack_exc,
    )


def _prepare_index(
    snapshot: dict[str, Any],
    *,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
    strict_identity: bool,
) -> tuple[TerminalIndex, set[str] | None]:
    if strict_identity:
        if "identity_version" not in (snapshot if isinstance(snapshot, dict) else {}) and identity_ctx is not None:
            snapshot = identity_ctx.enrich_snapshot(snapshot)
        validate_snapshot_envelope(snapshot)
    index = TerminalIndex.from_snapshot(snapshot, hub_machine=hub_machine, identity_ctx=identity_ctx)
    complete_machines: set[str] | None = (
        set(snapshot["complete_machines"]) if isinstance(snapshot.get("complete_machines"), list) else None
    )
    return index, complete_machines


def _resolve_routed_target(
    msg: Mapping[str, Any],
    index: TerminalIndex,
    *,
    active_runs: Sequence[dict[str, Any]],
    recent_runs: Sequence[dict[str, Any]],
    hub_machine: str,
    identity_ctx: IdentityContext | None,
    complete_machines: set[str] | None,
) -> tuple[str, str, str, dict[str, Any] | None, str, str]:
    target_machine, target_key, local_send_addr, matched_term = resolve_message_target(
        msg,
        index,
        active_runs=active_runs,
        recent_runs=recent_runs,
        hub_machine=hub_machine,
    )
    if identity_ctx is not None and is_canonical_terminal(target_key):
        try:
            local_send_addr = identity_ctx.route_for_terminal(target_key)
        except UnreachableMachineError as exc:
            return target_machine, target_key, local_send_addr, matched_term, "unreachable", str(exc)
    if target_machine not in index.visible_machines or (
        complete_machines is not None and target_machine not in complete_machines
    ):
        return target_machine, target_key, local_send_addr, matched_term, "invisible", ""
    return target_machine, target_key, local_send_addr, matched_term, "", ""


def _fail_exited_queued_message(store: Any, msg_id: str, msg: Mapping[str, Any], index: TerminalIndex) -> Any:
    bounce_to, bounce_agent, eff_err = resolve_exited_bounce_plan(
        store, msg, index, default_error="target terminal exited"
    )
    upd = store.update_message(
        msg_id, {"status": "failed", "last_error": eff_err, "bounced_to": bounce_to}, only_if_queued=True
    )
    if upd is not None and bounce_to:
        post_exited_bounce_message(store, upd, bounce_to_addr=bounce_to, bounce_to_agent=bounce_agent)
    return upd


def deliver_one(
    store: MessageStorePort | Any,
    msg_id: str,
    snapshot: dict[str, Any],
    *,
    hc_sender: Callable[[str, str], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_sec: float = DEFAULT_MESSAGE_LEASE_SEC,
    ack_retries: int = 3,
    now_ts: datetime | None = None,
    backoff_base_sec: float = DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = DEFAULT_BACKOFF_MAX_SEC,
    prepare_refresh_fn: RefreshPrepareFn | None = None,
    ack_refresh_fn: RefreshAckFn | None = None,
) -> tuple[int, dict[str, Any]]:
    """Deliver one specific queued message immediately (manual deliver / override)."""
    index, complete_machines = _prepare_index(
        snapshot, hub_machine=hub_machine, identity_ctx=identity_ctx, strict_identity=strict_identity
    )
    local_machine = index.default_local
    visible_machines = index.visible_machines
    sender = hc_sender or (lambda addr, body: hc_send(addr, body))
    now_dt = _normalize_utc(now_ts)
    now_iso = _format_utc_iso(now_dt)

    def _run() -> tuple[int, dict[str, Any]]:
        flush_pending_message_acks(store, local_machine=local_machine)
        store.reclaim_expired_message_leases(now_iso=now_iso)
        msg = store.get_message(msg_id)
        if msg is None:
            return 404, {"detail": "message_not_found"}
        if msg.get("identity_state") == "unresolved":
            return 409, {
                "detail": "identity_unresolved",
                "error": "identity_unresolved",
                "message_id": msg_id,
                "repair_reasons": msg.get("repair_reasons", []),
            }
        cur_status = str(msg.get("status") or "")
        if cur_status == "delivered":
            return 400, {"detail": "message_already_delivered"}
        if cur_status == "delivering":
            return 409, {"detail": "message_already_delivering", "message": msg}
        if cur_status != "queued":
            return 409, {"detail": "message_not_queued", "message": msg}
        to_addr_val = str(msg.get("to_addr") or "").strip()
        if to_addr_val == HUMAN_SENTINEL or to_addr_val in SERVICE_SENDERS:
            return 400, {
                "detail": "invalid_identity",
                "error": "invalid_identity",
                "message": f"Cannot deliver terminal message to sentinel '{to_addr_val}'",
            }

        target_machine, target_key, local_send_addr, matched_term, route_err, exc_msg = _resolve_routed_target(
            msg,
            index,
            active_runs=store.list_active_runs(),
            recent_runs=store.list_runs(limit=200),
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            complete_machines=complete_machines,
        )
        if route_err == "unreachable":
            return 400, {
                "detail": "target_not_visible_on_hub",
                "error": "unreachable_machine",
                "message": exc_msg,
                "target_machine": target_machine,
                "visible_machines": sorted(visible_machines),
            }
        if route_err == "invisible":
            return 400, {
                "detail": "target_not_visible_on_hub",
                "target_machine": target_machine,
                "visible_machines": sorted(visible_machines),
            }
        if matched_term is None or matched_term.get("state") == "finished":
            upd = _fail_exited_queued_message(store, msg_id, msg, index)
            return 409, {"detail": "target_terminal_exited", "message": upd or msg}
        if extract_status(matched_term)[0] == "blocked":
            return 409, {"detail": "target_terminal_blocked", "message": msg}
        if max_attempts > 0 and int(msg.get("attempts") or 0) >= max_attempts:
            upd = store.update_message(
                msg_id,
                {"status": "failed", "last_error": str(msg.get("last_error") or "max delivery attempts reached")},
                only_if_queued=True,
            )
            return 409, {"detail": "max_attempts_reached", "message": upd or msg}

        claim_code, claimed = store.claim_message(
            msg_id,
            owner=f"hub:{hub_machine}",
            lease_sec=lease_sec,
            now_iso=now_iso,
        )
        if claim_code != 200:
            return claim_code, claimed

        outcome = deliver_claimed_messages(
            store,
            index,
            claimed_msgs=[claimed],
            claim_token=str(claimed.get("claim_token") or ""),
            send_addr=local_send_addr,
            send_body=str(claimed["body"]),
            target_key=target_key if matched_term else "",
            local_machine=local_machine,
            sender=sender,
            max_attempts=max_attempts,
            ack_retries=ack_retries,
            now_dt=now_dt,
            backoff_base_sec=backoff_base_sec,
            backoff_max_sec=backoff_max_sec,
            bounce_on_dead=True,
            prepare_refresh_fn=prepare_refresh_fn,
            ack_refresh_fn=ack_refresh_fn,
        )
        if outcome.kind == "ok":
            if outcome.last_ack_exc is not None or outcome.last_ack_code != 200 or outcome.last_updated is None:
                detail = (
                    f"ack_failed: {outcome.last_ack_exc}"
                    if outcome.last_ack_exc
                    else str((outcome.last_updated or {}).get("detail") or "ack_failed")
                )
                return 502, {"detail": detail, "message": claimed}
            return 200, outcome.last_updated
        if outcome.kind == "busy":
            return 409, {"detail": f"target_busy: {outcome.err_msg}", "message": outcome.last_updated or claimed}
        if outcome.kind == "dead":
            return 409, {
                "detail": f"target_terminal_exited: {outcome.err_msg}",
                "message": outcome.last_updated or claimed,
            }
        return 502, {"detail": f"delivery_failed: {outcome.err_msg}", "message": outcome.last_updated or claimed}

    with _delivery_lock_cm(store):
        return _run()


def _build_claim_aliases(
    to_addr: Any,
    target_key: str,
    local_send_addr: str,
    matched_address: Any,
    *,
    target_machine: str,
    local_machine: str,
) -> list[str]:
    aliases = [str(x).strip() for x in (to_addr, target_key, local_send_addr, matched_address) if x and str(x).strip()]
    if target_machine == local_machine and local_send_addr and "/" not in local_send_addr:
        aliases.append(f"local/{local_send_addr}")
    return aliases


def _is_retry_deferred(msg: Mapping[str, Any], now_dt: datetime) -> bool:
    raw_next_retry = msg.get("next_retry_at")
    if not raw_next_retry:
        return False
    try:
        return _parse_iso_utc(str(raw_next_retry)) > now_dt
    except ValueError:
        return False


def drain_batch(
    store: MessageStorePort | Any,
    snapshot: dict[str, Any],
    *,
    hc_sender: Callable[[str, str], Any] | None = None,
    hc_sender_factory: Callable[[Sequence[dict[str, Any]], str], Callable[[str, str], Any]] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_sec: float = DEFAULT_MESSAGE_LEASE_SEC,
    ack_retries: int = 3,
    now_ts: datetime | None = None,
    backoff_base_sec: float = DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = DEFAULT_BACKOFF_MAX_SEC,
    batch_reports: bool | None = None,
    max_batch_bytes: int = MAX_BATCH_BYTES,
    prepare_refresh_fn: RefreshPrepareFn | None = None,
    ack_refresh_fn: RefreshAckFn | None = None,
) -> dict[str, Any]:
    """Deliver queued messages to idle/done visible terminals (at most 1 per target per tick)."""
    index, complete_machines = _prepare_index(
        snapshot, hub_machine=hub_machine, identity_ctx=identity_ctx, strict_identity=strict_identity
    )
    local_machine = index.default_local
    visible_machines = index.visible_machines
    sender = hc_sender or (lambda addr, body: hc_send(addr, body))
    now_dt = _normalize_utc(now_ts)
    now_iso = _format_utc_iso(now_dt)

    def _run() -> dict[str, Any]:
        checked = 0
        active_runs_cache: list[dict[str, Any]] | None = None
        recent_runs_cache: list[dict[str, Any]] | None = None
        considered_targets: set[str] = set()
        delivered, failed, errors = flush_pending_message_acks(store, local_machine=local_machine)
        deferred = 0
        skipped = 0

        pending_map = getattr(store, "_pending_message_acks", None)
        if isinstance(pending_map, dict):
            for info in pending_map.values():
                if not isinstance(info, Mapping):
                    continue
                pend_target = str(info.get("pending_target") or info.get("recipient_addr") or "").strip()
                if pend_target:
                    considered_targets.add(pend_target)

        store.reclaim_expired_message_leases(now_iso=now_iso)
        for in_flight in store.list_delivering_messages():
            if active_runs_cache is None and "/" not in in_flight["to_addr"]:
                active_runs_cache = store.list_active_runs()
                recent_runs_cache = store.list_runs(limit=200)
            _, target_key, _, _ = resolve_message_target(
                in_flight,
                index,
                active_runs=active_runs_cache or (),
                recent_runs=recent_runs_cache or (),
                hub_machine=hub_machine,
            )
            considered_targets.add(target_key)

        for head in store.queued_delivery_heads(index):
            count = head["queued_count"]
            msg_id = head["id"]
            head_to = str(head.get("to_addr") or "").strip()

            if _should_skip_head(head_to, strict_identity):
                skipped += count
                continue
            checked += count

            if active_runs_cache is None and "/" not in head_to:
                active_runs_cache = store.list_active_runs()
                recent_runs_cache = store.list_runs(limit=200)

            target_machine, target_key, local_send_addr, matched_term, route_err, _ = _resolve_routed_target(
                head,
                index,
                active_runs=active_runs_cache or (),
                recent_runs=recent_runs_cache or (),
                hub_machine=hub_machine,
                identity_ctx=identity_ctx,
                complete_machines=complete_machines,
            )
            if route_err:
                skipped += count
                continue
            if target_key in considered_targets:
                deferred += count
                continue
            considered_targets.add(target_key)
            deferred += count - 1

            if matched_term is None or matched_term.get("state") == "finished":
                fresh_dead = store.get_message(msg_id)
                if fresh_dead is not None and fresh_dead.get("status") == "queued":
                    upd = _fail_exited_queued_message(store, msg_id, fresh_dead, index)
                    if upd is not None:
                        failed.append(upd)
                continue

            if extract_status(matched_term)[0] not in ("idle", "done", ""):
                deferred += 1
                continue

            fresh = store.get_message(msg_id)
            if fresh is None or fresh.get("status") != "queued":
                continue

            if _is_retry_deferred(fresh, now_dt):
                deferred += 1
                continue

            if max_attempts > 0 and int(fresh.get("attempts") or 0) >= max_attempts:
                upd = store.update_message(
                    msg_id,
                    {"status": "failed", "last_error": str(fresh.get("last_error") or "max delivery attempts reached")},
                    only_if_queued=True,
                )
                if upd is not None:
                    failed.append(upd)
                continue

            claim_aliases = _build_claim_aliases(
                head["to_addr"],
                target_key,
                local_send_addr,
                matched_term.get("address"),
                target_machine=target_machine,
                local_machine=local_machine,
            )

            prepared = prepare_queued_delivery_batch(
                store,
                msg_id=msg_id,
                fresh=fresh,
                claim_aliases=claim_aliases,
                hub_machine=hub_machine,
                lease_sec=lease_sec,
                now_iso=now_iso,
                max_attempts=max_attempts,
                batch_reports=batch_reports,
                max_batch_bytes=max_batch_bytes,
            )
            if prepared is None:
                continue
            claimed_msgs, claim_token, send_body = prepared

            eff_sender = (
                sender
                if (hc_sender is not None or hc_sender_factory is None)
                else hc_sender_factory(claimed_msgs, extract_status(matched_term)[0])
            )
            outcome = deliver_claimed_messages(
                store,
                index,
                claimed_msgs=claimed_msgs,
                claim_token=claim_token,
                send_addr=local_send_addr,
                send_body=send_body,
                target_key=target_key,
                local_machine=local_machine,
                sender=eff_sender,
                max_attempts=max_attempts,
                ack_retries=ack_retries,
                now_dt=now_dt,
                backoff_base_sec=backoff_base_sec,
                backoff_max_sec=backoff_max_sec,
                bounce_on_dead=True,
                prepare_refresh_fn=prepare_refresh_fn,
                ack_refresh_fn=ack_refresh_fn,
            )
            errors.extend(outcome.errors)
            delivered.extend(outcome.delivered)
            failed.extend(outcome.failed)
            if outcome.kind == "ok" and len(outcome.delivered) > 1:
                deferred = max(0, deferred - (len(outcome.delivered) - 1))
            elif outcome.kind == "busy" or (outcome.kind == "error" and outcome.any_requeued):
                deferred += 1

        return {
            "checked": checked,
            "delivered": delivered,
            "failed": failed,
            "deferred": deferred,
            "skipped": skipped,
            "errors": errors,
            "local_machine": local_machine,
            "visible_machines": sorted(visible_machines),
        }

    with _delivery_lock_cm(store):
        return _run()
