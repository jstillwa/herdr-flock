"""Derived assignment row builder joining bd beads, hub runs, and hc terminals."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from herdr_team.core.stage_labels import (
    STAGE_FAILED,
    STAGE_NEEDS_HUMAN,
    STAGE_REVIEW,
)
from herdr_team.identity import (
    IdentityContext,
    is_canonical_machine,
    is_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex, extract_status, is_live_terminal

_SHELL_AGENTS = frozenset({"sh", "bash", "zsh", "fish", "pwsh"})
_NEEDS_HUMAN_LABELS = frozenset({STAGE_NEEDS_HUMAN, "needs-human"})
_FAILED_LABELS = frozenset({STAGE_FAILED, "failed"})
_REVIEW_LABELS = frozenset({STAGE_REVIEW, "review"})
_RUNNING_RUN_STATUSES = frozenset({"starting", "running"})
_ACTIVE_RUN_STATUSES = frozenset({"starting", "running", "launch_stalled", "exited_unreported"})
_FINISHED_RUN_STATUSES = frozenset({"completed", "aborted", "stopped_by_lead"})


def _is_newer_run(candidate: Mapping[str, Any], prev: Mapping[str, Any]) -> bool:
    cand_status = str(candidate.get("status") or "")
    prev_status = str(prev.get("status") or "")
    cand_running = cand_status in _RUNNING_RUN_STATUSES
    prev_running = prev_status in _RUNNING_RUN_STATUSES
    if cand_running != prev_running:
        return cand_running
    if cand_running and prev_running and cand_status != prev_status:
        return cand_status == "running"
    cand_ts = str(candidate.get("started_at") or candidate.get("updated_at") or "")
    prev_ts = str(prev.get("started_at") or prev.get("updated_at") or "")
    if cand_ts != prev_ts:
        return cand_ts > prev_ts
    cand_upd = str(candidate.get("updated_at") or candidate.get("started_at") or "")
    prev_upd = str(prev.get("updated_at") or prev.get("started_at") or "")
    if cand_upd != prev_upd:
        return cand_upd > prev_upd
    return str(candidate.get("id") or "") > str(prev.get("id") or "")


def _index_runs_by_bead(
    runs: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for run in runs:
        bead_id = str(run.get("bead_id") or "").strip()
        if not bead_id:
            continue
        prev = latest.get(bead_id)
        if prev is None or _is_newer_run(run, prev):
            latest[bead_id] = run
    active: dict[str, Mapping[str, Any]] = {
        bid: run for bid, run in latest.items() if str(run.get("status") or "") in _ACTIVE_RUN_STATUSES
    }
    return latest, active


def _normalize_terminal_entry(
    term: Mapping[str, Any],
    *,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    raw_addr = str(term.get("address") or "").strip()
    addr = raw_addr
    if addr and not is_canonical_terminal(addr) and identity_ctx is not None:
        try:
            addr = identity_ctx.normalize_terminal(addr, allow_empty=True) or raw_addr
        except Exception:
            addr = raw_addr
    labels = term.get("labels")
    clean_labels = dict(labels) if isinstance(labels, Mapping) else {}
    prog = term.get("program")
    prog_key = str(prog.get("key") or "").strip() if isinstance(prog, Mapping) else ""
    harness_agent = str(term.get("agent") or prog_key or "").strip()
    term_status, term_turn, _ = extract_status(dict(term))
    live = bool(is_live_terminal(dict(term)) and harness_agent.lower() not in _SHELL_AGENTS)
    return {
        "address": addr,
        "name": str(term.get("name") or "").strip(),
        "state": str(term.get("state") or "").strip().lower(),
        "status": term_status,
        "turn": term_turn,
        "harness_agent": harness_agent,
        "team_agent": str(clean_labels.get("team.agent") or "").strip(),
        "team_run": str(clean_labels.get("team.run") or "").strip(),
        "team_bead": str(clean_labels.get("team.bead") or "").strip(),
        "live": live,
    }


def _index_terminals(
    terminals: Sequence[Mapping[str, Any]],
    *,
    identity_ctx: IdentityContext | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_addr: dict[str, dict[str, Any]] = {}
    by_run: dict[str, dict[str, Any]] = {}
    by_bead: dict[str, dict[str, Any]] = {}

    def _prefer(existing: dict[str, Any] | None, cand: dict[str, Any]) -> dict[str, Any]:
        if existing is None:
            return cand
        if cand["live"] and not existing["live"]:
            return cand
        return existing

    for raw in terminals:
        if not isinstance(raw, Mapping):
            continue
        norm = _normalize_terminal_entry(raw, identity_ctx=identity_ctx)
        addr = norm["address"]
        if addr:
            by_addr[addr] = _prefer(by_addr.get(addr), norm)
        if norm["team_run"]:
            by_run[norm["team_run"]] = _prefer(by_run.get(norm["team_run"]), norm)
        if norm["team_bead"]:
            by_bead[norm["team_bead"]] = _prefer(by_bead.get(norm["team_bead"]), norm)
    return by_addr, by_run, by_bead


def _find_open_children_set(beads: Sequence[Mapping[str, Any]]) -> set[str]:
    all_ids = {str(b.get("id") or "").strip() for b in beads if b.get("id")}
    parents_with_open: set[str] = set()
    for b in beads:
        bid = str(b.get("id") or "").strip()
        if not bid or str(b.get("status") or "") == "closed":
            continue
        explicit_parent = str(b.get("parent_id") or b.get("parent") or "").strip()
        if explicit_parent and explicit_parent != bid:
            parents_with_open.add(explicit_parent)
        if "." in bid:
            prefix = bid.rsplit(".", 1)[0]
            if prefix and prefix != bid and prefix in all_ids:
                parents_with_open.add(prefix)
    return parents_with_open


def _bead_project(bead: Mapping[str, Any], run: Mapping[str, Any] | None) -> str:
    for lbl in bead.get("labels") or ():
        s = str(lbl or "").strip()
        if s.startswith("project:"):
            val = s.split(":", 1)[1].strip()
            if val:
                return val
    return str((run or {}).get("project") or "").strip()


def _match_terminal_for_bead(
    bead_id: str,
    run: Mapping[str, Any] | None,
    by_addr: dict[str, dict[str, Any]],
    by_run: dict[str, dict[str, Any]],
    by_bead: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    matched: dict[str, Any] | None = None
    run_id = str((run or {}).get("id") or "").strip()
    run_status = str((run or {}).get("status") or "").strip()
    run_unresolved = bool(
        run is not None
        and (
            run.get("identity_state") == "unresolved"
            or (run.get("machine") and not is_canonical_machine(str(run.get("machine"))))
        )
    )

    if run is not None and not run_unresolved:
        run_term = str(run.get("terminal") or "").strip()
        if run_term:
            cand = by_addr.get(run_term)
            if cand is not None and (not cand["team_run"] or cand["team_run"] == run_id):
                matched = cand
        if matched is None and run_id:
            matched = by_run.get(run_id)

    bead_term = by_bead.get(bead_id)
    if (
        bead_term is not None
        and bead_term["live"]
        and (
            matched is None
            or (
                not matched["live"]
                and run_status not in _RUNNING_RUN_STATUSES
                and (not bead_term["team_run"] or bead_term["team_run"] == run_id)
            )
        )
    ):
        matched = bead_term

    return matched


def build_assignment_rows(
    *,
    beads: Sequence[Mapping[str, Any]],
    ready_ids: Iterable[str] = (),
    runs: Sequence[Mapping[str, Any]] = (),
    terminals: Sequence[Mapping[str, Any]] = (),
    leases: Sequence[Mapping[str, Any]] = (),
    identity_ctx: IdentityContext | None = None,
) -> list[dict[str, Any]]:
    """Build one reconciled assignment row per bead joining bd, hub runs, and hc terminals."""
    ready_set = {str(x).strip() for x in ready_ids if str(x).strip()}
    latest_runs, active_runs = _index_runs_by_bead(runs)
    by_addr, by_run, by_bead = _index_terminals(terminals, identity_ctx=identity_ctx)
    open_children_parents = _find_open_children_set(beads)
    leases_by_bead: dict[str, Mapping[str, Any]] = {}
    for lease in leases:
        if not isinstance(lease, Mapping):
            continue
        bid = str(lease.get("bead_id") or "").strip()
        if bid:
            leases_by_bead[bid] = lease

    rows: list[dict[str, Any]] = []
    for bead in beads:
        bead_id = str(bead.get("id") or "").strip()
        if not bead_id:
            continue
        bead_status = str(bead.get("status") or "open").strip()
        bd_assignee = str(bead.get("assignee") or "").strip()
        labels = [str(x).strip() for x in (bead.get("labels") or ()) if str(x).strip()]
        label_set = set(labels)
        is_ready = bead_id in ready_set
        has_open_children = bead_id in open_children_parents

        active_run = active_runs.get(bead_id)
        latest_run = latest_runs.get(bead_id)
        run = active_run or latest_run

        run_id = str(run.get("id") or "").strip() if run is not None else ""
        raw_run_status = str(run.get("status") or "").strip() if run is not None else ""
        run_agent = str(run.get("agent") or "").strip() if run is not None else ""
        run_machine = str(run.get("machine") or "").strip() if run is not None else ""
        run_terminal = str(run.get("terminal") or "").strip() if run is not None else ""
        lead_addr = str(run.get("lead_addr") or "").strip() if run is not None else ""
        identity_state = str(run.get("identity_state") or "canonical").strip() if run is not None else "canonical"

        term = _match_terminal_for_bead(bead_id, run, by_addr, by_run, by_bead)
        term_live = bool(term and term["live"])
        term_addr = term["address"] if term is not None else run_terminal
        term_name = term["name"] if term is not None else ""
        term_agent = (term["team_agent"] or term["harness_agent"]) if term is not None else ""
        term_team_agent = term["team_agent"] if term is not None else ""
        term_state = term["state"] if term is not None else ""
        term_status = term["status"] if term is not None else ""
        term_turn = int(term["turn"]) if term is not None else 0

        run_finished = raw_run_status in _FINISHED_RUN_STATUSES
        is_different_live_term = bool(term_live and run_finished and term is not None and term["team_run"] != run_id)
        effective_run_status = str(active_run.get("status") or "") if active_run is not None else ""
        if (bead_status == "closed" and effective_run_status in ("exited_unreported", "launch_stalled")) or (
            effective_run_status == "exited_unreported" and term_live
        ):
            effective_run_status = ""

        has_needs_human = bool(label_set & _NEEDS_HUMAN_LABELS)
        has_failed = bool(label_set & _FAILED_LABELS)
        has_review = bool(label_set & _REVIEW_LABELS)
        has_needs_you = has_needs_human or has_failed

        has_live_work = bool(
            bead_status != "closed"
            and (
                effective_run_status in _RUNNING_RUN_STATUSES
                or (active_run is not None and active_run.get("status") == "exited_unreported" and term_live)
                or (run is None and term_live)
                or is_different_live_term
            )
        )

        if bead_status == "closed":
            column = "Done"
        elif (
            bead_status == "blocked" or has_needs_you or effective_run_status in ("launch_stalled", "exited_unreported")
        ):
            column = "Needs You"
        elif has_live_work:
            column = "In Progress"
        elif has_review:
            column = "Awaiting merge"
        elif bead_status == "in_progress":
            column = "In Progress"
        elif is_ready:
            column = "Ready"
        else:
            column = "Backlog / Blocked by deps"

        if has_live_work and (term_team_agent or run_agent):
            owner = term_team_agent or run_agent
            owner_source = "terminal" if term_team_agent else "run"
        elif active_run is not None and run_agent:
            owner = run_agent
            owner_source = "run"
        elif bd_assignee:
            owner = bd_assignee
            owner_source = "bead"
        elif run is not None and run_agent and (bead_status != "open" or has_review or has_needs_you):
            owner = run_agent
            owner_source = "run"
        else:
            owner = ""
            owner_source = ""

        if column == "Done":
            state = "done"
        elif column == "Needs You":
            if effective_run_status == "launch_stalled":
                state = "launch_stalled"
            elif effective_run_status == "exited_unreported":
                state = "exited_unreported"
            elif has_failed:
                state = "failed"
            else:
                state = "needs_human"
        elif column == "Awaiting merge":
            state = "awaiting_merge"
        elif column == "In Progress":
            if term_live and term_status in ("working", "blocked", "error", "idle"):
                state = term_status
            elif effective_run_status in _RUNNING_RUN_STATUSES:
                state = effective_run_status
            else:
                state = "in_progress"
        elif column == "Ready":
            state = "ready"
        else:
            state = "backlog"

        machine = run_machine
        if not machine and is_canonical_terminal(term_addr):
            machine = term_addr.split("/", 1)[0]

        drift: list[str] = []
        if run is not None and (identity_state == "unresolved" or (machine and not is_canonical_machine(machine))):
            drift.append("unresolved_identity")
        if bd_assignee and owner and bd_assignee != owner:
            drift.append("assignee_mismatch")
        if owner and owner_source in ("terminal", "run") and not bd_assignee and column == "In Progress":
            drift.append("unclaimed_in_bd")
        if effective_run_status in _RUNNING_RUN_STATUSES and run_terminal and term is not None and not term_live:
            drift.append("stale_terminal")
        if bd_assignee and column in ("Ready", "Needs You") and not has_live_work:
            drift.append("stale_assignee")

        lease = leases_by_bead.get(bead_id)
        rows.append(
            {
                "bead_id": bead_id,
                "project": _bead_project(bead, run),
                "bead_status": bead_status,
                "bd_assignee": bd_assignee,
                "is_ready": is_ready,
                "has_open_children": has_open_children,
                "run_id": run_id,
                "run_status": raw_run_status,
                "run_agent": run_agent,
                "machine": machine,
                "lead_addr": lead_addr,
                "identity_state": identity_state,
                "terminal": term_addr,
                "terminal_name": term_name,
                "terminal_agent": term_agent,
                "terminal_state": term_state,
                "terminal_status": term_status,
                "terminal_turn": term_turn,
                "terminal_live": term_live,
                "owner": owner,
                "owner_source": owner_source,
                "column": column,
                "state": state,
                "drift": drift,
                "lease_status": str(lease.get("status") or "") if lease is not None else "",
                "lease_expires_at": str(lease.get("expires_at") or "") if lease is not None else "",
                "lease_heartbeat": str(lease.get("heartbeat") or "") if lease is not None else "",
                "escalation_stage": str(lease.get("escalation_stage") or "") if lease is not None else "",
                "breaker_reason": str(lease.get("breaker_reason") or "") if lease is not None else "",
            }
        )

    return rows


def build_stalled_queued_attention_items(
    *,
    runs: Sequence[Mapping[str, Any]] = (),
    queued_messages: Sequence[Mapping[str, Any]] = (),
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
) -> list[dict[str, Any]]:
    """Build attention items for running runs stalled on provider errors with queued messages."""
    eff_hub = (identity_ctx.own_machine if identity_ctx is not None else hub_machine) or "local"
    index = TerminalIndex.from_snapshot(
        {"local_machine": eff_hub},
        hub_machine=eff_hub,
        identity_ctx=identity_ctx,
    )
    queued = [
        m
        for m in queued_messages
        if isinstance(m, Mapping)
        and str(m.get("status") or "") == "queued"
        and str(m.get("identity_state") or "canonical") != "unresolved"
        and str(m.get("to_addr") or "").strip()
    ]
    if not queued:
        return []

    items: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        if str(run.get("status") or "") != "running":
            continue
        stall_reason = str(run.get("stall_reason") or "").strip()
        if not stall_reason or bool(run.get("stall_dismissed")):
            continue
        run_id = str(run.get("id") or "").strip()
        run_term = str(run.get("terminal") or "").strip()
        run_mach = str(run.get("machine") or "").strip()
        if not run_id or not run_term:
            continue
        qual_run_term = f"{run_mach}/{run_term}" if ("/" not in run_term and run_mach) else run_term
        matched = []
        for msg in queued:
            to_addr = str(msg.get("to_addr") or "").strip()
            try:
                is_match = index.same_terminal(qual_run_term, to_addr)
            except Exception:
                is_match = qual_run_term == to_addr or run_term == to_addr
            if is_match:
                matched.append(msg)
        if not matched:
            continue
        matched.sort(key=lambda m: str(m.get("created_at") or ""))
        count = len(matched)
        word = "message" if count == 1 else "messages"
        items.append(
            {
                "id": f"stalled_agent_queue:{run_id}",
                "key": f"stalled_agent_queue:{run_id}",
                "kind": "stalled_agent_queue",
                "run_id": run_id,
                "agent": str(run.get("agent") or ""),
                "bead_id": str(run.get("bead_id") or ""),
                "project": str(run.get("project") or ""),
                "machine": run_mach,
                "terminal": run_term,
                "stall_reason": stall_reason,
                "stall_detail": str(run.get("stall_detail") or ""),
                "stall_since": run.get("stall_since"),
                "queued_count": count,
                "message_ids": [str(m.get("id") or "") for m in matched if m.get("id")],
                "summary": f"{count} {word} waiting",
            }
        )
    return items
