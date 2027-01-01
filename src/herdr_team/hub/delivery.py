"""Hub delivery wrappers delegating to the unified `herdr_team.delivery` engine."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from herdr_team._delivery_helpers import _format_utc_iso, _normalize_utc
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
    DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_MESSAGE_LEASE_SEC,
)
from herdr_team.delivery import (
    MAX_BATCH_BYTES,
    RefreshAckFn,
    RefreshPrepareFn,
    _delivery_lock_cm,
    ack_delivery_with_retry,
    compute_next_retry_at,
    compute_retry_delay_sec,
    deliver_claimed_messages,
    drain_batch,
    flush_pending_message_acks,
    record_pending_ack,
)
from herdr_team.herdr import hc_send
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import (
    IdentityContext,
    UnreachableMachineError,
    is_canonical_terminal,
)
from herdr_team.terminals import (
    TerminalIndex,
    has_pending_message_for_recipient,
    resolve_message_target,
)

__all__ = [
    "_DEFAULT_BACKOFF_BASE_SEC",
    "_DEFAULT_BACKOFF_MAX_SEC",
    "_DEFAULT_MAX_ATTEMPTS",
    "ack_delivery_with_retry",
    "compute_next_retry_at",
    "compute_retry_delay_sec",
    "deliver_persistent_dispatch",
    "deliver_queued_messages_once",
    "flush_pending_message_acks",
    "record_pending_ack",
]


def deliver_queued_messages_once(
    store: HubStore,
    snapshot: dict[str, Any],
    *,
    hc_sender: Callable[[str, str], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    strict_identity: bool = False,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    lease_sec: float = _DEFAULT_MESSAGE_LEASE_SEC,
    ack_retries: int = 3,
    now_ts: datetime | None = None,
    backoff_base_sec: float = _DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = _DEFAULT_BACKOFF_MAX_SEC,
    batch_reports: bool | None = None,
    max_batch_bytes: int = MAX_BATCH_BYTES,
    prepare_refresh_fn: RefreshPrepareFn | None = None,
    ack_refresh_fn: RefreshAckFn | None = None,
) -> dict[str, Any]:
    """Deliver queued messages to idle/done visible terminals (at most 1 per target per tick)."""
    return drain_batch(
        store,
        snapshot,
        hc_sender=hc_sender,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
        strict_identity=strict_identity,
        max_attempts=max_attempts,
        lease_sec=lease_sec,
        ack_retries=ack_retries,
        now_ts=now_ts,
        backoff_base_sec=backoff_base_sec,
        backoff_max_sec=backoff_max_sec,
        batch_reports=batch_reports,
        max_batch_bytes=max_batch_bytes,
        prepare_refresh_fn=prepare_refresh_fn,
        ack_refresh_fn=ack_refresh_fn,
    )


def deliver_persistent_dispatch(
    store: HubStore,
    index: TerminalIndex,
    *,
    run_id: str,
    agent: str,
    prompt: str,
    canonical_to: str,
    send_addr: str,
    target_machine: str,
    term_status: str,
    term_name: str = "",
    msg_project: str = "",
    source_label: str = "automation",
    hc_sender: Callable[[str, str], Any] | None = None,
    hub_machine: str = "local",
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    lease_sec: float = _DEFAULT_MESSAGE_LEASE_SEC,
    ack_retries: int = 3,
    now_ts: datetime | None = None,
    backoff_base_sec: float = _DEFAULT_BACKOFF_BASE_SEC,
    backoff_max_sec: float = _DEFAULT_BACKOFF_MAX_SEC,
    target_run: Mapping[str, Any] | None = None,
    prepare_refresh_fn: RefreshPrepareFn | None = None,
    ack_refresh_fn: RefreshAckFn | None = None,
) -> dict[str, Any]:
    """Deliver or queue a persistent dispatch under the delivery lock and claim/ack protocol."""
    sender = hc_sender or (lambda addr, body: hc_send(addr, body))
    local_machine = index.default_local
    now_dt = _normalize_utc(now_ts)
    now_iso = _format_utc_iso(now_dt)

    def _post_queued_dispatch() -> dict[str, Any]:
        return store.post_message(
            from_addr=source_label,
            to_addr=canonical_to,
            body=prompt,
            run_id=run_id,
            kind="dispatch",
            mode="send",
            status="queued",
            from_agent=source_label,
            to_agent=agent,
            project=msg_project,
        )

    def _result(summary: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "terminal": canonical_to,
            "summary": summary,
        }

    def _queued_result() -> dict[str, Any]:
        return _result(f"Queued prompt for {agent} ({canonical_to})")

    def _run() -> dict[str, Any]:
        flush_pending_message_acks(store, local_machine=local_machine)
        store.reclaim_expired_message_leases(now_iso=now_iso)
        _, target_key, _, _ = resolve_message_target(
            {"to_addr": canonical_to},
            index,
            active_runs=index.active_runs,
            hub_machine=hub_machine,
        )
        is_visible = target_machine in index.visible_machines
        is_ready = term_status in ("idle", "done", "")
        routed_send_addr = send_addr
        is_reachable = True
        if index.identity_ctx is not None and is_canonical_terminal(canonical_to):
            try:
                routed_send_addr = index.identity_ctx.route_for_terminal(canonical_to)
            except UnreachableMachineError:
                is_reachable = False
        pending = store.list_queued_messages(limit=500) + store.list_delivering_messages(limit=500)
        has_pending = has_pending_message_for_recipient(
            pending,
            index,
            canonical_to=canonical_to,
            aliases=(routed_send_addr, target_key, term_name),
            active_runs=index.active_runs,
            hub_machine=hub_machine,
        )
        if not (is_visible and is_ready and is_reachable and not has_pending):
            _post_queued_dispatch()
            return _queued_result()

        msg = _post_queued_dispatch()
        claim_aliases = [x for x in (canonical_to, target_key, routed_send_addr) if x]
        if target_machine == local_machine and routed_send_addr and "/" not in routed_send_addr:
            claim_aliases.append(f"local/{routed_send_addr}")
        claim_code, claimed = store.claim_message(
            msg["id"],
            owner=f"hub:{hub_machine}",
            lease_sec=lease_sec,
            require_fifo=True,
            target_aliases=claim_aliases,
            now_iso=None,
        )
        if claim_code != 200:
            return _queued_result()

        eff_target_run = target_run
        if (
            eff_target_run is None
            and run_id
            and (prepare_refresh_fn is not None or getattr(store, "protocol_refresh_hooks", None) is not None)
        ):
            eff_target_run = store.get_run(run_id)
        outcome = deliver_claimed_messages(
            store,
            index,
            claimed_msgs=[claimed],
            claim_token=str(claimed.get("claim_token") or ""),
            send_addr=routed_send_addr,
            send_body=prompt,
            target_key=target_key,
            local_machine=local_machine,
            sender=sender,
            max_attempts=max_attempts,
            ack_retries=ack_retries,
            now_dt=now_dt,
            backoff_base_sec=backoff_base_sec,
            backoff_max_sec=backoff_max_sec,
            bounce_on_dead=False,
            target_run=eff_target_run,
            prepare_refresh_fn=prepare_refresh_fn,
            ack_refresh_fn=ack_refresh_fn,
        )
        if outcome.kind == "ok":
            return _result(f"Delivered prompt to {agent} ({canonical_to})")
        if outcome.kind == "dead":
            raise RuntimeError(outcome.err_msg)
        return _queued_result()

    with _delivery_lock_cm(store):
        return _run()
