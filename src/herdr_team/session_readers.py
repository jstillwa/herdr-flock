"""Cross-harness native session readers (pi, claude, codex, agy, opencode)."""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from herdr_team import _summary_extract as _summary_extract_mod
from herdr_team import _summary_extract_common as _summary_extract_common_mod
from herdr_team import session_conv as _session_conv_mod
from herdr_team._summary_extract import (
    _ext_find_agy_conv,
    _ext_find_claude_cwd,
    _ext_find_claude_verified,
    _ext_find_codex_cwd,
    _ext_find_codex_verified,
    _ext_find_opencode_verified_sid,
    _ext_find_pi_cwd,
    _ext_find_pi_verified,
)
from herdr_team._summary_extract_common import (
    _ext_extract_text,
    _ext_item_cwds,
    _ext_norm_cwds,
    _ext_sqlite_uri,
    _ext_tail_objs,
)
from herdr_team.herdr import HcRunner
from herdr_team.prompt_parsers import jsonl as _jsonl_mod
from herdr_team.prompt_parsers.jsonl import _slice_marked_source, encode_claude_project_dir, pi_dir_candidates
from herdr_team.session_conv import (
    CODEX_NOISE_RE,
    INTERRUPTED_OUTPUT,
    ChainEntry,
    Turn,
    TurnBuilder,
    env_lookup,
    find_session_path,
    home_dir,
    msg_blocks,
    parse_cursor_offset,
    raw_text,
    read_chained_turns,
    read_jsonl_lines,
    read_session_cwd,
    run_remote_json_script,
    safe_id,
    store_root,
    text_turn,
    tool_turn,
)


