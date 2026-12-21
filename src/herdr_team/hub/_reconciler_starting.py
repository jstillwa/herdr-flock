"""Starting-run intent adoption and label enrichment helpers for the reconciler."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from herdr_team.hub._reconciler_watchdog_helpers import LEAD_ROLE_LABEL_VALUES, LEAD_ROLES
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    qualify_run_terminal,
)
from herdr_team.terminals import SHELL_AGENTS, TerminalIndex, is_live_terminal

logger = logging.getLogger("herdr_team.hub_server")


def find_matching_live_labeled_terminal(
    run: dict[str, Any],
    index: TerminalIndex,
) -> dict[str, Any] | None:
    """Return a live non-shell terminal carrying `team.run=<run_id>` on the run's machine."""
    run_id = str(run.get("id") or "").strip()
    if not run_id:
        return None
    r_mach = str(run.get("machine") or "").strip()
    r_term = str(run.get("terminal") or "").strip()
    qualified_term = qualify_run_terminal(r_mach, r_term, identity_ctx=index.identity_ctx) if r_term else ""
    eff_mach = (
        index.identity_ctx.normalize_machine(r_mach)
        if (index.identity_ctx is not None and r_mach)
        else ((index.default_local if r_mach in index.local_aliases else r_mach) if r_mach else "")
    )
    for term in index.live_terminals:
        if str(term.get("agent") or "").strip().lower() in SHELL_AGENTS:
            continue
        labels = term.get("labels")
        if not isinstance(labels, dict) or str(labels.get("team.run") or "").strip() != run_id:
            continue
        if eff_mach and index._term_machine_id(term) != eff_mach:
            continue
        term_addr = str(term.get("address") or "").strip()
        if not term_addr:
            continue
        if qualified_term and not index.same_terminal(term_addr, qualified_term):
            raise ValueError(f"terminal mismatch: run has '{qualified_term}', live labeled terminal is '{term_addr}'")
        return term
    return None


def adopt_starting_run_with_terminal(
    store: HubStore,
    run: dict[str, Any],
    term: dict[str, Any],
    index: TerminalIndex,
    *,
    now_iso: str,
    adopted_runs: list[dict[str, Any]],
    errors: list[str],
) -> dict[str, Any] | None:
    """Adopt a starting run to running using the observed live terminal's address."""
    run_id = str(run["id"])
    try:
        term_addr = index.canonical_addr(term, matched_run=run)
        adopted = store.adopt_starting_run(run_id, terminal=term_addr, updated_at=now_iso)
        if adopted is not None:
            adopted_runs.append(adopted)
        return adopted
    except Exception as exc:
        errors.append(f"starting:{run_id}: {exc}")
        return None


def try_adopt_starting_run(
    store: HubStore,
    run: dict[str, Any],
    index: TerminalIndex,
    *,
    now_iso: str,
    adopted_runs: list[dict[str, Any]],
    errors: list[str],
) -> tuple[bool, dict[str, Any] | None]:
    """Adopt `run` if `index` holds a matching live labeled terminal; return (handled, adopted_row)."""
    run_id = str(run["id"])
    try:
        matched_live = find_matching_live_labeled_terminal(run, index)
    except (InvalidIdentityError, ValueError) as exc:
        errors.append(f"starting:{run_id}: {exc}")
        return True, None
    if matched_live is None:
        return False, None
    adopted = adopt_starting_run_with_terminal(
        store,
        run,
        matched_live,
        index,
        now_iso=now_iso,
        adopted_runs=adopted_runs,
        errors=errors,
    )
    return True, adopted


