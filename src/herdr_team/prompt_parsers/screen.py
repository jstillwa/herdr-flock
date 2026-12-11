"""Live terminal screen parsers for numbered option prompts and Claude wizard tabs."""

from __future__ import annotations

import re
from typing import Any

_SUBMIT_OPTION_LINE_RE = re.compile(
    r"^\s*\u276f?\s*(?:1\.\s*)?submit(?:\s+answers)?\s*$",
    re.IGNORECASE,
)
_TAB_GLYPHS_RE = re.compile(r"[\u2612\u2610\u2714]")
_TAB_TOKEN_RE = re.compile(r"([\u2612\u2610\u2714])\s+([^\u2612\u2610\u2714\u2190\u2192]+)")
_RULE_LINE_RE = re.compile(r"^\s*\u2500{3,}\s*$")
_GENERIC_NUMBERED_OPT_RE = re.compile(r"^\s*(?:[\u276f>*\u2022-]\s*)?(?:[\u2610\u2612\u2714]\s*)?(\d+)\.\s+(.+?)\s*$")
_GENERIC_SKIP_OPT_PREFIXES = (
    "type something",
    "chat about this",
)


def _normalize_ws(text: str) -> str:
    return " ".join((text or "").split())


def _is_generic_skip_option(label: str) -> bool:
    low = _normalize_ws(label).rstrip(".").lower()
    return any(low == prefix or low.startswith(prefix) for prefix in _GENERIC_SKIP_OPT_PREFIXES)


def _is_footer_or_chrome_line(line: str) -> bool:
    low = line.strip().lower()
    return low.startswith(("enter to select", "[hc] only its screen", "tab/arrow", "esc to cancel"))


def parse_generic_numbered_screen(screen_text: str, raw_msg: str = "") -> dict[str, Any] | None:
    """Parse a live terminal screen for a numbered option menu and its question text."""
    lines = (screen_text or "").splitlines()
    if not lines:
        return None

    # Find numbered option candidates while tracking line indices.
    # Scan bottom-up or collect sequences of consecutive 1., 2., 3., ...
    best_seq: list[tuple[int, int, str]] | None = None
    cur_seq: list[tuple[int, int, str]] = []
    expected_num = 1

    for idx, raw_line in enumerate(lines):
        if _RULE_LINE_RE.match(raw_line) or _is_footer_or_chrome_line(raw_line):
            if len(cur_seq) >= 2:
                best_seq = cur_seq
            cur_seq = []
            expected_num = 1
            continue

        stripped_border = raw_line.lstrip()
        if stripped_border.startswith("\u2502"):
            candidate_line = stripped_border[1:]
        else:
            candidate_line = raw_line

        m = _GENERIC_NUMBERED_OPT_RE.match(candidate_line)
        if not m:
            continue

        num = int(m.group(1))
        label = _normalize_ws(m.group(2))
        if num == 1:
            if len(cur_seq) >= 2:
                best_seq = cur_seq
            cur_seq = [(idx, 1, label)]
            expected_num = 2
        elif num == expected_num and cur_seq:
            cur_seq.append((idx, num, label))
            expected_num += 1
        else:
            if len(cur_seq) >= 2:
                best_seq = cur_seq
            cur_seq = []
            expected_num = 1

    if len(cur_seq) >= 2:
        best_seq = cur_seq

    if not best_seq:
        return None

    options: list[dict[str, Any]] = []
    custom_selector = ""
    for _idx, num, lbl in best_seq:
        if not lbl:
            continue
        low_lbl = _normalize_ws(lbl).rstrip(".").lower()
        if low_lbl == "type something" or low_lbl.startswith("type something"):
            if not custom_selector:
                custom_selector = str(num)
            continue
        if _is_generic_skip_option(lbl):
            continue
        options.append({"label": lbl, "description": "", "selector": str(num)})
    if not options:
        return None

    first_opt_idx = best_seq[0][0]
    q_lines: list[str] = []
    for idx in range(first_opt_idx - 1, -1, -1):
        raw_line = lines[idx]
        if _RULE_LINE_RE.match(raw_line):
            break
        has_arrow = "\u2190" in raw_line or "\u2192" in raw_line
        if has_arrow or len(_TAB_GLYPHS_RE.findall(raw_line)) >= 2:
            break
        stripped_border = raw_line.lstrip()
        if stripped_border.startswith("\u2502"):
            content = stripped_border[1:].strip()
        else:
            content = raw_line.strip()
        if not content:
            if q_lines:
                break
            continue
        low = content.lower()
        if low.startswith("[hc]") or content.startswith("\u276f"):
            break
        q_lines.append(content)

    q_lines.reverse()
    question_text = _normalize_ws(" ".join(q_lines))
    if not question_text and raw_msg:
        question_text = re.sub(r"^(?:answer|question)\s*:\s*", "", raw_msg.strip(), flags=re.IGNORECASE)

    q_entry: dict[str, Any] = {
        "header": "Prompt",
        "question": question_text or "Select an option:",
        "multiSelect": False,
        "options": options,
    }
    if custom_selector:
        q_entry["custom_selector"] = custom_selector

    return {
        "questions": [q_entry],
        "source": "screen",
    }


