"""Operator inbox overview command (`team inbox`)."""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from typing import Any

from herdr_team.commands._common import CliContext, _print_output, open_hub_client
from herdr_team.herdr import HcRunner
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    discover_identity_context,
    is_canonical_terminal,
    parse_canonical_terminal,
)

DEFAULT_INBOX_LIMIT = 200

_WIRE_PREFIX_RE = re.compile(r"^\[kind=(?:report|note):\s*terminal,\s*do not reply with ack\]\s*", re.IGNORECASE)
_EXIT_NOTE_RE = re.compile(r"^/exit(?:\s|$)", re.IGNORECASE)
_WATCHDOG_START_RE = re.compile(r"^Watchdog(?::|\s*\(|\s+)")
_WATCHDOG_MULTI_HEADER_RE = re.compile(r"^Watchdog\s*\(\d+\s+alerts?\):", re.IGNORECASE)
_DISPATCH_RETRY_RE = re.compile(
    r"\b(?:retry\b.*\bafter\s+shepherd\s+triage|shepherd\s+retry)\b",
    re.IGNORECASE,
)
_BODY_RETRY_RE = re.compile(
    r"\b(?:shepherd\s+retry|retry\b.*\bafter\s+shepherd\s+triage"
    r"|(?:no|without|missing|empty|unset)\s+TEAM_BEAD_ID"
    r"|TEAM_BEAD_ID\b.*\b(?:empty|unset|missing|not\s+set)"
    r"|standing\s+down)\b",
    re.IGNORECASE,
)

BUCKET_SPECS: tuple[tuple[str, str], ...] = (
    ("queued_action_messages", "Queued action messages"),
    ("pending_questions", "Pending human questions"),
    ("shepherd_retry", "Shepherd retry / respawn"),
    ("watchdog_alerts", "Watchdog alerts"),
    ("held_webhooks", "Held webhook events"),
)


def _strip_wire_prefix(body: str) -> str:
    return _WIRE_PREFIX_RE.sub("", str(body or "").lstrip()).strip()


def _is_exit_note(clean_body: str) -> bool:
    return bool(_EXIT_NOTE_RE.match(clean_body.strip()))


def _is_watchdog_body(clean_body: str) -> bool:
    return bool(_WATCHDOG_START_RE.match(clean_body))


def _is_shepherd_retry_message(kind: str, clean_body: str) -> bool:
    if kind == "dispatch":
        return bool(_DISPATCH_RETRY_RE.search(clean_body))
    if kind in ("request", "report", "note"):
        return bool(_BODY_RETRY_RE.search(clean_body))
    return False


def _parse_watchdog_alerts(clean_body: str) -> list[str]:
    lines = clean_body.splitlines()
    if not lines:
        return []
    first = lines[0].strip()
    if _WATCHDOG_MULTI_HEADER_RE.match(first):
        alerts: list[str] = []
        for line in lines[1:]:
            stripped = line.strip()
            if not stripped:
                if alerts:
                    break
                continue
            if stripped.startswith(("- ", "* ")):
                entry = stripped[2:].strip()
                if entry:
                    alerts.append(entry)
            elif alerts:
                break
        if alerts:
            return alerts
    if first.startswith("Watchdog:"):
        para_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if para_lines:
                    break
                continue
            if para_lines and stripped.startswith(("Shepherd triage proposal", "Shepherd info")):
                break
            para_lines.append(stripped)
        joined = " ".join(para_lines).strip()
        if joined.startswith("Watchdog:"):
            joined = joined[len("Watchdog:") :].strip()
        return [joined] if joined else [first]
    return [first]


def _fetch_hub_messages(hub_client: HubClient, *, limit: int) -> list[dict[str, Any]]:
    eff_limit = max(1, int(limit))
    recent = list(hub_client.list_messages(limit=eff_limit) or [])
    seen_ids: set[str] = set()
    merged: list[dict[str, Any]] = []
    for msg in recent:
        if not isinstance(msg, dict):
            continue
        mid = str(msg.get("id") or "").strip()
        if mid:
            if mid in seen_ids:
                continue
            seen_ids.add(mid)
        merged.append(msg)
    if len(recent) >= eff_limit:
        for msg in list(hub_client.list_messages(status="queued", limit=eff_limit) or []):
            if not isinstance(msg, dict):
                continue
            mid = str(msg.get("id") or "").strip()
            if mid:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            merged.append(msg)
    return merged


def _message_to_item(msg: dict[str, Any], *, alerts: list[str] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": str(msg.get("id") or ""),
        "kind": str(msg.get("kind") or ""),
        "status": str(msg.get("status") or ""),
        "from": str(msg.get("from_addr") or msg.get("from_agent") or ""),
        "to": str(msg.get("to_addr") or msg.get("to_agent") or ""),
        "from_agent": str(msg.get("from_agent") or ""),
        "to_agent": str(msg.get("to_agent") or ""),
        "bead_id": str(msg.get("bead_id") or ""),
        "project": str(msg.get("project") or ""),
        "created_at": str(msg.get("created_at") or ""),
        "body": str(msg.get("body") or ""),
    }
    if alerts is not None:
        item["alerts"] = alerts
    return item