def enrich_starting_run_labels(
    store: HubStore,
    snapshot: dict[str, Any],
    hc_runner: Callable[[list[str]], Any],
    *,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Attach `labels` for `starting` runs when `hc ls --all --json` omits terminal labels."""
    terminals = snapshot.get("terminals")
    if not isinstance(terminals, list) or not terminals:
        return snapshot
    starting_runs = [r for r in store.list_active_runs() if r.get("status") == "starting"]
    if not starting_runs:
        return snapshot
    if all(isinstance(t, dict) and isinstance(t.get("labels"), dict) for t in terminals):
        return snapshot

    idx = TerminalIndex.from_snapshot(snapshot, identity_ctx=identity_ctx)
    copied_terms = [dict(t) if isinstance(t, dict) else t for t in terminals]
    by_addr: dict[str, dict[str, Any]] = {}
    for term in copied_terms:
        if isinstance(term, dict) and term.get("address"):
            by_addr[str(term["address"]).strip()] = term

    changed = False
    for run in starting_runs:
        run_id = str(run.get("id") or "").strip()
        if not run_id:
            continue
        try:
            label_snap = hc_runner(["ls", "--all", "--label", f"team.run={run_id}", "--json"])
        except Exception as exc:
            logger.debug("Starting-run label query failed for %s: %s", run_id, exc)
            continue
        if not isinstance(label_snap, dict) or not isinstance(label_snap.get("terminals"), list):
            continue
        for cand in label_snap["terminals"]:
            if not isinstance(cand, dict) or not is_live_terminal(cand):
                continue
            raw_addr = str(cand.get("address") or "").strip()
            if not raw_addr:
                continue
            cand_labels = cand.get("labels")
            if isinstance(cand_labels, dict):
                if str(cand_labels.get("team.run") or "").strip() != run_id:
                    continue
                verified_labels = dict(cand_labels)
            else:
                try:
                    canon = identity_ctx.normalize_terminal(raw_addr) if identity_ctx is not None else raw_addr
                    route_addr = idx.local_send_addr(canon)
                    detail = hc_runner(["get", route_addr, "--json"])
                except Exception as exc:
                    logger.debug("Starting-run terminal detail lookup failed for %s: %s", raw_addr, exc)
                    continue
                d_labels = detail.get("labels") if isinstance(detail, dict) else None
                if not isinstance(d_labels, dict) or str(d_labels.get("team.run") or "").strip() != run_id:
                    continue
                verified_labels = dict(d_labels)
            match_key = raw_addr
            if identity_ctx is not None:
                try:
                    match_key = identity_ctx.normalize_terminal(raw_addr)
                except InvalidIdentityError:
                    pass
            target = by_addr.get(match_key) or by_addr.get(raw_addr)
            if target is not None and not isinstance(target.get("labels"), dict):
                target["labels"] = verified_labels
                changed = True

    if not changed:
        return snapshot
    return {**snapshot, "terminals": copied_terms}


_LEAD_LABEL_QUERIES: tuple[tuple[str, str], ...] = (
    ("team.lead", "1"),
    *((("team.role", val)) for val in LEAD_ROLE_LABEL_VALUES),
)


def _lead_label_matches(label_key: str, label_val: str, raw_val: Any) -> bool:
    clean = str(raw_val or "").strip()
    if label_key == "team.role":
        return clean.lower() in LEAD_ROLES
    return clean == label_val


def enrich_lead_run_labels(
    store: HubStore,
    snapshot: dict[str, Any],
    hc_runner: Callable[[list[str]], Any] | None,
    *,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Attach `team.lead` / `team.role` labels on live terminals when `hc ls` omits labels."""
    if hc_runner is None:
        return snapshot
    terminals = snapshot.get("terminals")
    if not isinstance(terminals, list) or not terminals:
        return snapshot
    if not store.list_active_runs():
        return snapshot
    if all(isinstance(t, dict) and isinstance(t.get("labels"), dict) for t in terminals):
        return snapshot

    idx = TerminalIndex.from_snapshot(snapshot, identity_ctx=identity_ctx)
    copied_terms = [dict(t) if isinstance(t, dict) else t for t in terminals]
    by_addr: dict[str, dict[str, Any]] = {}
    for term in copied_terms:
        if isinstance(term, dict) and term.get("address"):
            by_addr[str(term["address"]).strip()] = term

    changed = False
    for label_key, label_val in _LEAD_LABEL_QUERIES:
        try:
            label_snap = hc_runner(["ls", "--all", "--label", f"{label_key}={label_val}", "--json"])
        except Exception as exc:
            logger.debug("Lead-run label query (%s=%s) failed: %s", label_key, label_val, exc)
            continue
        if not isinstance(label_snap, dict) or not isinstance(label_snap.get("terminals"), list):
            continue
        for cand in label_snap["terminals"]:
            if not isinstance(cand, dict) or not is_live_terminal(cand):
                continue
            raw_addr = str(cand.get("address") or "").strip()
            if not raw_addr:
                continue
            cand_labels = cand.get("labels")
            if isinstance(cand_labels, dict):
                if not _lead_label_matches(label_key, label_val, cand_labels.get(label_key)):
                    continue
                verified_labels = dict(cand_labels)
            else:
                try:
                    canon = identity_ctx.normalize_terminal(raw_addr) if identity_ctx is not None else raw_addr
                    route_addr = idx.local_send_addr(canon)
                    detail = hc_runner(["get", route_addr, "--json"])
                except Exception as exc:
                    logger.debug("Lead-run terminal detail lookup failed for %s: %s", raw_addr, exc)
                    continue
                d_labels = detail.get("labels") if isinstance(detail, dict) else None
                if not isinstance(d_labels, dict) or not _lead_label_matches(
                    label_key, label_val, d_labels.get(label_key)
                ):
                    continue
                verified_labels = dict(d_labels)
            match_key = raw_addr
            if identity_ctx is not None:
                try:
                    match_key = identity_ctx.normalize_terminal(raw_addr)
                except InvalidIdentityError:
                    pass
            target = by_addr.get(match_key) or by_addr.get(raw_addr)
            if target is not None:
                existing_labels = target.get("labels")
                if not isinstance(existing_labels, dict):
                    target["labels"] = verified_labels
                    changed = True
                elif label_key not in existing_labels:
                    target["labels"] = {**existing_labels, **verified_labels}
                    changed = True

    if not changed:
        return snapshot
    return {**snapshot, "terminals": copied_terms}


def enrich_reconcile_labels(
    store: HubStore,
    snapshot: dict[str, Any],
    hc_runner: Callable[[list[str]], Any] | None,
    *,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Enrich both starting-run and lead-run labels when `hc ls` omits terminal labels."""
    if hc_runner is None:
        return snapshot
    enriched = enrich_starting_run_labels(store, snapshot, hc_runner, identity_ctx=identity_ctx)
    return enrich_lead_run_labels(store, enriched, hc_runner, identity_ctx=identity_ctx)
