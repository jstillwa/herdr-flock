#!/usr/bin/env python3
"""Turns an agent's reply into a short spoken summary via API (with claude CLI fallback).

summarize.py REPLY     prints the summary; exits 1 when it can't make one
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common

PROMPT = (
    "You turn a coding agent's reply into a short spoken summary for someone listening, not reading. "
    "Plain sentences only: no markdown, lists, code, file paths, URLs or symbols. "
    "At most three sentences and 60 words. Lead with the outcome. "
    "Keep anything the listener must decide or do, and any question the agent asks. "
    "Keep the agent's first-person voice and don't change who does what. "
    "Use the language the reply is written in. Output only the summary."
)
DATA = os.environ.get("HERDR_VOICE_HOME", os.path.expanduser("~/.local/share/herdr-voice-agent"))


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        print(__doc__, file=sys.stderr)
        sys.exit(2)

    reply = sys.argv[1]
    if bifrost_common.has_tts_api_credentials() or bifrost_common.find_bifrost_key():
        try:
            summary = bifrost_common.bifrost_summarize(reply, PROMPT)
            if summary:
                print(summary)
                return
        except Exception as e:
            print(f"API summary failed, trying claude CLI: {e}", file=sys.stderr)

    claude = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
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
        PROMPT,
    ]
    env = dict(os.environ, HERDR_VOICE_SUMMARIZING="1")
    os.makedirs(DATA, exist_ok=True)
    try:
        r = subprocess.run(cmd, check=False, input=reply, capture_output=True, text=True, timeout=25, cwd=DATA, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit(f"summary failed: {e}")
    summary = r.stdout.strip()
    if r.returncode != 0 or not summary:
        sys.exit(f"summary failed: {r.stderr.strip()[-300:]}")
    print(summary)


if __name__ == "__main__":
    main()
