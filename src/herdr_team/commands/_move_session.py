"""Idle wait, session extract/materialize, continuity, and recovery helpers for `team move`."""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Sequence
from typing import Any

from herdr_team.commands._common import CliError
from herdr_team.commands._move_preflight import PreparedMove, ResolvedTarget
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_label, hc_ls, is_windows_path
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, IdentityError, InvalidIdentityError
from herdr_team.session_conv import safe_id
from herdr_team.session_readers import run_session_read
from herdr_team.session_writers import run_session_write
from herdr_team.terminals import (
    TerminalIndex,
    extract_status,
    is_live_terminal,
    normalize_repo_path,
)

_CODEX_ROLLOUT_RE = re.compile(r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)$")
_READY_STATES = frozenset({"idle", "done", "", "exited", "error"})


def _extract_codex_session_id(raw_sid: str) -> str:
    clean = (raw_sid or "").strip()
    m = _CODEX_ROLLOUT_RE.match(clean)
    return m.group(1) if m else clean


def wait_for_terminals_idle(
    targets: Sequence[ResolvedTarget],
    *,
    timeout_sec: float,
    poll_interval_sec: float = 1.0,
    hc_runner: HcRunner | None = None,
) -> dict[str, dict[str, Any]]:
    """Poll `hc get` until all targets leave working/busy states, or raise busy_timeout."""
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    latest: dict[str, dict[str, Any]] = {t.canon_terminal: t.detail for t in targets}
    step_sec = max(0.005, float(poll_interval_sec))

    while True:
        busy: list[dict[str, str]] = []
        for t in targets:
            try:
                detail = hc_get(t.route_terminal, runner=hc_runner)
            except HerdrError as exc:
                busy.append({"terminal": t.canon_terminal, "status": "probe_error", "msg": str(exc)})
                continue
            if not isinstance(detail, dict):
                busy.append({"terminal": t.canon_terminal, "status": "probe_error", "msg": "invalid hc get response"})
                continue
            latest[t.canon_terminal] = detail
            if not is_live_terminal(detail):
                continue
            status, _, msg = extract_status(detail)
            if status not in _READY_STATES:
                busy.append({"terminal": t.canon_terminal, "status": status, "msg": msg})
        if not busy:
            return latest
        now = time.monotonic()
        if now >= deadline:
            names = ", ".join(f"{b['terminal']} ({b['status']})" for b in busy)
            raise CliError(
                f"Timed out after {timeout_sec:g}s waiting for idle turn on {names}; pass --force to interrupt",
                payload={
                    "error": "busy_timeout",
                    "status": "busy_timeout",
                    "wait_timeout_sec": float(timeout_sec),
                    "busy_terminals": busy,
                },
                exit_code=1,
            )
        time.sleep(min(step_sec, max(0.0, deadline - now)))


def extract_member_session(
    target: ResolvedTarget,
    detail: dict[str, Any],
    *,
    force: bool,
    hc_runner: HcRunner | None,
    claimed_paths: Sequence[str] | None = None,
    cwd_shared: bool = False,
) -> dict[str, Any]:
    """Extract normalized canonical turns from source terminal via session_readers."""
    fg = detail.get("foreground") if isinstance(detail.get("foreground"), dict) else {}
    fg_argv = [str(a) for a in (fg.get("argv") or [])] if isinstance(fg.get("argv"), list) else target.fg_argv
    cwds = list(
        dict.fromkeys(
            c
            for c in (
                str(fg.get("cwd") or "").strip(),
                str(detail.get("cwd") or "").strip(),
                *target.cwds,
            )
            if c
        )
    )
    pid = (
        int(detail["pid"])
        if isinstance(detail.get("pid"), int) and not isinstance(detail.get("pid"), bool)
        else target.pid
    )
    fg_pid = int(fg["pid"]) if isinstance(fg.get("pid"), int) and not isinstance(fg.get("pid"), bool) else target.fg_pid
    payload: dict[str, Any] = {
        "harness": target.src_harness,
        "bare_id": target.bare_id,
        "pid": pid,
        "fg_pid": fg_pid,
        "fg_argv": fg_argv,
        "cwd": cwds[0] if cwds else "",
        "cwds": cwds,
        "final": True,
        "claimed_paths": list(claimed_paths or ()),
        "cwd_shared": bool(cwd_shared),
        "allow_unverified": bool(force),
    }
    res = run_session_read(payload, on=target.src_hc_on, runner=hc_runner)
    if not res.get("ok"):
        err = str(res.get("error") or "session_extract_failed")
        if err == "session_not_found" and force:
            return {
                "ok": True,
                "harness": target.src_harness,
                "session_id": "",
                "session_path": "",
                "session_verified": False,
                "session_cwd": cwds[0] if cwds else target.source_cwd,
                "turns": [],
                "cursor": "",
                "rewound": False,
                "error": "session_not_found_forced",
            }
        raise CliError(
            f"Failed to extract session from '{target.canon_terminal}' ({target.src_harness}): {err}",
            payload={
                "error": "session_extract_failed",
                "detail": err,
                "terminal": target.canon_terminal,
                "harness": target.src_harness,
            },
            exit_code=1,
        )
    return res


