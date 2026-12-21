"""Repository-wide privacy and 7-bit ASCII hygiene checks."""

from __future__ import annotations

import ast
import functools
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_extra_forbidden_terms() -> tuple[str, ...]:
    raw = os.environ.get("HERDR_PRIVACY_FORBIDDEN_TERMS", "")
    return tuple(term.strip() for term in raw.split(",") if term.strip())


FORBIDDEN_TERMS: tuple[str, ...] = _load_extra_forbidden_terms()

FORBIDDEN_REGEXES: tuple[re.Pattern[str], ...] = (re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b"),)
_FORBIDDEN_FAST_RE: re.Pattern[str] = re.compile(
    "|".join([*(re.escape(t) for t in FORBIDDEN_TERMS), *(r.pattern for r in FORBIDDEN_REGEXES)]),
    re.IGNORECASE,
)

PRIVACY_DIRS: tuple[Path, ...] = (
    REPO_ROOT / "SPEC.md",
    REPO_ROOT / "README.md",
    REPO_ROOT / ".agent" / "project",
    REPO_ROOT / "src" / "herdr_team",
    REPO_ROOT / "herdr" / "mods",
    REPO_ROOT / "plugins" / "voice-agent",
    REPO_ROOT / "agents",
    REPO_ROOT / "teams",
    REPO_ROOT / "tests",
    REPO_ROOT / "docs",
    REPO_ROOT / "deploy",
    REPO_ROOT / "scripts",
)

ASCII_TARGETS: tuple[Path, ...] = (
    REPO_ROOT / "SPEC.md",
    REPO_ROOT / "README.md",
    REPO_ROOT / "PROJECT_AGENTS.md",
    REPO_ROOT / ".agent" / "project",
    REPO_ROOT / "pyproject.toml",
    REPO_ROOT / "src",
    REPO_ROOT / "tests",
    REPO_ROOT / "agents",
    REPO_ROOT / "teams",
    REPO_ROOT / "deploy",
    REPO_ROOT / "herdr",
    REPO_ROOT / "plugins",
    REPO_ROOT / "scripts",
    *sorted((REPO_ROOT / "docs").glob("*.md")),
)

BINARY_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".webp",
        ".pdf",
        ".woff",
        ".woff2",
        ".ttf",
        ".db",
        ".sqlite",
    }
)
SKIP_NAMES: frozenset[str] = frozenset({".DS_Store"})
MAX_PRODUCTION_LINES = 800
MAX_FUNCTION_LINES = 150

