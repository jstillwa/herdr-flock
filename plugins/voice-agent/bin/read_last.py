#!/usr/bin/env python3
"""Extract the last assistant response from terminal scrollback and format it for speech.

  read_last.py --input-file PATH  prints JSON {"summary": "...", "full": "..."}
  echo TEXT | read_last.py
  read_last.py TEXT               legacy positional input

Used by the Voice Agent banner's "Read last" button so any agent in Herdr (Pi, Claude Code,
Codex, OpenCode, etc., local or remote) can have its latest reply read aloud without hooks.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[@-Z\\-_]"
)
RULE_RE = re.compile(r"^[\u2500-\u257f\-=_]{6,}\s*$")
HC_NOTE_RE = re.compile(r"^\[hc\]\s+only its screen:.*$", re.MULTILINE)

SYSTEM_PROMPT = (
    "You are extracting a coding agent's LAST response from a captured terminal scrollback so it can "
    "be read aloud by text-to-speech. Ignore TUI status footers, token counters, prompt bars, tool call "
    "banners, and earlier turns; focus ONLY on the final assistant message.\n"
    "Respond with a single JSON object containing exactly two string keys:\n"
    '  "summary": at most 3 plain spoken sentences (<= 60 words) leading with the outcome and keeping '
    "any question or decision for the user.\n"
    '  "full": the full final assistant message rewritten cleanly for speech (plain sentences only: no '
    "markdown syntax, code blocks omitted or briefly described, no raw URLs or long file paths, "
    "preserving the agent's first-person voice and any question).\n"
    'If no assistant message appears in the capture, return {"summary": "", "full": ""}. '
    "Output JSON only."
)


def clean_terminal_text(raw: str) -> str:
    text = ANSI_RE.sub("", raw or "").replace("\r", "")
    text = HC_NOTE_RE.sub("", text)
    lines = []
    for line in text.splitlines():
        stripped = line.rstrip()
        if RULE_RE.match(stripped.strip()):
            continue
        lines.append(stripped)
    joined = "\n".join(lines).strip()
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined[-14000:]


def to_speech_plain(text: str) -> str:
    t = re.sub(r"```.*?```", " Code block omitted. ", text, flags=re.DOTALL)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*([-*+]|\d+\.)\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"(\*\*|__|\*|_|~~)(\S.*?\S|\S)\1", r"\2", t)
    t = re.sub(r"\s*\n\s*", ". ", t.strip())
    t = re.sub(r"(\.\s*){2,}", ". ", t)
    t = re.sub(r"([!?:;,])\. ", r"\1 ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def parse_json_response(raw_out: str) -> dict[str, str] | None:
    s = (raw_out or "").strip()
    if not s:
        return None
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.DOTALL).strip()
    m = re.search(r"\{.*\}", s, flags=re.DOTALL)
    if m:
        s = m.group(0)
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    return {
        "summary": str(obj.get("summary") or "").strip(),
        "full": str(obj.get("full") or "").strip(),
    }


def fallback_extract(cleaned: str) -> dict[str, str]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", cleaned) if len(b.strip()) > 15]
    # Drop common TUI footer lines at the very end
    filtered = []
    for b in blocks:
        low = b.lower()
        if "ponytail:" in low or ("(bifrost)" in low and "tok" in low):
            continue
        filtered.append(b)
    if not filtered:
        return {"summary": "", "full": ""}
    tail = "\n".join(filtered[-4:])
    full = to_speech_plain(tail)[:4000]
    sentences = re.findall(r"[^.!?]+[.!?]*", full)
    summary = " ".join(s.strip() for s in sentences[:2] if s.strip())
    if len(full) > 400 and summary:
        summary += " The full reply is on screen."
    else:
        summary = full
    return {"summary": summary, "full": full}


def extract_last(raw_capture: str) -> dict[str, str]:
    cleaned = clean_terminal_text(raw_capture)
    if not cleaned:
        return {"summary": "", "full": ""}

    user_msg = (
        f"<terminal_scrollback>\n{cleaned}\n</terminal_scrollback>\n\nExtract the final assistant response as JSON."
    )

    if bifrost_common.has_tts_api_credentials() or bifrost_common.find_bifrost_key():
        try:
            out = bifrost_common.llm_complete(user_msg, SYSTEM_PROMPT, max_tokens=900, timeout=22)
            parsed = parse_json_response(out)
            if parsed is not None:
                return parsed
        except Exception as e:
            print(f"API extraction failed, falling back: {e}", file=sys.stderr)

    claude = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    if claude and os.path.exists(claude):
        cmd = [
            claude,
            "-p",
            "--model",
            os.environ.get("HERDR_VOICE_SUMMARY_MODEL", "haiku"),
            "--no-session-persistence",
            "--settings",
            '{"disableAllHooks": true}',
            "--tools",
            "",
            "--system-prompt",
            SYSTEM_PROMPT,
        ]
        env = dict(os.environ, HERDR_VOICE_SUMMARIZING="1")
        try:
            r = subprocess.run(cmd, check=False, input=user_msg, capture_output=True, text=True, timeout=22, env=env)
            if r.returncode == 0:
                parsed = parse_json_response(r.stdout)
                if parsed is not None:
                    return parsed
        except (OSError, subprocess.TimeoutExpired):
            pass

    return fallback_extract(cleaned)


def _read_cli_input(argv: list[str]) -> str:
    if argv[:1] == ["--input-file"]:
        if len(argv) != 2 or not argv[1]:
            print("usage: read_last.py --input-file PATH", file=sys.stderr)
            sys.exit(2)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(argv[1], flags)
        except OSError as exc:
            print(f"failed to open input file: {exc}", file=sys.stderr)
            sys.exit(2)
        try:
            st = os.fstat(fd)
        except OSError as exc:
            os.close(fd)
            print(f"failed to stat input file: {exc}", file=sys.stderr)
            sys.exit(2)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            print("failed to open input file: not a regular file", file=sys.stderr)
            sys.exit(2)
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if argv:
        return argv[0]
    if not sys.stdin.isatty():
        return sys.stdin.read()
    print(__doc__, file=sys.stderr)
    sys.exit(2)


def main() -> None:
    raw = _read_cli_input(sys.argv[1:])
    print(json.dumps(extract_last(raw)))


if __name__ == "__main__":
    main()
