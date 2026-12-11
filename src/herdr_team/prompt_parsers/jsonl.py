"""JSONL session probe scripts and finders for Claude Code, Pi, and Codex prompts."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

from herdr_team.herdr import HcRunner, hc_exec_python_script
from herdr_team.worktrees import _run_cmd


# --- BEGIN SESSION_DIRS ---
def encode_claude_project_dir(cwd: str) -> str:
    """Encode a working directory path matching Claude Code's ~/.claude/projects/<dir>."""
    cleaned = (cwd or "").strip()
    if len(cleaned) > 1 and not (len(cleaned) == 3 and cleaned[1:] in (":\\", ":/")):
        cleaned = cleaned.rstrip("/\\")
    return "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in cleaned)


def pi_dir_candidates(cwd: str) -> list[str]:
    """Return Pi session directory candidates for ``cwd``: dot-preserving first, legacy fallback second."""
    cleaned = (cwd or "").strip()
    if len(cleaned) > 1 and not (len(cleaned) == 3 and cleaned[1:] in (":\\", ":/")):
        cleaned = cleaned.rstrip("/\\")
    cleaned = cleaned.lstrip("/\\")
    if not cleaned:
        return []
    primary_core = cleaned.replace("/", "-").replace("\\", "-").replace(":", "-")
    primary = f"--{primary_core}--"
    fallback = f"--{primary_core.replace('.', '-').replace(' ', '-')}--"
    return [primary] if fallback == primary else [primary, fallback]


# --- END SESSION_DIRS ---


def encode_pi_project_dir(cwd: str) -> str:
    """Encode a working directory path matching Pi's ~/.pi/agent/sessions/--<dir>--."""
    cands = pi_dir_candidates(cwd)
    return cands[0] if cands else ""


def _slice_marked_source(path: Path | str, tag: str) -> str:
    src = Path(path).read_text(encoding="utf-8")
    begin_marker = f"# --- BEGIN {tag} ---"
    end_marker = f"# --- END {tag} ---"
    start = src.index(begin_marker) + len(begin_marker)
    end = src.index(end_marker, start)
    return src[start:end].strip()


@functools.lru_cache(maxsize=4)
def _remote_probe_script(entrypoint: str) -> str:
    preamble = (
        "from __future__ import annotations\n\n"
        "import json, os, subprocess, sys, tempfile\n"
        "from collections import deque\n"
        "from pathlib import Path\n"
        "from typing import Any\n\n"
    )
    shared = _slice_marked_source(__file__, "SESSION_DIRS")
    from herdr_team.prompt_parsers import _jsonl_probes as _probes_mod

    probes = _slice_marked_source(_probes_mod.__file__, "PROMPT_PROBES")
    return (
        f"{preamble}{shared}\n\n{probes}\n\n"
        f"res = {entrypoint}(sys.argv[1:])\n"
        'print("null" if res is None else json.dumps(res))\n'
    )


def _clean_pids(pids: list[int] | tuple[int, ...] | None) -> list[int]:
    out: list[int] = []
    for raw in pids or ():
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 and raw not in out:
            out.append(raw)
    return out


def _run_json_probe(
    script: str,
    argv: list[str],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any] | None:
    # The probe script is ~24k characters and grows with the probes; passing it as
    # `python3 -c <script>` would eventually exceed Windows' 32767-char command-line
    # limit (WinError 206). Keep the local path a direct run (no hc exec) and only
    # frame the script over stdin when the target is a remote machine.
    if machine in (None, "local"):
        proc = _run_cmd(["python3", "-c", script, *argv], machine=machine, runner=runner)
    else:
        proc = hc_exec_python_script(script, argv, on=machine, runner=runner)
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        return None
    stdout = (getattr(proc, "stdout", "") or "").strip()
    if not stdout or stdout == "null":
        return None
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), list):
        return None
    return parsed


def find_pending_claude_ask_user_question(
    cwd: str,
    machine: str | None = None,
    expected_msg: str = "",
    runner: HcRunner | None = None,
    *,
    pids: list[int] | tuple[int, ...] | None = None,
    terminal_id: str = "",
    screen_text: str = "",
) -> dict[str, Any] | None:
    """Locate the newest unanswered Claude Code AskUserQuestion tool_use for terminal/cwd."""
    del terminal_id
    encoded_dir = encode_claude_project_dir(cwd)
    clean_pids = _clean_pids(pids)
    if not encoded_dir and not cwd and not clean_pids:
        return None
    script = _remote_probe_script("_probe_claude")
    argv = [
        encoded_dir,
        expected_msg or "",
        cwd or "",
        json.dumps(clean_pids),
        (screen_text or "")[-4000:],
    ]
    return _run_json_probe(script, argv, machine=machine, runner=runner)


def find_pending_pi_ask_user_question(
    cwd: str,
    machine: str | None = None,
    expected_msg: str = "",
    runner: HcRunner | None = None,
    *,
    pids: list[int] | tuple[int, ...] | None = None,
    terminal_id: str = "",
    screen_text: str = "",
) -> dict[str, Any] | None:
    """Locate the newest unanswered Pi ask_user_question toolCall/tool_use for terminal/cwd."""
    encoded_dir = encode_pi_project_dir(cwd)
    clean_pids = _clean_pids(pids)
    clean_tid = str(terminal_id or "").strip()
    if not encoded_dir and not cwd and not clean_pids and not clean_tid:
        return None
    script = _remote_probe_script("_probe_pi")
    argv = [
        encoded_dir,
        expected_msg or "",
        cwd or "",
        json.dumps(clean_pids),
        clean_tid,
        (screen_text or "")[-4000:],
    ]
    return _run_json_probe(script, argv, machine=machine, runner=runner)


def find_pending_codex_prompt(
    cwd: str = "",
    machine: str | None = None,
    expected_msg: str = "",
    runner: HcRunner | None = None,
    *,
    pids: list[int] | tuple[int, ...] | None = None,
    terminal_id: str = "",
    screen_text: str = "",
) -> dict[str, Any] | None:
    """Locate the newest unanswered Codex request_user_input/ask_user_question function_call."""
    del terminal_id
    clean_pids = _clean_pids(pids)
    script = _remote_probe_script("_probe_codex")
    argv = [
        cwd or "",
        expected_msg or "",
        json.dumps(clean_pids),
        (screen_text or "")[-4000:],
    ]
    return _run_json_probe(script, argv, machine=machine, runner=runner)