# Shrink-only allowlist of pre-existing >150-line production functions.
# Entries may only be removed or have their line caps lowered as functions are decomposed.
FUNCTION_SIZE_ALLOWLIST: dict[tuple[str, str], int] = {
    # Python
    ("src/herdr_team/merge_queue.py", "process_merge_queue_item"): 327,
    ("src/herdr_team/commands/_messaging_questions.py", "answer_question"): 311,
    ("src/herdr_team/commands/merge.py", "merge_run"): 301,
    ("src/herdr_team/commands/_assign_dispatch.py", "_execute_persistent_assignment"): 291,
    ("src/herdr_team/hub/routes/messages.py", "build_router"): 291,
    ("src/herdr_team/commands/_teams_launch.py", "launch_floor_team"): 289,
    ("src/herdr_team/importer.py", "import_roster"): 279,
    ("src/herdr_team/shepherd_copilot.py", "execute_copilot_approval"): 275,
    ("src/herdr_team/hub/routes/webhooks.py", "build_router"): 273,
    ("src/herdr_team/hub/routes/agents.py", "build_router"): 264,
    ("src/herdr_team/hub/routes/copilot.py", "build_router"): 259,
    ("src/herdr_team/activity.py", "probe_terminals_activity"): 251,
    ("src/herdr_team/hub/routes/runbooks.py", "build_router"): 246,
    ("src/herdr_team/_runbook_ops.py", "preview_runbook"): 243,
    ("src/herdr_team/_runbook_ops.py", "launch_runbook"): 238,
    ("src/herdr_team/hub/routes/automations.py", "build_router"): 232,
    ("src/herdr_team/commands/messaging.py", "send_message"): 219,
    ("src/herdr_team/shepherd.py", "ensure_shepherd"): 218,
    ("src/herdr_team/_copilot_digest_retro.py", "run_bead_close_retro"): 217,
    ("src/herdr_team/commands/_teams_launch.py", "launch_fanout"): 210,
    ("src/herdr_team/commands/clean.py", "clean_run"): 207,
    ("src/herdr_team/commands/clean.py", "_clean_single_bulk_candidate"): 202,
    ("src/herdr_team/hub/store_messages_delivery.py", "ack_message_delivery"): 201,
    ("src/herdr_team/commands/teams.py", "launch_team"): 200,
    ("src/herdr_team/delivery.py", "drain_batch"): 197,
    ("src/herdr_team/ci_loop.py", "process_ci_webhook_event"): 196,
    ("src/herdr_team/assignments.py", "build_assignment_rows"): 189,
    ("src/herdr_team/prompt_parsers/driver.py", "submit_terminal_prompt_answers"): 187,
    ("src/herdr_team/_runbook_extract.py", "save_epic_as_runbook"): 183,
    ("src/herdr_team/hub/routes/merge_queue.py", "build_router"): 183,
    ("src/herdr_team/agents.py", "_profile_from_mapping"): 182,
    ("src/herdr_team/commands/doctor.py", "_check_hub"): 174,
    ("src/herdr_team/hub/store_automations.py", "AutomationsRepo.update_automation"): 177,
    ("src/herdr_team/_copilot_digest_retro.py", "generate_shepherd_digest"): 165,
    ("src/herdr_team/hub/wave.py", "_evaluate_completed_child_merge"): 164,
    ("src/herdr_team/delivery.py", "drain_batch._run"): 163,
    ("src/herdr_team/hub/routes/teams.py", "build_router"): 161,
    ("src/herdr_team/hub/routes/chains.py", "build_router"): 160,
    ("src/herdr_team/hub/wave.py", "run_wave_automation"): 157,
    ("src/herdr_team/_worktree_removal.py", "verify_worktree_for_removal"): 151,
    # JS / MJS
    ("scripts/screenshots/renderer.mjs", "renderNodeToHtml"): 362,
    ("herdr/mods/team/views/overlays/bead_detail.js", "renderBeadDetailOverlay"): 304,
    ("plugins/voice-agent/mods/voice-agent-agents/main.js", "render"): 302,
    ("herdr/mods/team/views/room/queued_strip.js", "renderQueuedStrip"): 281,
    ("herdr/mods/team/views/timeline/index.js", "renderTimeline"): 212,
    ("herdr/mods/team/views/board/toolbar.js", "renderTopToolbarRow"): 273,
    ("herdr/mods/team/views/overlays/bead_detail_actions.js", "renderFooterActions"): 266,
    ("herdr/mods/team/views/overlays/runbook_launch.js", "renderRunbookLaunchOverlay"): 259,
    ("herdr/mods/team/views/timeline/thread.js", "renderBeadThreadSection"): 249,
    ("herdr/mods/team/views/memory.js", "renderMemoryCard"): 248,
    ("herdr/mods/team/views/overlays/load_team.js", "renderLoadTeamBody"): 245,
    ("herdr/mods/team/views/config/index.js", "initConfigState"): 235,
    ("herdr/mods/team/views/helpers/review_ownership.js", "buildReviewOwnershipContext"): 223,
    ("herdr/mods/team/views/inbox/index.js", "renderInbox"): 220,
    ("herdr/mods/team/views/board/index.js", "renderBoard"): 216,
    ("herdr/mods/team/views/overview/index.js", "renderOverviewToolbar"): 215,
    ("herdr/mods/team/views/overlays/bead_menu.js", "renderBeadMenuOverlay"): 213,
    ("herdr/mods/team/views/agents_studio/team_form.js", "renderTeamFormFields"): 211,
    ("herdr/mods/team/views/helpers/timeline.js", "buildBeadThread"): 211,
    ("herdr/mods/remote-files/body_views.js", "renderViewerBody"): 208,
    ("herdr/mods/team/views/room/drawer_agent.js", "renderUnlinkedAgentPane"): 207,
    ("herdr/mods/team/views/overlays/omnibar.js", "renderOmnibarOverlay"): 204,
    ("herdr/mods/team/views/model_picker.js", "renderModelDropdown"): 200,
    ("herdr/mods/team/views/overlays/import_jira.js", "renderImportJiraOverlay"): 199,
    ("herdr/mods/team/views/automations/webhook_form.js", "renderWebhookSettings"): 196,
    ("herdr/mods/team/views/overlays/review_cockpit_diff.js", "renderHunkDiffPane"): 195,
    ("herdr/mods/team/views/overlays/create_temp.js", "renderCreateTempOverlay"): 192,
    ("herdr/mods/team/views/config/endpoints_card.js", "renderEndpointsCard"): 189,
    ("herdr/mods/team/views/inbox/attention_queue.js", "renderFocusModePanes"): 188,
    ("herdr/mods/team/views/helpers/timeline.js", "formatRunEventThreadEntry"): 186,
    ("herdr/mods/team/views/agents_studio/agents_tab.js", "renderAgentsSubtab"): 183,
    ("herdr/mods/team/views/helpers/identity.js", "normalizeTerminalAddress"): 182,
    ("herdr/mods/team/views/helpers/omnibar_commands.js", "buildOmnibarSuggestions"): 182,
    ("herdr/mods/team/views/automations/rule_form.js", "renderRuleSettings"): 180,
    ("herdr/mods/team/views/overlays/create_temp.js", "renderLaunchCard"): 179,
    ("herdr/mods/team/views/helpers/fleet_indexes.js", "buildFleetIndexes"): 192,
    ("herdr/mods/team/views/inbox/index.js", "initInboxState"): 176,
    ("scripts/screenshots/shots/work.mjs", "buildShot11Overview"): 176,
    ("herdr/mods/team/views/overlays/preflight.js", "getLaunchPreflightChecks"): 172,
    ("herdr/mods/team/views/overlays/bead_detail.js", "renderBeadSummarySection"): 169,
    ("herdr/mods/team/views/overlays/dialogs.js", "renderAddMemoryOverlay"): 166,
    ("herdr/mods/team/views/agents_studio/index.js", "renderAgentsStudio"): 164,
    ("herdr/mods/team/views/overlays/load_team_members.js", "renderTeamRosterCard"): 159,
    ("herdr/mods/team/views/temps.js", "renderTempRunCard"): 156,
    ("herdr/mods/team/views/room/drawer_agent.js", "renderAgentBudgetCard"): 186,
    ("herdr/mods/remote-files/body_views.js", "renderViewerToolbar"): 154,
    ("scripts/screenshots/shots/fixtures.mjs", "buildDemoBeads"): 154,
    ("herdr/mods/team/views/overlays/launch_probe.js", "retryLaunchFailure"): 151,
}


