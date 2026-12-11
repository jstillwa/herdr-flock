"""Import Jira issues into Herdr beads via the `twg` CLI."""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

from herdr_team.config import TeamConfig
from herdr_team.core.errors import CliError
from herdr_team.core.stage_labels import is_reserved_stage_label
from herdr_team.herdr import HcRunner, HerdrError, default_hc_runner, hc_exec
from herdr_team.identity import discover_identity_context, is_canonical_machine
from herdr_team.teams import validate_project_slug

JIRA_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")
_TWG_FIELDS = "summary,description,issuetype,priority,status,labels"
_MAX_QUERY_PAGES = 20

_TYPE_MAP: dict[str, str] = {
    "bug": "bug",
    "defect": "bug",
    "epic": "epic",
    "story": "feature",
    "user story": "feature",
    "feature": "feature",
    "new feature": "feature",
}

_PRIORITY_MAP: dict[str, int] = {
    "highest": 0,
    "critical": 0,
    "blocker": 0,
    "p0": 0,
    "high": 1,
    "major": 1,
    "p1": 1,
    "medium": 2,
    "normal": 2,
    "p2": 2,
    "low": 3,
    "minor": 3,
    "p3": 3,
    "lowest": 4,
    "trivial": 4,
    "p4": 4,
}


def is_jira_key(source: str) -> bool:
    """Return True if `source` looks like a single Jira issue key (e.g. PROJ-123)."""
    return bool(JIRA_KEY_RE.fullmatch((source or "").strip()))


