"""Bounded hot-view projection for /snapshot?view=hot."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from herdr_team.core.time import parse_iso

HOT_SNAPSHOT_MAX_BYTES = 256_000

HOT_ASSIGNMENT_FIELDS: tuple[str, ...] = (
    "bead_id",
    "column",
    "state",
    "owner",
    "machine",
    "lead_addr",
    "identity_state",
    "run_id",
    "run_agent",
    "terminal",
    "terminal_agent",
    "terminal_live",
    "terminal_status",
    "project",
    "drift",
    "lease_status",
    "escalation_stage",
    "breaker_reason",
)

HOT_AGENT_FIELDS: tuple[str, ...] = (
    "slug",
    "name",
    "display_name",
    "role",
    "folder",
    "harness",
    "model",
    "thinking",
    "default_machine",
    "keep_worktree",
    "bypass_permissions",
    "enforce_groups",
    "groups",
    "policy",
    "max_hops",
    "description",
    "when_to_use",
    "effective_permissions",
    "source_path",
    "updated_at",
)

_ACTIVE_RUN_STATUSES = frozenset({"starting", "running", "launch_stalled"})
_EXITED_UNREPORTED_STATUS = "exited_unreported"
_ACTIVE_MSG_STATUSES = frozenset({"queued", "delivering"})
_ACTIVE_CHAIN_STATUSES = frozenset({"escalated", "halted", "running"})
_ACTIVE_MERGE_STATUSES = frozenset({"queued", "processing"})

_HOT_EXITED_RUNS_LIMIT = 50
_HOT_FINISHED_RUNS_LIMIT = 20
_HOT_FAILED_MSGS_LIMIT = 30
_HOT_OTHER_MSGS_LIMIT = 30
_HOT_MSG_BODY_MAX_CHARS = 1000
_HOT_ANSWERED_QUESTIONS_LIMIT = 15
_HOT_OTHER_WEBHOOK_EVENTS_LIMIT = 15
_HOT_OTHER_CHAIN_RUNS_LIMIT = 15
_HOT_PROPOSAL_PREVIEW_MAX_CHARS = 1000
_HOT_HANDOFFS_LIMIT = 50
_HOT_NOTES_LIMIT = 30
_HOT_NOTE_BODY_MAX_CHARS = 400
_HOT_OTHER_MERGE_QUEUE_LIMIT = 20


def _ts_key(raw_ts: Any) -> tuple[int, float, str]:
    text = str(raw_ts or "").strip()
    if not text:
        return (0, 0.0, "")
    try:
        return (1, parse_iso(text).timestamp(), text)
    except ValueError:
        return (0, 0.0, text)


def _encoded_size(payload: Mapping[str, Any]) -> int:
    return len(
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def _collect_closed_bead_ids(
    payload: Mapping[str, Any],
    beads: Sequence[Mapping[str, Any]],
) -> set[str]:
    closed: set[str] = set()
    for bead in beads:
        if isinstance(bead, Mapping) and str(bead.get("status") or "").strip().lower() == "closed":
            bid = str(bead.get("id") or "").strip()
            if bid:
                closed.add(bid)
    for row in payload.get("assignments") or ():
        if isinstance(row, Mapping) and str(row.get("bead_status") or "").strip().lower() == "closed":
            bid = str(row.get("bead_id") or "").strip()
            if bid:
                closed.add(bid)
    return closed


def _partition_runs(
    raw_runs: Sequence[Any],
    closed_bead_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
    active: list[dict[str, Any]] = []
    exited: list[dict[str, Any]] = []
    finished: list[dict[str, Any]] = []
    dropped = False
    for raw in raw_runs:
        if not isinstance(raw, Mapping):
            dropped = True
            continue
        item = dict(raw)
        status = str(item.get("status") or "").strip().lower()
        if status in _ACTIVE_RUN_STATUSES:
            active.append(item)
        elif status == _EXITED_UNREPORTED_STATUS:
            bid = str(item.get("bead_id") or "").strip()
            if bid and bid in closed_bead_ids:
                dropped = True
            else:
                exited.append(item)
        else:
            finished.append(item)
    exited.sort(key=lambda r: _ts_key(r.get("started_at")), reverse=True)
    finished.sort(key=lambda r: _ts_key(r.get("ended_at") or r.get("started_at")), reverse=True)
    kept_exited = exited[:_HOT_EXITED_RUNS_LIMIT]
    kept_finished = finished[:_HOT_FINISHED_RUNS_LIMIT]
    was_truncated = dropped or len(kept_exited) < len(exited) or len(kept_finished) < len(finished)
    return active, kept_exited, kept_finished, was_truncated


def _project_assignments(
    raw_assignments: Sequence[Any],
    closed_bead_ids: set[str],
) -> tuple[list[dict[str, Any]], bool]:
    kept: list[dict[str, Any]] = []
    was_truncated = False
    for raw in raw_assignments:
        if not isinstance(raw, Mapping):
            was_truncated = True
            continue
        bid = str(raw.get("bead_id") or "").strip()
        status = str(raw.get("bead_status") or "").strip().lower()
        if status == "closed" or (bid and bid in closed_bead_ids):
            was_truncated = True
            continue
        kept.append({field: raw[field] for field in HOT_ASSIGNMENT_FIELDS if field in raw})
    return kept, was_truncated


def _project_agents(raw_agents: Sequence[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in raw_agents:
        if not isinstance(raw, Mapping):
            continue
        existing_hash = raw.get("content_hash")
        if isinstance(existing_hash, str) and existing_hash.strip():
            content_hash = existing_hash
        else:
            digest_src = str(raw.get("markdown") or json.dumps(raw, sort_keys=True))
            content_hash = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]
        summary = {field: raw[field] for field in HOT_AGENT_FIELDS if field in raw}
        summary["content_hash"] = content_hash
        summary["summarized"] = True
        out.append(summary)
    return out


def _project_leases(
    raw_leases: Sequence[Any],
    closed_bead_ids: set[str],
) -> tuple[list[dict[str, Any]], bool]:
    kept: list[dict[str, Any]] = []
    for raw in raw_leases:
        if not isinstance(raw, Mapping):
            continue
        status = str(raw.get("status") or "").strip().lower()
        bid = str(raw.get("bead_id") or "").strip()
        if status == "active" and (not bid or bid not in closed_bead_ids):
            kept.append(dict(raw))
    return kept, len(kept) < len(raw_leases)


def _partition_messages(
    raw_messages: Sequence[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
    active: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    body_trimmed = False
    for raw in raw_messages:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        status = str(item.get("status") or "").strip().lower()
        if status in _ACTIVE_MSG_STATUSES:
            active.append(item)
            continue
        body = item.get("body")
        if isinstance(body, str) and len(body) > _HOT_MSG_BODY_MAX_CHARS:
            item["body"] = body[:_HOT_MSG_BODY_MAX_CHARS]
            body_trimmed = True
        if status == "failed":
            failed.append(item)
        else:
            other.append(item)
    failed.sort(key=lambda m: _ts_key(m.get("created_at")), reverse=True)
    other.sort(key=lambda m: _ts_key(m.get("created_at")), reverse=True)
    kept_failed = failed[:_HOT_FAILED_MSGS_LIMIT]
    kept_other = other[:_HOT_OTHER_MSGS_LIMIT]
    was_truncated = body_trimmed or len(kept_failed) < len(failed) or len(kept_other) < len(other)
    return active, kept_failed, kept_other, was_truncated


def _partition_by_status(
    raw_items: Sequence[Any],
    *,
    keep_all_statuses: frozenset[str],
    sort_keys: tuple[str, ...],
    other_limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    pinned: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        if str(item.get("status") or "").strip().lower() in keep_all_statuses:
            pinned.append(item)
        else:
            other.append(item)
    other.sort(
        key=lambda row: _ts_key(next((row.get(k) for k in sort_keys if row.get(k)), "")),
        reverse=True,
    )
    kept_other = other[:other_limit]
    return pinned, kept_other, len(kept_other) < len(other)


def _trim_rows_field(
    rows: Sequence[Mapping[str, Any]],
    fields: tuple[str, ...],
    limit: int,
) -> tuple[list[dict[str, Any]], bool]:
    out: list[dict[str, Any]] = []
    changed = False
    for row in rows:
        item = dict(row)
        for field in fields:
            val = item.get(field)
            if isinstance(val, str) and len(val) > limit:
                item[field] = val[:limit]
                changed = True
        out.append(item)
    return out, changed


def _truncate_proposal_fields(item: dict[str, Any], limit: int) -> bool:
    trimmed = False
    for field in ("payload_json", "log_excerpt"):
        val = item.get(field)
        if isinstance(val, str) and len(val) > limit:
            item[field] = val[:limit]
            trimmed = True
    for field in ("payload", "executed_result"):
        val = item.get(field)
        if isinstance(val, Mapping):
            if (
                set(val.keys()) == {"_truncated", "preview"}
                and val.get("_truncated") is True
                and isinstance(val.get("preview"), str)
            ):
                preview = val["preview"]
                if len(preview) > limit:
                    item[field] = {"_truncated": True, "preview": preview[:limit]}
                    trimmed = True
            else:
                serialized = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
                if len(serialized) > limit:
                    item[field] = {"_truncated": True, "preview": serialized[:limit]}
                    trimmed = True
    return trimmed


def _project_proposals(raw_proposals: Sequence[Any]) -> tuple[list[dict[str, Any]], bool]:
    kept: list[dict[str, Any]] = []
    field_trimmed = False
    for raw in raw_proposals:
        if not isinstance(raw, Mapping):
            continue
        if str(raw.get("status") or "").strip().lower() != "pending":
            continue
        item = dict(raw)
        if _truncate_proposal_fields(item, _HOT_PROPOSAL_PREVIEW_MAX_CHARS):
            field_trimmed = True
        kept.append(item)
    return kept, field_trimmed or len(kept) < len(raw_proposals)


def _project_notes(raw_notes: Sequence[Any]) -> tuple[list[dict[str, Any]], bool]:
    items = [dict(n) for n in raw_notes if isinstance(n, Mapping)]
    items.sort(key=lambda n: _ts_key(n.get("created_at")), reverse=True)
    kept: list[dict[str, Any]] = []
    body_trimmed = False
    for item in items[:_HOT_NOTES_LIMIT]:
        body = item.get("body")
        if isinstance(body, str) and len(body) > _HOT_NOTE_BODY_MAX_CHARS:
            item["body"] = body[:_HOT_NOTE_BODY_MAX_CHARS]
            body_trimmed = True
        item["summarized"] = True
        kept.append(item)
    return kept, body_trimmed or len(kept) < len(items)


def _compute_ack_watermarks(raw_events: Sequence[Any]) -> dict[str, dict[str, str]]:
    working_osc_by_term: dict[str, str] = {}
    working_keys: dict[str, tuple[int, float, str]] = {}
    posted_by_from: dict[str, str] = {}
    posted_keys: dict[str, tuple[int, float, str]] = {}

    for ev in raw_events:
        if not isinstance(ev, Mapping):
            continue
        kind = str(ev.get("kind") or "").strip()
        ts = str(ev.get("ts") or "").strip()
        if not ts:
            continue
        pdata = ev.get("payload_data")
        if not isinstance(pdata, Mapping):
            pdata = {}

        if kind == "run.osc_status" and str(pdata.get("to_osc_status") or "").strip().lower() == "working":
            term = str(ev.get("terminal") or pdata.get("terminal") or "").strip()
            if term:
                cand_key = _ts_key(ts)
                if term not in working_keys or cand_key > working_keys[term]:
                    working_keys[term] = cand_key
                    working_osc_by_term[term] = ts
        elif kind == "message.posted":
            from_addr = str(pdata.get("from_addr") or "").strip()
            if from_addr:
                cand_key = _ts_key(ts)
                if from_addr not in posted_keys or cand_key > posted_keys[from_addr]:
                    posted_keys[from_addr] = cand_key
                    posted_by_from[from_addr] = ts

    return {
        "working_osc_by_term": working_osc_by_term,
        "posted_by_from": posted_by_from,
    }


def _combine_sorted(parts: Sequence[Sequence[dict[str, Any]]], sort_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    combined = [row for part in parts for row in part]
    combined.sort(
        key=lambda row: _ts_key(next((row.get(k) for k in sort_keys if row.get(k)), "")),
        reverse=True,
    )
    return combined


class _BudgetStage(NamedTuple):
    notes: int
    note_chars: int
    handoffs: int
    answered_q: int
    other_wh: int
    other_chains: int
    other_mq: int
    failed_msgs: int
    other_msgs: int
    msg_chars: int
    finished_runs: int
    exited_runs: int
    prop_chars: int


_BUDGET_STAGES: tuple[_BudgetStage, ...] = (
    _BudgetStage(
        notes=10,
        note_chars=200,
        handoffs=20,
        answered_q=5,
        other_wh=5,
        other_chains=5,
        other_mq=5,
        failed_msgs=_HOT_FAILED_MSGS_LIMIT,
        other_msgs=_HOT_OTHER_MSGS_LIMIT,
        msg_chars=_HOT_MSG_BODY_MAX_CHARS,
        finished_runs=_HOT_FINISHED_RUNS_LIMIT,
        exited_runs=_HOT_EXITED_RUNS_LIMIT,
        prop_chars=_HOT_PROPOSAL_PREVIEW_MAX_CHARS,
    ),
    _BudgetStage(
        notes=5,
        note_chars=120,
        handoffs=10,
        answered_q=0,
        other_wh=0,
        other_chains=0,
        other_mq=0,
        failed_msgs=10,
        other_msgs=10,
        msg_chars=300,
        finished_runs=5,
        exited_runs=10,
        prop_chars=400,
    ),
    _BudgetStage(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 200),
    _BudgetStage(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 120),
)


def _shed_final_overflow(
    out: dict[str, Any],
    *,
    max_bytes: int,
    active_msgs: list[dict[str, Any]],
    held_wh: list[dict[str, Any]],
    truncated: dict[str, bool],
) -> None:
    sorted_active_msgs = _combine_sorted([active_msgs], ("created_at",))
    for body_cap in (1000, 256):
        trimmed_msgs, changed = _trim_rows_field(sorted_active_msgs, ("body",), body_cap)
        if changed:
            sorted_active_msgs = trimmed_msgs
            out["messages"] = sorted_active_msgs
            truncated["messages"] = True
            if _encoded_size(out) <= max_bytes:
                return

    sorted_held_wh = _combine_sorted([held_wh], ("received_at",))
    trimmed_wh, wh_changed = _trim_rows_field(
        sorted_held_wh, ("rendered_prompt", "payload_preview", "headers_json"), 256
    )
    for item in trimmed_wh:
        headers = item.get("headers")
        if isinstance(headers, Mapping) and len(json.dumps(headers, ensure_ascii=False, separators=(",", ":"))) > 256:
            item["headers"] = {"_truncated": True}
            wh_changed = True
    if wh_changed:
        out["webhook_events"] = trimmed_wh
        truncated["webhook_events"] = True
        if _encoded_size(out) <= max_bytes:
            return

    cur_props = [dict(p) for p in out.get("copilot_proposals") or ()]
    trimmed_props, prop_changed = _trim_rows_field(cur_props, ("summary",), 120)
    if prop_changed:
        cur_props = trimmed_props
        out["copilot_proposals"] = cur_props
        truncated["copilot_proposals"] = True
        if _encoded_size(out) <= max_bytes:
            return
    while cur_props:
        cur_props = cur_props[: len(cur_props) // 2]
        out["copilot_proposals"] = cur_props
        truncated["copilot_proposals"] = True
        if _encoded_size(out) <= max_bytes:
            return

    cur_agents = out.get("agents") or ()
    if isinstance(cur_agents, list) and cur_agents:
        trimmed_agents, agents_changed = _trim_rows_field(cur_agents, ("description", "when_to_use"), 160)
        if agents_changed:
            out["agents"] = trimmed_agents
            truncated["agents"] = True
            if _encoded_size(out) <= max_bytes:
                return

    cur_runs = out.get("runs") or ()
    if isinstance(cur_runs, list) and cur_runs:
        new_runs: list[dict[str, Any]] = []
        runs_changed = False
        for row in cur_runs:
            item = dict(row)
            if str(item.get("status") or "").strip().lower() != "running" and "effective_permissions" in item:
                item.pop("effective_permissions", None)
                runs_changed = True
            new_runs.append(item)
        if runs_changed:
            out["runs"] = new_runs
            truncated["runs"] = True
            if _encoded_size(out) <= max_bytes:
                return

    while sorted_active_msgs:
        sorted_active_msgs = sorted_active_msgs[: len(sorted_active_msgs) // 2]
        out["messages"] = sorted_active_msgs
        truncated["messages"] = True
        if _encoded_size(out) <= max_bytes:
            return

    if _encoded_size(out) > max_bytes:
        out["budget_exceeded"] = True


def _apply_budget_guard(
    out: dict[str, Any],
    *,
    max_bytes: int,
    active_runs: list[dict[str, Any]],
    exited_runs: list[dict[str, Any]],
    finished_runs: list[dict[str, Any]],
    active_msgs: list[dict[str, Any]],
    failed_msgs: list[dict[str, Any]],
    other_msgs: list[dict[str, Any]],
    pending_questions: list[dict[str, Any]],
    answered_questions: list[dict[str, Any]],
    held_wh: list[dict[str, Any]],
    other_wh: list[dict[str, Any]],
    active_chains: list[dict[str, Any]],
    other_chains: list[dict[str, Any]],
    active_mq: list[dict[str, Any]],
    other_mq: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    handoffs: list[dict[str, Any]],
    proposals: list[dict[str, Any]],
    truncated: dict[str, bool],
) -> None:
    if _encoded_size(out) <= max_bytes:
        return

    for cfg in _BUDGET_STAGES:
        if len(notes) > cfg.notes:
            truncated["notes"] = True
        out["notes"], notes_trimmed = _trim_rows_field(notes[: cfg.notes], ("body",), cfg.note_chars)
        if notes_trimmed:
            truncated["notes"] = True

        if len(handoffs) > cfg.handoffs:
            truncated["handoffs"] = True
        out["handoffs"] = handoffs[: cfg.handoffs]

        for key, pinned, other, limit, sort_keys in (
            ("questions", pending_questions, answered_questions, cfg.answered_q, ("created_at",)),
            ("webhook_events", held_wh, other_wh, cfg.other_wh, ("received_at",)),
            ("chain_runs", active_chains, other_chains, cfg.other_chains, ("updated_at", "started_at")),
            ("merge_queue", active_mq, other_mq, cfg.other_mq, ("updated_at", "created_at")),
        ):
            if len(other) > limit:
                truncated[key] = True
            out[key] = _combine_sorted([pinned, other[:limit]], sort_keys)

        if len(failed_msgs) > cfg.failed_msgs or len(other_msgs) > cfg.other_msgs:
            truncated["messages"] = True
        capped_failed, f_trimmed = _trim_rows_field(failed_msgs[: cfg.failed_msgs], ("body",), cfg.msg_chars)
        capped_other, o_trimmed = _trim_rows_field(other_msgs[: cfg.other_msgs], ("body",), cfg.msg_chars)
        if f_trimmed or o_trimmed:
            truncated["messages"] = True
        out["messages"] = _combine_sorted([active_msgs, capped_failed, capped_other], ("created_at",))

        if len(exited_runs) > cfg.exited_runs or len(finished_runs) > cfg.finished_runs:
            truncated["runs"] = True
        out["runs"] = _combine_sorted(
            [active_runs, exited_runs[: cfg.exited_runs], finished_runs[: cfg.finished_runs]],
            ("started_at",),
        )

        capped_props: list[dict[str, Any]] = []
        for row in proposals:
            item = dict(row)
            if _truncate_proposal_fields(item, cfg.prop_chars):
                truncated["copilot_proposals"] = True
            capped_props.append(item)
        out["copilot_proposals"] = capped_props

        if _encoded_size(out) <= max_bytes:
            return

    for aux_key in ("automation_runs", "runbook_runs"):
        if isinstance(out.get(aux_key), list) and out[aux_key]:
            out[aux_key] = []
            truncated[aux_key] = True
            if _encoded_size(out) <= max_bytes:
                return

    _shed_final_overflow(
        out,
        max_bytes=max_bytes,
        active_msgs=active_msgs,
        held_wh=held_wh,
        truncated=truncated,
    )


def project_hot_snapshot(
    payload: Mapping[str, Any],
    *,
    beads: Sequence[Mapping[str, Any]] = (),
    max_bytes: int = HOT_SNAPSHOT_MAX_BYTES,
) -> dict[str, Any]:
    """Project a full snapshot payload into the bounded hot-view representation."""
    out = dict(payload)
    closed_bead_ids = _collect_closed_bead_ids(payload, beads)

    raw_runs = payload.get("runs") or ()
    active_runs, exited_runs, finished_runs, runs_truncated = _partition_runs(raw_runs, closed_bead_ids)
    out["runs"] = _combine_sorted([active_runs, exited_runs, finished_runs], ("started_at",))

    raw_assignments = payload.get("assignments") or ()
    assignments, assignments_truncated = _project_assignments(raw_assignments, closed_bead_ids)
    out["assignments"] = assignments

    out["agents"] = _project_agents(payload.get("agents") or ())

    raw_leases = payload.get("leases") or ()
    leases, leases_truncated = _project_leases(raw_leases, closed_bead_ids)
    out["leases"] = leases

    raw_messages = payload.get("messages") or ()
    active_msgs, failed_msgs, other_msgs, msgs_truncated = _partition_messages(raw_messages)
    out["messages"] = _combine_sorted([active_msgs, failed_msgs, other_msgs], ("created_at",))

    raw_questions = payload.get("questions") or ()
    pending_questions, answered_questions, questions_truncated = _partition_by_status(
        raw_questions,
        keep_all_statuses=frozenset({"pending"}),
        sort_keys=("answered_at", "created_at"),
        other_limit=_HOT_ANSWERED_QUESTIONS_LIMIT,
    )
    out["questions"] = _combine_sorted([pending_questions, answered_questions], ("created_at",))

    raw_wh = payload.get("webhook_events") or ()
    held_wh, other_wh, wh_truncated = _partition_by_status(
        raw_wh,
        keep_all_statuses=frozenset({"held", "approved", "dispatching"}),
        sort_keys=("received_at",),
        other_limit=_HOT_OTHER_WEBHOOK_EVENTS_LIMIT,
    )
    out["webhook_events"] = _combine_sorted([held_wh, other_wh], ("received_at",))

    raw_chains = payload.get("chain_runs") or ()
    active_chains, other_chains, chains_truncated = _partition_by_status(
        raw_chains,
        keep_all_statuses=_ACTIVE_CHAIN_STATUSES,
        sort_keys=("updated_at", "started_at"),
        other_limit=_HOT_OTHER_CHAIN_RUNS_LIMIT,
    )
    out["chain_runs"] = _combine_sorted([active_chains, other_chains], ("updated_at", "started_at"))

    proposals, proposals_truncated = _project_proposals(payload.get("copilot_proposals") or ())
    out["copilot_proposals"] = proposals

    raw_handoffs = [dict(h) for h in (payload.get("handoffs") or ()) if isinstance(h, Mapping)]
    raw_handoffs.sort(key=lambda h: _ts_key(h.get("created_at")), reverse=True)
    handoffs = raw_handoffs[:_HOT_HANDOFFS_LIMIT]
    handoffs_truncated = len(handoffs) < len(raw_handoffs)
    out["handoffs"] = handoffs

    raw_events = payload.get("run_events") or ()
    out["run_events"] = []
    out["ack_watermarks"] = _compute_ack_watermarks(raw_events)

    notes, notes_truncated = _project_notes(payload.get("notes") or ())
    out["notes"] = notes

    raw_mq = payload.get("merge_queue") or ()
    active_mq, other_mq, mq_truncated = _partition_by_status(
        raw_mq,
        keep_all_statuses=_ACTIVE_MERGE_STATUSES,
        sort_keys=("updated_at", "created_at"),
        other_limit=_HOT_OTHER_MERGE_QUEUE_LIMIT,
    )
    out["merge_queue"] = _combine_sorted([active_mq, other_mq], ("updated_at", "created_at"))

    truncated: dict[str, bool] = {
        "runs": runs_truncated,
        "assignments": assignments_truncated,
        "messages": msgs_truncated,
        "leases": leases_truncated,
        "handoffs": handoffs_truncated,
        "run_events": len(raw_events) > 0,
        "notes": notes_truncated,
        "copilot_proposals": proposals_truncated,
        "questions": questions_truncated,
        "webhook_events": wh_truncated,
        "chain_runs": chains_truncated,
        "merge_queue": mq_truncated,
    }
    out["snapshot_mode"] = "hot"
    out["truncated"] = truncated

    _apply_budget_guard(
        out,
        max_bytes=max_bytes,
        active_runs=active_runs,
        exited_runs=exited_runs,
        finished_runs=finished_runs,
        active_msgs=active_msgs,
        failed_msgs=failed_msgs,
        other_msgs=other_msgs,
        pending_questions=pending_questions,
        answered_questions=answered_questions,
        held_wh=held_wh,
        other_wh=other_wh,
        active_chains=active_chains,
        other_chains=other_chains,
        active_mq=active_mq,
        other_mq=other_mq,
        notes=notes,
        handoffs=handoffs,
        proposals=proposals,
        truncated=truncated,
    )
    return out


__all__ = [
    "HOT_AGENT_FIELDS",
    "HOT_ASSIGNMENT_FIELDS",
    "HOT_SNAPSHOT_MAX_BYTES",
    "project_hot_snapshot",
]