def _question_to_item(q: dict[str, Any]) -> dict[str, Any]:
    options = [str(o) for o in (q.get("options") or [])]
    agent = str(q.get("agent") or "").strip()
    terminal = str(q.get("terminal") or "").strip()
    question_text = str(q.get("question") or "")
    return {
        "id": str(q.get("id") or ""),
        "kind": "question",
        "status": str(q.get("status") or "pending"),
        "from": agent or terminal,
        "to": "human",
        "agent": agent,
        "terminal": terminal,
        "bead_id": str(q.get("bead_id") or ""),
        "project": str(q.get("project") or ""),
        "created_at": str(q.get("created_at") or ""),
        "body": question_text,
        "question": question_text,
        "options": options,
        "recommended": q.get("recommended"),
        "multi": bool(q.get("multi", False)),
    }


def _webhook_event_to_item(ev: dict[str, Any]) -> dict[str, Any]:
    slug = str(ev.get("webhook_slug") or "").strip()
    wh_name = str(ev.get("webhook_name") or "").strip()
    body = str(ev.get("rendered_prompt") or ev.get("payload_preview") or ev.get("summary") or "")
    return {
        "id": str(ev.get("id") or ""),
        "kind": "webhook",
        "status": str(ev.get("status") or "held"),
        "from": slug or wh_name or "webhook",
        "to": str(ev.get("terminal") or ""),
        "webhook_id": str(ev.get("webhook_id") or ""),
        "webhook_slug": slug,
        "webhook_name": wh_name,
        "event_type": str(ev.get("event_type") or ""),
        "bead_id": str(ev.get("bead_id") or ""),
        "project": str(ev.get("project") or ""),
        "created_at": str(ev.get("received_at") or ev.get("created_at") or ""),
        "body": body,
    }


def _sort_newest_first(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda it: (str(it.get("created_at") or ""), str(it.get("id") or "")),
        reverse=True,
    )


