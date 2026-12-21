"""Bead change feed polling, diffing, actor/automated-comment filtering, and lead notice batching."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from herdr_team.core.errors import BeadsError
from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.herdr import HcRunner, hc_ls
from herdr_team.hub._bd_ops import get_issue_with_comments, list_issues_filtered
from herdr_team.hub._reconciler_bead_notices_fmt import (
    extract_project_and_stage as _extract_project_and_stage,
)
from herdr_team.hub._reconciler_bead_notices_fmt import (
    format_batched_bead_notice as _format_batched_bead_notice,
)
from herdr_team.hub._reconciler_bead_notices_fmt import (
    is_automated_bead_comment,
)
from herdr_team.hub._reconciler_exit_and_lead import (
    _is_terminal_shell_or_dead,
    is_lead_target_live,
)
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import HUMAN_SENTINEL, InvalidIdentityError, is_canonical_terminal, qualify_run_terminal
from herdr_team.terminals import TerminalIndex

logger = logging.getLogger("herdr_team.hub_server")

DEFAULT_BEAD_NOTICE_BATCH_SEC = 60.0
DEFAULT_BEAD_NOTICE_POLL_INTERVAL_SEC = 30.0
_HUMAN_AUTHORS = frozenset({"human", "operator"})


def _extract_parent_id(issue: Mapping[str, Any]) -> str:
    parent = str(issue.get("parent_id") or issue.get("parent") or "").strip()
    if parent:
        return parent
    for dep in issue.get("dependencies") or ():
        if (
            isinstance(dep, Mapping)
            and str(dep.get("dependency_type") or dep.get("type") or "").strip().lower() == "parent-child"
        ):
            pid = str(dep.get("id") or dep.get("depends_on_id") or "").strip()
            if pid:
                return pid
    return ""


def _comment_stable_id(comment: Mapping[str, Any], idx: int) -> str:
    cid = str(comment.get("id") or "").strip()
    if cid:
        return cid
    author = str(comment.get("author") or "").strip()
    created = str(comment.get("created_at") or "").strip()
    text = str(comment.get("text") or comment.get("body") or "")
    digest = hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"idx:{idx}:{author}:{created}:{digest}"


def _issue_actor(issue: Mapping[str, Any]) -> str:
    for key in ("actor", "updated_by", "last_actor", "created_by"):
        val = str(issue.get(key) or "").strip()
        if val:
            return val
    return ""


def _normalize_issue_fields(issue: Mapping[str, Any]) -> dict[str, Any]:
    title = str(issue.get("title") or "").strip()
    status = str(issue.get("status") or "").strip().lower()
    labels = sorted({str(x).strip() for x in (issue.get("labels") or ()) if str(x).strip()})
    assignee = str(issue.get("assignee") or "").strip()
    raw_pri = issue.get("priority")
    priority = int(raw_pri) if (raw_pri is not None and not isinstance(raw_pri, bool)) else None
    project, stage_label, eff_stage = _extract_project_and_stage(status, labels)
    parent_id = _extract_parent_id(issue)
    raw_comments = issue.get("comments")
    comment_count = (
        max(int(issue.get("comment_count") or 0), len(raw_comments))
        if isinstance(raw_comments, list)
        else int(issue.get("comment_count") or 0)
    )
    updated_at = str(issue.get("updated_at") or "").strip()
    return {
        "title": title,
        "status": status,
        "labels": labels,
        "assignee": assignee,
        "priority": priority,
        "project": project,
        "stage_label": stage_label,
        "eff_stage": eff_stage,
        "parent_id": parent_id,
        "raw_comments": raw_comments,
        "comment_count": comment_count,
        "updated_at": updated_at,
    }


def _make_fp(bid: str, nf: Mapping[str, Any], comment_count: int, last_cid: str) -> dict[str, Any]:
    return {
        "bead_id": bid,
        "title": nf["title"],
        "status": nf["status"],
        "labels": nf["labels"],
        "assignee": nf["assignee"],
        "priority": nf["priority"],
        "project": nf["project"],
        "parent_id": nf["parent_id"],
        "comment_count": comment_count,
        "last_comment_id": last_cid,
        "updated_at": nf["updated_at"],
    }


def _normalize_lead_addr(raw_addr: str, *, machine_hint: str, index: TerminalIndex) -> str:
    clean = str(raw_addr or "").strip()
    if not clean or clean == HUMAN_SENTINEL:
        return ""
    if index.identity_ctx is not None:
        if is_canonical_terminal(clean):
            return clean
        try:
            if machine_hint and "/" not in clean:
                return qualify_run_terminal(machine_hint, clean, identity_ctx=index.identity_ctx)
            return index.canonicalize_terminal(clean, allow_empty=True, allow_human=False)
        except InvalidIdentityError:
            return ""
    return f"{machine_hint}/{clean}" if ("/" not in clean and machine_hint and machine_hint != "local") else clean


def _lead_aliases_for_run_and_term(
    to_addr: str,
    to_agent: str,
    run: Mapping[str, Any] | None,
    term: Mapping[str, Any] | None,
) -> set[str]:
    aliases: set[str] = set()
    for cand in (
        to_agent,
        to_addr,
        to_addr.split("/", 1)[-1] if "/" in to_addr else "",
        str((run or {}).get("agent") or ""),
        str((term or {}).get("name") or ""),
    ):
        clean = str(cand or "").strip().lower()
        if clean:
            aliases.add(clean)
    labels = (term or {}).get("labels")
    if isinstance(labels, Mapping):
        for key in ("team.agent", "team.title"):
            val = str(labels.get(key) or "").strip().lower()
            if val:
                aliases.add(val)
    return aliases


def _query_lead_terminal_addrs(
    all_active_runs: Sequence[Mapping[str, Any]],
    index: TerminalIndex,
    hc_runner: HcRunner | None,
) -> list[str]:
    if (
        hc_runner is None
        or not all_active_runs
        or all(isinstance(t.get("labels"), Mapping) for t in index.live_terminals)
    ):
        return []
    try:
        lead_snap = hc_ls(all_terminals=True, label="team.lead=1", runner=hc_runner)
    except Exception:
        return []
    return [
        str(term.get("address") or "").strip()
        for term in (lead_snap.get("terminals") or ())
        if isinstance(term, Mapping)
        and str(term.get("state") or "").lower() in ("", "live")
        and str(term.get("address") or "").strip()
    ]


def _is_live_lead_run(
    run: Mapping[str, Any],
    index: TerminalIndex,
    *,
    lead_term_addrs: Sequence[str] = (),
) -> tuple[bool, dict[str, Any] | None]:
    if run.get("identity_state", "canonical") != "canonical" or run.get("status") not in ("starting", "running"):
        return False, None
    try:
        matched = index.find_for_run(dict(run), live_only=False)
    except InvalidIdentityError:
        return False, None
    if matched is not None and _is_terminal_shell_or_dead(matched):
        return False, None
    r_mach = str(run.get("machine") or "").strip()
    r_term = str(run.get("terminal") or "").strip()
    reconcilable = getattr(index, "reconcilable_machines", None)
    eff_reconcilable = reconcilable if reconcilable is not None else index.visible_machines
    if matched is None and (r_mach in eff_reconcilable or not r_term):
        return False, None
    labels = (matched or {}).get("labels")
    if isinstance(labels, Mapping) and any(
        k in labels for k in ("team.lead", "team.temp", "team.persistent", "team.agent")
    ):
        return str(labels.get("team.lead") or "") == "1", matched
    cand_addr = str((matched or {}).get("address") or r_term).strip()
    if cand_addr and any(index.same_terminal(cand_addr, la) for la in lead_term_addrs):
        return True, matched
    return (run.get("is_temp") is False) and (str(run.get("lead_addr") or "").strip() in ("", "human")), matched


def resolve_bead_lead_targets(
    bead_id: str,
    bead_project: str,
    *,
    parent_id: str = "",
    parent_project: str = "",
    all_active_runs: Sequence[Mapping[str, Any]],
    index: TerminalIndex,
    lead_term_addrs: Sequence[str] = (),
    store: HubStore | None = None,
    local_machine: str | None = None,
) -> list[dict[str, Any]]:
    """Return deduplicated live lead recipients for a bead (project leads + run.lead_addr)."""
    targets: list[dict[str, Any]] = []
    match_projects = {bead_project} if bead_project else ({parent_project} if parent_project else set())
    eff_local = local_machine if local_machine is not None else index.default_local
    active_run_dicts = [dict(r) for r in all_active_runs]

    def _add_target(to_addr: str, to_agent: str, run: Mapping[str, Any] | None, term: Mapping[str, Any] | None) -> None:
        if not to_addr or to_addr == HUMAN_SENTINEL:
            return
        aliases = _lead_aliases_for_run_and_term(to_addr, to_agent, run, term)
        for existing in targets:
            if index.same_terminal(existing["to_addr"], to_addr):
                if not existing["to_agent"] and to_agent:
                    existing["to_agent"] = to_agent
                existing["aliases"].update(aliases)
                return
        targets.append({"to_addr": to_addr, "to_agent": to_agent, "aliases": aliases})

    for run in all_active_runs:
        is_lead, matched_term = _is_live_lead_run(run, index, lead_term_addrs=lead_term_addrs)
        if not is_lead:
            continue
        labels = (matched_term or {}).get("labels")
        run_proj = str(run.get("project") or "").strip() or (
            str(labels.get("team.project") or "").strip() if isinstance(labels, Mapping) else ""
        )
        if not run_proj or run_proj not in match_projects:
            continue
        raw_term = str((matched_term or {}).get("address") or run.get("terminal") or "").strip()
        to_addr = _normalize_lead_addr(raw_term, machine_hint=str(run.get("machine") or ""), index=index)
        if not to_addr:
            continue
        if not is_lead_target_live(store, to_addr, lead_run=run, local_machine=eff_local, index=index):
            continue
        to_agent = str(run.get("agent") or "").strip() or (
            str(labels.get("team.agent") or "").strip() if isinstance(labels, Mapping) else ""
        )
        _add_target(to_addr, to_agent, run, matched_term)

    bead_keys = {b for b in (bead_id, parent_id) if b}
    for run in all_active_runs:
        if run.get("identity_state", "canonical") != "canonical" or run.get("status") not in ("starting", "running"):
            continue
        if str(run.get("bead_id") or "").strip() not in bead_keys:
            continue
        raw_lead = str(run.get("lead_addr") or "").strip()
        if not raw_lead or raw_lead == HUMAN_SENTINEL:
            continue
        to_addr = _normalize_lead_addr(raw_lead, machine_hint=str(run.get("machine") or ""), index=index)
        if not to_addr:
            continue
        matched_term = index.match(to_addr, live_only=False)
        lead_run = index.match_run(to_addr, runs=active_run_dicts)
        if not is_lead_target_live(store, to_addr, lead_run=lead_run, local_machine=eff_local, index=index):
            continue
        lead_labels = (matched_term or {}).get("labels")
        lead_proj = str((lead_run or {}).get("project") or "").strip() or (
            str(lead_labels.get("team.project") or "").strip() if isinstance(lead_labels, Mapping) else ""
        )
        if match_projects and lead_proj and lead_proj not in match_projects:
            continue
        to_agent = str((lead_run or {}).get("agent") or "").strip()
        if not to_agent and isinstance((matched_term or {}).get("labels"), Mapping):
            to_agent = str(matched_term["labels"].get("team.agent") or "").strip()
        _add_target(to_addr, to_agent, lead_run, matched_term)

    return targets


def _actor_matches_lead(actor: str, lead: Mapping[str, Any], index: TerminalIndex) -> bool:
    clean = str(actor or "").strip()
    return bool(clean) and (clean.lower() in lead["aliases"] or index.same_terminal(clean, lead["to_addr"]))


def _fetch_issue_comments(bd_client: Any, bead_id: str, raw_issue: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    raw_comments = raw_issue.get("comments")
    declared_count = int(raw_issue.get("comment_count") or 0)
    if isinstance(raw_comments, list) and (declared_count == 0 or len(raw_comments) >= declared_count):
        return [dict(c) for c in raw_comments if isinstance(c, Mapping)]
    if not callable(getattr(bd_client, "get_issue", None)):
        return [dict(c) for c in raw_comments if isinstance(c, Mapping)] if isinstance(raw_comments, list) else None
    detail = get_issue_with_comments(bd_client, bead_id)
    if isinstance(detail, Mapping) and isinstance(detail.get("comments"), list):
        return [dict(c) for c in detail["comments"] if isinstance(c, Mapping)]
    return None


def _slice_new_comments(
    comments: Sequence[Mapping[str, Any]],
    *,
    prev_last_comment_id: str,
    prev_comment_count: int,
    is_new_issue: bool,
) -> tuple[list[dict[str, Any]], str]:
    if not comments:
        return [], prev_last_comment_id
    indexed = [(c, _comment_stable_id(c, idx)) for idx, c in enumerate(comments)]
    last_cid = indexed[-1][1]
    if prev_last_comment_id:
        for idx, (_, cid) in enumerate(indexed):
            if cid == prev_last_comment_id:
                return [{**dict(c), "_stable_id": cid} for c, cid in indexed[idx + 1 :]], last_cid
    if is_new_issue:
        return [{**dict(c), "_stable_id": cid} for c, cid in indexed], last_cid
    if len(indexed) > prev_comment_count:
        return [{**dict(c), "_stable_id": cid} for c, cid in indexed[prev_comment_count:]], last_cid
    return [], last_cid


def _flush_due_batches(
    store: HubStore,
    *,
    now_dt: datetime,
    batch_window_sec: float,
    index: TerminalIndex,
    all_active_runs: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    active_run_dicts = [dict(r) for r in all_active_runs]

    def _build_if_live(batch: Mapping[str, Any]) -> dict[str, Any] | None:
        lead_addr = str(batch.get("lead_addr") or "").strip()
        if not lead_addr:
            return None
        lead_run = index.match_run(lead_addr, runs=active_run_dicts)
        if not is_lead_target_live(
            store,
            lead_addr,
            lead_run=lead_run,
            local_machine=index.default_local,
            index=index,
        ):
            return None
        return _format_batched_bead_notice(batch)

    return store.flush_due_bead_notice_batches(
        now_dt=now_dt,
        batch_window_sec=batch_window_sec,
        build_message=_build_if_live,
    )


def _fetch_issues_incremental(
    bd_client: Any, *, initialized: bool, cursor_updated_at: str
) -> list[dict[str, Any]] | None:
    """Fetch full board on initial baseline, or only issues updated since `cursor_updated_at`."""
    if initialized and cursor_updated_at:
        query_fn = getattr(bd_client, "query_issues", None)
        if callable(query_fn):
            try:
                raw = query_fn(f"updated>={cursor_updated_at}", all_issues=True, limit=100)
                return [dict(it) for it in raw if isinstance(it, Mapping)] if isinstance(raw, list) else None
            except BeadsError as exc:
                if exc.status_code not in (400, 404):
                    raise

    return list_issues_filtered(bd_client, all_issues=True, limit=100)


def _collect_new_comment_events(
    bd_client: Any,
    bid: str,
    issue: Mapping[str, Any],
    *,
    prev_last_cid: str,
    prev_comment_count: int,
    comment_count: int,
    is_new_issue: bool,
) -> tuple[list[dict[str, Any]], int, str, bool]:
    try:
        fetched_comments = _fetch_issue_comments(bd_client, bid, issue)
    except Exception as exc:
        logger.debug("bead_notices comment fetch failed for %s: %s", bid, exc)
        return [], prev_comment_count, prev_last_cid, True
    if fetched_comments is None:
        return [], prev_comment_count, prev_last_cid, True
    new_comments, new_last_cid = _slice_new_comments(
        fetched_comments,
        prev_last_comment_id=prev_last_cid,
        prev_comment_count=prev_comment_count,
        is_new_issue=is_new_issue,
    )
    events: list[dict[str, Any]] = []
    for c in new_comments:
        author = str(c.get("author") or "").strip()
        text = str(c.get("text") or c.get("body") or "")
        if not is_automated_bead_comment(text, author):
            events.append(
                {
                    "kind": "comment",
                    "comment_id": str(c.get("_stable_id") or ""),
                    "author": author or "unknown",
                    "text": text,
                    "is_human": author.lower() in _HUMAN_AUTHORS,
                }
            )
    return events, comment_count, new_last_cid, False


def _build_child_batch_appends(
    bid: str,
    nf: Mapping[str, Any],
    *,
    parent_fp: Mapping[str, Any],
    parent_project: str,
    parent_in_scope: bool,
    issue_actor: str,
    lead_targets: list[dict[str, Any]],
    all_active_runs: Sequence[Mapping[str, Any]],
    index: TerminalIndex,
    lead_term_addrs: Sequence[str],
    store: HubStore | None,
    now_iso: str,
) -> list[dict[str, Any]]:
    parent_id = nf["parent_id"]
    target_bead = parent_id if parent_in_scope else bid
    target_title = str(parent_fp.get("title") or parent_id).strip() if parent_in_scope else nf["title"]
    target_proj = (parent_project or nf["project"]) if parent_in_scope else nf["project"]
    child_ev = {
        "kind": "new_child",
        "child_id": bid,
        "child_title": nf["title"],
        "parent_id": parent_id,
        "actor": issue_actor,
    }
    child_targets = (
        resolve_bead_lead_targets(
            target_bead,
            target_proj,
            parent_id=parent_id,
            parent_project=parent_project,
            all_active_runs=all_active_runs,
            index=index,
            lead_term_addrs=lead_term_addrs,
            store=store,
            local_machine=index.default_local,
        )
        if target_bead != bid
        else lead_targets
    )
    out: list[dict[str, Any]] = []
    for lead in child_targets:
        if not (issue_actor and _actor_matches_lead(issue_actor, lead, index)):
            out.append(
                {
                    "lead_addr": lead["to_addr"],
                    "to_agent": lead["to_agent"],
                    "bead_id": target_bead,
                    "bead_title": target_title,
                    "project": target_proj,
                    "events": [child_ev],
                    "event_at": now_iso,
                }
            )
    return out


def _build_field_change_events(
    nf: Mapping[str, Any],
    prev: Mapping[str, Any],
    *,
    issue_actor: str,
) -> list[dict[str, Any]]:
    prev_status = str(prev.get("status") or "")
    prev_labels = list(prev.get("labels") or ())
    prev_project, prev_stage_label, prev_eff_stage = _extract_project_and_stage(prev_status, prev_labels)
    events: list[dict[str, Any]] = []
    if nf["status"] != prev_status or nf["stage_label"] != prev_stage_label:
        events.append(
            {
                "kind": "stage",
                "from_status": prev_status,
                "to_status": nf["status"],
                "from_stage": prev_eff_stage,
                "to_stage": nf["eff_stage"],
                "had_stage_label": bool(prev_stage_label or nf["stage_label"]),
                "actor": issue_actor,
            }
        )
    if nf["assignee"] != str(prev.get("assignee") or ""):
        events.append(
            {
                "kind": "assignee",
                "from_val": str(prev.get("assignee") or ""),
                "to_val": nf["assignee"],
                "actor": issue_actor,
            }
        )
    if nf["priority"] != prev.get("priority"):
        events.append(
            {"kind": "priority", "from_val": prev.get("priority"), "to_val": nf["priority"], "actor": issue_actor}
        )
    if nf["project"] != prev_project:
        events.append({"kind": "project", "from_val": prev_project, "to_val": nf["project"], "actor": issue_actor})
    return events


def _process_bead_watch_issue(
    bid: str,
    issue: Mapping[str, Any],
    nf: Mapping[str, Any],
    prev: Mapping[str, Any] | None,
    *,
    store: HubStore,
    bd_client: Any,
    issues_by_id: Mapping[str, Mapping[str, Any]],
    fingerprints: Mapping[str, Mapping[str, Any]],
    all_active_runs: Sequence[Mapping[str, Any]],
    index: TerminalIndex,
    lead_term_addrs: Sequence[str],
    now_iso: str,
    precomputed_field_events: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    is_new_issue = prev is None
    prev_comment_count = int(prev.get("comment_count") or 0) if prev else 0
    prev_last_cid = str(prev.get("last_comment_id") or "") if prev else ""
    comments_changed = nf["comment_count"] > prev_comment_count

    parent_id = nf["parent_id"]
    parent_fp = issues_by_id.get(parent_id) or fingerprints.get(parent_id) or {}
    parent_project, _, _ = _extract_project_and_stage(
        str(parent_fp.get("status") or ""), list(parent_fp.get("labels") or ())
    )
    parent_project = parent_project or str(parent_fp.get("project") or "")

    lead_targets = resolve_bead_lead_targets(
        bid,
        nf["project"],
        parent_id=parent_id if is_new_issue else "",
        parent_project=parent_project if is_new_issue else "",
        all_active_runs=all_active_runs,
        index=index,
        lead_term_addrs=lead_term_addrs,
        store=store,
        local_machine=index.default_local,
    )

    events: list[dict[str, Any]] = []
    issue_actor = _issue_actor(issue)
    new_last_cid = prev_last_cid
    effective_comment_count = nf["comment_count"]
    comment_failed = False

    if comments_changed and lead_targets:
        c_events, effective_comment_count, new_last_cid, comment_failed = _collect_new_comment_events(
            bd_client,
            bid,
            issue,
            prev_last_cid=prev_last_cid,
            prev_comment_count=prev_comment_count,
            comment_count=nf["comment_count"],
            is_new_issue=is_new_issue,
        )
        events.extend(c_events)

    appends: list[dict[str, Any]] = []
    if is_new_issue and parent_id:
        appends.extend(
            _build_child_batch_appends(
                bid,
                nf,
                parent_fp=parent_fp,
                parent_project=parent_project,
                parent_in_scope=(parent_id in issues_by_id or parent_id in fingerprints),
                issue_actor=issue_actor,
                lead_targets=lead_targets,
                all_active_runs=all_active_runs,
                index=index,
                lead_term_addrs=lead_term_addrs,
                store=store,
                now_iso=now_iso,
            )
        )
    elif prev is not None:
        if precomputed_field_events is not None:
            events.extend(precomputed_field_events)
        else:
            events.extend(_build_field_change_events(nf, prev, issue_actor=issue_actor))

    if events and lead_targets:
        for lead in lead_targets:
            lead_events = [
                ev
                for ev in events
                if not (
                    (ev.get("author") if ev["kind"] == "comment" else ev.get("actor", ""))
                    and _actor_matches_lead(
                        str(ev.get("author") if ev["kind"] == "comment" else ev.get("actor", "")),
                        lead,
                        index,
                    )
                )
            ]
            if lead_events:
                appends.append(
                    {
                        "lead_addr": lead["to_addr"],
                        "to_agent": lead["to_agent"],
                        "bead_id": bid,
                        "bead_title": nf["title"],
                        "project": nf["project"],
                        "events": lead_events,
                        "event_at": now_iso,
                    }
                )

    return _make_fp(bid, nf, effective_comment_count, new_last_cid), appends, comment_failed


def poll_and_notify_bead_notices(
    store: HubStore,
    *,
    bd_client: Any,
    all_active_runs: Sequence[Mapping[str, Any]],
    index: TerminalIndex,
    hc_runner: HcRunner | None = None,
    enabled: bool | None = None,
    now_dt: datetime | None = None,
    batch_window_sec: float = DEFAULT_BEAD_NOTICE_BATCH_SEC,
    poll_interval_sec: float = DEFAULT_BEAD_NOTICE_POLL_INTERVAL_SEC,
) -> list[dict[str, Any]]:
    """Poll bd issues on ~30s cadence, diff against stored fingerprints, and enqueue batched lead notices."""
    is_enabled = store.read_runtime_settings().lead_bead_notices if enabled is None else bool(enabled)
    if not is_enabled or bd_client is None:
        return []
    if not callable(getattr(bd_client, "list_issues", None)) and not callable(getattr(bd_client, "query_issues", None)):
        return []

    eff_now = now_dt or _utc_now()
    now_iso = _utc_iso(eff_now)
    eff_window = max(0.0, float(batch_window_sec))
    eff_poll_interval = max(0.0, float(poll_interval_sec))
    flushed = (
        _flush_due_batches(
            store,
            now_dt=eff_now,
            batch_window_sec=eff_window,
            index=index,
            all_active_runs=all_active_runs,
        )
        if eff_window > 0.0
        else []
    )

    cursor_state, fingerprints = store.get_bead_watch_state()
    initialized = bool(cursor_state.get("initialized"))
    max_updated_at = str(cursor_state.get("cursor_updated_at") or "")
    last_polled_at = str(cursor_state.get("last_polled_at") or "")
    if initialized and eff_poll_interval > 0.0 and last_polled_at:
        try:
            if 0.0 <= (eff_now - _parse_iso(last_polled_at)).total_seconds() < eff_poll_interval:
                return flushed
        except (TypeError, ValueError):
            pass

    try:
        raw_issues = _fetch_issues_incremental(bd_client, initialized=initialized, cursor_updated_at=max_updated_at)
    except Exception as exc:
        logger.debug("bead_notices poll skipped: %s", exc)
        return flushed
    if raw_issues is None:
        return flushed

    issues_by_id = {str(it["id"]).strip(): it for it in raw_issues if str(it.get("id") or "").strip()}
    lead_term_addrs: list[str] | None = None
    upserts: list[dict[str, Any]] = []
    batch_appends: list[dict[str, Any]] = []
    prev_cursor_updated_at = max_updated_at
    seen_updated_ats: list[str] = []
    failed_updated_ats: list[str] = []

    for bid, issue in issues_by_id.items():
        nf = _normalize_issue_fields(issue)
        if nf["updated_at"]:
            seen_updated_ats.append(nf["updated_at"])
        prev = fingerprints.get(bid)
        if not initialized:
            raw_comments = nf["raw_comments"]
            last_cid = (
                _comment_stable_id(raw_comments[-1], len(raw_comments) - 1)
                if isinstance(raw_comments, list) and raw_comments
                else ""
            )
            upserts.append(_make_fp(bid, nf, nf["comment_count"], last_cid))
            continue

        is_new_issue = prev is None
        prev_labels = list(prev.get("labels") or ()) if prev else []
        comments_changed = nf["comment_count"] > (int(prev.get("comment_count") or 0) if prev else 0)
        has_new_child = is_new_issue and bool(nf["parent_id"])
        field_events = [] if prev is None else _build_field_change_events(nf, prev, issue_actor=_issue_actor(issue))
        if not comments_changed and not has_new_child and not field_events:
            if (
                prev is None
                or nf["updated_at"] != str(prev.get("updated_at") or "")
                or nf["title"] != str(prev.get("title") or "")
                or nf["labels"] != prev_labels
                or nf["parent_id"] != str(prev.get("parent_id") or "")
            ):
                prev_cc = int(prev.get("comment_count") or 0) if prev else nf["comment_count"]
                prev_lcid = str(prev.get("last_comment_id") or "") if prev else ""
                upserts.append(_make_fp(bid, nf, prev_cc, prev_lcid))
            continue

        if lead_term_addrs is None:
            lead_term_addrs = _query_lead_terminal_addrs(all_active_runs, index, hc_runner)
        fp, appends, comment_failed = _process_bead_watch_issue(
            bid,
            issue,
            nf,
            prev,
            store=store,
            bd_client=bd_client,
            issues_by_id=issues_by_id,
            fingerprints=fingerprints,
            all_active_runs=all_active_runs,
            index=index,
            lead_term_addrs=lead_term_addrs,
            now_iso=now_iso,
            precomputed_field_events=field_events,
        )
        if comment_failed and nf["updated_at"]:
            failed_updated_ats.append(nf["updated_at"])
        upserts.append(fp)
        batch_appends.extend(appends)

    if failed_updated_ats:
        min_failed = min(failed_updated_ats)
        if min_failed <= prev_cursor_updated_at:
            next_cursor = prev_cursor_updated_at
        else:
            safe_ts = [ts for ts in seen_updated_ats if ts < min_failed]
            next_cursor = max([prev_cursor_updated_at, *safe_ts])
    else:
        next_cursor = max([prev_cursor_updated_at, *seen_updated_ats])

    store.save_bead_watch_state(
        initialized=True,
        cursor_updated_at=next_cursor,
        last_polled_at=now_iso,
        upserts=upserts,
        batch_appends=batch_appends,
        synced_at=now_iso,
    )
    if eff_window <= 0.0:
        flushed.extend(
            _flush_due_batches(
                store,
                now_dt=eff_now,
                batch_window_sec=0.0,
                index=index,
                all_active_runs=all_active_runs,
            )
        )
    return flushed
