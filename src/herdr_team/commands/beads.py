"""Board / Beads HTTP CLI commands (`beads list/ready/show/create/update/close/comment`)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from contextlib import suppress
from typing import Any

from herdr_team.beads import BeadsError, compute_project_label_patch
from herdr_team.commands._common import (
    ALL_STAGE_LABELS,
    STAGE_NEEDS_HUMAN,
    STAGE_REVIEW,
    CliContext,
    CliError,
    _collect_stage_labels,
    _extract_project_from_labels,
    _make_hub_client,
    _print_output,
    _strip_stage_labels,
    is_reserved_stage_label,
    open_bd_client,
)
from herdr_team.commands.complete import _notify_bead_cli_best_effort
from herdr_team.config import resolve_token_path
from herdr_team.hub_client import HubError
from herdr_team.jira_import import format_jira_import, import_jira_issues
from herdr_team.teams import validate_project_slug

_MOVE_COLUMN_ALIASES: dict[str, tuple[str, str]] = {
    "ready": ("ready", "Ready"),
    "in-progress": ("in-progress", "In Progress"),
    "in_progress": ("in-progress", "In Progress"),
    "in progress": ("in-progress", "In Progress"),
    "review": ("review", "Awaiting merge"),
    "awaiting-merge": ("review", "Awaiting merge"),
    "awaiting_merge": ("review", "Awaiting merge"),
    "awaiting merge": ("review", "Awaiting merge"),
    "needs-you": ("needs-you", "Needs You"),
    "needs_you": ("needs-you", "Needs You"),
    "needs you": ("needs-you", "Needs You"),
    "done": ("done", "Done"),
}


def _validate_no_reserved_stage_labels(labels: Sequence[str], *, subcommand: str) -> None:
    for lbl in labels:
        if is_reserved_stage_label(lbl):
            raise CliError(
                f"Reserved stage label '{lbl}' cannot be set with 'team beads {subcommand}'; "
                "use 'team beads move <id> <column>' or 'team complete' instead",
                payload={
                    "error": "reserved_stage_label",
                    "label": lbl,
                    "hint": "Use 'team beads move <id> <column>' or 'team complete'.",
                },
            )


def _normalize_move_column(raw: str) -> tuple[str, str]:
    key = " ".join(str(raw or "").strip().lower().split())
    if key in _MOVE_COLUMN_ALIASES:
        return _MOVE_COLUMN_ALIASES[key]
    valid = ("ready", "in-progress", "review", "needs-you", "done")
    raise CliError(
        f"Unsupported target column '{raw}' (expected one of: {', '.join(valid)})",
        payload={
            "error": "invalid_column",
            "column": raw,
            "valid_columns": list(valid),
        },
    )


def _fetch_assignments_by_bead(ctx: CliContext) -> dict[str, dict[str, Any]]:
    client = ctx.hub_client
    own_client = False
    try:
        if client is None:
            token_path = resolve_token_path(ctx.cfg.hub_token_file)
            if not ctx.cfg.hub_url or not token_path.is_file():
                return {}
            client = _make_hub_client(ctx.cfg, timeout=3.0)
            own_client = True
        if not callable(getattr(client, "get_snapshot", None)):
            return {}
        snap = client.get_snapshot()
        rows = snap.get("assignments") if isinstance(snap, dict) else None
        if not isinstance(rows, list):
            return {}
        return {
            str(row["bead_id"]): row for row in rows if isinstance(row, dict) and str(row.get("bead_id") or "").strip()
        }
    except (HubError, OSError, FileNotFoundError, ValueError):
        return {}
    finally:
        if own_client and client is not None:
            with suppress(Exception):
                client.close()


def _attach_assignment(
    item: dict[str, Any],
    assignments_by_bead: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    bid = str(item.get("id") or "").strip()
    row = assignments_by_bead.get(bid)
    if not isinstance(row, dict):
        return item
    return {
        **item,
        "owner": str(row.get("owner") or ""),
        "column": str(row.get("column") or ""),
        "reconciled_state": str(row.get("state") or ""),
        "assignment": row,
    }


def _reconciled_state_label(bead: dict[str, Any], assignment: dict[str, Any] | None) -> str:
    if not assignment:
        return str(bead.get("status") or "")
    col = str(assignment.get("column") or "").strip()
    st = str(assignment.get("state") or "").strip()
    if col and st and st.replace("_", " ").lower() != col.lower():
        return f"{col} ({st})"
    return col or st or str(bead.get("status") or "")


def _format_beads_list(items: list[dict[str, Any]]) -> str:
    if not items:
        return "(no beads)"
    lines: list[str] = []
    for b in items:
        labels = ",".join(b.get("labels") or []) or "-"
        prio = b.get("priority")
        prio_str = f"P{prio}" if prio is not None else "P-"
        a = b.get("assignment") if isinstance(b.get("assignment"), dict) else None
        owner = (a.get("owner") if a else None) or b.get("owner") or b.get("assignee") or "-"
        state_str = _reconciled_state_label(b, a)
        lines.append(f"{b.get('id', '')}\t{state_str}\t{prio_str}\t{owner}\t{labels}\t{b.get('title', '')}")
    return "\n".join(lines)


def _format_dep_line(entry: Any) -> str:
    if not isinstance(entry, dict):
        return f"- {entry}"
    item = entry.get("issue") if isinstance(entry.get("issue"), dict) else entry
    bid = str(item.get("id") or entry.get("depends_on_id") or entry.get("issue_id") or "").strip()
    dep_type = str(entry.get("dependency_type") or entry.get("type") or "blocks").strip()
    status = str(item.get("status") or entry.get("status") or "-").strip() or "-"
    title = str(item.get("title") or entry.get("title") or "").strip()
    suffix = f"\t{title}" if title else ""
    return f"- {bid}\t{dep_type}\t{status}{suffix}"


def _format_bead_detail(bead: dict[str, Any]) -> str:
    labels = ", ".join(bead.get("labels") or []) or "(none)"
    a = bead.get("assignment") if isinstance(bead.get("assignment"), dict) else None
    owner = (a.get("owner") if a else None) or bead.get("owner") or bead.get("assignee") or "-"
    if a:
        state_str = _reconciled_state_label(bead, a)
        status_line = (
            f"State: {state_str} | Bead: {bead.get('status', '')} | "
            f"Type: {bead.get('issue_type', '')} | Priority: {bead.get('priority', '')} | Owner: {owner}"
        )
    else:
        status_line = (
            f"Status: {bead.get('status', '')} | Type: {bead.get('issue_type', '')} | "
            f"Priority: {bead.get('priority', '')} | Assignee: {owner}"
        )
    lines = [
        f"{bead.get('id', '')}: {bead.get('title', '')}",
        status_line,
        f"Labels: {labels}",
    ]
    if a and (a.get("run_id") or a.get("terminal") or a.get("bd_assignee") or a.get("drift")):
        term_str = a.get("terminal") or "-"
        if a.get("terminal") and a.get("terminal_status"):
            term_str = f"{a['terminal']} ({a['terminal_status']})"
        run_str = a.get("run_id") or "-"
        if a.get("run_id") and a.get("run_status"):
            run_str = f"{a['run_id']} ({a['run_status']})"
        lines.append(f"Run: {run_str} | Terminal: {term_str} | bd Assignee: {a.get('bd_assignee') or '-'}")
        if a.get("lease_status"):
            esc_str = (
                f" | Escalation: {a['escalation_stage']} ({a.get('breaker_reason') or ''})"
                if a.get("escalation_stage") and a.get("escalation_stage") != "none"
                else ""
            )
            lines.append(
                f"Lease: {a['lease_status']} | Expires: {a.get('lease_expires_at') or '-'} | "
                f"Heartbeat: {a.get('lease_heartbeat') or '-'}{esc_str}"
            )
        if a.get("drift"):
            lines.append(f"Drift: {', '.join(str(d) for d in a['drift'])}")
    desc = str(bead.get("description") or "").strip()
    if desc:
        lines.append("")
        lines.append(desc)
    dependencies = bead.get("dependencies") or []
    if dependencies:
        lines.append("")
        lines.append(f"Dependencies ({len(dependencies)}):")
        for dep in dependencies:
            lines.append(_format_dep_line(dep))
    dependents = bead.get("dependents") or []
    if dependents:
        lines.append("")
        lines.append(f"Dependents ({len(dependents)}):")
        for dep in dependents:
            lines.append(_format_dep_line(dep))
    comments = bead.get("comments") or []
    if comments:
        lines.append("")
        lines.append("Comments:")
        for c in comments:
            if isinstance(c, dict):
                author = c.get("author") or "unknown"
                text = c.get("text") or ""
                lines.append(f"- [{author}] {text}")
            else:
                lines.append(f"- {c}")
    return "\n".join(lines)


def _get_issue_with_dependents(eff_bd: Any, bead_id: str, *, include_comments: bool) -> dict[str, Any]:
    try:
        return eff_bd.get_issue(
            bead_id,
            include_comments=include_comments,
            include_dependents=True,
        )
    except TypeError:
        return eff_bd.get_issue(bead_id, include_comments=include_comments)


def _cmd_beads_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    assignments_by_bead = _fetch_assignments_by_bead(ctx)
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        clean_proj = validate_project_slug(args.project, allow_empty=True) if args.project is not None else ""
        labels_filter = [f"project:{clean_proj}"] if clean_proj else None
        all_issues = bool(args.all) or (args.status == "closed")
        use_reconciled_assignee = bool(args.assignee is not None and assignments_by_bead)
        items = eff_bd.list_issues(
            all_issues=all_issues,
            status=args.status,
            assignee=None if use_reconciled_assignee else args.assignee,
            label=labels_filter,
        )
        if assignments_by_bead:
            items = [_attach_assignment(b, assignments_by_bead) for b in items]
            if use_reconciled_assignee:
                items = [b for b in items if (b.get("owner") or b.get("assignee") or "") == args.assignee]
        _print_output(items, as_json, _format_beads_list)
        return 0


def _cmd_beads_ready(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    assignments_by_bead = _fetch_assignments_by_bead(ctx)
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        clean_proj = validate_project_slug(args.project, allow_empty=True) if args.project is not None else ""
        items = eff_bd.list_ready()
        if clean_proj:
            proj_lbl = f"project:{clean_proj}"
            items = [b for b in items if proj_lbl in (b.get("labels") or ())]
        if assignments_by_bead:
            items = [_attach_assignment(b, assignments_by_bead) for b in items]
        _print_output(items, as_json, _format_beads_list)
        return 0


def _cmd_beads_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    assignments_by_bead = _fetch_assignments_by_bead(ctx)
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        item = _get_issue_with_dependents(eff_bd, args.bead_id, include_comments=True)
        if isinstance(item, dict) and assignments_by_bead:
            item = _attach_assignment(item, assignments_by_bead)
        _print_output(item, as_json, _format_bead_detail)
        return 0


def _cmd_beads_create(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        labels_list = [str(lbl).strip() for lbl in (args.labels or []) if str(lbl).strip()]
        _validate_no_reserved_stage_labels(labels_list, subcommand="create")
        raw_proj = args.project if args.project is not None else os.environ.get("TEAM_PROJECT", "")
        clean_proj = validate_project_slug(raw_proj, allow_empty=True)
        if clean_proj:
            proj_lbl = f"project:{clean_proj}"
            if proj_lbl not in labels_list:
                labels_list.append(proj_lbl)
        created = eff_bd.create_issue(
            title=args.title,
            issue_type=args.issue_type,
            description=args.description,
            priority=args.priority,
            labels=labels_list or None,
            assignee=args.assignee,
            parent_id=args.parent_id,
            actor=actor,
        )
        _print_output(
            created,
            as_json,
            lambda b: f"{b.get('id', '')}\t{b.get('status', '')}\t{b.get('title', '')}",
        )
        return 0


def _extract_issue_project(issue: Any, fallback_labels: Sequence[str] | None = None) -> str:
    labels = issue.get("labels") if isinstance(issue, dict) and "labels" in issue else fallback_labels
    return _extract_project_from_labels(labels or ())


def _cmd_beads_update(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    clean_proj: str | None = None
    if getattr(args, "project", None) is not None:
        clean_proj = validate_project_slug(args.project, allow_empty=True)
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        patch: dict[str, Any] = {}
        if args.title is not None:
            patch["title"] = args.title
        if args.description is not None:
            patch["description"] = args.description
        if args.status is not None:
            patch["status"] = args.status
        if args.assignee is not None:
            patch["assignee"] = args.assignee
        if args.priority is not None:
            patch["priority"] = args.priority
        added_labels = [s.strip() for s in args.add_labels if s.strip()]
        _validate_no_reserved_stage_labels(added_labels, subcommand="update")
        removed_labels = [s.strip() for s in (args.remove_labels or []) if s.strip()]
        current: dict[str, Any] | None = None
        if (args.status is not None or clean_proj is not None) and callable(getattr(eff_bd, "get_issue", None)):
            current = eff_bd.get_issue(args.bead_id, include_comments=False)
        current_labels = current.get("labels") if isinstance(current, dict) else ()
        if args.status is not None:
            for stage_lbl in _collect_stage_labels(current_labels):
                if stage_lbl not in removed_labels:
                    removed_labels.append(stage_lbl)
        if clean_proj is not None:
            target_proj_lbl = f"project:{clean_proj}" if clean_proj else ""
            added_labels = [lbl for lbl in added_labels if not lbl.startswith("project:") or lbl == target_proj_lbl]
            _, proj_add, proj_remove = compute_project_label_patch(current_labels, clean_proj)
            for lbl in proj_add:
                if lbl not in added_labels:
                    added_labels.append(lbl)
            for lbl in proj_remove:
                if lbl not in removed_labels:
                    removed_labels.append(lbl)
        if added_labels:
            patch["add_labels"] = added_labels
        if removed_labels:
            patch["remove_labels"] = removed_labels
        if not patch:
            if clean_proj is not None and isinstance(current, dict):
                _print_output(
                    current,
                    as_json,
                    lambda b: f"{b.get('id', '')}\t{b.get('status', '')}\t{b.get('title', '')}",
                )
                return 0
            raise CliError("At least one update field is required", payload={"error": "empty_update"})
        updated = eff_bd.update_issue(args.bead_id, actor=actor, **patch)
        if args.status is not None:
            _notify_bead_cli_best_effort(
                ctx.cfg,
                hub_client=ctx.hub_client,
                bead_id=args.bead_id,
                bead_project=_extract_issue_project(updated, fallback_labels=current_labels),
                hc_runner=ctx.hc_runner,
                build_text=lambda agent_name: (
                    f"{agent_name} updated bead {args.bead_id} ("
                    + ", ".join(
                        part
                        for part in (
                            f"status={args.status}" if args.status is not None else "",
                            f"labels=+{','.join(added_labels)}" if added_labels else "",
                        )
                        if part
                    )
                    + ")."
                ),
            )
        _print_output(
            updated,
            as_json,
            lambda b: f"{b.get('id', '')}\t{b.get('status', '')}\t{b.get('title', '')}",
        )
        return 0


def _cmd_beads_close(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        closed = eff_bd.close_issue(args.bead_id, reason=args.reason, actor=actor)
        closed_labels = closed.get("labels") if isinstance(closed, dict) and "labels" in closed else None
        _, stripped = _strip_stage_labels(
            eff_bd,
            args.bead_id,
            labels=closed_labels,
            actor=actor,
        )
        if stripped is not None:
            closed = stripped
        reason_suffix = f" {args.reason.strip()}" if args.reason and args.reason.strip() else ""
        _notify_bead_cli_best_effort(
            ctx.cfg,
            hub_client=ctx.hub_client,
            bead_id=args.bead_id,
            bead_project=_extract_issue_project(closed),
            hc_runner=ctx.hc_runner,
            build_text=lambda agent_name: f"{agent_name} closed bead {args.bead_id}.{reason_suffix}",
        )
        _print_output(
            closed,
            as_json,
            lambda b: f"{b.get('id', args.bead_id)}\t{b.get('status', 'closed')}\t{b.get('title', '')}",
        )
        return 0


def move_bead(
    bd_client: Any,
    *,
    bead_id: str,
    column: str,
    actor: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Move a bead to a Board column with the same semantics as the Board Move-to menu."""
    col_slug, col_display = _normalize_move_column(column)
    issue = bd_client.get_issue(bead_id, include_comments=False)
    existing_labels = list(issue.get("labels") or ())

    if col_slug == "done":
        moved = bd_client.close_issue(bead_id, actor=actor)
        closed_labels = moved.get("labels") if isinstance(moved, dict) and "labels" in moved else existing_labels
        _, stripped = _strip_stage_labels(
            bd_client,
            bead_id,
            labels=closed_labels,
            actor=actor,
        )
        if stripped is not None:
            moved = stripped
        return moved, col_display

    if issue.get("status") == "closed":
        bd_client.reopen_issue(bead_id, actor=actor)

    target_label = STAGE_REVIEW if col_slug == "review" else (STAGE_NEEDS_HUMAN if col_slug == "needs-you" else None)
    remove_labels = _collect_stage_labels([*existing_labels, *ALL_STAGE_LABELS], exclude=target_label)
    if "archived" not in remove_labels:
        remove_labels.append("archived")

    patch: dict[str, Any] = {"remove_labels": remove_labels}
    if col_slug == "ready":
        patch["status"] = "open"
    elif col_slug == "in-progress":
        patch["status"] = "in_progress"
    elif col_slug == "review":
        patch["status"] = "in_progress"
        patch["add_labels"] = [STAGE_REVIEW]
    elif col_slug == "needs-you":
        patch["add_labels"] = [STAGE_NEEDS_HUMAN]

    moved = bd_client.update_issue(bead_id, actor=actor, **patch)
    return moved, col_display


