"""Bounce-to-sender, report batching, backoff, and ack-retry helpers for message delivery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from herdr_team.core.time import (
    normalize_utc as _normalize_utc,
)
from herdr_team.core.time import (
    utc_iso as _format_utc_iso,
)
from herdr_team.identity import HUMAN_SENTINEL, SERVICE_SENDERS, is_canonical_terminal
from herdr_team.terminals import TerminalIndex

DEFAULT_MAX_ATTEMPTS = 12
DEFAULT_BACKOFF_BASE_SEC = 5.0
DEFAULT_BACKOFF_MAX_SEC = 300.0
DEFAULT_MESSAGE_LEASE_SEC = 30.0
MAX_BATCH_BYTES = 16 * 1024

_REPORT_PREFIX = "[kind=report: terminal, do not reply with ack]"
BOUNCE_REPORT_PREFIX = _REPORT_PREFIX
BOUNCE_BODY_PREFIX = f"{BOUNCE_REPORT_PREFIX} Delivery failed:"
UNDELIVERABLE_EXITED_ERROR = "undeliverable: recipient exited"
_ORIG_PREVIEW_MAX_CHARS = 300


def _build_ack_payload(
    *,
    status: str,
    claim_token: str,
    last_error: str | None = None,
    recipient_addr: str | None = None,
    local_machine: str = "local",
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    consume_attempt: bool = True,
    next_retry_at: str | None = None,
    bounced_to: str | None = None,
    to_addr: str | None = None,
    to_agent: str | None = None,
    project: str | None = None,
    for_hub_client: bool = False,
) -> dict[str, Any]:
    """Build canonical delivery-ack kwargs for HubStore or HubClient."""
    payload: dict[str, Any] = {
        "status": str(status),
        "claim_token": str(claim_token),
        "last_error": last_error,
        "max_attempts": int(max_attempts),
        "consume_attempt": bool(consume_attempt),
        "next_retry_at": next_retry_at,
    }
    if for_hub_client:
        payload["delivered_to"] = recipient_addr
        if bounced_to is not None:
            payload["bounced_to"] = bounced_to
    else:
        payload["recipient_addr"] = recipient_addr
        payload["local_machine"] = str(local_machine)
        payload["bounced_to"] = bounced_to
    if to_addr is not None:
        payload["to_addr"] = to_addr
    if to_agent is not None:
        payload["to_agent"] = to_agent
    if project is not None:
        payload["project"] = project
    return payload


def compute_retry_delay_sec(
    attempt: int,
    *,
    base_sec: float = DEFAULT_BACKOFF_BASE_SEC,
    max_sec: float = DEFAULT_BACKOFF_MAX_SEC,
) -> float:
    """Compute capped exponential backoff delay in seconds for 1-indexed failure `attempt`."""
    if attempt <= 0 or base_sec <= 0:
        return 0.0
    delay = float(base_sec) * (2 ** (attempt - 1))
    if max_sec > 0:
        return min(float(max_sec), delay)
    return delay


def compute_next_retry_at(
    attempt: int,
    *,
    now_ts: datetime | None = None,
    base_sec: float = DEFAULT_BACKOFF_BASE_SEC,
    max_sec: float = DEFAULT_BACKOFF_MAX_SEC,
) -> str | None:
    """Compute UTC ISO-8601 `next_retry_at` for a real delivery failure, or None when unthrottled."""
    delay = compute_retry_delay_sec(attempt, base_sec=base_sec, max_sec=max_sec)
    if delay <= 0:
        return None
    ref = _normalize_utc(now_ts)
    return _format_utc_iso(ref + timedelta(seconds=delay))


def is_bounce_message(msg: Mapping[str, Any]) -> bool:
    """Return True when `msg` is already a delivery-failure bounce notice."""
    return str(msg.get("body") or "").lstrip().startswith(BOUNCE_BODY_PREFIX)


def format_exited_bounce_body(msg: Mapping[str, Any]) -> str:
    """Format the bounce report body sent back to the original terminal sender."""
    to_addr = str(msg.get("to_addr") or "").strip()
    to_agent = str(msg.get("to_agent") or "").strip()
    recipient = (
        f"{to_agent} ({to_addr})"
        if (to_agent and to_addr and to_agent != to_addr)
        else (to_addr or to_agent or "target terminal")
    )
    raw_body = str(msg.get("body") or "").strip()
    if len(raw_body) > _ORIG_PREVIEW_MAX_CHARS:
        preview = raw_body[: _ORIG_PREVIEW_MAX_CHARS - 3].rstrip() + "..."
    else:
        preview = raw_body
    return (
        f"{BOUNCE_REPORT_PREFIX} Delivery failed: {recipient} exited before your message was delivered. "
        f"Original (truncated): {preview}"
    )


def resolve_exited_bounce_plan(
    store: Any,
    msg: Mapping[str, Any],
    index: TerminalIndex,
    *,
    default_error: str = "target terminal exited",
) -> tuple[str, str, str]:
    """Return `(bounce_to_addr, bounce_to_agent, eff_last_error)` for an exited-target failure."""
    if str(msg.get("bounced_to") or "").strip():
        return "", "", default_error
    if is_bounce_message(msg):
        return "", "", UNDELIVERABLE_EXITED_ERROR

    from_addr = str(msg.get("from_addr") or "").strip()
    if not from_addr or from_addr == HUMAN_SENTINEL or from_addr in SERVICE_SENDERS:
        return "", "", default_error

    matched_sender = index.match(from_addr, live_only=True, allow_name=False)
    to_addr = str(msg.get("to_addr") or "").strip()
    if matched_sender is not None:
        matched_addr = str(matched_sender.get("address") or "").strip()
        if to_addr and (index.same_terminal(matched_addr, to_addr) or index.same_terminal(from_addr, to_addr)):
            matched_sender = None

    if matched_sender is None:
        return "", "", UNDELIVERABLE_EXITED_ERROR

    if index.identity_ctx is not None:
        bounce_to_addr = index.canonical_addr(matched_sender)
    else:
        canon = index.canonical_addr(matched_sender)
        bounce_to_addr = canon if (canon and "/" in canon) else (from_addr if "/" in from_addr else canon)
    if not bounce_to_addr:
        return "", "", UNDELIVERABLE_EXITED_ERROR

    sender_mach = bounce_to_addr.split("/", 1)[0] if "/" in bounce_to_addr else index.default_local
    if sender_mach not in index.visible_machines:
        return "", "", UNDELIVERABLE_EXITED_ERROR
    if getattr(store, "strict_identity", False) and not is_canonical_terminal(bounce_to_addr):
        return "", "", UNDELIVERABLE_EXITED_ERROR

    return bounce_to_addr, str(msg.get("from_agent") or "").strip(), default_error


def post_exited_bounce_message(
    store: Any,
    orig_msg: Mapping[str, Any],
    *,
    bounce_to_addr: str,
    bounce_to_agent: str = "",
) -> dict[str, Any] | None:
    """Queue a bounce report back to `bounce_to_addr` with bead_id and project copied."""
    if not bounce_to_addr or is_bounce_message(orig_msg):
        return None
    return store.post_message(
        from_addr="watchdog",
        to_addr=bounce_to_addr,
        body=format_exited_bounce_body(orig_msg),
        bead_id=str(orig_msg.get("bead_id") or ""),
        run_id="",
        kind="report",
        mode="send",
        status="queued",
        from_agent="watchdog",
        to_agent=bounce_to_agent,
        project=str(orig_msg.get("project") or ""),
    )


def _strip_report_prefix(body: str) -> str:
    text = str(body or "")
    stripped = text.lstrip()
    if stripped.startswith(_REPORT_PREFIX):
        rest = stripped[len(_REPORT_PREFIX) :]
        if rest.startswith((" ", "\n")):
            return rest[1:]
        return rest
    return text


def format_batched_report_body(messages: list[dict[str, Any]]) -> str:
    """Concatenate full queued report bodies without truncation using clear separators."""
    if len(messages) == 1:
        return str(messages[0].get("body") or "")
    total = len(messages)
    sections: list[str] = [f"{_REPORT_PREFIX} Watchdog & Report Batch ({total} updates):"]
    for idx, msg in enumerate(messages, start=1):
        full_body = _strip_report_prefix(str(msg.get("body") or ""))
        src = str(msg.get("from_agent") or msg.get("from_addr") or "").strip()
        bead_id = str(msg.get("bead_id") or "").strip()
        meta = " / ".join(p for p in (src, bead_id) if p)
        header = f"--- [{idx}/{total}: {meta}] ---" if meta else f"--- [{idx}/{total}] ---"
        sections.append(f"{header}\n{full_body}")
    return "\n\n".join(sections)


def prepare_queued_delivery_batch(
    store: Any,
    *,
    msg_id: str,
    fresh: dict[str, Any],
    claim_aliases: list[str],
    hub_machine: str,
    lease_sec: float,
    now_iso: str,
    max_attempts: int,
    batch_reports: bool | None = None,
    max_batch_bytes: int = MAX_BATCH_BYTES,
) -> tuple[list[dict[str, Any]], str, str] | None:
    """Claim either an opt-in contiguous watchdog report batch or a single queued message."""
    if batch_reports is None:
        reader = getattr(store, "read_runtime_settings", None)
        if callable(reader):
            eff_batch = bool(reader().batch_watchdog_reports)
        else:
            getter = getattr(store, "get_batch_watchdog_reports", None)
            eff_batch = bool(getter()) if callable(getter) else False
    else:
        eff_batch = bool(batch_reports)

    report_batch: list[dict[str, Any]] = []
    if (
        eff_batch
        and str(fresh.get("kind") or "") == "report"
        and callable(getattr(store, "list_contiguous_queued_reports", None))
        and callable(getattr(store, "claim_message_batch", None))
    ):
        report_batch = store.list_contiguous_queued_reports(
            claim_aliases,
            now_iso=now_iso,
            max_attempts=max_attempts,
            max_batch=10,
            max_bytes=max_batch_bytes,
        )

    if len(report_batch) >= 2:
        batch_ids = [str(m["id"]) for m in report_batch]
        claim_code, batch_claimed = store.claim_message_batch(
            batch_ids,
            owner=f"hub:{hub_machine}",
            lease_sec=lease_sec,
            target_aliases=claim_aliases,
            now_iso=now_iso,
        )
        if claim_code != 200:
            return None
        claimed_msgs = list(batch_claimed.get("messages") or [])
        if not claimed_msgs:
            return None
        claim_token = str(batch_claimed.get("claim_token") or "")
        return claimed_msgs, claim_token, format_batched_report_body(claimed_msgs)

    claim_code, claimed = store.claim_message(
        msg_id,
        owner=f"hub:{hub_machine}",
        lease_sec=lease_sec,
        require_fifo=True,
        target_aliases=claim_aliases,
        now_iso=now_iso,
    )
    if claim_code != 200:
        return None
    return [claimed], str(claimed.get("claim_token") or ""), str(claimed["body"])


def record_pending_ack(
    store: Any,
    msg_id: str,
    *,
    status: str,
    claim_token: str,
    last_error: str | None = None,
    recipient_addr: str | None = None,
    local_machine: str = "local",
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    consume_attempt: bool = True,
    next_retry_at: str | None = None,
    bounced_to: str | None = None,
    bounce_agent: str = "",
    to_addr: str | None = None,
    to_agent: str | None = None,
    project: str | None = None,
    pending_target: str | None = None,
) -> None:
    """Remember a failed post-send acknowledgment so a future tick retries only the ack."""
    pending_map = getattr(store, "_pending_message_acks", None)
    if pending_map is None:
        return
    entry = _build_ack_payload(
        status=status,
        claim_token=claim_token,
        last_error=last_error,
        recipient_addr=recipient_addr,
        local_machine=local_machine,
        max_attempts=max_attempts,
        consume_attempt=consume_attempt,
        next_retry_at=next_retry_at,
        bounced_to=bounced_to,
        to_addr=to_addr,
        to_agent=to_agent,
        project=project,
    )
    entry["bounce_agent"] = bounce_agent
    entry["pending_target"] = pending_target
    lock = getattr(store, "_pending_acks_lock", None)
    if lock is not None:
        with lock:
            pending_map[msg_id] = entry
    else:
        pending_map[msg_id] = entry


def flush_pending_message_acks(
    store: Any,
    *,
    local_machine: str = "local",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Retry any pending post-send acknowledgments without ever re-sending."""
    pending_map = getattr(store, "_pending_message_acks", None)
    if not pending_map:
        return [], [], []
    lock = getattr(store, "_pending_acks_lock", None)
    if lock is not None:
        with lock:
            items = list(pending_map.items())
    else:
        items = list(pending_map.items())

    delivered: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    errors: list[str] = []
    for msg_id, info in items:
        ack_kwargs = _build_ack_payload(
            status=str(info["status"]),
            claim_token=str(info["claim_token"]),
            last_error=info.get("last_error"),
            recipient_addr=info.get("recipient_addr"),
            local_machine=str(info.get("local_machine") or local_machine),
            max_attempts=int(info.get("max_attempts", DEFAULT_MAX_ATTEMPTS)),
            consume_attempt=bool(info.get("consume_attempt", True)),
            next_retry_at=info.get("next_retry_at"),
            bounced_to=info.get("bounced_to"),
            to_addr=info.get("to_addr"),
            to_agent=info.get("to_agent"),
            project=info.get("project"),
        )
        try:
            code, payload = store.ack_message_delivery(msg_id, **ack_kwargs)
        except Exception as exc:
            errors.append(f"{msg_id}: ack retry failed: {exc}")
            continue
        if lock is not None:
            with lock:
                pending_map.pop(msg_id, None)
        else:
            pending_map.pop(msg_id, None)
        if code == 200:
            if payload.get("status") == "delivered":
                delivered.append(payload)
            elif payload.get("status") == "failed":
                bounce_to = str(info.get("bounced_to") or "").strip()
                if bounce_to:
                    post_exited_bounce_message(
                        store,
                        payload,
                        bounce_to_addr=bounce_to,
                        bounce_to_agent=str(info.get("bounce_agent") or ""),
                    )
                failed.append(payload)
        elif code in (400, 404, 409):
            detail = payload.get("detail") if isinstance(payload, dict) else ""
            errors.append(f"{msg_id}: pending ack dropped ({code}): {detail}")
    return delivered, failed, errors