def _render_adf_inline(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    ntype = str(node.get("type") or "")
    if ntype == "text":
        text = str(node.get("text") or "")
        marks = node.get("marks") if isinstance(node.get("marks"), list) else []
        href = ""
        is_code = False
        for mark in marks:
            if not isinstance(mark, dict):
                continue
            mtype = str(mark.get("type") or "")
            if mtype == "link":
                attrs = mark.get("attrs") if isinstance(mark.get("attrs"), dict) else {}
                href = str(attrs.get("href") or "").strip()
            elif mtype == "code":
                is_code = True
        if is_code and text and "`" not in text:
            text = f"`{text}`"
        if href and text and href != text and href not in text:
            return f"[{text}]({href})"
        return text or href
    if ntype == "hardBreak":
        return "\n"
    if ntype in ("inlineCard", "blockCard"):
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        return str(attrs.get("url") or "").strip()
    if ntype == "mention":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        return str(attrs.get("text") or attrs.get("id") or "").strip()
    if ntype == "emoji":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        return str(attrs.get("text") or attrs.get("shortName") or "").strip()
    content = node.get("content")
    if isinstance(content, list):
        return "".join(_render_adf_inline(child) for child in content)
    return str(node.get("text") or "")


def _render_adf_list(items: list[Any], *, ordered: bool, indent: int) -> str:
    lines: list[str] = []
    prefix_pad = "  " * indent
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        marker = f"{idx}. " if ordered else "- "
        children = item.get("content") if isinstance(item.get("content"), list) else []
        rendered_parts: list[str] = []
        nested_parts: list[str] = []
        for child in children:
            if not isinstance(child, dict):
                continue
            ctype = str(child.get("type") or "")
            if ctype in ("bulletList", "orderedList"):
                nested = _render_adf_list(
                    child.get("content") or [],
                    ordered=(ctype == "orderedList"),
                    indent=indent + 1,
                )
                if nested:
                    nested_parts.append(nested)
            else:
                block = _render_adf_block(child, indent=indent)
                if block:
                    rendered_parts.append(block)
        first = " ".join(part.replace("\n", " ") for part in rendered_parts).strip()
        if first or not nested_parts:
            lines.append(f"{prefix_pad}{marker}{first}".rstrip())
        lines.extend(nested_parts)
    return "\n".join(lines)


def _render_adf_block(node: Any, *, indent: int = 0) -> str:
    if isinstance(node, str):
        return node.strip()
    if not isinstance(node, dict):
        return ""
    ntype = str(node.get("type") or "")
    content = node.get("content") if isinstance(node.get("content"), list) else []

    if ntype == "doc":
        blocks = [_render_adf_block(child, indent=indent) for child in content]
        return "\n\n".join(b for b in blocks if b)
    if ntype == "paragraph":
        return "".join(_render_adf_inline(child) for child in content).strip()
    if ntype == "heading":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        level = max(1, min(6, int(attrs.get("level") or 1)))
        text = "".join(_render_adf_inline(child) for child in content).strip()
        return f"{'#' * level} {text}".strip() if text else ""
    if ntype in ("bulletList", "orderedList"):
        return _render_adf_list(content, ordered=(ntype == "orderedList"), indent=indent)
    if ntype == "codeBlock":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        lang = str(attrs.get("language") or "").strip()
        code = "".join(str(c.get("text") or "") if isinstance(c, dict) else str(c) for c in content).strip("\n")
        return f"```{lang}\n{code}\n```" if code else ""
    if ntype == "blockquote":
        inner = "\n\n".join(b for b in (_render_adf_block(c, indent=indent) for c in content) if b)
        return "\n".join(f"> {line}" if line else ">" for line in inner.splitlines())
    if ntype == "rule":
        return "---"
    if ntype == "table":
        rows: list[str] = []
        for row in content:
            if not isinstance(row, dict):
                continue
            cells = row.get("content") if isinstance(row.get("content"), list) else []
            cell_texts = [
                " ".join(
                    b.replace("\n", " ")
                    for b in (_render_adf_block(c, indent=0) for c in (cell.get("content") or []))
                    if b
                ).strip()
                for cell in cells
                if isinstance(cell, dict)
            ]
            if any(cell_texts):
                rows.append(" | ".join(cell_texts))
        return "\n".join(rows)
    if content:
        blocks = [_render_adf_block(child, indent=indent) for child in content]
        return "\n\n".join(b for b in blocks if b)
    return _render_adf_inline(node).strip()


def render_jira_description(raw_desc: Any, *, url: str = "") -> str | None:
    """Convert Jira ADF or string description plus browse URL into bead description text."""
    body = ""
    if isinstance(raw_desc, str):
        body = raw_desc.strip()
    elif isinstance(raw_desc, dict):
        body = _render_adf_block(raw_desc).strip()
    clean_url = str(url or "").strip()
    parts = [p for p in (body, f"Jira: {clean_url}" if clean_url else "") if p]
    return "\n\n".join(parts) if parts else None


def map_issue_type(raw_type: Any) -> str:
    """Map a Jira issuetype object or name to a Herdr bead type."""
    name = raw_type.get("name") if isinstance(raw_type, dict) else raw_type
    clean = " ".join(str(name or "").strip().lower().split())
    return _TYPE_MAP.get(clean, "task")


def map_priority(raw_priority: Any) -> int | None:
    """Map a Jira priority object or name to a Herdr bead priority (0..4)."""
    name = raw_priority.get("name") if isinstance(raw_priority, dict) else raw_priority
    clean = " ".join(str(name or "").strip().lower().split())
    if not clean:
        return None
    return _PRIORITY_MAP.get(clean)


def map_jira_issue(issue: dict[str, Any], *, project: str = "") -> dict[str, Any]:
    """Map a `twg` Jira work item JSON dict into bead creation parameters."""
    fields = issue.get("fields") if isinstance(issue.get("fields"), dict) else issue
    key = str(issue.get("key") or fields.get("key") or "").strip().upper()
    if not key:
        raise CliError(
            "Jira work item returned by twg is missing 'key'",
            payload={"error": "invalid_jira_issue", "issue": issue},
        )
    summary = str(fields.get("summary") or issue.get("summary") or "").strip()
    title = summary or key
    raw_type = fields.get("issuetype") or fields.get("issueType") or issue.get("issuetype") or issue.get("issueType")
    issue_type = map_issue_type(raw_type)
    raw_prio = fields.get("priority") or issue.get("priority")
    priority = map_priority(raw_prio)
    url = str(issue.get("url") or fields.get("url") or "").strip()
    raw_desc = fields.get("description") if "description" in fields else issue.get("description")
    description = render_jira_description(raw_desc, url=url)

    raw_labels = fields.get("labels") if isinstance(fields.get("labels"), list) else issue.get("labels")
    labels: list[str] = []
    seen: set[str] = set()
    for raw_lbl in raw_labels or ():
        lbl = str(raw_lbl or "").strip()
        if not lbl or is_reserved_stage_label(lbl) or lbl in seen:
            continue
        seen.add(lbl)
        labels.append(lbl)

    jira_label = f"jira:{key}"
    if jira_label not in seen:
        seen.add(jira_label)
        labels.append(jira_label)
    if project:
        proj_label = f"project:{project}"
        if proj_label not in seen:
            seen.add(proj_label)
            labels.append(proj_label)

    return {
        "key": key,
        "jira_label": jira_label,
        "title": title,
        "issue_type": issue_type,
        "priority": priority,
        "description": description,
        "labels": labels,
        "url": url,
    }


def _resolve_twg_runner_target(
    cfg: TeamConfig,
    machine: str | None,
    *,
    twg_bin: str | None = None,
    hc_runner: HcRunner | None = None,
) -> tuple[str, str | None]:
    """Return ('local', bin_path) or (remote_machine_alias, None) for running `twg`."""
    explicit = (machine or "").strip()
    if explicit:
        if explicit == "local":
            resolved = twg_bin or shutil.which("twg")
            if not resolved:
                raise CliError(
                    "twg CLI was not found on local PATH; install twg or omit --machine / pass a remote --machine",
                    payload={"error": "twg_not_found", "machine": "local"},
                )
            return "local", resolved
        routed = (
            discover_identity_context(hc_runner=hc_runner).route_for_machine(explicit)
            if is_canonical_machine(explicit)
            else explicit
        )
        return routed, None

    resolved = twg_bin or shutil.which("twg")
    if resolved:
        return "local", resolved

    fallback = (cfg.hub_machine or cfg.default_machine or "").strip()
    if fallback and fallback != "local":
        routed = (
            discover_identity_context(hc_runner=hc_runner).route_for_machine(fallback)
            if is_canonical_machine(fallback)
            else fallback
        )
        return routed, None

    raise CliError(
        "twg CLI was not found on local PATH and no remote hub_machine/default_machine is configured; "
        "install twg or pass --machine <host>",
        payload={"error": "twg_not_found"},
    )


def _run_twg_json(
    twg_args: list[str],
    *,
    cfg: TeamConfig,
    machine: str | None,
    twg_bin: str | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[dict[str, Any], str]:
    target, local_bin = _resolve_twg_runner_target(
        cfg,
        machine,
        twg_bin=twg_bin,
        hc_runner=hc_runner,
    )
    runner_label = "local" if target == "local" else f"hc:{target}"
    try:
        if target == "local":
            argv = [local_bin or "twg", *twg_args]
            proc = (cmd_runner or default_hc_runner)(argv, input_text=None, cwd=None)
        else:
            argv = ["twg", *twg_args]
            proc = hc_exec(argv, on=target, runner=hc_runner or cmd_runner)
    except HerdrError as exc:
        raise CliError(
            f"twg execution failed on {runner_label}: {exc}",
            payload={"error": exc.kind or "twg_error", "runner": runner_label, "detail": str(exc)},
        ) from exc

    rc = int(getattr(proc, "returncode", 1))
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")

    parsed: Any = None
    for raw in (stdout.strip(), stderr.strip()):
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                break
            except ValueError:
                pass

    if isinstance(parsed, dict) and parsed.get("ok") is False:
        err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
        code = str(err.get("code") or "twg_error")
        detail = str(err.get("message") or stderr.strip() or stdout.strip() or f"exit {rc}")
        raise CliError(
            f"twg failed ({code}): {detail}",
            payload={"error": "twg_error", "twg_code": code, "runner": runner_label, "detail": detail},
        )

    if rc != 0:
        detail = stderr.strip() or stdout.strip() or f"exit {rc}"
        raise CliError(
            f"twg failed on {runner_label} (exit {rc}): {detail}",
            payload={"error": "twg_error", "returncode": rc, "runner": runner_label, "detail": detail},
        )

    if not isinstance(parsed, dict):
        raise CliError(
            f"Malformed JSON output from twg on {runner_label}",
            payload={"error": "invalid_twg_json", "runner": runner_label, "stdout": stdout[:400]},
        )
    return parsed, runner_label


def fetch_jira_issues(
    source: str,
    *,
    cfg: TeamConfig,
    machine: str | None = None,
    limit: int = 50,
    twg_bin: str | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[list[dict[str, Any]], str, str]:
    """Fetch Jira issues by single issue key or JQL using `twg`."""
    clean_source = (source or "").strip()
    if not clean_source:
        raise CliError("Jira issue key or JQL query is required", payload={"error": "empty_jira_source"})
    if limit < 1:
        raise CliError("--limit must be >= 1", payload={"error": "invalid_limit", "limit": limit})

    if is_jira_key(clean_source):
        key = clean_source.upper()
        payload, runner_label = _run_twg_json(
            [
                "jira",
                "workitem",
                "get",
                key,
                "--fields",
                _TWG_FIELDS,
                "-o",
                "json",
                "--output-summary",
                "none",
            ],
            cfg=cfg,
            machine=machine,
            twg_bin=twg_bin,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
        )
        raw_items = payload.get("data")
        if isinstance(raw_items, dict) and isinstance(raw_items.get("issues"), list):
            items = [x for x in raw_items["issues"] if isinstance(x, dict)]
        elif isinstance(raw_items, list):
            items = [x for x in raw_items if isinstance(x, dict)]
        elif isinstance(raw_items, dict):
            items = [raw_items]
        else:
            items = []
        return items, "key", runner_label

    collected: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    runner_label = ""
    for _ in range(_MAX_QUERY_PAGES):
        remaining = limit - len(collected)
        if remaining <= 0:
            break
        args = [
            "jira",
            "workitem",
            "query",
            "--jql",
            clean_source,
            "--fields",
            _TWG_FIELDS,
            "--first",
            str(remaining),
            "-o",
            "json",
            "--output-summary",
            "none",
        ]
        if cursor:
            args.extend(["--after", cursor])
        payload, runner_label = _run_twg_json(
            args,
            cfg=cfg,
            machine=machine,
            twg_bin=twg_bin,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
        )
        data = payload.get("data")
        batch = data.get("issues") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(batch, list) or not batch:
            break
        for item in batch:
            if isinstance(item, dict):
                collected.append(item)
                if len(collected) >= limit:
                    break
        page_info = payload.get("pageInfo") if isinstance(payload.get("pageInfo"), dict) else {}
        next_cursor = str(page_info.get("nextCursor") or "").strip()
        if not page_info.get("hasNextPage") or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return collected, "jql", runner_label


def _index_existing_jira_beads(bd_client: Any) -> dict[str, str]:
    """Map normalized `jira:<KEY>` labels on existing beads to their bead IDs."""
    existing: dict[str, str] = {}
    issues = bd_client.list_issues(all_issues=True)
    for bead in issues or ():
        if not isinstance(bead, dict):
            continue
        bid = str(bead.get("id") or "").strip()
        if not bid:
            continue
        for raw_lbl in bead.get("labels") or ():
            lbl = str(raw_lbl or "").strip()
            if lbl.lower().startswith("jira:"):
                norm = f"jira:{lbl[5:].strip().upper()}"
                existing.setdefault(norm, bid)
    return existing


def import_jira_issues(
    source: str,
    *,
    bd_client: Any,
    cfg: TeamConfig,
    project: str | None = None,
    machine: str | None = None,
    apply: bool = False,
    limit: int = 50,
    actor: str | None = None,
    twg_bin: str | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Fetch Jira issues via `twg`, dedupe by `jira:<KEY>`, and preview or create beads."""
    raw_proj = project if project is not None else os.environ.get("TEAM_PROJECT", "")
    clean_proj = validate_project_slug(raw_proj, allow_empty=True)

    raw_issues, mode, runner_label = fetch_jira_issues(
        source,
        cfg=cfg,
        machine=machine,
        limit=limit,
        twg_bin=twg_bin,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
    )
    existing_by_label = _index_existing_jira_beads(bd_client)
    seen_in_batch: set[str] = set()
    eff_actor = (actor or os.environ.get("TEAM_AGENT_NAME") or "").strip() or None

    items: list[dict[str, Any]] = []
    created_count = 0
    would_create_count = 0
    skipped_count = 0

    for raw in raw_issues:
        mapped = map_jira_issue(raw, project=clean_proj)
        jira_label = mapped["jira_label"]

        if jira_label in existing_by_label or jira_label in seen_in_batch:
            skipped_count += 1
            items.append(
                {
                    "key": mapped["key"],
                    "action": "skipped",
                    "reason": "duplicate",
                    "existing_bead_id": existing_by_label.get(jira_label),
                    "title": mapped["title"],
                    "issue_type": mapped["issue_type"],
                    "priority": mapped["priority"],
                    "labels": mapped["labels"],
                    "bead_id": existing_by_label.get(jira_label),
                }
            )
            continue

        seen_in_batch.add(jira_label)
        if not apply:
            would_create_count += 1
            items.append(
                {
                    "key": mapped["key"],
                    "action": "would_create",
                    "title": mapped["title"],
                    "issue_type": mapped["issue_type"],
                    "priority": mapped["priority"],
                    "description": mapped["description"],
                    "labels": mapped["labels"],
                    "url": mapped["url"],
                    "bead_id": None,
                }
            )
            continue

        created = bd_client.create_issue(
            title=mapped["title"],
            issue_type=mapped["issue_type"],
            description=mapped["description"],
            priority=mapped["priority"],
            labels=mapped["labels"],
            actor=eff_actor,
        )
        new_id = str(created.get("id") or "").strip() if isinstance(created, dict) else ""
        if new_id:
            existing_by_label[jira_label] = new_id
        created_count += 1
        items.append(
            {
                "key": mapped["key"],
                "action": "created",
                "title": mapped["title"],
                "issue_type": mapped["issue_type"],
                "priority": mapped["priority"],
                "labels": mapped["labels"],
                "url": mapped["url"],
                "bead_id": new_id or None,
            }
        )

    return {
        "dry_run": not apply,
        "source": (source or "").strip(),
        "mode": mode,
        "runner": runner_label,
        "project": clean_proj or None,
        "fetched": len(raw_issues),
        "created_count": created_count,
        "would_create_count": would_create_count,
        "skipped_count": skipped_count,
        "items": items,
    }


def format_jira_import(result: dict[str, Any]) -> str:
    """Format an import result dict for human-readable CLI output."""
    dry_run = bool(result.get("dry_run"))
    fetched = int(result.get("fetched") or 0)
    skipped = int(result.get("skipped_count") or 0)
    if dry_run:
        would = int(result.get("would_create_count") or 0)
        header = f"[DRY RUN] Jira import ({fetched} fetched: {would} would create, {skipped} skipped)"
    else:
        created = int(result.get("created_count") or 0)
        header = f"Jira import ({fetched} fetched: {created} created, {skipped} skipped)"

    lines = [header]
    for item in result.get("items") or ():
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "")
        key = str(item.get("key") or "")
        title = str(item.get("title") or "")
        itype = str(item.get("issue_type") or "task")
        prio = item.get("priority")
        prio_str = f"P{prio}" if prio is not None else "P-"
        if action == "skipped":
            existing_id = item.get("existing_bead_id") or "-"
            lines.append(f"SKIP\t{key} -> {existing_id}\t(duplicate jira:{key})\t{title}")
        elif action == "created":
            bid = item.get("bead_id") or "-"
            lines.append(f"CREATED\t{key} -> {bid}\t[{itype} {prio_str}]\t{title}")
        else:
            lbls = ",".join(item.get("labels") or ())
            lines.append(f"CREATE\t{key}\t[{itype} {prio_str}]\t{title}\t({lbls})")

    if dry_run and int(result.get("would_create_count") or 0) > 0:
        lines.append("Pass --apply to create these beads.")
    return "\n".join(lines)
