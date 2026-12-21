"""Bounce notifications and post-merge bead finalization for the merge queue."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any

from herdr_team.dispatch import invoke_hc_sender_result
from herdr_team.handoffs import enforce_verification_gate, is_passing_verification
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityContext,
    IdentityError,
    is_canonical_terminal,
)
from herdr_team.terminals import TerminalIndex, extract_status

logger = logging.getLogger(__name__)

_STAGE_LABELS = (
    "stage:review",
    "stage:failed",
    "stage:needs-human",
    "review",
    "failed",
    "needs-human",
)


def escape_fence(raw: str) -> str:
    return raw.replace("```", "` ` `")


def format_bounce_message(
    item: Mapping[str, Any],
    *,
    phase: str,
    error_code: str,
    error: str,
    conflict_files: list[str],
    output_excerpt: str,
) -> str:
    bead_id = str(item.get("bead_id") or "").strip()
    branch = str(item.get("branch") or "").strip()
    base_branch = str(item.get("base_branch") or "main").strip()
    target_label = f"bead {bead_id} ({branch})" if bead_id else f"branch {branch}"
    lines = [
        f"Merge queue bounced {target_label} -> {base_branch} during '{phase}' ({error_code}): {error}",
    ]
    if conflict_files:
        lines.append("Conflicted files: " + ", ".join(conflict_files[:20]))
    if output_excerpt:
        lines.append(f"Failure output:\n```text\n{escape_fence(output_excerpt)}\n```")
    if bead_id:
        lines.append(
            f"Fix the issue in your worktree/branch and re-submit (`team merge {bead_id} --queue` or `team complete {bead_id}`)."
        )
    else:
        lines.append("Fix the issue in your worktree/branch and re-submit to the merge queue.")
    return "\n".join(lines)


def _resolve_bounce_target(
    store: Any,
    item: Mapping[str, Any],
    *,
    identity_ctx: IdentityContext | None,
) -> tuple[str, str]:
    run_id = str(item.get("run_id") or "").strip()
    run = store.get_run(run_id) if (run_id and callable(getattr(store, "get_run", None))) else None
    raw_term = str(item.get("terminal") or (run or {}).get("terminal") or "").strip()
    raw_lead = str(item.get("lead_addr") or (run or {}).get("lead_addr") or "").strip()
    agent = str(item.get("agent") or (run or {}).get("agent") or "").strip()
    strict = bool(getattr(store, "strict_identity", False))

    def _ok_addr(addr: str) -> str:
        clean = addr.strip()
        if not clean or clean == HUMAN_SENTINEL:
            return ""
        if strict and not is_canonical_terminal(clean):
            if identity_ctx is not None:
                try:
                    return identity_ctx.normalize_terminal(clean, allow_empty=True)
                except IdentityError:
                    return ""
            return ""
        return clean

    term_addr = _ok_addr(raw_term)
    lead_addr = _ok_addr(raw_lead)
    run_status = str((run or {}).get("status") or "").strip()
    is_persistent = run is not None and run.get("is_temp") is False
    if term_addr and (run is None or run_status in ("starting", "running") or is_persistent):
        return term_addr, agent
    if lead_addr:
        return lead_addr, ""
    if term_addr:
        return term_addr, agent
    return "", agent


def _deliver_bounce_message(
    store: Any,
    item: Mapping[str, Any],
    *,
    bounce_body: str,
    hc_runner: Callable[[list[str]], Any] | None,
    hc_sender: Callable[[str, str], Any] | None,
    hub_machine: str,
    identity_ctx: IdentityContext | None,
) -> tuple[str, str]:
    target_addr, to_agent = _resolve_bounce_target(store, item, identity_ctx=identity_ctx)
    if not target_addr:
        return "", ""

    delivered_now = False
    if hc_sender is not None and hc_runner is not None:
        try:
            snapshot = hc_runner(["ls", "--all", "--json"])
            if isinstance(snapshot, dict):
                if identity_ctx is not None and "identity_version" not in snapshot:
                    snapshot = identity_ctx.enrich_snapshot(snapshot)
                idx = TerminalIndex.from_snapshot(
                    snapshot,
                    hub_machine=hub_machine,
                    identity_ctx=identity_ctx,
                )
                term = idx.match(target_addr, live_only=True)
                if term is not None:
                    term_st, _, _ = extract_status(term)
                    if term_st in ("", "idle", "done", "ready"):
                        send_addr = idx.local_send_addr(term, hub_machine=hub_machine)
                        if send_addr:
                            ok, _, _ = invoke_hc_sender_result(hc_sender, send_addr, bounce_body)
                            if ok:
                                delivered_now = True
        except Exception as exc:
            logger.debug("Immediate bounce delivery skipped for %s: %s", target_addr, exc)

    msg = store.post_message(
        from_addr="watchdog",
        to_addr=target_addr,
        body=bounce_body,
        bead_id=str(item.get("bead_id") or ""),
        run_id=str(item.get("run_id") or ""),
        kind="steer",
        mode="send",
        status="delivered" if delivered_now else "queued",
        to_agent=to_agent,
        project=str(item.get("project") or ""),
    )
    return target_addr, str(msg["id"])


def _update_bead_on_bounce(
    bd_client: Any,
    *,
    bead_id: str,
    bounced_to: str,
    phase: str,
    error_code: str,
    error: str,
    conflict_files: list[str],
    output_excerpt: str,
) -> None:
    if bd_client is None or not bead_id:
        return
    try:
        if callable(getattr(bd_client, "get_issue", None)) and callable(getattr(bd_client, "update_issue", None)):
            issue = bd_client.get_issue(bead_id)
            if isinstance(issue, dict):
                present = set(issue.get("labels") or ())
                to_remove = [lbl for lbl in _STAGE_LABELS if lbl in present]
                if to_remove:
                    bd_client.update_issue(bead_id, remove_labels=to_remove)
        elif callable(getattr(bd_client, "remove_label", None)):
            for lbl in ("stage:review", "review"):
                with suppress(Exception):
                    bd_client.remove_label(bead_id, lbl)
        if not bounced_to and callable(getattr(bd_client, "add_label", None)):
            bd_client.add_label(bead_id, "stage:needs-human")
        if callable(getattr(bd_client, "add_comment", None)):
            comment = f"Merge queue bounced during {phase} ({error_code}): {error}"
            if conflict_files:
                comment += "\nConflicts: " + ", ".join(conflict_files[:20])
            if output_excerpt:
                comment += f"\n\n```text\n{escape_fence(output_excerpt[:800])}\n```"
            bd_client.add_comment(bead_id, comment)
    except Exception as exc:
        logger.debug("Merge queue bounce bd update failed for %s: %s", bead_id, exc)


def bounce_merge_queue_item(
    store: Any,
    item: Mapping[str, Any],
    *,
    claim_token: str,
    phase: str,
    error_code: str,
    error: str,
    conflict_files: list[str] | None = None,
    output_excerpt: str = "",
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
) -> dict[str, Any]:
    """Mark queue item bounced, steer/queue failure details to agent/lead, and update bead."""
    c_files = list(conflict_files or [])
    excerpt = (output_excerpt or "").strip()
    bounce_body = format_bounce_message(
        item,
        phase=phase,
        error_code=error_code,
        error=error,
        conflict_files=c_files,
        output_excerpt=excerpt,
    )
    bounced_to, bounced_msg_id = _deliver_bounce_message(
        store,
        item,
        bounce_body=bounce_body,
        hc_runner=hc_runner,
        hc_sender=hc_sender,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
    )
    _update_bead_on_bounce(
        bd_client,
        bead_id=str(item.get("bead_id") or ""),
        bounced_to=bounced_to,
        phase=phase,
        error_code=error_code,
        error=error,
        conflict_files=c_files,
        output_excerpt=excerpt,
    )
    finished = store.finish_merge_queue_item(
        str(item["id"]),
        claim_token=claim_token,
        fields={
            "status": "bounced",
            "phase": "bounced",
            "error_code": error_code,
            "error": error,
            "output_excerpt": excerpt,
            "conflict_files": c_files,
            "bounced_to": bounced_to,
            "bounced_msg_id": bounced_msg_id,
        },
    )
    return finished or dict(item)


def finalize_merged_bead(
    store: Any,
    item: Mapping[str, Any],
    *,
    merge_commit: str,
    verify_cmd: str,
    bd_client: Any,
    worktree_not_synced: bool = False,
) -> dict[str, Any]:
    """Record verification handoff, close bead if verified & requested, and comment on bead."""
    bead_id = str(item.get("bead_id") or "").strip()
    run_id = str(item.get("run_id") or "").strip()
    branch = str(item.get("branch") or "").strip()
    base_branch = str(item.get("base_branch") or "main").strip()
    agent = str(item.get("agent") or "merge_queue").strip()
    project = str(item.get("project") or "").strip()
    close_on_merge = bool(item.get("close_on_merge"))

    if not bead_id:
        return {"closed": False, "outcome": "", "worktree_not_synced": worktree_not_synced}

    verification = {"cmd": verify_cmd, "exit_code": 0} if verify_cmd else {"cmd": "", "exit_code": None}
    if not verify_cmd and callable(getattr(store, "list_handoffs", None)):
        for ho in store.list_handoffs(bead_id=bead_id, limit=10):
            if run_id and str(ho.get("run_id") or "") not in ("", run_id):
                continue
            if is_passing_verification(ho.get("verification")):
                verification = dict(ho["verification"])
                break

    eff_outcome = "done" if close_on_merge else "review"
    eff_outcome, gate = enforce_verification_gate(
        requested_outcome=eff_outcome,
        verification=verification,
    )
    note = f"Merged {branch} -> {base_branch} at {merge_commit[:12]} via merge queue."
    if worktree_not_synced:
        note += " (worker worktree not synced: unmerged local commits or dirty state preserved)"

    if (verify_cmd or close_on_merge) and callable(getattr(store, "create_handoff", None)):
        store.create_handoff(
            bead_id=bead_id,
            run_id=run_id,
            agent=agent,
            project=project,
            outcome="done" if close_on_merge else "review",
            verification=verification,
            next_step="",
        )

    if bd_client is not None:
        try:
            if eff_outcome == "done":
                if callable(getattr(bd_client, "close_issue", None)):
                    bd_client.close_issue(bead_id, reason=note)
                if callable(getattr(bd_client, "get_issue", None)) and callable(
                    getattr(bd_client, "update_issue", None)
                ):
                    issue = bd_client.get_issue(bead_id)
                    if isinstance(issue, dict):
                        present = set(issue.get("labels") or ())
                        to_remove = [lbl for lbl in _STAGE_LABELS if lbl in present]
                        if to_remove:
                            bd_client.update_issue(bead_id, remove_labels=to_remove)
                if callable(getattr(bd_client, "add_comment", None)):
                    bd_client.add_comment(bead_id, note)
            else:
                if callable(getattr(bd_client, "add_comment", None)):
                    msg = f"{note}\n\n{gate['reason']}" if gate.get("downgraded") else note
                    bd_client.add_comment(bead_id, msg)
        except Exception as exc:
            logger.debug("Merge queue bd finalize failed for %s: %s", bead_id, exc)

    if eff_outcome == "done" and callable(getattr(store, "release_bead_lease", None)):
        with suppress(Exception):
            store.release_bead_lease(bead_id, run_id=run_id, reason="merged:done")

    return {
        "closed": eff_outcome == "done",
        "outcome": eff_outcome,
        "verification_gate": gate,
        "worktree_not_synced": worktree_not_synced,
    }