def parse_claude_wizard_screen(
    screen_text: str,
    questions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse Claude Code's AskUserQuestion wizard screen for answered state and current tab."""
    if not questions:
        return {"answered": [], "current_tab": 0, "on_submit_tab": False}

    lines = (screen_text or "").splitlines()
    tab_line_indices: list[int] = []
    for idx, line in enumerate(lines):
        has_arrow = "\u2190" in line or "\u2192" in line
        glyph_count = len(_TAB_GLYPHS_RE.findall(line))
        if (has_arrow and glyph_count >= 1) or glyph_count >= 2:
            tab_line_indices.append(idx)

    tab_text = " ".join(lines[i] for i in tab_line_indices) if tab_line_indices else ""

    answered: list[bool] = []
    unresolved_indices: list[int] = []
    for idx, q in enumerate(questions):
        header = _normalize_ws(str(q.get("header") or ""))
        if header and tab_text:
            checked_pat = rf"[\u2612\u2714]\s+{re.escape(header)}(?=\s|$)"
            unchecked_pat = rf"\u2610\s+{re.escape(header)}(?=\s|$)"
            if re.search(checked_pat, tab_text):
                answered.append(True)
                continue
            if re.search(unchecked_pat, tab_text):
                answered.append(False)
                continue
        answered.append(False)
        unresolved_indices.append(idx)

    if unresolved_indices and tab_text:
        tokens: list[tuple[str, str]] = []
        for glyph, raw_lbl in _TAB_TOKEN_RE.findall(tab_text):
            lbl = _normalize_ws(raw_lbl)
            if lbl.lower() == "submit":
                continue
            tokens.append((glyph, lbl))
        for idx in unresolved_indices:
            if idx < len(tokens):
                answered[idx] = tokens[idx][0] in ("\u2612", "\u2714")

    last_tab_line = tab_line_indices[-1] if tab_line_indices else -1
    body_lines: list[str] = []
    box_lines: list[str] = []
    for idx, line in enumerate(lines):
        if idx <= last_tab_line:
            continue
        low = line.strip().lower()
        if low.startswith(("enter to select", "[hc] only its screen")):
            break
        if _RULE_LINE_RE.match(line):
            continue
        stripped = line.lstrip()
        if stripped.startswith("\u2502"):
            content = stripped[1:].strip()
            if content:
                box_lines.append(content)
                body_lines.append(content)
        else:
            cleaned = line.strip()
            if cleaned:
                body_lines.append(cleaned)

    box_text = _normalize_ws(" ".join(box_lines))
    body_text = _normalize_ws(" ".join(body_lines))
    search_text = (box_text or body_text).lower()

    best_idx: int | None = None
    best_score = 0
    if search_text:
        for idx, q in enumerate(questions):
            q_norm = _normalize_ws(str(q.get("question") or "")).lower()
            if not q_norm:
                continue
            score = 0
            if q_norm in search_text:
                score = 2000 + len(q_norm)
            else:
                prefix = q_norm[: min(48, len(q_norm))]
                if len(prefix) >= 16 and prefix in search_text:
                    score = 1000 + len(prefix)
                elif len(search_text) >= 16 and search_text in q_norm:
                    score = 800 + len(search_text)
            if score > best_score:
                best_score = score
                best_idx = idx

    lower_body = body_text.lower()
    explicit_submit_marker = (
        "review your answers" in lower_body
        or "ready to submit" in lower_body
        or "submit your answers" in lower_body
        or any(_SUBMIT_OPTION_LINE_RE.match(line) for line in body_lines)
    )

    if explicit_submit_marker and len(questions) > 1:
        return {
            "answered": answered,
            "current_tab": len(questions),
            "on_submit_tab": True,
        }

    if best_idx is not None:
        return {
            "answered": answered,
            "current_tab": best_idx,
            "on_submit_tab": False,
        }

    if len(questions) > 1 and "submit" in lower_body:
        return {
            "answered": answered,
            "current_tab": len(questions),
            "on_submit_tab": True,
        }

    if False in answered:
        return {
            "answered": answered,
            "current_tab": answered.index(False),
            "on_submit_tab": False,
        }

    if len(questions) > 1 and all(answered):
        return {
            "answered": answered,
            "current_tab": len(questions),
            "on_submit_tab": True,
        }

    return {
        "answered": answered,
        "current_tab": 0,
        "on_submit_tab": False,
    }
