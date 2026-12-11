"""Command/brief builders and send error classification helpers for dispatch."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from herdr_team.handoffs import format_bead_current_state

_BUSY_SEND_KINDS = frozenset(
    {
        "status_mismatch",
        "blocked",
        "busy",
        "draft_in_progress",
        "unfinished_draft",
        "unfinished-draft",
    }
)
_DEAD_SEND_KINDS = frozenset({"not_found", "terminal_not_found", "no_terminal", "exited", "finished"})
_DEAD_SEND_RE = re.compile(r"\b(?:not_found|not found|no terminal|exited|finished)\b")
_BUSY_SEND_SUBSTRINGS = (
    "status_mismatch",
    "status-mismatch",
    "not idle",
    "blocked",
    "busy",
    "unfinished draft",
    "unfinished-draft",
    "unfinished_draft",
    "draft_in_progress",
    "draft",
)


def classify_send_error(detail: Any) -> str:
    """Classify a send error payload/message into `'busy'`, `'dead'`, or `'error'`."""
    kind = ""
    msg = ""
    if isinstance(detail, dict):
        kind = str(detail.get("kind") or "").strip().lower()
        msg = str(detail.get("message") or detail.get("detail") or detail.get("error") or "").strip().lower()
    elif detail is not None:
        msg = str(detail).strip().lower()
    if kind in _DEAD_SEND_KINDS or _DEAD_SEND_RE.search(msg):
        return "dead"
    if kind in _BUSY_SEND_KINDS or any(tok in msg for tok in _BUSY_SEND_SUBSTRINGS):
        return "busy"
    return "error"


def invoke_hc_sender_result(
    sender: Callable[[str, str], Any],
    target_addr: str,
    body: str,
) -> tuple[bool, str, str]:
    """Normalize an `hc_sender` result into `(ok, error_message, error_kind)`."""
    res = sender(target_addr, body)
    if isinstance(res, tuple) and len(res) == 2:
        ok, detail = res
        if ok:
            return True, "", ""
        if isinstance(detail, dict):
            msg = str(detail.get("message") or detail.get("kind") or detail)
            return False, msg, classify_send_error(detail)
        msg = str(detail or "hc send failed")
        return False, msg, classify_send_error(msg)
    if isinstance(res, dict):
        if res.get("ok") is False or res.get("error"):
            err_obj = res.get("error")
            if isinstance(err_obj, dict):
                msg = str(err_obj.get("message") or err_obj.get("kind") or err_obj)
                return False, msg, classify_send_error(err_obj)
            msg = str(res.get("message") or res.get("error") or "hc send failed")
            return False, msg, classify_send_error(res)
        return True, "", ""
    if res:
        return True, "", ""
    return False, "hc send failed", "error"


def invoke_hc_sender(
    sender: Callable[[str, str], Any],
    target_addr: str,
    body: str,
) -> tuple[bool, str]:
    """Normalize return values from an `hc_sender` callback into `(ok, error_message)`."""
    ok, msg, _ = invoke_hc_sender_result(sender, target_addr, body)
    return ok, msg


def build_temp_spawn_cmd(
    agent: str,
    prompt: str,
    *,
    machine: str = "",
    repo: str = "",
    project: str = "",
    bypass_permissions: bool = False,
) -> list[str]:
    """Build `team spawn` argv for dispatching an ephemeral worker."""
    cli_args = ["spawn", agent, "--task", prompt]
    if machine:
        cli_args.extend(["--on", machine])
    if repo:
        cli_args.extend(["--repo", repo])
    if project:
        cli_args.extend(["--project", project])
    if bypass_permissions:
        cli_args.append("--bypass-permissions")
    cli_args.append("--json")
    return cli_args


def build_team_launch_cmd(
    team_slug: str,
    prompt: str,
    *,
    machine: str = "",
    repo: str = "",
    project: str = "",
    bypass_permissions: bool = False,
) -> list[str]:
    """Build `team teams launch` argv for dispatching a team preset."""
    cli_args = ["teams", "launch", team_slug, "--task", prompt]
    if machine:
        cli_args.extend(["--on", machine])
    if repo:
        cli_args.extend(["--repo", repo])
    if project:
        cli_args.extend(["--project", project])
    if bypass_permissions:
        cli_args.append("--bypass-permissions")
    cli_args.append("--json")
    return cli_args


_BEAD_BRIEF_DESC_LIMIT = 1200


def _format_bead_brief(
    header: str,
    bead_id: str,
    bead: dict[str, Any],
    *,
    extra_line: str = "",
    latest_handoff: dict[str, Any] | None = None,
    include_bead_state: bool = False,
) -> str:
    raw_desc = str(bead.get("description") or "").strip()
    if len(raw_desc) > _BEAD_BRIEF_DESC_LIMIT:
        desc_text = raw_desc[: _BEAD_BRIEF_DESC_LIMIT - 3].rstrip() + "..."
    else:
        desc_text = raw_desc

    brief_lines = [header]
    if desc_text:
        brief_lines.append(f"Description:\n{desc_text}")
    if include_bead_state:
        bead_state = format_bead_current_state(bead_id, bead, latest_handoff=latest_handoff)
        if bead_state:
            brief_lines.append(bead_state)
    if extra_line:
        brief_lines.append(extra_line)
    brief_lines.append(
        f"Inspect full details with team beads show {bead_id} and finish with "
        f'team complete {bead_id} --outcome review|done --note "...".'
    )
    return "\n\n".join(brief_lines)


def build_assign_brief(
    bead_id: str,
    bead: dict[str, Any],
    *,
    note: str = "",
    latest_handoff: dict[str, Any] | None = None,
) -> str:
    """Format the dispatch brief sent to a persistent teammate on `team assign`."""
    bead_title = str(bead.get("title") or bead_id).strip()
    extra_line = f"Note: {note.strip()}" if note and note.strip() else ""
    return _format_bead_brief(
        f"Assigned bead {bead_id}: {bead_title}",
        bead_id,
        bead,
        extra_line=extra_line,
        latest_handoff=latest_handoff,
        include_bead_state=True,
    )


def build_spawn_brief(
    bead_id: str,
    bead: dict[str, Any],
    *,
    extra: str = "",
) -> str:
    """Format the initial task brief passed to a spawned worker on `team spawn`."""
    bead_title = str(bead.get("title") or bead_id).strip()
    extra_line = extra.strip() if extra and extra.strip() else ""
    return _format_bead_brief(
        f"Work on bead {bead_id}: {bead_title}.",
        bead_id,
        bead,
        extra_line=extra_line,
    )