# --- BEGIN SESSION_READER ---
def read_pi_turns(path: Path, cursor: str = "", final: bool = True) -> tuple[list[Turn], str, bool]:
    """Read active-chain turns from a Pi JSONL session file after byte cursor."""
    raw_lines, size = read_jsonl_lines(path)
    objs: list[dict[str, Any]] = []
    entries: list[ChainEntry] = []
    for raw_line, start, end in raw_lines:
        try:
            obj = json.loads(raw_line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") == "session":
            continue
        typ = str(obj.get("type") or "")
        eid = str(obj.get("id") or "")
        parent = str(obj.get("parentId") or "")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        role = str(msg.get("role") or "")
        stop_reason = str(msg.get("stopReason") or "")
        failed = stop_reason in ("error", "aborted")
        is_content = typ == "message" and (role in ("user", "toolResult") or (role == "assistant" and not failed))
        done = typ == "message" and role == "assistant" and stop_reason != "toolUse"
        objs.append(obj)
        entries.append(
            ChainEntry(id=eid, parent=parent, start=start, end=end, leaf=bool(eid), content=is_content, done=done)
        )

    def _emit(idx: int, builder: TurnBuilder) -> None:
        msg = objs[idx].get("message") if isinstance(objs[idx].get("message"), dict) else {}
        role = str(msg.get("role") or "")
        if role == "toolResult":
            builder.result(str(msg.get("toolCallId") or ""), raw_text(msg.get("content")))
            return
        for blk in msg_blocks(msg):
            btype = blk.get("type")
            if btype == "text":
                builder.text(role, str(blk.get("text") or ""))
            elif btype == "toolCall":
                builder.call(str(blk.get("id") or ""), str(blk.get("name") or ""), raw_text(blk.get("arguments")))

    return read_chained_turns("pi", entries, size, cursor, final, _emit)


def claude_parse_entries(path: Path) -> tuple[list[dict[str, Any]], list[ChainEntry], int]:
    """Parse a Claude Code JSONL file into raw objects, chain entries, and byte size."""
    raw_lines, size = read_jsonl_lines(path)
    objs: list[dict[str, Any]] = []
    entries: list[ChainEntry] = []
    for raw_line, start, end in raw_lines:
        try:
            obj = json.loads(raw_line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        typ = str(obj.get("type") or "")
        uuid_str = str(obj.get("uuid") or "")
        parent = str(obj.get("parentUuid") or "") or str(obj.get("logicalParentUuid") or "")
        is_sidechain = bool(obj.get("isSidechain"))
        is_meta = bool(obj.get("isMeta"))
        is_summary = bool(obj.get("isCompactSummary"))
        is_api_error = bool(obj.get("isApiErrorMessage"))
        transcript_only = bool(obj.get("isVisibleInTranscriptOnly"))
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        model = str(msg.get("model") or "")
        stop_reason = str(msg.get("stop_reason") or "")
        is_content = (
            typ in ("user", "assistant")
            and not is_sidechain
            and not is_meta
            and not is_summary
            and not is_api_error
            and not transcript_only
            and model != "<synthetic>"
        )
        blocks = msg_blocks(msg)
        only_results = bool(blocks) and all(blk.get("type") == "tool_result" for blk in blocks)
        done = (
            typ == "assistant"
            and not is_sidechain
            and (is_api_error or (is_content and stop_reason not in ("", "tool_use", "pause_turn")))
        )
        objs.append(obj)
        entries.append(
            ChainEntry(
                id=uuid_str,
                parent=parent,
                start=start,
                end=end,
                leaf=bool(uuid_str) and not is_sidechain and typ != "progress",
                content=is_content,
                done=done,
                result=typ == "user" and is_content and only_results,
            )
        )
    return objs, entries, size


def read_claude_turns(path: Path, cursor: str = "", final: bool = True) -> tuple[list[Turn], str, bool]:
    """Read active-chain turns from a Claude Code JSONL session file after byte cursor."""
    objs, entries, size = claude_parse_entries(path)

    def _emit(idx: int, builder: TurnBuilder) -> None:
        obj = objs[idx]
        typ = str(obj.get("type") or "")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        for blk in msg_blocks(msg):
            btype = blk.get("type")
            if btype == "text":
                builder.text(typ, str(blk.get("text") or ""))
            elif btype == "tool_use":
                builder.call(str(blk.get("id") or ""), str(blk.get("name") or ""), raw_text(blk.get("input")))
            elif btype == "tool_result":
                builder.result(str(blk.get("tool_use_id") or ""), raw_text(blk.get("content")))

    return read_chained_turns("claude", entries, size, cursor, final, _emit)


def _codex_text(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts = [str(p["text"]) for p in val if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]]
        return "\n".join(parts) if parts else ""
    if isinstance(val, dict) and val.get("content") is not None:
        return _codex_text(val["content"])
    if val is None:
        return ""
    return json.dumps(val, separators=(",", ":"), ensure_ascii=False)


def read_codex_turns(path: Path, cursor: str = "", final: bool = True) -> tuple[list[Turn], str, bool]:
    """Read turns from a Codex rollout JSONL file after byte cursor."""
    off = parse_cursor_offset("codex", cursor)
    with path.open("rb") as fh:
        fh.seek(off)
        raw = fh.read()
    last_nl = raw.rfind(b"\n")
    data = raw[: last_nl + 1] if last_nl >= 0 else b""
    builder = TurnBuilder("codex")
    out: list[Turn] = []
    at = 0
    pos = 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        if nl < 0:
            break
        line = data[pos:nl].strip()
        pos = nl + 1
        if not line:
            continue
        try:
            rec = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        rtype = str(rec.get("type") or "")
        payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
        ptype = str(payload.get("type") or "")
        if rtype == "event_msg" and ptype in ("task_complete", "turn_aborted"):
            out.extend(builder.finish())
            builder = TurnBuilder("codex")
            at = pos
        elif rtype == "response_item":
            if ptype == "message" and str(payload.get("role") or "") in ("user", "assistant"):
                role = str(payload["role"])
                txt = _codex_text(payload.get("content"))
                if not (role == "user" and CODEX_NOISE_RE.match(txt.strip())):
                    builder.flush()
                    builder.text(role, txt)
            elif ptype.endswith("_call_output"):
                builder.result(str(payload.get("call_id") or ""), _codex_text(payload.get("output")))
            elif ptype.endswith("_call"):
                inp = payload.get("input")
                if inp is None or inp == "":
                    inp = payload.get("arguments")
                if inp is None or inp == "":
                    inp = payload.get("action")
                name = str(payload.get("name") or "") or ptype[: -len("_call")]
                builder.call(str(payload.get("call_id") or ""), name, _codex_text(inp))
    if final:
        out.extend(builder.finish())
        at = len(data)
    return out, str(off + at), False


def _agy_sqlite_connect(db: Path) -> sqlite3.Connection:
    if (db.parent / f"{db.name}-shm").exists():
        return sqlite3.connect(_ext_sqlite_uri(db, "mode=ro"), uri=True)
    return sqlite3.connect(_ext_sqlite_uri(db, "immutable=1"), uri=True)


def _extract_printable_runs(payload: bytes) -> list[str]:
    text = payload.decode("utf-8", errors="replace")
    runs: list[str] = []
    cur: list[str] = []
    for ch in text:
        if ch == "\ufffd" or (not ch.isprintable() and ch not in ("\n", "\t")):
            if cur:
                runs.append("".join(cur))
                cur.clear()
        else:
            cur.append(ch)
    if cur:
        runs.append("".join(cur))
    out: list[str] = []
    for run in runs:
        trimmed = run.strip()
        if len(trimmed) >= 8 and trimmed.count(" ") >= 2:
            out.append(trimmed.encode("utf-8")[:500].decode("utf-8", errors="ignore"))
    return out


def read_agy_turns(
    conv_id: str,
    cursor: str = "",
    *,
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
    db_path: Path | None = None,
) -> tuple[list[Turn], str, bool]:
    """Read lossy prose transcript from an Antigravity conversation SQLite database."""
    if not safe_id(conv_id):
        raise ValueError(f"bad agy conversation id {conv_id!r}")
    if cursor:
        try:
            from_idx = int(cursor)
        except ValueError as exc:
            raise ValueError(f"bad agy cursor {cursor!r}") from exc
    else:
        from_idx = -1

    base = home_dir(home, env)
    target_db = db_path or (base / ".gemini" / "antigravity-cli" / "conversations" / f"{conv_id}.db")
    if not target_db.is_file():
        raise FileNotFoundError(f"agy conversation {conv_id} not found: {target_db}")

    conn = _agy_sqlite_connect(target_db)
    try:
        rows = conn.execute("SELECT idx, step_payload FROM steps WHERE idx > ? ORDER BY idx", (from_idx,)).fetchall()
    finally:
        conn.close()

    next_cursor = cursor
    prose: list[str] = []
    for idx_val, blob in rows:
        next_cursor = str(idx_val)
        if isinstance(blob, (bytes, bytearray, memoryview)):
            prose.extend(_extract_printable_runs(bytes(blob)))
    if not prose:
        return [], next_cursor, False
    turn = text_turn("agy", "assistant", "[lossy agy transcript]\n" + "\n".join(prose))
    return ([turn] if turn.text else []), next_cursor, False


def _read_agy_transcript_jsonl(path: Path) -> list[Turn]:
    req_re = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
    turns: list[Turn] = []
    for obj in _ext_tail_objs(path):
        otype = str(obj.get("type") or obj.get("kind") or "").upper()
        if otype == "USER_INPUT" or isinstance(obj.get("userInput"), dict):
            ui = obj.get("userInput") if isinstance(obj.get("userInput"), dict) else obj
            if txt := _ext_extract_text(
                ui.get("userResponse") or ui.get("text") or ui.get("content") or obj.get("text")
            ):
                m = req_re.search(txt)
                clean = (
                    m.group(1).strip()
                    if m
                    else txt.replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "").strip()
                )
                if (t := text_turn("agy", "user", clean)) and t.text:
                    turns.append(t)
        elif otype == "PLANNER_RESPONSE" or isinstance(obj.get("plannerResponse"), dict):
            pr = obj.get("plannerResponse") if isinstance(obj.get("plannerResponse"), dict) else obj
            if (
                (txt := _ext_extract_text(pr.get("response") or pr.get("text") or pr.get("content") or obj.get("text")))
                and (t := text_turn("agy", "assistant", txt))
                and t.text
            ):
                turns.append(t)
    return turns


def _clean_opencode_env(env: dict[str, str] | list[str] | None) -> dict[str, str]:
    base = dict(os.environ)
    if isinstance(env, dict):
        base.update({str(k): str(v) for k, v in env.items()})
    elif isinstance(env, list):
        for kv in env:
            if isinstance(kv, str) and "=" in kv:
                k, v = kv.split("=", 1)
                base[k] = v
    for key in list(base):
        if key == "OPENCODE_CONFIG" or key.startswith("AGENT_SWAP_"):
            del base[key]
    base["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
    return base


def _run_opencode_export(
    session_id: str,
    *,
    cwd: str = "",
    bin_name: str = "opencode",
    env: dict[str, str] | list[str] | None = None,
) -> dict[str, Any]:
    if not safe_id(session_id):
        raise ValueError(f"bad opencode session id {session_id!r}")
    resolved_bin = shutil.which(bin_name) or bin_name
    clean_env = _clean_opencode_env(env)
    with tempfile.TemporaryDirectory(prefix="herdr-move-oc-") as tmpdir:
        out_path = Path(tmpdir) / "out.json"
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(str(out_path), flags, 0o600)
        try:
            proc = subprocess.run(
                [resolved_bin, "--pure", "export", session_id],
                cwd=cwd or None,
                stdout=fd,
                stderr=subprocess.PIPE,
                env=clean_env,
                timeout=60,
                check=False,
            )
        finally:
            os.close(fd)
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"opencode export {session_id}: exit {proc.returncode}: {err}")
        parsed = json.loads(out_path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(parsed, dict):
        raise RuntimeError("opencode export returned non-object JSON")
    return parsed


def read_opencode_turns(
    session_id: str,
    cursor: str = "",
    *,
    cwd: str = "",
    bin_name: str = "opencode",
    final: bool = True,
    env: dict[str, str] | list[str] | None = None,
) -> tuple[list[Turn], str, bool, str]:
    """Read turns from opencode via `opencode --pure export` (read-only)."""
    exported = _run_opencode_export(session_id, cwd=cwd, bin_name=bin_name, env=env)
    info = exported.get("info") if isinstance(exported.get("info"), dict) else {}
    session_dir = str(info.get("directory") or "").strip()
    messages = exported.get("messages") if isinstance(exported.get("messages"), list) else []

    turns: list[Turn] = []
    next_cursor = cursor
    found = cursor == ""
    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        minfo = msg.get("info") if isinstance(msg.get("info"), dict) else {}
        mid = str(minfo.get("id") or "")
        if cursor and mid <= cursor:
            if mid == cursor:
                found = True
            continue
        role = str(minfo.get("role") or "")
        mtime = minfo.get("time") if isinstance(minfo.get("time"), dict) else {}
        completed = mtime.get("completed") or 0
        if role == "assistant" and not completed and idx == len(messages) - 1 and not final:
            break
        next_cursor = mid
        if role == "assistant" and minfo.get("summary") is True:
            continue
        for part in msg.get("parts") or ():
            if not isinstance(part, dict):
                continue
            ptype = str(part.get("type") or "")
            if ptype == "text" and not part.get("synthetic"):
                if (t := text_turn("opencode", role, str(part.get("text") or ""))) and t.text:
                    turns.append(t)
            elif ptype == "tool":
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                status = str(state.get("status") or "")
                if status == "error":
                    out = str(state.get("error") or "")
                elif status != "completed":
                    out = INTERRUPTED_OUTPUT
                else:
                    out = str(state.get("output") or "")
                turns.append(tool_turn("opencode", str(part.get("tool") or ""), raw_text(state.get("input")), out))
    return turns, next_cursor, (not found), session_dir


def read_turns_for_session(
    harness: str,
    native_id: str,
    *,
    cwd: str = "",
    cursor: str = "",
    final: bool = True,
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
    bin_name: str = "opencode",
) -> tuple[list[Turn], str, bool]:
    """Read turns for a native session id using the target harness's reader."""
    if not safe_id(native_id):
        raise ValueError(f"unsafe session id {native_id!r}")
    if harness == "agy":
        return read_agy_turns(native_id, cursor=cursor, home=home, env=env)
    if harness == "opencode":
        turns, next_cur, rewound, _ = read_opencode_turns(
            native_id, cursor=cursor, cwd=cwd, bin_name=bin_name, final=final, env=env
        )
        return turns, next_cur, rewound
    path = find_session_path(harness, native_id, cwd=cwd, home=home, env=env)
    if path is None:
        raise FileNotFoundError(f"{harness} session {native_id!r} not found")
    if harness == "pi":
        return read_pi_turns(path, cursor=cursor, final=final)
    if harness == "claude":
        return read_claude_turns(path, cursor=cursor, final=final)
    if harness == "codex":
        return read_codex_turns(path, cursor=cursor, final=final)
    raise ValueError(f"unknown harness {harness!r}")


def _pick_unverified_cwd_file(
    files: list[Path], claimed: set[str], *, allow_unv: bool, cwd_shared: bool
) -> tuple[Path | None, bool]:
    avail = [p for p in files if str(p) not in claimed and str(p.resolve()) not in claimed]
    if not avail:
        return None, False
    if (cwd_shared or len(avail) > 1) and not allow_unv:
        return None, True
    return max(avail, key=lambda p: (p.stat().st_mtime, str(p))), False


def _find_codex_cwd_rollouts(
    item: dict[str, Any], *, home: Path, env: Any, claimed: set[str] | None = None
) -> list[Path]:
    sroot = Path(store_root("codex", home=home, env=env)) / "sessions"
    raw_cwds = _ext_item_cwds(item)
    if not sroot.is_dir() or not raw_cwds:
        return []
    skip = claimed or set()
    target_cwds = {nc for rc in raw_cwds for nc in _ext_norm_cwds(rc)}
    candidates = sorted(sroot.glob("*/*/*/rollout-*.jsonl"), key=lambda p: (p.stat().st_mtime, str(p)), reverse=True)
    return [c for c in candidates[:300] if str(c) not in skip and read_session_cwd(c) in target_cwds]


def _find_agy_history_conv(item: dict[str, Any], *, home: Path) -> str:
    hist = home / ".gemini" / "antigravity-cli" / "history.jsonl"
    raw_cwds = _ext_item_cwds(item)
    if not hist.is_file() or not raw_cwds:
        return ""
    target_cwds = {nc for rc in raw_cwds for nc in _ext_norm_cwds(rc)}
    conv = ""
    for obj in _ext_tail_objs(hist):
        ws = str(obj.get("workspace") or "").strip()
        cid = str(obj.get("conversationId") or "").strip()
        if cid and ws and ws in target_cwds:
            conv = cid
    return conv


def _find_opencode_cwd_sid(item: dict[str, Any], *, env: Any) -> str:
    xdg = env_lookup(env, "XDG_DATA_HOME").strip()
    db_path = (Path(xdg).expanduser() if xdg else home_dir(None, env) / ".local" / "share") / "opencode" / "opencode.db"
    raw_cwds = _ext_item_cwds(item)
    if not db_path.is_file() or not raw_cwds:
        return ""
    try:
        conn = sqlite3.connect(_ext_sqlite_uri(db_path), uri=True)
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(session)").fetchall()}
            dir_col = "directory" if "directory" in cols else "cwd"
            for raw_cwd in raw_cwds:
                if not (cwds := _ext_norm_cwds(raw_cwd)):
                    continue
                ph = ",".join("?" for _ in cwds)
                row = conn.execute(
                    f"SELECT id FROM session WHERE parent_id IS NULL AND time_archived IS NULL AND {dir_col} IN ({ph}) ORDER BY time_updated DESC LIMIT 1",  # nosec B608
                    cwds,
                ).fetchone()
                if row and row[0]:
                    return str(row[0]).strip()
        finally:
            conn.close()
    except sqlite3.Error:
        return ""
    return ""


def _resolve_jsonl_session(
    harness: str, item: dict[str, Any], *, cwd: str, home: Path, env: Any
) -> tuple[Path | None, str, bool]:
    explicit_path = str(item.get("session_path") or "").strip()
    explicit_id = str(item.get("session_id") or "").strip()
    if explicit_path and (cand := Path(explicit_path).expanduser()).is_file():
        return cand, (explicit_id or cand.stem), True
    claimed = {str(p).strip() for p in (item.get("claimed_paths") or ()) if str(p).strip()}
    allow_unv, cwd_shared = bool(item.get("allow_unverified", True)), bool(item.get("cwd_shared", False))
    blocked = set(_ext_item_cwds(item)) if (cwd_shared and not allow_unv) else set()
    if harness == "pi":
        if path := _ext_find_pi_verified(item):
            return path, path.name, True
        if explicit_id and (path := find_session_path("pi", explicit_id, cwd=cwd, home=home, env=env)):
            return path, explicit_id, True
        if cwd_shared and not allow_unv:
            return None, "session_ambiguous", False
        p_root = Path(store_root("pi", home=home, env=env)) if cwd else None
        for dname in pi_dir_candidates(cwd) if p_root else ():
            if (pdir := p_root / dname).is_dir() and (files := list(pdir.glob("*.jsonl"))):
                path, ambig = _pick_unverified_cwd_file(files, claimed, allow_unv=allow_unv, cwd_shared=cwd_shared)
                return (None, "session_ambiguous", False) if ambig else (path, (str(path) if path else ""), False)
        path = _ext_find_pi_cwd(item, blocked, claimed)
        return path, (str(path) if path else ""), False
    if harness == "claude":
        path, sid = _ext_find_claude_verified(item)
        if path is not None:
            return path, sid, True
        if explicit_id and (path := find_session_path("claude", explicit_id, cwd=cwd, home=home, env=env)):
            return path, explicit_id, True
        if cwd_shared and not allow_unv:
            return None, "session_ambiguous", False
        cdir = (
            Path(store_root("claude", home=home, env=env)) / "projects" / encode_claude_project_dir(cwd)
            if cwd
            else None
        )
        if cdir is not None and cdir.is_dir() and (files := list(cdir.glob("*.jsonl"))):
            path, ambig = _pick_unverified_cwd_file(files, claimed, allow_unv=allow_unv, cwd_shared=cwd_shared)
            return (None, "session_ambiguous", False) if ambig else (path, (path.stem if path else ""), False)
        path = _ext_find_claude_cwd(item, blocked, claimed)
        return path, (path.stem if path else ""), False
    if harness == "codex":
        if path := _ext_find_codex_verified(item):
            return path, path.stem, True
        if explicit_id and (path := find_session_path("codex", explicit_id, cwd=cwd, home=home, env=env)):
            return path, explicit_id, True
        if cwd_shared and not allow_unv:
            return None, "session_ambiguous", False
        rolls = _find_codex_cwd_rollouts(item, home=home, env=env, claimed=claimed)
        path, ambig = _pick_unverified_cwd_file(rolls, claimed, allow_unv=allow_unv, cwd_shared=cwd_shared)
        if ambig:
            return None, "session_ambiguous", False
        path = path or _ext_find_codex_cwd(item, blocked, claimed)
        return path, (path.stem if path else ""), False
    return None, "", False


def _err_result(harness: str, error: str, *, session_id: str = "", verified: bool = False) -> dict[str, Any]:
    return {
        "ok": False,
        "harness": harness,
        "session_id": session_id,
        "error": error,
        "turns": [],
        "session_verified": verified,
    }


def _ok_result(
    harness: str,
    *,
    session_id: str,
    session_path: str,
    verified: bool,
    session_cwd: str,
    turns: list[Turn],
    cursor: str,
    rewound: bool,
) -> dict[str, Any]:
    return {
        "ok": True,
        "harness": harness,
        "session_id": session_id,
        "session_path": session_path,
        "session_verified": verified,
        "session_cwd": session_cwd,
        "turns": [t.to_dict() for t in turns],
        "cursor": cursor,
        "rewound": rewound,
        "error": "",
    }


def _extract_opencode_payload(
    payload: dict[str, Any], *, cwd: str, final: bool, cursor: str, env: Any
) -> dict[str, Any]:
    sid = _ext_find_opencode_verified_sid(payload)
    verified = bool(sid)
    if not sid:
        sid = _find_opencode_cwd_sid(payload, env=env)
    if not sid:
        return _err_result("opencode", "session_not_found")
    try:
        turns, next_cur, rewound, sdir = read_opencode_turns(
            sid, cursor=cursor, cwd=cwd, bin_name=str(payload.get("bin") or "opencode"), final=final, env=env
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return _err_result("opencode", str(exc), session_id=sid, verified=verified)
    return _ok_result(
        "opencode",
        session_id=sid,
        session_path="",
        verified=verified,
        session_cwd=sdir or cwd,
        turns=turns,
        cursor=next_cur,
        rewound=rewound,
    )


def _extract_agy_payload(payload: dict[str, Any], *, cwd: str, cursor: str, home: Path, env: Any) -> dict[str, Any]:
    conv = _ext_find_agy_conv(payload)
    verified = bool(conv)
    if not conv:
        explicit_sid = str(payload.get("session_id") or "").strip()
        if safe_id(explicit_sid):
            conv, verified = explicit_sid, True
        else:
            conv = _find_agy_history_conv(payload, home=home)
    if not conv:
        return _err_result("agy", "session_not_found")
    tpath = next(
        (
            home / ".gemini" / sub / conv / ".system_generated" / "logs" / "transcript.jsonl"
            for sub in ("antigravity/brain", "antigravity-cli/brain", "brain")
            if (home / ".gemini" / sub / conv / ".system_generated" / "logs" / "transcript.jsonl").is_file()
        ),
        None,
    )
    if tpath is not None and not cursor and (t_turns := _read_agy_transcript_jsonl(tpath)):
        return _ok_result(
            "agy",
            session_id=conv,
            session_path=str(tpath),
            verified=verified,
            session_cwd=cwd,
            turns=t_turns,
            cursor="",
            rewound=False,
        )
    try:
        turns, next_cur, rewound = read_agy_turns(conv, cursor=cursor, home=home, env=env)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return _err_result("agy", str(exc), session_id=conv, verified=verified)
    db_path = str(home / ".gemini" / "antigravity-cli" / "conversations" / f"{conv}.db")
    return _ok_result(
        "agy",
        session_id=conv,
        session_path=db_path,
        verified=verified,
        session_cwd=cwd,
        turns=turns,
        cursor=next_cur,
        rewound=rewound,
    )


def extract_session_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Locate a terminal's native session and extract normalized canonical Turn records."""
    harness = str(payload.get("harness") or "").strip().lower()
    if harness not in ("pi", "claude", "codex", "agy", "opencode"):
        return _err_result(harness, f"unsupported harness {harness!r}")
    final = bool(payload.get("final", True))
    cursor = str(payload.get("cursor") or "")
    env = payload.get("env")
    home = home_dir(payload.get("home"), env)
    cwds = _ext_item_cwds(payload)
    cwd = cwds[0] if cwds else ""

    if harness == "opencode":
        return _extract_opencode_payload(payload, cwd=cwd, final=final, cursor=cursor, env=env)
    if harness == "agy":
        return _extract_agy_payload(payload, cwd=cwd, cursor=cursor, home=home, env=env)

    path, sid, verified = _resolve_jsonl_session(harness, payload, cwd=cwd, home=home, env=env)
    if path is None or not path.is_file():
        return _err_result(harness, "session_ambiguous" if sid == "session_ambiguous" else "session_not_found")
    reader = {"pi": read_pi_turns, "claude": read_claude_turns, "codex": read_codex_turns}[harness]
    try:
        turns, next_cur, rewound = reader(path, cursor=cursor, final=final)
    except (OSError, ValueError) as exc:
        return _err_result(harness, str(exc), session_id=sid, verified=verified)
    return _ok_result(
        harness,
        session_id=sid,
        session_path=str(path),
        verified=verified,
        session_cwd=read_session_cwd(path) or cwd,
        turns=turns,
        cursor=next_cur,
        rewound=rewound,
    )


# --- END SESSION_READER ---


@functools.lru_cache(maxsize=1)
def build_remote_reader_script() -> str:
    """Assemble the self-contained Python session-reader script for hc_exec_python_script()."""
    preamble = (
        "from __future__ import annotations\n\n"
        "import json, os, posixpath, re, shutil, sqlite3, subprocess, sys, tempfile\n"
        "from collections.abc import Sequence\n"
        "from dataclasses import dataclass\n"
        "from pathlib import Path\n"
        "from typing import Any\n\n"
    )
    parts = [
        preamble,
        _slice_marked_source(_jsonl_mod.__file__, "SESSION_DIRS"),
        _slice_marked_source(_summary_extract_common_mod.__file__, "EXTRACTOR_COMMON"),
        _slice_marked_source(_summary_extract_mod.__file__, "EXTRACTOR"),
        _slice_marked_source(_session_conv_mod.__file__, "SESSION_CONV"),
        _slice_marked_source(__file__, "SESSION_READER"),
        "print(json.dumps(extract_session_payload(json.loads(sys.stdin.read()))))\n",
    ]
    return "\n\n".join(parts)


def run_session_read(
    payload: dict[str, Any],
    *,
    on: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Run session extraction locally or remotely via hc_exec_python_script()."""
    if on in (None, "local"):
        return extract_session_payload(payload)
    return run_remote_json_script(
        build_remote_reader_script(),
        payload,
        on=on,
        runner=runner,
        error_extra={"turns": []},
    )
