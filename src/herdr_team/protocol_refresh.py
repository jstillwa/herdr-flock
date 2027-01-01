"""Bounded role context & protocol reinjection builders and send helpers."""

from __future__ import annotations

import html
import re
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

from herdr_team.agents import AgentProfile, format_groups_summary
from herdr_team.protocol import load_protocol

MAX_REFRESH_BYTES = 12_000
MAX_COMBINED_WIRE_BYTES = 28_000
_MAX_ATTR_BYTES = 128
_MAX_WINDOWS_CMDLINE_CHARS = 30_000
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_REFRESH_TAG_RE = re.compile(r"</?\s*role-context-refresh\b", re.IGNORECASE)


def _sanitize_inline(value: str) -> str:
    cleaned = _CTRL_CHARS_RE.sub(" ", (value or "").replace("`", ""))
    return " ".join(cleaned.split())


def _neutralize_refresh_tags(text: str) -> str:
    return _REFRESH_TAG_RE.sub(lambda m: "&lt;" + m.group(0)[1:], text or "")


def _format_lead_instructions(*, machine: str, repo_path: str, project: str = "") -> str:
    safe_machine = _sanitize_inline(machine) or "local"
    safe_repo = _sanitize_inline(repo_path)
    safe_project = _sanitize_inline(project)
    proj_flag = f" --project {safe_project}" if safe_project else ""
    return (
        "Lead Runtime Context:\n"
        f"- Target machine: `{safe_machine}`; repository: `{safe_repo}`"
        f"{f'; project: `{safe_project}`' if safe_project else ''}.\n"
        f'- Create and track work items via `team beads create "<title>"{proj_flag}`.\n'
        f"- Reuse live persistent teammates first via `team assign <agent> <bead_id>{proj_flag}` "
        "(inspect active terminals with `hc ls --all --json`). When a teammate is busy, `team assign` "
        "queues the bead FIFO to their existing terminal so specialist terminals stay consolidated.\n"
        f"- Call `team spawn <agent> <bead_id> --on {safe_machine} --repo {safe_repo}{proj_flag}` when no "
        "persistent terminal for that specialist is open (or pass `--spawn-if-missing` to `team assign`), "
        "or when you need parallel isolated git worktrees.\n"
        "- Review completed worktrees, integrate verified branches via `team merge <bead_id>` / "
        "`team merge <bead_id> --queue` (or direct git integration when resolving conflicts or cutting releases), "
        "close verified beads with `team beads close`, clean up retired worktrees with `team clean`, and stop "
        'finished child runs deliberately with `team stop <run|terminal> --reason "..."`.'
    )


def _format_project_beads_protocol(project: str) -> str:
    safe_project = _sanitize_inline(project)
    return f"Project Scope:\n- TEAM_PROJECT={safe_project}\n- Project flag: `--project {safe_project}`"


def _sanitize_attr(value: str) -> str:
    collapsed = " ".join(_CTRL_CHARS_RE.sub(" ", value or "").split())
    escaped = html.escape(collapsed, quote=True)
    if _utf8_len(escaped) <= _MAX_ATTR_BYTES:
        return escaped
    trimmed = collapsed.encode("utf-8")[:_MAX_ATTR_BYTES].decode("utf-8", errors="ignore")
    escaped = html.escape(trimmed, quote=True)
    while trimmed and _utf8_len(escaped) > _MAX_ATTR_BYTES:
        trimmed = trimmed[:-1]
        escaped = html.escape(trimmed, quote=True)
    return escaped


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = "\n...[truncated]"
    suffix_bytes = _utf8_len(suffix)
    if max_bytes <= suffix_bytes:
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    return raw[: max_bytes - suffix_bytes].decode("utf-8", errors="ignore").rstrip() + suffix


def _wrap_refresh(open_tag: str, body: str, close_tag: str) -> str:
    return f"{open_tag}\n{body}\n{close_tag}"


def _build_core_section(
    *,
    profile: AgentProfile | None,
    run: Mapping[str, Any],
    is_lead: bool,
    project: str,
) -> str:
    parts: list[str] = []
    if profile is not None:
        header = f"Agent: {profile.slug}"
        if profile.role:
            header += f" ({profile.role})"
        parts.append(header)
        if profile.role_definition.strip():
            parts.append(profile.role_definition.strip())
        if profile.body.strip():
            parts.append(profile.body.strip())
        if profile.custom_instructions.strip():
            parts.append(profile.custom_instructions.strip())
        groups_summary = format_groups_summary(profile.groups)
        if groups_summary:
            parts.append(groups_summary)
    if is_lead:
        machine = str(run.get("machine") or "local").strip() or "local"
        repo_path = str(run.get("repo") or run.get("worktree") or "").strip()
        parts.append(_format_lead_instructions(machine=machine, repo_path=repo_path, project=project))
    elif project:
        parts.append(_format_project_beads_protocol(project))
    parts.append(load_protocol(is_lead=is_lead))
    return "\n\n".join(parts)


def _format_optional_section(text: str, heading: str, prefix_check: str) -> str:
    clean = (text or "").strip()
    if not clean:
        return ""
    if clean.startswith(prefix_check):
        return clean
    return f"{heading}\n{clean}"


def should_skip_refresh(mode: str, body: str) -> bool:
    """Return True for urgent steer messages or slash commands that must not carry a refresh."""
    return (mode or "").strip().lower() == "steer" or (body or "").lstrip().startswith("/")