def can_use_same_host_fast_path(prep: PreparedMove, read_res: dict[str, Any]) -> tuple[bool, str]:
    """Return (True, native_resume_ref) when same-host/harness/cwd verified fast-path applies."""
    target = prep.target
    if prep.dest_machine != target.src_machine:
        return False, ""
    if prep.target_harness != target.src_harness:
        return False, ""
    src_cwd = str(target.source_cwd or read_res.get("session_cwd") or "").strip()
    if not src_cwd or normalize_repo_path(prep.dest_repo) != normalize_repo_path(src_cwd):
        return False, ""
    verified = bool(read_res["session_verified"] if "session_verified" in read_res else read_res.get("verified"))
    if not verified:
        return False, ""

    sid = str(read_res.get("session_id") or "").strip()
    spath = str(read_res.get("session_path") or "").strip()
    if prep.target_harness == "pi":
        ref = spath or sid
        return (bool(ref), ref)
    if prep.target_harness == "claude":
        return (bool(sid and safe_id(sid)), sid if safe_id(sid) else "")
    if prep.target_harness == "codex":
        cid = _extract_codex_session_id(sid)
        return (bool(cid and safe_id(cid)), cid if safe_id(cid) else "")
    if prep.target_harness == "agy":
        return (bool(sid and safe_id(sid)), sid if safe_id(sid) else "")
    return False, ""


def build_cutover_result(
    eff_prep: PreparedMove,
    read_res: dict[str, Any],
    materialized: dict[str, Any],
    stop_res: dict[str, Any],
    retarget_res: dict[str, Any],
    spawn_res: dict[str, Any],
    *,
    old_run_id: str,
) -> dict[str, Any]:
    """Assemble structured cutover result dictionary for move/resume."""
    new_terminal = str(spawn_res.get("terminal") or "").strip()
    new_run = spawn_res.get("run") if isinstance(spawn_res.get("run"), dict) else {}
    new_run_id = str(new_run.get("id") or "").strip()
    verified = bool(read_res["session_verified"] if "session_verified" in read_res else read_res.get("verified"))
    return {
        "ok": True,
        "dry_run": False,
        "fast_path": materialized.get("mode") == "fast_path",
        "source": {
            "terminal": eff_prep.target.canon_terminal,
            "machine": eff_prep.target.src_machine,
            "run_id": old_run_id,
            "agent": eff_prep.target.agent_slug,
            "harness": eff_prep.target.src_harness,
            "cwd": eff_prep.target.source_cwd,
            "session_id": str(read_res.get("session_id") or ""),
            "session_verified": verified,
        },
        "destination": {
            "terminal": new_terminal,
            "machine": eff_prep.dest_machine,
            "run_id": new_run_id,
            "agent": eff_prep.profile.slug,
            "harness": eff_prep.target_harness,
            "model": eff_prep.target_model,
            "thinking": eff_prep.target_thinking,
            "repo": eff_prep.dest_repo,
            "mode": str(materialized.get("mode") or ""),
            "session": str(materialized.get("resume_session") or ""),
            "context_path": str(materialized.get("context_path") or ""),
        },
        "terminal": new_terminal,
        "run": new_run,
        "bead_id": eff_prep.bead_id or "",
        "project": eff_prep.project or "",
        "turns_extracted": len(read_res.get("turns") or ()),
        "turns_written": int(materialized.get("turns_written") or 0),
        "stopped": {
            "run_id": stop_res.get("run_id"),
            "terminal": stop_res.get("terminal"),
            "reason": stop_res.get("reason"),
            "killed_terminal": bool(stop_res.get("killed_terminal")),
        },
        "retargeted": retarget_res,
    }


