#!/usr/bin/env python3
"""Claude Code hooks: read Claude's last reply, and anything it waits on, aloud.

Stop hook:                             speak-reply.py
PreToolUse hook (AskUserQuestion):     speak-reply.py --ask      the question and its options
Notification hook:                     speak-reply.py --notify   e.g. a permission prompt
UserPromptSubmit hook, and PostToolUse
hook (AskUserQuestion):                speak-reply.py --stop     you answered: stop talking
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

DATA = os.environ.get("HERDR_VOICE_HOME", os.path.expanduser("~/.local/share/herdr-voice-agent"))
SPOOL = os.path.join(DATA, "spool")
HEARTBEAT = os.path.join(SPOOL, ".heartbeat")


def last_reply(payload: dict) -> str:
    text = payload.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text
    path = payload.get("transcript_path")
    if not path or not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        msg = entry.get("message") or {}
        if entry.get("type") != "assistant" or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        parts = [c.get("text", "") for c in content or [] if c.get("type") == "text"]
        if any(p.strip() for p in parts):
            return "\n".join(parts)
    return ""


def to_speech(md: str) -> str:
    t = re.sub(r"```.*?```", " Code block omitted. ", md, flags=re.DOTALL)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"^\s*\|?[-:| ]+\|[-:| ]*$", "", t, flags=re.MULTILINE)
    t = t.replace("|", ", ")
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*([-*+]|\d+\.)\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*>\s?", "", t, flags=re.MULTILINE)
    t = re.sub(r"(\*\*|__|\*|_|~~)(\S.*?\S|\S)\1", r"\2", t)
    t = re.sub(r"\s*\n\s*", ". ", t.strip())
    t = re.sub(r"(\.\s*){2,}", ". ", t)
    t = re.sub(r"([!?:;,])\. ", r"\1 ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def mod_running() -> bool:
    try:
        return time.time() - os.path.getmtime(HEARTBEAT) < 60
    except OSError:
        return False


def safe_spool_name(terminal: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", terminal)


def hand_to_mod(event: dict) -> bool:
    terminal = os.environ.get("HC_TERMINAL_ID")
    if not terminal or not mod_running():
        return False
    event = dict(event, terminal=terminal, id=f"{time.time_ns()}")
    os.umask(0o077)
    os.makedirs(SPOOL, exist_ok=True)
    stem = safe_spool_name(terminal)
    tmp = os.path.join(SPOOL, f".{stem}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(event, f)
    os.replace(tmp, os.path.join(SPOOL, f"{stem}.json"))
    return True


def question_text(payload: dict) -> tuple[str, str]:
    questions = (payload.get("tool_input") or {}).get("questions") or []
    short, full = [], []
    for n, q in enumerate(questions, 1):
        ask = (f"Question {n} of {len(questions)}: " if len(questions) > 1 else "Question: ") + q.get(
            "question", ""
        ).strip()
        if q.get("multiSelect"):
            ask += " You can pick more than one."
        short.append(ask)
        full.append(ask)
        for i, option in enumerate(q.get("options") or [], 1):
            label = re.sub(r"\s*\((recommended)\)", r", \1", option.get("label", ""), flags=re.IGNORECASE).strip()
            short.append(f"Option {i}: {label}.")
            full.append(f"Option {i}: {label}. {option.get('description', '').strip()}".strip())
    return to_speech("\n".join(short)), to_speech("\n".join(full))


def text_before_question(payload: dict) -> str:
    path = payload.get("transcript_path")
    if not path or not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()[-200:]
    parts, seen_question = [], False
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        msg = entry.get("message") or {}
        if entry.get("type") not in ("assistant", "user"):
            continue
        content = msg.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        kinds = {b.get("type") for b in blocks if isinstance(b, dict)}
        if entry["type"] == "assistant" and kinds <= {"thinking", "redacted_thinking"}:
            continue
        if entry["type"] == "assistant" and "tool_use" in kinds and not parts and not seen_question:
            seen_question = True
            continue
        if entry["type"] == "assistant" and kinds == {"text"}:
            parts.insert(0, "\n".join(b.get("text", "") for b in blocks))
            continue
        break
    return "\n".join(parts).strip()


def notification_text(payload: dict) -> str:
    kind = payload.get("notification_type") or ""
    message = (payload.get("message") or "").strip()
    if kind in ("idle_prompt", "auth_success") or (not kind and "waiting for your input" in message.lower()):
        return ""
    return to_speech(message)


def speak_directly(text: str) -> None:
    if sys.platform == "darwin" and shutil.which("say"):
        cmd = ["say"]
        if os.environ.get("SPEAK_VOICE"):
            cmd += ["-v", os.environ["SPEAK_VOICE"]]
        subprocess.run(cmd + ["--", text], check=False)
        return
    if shutil.which("spd-say"):
        cmd = ["spd-say"]
        if os.environ.get("SPEAK_VOICE"):
            cmd += ["-t", os.environ["SPEAK_VOICE"]]
        if os.environ.get("SPEAK_RATE"):
            cmd += ["-r", os.environ["SPEAK_RATE"]]
        subprocess.run(cmd + ["--", text], check=False)


def main() -> None:
    if os.environ.get("HERDR_VOICE_SUMMARIZING"):
        return
    if "--stop" in sys.argv:
        if not hand_to_mod({"kind": "stop"}) and shutil.which("spd-say"):
            subprocess.run(["spd-say", "-C"], check=False)
        return
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        payload = {}
    if "--ask" in sys.argv or "--notify" in sys.argv:
        short, full = question_text(payload) if "--ask" in sys.argv else (notification_text(payload), "")
        if not short:
            return
        raw = text_before_question(payload) if "--ask" in sys.argv else ""
        intro = to_speech(raw)
        event = {
            "kind": "say",
            "text": short,
            "full": f"{intro} {full or short}".strip(),
            "intro": intro,
            "raw": raw[:12000],
        }
        if not hand_to_mod(event):
            speak_directly(f"{intro} {short}".strip()[:1500])
        return
    raw = last_reply(payload)
    text = to_speech(raw)
    if not text:
        return

    def cut(limit: int) -> str:
        return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + ". Message truncated."

    if hand_to_mod({"kind": "say", "text": cut(int(os.environ.get("SPEAK_MAX_CHARS", "6000"))), "raw": raw[:12000]}):
        return
    speak_directly(cut(1500))


if __name__ == "__main__":
    main()
