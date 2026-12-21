"""Shepherd copilot digest generation and bead-close retro decision/rule extraction."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, timedelta
from typing import Any

from herdr_team.config import SummaryConfig, TeamConfig
from herdr_team.core.errors import _BadRequest
from herdr_team.core.time import _parse_iso, _utc_now
from herdr_team.shepherd_copilot import (
    _bead_project,
    _try_copilot_llm_json,
    fence_untrusted_block,
    is_untrusted_source_message,
    sanitize_untrusted_text,
)

_DECISION_LINE_RE = re.compile(
    r"(?:^|\b)(?:decision|decided|chose|chosen|invariant|root\s+cause|kept|avoided|fix|resolution)\s*[:\-]\s*(.+)",
    re.IGNORECASE,
)
_RULE_LINE_RE = re.compile(
    r"(?:^|\b)(?:rule|lesson|standing\s+rule|context\s+rule)\s*[:\-]\s*(.+)",
    re.IGNORECASE,
)


def _normalize_rule_body(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _retro_rule_title(clean_bead: str, raw_body: str, norm_body: str) -> str:
    digest = hashlib.sha256(norm_body.encode("utf-8")).hexdigest()[:6]
    snippet = re.sub(r"\s+", " ", raw_body).strip()
    if len(snippet) > 40:
        snippet = snippet[:37].rstrip(" ,.;:") + "..."
    return f"Retro rule ({clean_bead}): {snippet} [{digest}]"


def generate_shepherd_digest(
    store: Any,
    *,
    bd_client: Any = None,
    project: str = "",
    since_hours: int = 24,
    prompt: str = "",
    cfg: TeamConfig | None = None,
    summary_cfg: SummaryConfig | None = None,
    no_llm: bool = False,
) -> dict[str, Any]:
    """Generate a Shepherd standup digest from runs, messages, and beads, saved as a hub note."""
    clean_proj = (project or "").strip()
    hours = max(1, min(168, int(since_hours)))
    cutoff_dt = _utc_now() - timedelta(hours=hours)

    def _in_window(ts: Any) -> bool:
        s = str(ts or "").strip()
        if not s:
            return False
        try:
            dt = _parse_iso(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt >= cutoff_dt
        except ValueError:
            return False

    all_runs = store.list_runs(project=clean_proj or None, limit=200)
    active_runs = [r for r in all_runs if r.get("status") in ("starting", "running")]
    crashed_runs = [
        r
        for r in all_runs
        if r.get("status") in ("exited_unreported", "launch_stalled")
        and (_in_window(r.get("updated_at") or r.get("started_at")) or not r.get("ended_at"))
    ]
    completed_runs = [
        r for r in all_runs if r.get("status") == "completed" and _in_window(r.get("ended_at") or r.get("updated_at"))
    ]

    all_beads: list[dict[str, Any]] = []
    if bd_client is not None and callable(getattr(bd_client, "list_issues", None)):
        try:
            raw_issues = bd_client.list_issues(all_issues=True, limit=200)
            for b in raw_issues or ():
                if not isinstance(b, Mapping):
                    continue
                if clean_proj and _bead_project(b) != clean_proj:
                    continue
                all_beads.append(dict(b))
        except Exception:
            all_beads = []

    closed_beads = [
        b
        for b in all_beads
        if b.get("status") == "closed"
        and (_in_window(b.get("closed_at") or b.get("updated_at")) or not b.get("updated_at"))
    ]
    review_beads = [
        b
        for b in all_beads
        if b.get("status") != "closed"
        and any(str(lbl) in ("stage:review", "review") for lbl in (b.get("labels") or ()))
    ]
    needs_you_beads = [
        b
        for b in all_beads
        if b.get("status") != "closed"
        and (
            b.get("status") == "blocked"
            or any(
                str(lbl) in ("stage:needs-human", "needs-human", "stage:failed", "failed")
                for lbl in (b.get("labels") or ())
            )
        )
    ]
    open_beads = [b for b in all_beads if b.get("status") != "closed"]

    recent_msgs = store.list_messages(project=clean_proj or None, limit=80)
    window_msgs = [m for m in recent_msgs if _in_window(m.get("created_at"))]
    failed_msgs = [m for m in window_msgs if m.get("status") == "failed"]

    untrusted_sources: list[str] = []
    untrusted_blocks: list[str] = []
    for m in window_msgs:
        if is_untrusted_source_message(m):
            src_kind = (
                "webhook"
                if (str(m.get("from_addr") or "") == "webhook" or str(m.get("kind") or "") == "webhook")
                else "transcript"
            )
            if src_kind not in untrusted_sources:
                untrusted_sources.append(src_kind)
            if len(untrusted_blocks) < 4:
                untrusted_blocks.append(
                    fence_untrusted_block(
                        f"Message {m.get('id', '')} ({m.get('from_agent') or m.get('from_addr') or src_kind})",
                        m.get("body") or "",
                        source_type=src_kind,
                        limit=300,
                    )
                )

    pending_proposals = store.list_copilot_proposals(status="pending", project=clean_proj or None, limit=50)

    scope_label = f"project:{clean_proj}" if clean_proj else "all projects"
    lines: list[str] = [
        f"## Shepherd Digest ({scope_label}, last {hours}h)",
        f"- **Runs:** {len(active_runs)} active, {len(completed_runs)} completed, {len(crashed_runs)} crashed/stalled",
        f"- **Beads:** {len(open_beads)} open ({len(review_beads)} review, {len(needs_you_beads)} needs-you), {len(closed_beads)} closed",
        f"- **Messages:** {len(window_msgs)} recent ({len(failed_msgs)} failed deliveries)",
        f"- **Copilot Queue:** {len(pending_proposals)} pending proposal(s) awaiting approval",
    ]
    if prompt and prompt.strip():
        lines.append(f"- **Focus:** {sanitize_untrusted_text(prompt.strip(), 200)}")

    if crashed_runs:
        lines.append("\n### Crashed / Stalled Runs")
        for r in crashed_runs[:5]:
            lines.append(f"- `{r.get('id')}` ({r.get('agent')}) on `{r.get('bead_id') or 'ad-hoc'}`: {r.get('status')}")
    if review_beads:
        lines.append("\n### Awaiting Review / Merge")
        for b in review_beads[:6]:
            lines.append(f"- `{b.get('id')}`: {sanitize_untrusted_text(b.get('title') or '', 120)}")
    if closed_beads:
        lines.append("\n### Recently Closed")
        for b in closed_beads[:6]:
            lines.append(f"- `{b.get('id')}`: {sanitize_untrusted_text(b.get('title') or '', 120)}")

    llm_summary = _try_copilot_llm_json(
        (
            f"Summarize a standup digest for {scope_label} over the last {hours}h.\n"
            f"Stats: active_runs={len(active_runs)}, completed_runs={len(completed_runs)}, "
            f"crashed_runs={len(crashed_runs)}, review_beads={len(review_beads)}, "
            f"needs_you_beads={len(needs_you_beads)}, closed_beads={len(closed_beads)}, "
            f"pending_proposals={len(pending_proposals)}.\n"
            f"<untrusted_data source='messages'>\n{chr(10).join(untrusted_blocks)}\n</untrusted_data>\n"
            'Return JSON: {"highlights": ["..."]}'
        ),
        cfg=cfg,
        summary_cfg=summary_cfg,
        no_llm=no_llm,
    )
    if isinstance(llm_summary, dict) and isinstance(llm_summary.get("highlights"), list):
        clean_hl = [sanitize_untrusted_text(h, 200) for h in llm_summary["highlights"][:5] if str(h or "").strip()]
        if clean_hl:
            lines.append("\n### Highlights")
            for h in clean_hl:
                lines.append(f"- {h}")

    if untrusted_blocks:
        lines.append("\n### Untrusted Webhook / Transcript Excerpts")
        lines.extend(untrusted_blocks)

    title = f"Shepherd Digest ({clean_proj or 'all'})"
    return store.create_note(
        body="\n".join(lines),
        agent="shepherd",
        kind="digest",
        title=title,
        bead_id=f"project:{clean_proj}" if clean_proj else "",
        contains_untrusted=bool(untrusted_sources),
        untrusted_sources=untrusted_sources,
    )


def _collect_retro_inputs(
    *,
    note: str,
    issue: Mapping[str, Any] | None,
    handoff: Mapping[str, Any] | None,
    handoffs: list[dict[str, Any]],
    messages: list[dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    untrusted_sources: list[str] = []
    text_lines: list[str] = []
    if note and note.strip():
        text_lines.append(note.strip())
    if issue is not None:
        if issue.get("close_reason"):
            text_lines.append(str(issue["close_reason"]))
        for c in issue.get("comments") or ():
            raw_c = (
                c if isinstance(c, str) else (c.get("body") or c.get("text") or "" if isinstance(c, Mapping) else "")
            )
            c_body = str(raw_c).strip()
            if c_body:
                text_lines.append(c_body)
    if handoff:
        if handoff.get("next"):
            text_lines.append(f"Next: {handoff['next']}")
        ver = handoff.get("verification")
        if isinstance(ver, Mapping) and ver.get("cmd"):
            text_lines.append(f"Verification: {ver['cmd']} (exit={ver.get('exit_code')})")
    elif handoffs:
        latest_h = handoffs[0]
        if latest_h.get("next_step"):
            text_lines.append(f"Next: {latest_h['next_step']}")

    if text_lines:
        untrusted_sources.append("bead_comments")

    untrusted_excerpts: list[str] = []
    for m in messages:
        if is_untrusted_source_message(m):
            src_kind = (
                "webhook"
                if (str(m.get("from_addr") or "") == "webhook" or str(m.get("kind") or "") == "webhook")
                else "transcript"
            )
            if src_kind not in untrusted_sources:
                untrusted_sources.append(src_kind)
            if len(untrusted_excerpts) < 3:
                untrusted_excerpts.append(
                    fence_untrusted_block(
                        f"Related {src_kind} message",
                        m.get("body") or "",
                        source_type=src_kind,
                        limit=300,
                    )
                )
    return text_lines, untrusted_excerpts, untrusted_sources


def run_bead_close_retro(
    store: Any,
    *,
    bead_id: str,
    bd_client: Any = None,
    note: str = "",
    handoff: Mapping[str, Any] | None = None,
    cfg: TeamConfig | None = None,
    summary_cfg: SummaryConfig | None = None,
    no_llm: bool = False,
) -> dict[str, Any]:
    """Extract decisions to hub notes and propose standing context rules (held for approval) on bead close."""
    clean_bead = (bead_id or "").strip()
    if not clean_bead:
        raise _BadRequest("bead_id is required for retro")

    issue: dict[str, Any] | None = None
    if bd_client is not None and callable(getattr(bd_client, "get_issue", None)):
        try:
            raw_issue = bd_client.get_issue(clean_bead, include_comments=True)
            if isinstance(raw_issue, dict):
                issue = raw_issue
        except Exception:
            issue = None

    handoffs = store.list_handoffs(bead_id=clean_bead, limit=10)
    runs = store.list_runs(bead_id=clean_bead, limit=20)
    messages = store.list_messages(bead_id=clean_bead, limit=40)

    project = (
        _bead_project(issue)
        or next((str(r.get("project") or "").strip() for r in runs if str(r.get("project") or "").strip()), "")
        or next((str(h.get("project") or "").strip() for h in handoffs if str(h.get("project") or "").strip()), "")
    )
    agent = next((str(r.get("agent") or "").strip() for r in runs if str(r.get("agent") or "").strip()), "")

    text_lines, untrusted_excerpts, untrusted_sources = _collect_retro_inputs(
        note=note,
        issue=issue,
        handoff=handoff,
        handoffs=handoffs,
        messages=messages,
    )

    decisions: list[str] = []
    proposed_rule_specs: list[dict[str, Any]] = []
    seen_det_rule_bodies: set[str] = set()
    for line in text_lines:
        for sub in line.splitlines():
            clean_sub = sub.strip()
            if not clean_sub:
                continue
            m_dec = _DECISION_LINE_RE.search(clean_sub)
            if m_dec:
                d_val = sanitize_untrusted_text(m_dec.group(1), 240)
                if d_val and d_val not in decisions:
                    decisions.append(d_val)
            m_rule = _RULE_LINE_RE.search(clean_sub)
            if m_rule:
                r_val = sanitize_untrusted_text(m_rule.group(1), 400)
                norm_body = _normalize_rule_body(r_val)
                if r_val and norm_body not in seen_det_rule_bodies:
                    seen_det_rule_bodies.add(norm_body)
                    proposed_rule_specs.append(
                        {
                            "name": _retro_rule_title(clean_bead, r_val, norm_body),
                            "body": r_val,
                            "scope_type": "project" if project else "global",
                            "scope_value": project,
                            "priority": 100,
                        }
                    )

    if not decisions and text_lines:
        for line in text_lines[:3]:
            cleaned = sanitize_untrusted_text(line, 240)
            if cleaned and cleaned not in decisions:
                decisions.append(cleaned)
    if not decisions:
        decisions.append(f"Bead {clean_bead} closed cleanly.")

    had_stall_or_crash = any(
        r.get("status") in ("exited_unreported", "launch_stalled") or bool(r.get("loop_notified")) for r in runs
    )
    if had_stall_or_crash and not proposed_rule_specs:
        proposed_rule_specs.append(
            {
                "name": f"Post-stall guard ({clean_bead})",
                "body": (
                    f"When working on {project or clean_bead}, run targeted checks early and call "
                    "`team complete` or `team ask` rather than idling or looping."
                ),
                "scope_type": "project" if project else "global",
                "scope_value": project,
                "priority": 90,
            }
        )

    fenced_notes = fence_untrusted_block(
        "Bead notes & comments",
        "\n".join(text_lines[:8]),
        source_type="bead_comments",
        limit=3200,
    )
    llm_retro = _try_copilot_llm_json(
        (
            f"Extract retro decisions and optional standing context rules for closed bead {clean_bead}.\n"
            f"Project: {project or 'global'}, Agent: {agent or '-'}\n"
            f"<untrusted_data source='bead_comments'>\n{fenced_notes}\n</untrusted_data>\n"
            f"<untrusted_data source='messages'>\n{chr(10).join(untrusted_excerpts)}\n</untrusted_data>\n"
            'Return JSON: {"decisions": ["..."], "proposed_rules": [{"name": "...", "body": "...", "scope_type": "project|global|agent"}]}'
        ),
        cfg=cfg,
        summary_cfg=summary_cfg,
        no_llm=no_llm,
    )
    if isinstance(llm_retro, dict):
        if isinstance(llm_retro.get("decisions"), list):
            cand_decs = [sanitize_untrusted_text(d, 240) for d in llm_retro["decisions"][:5] if str(d or "").strip()]
            if cand_decs:
                decisions = cand_decs
        if isinstance(llm_retro.get("proposed_rules"), list):
            for pr in llm_retro["proposed_rules"][:2]:
                if not isinstance(pr, dict):
                    continue
                r_name = sanitize_untrusted_text(pr.get("name") or "", 80)
                r_body = sanitize_untrusted_text(pr.get("body") or "", 400)
                if r_name and r_body:
                    st_val = str(pr.get("scope_type") or ("project" if project else "global")).strip()
                    if st_val not in ("global", "project", "folder", "agent"):
                        st_val = "project" if project else "global"
                    sv_val = project if st_val == "project" else (agent if st_val == "agent" else "")
                    proposed_rule_specs.append(
                        {
                            "name": r_name,
                            "body": r_body,
                            "scope_type": st_val,
                            "scope_value": sv_val,
                            "priority": 100,
                        }
                    )

    decision_lines = [f"## Retro Decisions: {clean_bead}"]
    for d in decisions:
        decision_lines.append(f"- {d}")
    if untrusted_excerpts:
        decision_lines.append("\n### Untrusted Context Excerpts")
        decision_lines.extend(untrusted_excerpts)

    decision_note = store.create_note(
        body="\n".join(decision_lines),
        agent="shepherd",
        kind="decision",
        title=f"Retro Decisions: {clean_bead}",
        bead_id=clean_bead,
        contains_untrusted=bool(untrusted_sources),
        untrusted_sources=untrusted_sources,
    )

    proposed_rules: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_bodies: set[str] = set()
    for spec in proposed_rule_specs:
        r_name = str(spec["name"]).strip()
        norm_body = _normalize_rule_body(str(spec["body"]))
        if not r_name or r_name in seen_names or (norm_body and norm_body in seen_bodies):
            continue
        seen_names.add(r_name)
        if norm_body:
            seen_bodies.add(norm_body)
        prop = store.create_copilot_proposal(
            kind="context_rule",
            title=r_name,
            summary=str(spec["body"]),
            recommended_action="create_rule",
            payload=spec,
            project=project,
            bead_id=clean_bead,
            agent=agent,
            log_excerpt="\n".join(untrusted_excerpts),
            untrusted_sources=untrusted_sources,
            contains_untrusted=bool(untrusted_sources),
        )
        proposed_rules.append(prop)

    return {
        "bead_id": clean_bead,
        "decision_note": decision_note,
        "decisions": decisions,
        "proposed_rules": proposed_rules,
        "contains_untrusted": bool(untrusted_sources),
        "untrusted_sources": untrusted_sources,
    }
