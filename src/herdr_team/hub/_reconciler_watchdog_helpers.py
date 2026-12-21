"""Helper functions for reconciler watchdog evaluation and notice formatting."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from herdr_team.herdr import HcRunner, hc_interrupt, hc_read
from herdr_team.hub._reconciler_exit_and_lead import resolve_live_lead_target
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IdentityContext,
    InvalidIdentityError,
    is_canonical_machine,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.terminals import (
    TerminalIndex,
)
from herdr_team.terminals import (
    local_send_addr as terminal_local_send_addr,
)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_TUI_DIVIDER_RE = re.compile(r"^[-_=~*|+\u2500-\u257f\s]{2,}$")
_LONE_SYMBOL_RE = re.compile(r"^[^A-Za-z0-9]{1,3}$")
_SPINNER_STATUS_RE = re.compile(
    r"^[\u2800-\u28ff\u2500-\u257f\u2022\u25cf\u25cb\u25cc*\s]*"
    r"(?:working|thinking|waiting|streaming|loading|connecting)"
    r"(?:\.\.\.|\u2026)?[\u2500-\u257f\s]*$",
    re.IGNORECASE,
)
_BOX_STATUS_RE = re.compile(
    r"(?:^[\u2500-\u257f]|[\u2500-\u257f]$)",
)
_BOX_STATUS_WORD_RE = re.compile(
    r"(?:[\u2800-\u28ff]|\b(?:working|thinking|waiting|running|streaming|loading|retrying)\b)",
    re.IGNORECASE,
)
_TUI_FOOTER_RE = re.compile(
    r"^(?:esc to (?:interrupt|cancel)|ctrl\+c to (?:cancel|exit)|press esc to cancel|\? for shortcuts|shift\+tab)\b",
    re.IGNORECASE,
)
_CWD_LINE_RE = re.compile(r"^(?:~/|/)[A-Za-z0-9_.\-/@~]+$")
_TOKEN_ARROW_RE = re.compile(r"[\u2191\u2193]\s*\d")
_COST_DOLLAR_RE = re.compile(r"\$\d+(?:\.\d+)?")
_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?%")
_CTX_FOOTER_RE = re.compile(
    r"(?:\bctx:\s|\b\d+(?:\.\d+)?%\s*(?:of\s+)?(?:context|ctx|left|used)\b)",
    re.IGNORECASE,
)
_PROMPT_CURSOR_RE = re.compile(r"^[>$%\u276f\u203a]\s*$")
_RETRY_PROGRESS_RE = re.compile(
    r"^(?:retrying|retry\s+(?:in|attempt)|attempt\s+\d+(?:/\d+)?|waiting\s+\d+\s*s?\s+(?:to|before)\s+retry)\b",
    re.IGNORECASE,
)
_TEST_SUMMARY_RE = re.compile(r"\b(?:PASSED|FAILED|SKIPPED|pytest|assert\s+|tests?\s+passed)\b")
_PROVIDER_STATUS_RE = re.compile(r"\b(?:429|502|503|504|529)\b")
_PROVIDER_ERROR_CTX_RE = re.compile(
    r"(?:error|unavailable|overloaded|high demand|too many requests|rate[-_ ]?limit|"
    r"timeout|timed?\s*out|gateway|retry|failed|status|http|api|resource_exhausted)",
    re.IGNORECASE,
)
_PROVIDER_PHRASE_RE = re.compile(
    r"(?:retry failed after|(?:request|api|stream|connection|model)\s+timed?\s*out|"
    r"\b(?:error|failed|retrying?)\b.*\btimed?\s*out\b|\boverloaded(?:_error)?\b|"
    r"\bhigh demand\b|\btoo many requests\b|\brate[-_ ]?limit(?:ed|ing|_error)?\b|"
    r"\bservice unavailable\b|\btemporarily unavailable\b|\bresource_exhausted\b)",
    re.IGNORECASE,
)
_NON_ERROR_WORK_RE = re.compile(
    r"^(?:[\u25cf\u2022\u25b8\u25b6\u25c6]\s*[A-Z]|"
    r"(?:Read|Edit|Write|Bash|Run|Running|Editing|Reading|Searching|Checking|Updating|Creating|Deleting|Patching|Calling|Tool)\b|"
    r"(?:diff --git|@@ |--- |\+\+\+ |#{1,6}\s|[-*]\s+\S|\d+\.\s+\S|```))",
)
_ERROR_CONT_HINT_RE = re.compile(
    r"(?:please try again|try again later|experiencing high demand|currently overloaded|operation was aborted)",
    re.IGNORECASE,
)


def _sanitize_stall_detail(raw: Any, limit: int = 240) -> str:
    text = _ANSI_ESCAPE_RE.sub("", str(raw or ""))
    text = _CONTROL_CHARS_RE.sub(" ", text)
    text = " ".join(text.split()).strip()
    text = text.replace("```", "` ` `").replace("</", "< /")
    if limit > 0 and len(text) > limit:
        return text[: max(1, limit - 3)].rstrip() + "..."
    return text


def _is_provider_error_line(line: str) -> bool:
    clean = line.strip()
    if not clean:
        return False
    if "retry failed after" in clean.lower():
        return True
    if _TEST_SUMMARY_RE.search(clean):
        return False
    if _PROVIDER_STATUS_RE.search(clean) and _PROVIDER_ERROR_CTX_RE.search(clean):
        return True
    return bool(_PROVIDER_PHRASE_RE.search(clean))


def _is_harness_chrome_line(line: str) -> bool:
    clean = line.strip()
    if not clean:
        return True
    if _TUI_DIVIDER_RE.match(clean) or _LONE_SYMBOL_RE.match(clean) or _PROMPT_CURSOR_RE.match(clean):
        return True
    if _SPINNER_STATUS_RE.match(clean) or _TUI_FOOTER_RE.match(clean):
        return True
    if _BOX_STATUS_RE.search(clean) and _BOX_STATUS_WORD_RE.search(clean):
        return True
    if _CWD_LINE_RE.match(clean):
        return True
    if _CTX_FOOTER_RE.search(clean):
        return True
    if _TOKEN_ARROW_RE.search(clean) and (
        _COST_DOLLAR_RE.search(clean) or _PERCENT_RE.search(clean) or "tok" in clean.lower()
    ):
        return True
    return bool(_COST_DOLLAR_RE.search(clean) and _PERCENT_RE.search(clean))


def _is_error_continuation_line(line: str) -> bool:
    clean = line.strip()
    if not clean or _TEST_SUMMARY_RE.search(clean) or _NON_ERROR_WORK_RE.match(clean):
        return False
    if clean[0].islower() or clean[0] in "}])\"',.:;":
        return True
    if clean.endswith(('"}', "}", '",')):
        return True
    return bool(_ERROR_CONT_HINT_RE.search(clean))


def _detect_provider_error_tail(raw: str, *, min_errors: int = 3) -> tuple[bool, str]:
    if not isinstance(raw, str) or not raw.strip():
        return False, ""
    cleaned = _ANSI_ESCAPE_RE.sub("", raw)
    lines = [" ".join(line.split()) for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return False, ""
    meaningful = [line for line in lines[-60:] if not _is_harness_chrome_line(line)][-40:]
    if not meaningful:
        return False, ""

    in_error_block = False
    err_count = 0
    last_err_line = ""
    cont_lines = 0
    for line in meaningful:
        if _is_provider_error_line(line):
            in_error_block = True
            err_count += 1
            last_err_line = line
            cont_lines = 0
            continue
        if _RETRY_PROGRESS_RE.match(line):
            cont_lines = 0
            continue
        if in_error_block and cont_lines < 3 and _is_error_continuation_line(line):
            cont_lines += 1
            continue
        in_error_block = False
        err_count = 0
        last_err_line = ""
        cont_lines = 0

    if not in_error_block or err_count < min_errors or not last_err_line:
        return False, ""
    return True, _sanitize_stall_detail(last_err_line)


_CLEAR_STALL_KWARGS: dict[str, Any] = {
    "turn_progressed_at": None,
    "stall_reason": "",
    "stall_detail": "",
    "stall_since": None,
    "stall_notified": False,
    "stall_auto_interrupted": False,
    "stall_dismissed": False,
    "stall_clear_reason": "status_changed",
}


def _evaluate_provider_stall_state(
    run: dict[str, Any],
    *,
    stall_watchdog_sec: int,
    readable_addr: str,
    turn_changed: bool,
    no_progress_elapsed: float,
    run_loop_check: bool,
    now_iso: str,
    get_raw_tail: Callable[[], str],
) -> tuple[str, str, Any, bool, bool, bool, str]:
    prev_reason = str(run.get("stall_reason") or "")
    prev_detail = str(run.get("stall_detail") or "")
    prev_since = run.get("stall_since")
    prev_notified = bool(run.get("stall_notified"))
    prev_auto_int = bool(run.get("stall_auto_interrupted"))
    prev_dismissed = bool(run.get("stall_dismissed"))

    if stall_watchdog_sec <= 0:
        return "", "", None, False, False, False, "disabled"
    if turn_changed:
        return "", "", None, False, False, False, "turn_progress"
    if bool(readable_addr) and (no_progress_elapsed >= stall_watchdog_sec or bool(prev_reason) or run_loop_check):
        raw = get_raw_tail()
        if raw.strip():
            is_err, err_detail = _detect_provider_error_tail(raw)
            if is_err and no_progress_elapsed >= stall_watchdog_sec:
                return (
                    "provider_error",
                    err_detail,
                    (prev_since or now_iso),
                    prev_notified,
                    prev_auto_int,
                    prev_dismissed,
                    "recovered",
                )
            if not is_err and (
                prev_reason or prev_since is not None or prev_notified or prev_auto_int or prev_dismissed
            ):
                return "", "", None, False, False, False, "output_recovered"
    return prev_reason, prev_detail, prev_since, prev_notified, prev_auto_int, prev_dismissed, "recovered"


def _capture_raw_screen_tail(
    local_addr: str,
    hc_reader: Callable[[str], str] | None = None,
    *,
    lines: int = 30,
    hc_runner: HcRunner | None = None,
) -> str:
    if not local_addr:
        return ""
    try:
        raw = hc_reader(local_addr) if hc_reader is not None else hc_read(local_addr, lines=lines, runner=hc_runner)
    except Exception:
        return ""
    return raw if isinstance(raw, str) else ""


def _collapse_screen_tail(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    non_empty = [" ".join(line.split()) for line in raw.splitlines() if line.strip()]
    if not non_empty:
        return ""
    collapsed = " | ".join(non_empty[-5:])
    if len(collapsed) > 320:
        return collapsed[:317].rstrip() + "..."
    return collapsed


def _capture_screen_tail(
    local_addr: str, hc_reader: Callable[[str], str] | None = None, *, hc_runner: HcRunner | None = None
) -> str:
    return _collapse_screen_tail(_capture_raw_screen_tail(local_addr, hc_reader, lines=20, hc_runner=hc_runner))


def _screen_tail_signature(tail: str) -> str:
    if not tail:
        return ""
    return hashlib.sha256(tail.encode("utf-8")).hexdigest()[:24]


def _hub_readable_addr(
    run: dict[str, Any],
    term_display: str,
    hub_machine: str,
    *,
    identity_ctx: IdentityContext | None = None,
) -> str:
    """Return the local `hc read` target only when the terminal lives on `hub_machine`."""
    eff_hub = (hub_machine or "").strip()
    if not eff_hub:
        return ""
    addr = str(term_display or run.get("terminal") or "").strip()
    if not addr:
        return ""
    run_mach = str(run.get("machine") or "").strip()
    try:
        qualified = qualify_run_terminal(run_mach, addr, identity_ctx=identity_ctx)
    except InvalidIdentityError:
        return ""
    if identity_ctx is not None:
        if run_mach != eff_hub or not is_canonical_terminal(qualified):
            return ""
        try:
            return identity_ctx.route_for_terminal(qualified)
        except Exception:
            return ""
    if "/" in qualified:
        prefix, _ = qualified.split("/", 1)
        if prefix.strip() != eff_hub:
            return ""
        return terminal_local_send_addr(qualified, eff_hub)
    if run_mach != eff_hub:
        return ""
    return qualified


def _format_detail_suffix(
    tail: str,
    report_msg: str = "",
    *,
    include_report: bool = False,
) -> str:
    parts: list[str] = []
    if include_report and report_msg:
        parts.append(f"Message: {report_msg[:240]}")
    if tail:
        parts.append(f"Last output: {tail}")
    return (" " + " ".join(parts)) if parts else ""


def _can_notify_lead(
    run: dict[str, Any],
    hub_machine: str,
    local_machine: str = "local",
    *,
    index: TerminalIndex | None = None,
    store: HubStore | None = None,
    active_runs: list[dict[str, Any]] | None = None,
) -> bool:
    return (
        resolve_live_lead_target(
            store,
            run,
            hub_machine=hub_machine,
            local_machine=local_machine,
            index=index,
            active_runs=active_runs,
        )
        is not None
    )


def _prepare_lead_watchdog_notice(
    store: HubStore,
    run: dict[str, Any],
    body_text: str,
    *,
    hub_machine: str = "local",
    local_machine: str = "local",
    index: TerminalIndex | None = None,
    active_runs: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    resolved = resolve_live_lead_target(
        store,
        run,
        hub_machine=hub_machine,
        local_machine=local_machine,
        index=index,
        active_runs=active_runs,
    )
    if resolved is None:
        return None
    normalized_to_addr, lead_run = resolved
    to_agent = str(lead_run.get("agent") or "").strip() if lead_run is not None else ""

    raw_from_term = str(run.get("terminal") or "").strip()
    if raw_from_term:
        try:
            from_addr = (
                qualify_run_terminal(
                    run.get("machine") or "",
                    raw_from_term,
                    identity_ctx=index.identity_ctx if index is not None else None,
                )
                or "watchdog"
            )
        except InvalidIdentityError:
            from_addr = "watchdog"
    else:
        from_addr = "watchdog"

    return {
        "from_addr": from_addr,
        "to_addr": normalized_to_addr,
        "from_agent": str(run.get("agent") or ""),
        "to_agent": to_agent,
        "project": str(run.get("project") or ""),
        "bead_id": str(run.get("bead_id") or ""),
        "run_id": str(run.get("id") or ""),
        "kind": "report",
        "mode": "send",
        "status": "queued",
        "body": f"[kind=report: terminal, do not reply with ack] {body_text}",
    }


def _prepare_human_watchdog_notice(
    run: dict[str, Any],
    body_text: str,
    *,
    index: TerminalIndex | None = None,
) -> dict[str, Any]:
    raw_from_term = str(run.get("terminal") or "").strip()
    if raw_from_term:
        try:
            from_addr = (
                qualify_run_terminal(
                    run.get("machine") or "",
                    raw_from_term,
                    identity_ctx=index.identity_ctx if index is not None else None,
                )
                or "watchdog"
            )
        except InvalidIdentityError:
            from_addr = "watchdog"
    else:
        from_addr = "watchdog"
    return {
        "from_addr": from_addr,
        "to_addr": HUMAN_SENTINEL,
        "from_agent": str(run.get("agent") or ""),
        "to_agent": HUMAN_SENTINEL,
        "project": str(run.get("project") or ""),
        "bead_id": str(run.get("bead_id") or ""),
        "run_id": str(run.get("id") or ""),
        "kind": "report",
        "mode": "send",
        "status": "delivered",
        "body": f"[kind=report: terminal, do not reply with ack] {body_text}",
    }


def _lookup_terminal_activity(
    activity_cache: dict[str, dict[str, Any]] | None,
    run: dict[str, Any],
    live_term: dict[str, Any],
    term_display: str,
    *,
    hub_machine: str,
    index: TerminalIndex,
) -> dict[str, Any] | None:
    if not activity_cache:
        return None
    run_mach = str(run.get("machine") or "").strip()
    eff_hub = (hub_machine or "").strip()
    raw_candidates = [
        str(term_display or "").strip(),
        str(live_term.get("address") or "").strip(),
        str(run.get("terminal") or "").strip(),
    ]
    candidates: list[str] = []
    for raw in raw_candidates:
        if not raw:
            continue
        try:
            qualified = qualify_run_terminal(run_mach, raw, identity_ctx=index.identity_ctx)
        except InvalidIdentityError:
            qualified = ""
        if qualified and qualified not in candidates:
            candidates.append(qualified)
        if raw not in candidates:
            candidates.append(raw)
    if index.identity_ctx is None and not is_canonical_machine(run_mach) and run_mach in ("", "local", eff_hub):
        for raw in list(candidates):
            if "/" in raw:
                _, bare = raw.split("/", 1)
                if bare and bare not in candidates:
                    candidates.append(bare)
    for key in candidates:
        entry = activity_cache.get(key)
        if isinstance(entry, dict):
            return entry
    return None


def _has_active_probe_work(entry: dict[str, Any] | None) -> bool:
    if not isinstance(entry, dict):
        return False
    try:
        subagents = int(entry.get("subagents") or 0)
    except (TypeError, ValueError):
        subagents = 0
    try:
        bg_jobs = int(entry.get("bg_jobs") or 0)
    except (TypeError, ValueError):
        bg_jobs = 0
    return subagents > 0 or bg_jobs > 0


def _issue_has_open_children(issue: dict[str, Any], bead_id: str) -> tuple[bool, bool]:
    """Return (has_open_children, inspected_authoritative_field)."""
    saw_field = False
    dependents = issue.get("dependents")
    if isinstance(dependents, list):
        saw_field = True
        for dep in dependents:
            if not isinstance(dep, dict):
                continue
            dep_type = str(dep.get("dependency_type") or dep.get("type") or "").strip().lower()
            if dep_type != "parent-child":
                continue
            item = dep.get("issue") if isinstance(dep.get("issue"), dict) else dep
            cid = str(item.get("id") or dep.get("issue_id") or "").strip()
            status = str(item.get("status") or dep.get("status") or "").strip().lower()
            if cid and cid != bead_id and status != "closed":
                return True, True
    children = issue.get("children")
    if isinstance(children, list):
        saw_field = True
        for child in children:
            if not isinstance(child, dict):
                continue
            cid = str(child.get("id") or "").strip()
            status = str(child.get("status") or "").strip().lower()
            if cid and cid != bead_id and status != "closed":
                return True, True
    return False, saw_field


def _bead_has_open_children(
    bd_client: Any,
    bead_id: str,
    *,
    cache: dict[str, bool],
) -> bool:
    clean_bead = (bead_id or "").strip()
    if not clean_bead or bd_client is None:
        return False
    if clean_bead in cache:
        return cache[clean_bead]

    has_open = False
    saw_authoritative = False
    get_issue = getattr(bd_client, "get_issue", None)
    if callable(get_issue):
        try:
            try:
                issue = get_issue(
                    clean_bead,
                    include_comments=False,
                    include_dependents=True,
                    brief_deps=True,
                )
            except TypeError:
                issue = get_issue(clean_bead)
            if isinstance(issue, dict):
                has_open, saw_authoritative = _issue_has_open_children(issue, clean_bead)
        except Exception:
            cache[clean_bead] = False
            return False

    if not has_open and not saw_authoritative:
        list_issues = getattr(bd_client, "list_issues", None)
        if callable(list_issues):
            try:
                try:
                    items = list_issues(all_issues=False, parent=clean_bead, brief=True)
                except TypeError:
                    try:
                        items = list_issues(all_issues=False, parent=clean_bead)
                    except TypeError:
                        items = list_issues(parent=clean_bead)
                if isinstance(items, list):
                    prefix = f"{clean_bead}."
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        cid = str(item.get("id") or "").strip()
                        if not cid or cid == clean_bead:
                            continue
                        status = str(item.get("status") or "").strip().lower()
                        if status == "closed":
                            continue
                        parent_val = str(item.get("parent_id") or item.get("parent") or "").strip()
                        if parent_val == clean_bead or cid.startswith(prefix):
                            has_open = True
                            break
            except Exception:
                has_open = False

    cache[clean_bead] = has_open
    return has_open


@dataclass(frozen=True)
class ReconcileTick:
    """Shared context and per-tick accumulators for one reconciler pass."""

    store: HubStore
    index: TerminalIndex
    hub_machine: str
    local_machine: str
    visible_machines: set[str]
    complete_machines: set[str] | None
    reconcilable_machines: set[str]
    all_active_runs: list[dict[str, Any]]
    now_dt: datetime
    now_iso: str
    idle_watchdog_sec: int
    working_watchdog_sec: int
    loop_watchdog_count: int
    stall_watchdog_sec: int
    stall_auto_interrupt: bool
    bead_lease_sec: int
    breaker_interrupt_sec: int
    breaker_release_sec: int
    starting_timeout_sec: float
    running_grace_sec: float
    crash_rearm_cooldown_sec: float
    lead_bead_notices: bool = True
    lead_working_watchdog_sec: int = 14400
    lead_loop_watchdog_count: int = 0
    triage_escalate_after_sec: int = 1800
    agent_roles: Mapping[str, str] = field(default_factory=dict)
    bd_client: Any = None
    hc_reader: Callable[[str], str] | None = None
    hc_interrupter: Callable[[str], Any] | None = None
    hc_runner: HcRunner | None = None
    cmd_runner: HcRunner | None = None
    identity_ctx: IdentityContext | None = None
    activity_cache: dict[str, dict[str, Any]] | None = None
    repo_main_branches: dict[str, str] = field(default_factory=dict)
    open_children_cache: dict[str, bool] = field(default_factory=dict)
    exited_runs: list[dict[str, Any]] = field(default_factory=list)
    adopted_runs: list[dict[str, Any]] = field(default_factory=list)
    watchdog_alerts: list[dict[str, Any]] = field(default_factory=list)
    pending_notices: list[dict[str, Any]] = field(default_factory=list)
    live_observations: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


_LEAD_ROLES: frozenset[str] = frozenset({"team lead", "lead", "orchestrator"})


def _is_truthy_label(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


def _is_lead_run(
    run: Mapping[str, Any],
    live_term: Mapping[str, Any] | None = None,
    *,
    agent_roles: Mapping[str, str] | None = None,
) -> bool:
    """Return True for lead/orchestrator runs (team.lead, --as-lead, or lead role)."""
    if bool(run.get("is_lead")):
        return True
    if isinstance(live_term, Mapping):
        labels = live_term.get("labels")
        if isinstance(labels, Mapping):
            if _is_truthy_label(labels.get("team.lead")):
                return True
            lbl_role = str(labels.get("team.role") or "").strip().lower()
            if lbl_role in _LEAD_ROLES:
                return True
        term_role = str(live_term.get("role") or "").strip().lower()
        if term_role in _LEAD_ROLES:
            return True
    run_labels = run.get("labels")
    if isinstance(run_labels, Mapping):
        if _is_truthy_label(run_labels.get("team.lead")):
            return True
        rl_role = str(run_labels.get("team.role") or "").strip().lower()
        if rl_role in _LEAD_ROLES:
            return True
    run_role = str(run.get("role") or "").strip().lower()
    if run_role in _LEAD_ROLES:
        return True
    if agent_roles:
        agent_slug = str(run.get("agent") or "").strip()
        if agent_slug:
            prof_role = str(agent_roles.get(agent_slug) or "").strip().lower()
            if prof_role in _LEAD_ROLES:
                return True
    return False


def _run_has_active_children(tick: ReconcileTick, run: Mapping[str, Any]) -> bool:
    run_term = str(run.get("terminal") or "").strip()
    if not run_term:
        return False
    for other in tick.all_active_runs:
        if other.get("id") == run.get("id"):
            continue
        other_lead = str(other.get("lead_addr") or "").strip()
        if not other_lead or other_lead == "human":
            continue
        if tick.index.same_terminal(other_lead, run_term):
            return True
    return False


def _has_working_state(run: Mapping[str, Any]) -> bool:
    return (
        run.get("working_since") is not None
        or bool(run.get("working_notified"))
        or bool(run.get("last_screen_sig"))
        or int(run.get("screen_sig_streak") or 0) > 0
        or bool(run.get("loop_notified"))
        or bool(run.get("stall_reason"))
        or run.get("stall_since") is not None
        or run.get("turn_progressed_at") is not None
        or bool(run.get("stall_notified"))
        or bool(run.get("stall_auto_interrupted"))
        or bool(run.get("stall_dismissed"))
    )


def _reset_non_working_activity(
    tick: ReconcileTick,
    run_id: str,
    *,
    term_turn: int,
    term_status: str,
    idle_since: Any,
    reset_idle_turn: bool = False,
) -> dict[str, Any] | None:
    kwargs: dict[str, Any] = {
        "last_turn": term_turn,
        "last_osc_status": term_status,
        "idle_since": idle_since,
        "working_since": None,
        "working_notified": False,
        "last_screen_sig": "",
        "screen_sig_streak": 0,
        "loop_notified": False,
        **_CLEAR_STALL_KWARGS,
    }
    if reset_idle_turn:
        kwargs["notified_idle_turn"] = -1
    return tick.store.update_run_activity(run_id, **kwargs)


def _dispatch_hc_interrupt(
    tick: ReconcileTick,
    addr: str,
    *,
    error_prefix: str = "breaker_interrupt",
    run_id: str = "",
) -> bool:
    """Dispatch an `hc interrupt` to `addr`; return True iff invoked without error."""
    target = str(addr or "").strip()
    if not target:
        return False
    try:
        if tick.hc_interrupter is not None:
            tick.hc_interrupter(target)
        elif tick.hc_runner is not None:
            hc_interrupt(target, runner=tick.hc_runner)
        else:
            hc_interrupt(target)
        return True
    except Exception as exc:
        label = f"{error_prefix}:{run_id}:{target}" if run_id else f"{error_prefix}:{target}"
        tick.errors.append(f"{label}: {exc}")
        return False


def _effective_working_watchdog_sec(
    tick: ReconcileTick,
    run: Mapping[str, Any],
    live_term: Mapping[str, Any] | None = None,
) -> int:
    """Return the continuous-work ceiling in seconds for `run`."""
    if _is_lead_run(run, live_term, agent_roles=tick.agent_roles) or _run_has_active_children(tick, run):
        return tick.lead_working_watchdog_sec
    return tick.working_watchdog_sec


def _effective_loop_watchdog_count(
    tick: ReconcileTick,
    run: Mapping[str, Any],
    live_term: Mapping[str, Any] | None = None,
) -> int:
    """Return the loop-detector observation threshold for `run` (0 disables)."""
    if _is_lead_run(run, live_term, agent_roles=tick.agent_roles) or _run_has_active_children(tick, run):
        return tick.lead_loop_watchdog_count
    return tick.loop_watchdog_count
