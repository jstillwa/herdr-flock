"""Shared text/chat extraction helpers for terminal transcript extraction."""

from __future__ import annotations

import json
import os
import posixpath
from pathlib import Path
from typing import Any


# --- BEGIN EXTRACTOR_COMMON ---
def _ext_home_dir() -> Path:
    for key in ("HOME", "USERPROFILE"):
        if val := (os.environ.get(key) or "").strip():
            return Path(val)
    return Path.home()


def _ext_expand_path(raw: str) -> Path:
    if raw == "~":
        return _ext_home_dir()
    if raw.startswith(("~/", "~\\")):
        return _ext_home_dir() / raw[2:]
    return Path(raw).expanduser()


def _ext_sqlite_uri(path: Path, query: str = "mode=ro") -> str:
    return f"{path.resolve().as_uri()}?{query}"


def _ext_norm_cwds(cwd: str) -> list[str]:
    cleaned = (cwd or "").strip()
    if not cleaned:
        return []
    if cleaned.startswith("/"):
        out = [posixpath.normpath(cleaned).rstrip("/") or "/"]
        if os.name == "nt":
            return out
        try:
            if (res := os.path.realpath(cleaned).rstrip("/") or "/") not in out:
                out.append(res)
        except OSError:
            pass
        return out
    out = [os.path.normpath(cleaned)]
    try:
        if (res := os.path.realpath(cleaned)) not in out:
            out.append(res)
    except OSError:
        pass
    return out


def _ext_item_cwds(item: dict[str, Any]) -> list[str]:
    raw_list = item.get("cwds") if isinstance(item.get("cwds"), list) else []
    ordered = [str(c).strip() for c in raw_list if isinstance(c, str) and c.strip()]
    if (fallback := str(item.get("cwd") or "").strip()) and fallback not in ordered:
        ordered.append(fallback)
    return ordered


def _ext_file_check(
    path: Path | None,
    item: dict[str, Any],
    force: bool,
    *,
    session_id: str = "",
    session_verified: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    if path is None or not path.is_file():
        return "", {"sig": "", "events": [], "transcript": "", "session_id": "", "session_verified": False}
    try:
        st = path.stat()
        sig = f"{path}:{st.st_size}:{st.st_mtime}"
    except OSError:
        return "", {"sig": "", "events": [], "transcript": "", "session_id": "", "session_verified": False}
    eff_sid = session_id or str(path)
    cached_sid = str(item.get("cached_session_id") or "")
    sid_match = not cached_sid or cached_sid == eff_sid
    if sig and not force and sid_match and sig == str(item.get("cached_sig") or ""):
        return sig, {"unchanged": True, "sig": sig}
    return sig, None


def _ext_tail_objs(path: Path, max_bytes: int = 4 << 20) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            start = max(0, fh.tell() - max_bytes)
            fh.seek(start)
            if start > 0:
                fh.readline()
            raw = fh.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if s := line.strip():
            try:
                if isinstance(obj := json.loads(s), dict):
                    out.append(obj)
            except ValueError:
                continue
    return out


def _ext_collapse(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: max(0, limit - 3)].rstrip() + "..."


def _ext_extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            b.strip() if isinstance(b, str) else b["text"].strip()
            for b in content
            if (isinstance(b, str) and b.strip())
            or (
                isinstance(b, dict)
                and b.get("type") in (None, "text", "input_text", "output_text")
                and isinstance(b.get("text"), str)
                and b["text"].strip()
            )
        ]
        return "\n".join(parts).strip()
    return ""


def _ext_tool_hint(name: str, args: Any) -> str:
    clean_name = (name or "tool").strip()
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    hint = next(
        (
            _ext_collapse(args[k], 80)
            for k in ("command", "cmd", "file_path", "path", "pattern", "query", "url", "description")
            if isinstance(args, dict) and isinstance(args.get(k), str) and args[k].strip()
        ),
        "",
    )
    return _ext_collapse(f"{clean_name}({hint})" if hint else clean_name, 120)


def _ext_parse_chat_objs(objs: list[dict[str, Any]], *, skip_xml_user: bool = False) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for obj in objs:
        if skip_xml_user and (obj.get("isSidechain") is True or obj.get("isMeta") is True):
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        role = str(msg.get("role") or (obj.get("type") if skip_xml_user else "") or "").lower()
        content = msg.get("content")
        if role == "user":
            if (txt := _ext_extract_text(content)) and not (skip_xml_user and txt.lstrip().startswith("<")):
                events.append(("USER", txt))
        elif role == "assistant":
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                        events.append(("AGENT", block["text"].strip()))
                    elif btype in ("toolCall", "tool_use"):
                        args = block.get("arguments") if "arguments" in block else block.get("input")
                        events.append(("TOOL", _ext_tool_hint(str(block.get("name") or ""), args)))
            elif txt := _ext_extract_text(content):
                events.append(("AGENT", txt))
    return events


def _ext_trim_window(events: list[tuple[str, str]], max_turns: int) -> str:
    if not events:
        return ""
    eff = max(1, int(max_turns or 3))
    u_idx = [i for i, (kind, _) in enumerate(events) if kind == "USER"]
    window = events[u_idx[-eff] :] if len(u_idx) >= eff else events
    limits = {"USER": 1500, "AGENT": 800, "TOOL": 120}
    joined = "\n".join(f"{k}: {_ext_collapse(t, limits.get(k, 800))}" for k, t in window if t.strip())
    return joined[-12000:] if len(joined) > 12000 else joined


def _ext_heuristic(events: list[tuple[str, str]], status: str, status_msg: str) -> dict[str, str]:
    first_u = next((t for k, t in events if k == "USER" and t.strip()), "")
    last_a = next((t for k, t in reversed(events) if k == "AGENT" and t.strip()), "")
    tools = [t for k, t in events if k == "TOOL" and t.strip()]
    task = _ext_collapse(first_u, 110) if first_u else "(no prompt yet)"
    done = (
        _ext_collapse(last_a, 110)
        if last_a
        else (_ext_collapse("Tools: " + ", ".join(tools[-3:]), 110) if tools else "Session started")
    )
    st = (status or "").strip().lower()
    if st == "blocked":
        now = _ext_collapse(f"Waiting on human: {status_msg}" if status_msg else "Waiting on human input", 110)
    elif st in ("working", "running"):
        now = _ext_collapse(f"Running {tools[-1]}" if events and events[-1][0] == "TOOL" else "Working on task", 110)
    elif st in ("idle", "done"):
        now = "Waiting for next instruction"
    else:
        now = (
            _ext_collapse(f"Last tool: {tools[-1]}", 110) if (events and events[-1][0] == "TOOL") else "Active session"
        )
    return {"task": task, "done": done, "now": now}


def _ext_realpath_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _ext_argv_flag_value(item: dict[str, Any], *flags: str) -> str:
    raw_argv = item.get("fg_argv") if isinstance(item.get("fg_argv"), list) else []
    argv = [str(a) for a in raw_argv]
    for idx, tok in enumerate(argv):
        for flag in flags:
            if tok == flag and idx + 1 < len(argv):
                val = argv[idx + 1].strip()
                if val and not val.startswith("-"):
                    return val
            if tok.startswith(f"{flag}=") and len(flag) > 2:
                val = tok.split("=", 1)[1].strip()
                if val:
                    return val
    return ""


# --- END EXTRACTOR_COMMON ---
