"""Lead-first triage routing, no-bead informational cards, and overdue operator escalation."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from herdr_team.chains import dispatch_target_with_bead
from herdr_team.core.errors import _Conflict
from herdr_team.core.time import _parse_iso, _utc_iso
from herdr_team.herdr import hc_read
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityContext,
    InvalidIdentityError,
    is_canonical_machine,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.terminals import local_send_addr as terminal_local_send_addr

logger = logging.getLogger(__name__)

_TERMINAL_LEAD_STATUSES = frozenset({"completed", "aborted", "exited_unreported", "stopped_by_lead", "launch_stalled"})


def capture_run_log_tail(
    run: Mapping[str, Any] | None,
    *,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    hc_reader: Callable[[str], str] | None = None,
    lines: int = 40,
) -> str:
    if run is None:
        return ""
    term = str(run.get("terminal") or "").strip()
    mach = str(run.get("machine") or "").strip()
    if not term:
        return ""
    read_target = ""
    try:
        qualified = qualify_run_terminal(mach, term, identity_ctx=identity_ctx)
    except InvalidIdentityError:
        qualified = term
    if identity_ctx is not None and is_canonical_terminal(qualified):
        try:
            read_target = identity_ctx.route_for_terminal(qualified)
        except Exception:
            read_target = ""
    elif "/" in qualified:
        prefix, _ = qualified.split("/", 1)
        if prefix.strip() == hub_machine or hc_reader is not None:
            read_target = terminal_local_send_addr(qualified, hub_machine)
    elif mach in ("", "local", hub_machine):
        read_target = qualified
    if not read_target:
        return ""
    try:
        raw = hc_reader(read_target) if hc_reader is not None else hc_read(read_target, lines=lines)
    except Exception:
        return ""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    non_empty = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
    return "\n".join(non_empty[-lines:])


def pick_alternate_agent(
    current_agent: str, runs: list[dict[str, Any]], available_agents: list[str] | None = None
) -> str:
    clean_cur = (current_agent or "").strip()
    candidates: list[str] = []
    for a in available_agents or []:
        s = str(a or "").strip()
        if s and s != clean_cur and s != "shepherd" and s not in candidates:
            candidates.append(s)
    for r in runs:
        s = str(r.get("agent") or "").strip()
        if s and s != clean_cur and s != "shepherd" and s not in candidates:
            candidates.append(s)
    for fallback in ("coder", "planner", "reviewer"):
        if fallback != clean_cur and fallback not in candidates:
            candidates.append(fallback)
    return candidates[0] if candidates else (clean_cur or "coder")


def default_split_subtasks(bead_id: str, bead: Mapping[str, Any] | None) -> list[dict[str, str]]:
    title = str((bead or {}).get("title") or bead_id or "task").strip()
    return [
        {
            "title": f"{title}: isolate core fix/implementation",
            "description": f"Split from {bead_id}: implement the minimal core change with focused unit verification.",
            "issue_type": "task",
        },
        {
            "title": f"{title}: integration checks & edge cases",
            "description": f"Split from {bead_id}: verify integration paths, edge cases, and documentation.",
            "issue_type": "task",
        },
    ]


def _same_terminal_simple(a: str, b: str) -> bool:
    ca = (a or "").strip()
    cb = (b or "").strip()
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    ma, ba = ca.split("/", 1) if "/" in ca else ("", ca)
    mb, bb = cb.split("/", 1) if "/" in cb else ("", cb)
    if not ba or ba != bb or ("/" in ca and not ma) or ("/" in cb and not mb):
        return False
    if ma and mb:
        return False
    return (ma or mb) == "local"


def _normalize_lead_candidate(
    raw_addr: str,
    *,
    machine_hint: str = "",
    identity_ctx: IdentityContext | None = None,
) -> str:
    clean = (raw_addr or "").strip()
    if not clean or clean == HUMAN_SENTINEL:
        return ""
    if identity_ctx is not None:
        if is_canonical_terminal(clean):
            return clean
        try:
            if machine_hint and "/" not in clean:
                return qualify_run_terminal(machine_hint, clean, identity_ctx=identity_ctx)
            return identity_ctx.normalize_terminal(clean, allow_empty=True)
        except InvalidIdentityError:
            return ""
    if "/" not in clean and is_canonical_machine(machine_hint):
        try:
            return qualify_run_terminal(machine_hint, clean)
        except InvalidIdentityError:
            return ""
    return clean


def resolve_triage_lead(
    store: Any,
    *,
    target_run: Mapping[str, Any] | None,
    bead_runs: list[dict[str, Any]],
    project: str,
    bead_id: str = "",
    identity_ctx: IdentityContext | None = None,
    index: Any = None,
    lead_live_fn: Callable[[str, dict[str, Any] | None], bool] | None = None,
) -> tuple[str, str]:
    """Resolve `(lead_addr, lead_agent)` for a triage proposal, or `('', '')` if none."""
    run_term = str((target_run or {}).get("terminal") or "").strip()
    run_mach = str((target_run or {}).get("machine") or "").strip()
    eff_bead = (bead_id or str((target_run or {}).get("bead_id") or "")).strip()
    eff_id_ctx = identity_ctx or getattr(index, "identity_ctx", None)

    candidates: list[tuple[str, str]] = []
    if target_run is not None:
        raw_lead = str(target_run.get("lead_addr") or "").strip()
        if raw_lead and raw_lead != HUMAN_SENTINEL:
            candidates.append((raw_lead, run_mach))
    for br in bead_runs:
        raw_lead = str(br.get("lead_addr") or "").strip()
        if raw_lead and raw_lead != HUMAN_SENTINEL:
            candidates.append((raw_lead, str(br.get("machine") or run_mach).strip()))

    all_runs = store.list_runs(limit=100)
    active_runs = [r for r in all_runs if r.get("status") in ("starting", "running")]

    if not candidates and project and eff_bead:
        for ar in active_runs:
            if (
                str(ar.get("project") or "").strip() == project
                and ar.get("is_temp") is False
                and str(ar.get("lead_addr") or "").strip() in ("", HUMAN_SENTINEL)
                and str(ar.get("terminal") or "").strip()
            ):
                candidates.append((str(ar["terminal"]).strip(), str(ar.get("machine") or "").strip()))

    for raw_cand, mach_hint in candidates:
        norm = _normalize_lead_candidate(raw_cand, machine_hint=mach_hint, identity_ctx=eff_id_ctx)
        if not norm:
            continue
        same_as_target = (
            index.same_terminal(norm, run_term)
            if (run_term and index is not None)
            else (bool(run_term) and _same_terminal_simple(norm, run_term))
        )
        if same_as_target:
            continue
        if index is not None:
            matching_runs = [r for r in all_runs if index.match_run(norm, runs=[r]) is not None]
        else:
            matching_runs = [r for r in all_runs if _same_terminal_simple(str(r.get("terminal") or ""), norm)]
        active_lead_run: dict[str, Any] | None = None
        lead_agent = ""
        if matching_runs:
            latest = max(matching_runs, key=lambda r: str(r.get("started_at") or ""))
            if str(latest.get("status") or "") in _TERMINAL_LEAD_STATUSES:
                continue
            lead_agent = str(latest.get("agent") or "").strip()
            if str(latest.get("status") or "") in ("starting", "running"):
                active_lead_run = latest
        if "/" not in norm and active_lead_run is not None:
            r_term = str(active_lead_run.get("terminal") or "").strip()
            r_mach = str(active_lead_run.get("machine") or "").strip()
            if "/" in r_term:
                norm = r_term
            elif r_mach and r_mach != "local":
                norm = f"{r_mach}/{norm}"
        if lead_live_fn is not None and not lead_live_fn(norm, active_lead_run):
            continue
        return norm, lead_agent

    return "", ""


def build_lead_triage_question(
    *,
    proposal_id: str,
    bead_id: str,
    run_id: str,
    agent: str,
    recommended_action: str,
    alt_agent: str = "",
) -> str:
    """Format the concise question/action prompt recorded on the proposal for lead & escalation."""
    if recommended_action == "info" or not bead_id:
        return (
            f"Ad-hoc run {run_id or '-'} ({agent}) ended with no bead attached. "
            f"Dismiss with: team shepherd reject {proposal_id} --dismiss"
        )
    alt_part = f" --agent {alt_agent}" if alt_agent else ""
    return (
        f"Triage {bead_id} (run {run_id or '-'}, {agent}): proposed {recommended_action}. "
        f"Act via team shepherd approve {proposal_id} --action retry|reassign|split{alt_part} "
        f"or team shepherd reject {proposal_id} --dismiss"
    )


def deliver_triage_proposal_to_lead(
    store: Any,
    proposal: dict[str, Any],
    *,
    lead_addr: str,
    lead_agent: str = "",
    alt_agent: str = "",
    run_status: str = "",
) -> dict[str, Any]:
    """Record `lead_question` on the proposal and queue its interactive card message to `lead_addr`."""
    pid = str(proposal["id"])
    bead_id = str(proposal.get("bead_id") or "").strip()
    run_id = str(proposal.get("run_id") or "").strip()
    agent = str(proposal.get("agent") or "worker").strip()
    rec = str(proposal.get("recommended_action") or "retry").strip().lower()
    summary = str(proposal.get("summary") or "").strip()
    project = str(proposal.get("project") or "").strip()
    log_excerpt = str(proposal.get("log_excerpt") or "").strip()

    question = build_lead_triage_question(
        proposal_id=pid,
        bead_id=bead_id,
        run_id=run_id,
        agent=agent,
        recommended_action=rec,
        alt_agent=alt_agent,
    )
    updated = store.update_copilot_proposal(pid, {"lead_question": question}) or proposal

    if rec == "info" or not bead_id:
        body = (
            f"Shepherd info ({pid}): ad-hoc run {run_id or '-'} ({agent}) ended "
            f"({run_status or 'stopped'}) with no bead attached. Informational only; no retry proposed.\n"
            f"Dismiss: team shepherd reject {pid} --dismiss"
        )
    else:
        alt_lbl = alt_agent or "<agent>"
        lines = [
            f"Shepherd triage proposal ({pid}) for {bead_id} (run {run_id or '-'}, {agent}):",
            f"Recommended: {rec.upper()} - {summary}",
            "Actions:",
            f'  Dismiss:  team shepherd reject {pid} --dismiss --note "..."',
            f"  Retry:    team shepherd approve {pid} --action retry",
            f"  Split:    team shepherd approve {pid} --action split",
            f"  Reassign: team shepherd approve {pid} --action reassign --agent {alt_lbl}",
        ]
        if log_excerpt:
            lines.append(log_excerpt)
        body = "\n".join(lines)

    if (
        run_id
        and callable(getattr(store, "list_queued_messages", None))
        and callable(getattr(store, "update_message", None))
    ):
        for qm in store.list_queued_messages(limit=200):
            qm_run = str(qm.get("run_id") or "").strip()
            qm_body = str(qm.get("body") or "")
            is_coalesced_wd = (
                not qm_run
                and (str(qm.get("from_addr") or "") == "watchdog" or str(qm.get("from_agent") or "") == "watchdog")
                and ((bead_id and bead_id in qm_body) or (agent and agent in qm_body))
            )
            if (
                _same_terminal_simple(str(qm.get("to_addr") or ""), lead_addr)
                and str(qm.get("kind") or "") == "report"
                and (qm_run == run_id or is_coalesced_wd)
            ):
                merged_body = f"{qm_body.rstrip()}\n\n{body}"
                upd_msg = store.update_message(
                    str(qm["id"]),
                    {"body": merged_body},
                    only_if_queued=True,
                )
                if upd_msg is not None:
                    return updated

    store.post_message(
        from_addr="shepherd",
        to_addr=lead_addr,
        body=body,
        bead_id=bead_id,
        run_id=run_id,
        kind="request",
        mode="send",
        status="queued",
        from_agent="shepherd",
        to_agent=lead_agent,
        project=project,
    )
    return updated


def create_no_bead_triage_result(
    store: Any,
    *,
    clean_run_id: str,
    agent: str,
    run_status: str,
    project: str,
    machine: str,
    repo: str,
    log_excerpt: str,
    untrusted_sources: list[str],
    lead_addr: str,
    lead_agent: str,
    now_iso: str,
) -> dict[str, Any] | None:
    """For no-bead runs, return None when no lead exists or at most an informational card to the lead."""
    if not lead_addr:
        return None
    existing = store.list_copilot_proposals(kind="triage", run_id=clean_run_id, status="pending", limit=1)
    already_delivered = bool(existing and existing[0].get("lead_delivered_at"))
    payload = {
        "bead_id": "",
        "run_id": clean_run_id,
        "agent": agent,
        "machine": machine,
        "repo": repo,
        "project": project,
        "lead_addr": lead_addr,
        "target_agent": "",
        "subtasks": [],
        "run_status": run_status,
    }
    prop = store.create_copilot_proposal(
        kind="triage",
        title=f"Info {clean_run_id}: ad-hoc run {agent} ended",
        summary=f"Ad-hoc run {clean_run_id} ({agent}) ended ({run_status or 'stopped'}) with no bead attached. Informational only; no retry proposed.",
        recommended_action="info",
        payload=payload,
        project=project,
        bead_id="",
        run_id=clean_run_id,
        agent=agent,
        log_excerpt=log_excerpt,
        untrusted_sources=untrusted_sources,
        contains_untrusted=bool(untrusted_sources or log_excerpt),
        target_audience="lead",
        lead_addr=lead_addr,
        lead_delivered_at=now_iso,
    )
    if not already_delivered:
        prop = deliver_triage_proposal_to_lead(
            store,
            prop,
            lead_addr=lead_addr,
            lead_agent=lead_agent,
            run_status=run_status,
        )
    return prop


def escalate_overdue_triage_proposals(
    store: Any,
    *,
    now_dt: datetime,
    escalate_after_sec: int,
    bd_client: Any = None,
) -> list[dict[str, Any]]:
    """Escalate pending lead-targeted triage proposals to operator Inbox past `escalate_after_sec`."""
    if escalate_after_sec <= 0:
        return []
    pending = store.list_copilot_proposals(
        kind="triage",
        status="pending",
        target_audience="lead",
        limit=200,
    )
    escalated: list[dict[str, Any]] = []
    now_iso = _utc_iso(now_dt)
    for prop in pending:
        pid = str(prop.get("id") or "").strip()
        if not pid:
            continue
        bead_id = str(prop.get("bead_id") or "").strip()
        run_id = str(prop.get("run_id") or "").strip()
        if run_id:
            run_row = store.get_run(run_id)
            if run_row is not None and str(run_row.get("status") or "") in ("stopped_by_lead", "completed"):
                store.claim_copilot_proposal(
                    pid,
                    new_status="dismissed",
                    decision_note=f"Run {run_row.get('status')}",
                )
                continue
        if bead_id and bd_client is not None and callable(getattr(bd_client, "get_issue", None)):
            try:
                try:
                    issue = bd_client.get_issue(bead_id, include_comments=False)
                except TypeError:
                    issue = bd_client.get_issue(bead_id)
                if isinstance(issue, dict) and str(issue.get("status") or "").strip().lower() == "closed":
                    store.claim_copilot_proposal(pid, new_status="dismissed", decision_note="Bead closed")
                    continue
            except Exception:
                pass
        if str(prop.get("recommended_action") or "").strip().lower() == "info" or not bead_id:
            continue

        ref_ts = str(prop.get("lead_delivered_at") or prop.get("created_at") or "").strip()
        if not ref_ts:
            continue
        try:
            elapsed = (now_dt - _parse_iso(ref_ts)).total_seconds()
        except ValueError:
            continue
        if elapsed < float(escalate_after_sec):
            continue

        lead_lbl = str(prop.get("lead_addr") or "lead").strip()
        asked = str(prop.get("lead_question") or prop.get("title") or "").strip()
        esc_note = (
            f"Escalated after {int(elapsed)}s (window {escalate_after_sec}s): lead ({lead_lbl}) did not answer: {asked}"
        )
        upd = store.escalate_copilot_proposal(pid, escalation_note=esc_note, escalated_at=now_iso)
        if upd is not None:
            escalated.append(upd)
    return escalated


def _assert_triage_bead_owner(
    store: Any,
    *,
    bead_id: str,
    expected_run_id: str,
) -> None:
    if not bead_id:
        return
    get_lease = getattr(store, "get_bead_lease", None)
    if callable(get_lease):
        lease = get_lease(bead_id)
        if isinstance(lease, Mapping) and str(lease.get("status") or "") == "active":
            lease_run_id = str(lease.get("run_id") or "").strip()
            if not expected_run_id or lease_run_id != expected_run_id:
                raise _Conflict(f"bead_lease_owned_by_other_run: {bead_id} held by run {lease_run_id or 'unknown'}")
    list_runs = getattr(store, "list_runs", None)
    if callable(list_runs):
        for run in list_runs(bead_id=bead_id, limit=50) or ():
            if not isinstance(run, Mapping):
                continue
            r_status = str(run.get("status") or "").strip()
            r_id = str(run.get("id") or "").strip()
            if r_status in ("starting", "running") and r_id and r_id != expected_run_id:
                raise _Conflict(f"bead_has_active_run: {bead_id} owned by run {r_id}")


def _assert_bd_reassign_owner(bd_client: Any, *, bead_id: str, old_agent: str) -> None:
    if not bead_id or bd_client is None:
        return
    get_issue = getattr(bd_client, "get_issue", None)
    if not callable(get_issue):
        return
    issue = get_issue(bead_id)
    if not isinstance(issue, Mapping):
        return
    cur_assignee = str(issue.get("assignee") or "").strip()
    if cur_assignee and (not old_agent or cur_assignee != old_agent):
        raise _Conflict(f"bead_assigned_to_other_agent: {bead_id} assigned to {cur_assignee}")


def _release_owned_bead_lease(
    store: Any,
    *,
    bead_id: str,
    expected_run_id: str,
    reason: str,
) -> None:
    if not bead_id:
        return
    _assert_triage_bead_owner(store, bead_id=bead_id, expected_run_id=expected_run_id)
    # Never pass empty run_id to release_bead_lease, which treats "" as an unconditional wildcard release.
    if not expected_run_id:
        return
    if not callable(getattr(store, "release_bead_lease", None)):
        return
    released = store.release_bead_lease(bead_id, run_id=expected_run_id, reason=reason)
    if released is None:
        # Re-verify so a concurrent acquire between owner check and release fails closed.
        _assert_triage_bead_owner(store, bead_id=bead_id, expected_run_id=expected_run_id)


def execute_triage_action(
    store: Any,
    existing: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    eff_action: str,
    bead_id: str,
    eff_target_agent: str,
    subtasks: list[dict[str, Any]] | None,
    bd_client: Any,
    hc_runner: Callable[[list[str]], Any] | None,
    hc_sender: Callable[[str, str], Any] | None,
    team_cli_runner: Callable[[list[str]], Any] | None,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
) -> dict[str, Any]:
    """Execute an approved retry, reassign, or split triage action."""
    exec_res: dict[str, Any] = {"action": eff_action}
    expected_run_id = str(payload.get("run_id") or existing.get("run_id") or "").strip()
    if eff_action == "retry":
        retry_agent = str(payload.get("agent") or existing.get("agent") or "coder").strip()
        _release_owned_bead_lease(
            store,
            bead_id=bead_id,
            expected_run_id=expected_run_id,
            reason="triage:retry",
        )
        dispatch_spec = {
            "target_mode": "temp",
            "agent": retry_agent,
            "bead_id": bead_id,
            "prompt": f"Retry {bead_id or 'task'} after Shepherd triage. Inspect current state and finish cleanly.",
            "machine": str(payload.get("machine") or ""),
            "repo": str(payload.get("repo") or ""),
            "project": str(existing.get("project") or payload.get("project") or ""),
            "bypass_permissions": False,
            "allow_unscoped": True,
        }
        if team_cli_runner is not None or hc_runner is not None:
            res = dispatch_target_with_bead(
                store,
                dispatch_spec,
                hc_runner=hc_runner,
                hc_sender=hc_sender,
                team_cli_runner=team_cli_runner,
                hub_machine=hub_machine,
                identity_ctx=identity_ctx,
                source_label="shepherd_triage",
            )
            exec_res["dispatch"] = res
        else:
            exec_res["agent"] = retry_agent
            exec_res["bead_id"] = bead_id
        return exec_res

    if eff_action == "reassign":
        old_agent = str(payload.get("agent") or existing.get("agent") or "").strip()
        _assert_triage_bead_owner(store, bead_id=bead_id, expected_run_id=expected_run_id)
        if bead_id and bd_client is not None:
            _assert_bd_reassign_owner(bd_client, bead_id=bead_id, old_agent=old_agent)
        _release_owned_bead_lease(
            store,
            bead_id=bead_id,
            expected_run_id=expected_run_id,
            reason=f"triage:reassign:{eff_target_agent}",
        )
        if bead_id and bd_client is not None:
            if callable(getattr(bd_client, "release_issue", None)):
                bd_client.release_issue(
                    bead_id,
                    expected_assignee=old_agent or None,
                    force=False,
                )
            if callable(getattr(bd_client, "remove_label", None)):
                for lbl in ("stage:failed", "failed", *([f"agent:{old_agent}"] if old_agent else [])):
                    try:
                        bd_client.remove_label(bead_id, lbl)
                    except Exception as exc:
                        logger.debug("remove_label(%s, %s) skipped: %s", bead_id, lbl, exc)
            if callable(getattr(bd_client, "add_label", None)):
                bd_client.add_label(bead_id, f"agent:{eff_target_agent}")
            if callable(getattr(bd_client, "update_issue", None)):
                bd_client.update_issue(bead_id, {"assignee": eff_target_agent})
            if callable(getattr(bd_client, "add_comment", None)):
                bd_client.add_comment(
                    bead_id,
                    f"Shepherd triage approved: reassigned from {old_agent or '-'} to {eff_target_agent}.",
                )
        exec_res["from_agent"] = old_agent
        exec_res["target_agent"] = eff_target_agent
        exec_res["bead_id"] = bead_id
        return exec_res

    eff_subtasks = subtasks if isinstance(subtasks, list) and subtasks else list(payload.get("subtasks") or [])
    if not eff_subtasks:
        eff_subtasks = default_split_subtasks(bead_id, None)
    created_beads: list[dict[str, Any]] = []
    if bd_client is not None and callable(getattr(bd_client, "create_issue", None)):
        proj = str(existing.get("project") or payload.get("project") or "").strip()
        base_labels = [f"project:{proj}"] if proj else []
        for item in eff_subtasks:
            if not isinstance(item, Mapping):
                continue
            s_title = str(item.get("title") or "").strip()
            if not s_title:
                continue
            s_desc = str(item.get("description") or "").strip()
            s_type = str(item.get("issue_type") or "task").strip() or "task"
            created = bd_client.create_issue(
                title=s_title,
                issue_type=s_type,
                description=s_desc,
                labels=base_labels,
                parent_id=bead_id,
            )
            if isinstance(created, dict):
                created_beads.append(created)
        if callable(getattr(bd_client, "add_comment", None)):
            ids_str = ", ".join(str(b.get("id") or "") for b in created_beads if b.get("id"))
            bd_client.add_comment(
                bead_id,
                f"Shepherd triage approved: split into child beads ({ids_str or len(created_beads)}).",
            )
    exec_res["bead_id"] = bead_id
    exec_res["created_beads"] = created_beads
    return exec_res
