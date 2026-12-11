"""Exit-command run shutdown detection and Lead target liveness helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from herdr_team.core.time import _parse_iso
from herdr_team.hub.db import row_identity_state
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.store_runs import _TERMINAL_RUN_STATUSES
from herdr_team.identity import (
    HUMAN_SENTINEL,
    SERVICE_SENDERS,
    InvalidIdentityError,
    is_canonical_machine,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.terminals import TerminalIndex, match_run_by_terminal

_WIRE_KIND_HEADER_RE = re.compile(r"^\s*\[kind=[^\]]*\]\s*")
_EXIT_CMD_RE = re.compile(r"^/exit(?:\s|$)", re.IGNORECASE)
_DEAD_EXIT_ERROR_RE = re.compile(r"\b(?:not_found|not found|no terminal|exited|finished)\b", re.IGNORECASE)
_SHELL_AGENTS: frozenset[str] = frozenset({"sh", "bash", "zsh", "fish", "pwsh", "dash", "nu", "ksh", "csh", "tcsh"})
_ACTIVE_RUN_STATUSES: frozenset[str] = frozenset({"starting", "running"})
_TERMINAL_LEAD_RUN_STATUSES: frozenset[str] = _TERMINAL_RUN_STATUSES | {"launch_stalled"}


def is_live_worker_terminal(run: Mapping[str, Any], index: TerminalIndex) -> bool:
    """Return True when `run` resolves to a live non-shell worker terminal in `index`."""
    if not str(run.get("terminal") or "").strip():
        return False
    try:
        matched = index.find_for_run(dict(run), live_only=True)
    except InvalidIdentityError:
        return False
    if matched is None or matched.get("state") != "live":
        return False
    if str(matched.get("agent") or "").strip().lower() in _SHELL_AGENTS:
        return False
    labels = matched.get("labels") or {}
    matched_run_id = str(labels.get("team.run") or "").strip() if isinstance(labels, dict) else ""
    return not (matched_run_id and matched_run_id != run["id"])


def _try_parse_iso(raw_ts: Any) -> datetime | None:
    clean = str(raw_ts or "").strip()
    if not clean:
        return None
    try:
        return _parse_iso(clean)
    except ValueError:
        return None


def _is_exit_command_body(raw_body: Any) -> bool:
    stripped = _WIRE_KIND_HEADER_RE.sub("", str(raw_body or "")).lstrip()
    return bool(_EXIT_CMD_RE.match(stripped))


def _is_eligible_exit_status(status: Any, last_error: Any) -> bool:
    clean_status = str(status or "").strip().lower()
    if clean_status == "delivered":
        return True
    if clean_status != "failed":
        return False
    err = str(last_error or "").strip().lower()
    return bool(err and _DEAD_EXIT_ERROR_RE.search(err))


def _qualified_run_candidates(run: Mapping[str, Any], index: TerminalIndex) -> list[str]:
    run_term = str(run.get("terminal") or "").strip()
    if not run_term:
        return []
    run_mach = str(run.get("machine") or "").strip()
    if run_mach and run_mach != "local":
        try:
            if "/" not in run_term and index.identity_ctx is not None and not is_canonical_machine(run_mach):
                eff_mach = index.identity_ctx.normalize_machine(run_mach)
                qualified = qualify_run_terminal(eff_mach, run_term, identity_ctx=index.identity_ctx)
            else:
                qualified = qualify_run_terminal(run_mach, run_term, identity_ctx=index.identity_ctx)
        except InvalidIdentityError:
            if "/" in run_term:
                prefix, bare = run_term.split("/", 1)
                if prefix == "local" and bare:
                    qualified = f"{run_mach}/{bare}"
                else:
                    return []
            else:
                qualified = f"{run_mach}/{run_term}"
        return [qualified] if qualified else []

    candidates: list[str] = []
    try:
        qualified = qualify_run_terminal(run_mach, run_term, identity_ctx=index.identity_ctx)
    except InvalidIdentityError:
        qualified = ""
    if qualified:
        candidates.append(qualified)
    if run_term not in candidates:
        candidates.append(run_term)
    return candidates


def _matches_run_target(to_addr: str, run: Mapping[str, Any], index: TerminalIndex) -> bool:
    clean_to = str(to_addr or "").strip()
    if not clean_to or clean_to == HUMAN_SENTINEL:
        return False
    candidates = _qualified_run_candidates(run, index)
    if not candidates:
        return False
    if index.identity_ctx is not None:
        try:
            norm_to = index.identity_ctx.normalize_terminal(clean_to)
        except InvalidIdentityError:
            norm_to = ""
        for cand in candidates:
            if norm_to:
                try:
                    if norm_to == index.identity_ctx.normalize_terminal(cand):
                        return True
                    continue
                except InvalidIdentityError:
                    pass
            if clean_to == cand:
                return True
        return False
    return any(clean_to == cand or index.same_terminal(clean_to, cand) for cand in candidates)


def _is_authorized_exit_sender(from_addr: Any, run: Mapping[str, Any], index: TerminalIndex) -> bool:
    clean_from = str(from_addr or "").strip()
    if not clean_from or clean_from.lower() in SERVICE_SENDERS:
        return False
    if _matches_run_target(clean_from, run, index):
        return False
    if clean_from == HUMAN_SENTINEL:
        return True
    lead_addr = str(run.get("lead_addr") or "").strip()
    if not lead_addr or lead_addr == HUMAN_SENTINEL:
        return False
    if clean_from == lead_addr or index.same_terminal(clean_from, lead_addr):
        return True
    if index.identity_ctx is not None:
        try:
            return index.identity_ctx.normalize_terminal(clean_from) == index.identity_ctx.normalize_terminal(lead_addr)
        except InvalidIdentityError:
            return False
    return False


def _is_sender_run_id(store: HubStore, row_run_id: str, clean_from: str, index: TerminalIndex) -> bool:
    if not row_run_id or not clean_from or clean_from == HUMAN_SENTINEL or clean_from.lower() in SERVICE_SENDERS:
        return False
    sender_run = store.get_run(row_run_id)
    if sender_run is None or sender_run.get("identity_state") == "unresolved":
        return False
    return _matches_run_target(clean_from, sender_run, index)


def was_stopped_by_exit_message(store: HubStore, run: Mapping[str, Any], index: TerminalIndex) -> bool:
    """Return True when an authorized `/exit` note or request targeted `run` at or after `started_at`."""
    run_id = str(run.get("id") or "").strip()
    run_term = str(run.get("terminal") or "").strip()
    started_dt = _try_parse_iso(run.get("started_at"))
    if not run_term or started_dt is None:
        return False

    bare_term = run_term.split("/", 1)[1] if "/" in run_term else run_term
    with store.db.lock:
        rows = store.db.conn.execute(
            "SELECT id, run_id, from_addr, to_addr, kind, status, last_error, body, created_at, identity_state "
            "FROM messages "
            "WHERE kind IN ('note', 'request') "
            "AND ((? != '' AND run_id = ?) OR (? != '' AND substr(to_addr, instr(to_addr, '/') + 1) = ?)) "
            "ORDER BY created_at DESC, rowid DESC "
            "LIMIT 200",
            (run_id, run_id, bare_term, bare_term),
        ).fetchall()

    for row in rows:
        if row_identity_state(row) == "unresolved":
            continue
        if not _is_eligible_exit_status(row["status"], row["last_error"]):
            continue
        created_dt = _try_parse_iso(row["created_at"])
        if created_dt is None or created_dt < started_dt:
            continue
        if not _is_exit_command_body(row["body"]):
            continue
        clean_to = str(row["to_addr"] or "").strip()
        if not clean_to or clean_to == HUMAN_SENTINEL:
            continue
        clean_from = str(row["from_addr"] or "").strip()
        row_run_id = str(row["run_id"] or "").strip()
        if row_run_id and row_run_id != run_id and not _is_sender_run_id(store, row_run_id, clean_from, index):
            continue
        if not _is_authorized_exit_sender(clean_from, run, index):
            continue
        if clean_from == HUMAN_SENTINEL and run_id and row_run_id == run_id:
            return True
        if _matches_run_target(clean_to, run, index):
            return True
    return False


def _is_terminal_shell_or_dead(term: Mapping[str, Any]) -> bool:
    state = str(term.get("state") or "live").strip().lower()
    if state != "live":
        return True
    raw_status = term.get("status")
    if not isinstance(raw_status, Mapping) and str(raw_status or "").strip().lower() == "exited":
        return True
    agent_prog = str(term.get("agent") or "").strip().lower()
    if agent_prog in _SHELL_AGENTS:
        return True
    prog_obj = term.get("program")
    return bool(isinstance(prog_obj, Mapping) and prog_obj.get("shell") is True and not prog_obj.get("agent"))


def _is_lead_machine_reconcilable(
    addr: str,
    *,
    lead_run: Mapping[str, Any] | None,
    local_machine: str | None,
    index: TerminalIndex,
) -> bool:
    idx_reconcilable = getattr(index, "reconcilable_machines", None)
    if idx_reconcilable is not None:
        reconcilable = set(idx_reconcilable)
    else:
        reconcilable = set(index.visible_machines)
        raw_complete = index.snapshot.get("complete_machines")
        if isinstance(raw_complete, list):
            reconcilable &= {str(m).strip() for m in raw_complete if str(m).strip()}
    if not reconcilable:
        return False

    eff_local = str(local_machine or index.default_local or "").strip()
    if "/" in addr:
        lead_machine = addr.split("/", 1)[0].strip()
        if index.identity_ctx is not None and lead_machine and not is_canonical_machine(lead_machine):
            try:
                lead_machine = index.identity_ctx.normalize_machine(lead_machine)
            except InvalidIdentityError:
                pass
    elif lead_run is not None and str(lead_run.get("machine") or "").strip():
        lead_machine = str(lead_run["machine"]).strip()
    else:
        lead_machine = eff_local or "local"

    candidates = {lead_machine}
    if lead_machine == "local" or lead_machine in index.local_aliases or (eff_local and lead_machine == eff_local):
        candidates.add("local")
        if eff_local:
            candidates.add(eff_local)
        if index.default_local:
            candidates.add(index.default_local)
        if lead_machine == "local":
            candidates |= index.local_aliases

    return bool(candidates & reconcilable)


def _has_only_terminal_lead_runs(
    store: HubStore,
    addr: str,
    *,
    local_machine: str | None,
    index: TerminalIndex | None,
) -> tuple[bool, bool]:
    """Return `(has_active_run, has_terminal_run)` on `addr` in `store`."""
    bare_id = addr.split("/", 1)[1] if "/" in addr else addr
    match_idx = index or TerminalIndex.from_snapshot(
        {"local_machine": str(local_machine or "local").strip() or "local"},
        local_machine_hint=str(local_machine or "").strip(),
    )
    with store.db.lock:
        rows = store.db.conn.execute(
            "SELECT id, machine, terminal, status, identity_state "
            "FROM runs "
            "WHERE terminal = ? OR substr(terminal, instr(terminal, '/') + 1) = ?",
            (addr, bare_id),
        ).fetchall()

    has_active = False
    has_terminal = False
    for row in rows:
        istate = row_identity_state(row)
        if istate == "unresolved":
            continue
        probe = {
            "id": row["id"],
            "machine": row["machine"],
            "terminal": row["terminal"],
            "identity_state": istate,
        }
        if match_idx.match_run(addr, runs=[probe]) is None:
            continue
        status = str(row["status"] or "").strip()
        if status in _ACTIVE_RUN_STATUSES:
            has_active = True
            break
        if status in _TERMINAL_LEAD_RUN_STATUSES:
            has_terminal = True
    return has_active, has_terminal


def is_lead_target_live(
    store: HubStore | None,
    normalized_to_addr: str,
    *,
    lead_run: Mapping[str, Any] | None = None,
    local_machine: str | None = None,
    index: TerminalIndex | None = None,
) -> bool:
    """Return True when `normalized_to_addr` resolves to a live or unmanaged remote Lead."""
    addr = str(normalized_to_addr or "").strip()
    if not addr or addr == HUMAN_SENTINEL:
        return False

    if index is not None:
        matched_term = index.match(addr, live_only=False)
        if matched_term is not None:
            return not _is_terminal_shell_or_dead(matched_term)
        if "terminals" in index.snapshot and _is_lead_machine_reconcilable(
            addr,
            lead_run=lead_run,
            local_machine=local_machine,
            index=index,
        ):
            return False

    if lead_run is not None and str(lead_run.get("status") or "").strip() in _ACTIVE_RUN_STATUSES:
        return True
    if store is not None:
        has_active, has_terminal = _has_only_terminal_lead_runs(
            store,
            addr,
            local_machine=local_machine,
            index=index,
        )
        if has_active:
            return True
        if has_terminal:
            return False
    return True


def _canonicalize_lead_target_addr(
    normalized_to_addr: str,
    *,
    store: HubStore | None,
    index: TerminalIndex | None,
    hub_machine: str,
    local_machine: str,
) -> str:
    if is_canonical_terminal(normalized_to_addr):
        return normalized_to_addr
    strict = bool(getattr(store, "strict_identity", False))
    if index is not None and index.identity_ctx is not None:
        try:
            canon_addr = index.canonicalize_terminal(normalized_to_addr, allow_empty=True, allow_human=False)
        except InvalidIdentityError:
            canon_addr = ""
        if canon_addr:
            return canon_addr
        return "" if strict else normalized_to_addr
    if not strict:
        return normalized_to_addr
    eff_mach = (
        hub_machine
        if is_canonical_machine(hub_machine)
        else (local_machine if is_canonical_machine(local_machine) else "")
    )
    bare_part = (
        normalized_to_addr[len("local/") :]
        if normalized_to_addr.startswith("local/")
        else (normalized_to_addr if "/" not in normalized_to_addr else "")
    )
    if eff_mach and bare_part:
        try:
            return qualify_run_terminal(eff_mach, bare_part)
        except InvalidIdentityError:
            return ""
    return ""


def resolve_live_lead_target(
    store: HubStore | None,
    run: Mapping[str, Any],
    *,
    hub_machine: str,
    local_machine: str,
    index: TerminalIndex | None,
    active_runs: list[dict[str, Any]] | None,
) -> tuple[str, dict[str, Any] | None] | None:
    """Resolve `(normalized_to_addr, lead_run)` when `run` has a live Lead target, else None."""
    lead_addr = str(run.get("lead_addr") or "").strip()
    if not lead_addr or lead_addr == HUMAN_SENTINEL:
        return None
    idx = index or TerminalIndex.from_snapshot(
        {"local_machine": local_machine},
        local_machine_hint=local_machine,
        hub_machine=hub_machine,
    )
    if _matches_run_target(lead_addr, run, idx):
        return None

    runs_pool = (
        active_runs
        if active_runs is not None
        else (store.list_active_runs() if store is not None else (index.active_runs if index is not None else []))
    )
    lead_run = (
        index.match_run(lead_addr, runs=runs_pool)
        if index is not None
        else match_run_by_terminal(runs_pool, lead_addr, local_machine=local_machine, hub_machine=hub_machine)
    )
    normalized_to_addr = lead_addr
    if "/" not in lead_addr and lead_run is not None:
        r_term = str(lead_run.get("terminal") or "").strip()
        r_mach = str(lead_run.get("machine") or "").strip()
        if "/" in r_term:
            normalized_to_addr = r_term
        elif r_mach and r_mach != "local":
            normalized_to_addr = f"{r_mach}/{lead_addr}"
    normalized_to_addr = _canonicalize_lead_target_addr(
        normalized_to_addr,
        store=store,
        index=index,
        hub_machine=hub_machine,
        local_machine=local_machine,
    )
    if not normalized_to_addr:
        return None
    if not is_lead_target_live(store, normalized_to_addr, lead_run=lead_run, local_machine=local_machine, index=index):
        return None
    return normalized_to_addr, lead_run


__all__ = [
    "_SHELL_AGENTS",
    "_is_terminal_shell_or_dead",
    "is_lead_target_live",
    "is_live_worker_terminal",
    "resolve_live_lead_target",
    "was_stopped_by_exit_message",
]