def _classify_messages(
    messages: Sequence[dict[str, Any]],
    *,
    own_machine: str,
) -> dict[str, list[dict[str, Any]]]:
    queued_actions: list[dict[str, Any]] = []
    shepherd_retries: list[dict[str, Any]] = []
    watchdog_alerts: list[dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get("identity_state", "canonical") != "canonical":
            continue
        to_addr = str(msg.get("to_addr") or "").strip()
        if not is_canonical_terminal(to_addr):
            continue
        target_machine, _ = parse_canonical_terminal(to_addr)
        if target_machine != own_machine:
            continue

        kind = str(msg.get("kind") or "").strip().lower()
        status = str(msg.get("status") or "").strip().lower()
        clean_body = _strip_wire_prefix(str(msg.get("body") or ""))

        if kind == "note" and _is_exit_note(clean_body):
            continue
        if kind == "report" and _is_watchdog_body(clean_body):
            alerts = _parse_watchdog_alerts(clean_body)
            watchdog_alerts.append(_message_to_item(msg, alerts=alerts))
            continue
        if _is_shepherd_retry_message(kind, clean_body):
            shepherd_retries.append(_message_to_item(msg))
            continue
        if status == "queued" and kind in ("request", "note"):
            queued_actions.append(_message_to_item(msg))

    return {
        "queued_action_messages": queued_actions,
        "shepherd_retry": shepherd_retries,
        "watchdog_alerts": watchdog_alerts,
    }


def collect_inbox(
    hub_client: HubClient,
    *,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
    limit: int = DEFAULT_INBOX_LIMIT,
) -> dict[str, Any]:
    """Collect and classify operator inbox items from team-hub for this machine."""
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    own_machine = id_ctx.own_machine

    raw_messages = _fetch_hub_messages(hub_client, limit=limit)
    raw_questions = list(hub_client.list_questions(status="pending") or [])
    try:
        raw_webhooks = list(hub_client.list_webhook_events(status="held", limit=limit) or [])
    except HubError as exc:
        if exc.status_code == 404:
            raw_webhooks = []
        else:
            raise

    classified = _classify_messages(raw_messages, own_machine=own_machine)
    pending_questions = [
        _question_to_item(q)
        for q in raw_questions
        if isinstance(q, dict) and str(q.get("status") or "").strip().lower() == "pending"
    ]
    held_webhooks = [
        _webhook_event_to_item(ev)
        for ev in raw_webhooks
        if isinstance(ev, dict) and str(ev.get("status") or "").strip().lower() == "held"
    ]

    by_bucket: dict[str, list[dict[str, Any]]] = {
        "queued_action_messages": classified["queued_action_messages"],
        "pending_questions": pending_questions,
        "shepherd_retry": classified["shepherd_retry"],
        "watchdog_alerts": classified["watchdog_alerts"],
        "held_webhooks": held_webhooks,
    }

    buckets: list[dict[str, Any]] = []
    for name, label in BUCKET_SPECS:
        items = by_bucket.get(name) or []
        if not items:
            continue
        sorted_items = _sort_newest_first(items)
        buckets.append(
            {
                "name": name,
                "label": label,
                "count": len(sorted_items),
                "items": sorted_items,
            }
        )

    total = sum(b["count"] for b in buckets)
    return {
        "own_machine": own_machine,
        "total": total,
        "buckets": buckets,
    }


def _short_party(agent: str | None, addr: str | None, own_machine: str) -> str:
    clean_agent = str(agent or "").strip()
    if clean_agent:
        return clean_agent
    clean_addr = str(addr or "").strip()
    if not clean_addr:
        return "-"
    if is_canonical_terminal(clean_addr):
        mach, term = parse_canonical_terminal(clean_addr)
        return term if mach == own_machine else clean_addr
    return clean_addr


def _short_ts(ts: str | None) -> str:
    clean = str(ts or "").strip()
    if len(clean) >= 19:
        return clean[:19].replace("T", " ")
    return clean or "-"


def _one_line(text: str | None, max_len: int = 120) -> str:
    collapsed = " ".join(str(text or "").split())
    if not collapsed:
        return "-"
    if len(collapsed) > max_len:
        return collapsed[: max(1, max_len - 3)].rstrip() + "..."
    return collapsed


def format_inbox_text(data: dict[str, Any]) -> str:
    """Render operator inbox payload as a grouped human-readable table with a summary line."""
    buckets = data.get("buckets") or []
    total = int(data.get("total") or 0)
    own_machine = str(data.get("own_machine") or "")
    if not buckets:
        return "Inbox: 0 items needing attention."

    lines: list[str] = []
    for idx, bucket in enumerate(buckets):
        if idx > 0:
            lines.append("")
        name = str(bucket.get("name") or "")
        label = str(bucket.get("label") or name)
        count = int(bucket.get("count") or 0)
        lines.append(f"{label} ({count}):")
        for item in bucket.get("items") or []:
            item_id = str(item.get("id") or "")
            ts = _short_ts(item.get("created_at"))
            if name == "pending_questions":
                bead = str(item.get("bead_id") or "").strip() or "-"
                agent = str(item.get("agent") or item.get("terminal") or "").strip() or "-"
                q_text = _one_line(item.get("question") or item.get("body"))
                opts = item.get("options") or []
                opts_part = f"  options: {', '.join(str(o) for o in opts)}" if opts else ""
                lines.append(f"  {item_id}  {ts}  {bead}  {agent}  {q_text}{opts_part}")
            elif name == "watchdog_alerts":
                dst = _short_party(item.get("to_agent"), item.get("to"), own_machine)
                alerts = item.get("alerts") or [_one_line(_strip_wire_prefix(item.get("body") or ""))]
                for alert_line in alerts:
                    lines.append(f"  {item_id}  {ts}  {dst}  {_one_line(alert_line, max_len=180)}")
            elif name == "held_webhooks":
                slug = str(item.get("webhook_slug") or item.get("webhook_name") or item.get("from") or "webhook")
                ev_type = str(item.get("event_type") or "").strip() or "-"
                bead = str(item.get("bead_id") or "").strip() or "-"
                preview = _one_line(item.get("body"))
                lines.append(f"  {item_id}  {ts}  {slug}  {ev_type}  [{bead}]  {preview}")
            else:
                kind = str(item.get("kind") or "").strip() or "-"
                src = _short_party(item.get("from_agent"), item.get("from"), own_machine)
                dst = _short_party(item.get("to_agent"), item.get("to"), own_machine)
                ctx_tag = str(item.get("bead_id") or item.get("project") or "").strip() or "-"
                preview = _one_line(_strip_wire_prefix(item.get("body") or ""))
                lines.append(f"  {item_id}  {ts}  {kind}  {src} -> {dst}  [{ctx_tag}]  {preview}")

    counts_part = ", ".join(f"{b['name']}={b['count']}" for b in buckets)
    lines.append("")
    lines.append(f"Summary: {total} item(s) across {len(buckets)} bucket(s) ({counts_part})")
    return "\n".join(lines)


def _cmd_inbox(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    limit = max(1, int(getattr(args, "limit", DEFAULT_INBOX_LIMIT)))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = collect_inbox(
            eff_hub,
            hc_runner=ctx.hc_runner,
            limit=limit,
        )
        _print_output(res, as_json, format_inbox_text)
        return 0 if int(res.get("total") or 0) == 0 else 1


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_inbox = subparsers.add_parser(
        "inbox",
        help="Show operator inbox items (queued actions, questions, Shepherd retries, Watchdog alerts, held webhooks)",
    )
    p_inbox.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_INBOX_LIMIT,
        help=f"Maximum recent messages and webhook events to inspect (default: {DEFAULT_INBOX_LIMIT})",
    )
    p_inbox.add_argument("--json", action="store_true", help="Emit JSON output")
    p_inbox.set_defaults(func=_cmd_inbox)