def build_protocol_refresh_text(
    *,
    profile: AgentProfile | None,
    run: Mapping[str, Any],
    is_lead: bool,
    reason: str,
    role_memory_md: str = "",
    context_rules_section: str = "",
    repo_proc_md: str = "",
    max_bytes: int = MAX_REFRESH_BYTES,
) -> str:
    """Build a bounded `<role-context-refresh>` block using reverse-priority trimming."""
    project = str(run.get("project") or "").strip()
    role_attr = "lead" if is_lead else ("temp" if run.get("is_temp") else "worker")
    open_tag = (
        f'<role-context-refresh reason="{_sanitize_attr(reason)}" '
        f'role="{role_attr}" project="{_sanitize_attr(project)}">'
    )
    close_tag = "</role-context-refresh>"
    core = _neutralize_refresh_tags(_build_core_section(profile=profile, run=run, is_lead=is_lead, project=project))
    memory = _neutralize_refresh_tags(
        _format_optional_section(role_memory_md, "=== ROLE MEMORY ===", "=== ROLE MEMORY ===")
    )
    rules = _neutralize_refresh_tags(
        _format_optional_section(context_rules_section, "=== STANDING CONTEXT RULES ===", "=== STANDING CONTEXT RULES")
    )
    repo_proc = _neutralize_refresh_tags(
        _format_optional_section(
            repo_proc_md,
            "=== REPO BEAD WORKFLOW (.agent/project/PROC-Bead-Workflow.md) ===",
            "=== REPO BEAD WORKFLOW",
        )
    )

    candidates: list[list[str]] = [
        [s for s in (core, memory, rules, repo_proc) if s],
        [s for s in (core, memory, rules) if s],
        [s for s in (core, memory) if s],
    ]
    for sections in candidates:
        wrapped = _wrap_refresh(open_tag, "\n\n".join(sections), close_tag)
        if _utf8_len(wrapped) <= max_bytes:
            return wrapped

    overhead = _utf8_len(f"{open_tag}\n\n{close_tag}")
    budget_for_body = max(0, max_bytes - overhead)
    if memory:
        core_bytes = _utf8_len(core)
        sep_bytes = 2
        if core_bytes + sep_bytes < budget_for_body:
            mem_budget = budget_for_body - core_bytes - sep_bytes
            trimmed_mem = _truncate_utf8(memory, mem_budget)
            body = f"{core}\n\n{trimmed_mem}" if trimmed_mem else core
            wrapped = _wrap_refresh(open_tag, body, close_tag)
            if _utf8_len(wrapped) <= max_bytes:
                return wrapped

    trimmed_core = _truncate_utf8(core, budget_for_body)
    wrapped = _wrap_refresh(open_tag, trimmed_core, close_tag)
    if _utf8_len(wrapped) <= max_bytes:
        return wrapped
    return _truncate_utf8(wrapped, max_bytes)


def combine_with_refresh(
    refresh_text: str,
    wire_body: str,
    *,
    max_combined_bytes: int = MAX_COMBINED_WIRE_BYTES,
) -> tuple[str, bool]:
    """Prepend refresh_text to wire_body when total size stays within wire and argv limits."""
    if not refresh_text:
        return wire_body, False
    combined = f"{refresh_text}\n\n{wire_body}" if wire_body else refresh_text
    if _utf8_len(combined) <= max_combined_bytes and len(subprocess.list2cmdline([combined])) <= max(
        max_combined_bytes, _MAX_WINDOWS_CMDLINE_CHARS
    ):
        return combined, True
    return wire_body, False


def apply_refresh_to_send(
    run: Mapping[str, Any] | None,
    *,
    mode: str,
    wire_body: str,
    prepare_fn: Callable[[str], Mapping[str, Any] | None],
    ack_fn: Callable[[str, int, int, str, int], Any],
    send_fn: Callable[[str], tuple[bool, Any]],
) -> tuple[bool, Any, bool]:
    """Conditionally attach a pending protocol refresh to an outgoing send and ack only on success."""
    run_id = str(run.get("id") or "").strip() if run is not None else ""
    if not run_id or not run.get("protocol_refresh_pending") or should_skip_refresh(mode, wire_body):
        ok, res = send_fn(wire_body)
        return ok, res, False
    prepared = prepare_fn(run_id)
    refresh_text = str(prepared.get("refresh_text") or "") if isinstance(prepared, Mapping) else ""
    if not isinstance(prepared, Mapping) or not prepared.get("pending") or not refresh_text:
        ok, res = send_fn(wire_body)
        return ok, res, False
    final_body, included = combine_with_refresh(refresh_text, wire_body)
    ok, res = send_fn(final_body)
    if ok and included:
        ack_fn(
            run_id,
            int(prepared["target_tokens"]),
            int(prepared["target_compactions"]),
            str(prepared.get("reason", "")),
            _utf8_len(refresh_text),
        )
        return True, res, True
    return ok, res, False


__all__ = [
    "MAX_COMBINED_WIRE_BYTES",
    "MAX_REFRESH_BYTES",
    "_format_lead_instructions",
    "_format_project_beads_protocol",
    "apply_refresh_to_send",
    "build_protocol_refresh_text",
    "combine_with_refresh",
    "should_skip_refresh",
]
