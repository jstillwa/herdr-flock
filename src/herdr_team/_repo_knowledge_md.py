"""Markdown parsing, in-place section rewriting, contradiction detection, and PROJECT_AGENTS.md indexing."""

from __future__ import annotations

import difflib
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from herdr_team.core.errors import CliError

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def validate_repo_knowledge_path(raw_path: Any) -> str:
    """Validate and normalize a target doc path strictly under `.agent/project/`."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise CliError(
            "Repo knowledge frontmatter must specify a non-empty 'path' under .agent/project/",
            payload={"error": "invalid_repo_knowledge_path", "path": str(raw_path or "")},
            exit_code=2,
        )
    candidate = raw_path.strip()
    if (
        "\\" in candidate
        or candidate.startswith(("/", "~"))
        or candidate.endswith("/")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate)
    ):
        raise CliError(
            f"Repo knowledge path must be a relative path under .agent/project/: '{candidate}'",
            payload={"error": "invalid_repo_knowledge_path", "path": candidate},
            exit_code=2,
        )
    parts = candidate.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise CliError(
            f"Repo knowledge path must not contain traversal or empty segments: '{candidate}'",
            payload={"error": "invalid_repo_knowledge_path", "path": candidate},
            exit_code=2,
        )
    norm = PurePosixPath(*parts).as_posix()
    norm_parts = norm.split("/")
    if len(norm_parts) < 3 or norm_parts[0] != ".agent" or norm_parts[1] != "project":
        raise CliError(
            f"Repo knowledge path must be under .agent/project/: '{candidate}'",
            payload={"error": "invalid_repo_knowledge_path", "path": candidate},
            exit_code=2,
        )
    return norm


def read_repo_knowledge_source(raw_source: str) -> str:
    """Read `--repo-knowledge <file|->` markdown content from stdin or file path."""
    if raw_source == "-":
        return sys.stdin.read()
    path = Path(raw_source).expanduser()
    if not path.exists():
        raise CliError(
            f"Repo knowledge file not found: {path}",
            payload={"error": "file_not_found", "path": str(path)},
            exit_code=2,
        )
    if not path.is_file():
        raise CliError(
            f"Repo knowledge path is not a file: {path}",
            payload={"error": "not_a_file", "path": str(path)},
            exit_code=2,
        )
    return path.read_text(encoding="utf-8")


def _clean_single_line(text: str, *, max_len: int) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) > max_len:
        return cleaned[: max(1, max_len - 3)].rstrip() + "..."
    return cleaned


def _parse_markdown_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    fence_char = ""
    for idx, line in enumerate(lines):
        fence_m = _FENCE_RE.match(line)
        if fence_m:
            tok = fence_m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = tok[0]
            elif tok[0] == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if m:
            headings.append((idx, len(m.group(1)), m.group(2).strip()))
    return headings


def _derive_summary_and_purpose(
    *,
    path: str,
    section: str,
    raw_summary: str,
    raw_purpose: str,
    body: str,
) -> tuple[str, str]:
    body_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    first_heading = ""
    first_content = ""
    for ln in body_lines:
        hm = _HEADING_RE.match(ln)
        if hm:
            if not first_heading:
                first_heading = hm.group(2).strip()
            continue
        if not first_content and ln != "---":
            stripped = re.sub(r"^(?:[-*]|\d+\.)\s+", "", ln).strip()
            stripped = stripped.replace("**", "").replace("`", "")
            first_content = stripped

    if raw_summary:
        summary = _clean_single_line(raw_summary, max_len=72)
    elif section:
        summary = _clean_single_line(f"update {section}", max_len=72)
    elif first_heading:
        summary = _clean_single_line(f"update {first_heading}", max_len=72)
    else:
        summary = _clean_single_line(f"update {PurePosixPath(path).stem}", max_len=72)

    if raw_purpose:
        purpose_raw = raw_purpose
    elif first_content:
        purpose_raw = first_content
    else:
        purpose_raw = summary
    purpose = _clean_single_line(purpose_raw.replace("|", "/"), max_len=160)
    return summary, purpose


def parse_repo_knowledge_markdown(text: str, source_path: str | None = None) -> dict[str, Any]:
    """Parse `--repo-knowledge` markdown with YAML frontmatter into a validated spec."""
    origin = str(source_path) if source_path is not None else "<repo-knowledge>"
    normalized = str(text or "").replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise CliError(
            f"{origin}: repo knowledge markdown must start with YAML frontmatter ('---') specifying 'path'",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        )
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            raw_yaml = normalized[4:-4]
            body = ""
        else:
            raise CliError(
                f"{origin}: missing closing '---' for YAML frontmatter",
                payload={"error": "invalid_repo_knowledge_format"},
                exit_code=2,
            )
    else:
        raw_yaml = normalized[4:end_idx]
        body = normalized[end_idx + 5 :].strip()

    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise CliError(
            f"{origin}: invalid YAML frontmatter: {exc}",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        ) from exc
    if not isinstance(loaded, dict):
        raise CliError(
            f"{origin}: frontmatter must be a YAML mapping",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        )

    raw_path = None
    for key in ("path", "doc", "target", "file"):
        if key in loaded and loaded[key] is not None:
            raw_path = loaded[key]
            break
    clean_path = validate_repo_knowledge_path(raw_path)

    raw_section = loaded.get("section")
    if raw_section is not None and not isinstance(raw_section, str):
        raise CliError(
            f"{origin}: frontmatter 'section' must be a string",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        )
    clean_section = re.sub(r"^#{1,6}\s+", "", str(raw_section or "").strip()).strip()

    raw_summary = loaded.get("summary")
    if raw_summary is not None and not isinstance(raw_summary, str):
        raise CliError(
            f"{origin}: frontmatter 'summary' must be a string",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        )

    raw_purpose = loaded.get("purpose")
    if raw_purpose is not None and not isinstance(raw_purpose, str):
        raise CliError(
            f"{origin}: frontmatter 'purpose' must be a string",
            payload={"error": "invalid_repo_knowledge_format"},
            exit_code=2,
        )

    if not body:
        raise CliError(
            f"{origin}: repo knowledge markdown body must be non-empty",
            payload={"error": "empty_repo_knowledge_body"},
            exit_code=2,
        )

    summary, purpose = _derive_summary_and_purpose(
        path=clean_path,
        section=clean_section,
        raw_summary=str(raw_summary or "").strip(),
        raw_purpose=str(raw_purpose or "").strip(),
        body=body,
    )
    return {
        "path": clean_path,
        "section": clean_section,
        "summary": summary,
        "purpose": purpose,
        "markdown": body,
    }


def _strip_leading_matching_heading(lines: list[str], target_title: str) -> list[str]:
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines):
        m = _HEADING_RE.match(lines[idx])
        if m and m.group(2).strip().lower() == target_title.strip().lower():
            rest = lines[idx + 1 :]
            while rest and not rest[0].strip():
                rest = rest[1:]
            return rest
    return lines


def _trim_outer_blank_lines(lines: list[str]) -> list[str]:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _replace_section_in_lines(
    existing_lines: list[str],
    heading_title: str,
    content_lines: list[str],
    *,
    preferred_level: int = 2,
) -> list[str]:
    headings = _parse_markdown_headings(existing_lines)
    trimmed_content = _trim_outer_blank_lines(content_lines)
    target_lower = heading_title.strip().lower()

    match_pos: int | None = None
    for pos, (_, _, title) in enumerate(headings):
        if title.strip().lower() == target_lower:
            match_pos = pos
            break

    if match_pos is None:
        base = list(existing_lines)
        while base and not base[-1].strip():
            base.pop()
        if base:
            base.append("")
        base.append(f"{'#' * max(1, min(6, preferred_level))} {heading_title}")
        if trimmed_content:
            base.append("")
            base.extend(trimmed_content)
        return base

    start_idx, start_lvl, _ = headings[match_pos]
    end_idx = len(existing_lines)
    for next_idx, next_lvl, _ in headings[match_pos + 1 :]:
        if next_lvl <= start_lvl:
            end_idx = next_idx
            break

    tail_idx = end_idx
    if end_idx < len(existing_lines):
        probe = end_idx - 1
        while probe > start_idx and not existing_lines[probe].strip():
            probe -= 1
        if probe > start_idx and existing_lines[probe].strip() == "---":
            tail_idx = probe

    replacement: list[str] = [existing_lines[start_idx]]
    if trimmed_content:
        replacement.append("")
        replacement.extend(trimmed_content)
    if tail_idx < len(existing_lines):
        replacement.append("")

    return [*existing_lines[:start_idx], *replacement, *existing_lines[tail_idx:]]


def apply_knowledge_rewrite(
    existing_text: str | None,
    *,
    body: str,
    section: str = "",
    target_path: str = "",
) -> str:
    """Apply a current-truth rewrite to a target markdown doc (in-place section or full doc)."""
    body_lines = _trim_outer_blank_lines(body.replace("\r\n", "\n").splitlines())
    if existing_text is None:
        if section:
            first_non_empty = body_lines[0] if body_lines else ""
            hm = _HEADING_RE.match(first_non_empty)
            if hm and (len(hm.group(1)) == 1 or hm.group(2).strip().lower() == section.strip().lower()):
                return "\n".join(body_lines) + "\n"
            stem = PurePosixPath(target_path).stem if target_path else section
            title_text = stem.replace("-", " ").strip() or section
            return f"# {title_text}\n\n## {section}\n\n" + "\n".join(body_lines) + "\n"
        return "\n".join(body_lines) + "\n"

    existing_lines = existing_text.replace("\r\n", "\n").splitlines()
    if section:
        content_lines = _strip_leading_matching_heading(body_lines, section)
        out_lines = _replace_section_in_lines(existing_lines, section, content_lines)
        return "\n".join(_trim_outer_blank_lines(out_lines)) + "\n"

    body_headings = _parse_markdown_headings(body_lines)
    existing_headings = _parse_markdown_headings(existing_lines)
    if body_headings and existing_headings:
        min_lvl = min(lvl for _, lvl, _ in body_headings)
        if min_lvl >= 2 and body_headings[0][0] == 0:
            top_sections = [h for h in body_headings if h[1] == min_lvl]
            cur_lines = existing_lines
            for idx, (h_line_idx, h_lvl, h_title) in enumerate(top_sections):
                next_line_idx = top_sections[idx + 1][0] if idx + 1 < len(top_sections) else len(body_lines)
                sec_content = body_lines[h_line_idx + 1 : next_line_idx]
                cur_lines = _replace_section_in_lines(
                    cur_lines,
                    h_title,
                    sec_content,
                    preferred_level=h_lvl,
                )
            return "\n".join(_trim_outer_blank_lines(cur_lines)) + "\n"

    return "\n".join(body_lines) + "\n"


def detect_contradiction(old_text: str | None, new_text: str) -> tuple[bool, list[str], list[str]]:
    """Return `(is_contradiction, removed_or_modified_lines, added_lines)`."""
    if old_text is None:
        added = [ln for ln in new_text.replace("\r\n", "\n").splitlines() if ln.strip()]
        return False, [], added
    old_lines = [ln.rstrip("\r") for ln in old_text.replace("\r\n", "\n").splitlines()]
    new_lines = [ln.rstrip("\r") for ln in new_text.replace("\r\n", "\n").splitlines()]
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    removed_or_modified: list[str] = []
    added: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed_or_modified.extend(old_lines[i1:i2])
        if tag in ("replace", "insert"):
            added.extend(new_lines[j1:j2])
    return bool(removed_or_modified), removed_or_modified, added


def _classify_index_target(doc_path: str, purpose: str) -> tuple[str, str, str]:
    clean_purpose = _clean_single_line(purpose.replace("|", "/"), max_len=160) or "Project documentation"
    if doc_path.startswith(".agent/project/REF/"):
        rel = doc_path[len(".agent/project/REF/") :]
        return ("Reference Documents (Project)", "reference documents", f"| `{rel}` | {clean_purpose} |")
    if doc_path.startswith(".agent/project/STD/"):
        rel = doc_path[len(".agent/project/STD/") :]
        return ("Standards Documents (Project)", "standards documents", f"| `{rel}` | {clean_purpose} |")
    if doc_path.startswith(".agent/project/PROC"):
        return ("Procedure Documents (Project)", "procedure documents", f"| `{doc_path}` | {clean_purpose} |")
    return ("Reference Documents (Project)", "reference documents", f"| `{doc_path}` | {clean_purpose} |")


def update_project_agents_index(
    existing_index: str | None,
    *,
    doc_path: str,
    purpose: str,
) -> tuple[str, bool]:
    """Insert an index row into `PROJECT_AGENTS.md` for a new `.agent/project/` doc."""
    section_title, section_needle, row_line = _classify_index_target(doc_path, purpose)
    if existing_index is None:
        content = (
            "# Project-Specific Agent Instructions\n\n"
            f"## {section_title}\n\n"
            "| Document | Purpose |\n"
            "| --- | --- |\n"
            f"{row_line}\n"
        )
        return content, True

    normalized = existing_index.replace("\r\n", "\n")
    file_name = PurePosixPath(doc_path).name
    if f"`{doc_path}`" in normalized or f"`{file_name}`" in normalized:
        return existing_index, False

    lines = normalized.splitlines()
    headings = _parse_markdown_headings(lines)

    sec_pos: int | None = None
    for pos, (_, lvl, title) in enumerate(headings):
        if lvl == 2 and section_needle in title.lower():
            sec_pos = pos
            break

    if sec_pos is None:
        has_lvl2 = any(lvl == 2 for _, lvl, _ in headings)
        flat_table_idx: int | None = None
        if not has_lvl2:
            for idx, ln in enumerate(lines):
                if ln.lstrip().startswith("|"):
                    flat_table_idx = idx
        if flat_table_idx is not None:
            out = [*lines[: flat_table_idx + 1], row_line, *lines[flat_table_idx + 1 :]]
            return "\n".join(_trim_outer_blank_lines(out)) + "\n", True
        out = list(lines)
        while out and not out[-1].strip():
            out.pop()
        if out:
            out.append("")
        out.extend(
            [
                f"## {section_title}",
                "",
                "| Document | Purpose |",
                "| --- | --- |",
                row_line,
            ]
        )
        return "\n".join(out) + "\n", True

    sec_start = headings[sec_pos][0]
    sec_end = headings[sec_pos + 1][0] if sec_pos + 1 < len(headings) else len(lines)
    last_table_idx: int | None = None
    for idx in range(sec_start + 1, sec_end):
        if lines[idx].lstrip().startswith("|"):
            last_table_idx = idx

    if last_table_idx is not None:
        out = [*lines[: last_table_idx + 1], row_line, *lines[last_table_idx + 1 :]]
        return "\n".join(_trim_outer_blank_lines(out)) + "\n", True

    insert_at = sec_end
    while insert_at > sec_start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    table_block = ["", "| Document | Purpose |", "| --- | --- |", row_line]
    if insert_at < len(lines):
        table_block.append("")
    out = [*lines[:insert_at], *table_block, *lines[insert_at:]]
    return "\n".join(_trim_outer_blank_lines(out)) + "\n", True