_GIT_IGNORE_CACHE: dict[str, bool] = {}
_NON_ASCII_OR_CTRL_RE: re.Pattern[bytes] = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\xff]")
_JS_WS_RE: re.Pattern[str] = re.compile(r"[ \t\r\n]+")
_JS_ID_RE: re.Pattern[str] = re.compile(r"[A-Za-z$_][A-Za-z0-9$_]*")
_JS_NUM_RE: re.Pattern[str] = re.compile(r"[0-9][A-Za-z0-9._]*")
_JS_DQ_STR_RE: re.Pattern[str] = re.compile(r'"(?:\\[\s\S]|[^"\\])*"')
_JS_SQ_STR_RE: re.Pattern[str] = re.compile(r"'(?:\\[\s\S]|[^'\\])*'")
_JS_TPL_CHUNK_RE: re.Pattern[str] = re.compile(r"(?:\\[\s\S]|(?!\$\{)[^`\\])*")


@functools.cache
def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


@functools.cache
def _read_text(path: Path) -> str:
    return _read_bytes(path).decode("utf-8", errors="replace")


def _filter_git_ignored(candidates: list[Path]) -> list[Path]:
    """Filter out git-ignored paths in a single batched `git check-ignore` call."""
    if not candidates:
        return []
    rel_by_path: list[tuple[Path, str | None]] = []
    uncached_rels: list[str] = []
    seen_uncached: set[str] = set()
    for path in candidates:
        try:
            rel = path.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel_by_path.append((path, None))
            continue
        rel_by_path.append((path, rel))
        if rel not in _GIT_IGNORE_CACHE and rel not in seen_uncached:
            seen_uncached.add(rel)
            uncached_rels.append(rel)
    if uncached_rels:
        proc = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            cwd=str(REPO_ROOT),
            input="\0".join(uncached_rels).encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=30,
        )
        ignored_rels: set[str] = {
            entry.replace("\\", "/") for entry in proc.stdout.decode("utf-8", errors="replace").split("\0") if entry
        }
        for rel in uncached_rels:
            _GIT_IGNORE_CACHE[rel] = rel in ignored_rels
    return [path for path, rel in rel_by_path if rel is None or not _GIT_IGNORE_CACHE.get(rel, False)]