def build_dry_run_member(
    prep: PreparedMove,
    read_res: dict[str, Any],
    *,
    children_to_reparent: list[str] | None = None,
) -> dict[str, Any]:
    """Build dry-run result dictionary for one move/resume member."""
    fast_ok, _ = can_use_same_host_fast_path(prep, read_res)
    verified = bool(read_res["session_verified"] if "session_verified" in read_res else read_res.get("verified"))
    planned_mode = "fast_path" if fast_ok else ("context_file" if prep.target_harness == "agy" else "native")
    out: dict[str, Any] = {
        "ok": True,
        "dry_run": True,
        "fast_path": fast_ok,
        "source": {
            "terminal": prep.target.canon_terminal,
            "machine": prep.target.src_machine,
            "run_id": str((prep.target.run or {}).get("id") or ""),
            "agent": prep.target.agent_slug,
            "harness": prep.target.src_harness,
            "cwd": prep.target.source_cwd,
            "session_id": str(read_res.get("session_id") or ""),
            "session_verified": verified,
        },
        "destination": {
            "machine": prep.dest_machine,
            "agent": prep.profile.slug,
            "harness": prep.target_harness,
            "model": prep.target_model,
            "thinking": prep.target_thinking,
            "repo": prep.dest_repo,
            "repo_exists": prep.repo_exists,
            "would_create_repo": not prep.repo_exists,
            "planned_mode": planned_mode,
        },
        "bead_id": prep.bead_id or "",
        "project": prep.project or "",
        "turns_extracted": len(read_res.get("turns") or ()),
    }
    if children_to_reparent is not None:
        out["children_to_reparent"] = list(children_to_reparent)
    return out


def materialize_member_session(
    prep: PreparedMove,
    read_res: dict[str, Any],
    *,
    force: bool,
    hc_runner: HcRunner | None,
) -> dict[str, Any]:
    """Materialize session on destination host or select same-host verified fast-path."""
    fast_ok, fast_ref = can_use_same_host_fast_path(prep, read_res)
    if fast_ok:
        return {
            "ok": True,
            "mode": "fast_path",
            "harness": prep.target_harness,
            "session": fast_ref,
            "session_id": str(read_res.get("session_id") or fast_ref),
            "path": str(read_res.get("session_path") or ""),
            "context_path": "",
            "turns_written": 0,
            "turns_verified": 0,
            "resume_session": fast_ref,
            "resume_prompt": "",
        }

    turns = read_res.get("turns") or []
    write_payload = {
        "harness": prep.target_harness,
        "dest_cwd": prep.dest_repo,
        "turns": turns,
        "fallback_on_error": True,
    }
    res = run_session_write(write_payload, on=prep.dest_hc_on, runner=hc_runner)
    if not res.get("ok"):
        err = str(res.get("error") or "session_materialize_failed")
        raise CliError(
            f"Failed to materialize session for '{prep.target.canon_terminal}' on {prep.dest_machine_display}: {err}",
            payload={
                "error": "session_materialize_failed",
                "detail": err,
                "terminal": prep.target.canon_terminal,
                "destination_machine": prep.dest_machine,
                "harness": prep.target_harness,
            },
            exit_code=1,
        )

    mode = str(res.get("mode") or "")
    session_ref = str(res.get("session") or "").strip()
    context_path = str(res.get("context_path") or "").strip()
    src_host_label = prep.target.src_hc_on or "local"

    resume_session = ""
    resume_prompt = ""
    if mode == "native" and session_ref:
        resume_session = session_ref
        if force:
            resume_prompt = (
                f"Session migrated from {src_host_label} ({prep.target.src_harness}); continue work cleanly."
            )
    elif mode == "context_file" and context_path:
        resume_prompt = (
            f"Session migrated from {src_host_label} ({prep.target.src_harness}). "
            f"Read prior conversation context at {context_path} and continue work cleanly."
        )
    else:
        resume_prompt = f"Session migrated from {src_host_label} ({prep.target.src_harness}); continue work cleanly."

    return {
        **res,
        "resume_session": resume_session,
        "resume_prompt": resume_prompt,
    }


