"""Automated comment filtering and batched notice formatting for lead bead notices."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from herdr_team.core.stage_labels import is_reserved_stage_label

_NOTE_WIRE_PREFIX = "[kind=note: terminal, do not reply with ack]"
_AUTOMATED_AUTHORS = frozenset({"watchdog", "merge_queue", "herdr-hub", "hub"})

_MERGED_ARROW_RE = re.compile(r"^merged\s+\S+\s*->\s*\S+")
_WORKER_EXIT_RE = re.compile(r"^worker terminal\s+.+\s+exited\s+\(code\s+")
_CHAIN_ESC_RE = re.compile(r"^chain\s+'[^']+'\s+escalated:")
_QA_MIRROR_RE = re.compile(r"^\[(?:question|answer)\s+[a-z0-9_-]+\]")
_HANDOFF_PREFIX_RE = re.compile(r"^\[?handoff\b[:\]]")

_AUTOMATED_PREFIXES = (
    "merged to integration",
    "merged verified branch",
    "merge queue bounced",
    "watchdog:",
    "ownership lease ",
    "shepherd triage approved:",
    "verification required before merge",
    "verification command '",
    "outcome 'done' requires a passing verification record",
    "repo knowledge committed",
    "repo knowledge held",
)


def is_automated_bead_comment(text: str, author: str = "") -> bool:
    """Return True if a bd comment is hub-automated (merge-gate, watchdog, Q/A mirror, handoff)."""
    if str(author or "").strip().lower() in _AUTOMATED_AUTHORS:
        return True
    text_l = " ".join(str(text or "").split()).strip().lower()
    if not text_l or any(text_l.startswith(p) for p in _AUTOMATED_PREFIXES):
        return True
    return bool(
        _MERGED_ARROW_RE.match(text_l)
        or _WORKER_EXIT_RE.match(text_l)
        or _CHAIN_ESC_RE.match(text_l)
        or _QA_MIRROR_RE.match(text_l)
        or _HANDOFF_PREFIX_RE.match(text_l)
    )


def extract_project_and_stage(status: str, labels: Sequence[str]) -> tuple[str, str, str]:
    """Return `(project_slug, stage_label, effective_stage)` for a bead."""
    clean_status = str(status or "").strip().lower()
    project = ""
    stage_label = ""
    for raw in labels:
        lbl = str(raw or "").strip()
        if not lbl:
            continue
        if lbl.startswith("project:"):
            project = lbl.split(":", 1)[1].strip() or project
        elif is_reserved_stage_label(lbl):
            stage_label = lbl.split(":", 1)[1].strip() if lbl.startswith("stage:") else lbl
    eff_stage = "done" if clean_status == "closed" else (stage_label or clean_status or "open")
    return project, stage_label, eff_stage


def _format_stage_transition(
    stage_from: str | None,
    stage_to: str | None,
    status_from: str | None,
    status_to: str | None,
    had_stage_label: bool,
) -> str:
    if stage_from is None or stage_to is None or stage_from == stage_to:
        return ""
    if status_from == "closed" and status_to != "closed":
        return f"reopened ({stage_from}->{stage_to})"
    if status_to == "closed" and not had_stage_label and stage_from == status_from:
        return f"closed ({stage_from}->done)"
    if had_stage_label or status_to == "closed":
        return f"stage {stage_from}->{stage_to}"
    return f"status {status_from}->{status_to}"


def _format_child_summary(bead_id: str, child_events: Sequence[Mapping[str, Any]]) -> str:
    if len(child_events) == 1:
        ch = child_events[0]
        ch_id = str(ch.get("child_id") or "").strip()
        ch_title = str(ch.get("child_title") or "").strip()
        parent_ref = str(ch.get("parent_id") or "").strip()
        if parent_ref and ch_id == bead_id:
            return f"new child of {parent_ref}"
        return f"new child {ch_id} ({ch_title})" if ch_title else f"new child {ch_id}"
    if len(child_events) > 1:
        ch_ids = ", ".join(str(ch.get("child_id") or "") for ch in child_events[:5])
        if len(child_events) > 5:
            ch_ids += f", +{len(child_events) - 5} more"
        return f"+{len(child_events)} children ({ch_ids})"
    return ""


def format_batched_bead_notice(batch: Mapping[str, Any]) -> dict[str, Any] | None:
    """Format a coalesced batch of bead change events into a `kind=note` queued message payload."""
    events = [ev for ev in (batch.get("events") or ()) if isinstance(ev, Mapping)]
    bead_id = str(batch.get("bead_id") or "").strip()
    bead_title = str(batch.get("bead_title") or "").strip() or bead_id
    to_addr = str(batch.get("to_addr") or batch.get("lead_addr") or "").strip()
    if not events or not bead_id or not to_addr:
        return None

    comment_authors: list[str] = []
    seen_authors: set[str] = set()
    comment_count = 0
    human_excerpts: list[tuple[str, str]] = []
    stage_from = stage_to = status_from = status_to = None
    had_stage_label = False
    assignee_from = assignee_to = None
    priority_from = priority_to = None
    has_priority_change = False
    project_from = project_to = None
    has_project_change = False
    child_events: list[Mapping[str, Any]] = []

    for ev in events:
        kind = str(ev.get("kind") or "")
        if kind == "comment":
            comment_count += 1
            author = str(ev.get("author") or "").strip() or "unknown"
            if author not in seen_authors:
                seen_authors.add(author)
                comment_authors.append(author)
            if ev.get("is_human"):
                clean_text = " ".join(str(ev.get("text") or "").split()).strip()
                if clean_text:
                    human_excerpts.append((author, clean_text[:200] + ("..." if len(clean_text) > 200 else "")))
        elif kind == "stage":
            if stage_from is None:
                stage_from, status_from = str(ev.get("from_stage") or ""), str(ev.get("from_status") or "")
            stage_to, status_to = str(ev.get("to_stage") or ""), str(ev.get("to_status") or "")
            had_stage_label = had_stage_label or bool(ev.get("had_stage_label"))
        elif kind == "assignee":
            if assignee_from is None:
                assignee_from = str(ev.get("from_val") or "")
            assignee_to = str(ev.get("to_val") or "")
        elif kind == "priority":
            if not has_priority_change:
                priority_from, has_priority_change = ev.get("from_val"), True
            priority_to = ev.get("to_val")
        elif kind == "project":
            if not has_project_change:
                project_from, has_project_change = str(ev.get("from_val") or ""), True
            project_to = str(ev.get("to_val") or "")
        elif kind == "new_child":
            child_events.append(ev)

    parts: list[str] = []
    if comment_count > 0:
        parts.append(f"+{comment_count} comment{'s' if comment_count != 1 else ''} (by {', '.join(comment_authors)})")
    stage_part = _format_stage_transition(stage_from, stage_to, status_from, status_to, had_stage_label)
    if stage_part:
        parts.append(stage_part)
    if assignee_from is not None and assignee_to is not None and assignee_from != assignee_to:
        parts.append(f"assignee {assignee_from or 'none'}->{assignee_to or 'none'}")
    if has_priority_change and priority_from != priority_to:
        p_from = f"P{priority_from}" if priority_from is not None else "none"
        p_to = f"P{priority_to}" if priority_to is not None else "none"
        parts.append(f"{p_from}->{p_to}")
    if has_project_change and project_from != project_to:
        parts.append(f"project {project_from or 'none'}->{project_to or 'none'}")
    child_part = _format_child_summary(bead_id, child_events)
    if child_part:
        parts.append(child_part)

    if not parts:
        return None
    header = (
        f"{bead_id} {bead_title}: {', '.join(parts)}" if bead_title != bead_id else f"{bead_id}: {', '.join(parts)}"
    )
    if len(parts) == 1 and comment_count == 1 and len(human_excerpts) == 1:
        body = f'{_NOTE_WIRE_PREFIX} {header}: "{human_excerpts[0][1]}"'
    elif human_excerpts:
        excerpt_strs = [f'{auth}: "{snip}"' for auth, snip in human_excerpts[:3]]
        if len(human_excerpts) > 3:
            excerpt_strs.append(f"(+{len(human_excerpts) - 3} more human comments)")
        body = f"{_NOTE_WIRE_PREFIX} {header} | " + "; ".join(excerpt_strs)
    else:
        body = f"{_NOTE_WIRE_PREFIX} {header}"

    return {
        "from_addr": "watchdog",
        "to_addr": to_addr,
        "from_agent": "beads",
        "to_agent": str(batch.get("to_agent") or ""),
        "project": str(batch.get("project") or ""),
        "bead_id": bead_id,
        "run_id": "",
        "kind": "note",
        "mode": "send",
        "status": "queued",
        "body": body,
    }