def _cmd_beads_move(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        moved, col_display = move_bead(
            eff_bd,
            bead_id=args.bead_id,
            column=args.column,
            actor=actor,
        )
        _notify_bead_cli_best_effort(
            ctx.cfg,
            hub_client=ctx.hub_client,
            bead_id=args.bead_id,
            bead_project=_extract_issue_project(moved),
            hc_runner=ctx.hc_runner,
            build_text=lambda agent_name: f"{agent_name} moved bead {args.bead_id} to {col_display}.",
        )
        _print_output(
            moved,
            as_json,
            lambda b: f"{b.get('id', args.bead_id)}\t{b.get('status', '')}\t{b.get('title', '')}",
        )
        return 0


def _cmd_beads_comment(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        comment_author = (args.author or os.environ.get("TEAM_AGENT_NAME") or "").strip() or None
        commented = eff_bd.add_comment(args.bead_id, args.text, author=comment_author)
        _print_output(commented, as_json, lambda _: f"Commented on {args.bead_id}")
        return 0


def _normalize_dep_type(raw: str | None, *, default: str = "blocks") -> str:
    clean = str(raw or "").strip()
    if not clean:
        return default
    if clean in ("blocked-by", "depends-on"):
        return "blocks"
    return clean


def _raise_dep_route_error(exc: BeadsError) -> None:
    if exc.status_code == 404:
        raise CliError(
            "bd serve returned 404 for dependency route; upgrade bd serve on the hub host "
            "or run 'bd dep ...' on the hub host via hc exec",
            payload={
                "error": "dependency_route_unavailable",
                "status_code": 404,
                "detail": exc.detail,
            },
        ) from exc
    raise exc


def _cmd_beads_dep_add(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    bead_id = str(args.bead_id or "").strip()
    depends_on_id = str(args.depends_on_id or "").strip()
    if not bead_id or not depends_on_id:
        raise CliError("Both bead_id and depends_on_id are required", payload={"error": "invalid_dependency"})
    dep_type = _normalize_dep_type(args.dep_type)
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        try:
            res = eff_bd.add_dependency(
                bead_id,
                depends_on_id,
                dep_type=dep_type,
                actor=actor,
            )
        except BeadsError as exc:
            _raise_dep_route_error(exc)
        _print_output(
            res,
            as_json,
            lambda _: f"Added dependency: {bead_id} --[{dep_type}]--> {depends_on_id}",
        )
        return 0


def _cmd_beads_dep_rm(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    bead_id = str(args.bead_id or "").strip()
    depends_on_id = str(args.depends_on_id or "").strip()
    if not bead_id or not depends_on_id:
        raise CliError("Both bead_id and depends_on_id are required", payload={"error": "invalid_dependency"})
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        try:
            res = eff_bd.remove_dependency(bead_id, depends_on_id, actor=actor)
        except BeadsError as exc:
            _raise_dep_route_error(exc)
        _print_output(
            res,
            as_json,
            lambda r: (
                f"No dependency found: {bead_id} -> {depends_on_id}"
                if isinstance(r, dict) and r.get("removed") is False
                else f"Removed dependency: {bead_id} -> {depends_on_id}"
            ),
        )
        return 0


def _filter_dep_entries(entries: Any, dep_type: str | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in entries or ():
        if not isinstance(raw, dict):
            continue
        if dep_type is not None:
            entry_type = str(raw.get("dependency_type") or raw.get("type") or "").strip()
            if entry_type != dep_type:
                continue
        out.append(raw)
    return out


def _format_dep_list(payload: dict[str, Any], direction: str) -> str:
    deps = payload.get("dependencies") or []
    dependents = payload.get("dependents") or []
    sections: list[str] = []
    if direction in ("both", "down"):
        if deps:
            sections.append(f"Dependencies ({len(deps)}):\n" + "\n".join(_format_dep_line(d) for d in deps))
        elif direction == "down":
            sections.append("(no dependencies)")
    if direction in ("both", "up"):
        if dependents:
            sections.append(f"Dependents ({len(dependents)}):\n" + "\n".join(_format_dep_line(d) for d in dependents))
        elif direction == "up":
            sections.append("(no dependents)")
    if not sections:
        return "(no dependencies or dependents)"
    return "\n\n".join(sections)


def _cmd_beads_dep_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    bead_id = str(args.bead_id or "").strip()
    if not bead_id:
        raise CliError("bead_id is required", payload={"error": "invalid_dependency"})
    direction = str(args.direction or "both")
    dep_type = _normalize_dep_type(args.dep_type, default="") if args.dep_type else None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        issue = _get_issue_with_dependents(eff_bd, bead_id, include_comments=False)
        deps = _filter_dep_entries(issue.get("dependencies"), dep_type) if direction in ("both", "down") else []
        dependents = _filter_dep_entries(issue.get("dependents"), dep_type) if direction in ("both", "up") else []
        payload = {
            "id": bead_id,
            "dependencies": deps,
            "dependents": dependents,
        }
        _print_output(payload, as_json, lambda p: _format_dep_list(p, direction))
        return 0


def _cmd_beads_import_jira(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    actor = os.environ.get("TEAM_AGENT_NAME", "").strip() or None
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        result = import_jira_issues(
            args.source,
            bd_client=eff_bd,
            cfg=ctx.cfg,
            project=args.project,
            machine=args.machine,
            apply=bool(args.apply),
            limit=int(args.limit),
            actor=actor,
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
        )
        _print_output(result, as_json, format_jira_import)
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_beads = subparsers.add_parser("beads", help="Operate the Herdr Board over HTTP (works from any directory)")
    beads_sub = p_beads.add_subparsers(dest="beads_command", required=True)

    p_blist = beads_sub.add_parser("list", help="List beads on the Board")
    p_blist.add_argument("--project", default=None)
    p_blist.add_argument("--status", default=None)
    p_blist.add_argument("--assignee", default=None)
    p_blist.add_argument("--all", action="store_true")
    p_blist.add_argument("--json", action="store_true")
    p_blist.set_defaults(func=_cmd_beads_list)

    p_bready = beads_sub.add_parser("ready", help="List ready (unblocked open) beads")
    p_bready.add_argument("--project", default=None)
    p_bready.add_argument("--json", action="store_true")
    p_bready.set_defaults(func=_cmd_beads_ready)

    p_bshow = beads_sub.add_parser("show", help="Show a bead and its comments")
    p_bshow.add_argument("bead_id")
    p_bshow.add_argument("--json", action="store_true")
    p_bshow.set_defaults(func=_cmd_beads_show)

    p_bcreate = beads_sub.add_parser("create", help="Create a new bead on the Board")
    p_bcreate.add_argument("title")
    p_bcreate.add_argument("--description", default=None)
    p_bcreate.add_argument("--priority", type=int, choices=[0, 1, 2, 3, 4], default=None)
    p_bcreate.add_argument("--type", dest="issue_type", choices=["task", "bug", "feature", "epic"], default="task")
    p_bcreate.add_argument("--assignee", default=None)
    p_bcreate.add_argument("--project", default=None)
    p_bcreate.add_argument("--label", action="append", dest="labels", default=[])
    p_bcreate.add_argument("--parent", dest="parent_id", default=None)
    p_bcreate.add_argument("--json", action="store_true")
    p_bcreate.set_defaults(func=_cmd_beads_create)

    p_bupdate = beads_sub.add_parser("update", help="Update fields or labels on a bead")
    p_bupdate.add_argument("bead_id")
    p_bupdate.add_argument("--title", default=None)
    p_bupdate.add_argument("--description", default=None)
    p_bupdate.add_argument("--status", choices=["open", "in_progress", "blocked", "closed"], default=None)
    p_bupdate.add_argument("--assignee", default=None)
    p_bupdate.add_argument("--priority", type=int, choices=[0, 1, 2, 3, 4], default=None)
    p_bupdate.add_argument("--project", default=None)
    p_bupdate.add_argument("--add-label", action="append", dest="add_labels", default=[])
    p_bupdate.add_argument("--remove-label", action="append", dest="remove_labels", default=[])
    p_bupdate.add_argument("--json", action="store_true")
    p_bupdate.set_defaults(func=_cmd_beads_update)

    p_bclose = beads_sub.add_parser("close", help="Close a bead")
    p_bclose.add_argument("bead_id")
    p_bclose.add_argument("--reason", default=None)
    p_bclose.add_argument("--json", action="store_true")
    p_bclose.set_defaults(func=_cmd_beads_close)

    p_bmove = beads_sub.add_parser("move", help="Move a bead to a Board column")
    p_bmove.add_argument("bead_id")
    p_bmove.add_argument(
        "column",
        help="Target column: ready, in-progress, review, needs-you, or done",
    )
    p_bmove.add_argument("--json", action="store_true")
    p_bmove.set_defaults(func=_cmd_beads_move)

    p_bcomment = beads_sub.add_parser("comment", help="Add a comment to a bead")
    p_bcomment.add_argument("bead_id")
    p_bcomment.add_argument("text")
    p_bcomment.add_argument("--author", default=None)
    p_bcomment.add_argument("--json", action="store_true")
    p_bcomment.set_defaults(func=_cmd_beads_comment)

    p_bdep = beads_sub.add_parser("dep", help="Manage bead dependencies")
    bdep_sub = p_bdep.add_subparsers(dest="beads_dep_command", required=True)

    p_bdep_add = bdep_sub.add_parser("add", help="Add a dependency (bead_id depends on depends_on_id)")
    p_bdep_add.add_argument("bead_id")
    p_bdep_add.add_argument("depends_on_id")
    p_bdep_add.add_argument("-t", "--type", dest="dep_type", default="blocks")
    p_bdep_add.add_argument("--json", action="store_true")
    p_bdep_add.set_defaults(func=_cmd_beads_dep_add)

    p_bdep_rm = bdep_sub.add_parser("rm", aliases=["remove"], help="Remove a dependency")
    p_bdep_rm.add_argument("bead_id")
    p_bdep_rm.add_argument("depends_on_id")
    p_bdep_rm.add_argument("--json", action="store_true")
    p_bdep_rm.set_defaults(func=_cmd_beads_dep_rm)

    p_bdep_list = bdep_sub.add_parser("list", help="List dependencies and dependents of a bead")
    p_bdep_list.add_argument("bead_id")
    p_bdep_list.add_argument("--direction", choices=["down", "up", "both"], default="both")
    p_bdep_list.add_argument("-t", "--type", dest="dep_type", default=None)
    p_bdep_list.add_argument("--json", action="store_true")
    p_bdep_list.set_defaults(func=_cmd_beads_dep_list)

    p_bimport = beads_sub.add_parser("import-jira", help="Import beads from Jira issues via twg (dry-run by default)")
    p_bimport.add_argument("source", help="Jira issue key (e.g. PROJ-123) or JQL query")
    p_bimport.add_argument("--project", default=None)
    p_bimport.add_argument(
        "--machine", default=None, help="Machine to run twg on (defaults to local, else hub_machine)"
    )
    p_bimport.add_argument("--apply", action="store_true", help="Create beads (default is dry-run preview)")
    p_bimport.add_argument("--limit", type=int, default=50, help="Maximum issues to fetch for JQL queries")
    p_bimport.add_argument("--json", action="store_true")
    p_bimport.set_defaults(func=_cmd_beads_import_jira)