def ack_delivery_with_retry(
    store: Any,
    msg_id: str,
    *,
    status: str,
    claim_token: str,
    last_error: str | None = None,
    recipient_addr: str | None = None,
    local_machine: str = "local",
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ack_retries: int = 3,
    consume_attempt: bool = True,
    next_retry_at: str | None = None,
    bounced_to: str | None = None,
    bounce_agent: str = "",
    to_addr: str | None = None,
    to_agent: str | None = None,
    project: str | None = None,
    pending_target: str | None = None,
) -> tuple[int | None, dict[str, Any] | None, Exception | None]:
    """Acknowledge a claimed delivery, retrying only the ack on failure."""
    last_exc: Exception | None = None
    attempts = max(1, int(ack_retries))
    ack_kwargs = _build_ack_payload(
        status=status,
        claim_token=claim_token,
        last_error=last_error,
        recipient_addr=recipient_addr,
        local_machine=local_machine,
        max_attempts=max_attempts,
        consume_attempt=consume_attempt,
        next_retry_at=next_retry_at,
        bounced_to=bounced_to,
        to_addr=to_addr,
        to_agent=to_agent,
        project=project,
    )
    for _ in range(attempts):
        try:
            code, payload = store.ack_message_delivery(msg_id, **ack_kwargs)
            return code, payload, None
        except Exception as exc:
            last_exc = exc

    record_pending_ack(
        store,
        msg_id,
        status=status,
        claim_token=claim_token,
        last_error=last_error,
        recipient_addr=recipient_addr,
        local_machine=local_machine,
        max_attempts=max_attempts,
        consume_attempt=consume_attempt,
        next_retry_at=next_retry_at,
        bounced_to=bounced_to,
        bounce_agent=bounce_agent,
        to_addr=to_addr,
        to_agent=to_agent,
        project=project,
        pending_target=pending_target,
    )
    return None, None, last_exc