@functools.cache
def _walk_dir_files(root: Path) -> tuple[Path, ...]:
    """Walk `root` once via `os.walk` (avoiding per-file Win32 `stat()` syscalls)."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        base = Path(dirpath)
        for fname in sorted(filenames):
            found.append(base / fname)
    return tuple(found)


@functools.cache
def _collect_root_candidates(root: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Return `(direct_files, dir_candidates)` for `root` prior to gitignore filtering."""
    if root.is_file():
        return (root,), ()
    if not root.is_dir():
        return (), ()
    candidates = [
        path
        for path in _walk_dir_files(root)
        if path.name not in SKIP_NAMES and path.suffix.lower() not in BINARY_SUFFIXES
    ]
    return (), tuple(candidates)


def _iter_files(root: Path) -> list[Path]:
    direct, candidates = _collect_root_candidates(root)
    if direct:
        return list(direct)
    return _filter_git_ignored(list(candidates))


def _iter_roots(roots: tuple[Path, ...]) -> list[Path]:
    ordered: list[tuple[Path, bool]] = []
    to_filter: list[Path] = []
    for root in roots:
        direct, candidates = _collect_root_candidates(root)
        for path in direct:
            ordered.append((path, True))
        for path in candidates:
            ordered.append((path, False))
            to_filter.append(path)
    kept = set(_filter_git_ignored(to_filter))
    return [path for path, is_direct in ordered if is_direct or path in kept]


def _is_git_ignored(path: Path) -> bool:
    """True when git ignores the file.

    Site-local configuration such as ``deploy/fleet.env`` is deliberately ignored and
    legitimately holds this machine's hosts and paths, so it is not a privacy violation.
    """
    return not _filter_git_ignored([path])


def _collect_python_functions(path: Path) -> list[tuple[str, int, int]]:
    tree = ast.parse(_read_text(path))
    results: list[tuple[str, int, int]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}.{child.name}" if prefix else child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{prefix}.{child.name}" if prefix else child.name
                end_ln = child.end_lineno or child.lineno
                results.append((qname, child.lineno, end_ln - child.lineno + 1))
                visit(child, qname)
            else:
                visit(child, prefix)

    visit(tree, "")
    return results


