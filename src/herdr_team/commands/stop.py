"""Deliberate run/terminal stop command (`team stop <run|terminal> --reason`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.commands._common import CliContext, CliError, _print_output, open_hub_client
from herdr_team.herdr import HcRunner, HerdrError, hc_kill, hc_ls
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    discover_identity_context,
    is_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex

_STOPPABLE_STATUS_RANK = {
    "running": 0,
    "starting": 1,
    "launch_stalled": 2,
    "exited_unreported": 3,
    "aborted": 4,
    "stopped_by_lead": 5,
    "completed": 6,
}


def _route_for_kill(
    raw_addr: str,
    *,
    machine_hint: str = "",
    id_ctx: IdentityContext | None = None,
) -> str:
    clean = (raw_addr or "").strip()
    if not clean:
        return ""
    if id_ctx is not None:
        try:
            canon = clean if is_canonical_terminal(clean) else id_ctx.normalize_terminal(clean, allow_empty=True)
            if not canon and machine_hint and "/" not in clean:
                canon = id_ctx.normalize_terminal(f"{machine_hint}/{clean}", allow_empty=True)
            if canon:
                return id_ctx.route_for_terminal(canon)
        except IdentityError:
            pass
    return clean


def _find_matching_run(
    runs: list[dict[str, Any]],
    *,
    target: str,
    matched_term_addr: str,
    idx: TerminalIndex | None,
    id_ctx: IdentityContext | None = None,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    probes: list[str] = []
    for raw_p in (target, matched_term_addr):
        if not raw_p:
            continue
        probes.append(raw_p)
        if idx is None and id_ctx is not None and "/" not in raw_p and not raw_p.startswith("core:"):
            try:
                canon_p = id_ctx.normalize_terminal(raw_p, allow_empty=True)
                if canon_p and canon_p not in probes:
                    probes.append(canon_p)
            except IdentityError:
                pass
    for r in runs:
        r_term = str(r.get("terminal") or "").strip()
        if not r_term:
            continue
        matched = False
        for p in probes:
            if r_term == p:
                matched = True
                break
            if idx is not None and idx.same_terminal(r_term, p):
                matched = True
                break
        if matched:
            candidates.append(r)
    if not candidates:
        return None
    candidates.sort(
        key=lambda r: (
            _STOPPABLE_STATUS_RANK.get(str(r.get("status") or ""), 99),
            -len(str(r.get("started_at") or "")),
        )
    )
    # Within same status rank, pick latest started_at
    best_rank = _STOPPABLE_STATUS_RANK.get(str(candidates[0].get("status") or ""), 99)
    same_rank = [c for c in candidates if _STOPPABLE_STATUS_RANK.get(str(c.get("status") or ""), 99) == best_rank]
    same_rank.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
    return same_rank[0]


def stop_run_or_terminal(
    *,
    target: str,
    reason: str = "",
    hub_client: HubClient,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Stop a run deliberately as `stopped_by_lead` and kill its live terminal if present."""
    clean_target = (target or "").strip()
    if not clean_target:
        raise CliError("Target run ID or terminal is required", payload={"error": "missing_target"})
    clean_reason = (reason or "").strip()

    run: dict[str, Any] | None = None
    try:
        run = hub_client.get_run(clean_target)
    except HubError as exc:
        if exc.status_code != 404:
            raise

    id_ctx = identity_ctx
    if id_ctx is None:
        try:
            id_ctx = discover_identity_context(hc_runner=hc_runner)
        except Exception:
            id_ctx = None

    idx: TerminalIndex | None = None
    matched_term: dict[str, Any] | None = None
    try:
        snapshot = hc_ls(all_terminals=True, runner=hc_runner)
        if id_ctx is not None:
            snapshot = id_ctx.enrich_snapshot(snapshot)
        idx = TerminalIndex.from_snapshot(snapshot, identity_ctx=id_ctx)
        matched_term = idx.match(clean_target, live_only=True, allow_name=True)
        if matched_term is None:
            matched_term = idx.match(clean_target, live_only=False, allow_name=True)
    except Exception:
        idx = None
        matched_term = None

    matched_term_addr = str((matched_term or {}).get("address") or "").strip()
    if run is None:
        runs = hub_client.list_runs(limit=200)
        run = _find_matching_run(runs, target=clean_target, matched_term_addr=matched_term_addr, idx=idx, id_ctx=id_ctx)

    if run is not None:
        run_id = str(run["id"])
        try:
            stopped_run = hub_client.stop_run(run_id, reason=clean_reason)
        except HubError as exc:
            raise CliError(
                f"Failed to stop run {run_id}: {exc.detail}",
                payload={"error": "stop_failed", "run_id": run_id, "detail": exc.detail},
            ) from exc

        term_addr = str(stopped_run.get("terminal") or matched_term_addr or "").strip()
        killed_terminal = False
        kill_error = ""
        if term_addr:
            is_live = True
            if idx is not None:
                live_match = idx.match(term_addr, live_only=True, allow_name=False)
                is_live = live_match is not None and live_match.get("state") == "live"
            if is_live:
                route_target = _route_for_kill(
                    term_addr,
                    machine_hint=str(stopped_run.get("machine") or ""),
                    id_ctx=id_ctx,
                )
                if route_target:
                    try:
                        hc_kill(route_target, runner=hc_runner)
                        killed_terminal = True
                    except (HerdrError, IdentityError) as exc:
                        kill_error = str(exc)
        out: dict[str, Any] = {
            "stopped": True,
            "run_id": run_id,
            "run": stopped_run,
            "terminal": term_addr,
            "reason": str(stopped_run.get("stop_reason") or clean_reason),
            "killed_terminal": killed_terminal,
        }
        if kill_error:
            out["kill_note"] = kill_error
        return out

    if matched_term is not None and matched_term.get("state") == "live" and matched_term_addr:
        route_target = _route_for_kill(matched_term_addr, id_ctx=id_ctx)
        if route_target:
            hc_kill(route_target, runner=hc_runner)
            return {
                "stopped": True,
                "run_id": None,
                "run": None,
                "terminal": matched_term_addr,
                "reason": clean_reason,
                "killed_terminal": True,
            }

    raise CliError(
        f"No run or live terminal found for '{clean_target}'",
        payload={"error": "not_found", "target": clean_target},
    )


def _cmd_stop(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = stop_run_or_terminal(
            target=args.target,
            reason=args.reason or "",
            hub_client=eff_hub,
            hc_runner=ctx.hc_runner,
        )
        _print_output(
            res,
            as_json,
            lambda r: (
                f"Stopped {r['run_id'] or r['terminal']} as stopped_by_lead"
                + (f" ({r['reason']})" if r.get("reason") else "")
            ),
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_stop = subparsers.add_parser(
        "stop",
        help="Deliberately stop a run or terminal (records status=stopped_by_lead, skips crash triage)",
    )
    p_stop.add_argument("target", help="Run ID or terminal address/name to stop")
    p_stop.add_argument("--reason", default="", help="Reason for stopping the run deliberately")
    p_stop.add_argument("--json", action="store_true")
    p_stop.set_defaults(func=_cmd_stop)