class HubClientStoreAdapter:
    """Adapter exposing `HubClient` via the canonical `MessageStorePort` interface."""

    def __init__(
        self,
        hub_client: Any,
        *,
        strict_identity: bool = True,
        pending_acks: dict[str, dict[str, Any]] | None = None,
        owner: str = "client",
        lease_sec: float = DEFAULT_MESSAGE_LEASE_SEC,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        ack_retries: int = 3,
        queued_messages: Sequence[dict[str, Any]] | None = None,
        delivering_messages: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        self.hub_client = hub_client
        self.strict_identity = strict_identity
        self._pending_message_acks: dict[str, dict[str, Any]] = pending_acks if pending_acks is not None else {}
        self._owner = owner
        self._lease_sec = lease_sec
        self._max_attempts = max_attempts
        self._ack_retries = ack_retries
        self._queued_messages: list[dict[str, Any]] | None = (
            list(queued_messages) if queued_messages is not None else None
        )
        self._delivering_messages: list[dict[str, Any]] | None = (
            list(delivering_messages) if delivering_messages is not None else None
        )
        self._messages_by_id: dict[str, dict[str, Any]] = {}
        for m in self._queued_messages or ():
            if isinstance(m, dict) and m.get("id"):
                self._messages_by_id[str(m["id"])] = m
        self._active_runs_cache: list[dict[str, Any]] | None = None
        self._runs_cache: list[dict[str, Any]] | None = None
        self.claim_errors: list[str] = []

    def reclaim_expired_message_leases(self, now_iso: str | None = None) -> list[str]:
        return []

    def list_delivering_messages(self, limit: int = 200) -> list[dict[str, Any]]:
        if self._delivering_messages is not None:
            return list(self._delivering_messages)
        return [
            m
            for m in (self.hub_client.list_messages(status="delivering", limit=limit) or [])
            if isinstance(m, dict) and m.get("identity_state", "canonical") == "canonical"
        ]

    def list_queued_messages(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = (
            self._queued_messages
            if self._queued_messages is not None
            else (self.hub_client.list_messages(status="queued", limit=limit) or [])
        )
        return [m for m in rows if isinstance(m, dict) and m.get("identity_state", "canonical") == "canonical"]

    def queued_delivery_heads(self, index: TerminalIndex, limit: int = 200) -> list[dict[str, Any]]:
        del index
        queued = sorted(
            self.list_queued_messages(limit=limit),
            key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")),
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        for msg in queued:
            to_addr = str(msg.get("to_addr") or "").strip()
            if to_addr:
                grouped.setdefault(to_addr, []).append(msg)
        heads: list[dict[str, Any]] = []
        for to_addr, bucket in grouped.items():
            head = bucket[0]
            heads.append(
                {
                    "to_addr": to_addr,
                    "queued_count": len(bucket),
                    "id": str(head.get("id") or ""),
                    "created_at": str(head.get("created_at") or ""),
                }
            )
        heads.sort(key=lambda h: (h["created_at"], h["id"]))
        return heads[:limit]

    def list_active_runs(self) -> list[dict[str, Any]]:
        if self._active_runs_cache is None:
            running = list(self.hub_client.list_runs(status="running", limit=200) or [])
            starting = list(self.hub_client.list_runs(status="starting", limit=200) or [])
            self._active_runs_cache = running + starting
        return list(self._active_runs_cache)

    def list_runs(self, limit: int = 200) -> list[dict[str, Any]]:
        if self._runs_cache is None:
            self._runs_cache = list(self.hub_client.list_runs(limit=limit) or [])
        return list(self._runs_cache)

    def get_message(self, msg_id: str) -> dict[str, Any] | None:
        if msg_id in self._messages_by_id:
            return self._messages_by_id[msg_id]
        for item in self.hub_client.list_messages(limit=500) or []:
            if isinstance(item, dict) and str(item.get("id") or "") == msg_id:
                self._messages_by_id[msg_id] = item
                return item
        return None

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
    ) -> dict[str, Any]:
        created = self.hub_client.post_message(
            from_addr,
            to_addr,
            body,
            bead_id=bead_id,
            run_id=run_id,
            kind=kind,
            mode=mode,
            status=status,
            from_agent=from_agent,
            to_agent=to_agent,
            project=project,
        )
        if isinstance(created, dict) and created.get("id"):
            self._messages_by_id[str(created["id"])] = created
        return created

    def claim_message(
        self,
        msg_id: str,
        *,
        owner: str = "hub",
        lease_sec: float = DEFAULT_MESSAGE_LEASE_SEC,
        require_fifo: bool = False,
        target_aliases: Sequence[str] | None = None,
        now_iso: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        del now_iso
        try:
            claimed = self.hub_client.claim_message(
                msg_id,
                owner=self._owner or owner,
                lease_sec=lease_sec or self._lease_sec,
                require_fifo=require_fifo,
                target_aliases=list(target_aliases) if target_aliases else None,
            )
            if isinstance(claimed, dict) and claimed.get("id"):
                self._messages_by_id[str(claimed["id"])] = claimed
            return 200, claimed
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if not isinstance(status_code, int):
                raise
            if status_code not in (400, 404, 409):
                self.claim_errors.append(f"{msg_id}: claim failed: {exc}")
            raw_payload = getattr(exc, "payload", None)
            detail = str(getattr(exc, "detail", "") or exc)
            payload = raw_payload if isinstance(raw_payload, dict) else {"detail": detail}
            return status_code or 500, payload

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
        to_addr: str | None = None,
        to_agent: str | None = None,
        project: str | None = None,
        bounced_to: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        del local_machine
        kwargs = _build_ack_payload(
            status=status,
            claim_token=claim_token,
            last_error=last_error,
            recipient_addr=recipient_addr,
            max_attempts=max_attempts,
            consume_attempt=consume_attempt,
            next_retry_at=next_retry_at,
            bounced_to=bounced_to,
            to_addr=to_addr,
            to_agent=to_agent,
            project=project,
            for_hub_client=True,
        )
        try:
            updated = self.hub_client.ack_message(msg_id, **kwargs)
            if isinstance(updated, dict) and updated.get("id"):
                self._messages_by_id[str(updated["id"])] = updated
            return 200, updated if isinstance(updated, dict) else {}
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and status_code in (400, 404, 409):
                raw_payload = getattr(exc, "payload", None)
                detail = str(getattr(exc, "detail", "") or exc)
                payload = raw_payload if isinstance(raw_payload, dict) else {"detail": detail}
                return status_code, payload
            raise

    def update_message(
        self,
        msg_id: str,
        fields: dict[str, Any],
        *,
        only_if_queued: bool = False,
    ) -> dict[str, Any] | None:
        if only_if_queued:
            msg = self.get_message(msg_id)
            to_addr = str((msg or {}).get("to_addr") or "").strip()
            code, claimed = self.claim_message(
                msg_id,
                owner=self._owner,
                lease_sec=self._lease_sec,
                require_fifo=True,
                target_aliases=[to_addr] if to_addr else None,
            )
            if code != 200:
                return None
            ack_code, updated, ack_exc = ack_delivery_with_retry(
                self,
                msg_id,
                status=str(fields.get("status") or "failed"),
                claim_token=str(claimed.get("claim_token") or ""),
                last_error=fields.get("last_error"),
                max_attempts=self._max_attempts,
                ack_retries=self._ack_retries,
                consume_attempt=True,
                bounced_to=fields.get("bounced_to"),
                pending_target=to_addr or None,
            )
            if ack_exc is not None:
                self.claim_errors.append(f"{msg_id}: failed ack error: {ack_exc}")
                return None
            return updated if ack_code == 200 else None
        updated = self.hub_client.update_message(msg_id, **fields)
        if isinstance(updated, dict) and updated.get("id"):
            self._messages_by_id[str(updated["id"])] = updated
        return updated
