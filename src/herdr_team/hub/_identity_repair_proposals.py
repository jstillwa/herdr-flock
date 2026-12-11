"""Automatic identity repair proposal builder using hc get run-ID proofs."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from herdr_team.core.errors import _BadRequest
from herdr_team.identity import (
    IdentityContext,
    is_canonical_terminal,
    parse_canonical_terminal,
)

_LOGGER = logging.getLogger("herdr_team.hub_server")


def _normalize_mapping_entry(raw: Any, idx: int) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise _BadRequest(f"mapping[{idx}] must be an object")
    entity_type = str(raw.get("entity_type") if raw.get("entity_type") is not None else raw.get("entity") or "").strip()
    row_id = str(raw.get("row_id") if raw.get("row_id") is not None else raw.get("row") or "").strip()
    field = str(raw.get("field") or "").strip()

    if "expected_old_value" in raw:
        exp_raw = raw["expected_old_value"]
    elif "old_value" in raw:
        exp_raw = raw["old_value"]
    else:
        raise _BadRequest(f"mapping[{idx}] requires 'expected_old_value'")
    if exp_raw is None or not isinstance(exp_raw, str):
        raise _BadRequest(f"mapping[{idx}].expected_old_value must be a string")

    if "replacement" in raw:
        rep_raw = raw["replacement"]
    elif "replacement_value" in raw:
        rep_raw = raw["replacement_value"]
    else:
        raise _BadRequest(f"mapping[{idx}] requires 'replacement'")
    if rep_raw is None or not isinstance(rep_raw, str):
        raise _BadRequest(f"mapping[{idx}].replacement must be a string")

    evidence = str(raw.get("evidence") or "").strip()
    return {
        "entity_type": entity_type,
        "row_id": row_id,
        "field": field,
        "expected_old_value": exp_raw,
        "replacement": rep_raw.strip(),
        "evidence": evidence,
    }


def _bare_terminal_suffix(raw: str) -> str:
    clean = (raw or "").strip()
    if "/" in clean:
        return clean.split("/", 1)[1].strip()
    return clean


def build_auto_repair_proposals(
    conn: sqlite3.Connection,
    *,
    identity_ctx: IdentityContext,
    hc_runner: Callable[[list[str]], Any],
) -> list[dict[str, Any]]:
    """Build automatic repair mappings only when independent hc get run-ID proof exists.

    A repaired run can qualify its own machine, terminal, and a question tied to that
    exact run_id + terminal suffix. It never infers leads, message endpoints, or
    durable automation/webhook targets.
    """
    raw_ls = hc_runner(["ls", "--all", "--json"])
    if not isinstance(raw_ls, dict) or not isinstance(raw_ls.get("terminals"), list):
        return []
    enriched = identity_ctx.enrich_snapshot(raw_ls)

    # Probe every visible terminal with `hc get` to map run_id -> list[(canon_mach, canon_term)].
    evidence_by_run: dict[str, list[tuple[str, str]]] = {}
    for term in enriched["terminals"]:
        if not isinstance(term, dict):
            continue
        canon_addr = str(term.get("address") or "").strip()
        if not is_canonical_terminal(canon_addr):
            continue
        canon_mach, term_id = parse_canonical_terminal(canon_addr)
        try:
            route = identity_ctx.route_for_terminal(canon_addr)
            detail = hc_runner(["get", route, "--json"])
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            _LOGGER.debug("auto_prove skipped %s: %s", canon_addr, exc)
            continue
        if not isinstance(detail, dict):
            continue
        labels = detail.get("labels")
        if not isinstance(labels, dict):
            continue
        run_id = str(labels.get("team.run") or "").strip()
        if run_id:
            evidence_by_run.setdefault(run_id, []).append((canon_mach, f"{canon_mach}/{term_id}"))

    # Only unambiguous single-observation run proofs are admissible.
    unique_proofs: dict[str, tuple[str, str]] = {
        rid: hits[0] for rid, hits in evidence_by_run.items() if len(hits) == 1
    }

    proposals: list[dict[str, Any]] = []
    unresolved_runs = conn.execute(
        """
        SELECT r.id, r.machine, r.terminal
        FROM runs r
        WHERE r.identity_state = 'unresolved'
        """
    ).fetchall()
    repaired_run_terminals: dict[str, str] = {}

    for r_row in unresolved_runs:
        rid = str(r_row["id"])
        proof = unique_proofs.get(rid)
        if proof is None:
            continue
        proof_mach, proof_term = proof
        _, proof_bare = parse_canonical_terminal(proof_term)

        audits = conn.execute(
            """
            SELECT field, old_value, status
            FROM identity_repairs
            WHERE entity_type = 'runs' AND row_id = ? AND status = 'unresolved'
            """,
            (rid,),
        ).fetchall()
        audit_map = {str(a["field"]): str(a["old_value"]) for a in audits}

        # Require terminal suffix match if a legacy terminal was recorded.
        if "terminal" in audit_map:
            old_term = audit_map["terminal"]
            if _bare_terminal_suffix(old_term) != proof_bare:
                continue
        elif r_row["terminal"]:
            if not is_canonical_terminal(str(r_row["terminal"])) or str(r_row["terminal"]) != proof_term:
                continue

        ev_text = f"hc get {proof_term} confirmed label team.run={rid}"
        if "machine" in audit_map:
            proposals.append(
                {
                    "entity_type": "runs",
                    "row_id": rid,
                    "field": "machine",
                    "expected_old_value": audit_map["machine"],
                    "replacement": proof_mach,
                    "evidence": ev_text,
                }
            )
        if "terminal" in audit_map:
            proposals.append(
                {
                    "entity_type": "runs",
                    "row_id": rid,
                    "field": "terminal",
                    "expected_old_value": audit_map["terminal"],
                    "replacement": proof_term,
                    "evidence": ev_text,
                }
            )
        repaired_run_terminals[rid] = proof_term

    # Also include already-canonical runs in case a question is linked to them.
    canonical_runs = conn.execute(
        "SELECT id, terminal FROM runs WHERE identity_state = 'canonical' AND terminal != ''"
    ).fetchall()
    for r_row in canonical_runs:
        rid = str(r_row["id"])
        if rid in unique_proofs and unique_proofs[rid][1] == str(r_row["terminal"]):
            repaired_run_terminals.setdefault(rid, str(r_row["terminal"]))

    if repaired_run_terminals:
        q_audits = conn.execute(
            """
            SELECT ir.row_id, ir.old_value, q.run_id
            FROM identity_repairs ir
            JOIN questions q ON q.id = ir.row_id
            WHERE ir.entity_type = 'questions'
              AND ir.field = 'terminal'
              AND ir.status = 'unresolved'
              AND q.run_id != ''
            """
        ).fetchall()
        for qa in q_audits:
            q_run_id = str(qa["run_id"])
            target_term = repaired_run_terminals.get(q_run_id)
            if not target_term:
                continue
            _, target_bare = parse_canonical_terminal(target_term)
            old_q_term = str(qa["old_value"])
            if _bare_terminal_suffix(old_q_term) == target_bare:
                proposals.append(
                    {
                        "entity_type": "questions",
                        "row_id": str(qa["row_id"]),
                        "field": "terminal",
                        "expected_old_value": old_q_term,
                        "replacement": target_term,
                        "evidence": f"matched run {q_run_id} proven endpoint {target_term}",
                    }
                )

    return proposals