def _collect_js_functions(text: str) -> list[tuple[str, int, int]]:
    n = len(text)
    i = 0
    line = 1
    tokens: list[tuple[str, str, int]] = []
    tpl_stack: list[int] = []
    prev_tok: tuple[str, str, int] | None = None
    regex_prev_ops = set("([,{:;=!?&|~^+-*/%<>")
    regex_prev_words = {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "instanceof",
        "in",
        "of",
        "new",
        "yield",
        "await",
        "else",
        "do",
    }

    def is_regex_start() -> bool:
        if prev_tok is None:
            return True
        k, v, _ = prev_tok
        return (k == "OP" and v in regex_prev_ops) or (k == "ID" and v in regex_prev_words)

    def scan_template_chunk() -> None:
        nonlocal i, line, prev_tok
        ln = line
        m_tpl = _JS_TPL_CHUNK_RE.match(text, i)
        if m_tpl is not None:
            chunk = m_tpl.group(0)
            if "\n" in chunk:
                line += chunk.count("\n")
            i = m_tpl.end()
        if i >= n:
            return
        if text[i] == "`":
            i += 1
            prev_tok = ("STR", "`", ln)
            tokens.append(prev_tok)
            return
        if text[i : i + 2] == "${":
            i += 2
            tpl_stack.append(1)
            prev_tok = ("OP", "{", ln)
            tokens.append(prev_tok)

    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            m_ws = _JS_WS_RE.match(text, i)
            assert m_ws is not None
            ws = m_ws.group(0)
            if "\n" in ws:
                line += ws.count("\n")
            i = m_ws.end()
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                line += text.count("\n", i + 2)
                i = n
            else:
                line += text.count("\n", i + 2, end)
                i = end + 2
            continue
        if ch in ('"', "'"):
            ln = line
            str_re = _JS_DQ_STR_RE if ch == '"' else _JS_SQ_STR_RE
            m_str = str_re.match(text, i)
            if m_str is not None:
                lit = m_str.group(0)
                if "\n" in lit:
                    line += lit.count("\n")
                i = m_str.end()
            else:
                line += text.count("\n", i + 1)
                i = n
            prev_tok = ("STR", ch, ln)
            tokens.append(prev_tok)
            continue
        if ch == "`":
            i += 1
            scan_template_chunk()
            continue
        if ch == "/" and is_regex_start():
            ln = line
            i += 1
            in_class = False
            while i < n:
                c = text[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and text[i].isalpha():
                        i += 1
                    break
                elif c == "\n":
                    line += 1
                    break
                i += 1
            prev_tok = ("REGEX", "/", ln)
            tokens.append(prev_tok)
            continue
        if tpl_stack:
            if ch == "{":
                tpl_stack[-1] += 1
            elif ch == "}":
                tpl_stack[-1] -= 1
                if tpl_stack[-1] == 0:
                    tpl_stack.pop()
                    ln = line
                    i += 1
                    prev_tok = ("OP", "}", ln)
                    tokens.append(prev_tok)
                    scan_template_chunk()
                    continue
        if ch.isalpha() or ch in "$_":
            ln = line
            m_id = _JS_ID_RE.match(text, i)
            assert m_id is not None
            prev_tok = ("ID", m_id.group(0), ln)
            tokens.append(prev_tok)
            i = m_id.end()
            continue
        if ch.isdigit():
            ln = line
            m_num = _JS_NUM_RE.match(text, i)
            assert m_num is not None
            prev_tok = ("NUM", m_num.group(0), ln)
            tokens.append(prev_tok)
            i = m_num.end()
            continue
        ln = line
        if text[i : i + 2] == "=>":
            prev_tok = ("ARROW", "=>", ln)
            tokens.append(prev_tok)
            i += 2
            continue
        prev_tok = ("OP", ch, ln)
        tokens.append(prev_tok)
        i += 1

    brace_match: dict[int, int] = {}
    stack: list[int] = []
    for idx, (k, v, _) in enumerate(tokens):
        if k == "OP" and v == "{":
            stack.append(idx)
        elif k == "OP" and v == "}" and stack:
            brace_match[stack.pop()] = idx

    paren_match: dict[int, int] = {}
    paren_rev: dict[int, int] = {}
    pstack: list[int] = []
    for idx, (k, v, _) in enumerate(tokens):
        if k == "OP" and v == "(":
            pstack.append(idx)
        elif k == "OP" and v == ")" and pstack:
            po = pstack.pop()
            paren_match[po] = idx
            paren_rev[idx] = po

    raw_funcs: list[tuple[int, int, str, int, int]] = []
    ctrl_words = {"if", "for", "while", "switch", "catch", "with", "function"}
    seen_bodies: set[int] = set()
    for idx, (k, v, ln) in enumerate(tokens):
        if k == "ID" and v == "function":
            j = idx + 1
            if j < len(tokens) and tokens[j][1] == "*":
                j += 1
            name = "<anonymous>"
            start_ln = ln
            if j < len(tokens) and tokens[j][0] == "ID":
                name = tokens[j][1]
                j += 1
            elif idx >= 2 and tokens[idx - 1][1] in ("=", ":") and tokens[idx - 2][0] == "ID":
                name = tokens[idx - 2][1]
            if j < len(tokens) and tokens[j][1] == "(" and j in paren_match:
                body_open = paren_match[j] + 1
                if body_open in brace_match:
                    body_close = brace_match[body_open]
                    seen_bodies.add(body_open)
                    raw_funcs.append((body_open, body_close, name, start_ln, tokens[body_close][2]))
        elif k == "ARROW":
            body_open = idx + 1
            if body_open < len(tokens) and tokens[body_open][1] == "{" and body_open in brace_match:
                body_close = brace_match[body_open]
                name = "<arrow>"
                p = idx - 1
                if p >= 0 and tokens[p][1] == ")":
                    if p in paren_rev:
                        p = paren_rev[p] - 1
                elif p >= 0 and tokens[p][0] == "ID":
                    p -= 1
                if p >= 0 and tokens[p][0] == "ID" and tokens[p][1] == "async":
                    p -= 1
                if p >= 1 and tokens[p][1] in ("=", ":") and tokens[p - 1][0] == "ID":
                    name = tokens[p - 1][1]
                    start_ln = tokens[p - 1][2]
                else:
                    start_ln = tokens[body_open][2]
                seen_bodies.add(body_open)
                raw_funcs.append((body_open, body_close, name, start_ln, tokens[body_close][2]))
        elif k == "OP" and v == "{" and idx in brace_match and idx not in seen_bodies:
            if idx >= 1 and tokens[idx - 1][1] == ")":
                open_p = paren_rev.get(idx - 1)
                if open_p is not None and open_p >= 1 and tokens[open_p - 1][0] == "ID":
                    mname = tokens[open_p - 1][1]
                    if mname not in ctrl_words:
                        pre = open_p - 2
                        while pre >= 0 and tokens[pre][1] in ("async", "static", "get", "set", "*"):
                            pre -= 1
                        if pre < 0 or tokens[pre][1] in ("{", "}", ";", ","):
                            body_close = brace_match[idx]
                            seen_bodies.add(idx)
                            raw_funcs.append((idx, body_close, mname, tokens[open_p - 1][2], tokens[body_close][2]))

    raw_funcs.sort(key=lambda r: (r[0], -r[1]))
    qualified: list[tuple[str, int, int]] = []
    enclosing_stack: list[tuple[int, int, str]] = []
    for bo, bc, name, sl, el in raw_funcs:
        while enclosing_stack and enclosing_stack[-1][1] < bo:
            enclosing_stack.pop()
        qname = ".".join([e[2] for e in enclosing_stack] + [name]) if enclosing_stack else name
        qualified.append((qname, sl, el - sl + 1))
        enclosing_stack.append((bo, bc, name))
    return qualified


def test_no_personal_or_employer_defaults_in_production_code() -> None:
    violations: list[str] = []
    lowered_terms = tuple((term, term.lower()) for term in FORBIDDEN_TERMS)
    for path in _iter_roots(PRIVACY_DIRS):
        text = _read_text(path)
        if _FORBIDDEN_FAST_RE.search(text) is None:
            continue
        lower = text.lower()
        rel = path.relative_to(REPO_ROOT)
        for term, term_lower in lowered_terms:
            if term_lower in lower:
                violations.append(f"{rel}: matched forbidden term '{term}'")
        for regex in FORBIDDEN_REGEXES:
            match = regex.search(text)
            if match:
                violations.append(f"{rel}: matched forbidden pattern '{match.group(0)}'")
    assert not violations, "Privacy hygiene violations:\n" + "\n".join(violations)


def test_source_and_project_docs_are_strictly_7bit_ascii() -> None:
    non_ascii: list[str] = []
    for path in _iter_roots(ASCII_TARGETS):
        raw = _read_bytes(path)
        match = _NON_ASCII_OR_CTRL_RE.search(raw)
        if match is not None:
            idx = match.start()
            byte = raw[idx]
            line_no = raw[:idx].count(b"\n") + 1
            rel = path.relative_to(REPO_ROOT)
            non_ascii.append(f"{rel}:{line_no}: byte 0x{byte:02x}")
    assert not non_ascii, "Non-ASCII or control bytes found:\n" + "\n".join(non_ascii)


def _iter_production_files() -> list[Path]:
    targets: tuple[tuple[Path, frozenset[str]], ...] = (
        (REPO_ROOT / "src" / "herdr_team", frozenset({".py"})),
        (REPO_ROOT / "herdr" / "mods", frozenset({".js", ".py"})),
        (REPO_ROOT / "plugins", frozenset({".py", ".js"})),
        (REPO_ROOT / "scripts", frozenset({".mjs"})),
    )
    out: list[Path] = []
    for root, suffixes in targets:
        if root.name == "plugins" and not root.exists():
            continue
        assert root.is_dir(), f"Missing production directory: {root}"
        for path in _walk_dir_files(root):
            if path.suffix in suffixes:
                out.append(path)
    return out


def test_production_files_under_800_lines() -> None:
    offenders: list[str] = []
    files = _iter_production_files()
    assert len(files) > 0, "Expected at least one production source file to check"
    for path in files:
        line_count = len(_read_text(path).splitlines())
        if line_count > MAX_PRODUCTION_LINES:
            rel = path.relative_to(REPO_ROOT)
            offenders.append(f"{rel}: {line_count} lines (limit <= {MAX_PRODUCTION_LINES})")
    assert not offenders, "Production files exceeding 800-line ceiling:\n" + "\n".join(offenders)


def test_js_function_scanner_handles_literals_and_nesting() -> None:
    sample = "\n".join(
        [
            "export function bigRender() {",
            '  const s = "function fake() { } } }";',
            "  const tpl = `hello ${x => { return 1; }} world`;",
            "  const rx = /\\{function\\}/g;",
            *[f"  const line_{idx} = {idx};" for idx in range(150)],
            "  return s + tpl + rx;",
            "}",
        ]
    )
    found = _collect_js_functions(sample)
    assert any(name == "bigRender" and length == 156 for name, _ln, length in found), found


def test_production_functions_under_150_lines() -> None:
    assert all(cap > MAX_FUNCTION_LINES for cap in FUNCTION_SIZE_ALLOWLIST.values())
    offenders: list[str] = []
    seen_over_limit: set[tuple[str, str]] = set()
    files = _iter_production_files()
    assert len(files) > 0, "Expected at least one production source file to check"
    for path in files:
        raw_text = _read_text(path)
        if raw_text.count("\n") < MAX_FUNCTION_LINES:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        funcs = _collect_python_functions(path) if path.suffix == ".py" else _collect_js_functions(raw_text)
        for qname, ln, length in funcs:
            if length > MAX_FUNCTION_LINES:
                seen_over_limit.add((rel, qname))
            cap = FUNCTION_SIZE_ALLOWLIST.get((rel, qname), MAX_FUNCTION_LINES)
            if length > cap:
                offenders.append(f"{rel}:{ln} {qname}: {length} lines (limit <= {cap})")
    stale = sorted(set(FUNCTION_SIZE_ALLOWLIST) - seen_over_limit)
    assert not offenders, (
        f"Production functions exceeding {MAX_FUNCTION_LINES}-line cap (or allowlist ceiling):\n" + "\n".join(offenders)
    )
    assert not stale, "Stale FUNCTION_SIZE_ALLOWLIST entries (remove fixed/deleted functions):\n" + "\n".join(
        f"{rel}: {qname}" for rel, qname in stale
    )


def test_systemd_units_are_portable_and_hardened() -> None:
    units = sorted((REPO_ROOT / "deploy").glob("*.service"))
    assert len(units) == 4
    for unit in units:
        text = unit.read_text(encoding="utf-8")
        assert "%h" in text, f"{unit.name}: missing %h user specifier"
        assert "UMask=0077" in text, f"{unit.name}: missing UMask=0077"
        assert "NoNewPrivileges=yes" in text, f"{unit.name}: missing NoNewPrivileges=yes"
        assert "StartLimitIntervalSec=" in text, f"{unit.name}: missing StartLimitIntervalSec"
        assert "StartLimitBurst=" in text, f"{unit.name}: missing StartLimitBurst"
        assert "TimeoutStopSec=" in text, f"{unit.name}: missing TimeoutStopSec"
        assert "network-online.target" not in text, f"{unit.name}: user unit should not wait on network-online.target"
        if unit.name in ("herdr-bd-serve.service", "herdr-team-hub.service", "herdr-team-drain.service"):
            assert "EnvironmentFile=" in text, f"{unit.name}: missing EnvironmentFile"
    hub_text = (REPO_ROOT / "deploy" / "herdr-team-hub.service").read_text(encoding="utf-8")
    assert "Wants=herdr-bd-serve.service" in hub_text
    assert "Requires=" not in hub_text


def test_screenshot_script_loads_external_denylist_without_base64(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "render_doc_screenshots.mjs"
    screenshot_mjs = [script, *sorted((REPO_ROOT / "scripts" / "screenshots").rglob("*.mjs"))]
    for path in screenshot_mjs:
        raw = path.read_text(encoding="utf-8")
        assert '"base64"' not in raw and "'base64'" not in raw, f"Unexpected base64 literal in {path}"
    deny_file = tmp_path / "denylist.txt"
    deny_file.write_text("# comment\nsecret-org-token\n", encoding="utf-8")
    env = {
        **os.environ,
        "HERDR_DOC_DENYLIST": "custom-leak-host",
        "HERDR_DOC_DENYLIST_FILE": str(deny_file),
    }
    probe = (
        f"import {{ loadLeakConfig }} from {script.as_uri()!r}; "
        "const cfg = loadLeakConfig(); "
        "if (!cfg.forbiddenPatterns.some(r => r.test('custom-leak-host'))) process.exit(2); "
        "if (!cfg.forbiddenPatterns.some(r => r.test('secret-org-token'))) process.exit(3);"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", probe],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_ruff_lint_and_format_gate() -> None:
    ruff_bin = shutil.which("ruff")
    if ruff_bin is None:
        pytest.skip("ruff executable not found on PATH; skipping ruff lint/format gate")
    lint_proc = subprocess.run(
        [ruff_bin, "check", "--no-cache", "."],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert lint_proc.returncode == 0, f"ruff check failed:\n{lint_proc.stdout}\n{lint_proc.stderr}"
    fmt_proc = subprocess.run(
        [ruff_bin, "format", "--no-cache", "--check", "."],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert fmt_proc.returncode == 0, f"ruff format --check failed:\n{fmt_proc.stdout}\n{fmt_proc.stderr}"


def test_reviewer_profile_matches_worker_protocol() -> None:
    """C-143: starter reviewer profile must not instruct completing beads, matching WORKER-PROTOCOL.md."""
    reviewer_md = (REPO_ROOT / "agents" / "reviewer.md").read_text(encoding="utf-8")
    protocol_md = (REPO_ROOT / "src" / "herdr_team" / "protocol" / "WORKER-PROTOCOL.md").read_text(encoding="utf-8")
    assert "instead of claiming or completing the bead" in protocol_md
    assert "team complete" not in reviewer_md
    assert "team send lead" in reviewer_md


def test_readme_contract_alignment() -> None:
    """INV-OPS-06 (F-011, F-012): README matches removed handoff.md and bearer-auth exemptions."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "handoff.md" not in readme.lower()
    assert "memory.md" in readme
    assert "team complete" in readme
    bearer_line = next((line for line in readme.splitlines() if line.startswith("- **Bearer Auth**:")), "")
    assert bearer_line, "README.md is missing '- **Bearer Auth**:' bullet"
    assert "every `team-hub` and `bd serve` route requires" not in bearer_line.lower()
    assert "every route requires" not in bearer_line.lower()
    assert "OPTIONS" in bearer_line
    assert "POST /hooks/{slug}" in bearer_line