def reparent_live_children_to_lead(
    *,
    old_lead_targets: Sequence[str],
    new_lead_terminal: str,
    snap: dict[str, Any],
    active_runs: list[dict[str, Any]],
    hub_client: HubClient,
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext,
) -> dict[str, Any]:
    """Update `team.parent` labels and active run `lead_addr` for live children of a moved Lead."""
    idx = TerminalIndex.from_snapshot(snap, active_runs=active_runs, identity_ctx=identity_ctx)
    old_set = {a for a in old_lead_targets if a}
    reparented_terminals: list[str] = []
    reparented_runs: list[str] = []
    errors: list[str] = []

    def _matches_old(addr: str) -> bool:
        clean = (addr or "").strip()
        if not clean or clean == "human":
            return False
        if clean in old_set:
            return True
        return any(idx.same_terminal(clean, cand) for cand in old_set)

    child_routes: dict[str, str] = {}
    for r in active_runs:
        if r.get("status") not in ("starting", "running"):
            continue
        if not _matches_old(str(r.get("lead_addr") or "")):
            continue
        term = idx.find_for_run(r, live_only=True)
        if term is not None:
            canon = idx.canonical_addr(term, matched_run=r)
            if canon and canon != new_lead_terminal:
                child_routes[canon] = idx.route_for_terminal(canon)

    for old_cand in sorted(old_set):
        try:
            ls_lbl = identity_ctx.enrich_snapshot(
                hc_ls(all_terminals=True, label=f"team.parent={old_cand}", runner=hc_runner)
            )
            for term in ls_lbl.get("terminals") or ():
                if isinstance(term, dict) and is_live_terminal(term):
                    canon = str(term.get("address") or "").strip()
                    if canon and canon != new_lead_terminal:
                        child_routes[canon] = idx.route_for_terminal(canon)
        except (HerdrError, IdentityError):
            continue

    for canon, route in sorted(child_routes.items()):
        try:
            hc_label(route, {"team.parent": new_lead_terminal}, runner=hc_runner)
            reparented_terminals.append(canon)
        except (HerdrError, InvalidIdentityError) as exc:
            errors.append(f"{canon}: {exc}")

    for r in active_runs:
        if r.get("status") not in ("starting", "running"):
            continue
        if r.get("identity_state") == "unresolved":
            continue
        if not _matches_old(str(r.get("lead_addr") or "")):
            continue
        if str(r.get("lead_addr") or "").strip() == new_lead_terminal:
            continue
        try:
            hub_client.update_run(str(r["id"]), lead_addr=new_lead_terminal)
            reparented_runs.append(str(r["id"]))
        except HubError as exc:
            errors.append(f"run {r['id']}: {exc}")

    return {
        "new_lead": new_lead_terminal,
        "reparented_terminals": reparented_terminals,
        "reparented_runs": reparented_runs,
        "errors": errors,
    }


def retarget_member_delivery(
    *,
    old_aliases: Sequence[str],
    new_terminal: str,
    dest_machine: str,
    to_run_id: str = "",
    project: str | None,
    hub_client: HubClient,
) -> dict[str, Any]:
    """Retarget queued messages and pending questions via POST /messages/retarget."""
    from_list = list(dict.fromkeys(a for a in old_aliases if a))
    if not from_list:
        return {"messages": 0, "questions": 0}
    try:
        return hub_client.retarget_delivery(
            from_list,
            new_terminal,
            to_machine=dest_machine,
            to_run_id=to_run_id,
            project=project or None,
        )
    except HubError as exc:
        if exc.status_code == 404:
            return {"messages": 0, "questions": 0, "unsupported": True}
        raise


def _quote_recovery_cmd(cmd_parts: Sequence[str], *, is_windows: bool) -> str:
    if is_windows:
        quoted: list[str] = []
        for part in cmd_parts:
            if not part or any(ch.isspace() or ch in "'\"`$&|;<>{}()[]" for ch in part):
                quoted.append("'" + part.replace("'", "''") + "'")
            else:
                quoted.append(part)
        return " ".join(quoted)
    return shlex.join(cmd_parts)


def build_move_recovery_error(
    exc: Exception,
    prep: PreparedMove,
    materialized: dict[str, Any],
    *,
    old_run_id: str,
    source_stopped: bool = True,
) -> CliError:
    """Build an actionable recovery error when destination spawn fails after stopping source."""
    mode = str(materialized.get("mode") or "")
    session_ref = str(materialized.get("resume_session") or materialized.get("session") or "").strip()
    session_id = str(materialized.get("session_id") or "").strip()
    path = str(materialized.get("path") or "").strip()
    context_path = str(materialized.get("context_path") or "").strip()

    cmd_parts = ["team", "spawn", prep.profile.slug]
    if prep.bead_id:
        cmd_parts.append(prep.bead_id)
    cmd_parts.extend(["--on", prep.dest_machine_display, "--repo", prep.dest_repo, "--no-worktree"])
    if prep.is_lead:
        cmd_parts.extend(["--as-lead", "--persistent"])
    elif prep.is_persistent:
        cmd_parts.append("--persistent")
    if prep.project:
        cmd_parts.extend(["--project", prep.project])
    if prep.lead_addr_for_spawn and not prep.is_lead:
        cmd_parts.extend(["--lead", prep.lead_addr_for_spawn])
    cmd_parts.extend(["--override-harness", prep.target_harness, "--override-model", prep.target_model])
    if context_path:
        cmd_parts.extend(["--task", f"Continue from migrated session context file: {context_path}"])
    recovery_cmd = _quote_recovery_cmd(cmd_parts, is_windows=is_windows_path(prep.dest_repo))

    if context_path:
        artifact_desc = f"context_path={context_path}"
    elif session_ref:
        artifact_desc = f"session={session_ref}"
    elif path:
        artifact_desc = f"path={path}"
    else:
        artifact_desc = "no session file materialized"

    source_state_desc = "was stopped" if source_stopped else "had already exited"
    msg = (
        f"Source terminal '{prep.target.canon_terminal}' (run {old_run_id or 'unmanaged'}) {source_state_desc}, "
        f"but spawning on '{prep.dest_machine_display}' failed: {exc}. "
        f"Materialized session ({mode}): {artifact_desc}. Recovery: {recovery_cmd}"
    )
    payload: dict[str, Any] = {
        "error": "move_spawn_failed",
        "detail": str(exc),
        "source_stopped": source_stopped,
        "old_run_id": old_run_id,
        "old_terminal": prep.target.canon_terminal,
        "bead_id": prep.bead_id or "",
        "destination_machine": prep.dest_machine,
        "destination_repo": prep.dest_repo,
        "target_harness": prep.target_harness,
        "materialized": {
            "mode": mode,
            "session": session_ref,
            "session_id": session_id,
            "path": path,
            "context_path": context_path,
        },
        "recovery_command": recovery_cmd,
    }
    if isinstance(exc, CliError):
        payload["spawn_error"] = exc.payload
    return CliError(msg, payload=payload, exit_code=1)
