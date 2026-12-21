"""Multi-harness coding-agent transcript extractor (runs locally or via stdin on remotes)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from herdr_team._summary_extract_common import (
    _ext_argv_flag_value,
    _ext_collapse,
    _ext_expand_path,
    _ext_extract_text,
    _ext_file_check,
    _ext_heuristic,
    _ext_home_dir,
    _ext_item_cwds,
    _ext_norm_cwds,
    _ext_parse_chat_objs,
    _ext_realpath_key,
    _ext_sqlite_uri,
    _ext_tail_objs,
    _ext_tool_hint,
    _ext_trim_window,
)
from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir, pi_dir_candidates

# --- BEGIN EXTRACTOR ---
_PI_MAP_MAX_BYTES = 65536
_PI_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_CODEX_VALUE_FLAGS = frozenset(
    {
        "-m",
        "--model",
        "-c",
        "--config",
        "-s",
        "--sandbox",
        "-a",
        "--ask-for-approval",
        "-p",
        "--profile",
        "-C",
        "--cd",
        "-i",
        "--image",
        "-o",
        "--output-last-message",
        "--add-dir",
        "--enable",
        "--disable",
        "--local-provider",
        "--output-schema",
        "--color",
        "--session",
        "--session-id",
    }
)


def _ext_pi_map_pid_alive(pid: int) -> bool:
    if pid <= 0 or os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _ext_is_secure_pi_path(st: os.stat_result, *, is_dir: bool) -> bool:
    import stat

    m = st.st_mode
    type_ok = not stat.S_ISLNK(m) and (stat.S_ISDIR(m) if is_dir else stat.S_ISREG(m))
    return type_ok and (not hasattr(os, "getuid") or st.st_uid == os.getuid()) and (os.name == "nt" or not (m & 0o077))


def _ext_open_pi_map(map_dir: Path, name: str) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    dir_fd = -1
    try:
        if os.name != "nt" and os.open in os.supports_dir_fd:
            dflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
            dir_fd = os.open(map_dir, dflags)
            return os.open(name, flags, dir_fd=dir_fd) if _ext_is_secure_pi_path(os.fstat(dir_fd), is_dir=True) else -1
        if not _ext_is_secure_pi_path(os.lstat(map_dir), is_dir=True):
            return -1
        mf = map_dir / name
        if os.name == "nt" and not _ext_is_secure_pi_path(os.lstat(mf), is_dir=False):
            return -1
        return os.open(mf, flags)
    except OSError:
        return -1
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)


def _ext_read_secure_pi_map(
    map_dir: Path, name: str, *, is_pid_file: bool, bare_id: str, pids: list[int]
) -> Path | None:
    import stat

    if (fd := _ext_open_pi_map(map_dir, name)) < 0:
        return None
    try:
        st = os.fstat(fd)
        if not _ext_is_secure_pi_path(st, is_dir=False) or st.st_size > _PI_MAP_MAX_BYTES:
            return None
        raw_bytes = b""
        while len(raw_bytes) <= _PI_MAP_MAX_BYTES and (chunk := os.read(fd, _PI_MAP_MAX_BYTES + 1 - len(raw_bytes))):
            raw_bytes += chunk
        if len(raw_bytes) > _PI_MAP_MAX_BYTES:
            return None
        raw = raw_bytes.decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    try:
        meta = json.loads(raw) if raw.startswith("{") else None
    except ValueError:
        return None
    mp = meta.get("pid") if isinstance(meta, dict) else None
    if not isinstance(mp, int) or isinstance(mp, bool) or mp <= 0:
        return None
    if is_pid_file and str(mp) != name:
        return None
    if not is_pid_file:
        raw_hc_id = meta.get("hcTerminalId")
        clean_hc_id = raw_hc_id.strip() if isinstance(raw_hc_id, str) else ""
        if (raw_hc_id is not None and clean_hc_id != bare_id) or (
            mp not in pids if pids else (clean_hc_id != bare_id or not _ext_pi_map_pid_alive(mp))
        ):
            return None
    raw_sf = meta.get("sessionFile") or meta.get("session_file") or meta.get("path")
    if not isinstance(raw_sf, str) or not (sf := raw_sf.strip()):
        return None
    cand = _ext_expand_path(sf)
    try:
        cst = os.lstat(cand)
        ok = not stat.S_ISLNK(cst.st_mode) and stat.S_ISREG(cst.st_mode)
        return cand if ok and (not hasattr(os, "getuid") or cst.st_uid == os.getuid()) else None
    except OSError:
        return None


def _ext_find_pi_verified(item: dict[str, Any]) -> Path | None:
    uid_dir = f"/run/user/{os.getuid()}" if hasattr(os, "getuid") else None
    rdirs = list(
        dict.fromkeys(
            d
            for d in (
                os.environ.get("XDG_RUNTIME_DIR"),
                uid_dir,
                os.environ.get("TMPDIR"),
                tempfile.gettempdir(),
                "/tmp",
            )
            if d
        )
    )
    pids = [
        item[k]
        for k in ("fg_pid", "pid")
        if isinstance(item.get(k), int) and not isinstance(item.get(k), bool) and item[k] > 0
    ]
    raw_bare = str(item.get("bare_id") or "").strip()
    bare_id = raw_bare if raw_bare and raw_bare not in (".", "..") and _PI_SAFE_ID_RE.fullmatch(raw_bare) else ""
    names: list[tuple[str, bool]] = [(str(p), True) for p in pids] + ([(f"hc-{bare_id}", False)] if bare_id else [])
    for rdir in rdirs:
        for name, is_pid_file in names:
            if cand := _ext_read_secure_pi_map(
                Path(rdir) / "herdr-pi", name, is_pid_file=is_pid_file, bare_id=bare_id, pids=pids
            ):
                return cand
    return None


def _ext_find_pi_cwd(item: dict[str, Any], blocked_cwds: set[str], claimed: set[str]) -> Path | None:
    sroot = _ext_home_dir() / ".pi" / "agent" / "sessions"
    if not sroot.is_dir():
        return None
    for raw_cwd in _ext_item_cwds(item):
        norm_list = [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked_cwds]
        if not norm_list:
            continue
        files: list[Path] = []
        for norm_cwd in norm_list:
            cands = pi_dir_candidates(norm_cwd)
            if not cands:
                continue
            primary_dir = sroot / cands[0]
            primary_files = list(primary_dir.glob("*.jsonl")) if primary_dir.is_dir() else []
            if primary_files:
                files.extend(primary_files)
            elif len(cands) > 1 and (fallback_dir := sroot / cands[1]).is_dir():
                files.extend(fallback_dir.glob("*.jsonl"))
        if files:
            cand = max(files, key=lambda p: (p.stat().st_mtime, str(p)))
            if _ext_realpath_key(cand) not in claimed:
                return cand
    return None


def _ext_extract_pi(
    item: dict[str, Any],
    max_turns: int,
    force: bool,
    *,
    resolved: tuple[Path | None, bool] | None = None,
) -> dict[str, Any]:
    if resolved is not None:
        path, verified = resolved
    else:
        path = _ext_find_pi_verified(item)
        verified = path is not None
        if path is None:
            path = _ext_find_pi_cwd(item, set(), set())
    sid = str(path) if path is not None else ""
    sig, early = _ext_file_check(path, item, force, session_id=sid, session_verified=verified)
    if early is not None:
        return early
    assert path is not None
    raw_objs = _ext_tail_objs(path)
    by_id = {str(o["id"]): o for o in raw_objs if o.get("id") is not None}
    if raw_objs and (raw_objs[-1].get("id") is not None or raw_objs[-1].get("parentId") is not None):
        branch, seen, cur = [], set(), raw_objs[-1]
        while cur is not None:
            branch.append(cur)
            if cur.get("id") is not None:
                seen.add(str(cur["id"]))
            pid = cur.get("parentId")
            if pid is None or str(pid) in seen:
                break
            cur = by_id.get(str(pid))
        branch.reverse()
    else:
        branch = raw_objs
    events = _ext_parse_chat_objs(branch, skip_xml_user=False)
    return _ext_res(sig, events, max_turns, sid, verified)


def _ext_find_claude_verified(item: dict[str, Any]) -> tuple[Path | None, str]:
    hdir = _ext_home_dir()
    sdir, pdir = hdir / ".claude" / "sessions", hdir / ".claude" / "projects"
    cwds = _ext_item_cwds(item)
    for k in ("fg_pid", "pid"):
        raw_pid = item.get(k)
        if (
            not isinstance(raw_pid, int)
            or isinstance(raw_pid, bool)
            or raw_pid <= 0
            or not (mf := sdir / f"{raw_pid}.json").is_file()
        ):
            continue
        try:
            meta = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and pdir.is_dir():
            mp = meta.get("pid")
            if isinstance(mp, int) and not isinstance(mp, bool) and mp != raw_pid:
                continue
            sid = str(meta.get("sessionId") or meta.get("session_id") or "").strip()
            mcwd = str(meta.get("cwd") or (cwds[0] if cwds else "")).strip()
            if sid:
                for c in _ext_norm_cwds(mcwd):
                    if (cand := pdir / encode_claude_project_dir(c) / f"{sid}.jsonl").is_file():
                        return cand, sid
                if hits := list(pdir.glob(f"*/{sid}.jsonl")):
                    return hits[0], sid
    return None, ""


def _ext_find_claude_cwd(item: dict[str, Any], blocked_cwds: set[str], claimed: set[str]) -> Path | None:
    pdir = _ext_home_dir() / ".claude" / "projects"
    if not pdir.is_dir():
        return None
    for raw_cwd in _ext_item_cwds(item):
        norm_list = [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked_cwds]
        files = [
            f
            for c in norm_list
            if (pdir / encode_claude_project_dir(c)).is_dir()
            for f in (pdir / encode_claude_project_dir(c)).glob("*.jsonl")
        ]
        if files:
            cand = max(files, key=lambda p: (p.stat().st_mtime, str(p)))
            if _ext_realpath_key(cand) not in claimed:
                return cand
    return None


def _ext_extract_claude(
    item: dict[str, Any],
    max_turns: int,
    force: bool,
    *,
    resolved: tuple[Path | None, str, bool] | None = None,
) -> dict[str, Any]:
    if resolved is not None:
        path, sid, verified = resolved
    else:
        path, sid = _ext_find_claude_verified(item)
        verified = path is not None
        if path is None:
            path = _ext_find_claude_cwd(item, set(), set())
            sid = path.stem if path is not None else ""
    eff_sid = sid or (path.stem if path is not None else "")
    sig, early = _ext_file_check(path, item, force, session_id=eff_sid, session_verified=verified)
    if early is not None:
        return early
    assert path is not None
    events = _ext_parse_chat_objs(_ext_tail_objs(path), skip_xml_user=True)
    return _ext_res(sig, events, max_turns, eff_sid, verified)


def _ext_push_codex_event(events: list[tuple[str, str]], kind: str, txt: str) -> None:
    if txt and (not events or events[-1] != (kind, txt)):
        events.append((kind, txt))


def _ext_parse_codex_objs(objs: list[dict[str, Any]]) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for obj in objs:
        otype = str(obj.get("type") or "")
        p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if otype == "response_item" and p:
            ptype = str(p.get("type") or "")
            if ptype == "message":
                role = str(p.get("role") or "").lower()
                txt = _ext_extract_text(p.get("content") or p.get("text"))
                if role == "user" and txt and not txt.lstrip().startswith("<"):
                    _ext_push_codex_event(events, "USER", txt)
                elif role == "assistant" and txt:
                    _ext_push_codex_event(events, "AGENT", txt)
            elif ptype == "function_call":
                _ext_push_codex_event(events, "TOOL", _ext_tool_hint(str(p.get("name") or ""), p.get("arguments")))
            elif ptype == "custom_tool_call":
                _ext_push_codex_event(events, "TOOL", _ext_tool_hint(str(p.get("name") or ""), p.get("input")))
            continue
        if otype == "event_msg" and p.get("type") in ("user_message", "agent_message"):
            txt = _ext_extract_text(p.get("message") or p.get("text") or p.get("content"))
            _ext_push_codex_event(events, "USER" if p["type"] == "user_message" else "AGENT", txt)
            continue
        ev = (
            p.get("item")
            if (otype == "event_msg" and p.get("type") == "item_completed")
            else ((obj.get("item") or p or None) if otype == "item_completed" else None)
        )
        if not isinstance(ev, dict):
            continue
        itype = str(ev.get("type") or "")
        if itype in ("UserMessage", "AgentMessage"):
            _ext_push_codex_event(
                events,
                "USER" if itype == "UserMessage" else "AGENT",
                _ext_extract_text(ev.get("content") or ev.get("text") or ev.get("message")),
            )
        elif itype == "CommandExecution":
            cmd = str(ev.get("command") or ev.get("cmd") or "").strip()
            _ext_push_codex_event(events, "TOOL", _ext_collapse(f"exec({cmd})" if cmd else "exec", 120))
        elif itype == "McpToolCall":
            srv, tool = str(ev.get("server") or "").strip(), str(ev.get("tool") or ev.get("name") or "").strip()
            _ext_push_codex_event(
                events, "TOOL", _ext_collapse(f"mcp:{srv}/{tool}" if srv and tool else (tool or srv or "mcp"), 120)
            )
    return events


def _ext_iter_pid_open_paths(item: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for pid in dict.fromkeys(
        item[k]
        for k in ("fg_pid", "pid")
        if isinstance(item.get(k), int) and not isinstance(item.get(k), bool) and item[k] > 0
    ):
        fd_dir = Path(f"/proc/{pid}/fd")
        if fd_dir.is_dir():
            try:
                for entry in fd_dir.iterdir():
                    try:
                        paths.append(os.readlink(entry))
                    except OSError:
                        continue
            except OSError:
                pass
        try:
            proc = subprocess.run(
                ["lsof", "-Fn", "-p", str(pid)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0:
                paths.extend(ln[1:].strip() for ln in (proc.stdout or "").splitlines() if ln.startswith("n"))
        except (OSError, subprocess.SubprocessError):
            pass
    return paths


def _ext_find_codex_open_rollout(item: dict[str, Any]) -> Path | None:
    sroot = _ext_home_dir() / ".codex" / "sessions"
    roots = [str(sroot)]
    if sroot.exists():
        try:
            if (res := str(sroot.resolve())) not in roots:
                roots.append(res)
        except OSError:
            pass
    root_t = tuple(roots)
    for target in _ext_iter_pid_open_paths(item):
        if (
            target.endswith(".jsonl")
            and "rollout-" in Path(target).name
            and (not sroot.exists() or target.startswith(root_t))
            and (cand := Path(target)).is_file()
        ):
            return cand
    return None


def _ext_skip_codex_flag(argv: list[str], idx: int) -> int:
    tok = argv[idx].strip()
    return idx + 2 if tok in _CODEX_VALUE_FLAGS else (idx + 1 if tok.startswith("-") else idx)


def _ext_find_codex_argv_tid(item: dict[str, Any]) -> str:
    if sid := _ext_argv_flag_value(item, "--session", "--session-id"):
        return sid
    argv = [str(a) for a in (item.get("fg_argv") if isinstance(item.get("fg_argv"), list) else [])]
    if not argv:
        return ""
    idx = next(
        (
            i + 1
            for i, t in enumerate(argv)
            if t.strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower() in ("codex", "codex.exe")
        ),
        1,
    )
    while idx < len(argv):
        if not (tok := argv[idx].strip()):
            idx += 1
        elif tok == "--":
            return ""
        elif tok == "resume":
            idx += 1
            break
        elif (nxt := _ext_skip_codex_flag(argv, idx)) == idx:
            return ""
        else:
            idx = nxt
    else:
        return ""
    while idx < len(argv):
        if not (tok := argv[idx].strip()):
            idx += 1
        elif tok == "--":
            val = argv[idx + 1].strip() if idx + 1 < len(argv) else ""
            return val if val and val != "--last" else ""
        elif tok == "--last":
            return ""
        elif (nxt := _ext_skip_codex_flag(argv, idx)) == idx:
            return tok
        else:
            idx = nxt
    return ""


def _ext_find_codex_verified(item: dict[str, Any]) -> Path | None:
    if open_path := _ext_find_codex_open_rollout(item):
        return open_path
    if not (tid := _ext_find_codex_argv_tid(item)):
        return None
    db_path = _ext_home_dir() / ".codex" / "state_5.sqlite"
    if not db_path.is_file():
        return None
    try:
        conn = sqlite3.connect(_ext_sqlite_uri(db_path), uri=True)
        try:
            row = conn.execute(
                "SELECT rollout_path FROM threads WHERE archived = 0 AND id = ? LIMIT 1", (tid,)
            ).fetchone()
            if row and row[0] and (cand := _ext_expand_path(str(row[0]).strip())).is_file():
                return cand
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return None


def _ext_find_codex_cwd(item: dict[str, Any], blocked_cwds: set[str], claimed: set[str]) -> Path | None:
    db_path = _ext_home_dir() / ".codex" / "state_5.sqlite"
    raw_cwds = _ext_item_cwds(item)
    if not db_path.is_file() or not raw_cwds:
        return None
    rollout_raw = ""
    try:
        conn = sqlite3.connect(_ext_sqlite_uri(db_path), uri=True)
        try:
            for raw_cwd in raw_cwds:
                if not (cwds := [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked_cwds]):
                    continue
                ph = ",".join("?" for _ in cwds)
                row = (
                    conn.execute(
                        f"SELECT rollout_path FROM threads WHERE archived = 0 AND cwd IN ({ph}) AND source IN ('vscode', 'cli') ORDER BY updated_at DESC LIMIT 1",  # nosec B608  # ph is '?' placeholders
                        cwds,
                    ).fetchone()
                    or conn.execute(
                        f"SELECT rollout_path FROM threads WHERE archived = 0 AND cwd IN ({ph}) ORDER BY updated_at DESC LIMIT 1",  # nosec B608  # ph is '?' placeholders
                        cwds,
                    ).fetchone()
                )
                if row and row[0]:
                    rollout_raw = str(row[0]).strip()
                    break
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not rollout_raw:
        return None
    cand = _ext_expand_path(rollout_raw)
    if _ext_realpath_key(cand) in claimed:
        return None
    return cand


def _ext_res(sig: str, events: list[tuple[str, str]], max_turns: int, sid: str, verified: bool) -> dict[str, Any]:
    return {
        "sig": sig,
        "events": events,
        "transcript": _ext_trim_window(events, max_turns),
        "session_id": sid,
        "session_verified": verified,
    }


def _ext_extract_codex(
    item: dict[str, Any],
    max_turns: int,
    force: bool,
    *,
    resolved: tuple[Path | None, bool] | None = None,
) -> dict[str, Any]:
    if resolved is not None:
        path, verified = resolved
    else:
        path = _ext_find_codex_verified(item)
        verified = path is not None
        if path is None:
            path = _ext_find_codex_cwd(item, set(), set())
    sid = str(path) if path is not None else ""
    sig, early = _ext_file_check(path, item, force, session_id=sid, session_verified=verified)
    if early is not None:
        return early
    assert path is not None
    events = _ext_parse_codex_objs(_ext_tail_objs(path))
    return _ext_res(sig, events, max_turns, sid, verified)


def _ext_find_agy_conv(item: dict[str, Any]) -> str:
    lock_re = re.compile(r"antigravity-cli[/\\]presence[/\\]([^/\\]+)\.lock$")
    for target in _ext_iter_pid_open_paths(item):
        if m := lock_re.search(target):
            return m.group(1)
    return ""


def _ext_extract_agy(item: dict[str, Any], max_turns: int, force: bool) -> dict[str, Any]:
    if not (conv := _ext_find_agy_conv(item)):
        return {"sig": "", "events": [], "transcript": "", "session_id": "", "session_verified": False}
    groot = _ext_home_dir() / ".gemini"
    path = next(
        (
            groot / sub / conv / ".system_generated" / "logs" / "transcript.jsonl"
            for sub in ("antigravity/brain", "antigravity-cli/brain", "brain")
            if (groot / sub / conv / ".system_generated" / "logs" / "transcript.jsonl").is_file()
        ),
        None,
    )
    sig, early = _ext_file_check(path, item, force, session_id=conv, session_verified=True)
    if early is not None:
        return early
    assert path is not None
    req_re = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
    events: list[tuple[str, str]] = []
    for obj in _ext_tail_objs(path):
        otype = str(obj.get("type") or obj.get("kind") or "").upper()
        if otype == "USER_INPUT" or isinstance(obj.get("userInput"), dict):
            ui = obj.get("userInput") if isinstance(obj.get("userInput"), dict) else obj
            if txt := _ext_extract_text(
                ui.get("userResponse") or ui.get("text") or ui.get("content") or obj.get("text")
            ):
                m = req_re.search(txt)
                if clean := (
                    m.group(1).strip()
                    if m
                    else txt.replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "").strip()
                ):
                    events.append(("USER", clean))
        elif otype == "PLANNER_RESPONSE" or isinstance(obj.get("plannerResponse"), dict):
            pr = obj.get("plannerResponse") if isinstance(obj.get("plannerResponse"), dict) else obj
            if txt := _ext_extract_text(pr.get("response") or pr.get("text") or pr.get("content") or obj.get("text")):
                events.append(("AGENT", txt))
    return _ext_res(sig, events, max_turns, conv, True)


def _ext_find_opencode_verified_sid(item: dict[str, Any]) -> str:
    explicit = str(item.get("session_id") or "").strip()
    return explicit or _ext_argv_flag_value(item, "-s", "--session")


def _ext_extract_opencode(
    item: dict[str, Any],
    max_turns: int,
    force: bool,
    *,
    blocked_cwds: set[str] | None = None,
    claimed_sids: set[str] | None = None,
) -> dict[str, Any]:
    xdg = (os.environ.get("XDG_DATA_HOME") or "").strip()
    db_path = (_ext_expand_path(xdg) if xdg else _ext_home_dir() / ".local" / "share") / "opencode" / "opencode.db"
    raw_cwds = _ext_item_cwds(item)
    verified_sid = _ext_find_opencode_verified_sid(item)
    empty_res: dict[str, Any] = {"sig": "", "events": [], "transcript": "", "session_id": "", "session_verified": False}
    if not db_path.is_file() or (not raw_cwds and not verified_sid):
        return empty_res
    events, sig = [], ""
    session_verified = False
    try:
        conn = sqlite3.connect(_ext_sqlite_uri(db_path), uri=True)
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(session)").fetchall()}
            dir_col = "directory" if "directory" in cols else "cwd"
            row = None
            if verified_sid:
                row = conn.execute(
                    "SELECT id, time_updated FROM session WHERE id = ? AND time_archived IS NULL LIMIT 1",
                    (verified_sid,),
                ).fetchone()
                session_verified = row is not None
            else:
                blocked = blocked_cwds or set()
                claimed = claimed_sids or set()
                for raw_cwd in raw_cwds:
                    if not (cwds := [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked]):
                        continue
                    ph = ",".join("?" for _ in cwds)
                    if cand_row := conn.execute(
                        f"SELECT id, time_updated FROM session WHERE parent_id IS NULL AND time_archived IS NULL AND {dir_col} IN ({ph}) ORDER BY time_updated DESC LIMIT 1",
                        cwds,
                    ).fetchone():  # nosec B608  # dir_col is 'directory'|'cwd' and ph is '?' placeholders
                        if str(cand_row[0]) not in claimed:
                            row = cand_row
                        break
            if not row:
                return {"sig": "", "events": [], "transcript": "", "session_id": "", "session_verified": False}
            sid, sig = str(row[0]), f"{db_path}#{row[0]}:{row[1]}"
            cached_sid = str(item.get("cached_session_id") or "")
            sid_match = not cached_sid or cached_sid == sid
            if not force and sid_match and sig == str(item.get("cached_sig") or ""):
                return {"unchanged": True, "sig": sig}
            for m_raw, p_raw in conn.execute(
                "SELECT m.data, p.data FROM message m LEFT JOIN part p ON p.message_id = m.id WHERE m.session_id = ? ORDER BY m.time_created ASC, p.time_created ASC, p.id ASC",
                (sid,),
            ).fetchall():
                try:
                    m_data = json.loads(m_raw) if isinstance(m_raw, str) else {}
                    p_data = json.loads(p_raw) if isinstance(p_raw, str) else {}
                except ValueError:
                    continue
                if not isinstance(p_data, dict):
                    continue
                role = str(m_data.get("role") or "").lower() if isinstance(m_data, dict) else ""
                ptype = str(p_data.get("type") or "")
                if ptype == "text" and str(p_data.get("text") or "").strip():
                    events.append(("USER" if role == "user" else "AGENT", str(p_data["text"]).strip()))
                elif ptype in ("tool", "tool-invocation", "tool_use"):
                    st_obj = p_data.get("state") if isinstance(p_data.get("state"), dict) else {}
                    targs = st_obj.get("input") if "input" in st_obj else p_data.get("input")
                    events.append(
                        ("TOOL", _ext_tool_hint(str(p_data.get("tool") or p_data.get("name") or "tool"), targs))
                    )
        finally:
            conn.close()
    except sqlite3.Error:
        return empty_res
    return _ext_res(sig, events, max_turns, sid, session_verified)


def extract_terminal_batch(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract transcript windows and heuristics for a batch of terminals on one host."""
    max_turns, force = int(payload.get("max_turns") or 3), bool(payload.get("force"))
    valid_items: list[tuple[str, str, dict[str, Any]]] = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or not (addr := str(item.get("address") or "").strip()):
            continue
        harness = str(item.get("harness") or "").strip().lower()
        if harness not in ("pi", "claude", "codex", "agy", "opencode"):
            continue
        valid_items.append((addr, harness, item))

    claimed: dict[str, set[str]] = {h: set() for h in ("pi", "claude", "codex", "opencode")}
    verified_pi: dict[str, Path] = {}
    verified_claude: dict[str, tuple[Path, str]] = {}
    verified_codex: dict[str, Path] = {}
    unverified_cwd_counts: dict[str, dict[str, int]] = {h: {} for h in ("pi", "claude", "codex", "opencode")}

    for addr, harness, item in valid_items:
        is_verified = False
        if harness == "pi" and (p := _ext_find_pi_verified(item)):
            verified_pi[addr] = p
            claimed["pi"].add(_ext_realpath_key(p))
            is_verified = True
        elif harness == "claude" and (cp := _ext_find_claude_verified(item))[0] is not None:
            verified_claude[addr] = (cp[0], cp[1])
            claimed["claude"].add(_ext_realpath_key(cp[0]))
            is_verified = True
        elif harness == "codex" and (p := _ext_find_codex_verified(item)):
            verified_codex[addr] = p
            claimed["codex"].add(_ext_realpath_key(p))
            is_verified = True
        elif harness == "opencode" and (sid := _ext_find_opencode_verified_sid(item)):
            claimed["opencode"].add(sid)
            is_verified = True
        if not is_verified and harness in unverified_cwd_counts:
            for nc in {nc for raw in _ext_item_cwds(item) for nc in _ext_norm_cwds(raw)}:
                unverified_cwd_counts[harness][nc] = unverified_cwd_counts[harness].get(nc, 0) + 1

    blocked_cwds: dict[str, set[str]] = {
        h: {nc for nc, cnt in counts.items() if cnt > 1} for h, counts in unverified_cwd_counts.items()
    }

    raw_targets = payload.get("target_addresses")
    target_set = {str(a).strip() for a in raw_targets if str(a).strip()} if isinstance(raw_targets, list) else None
    results: dict[str, dict[str, Any]] = {}
    for addr, harness, item in valid_items:
        if target_set is not None and addr not in target_set:
            continue
        if harness == "pi":
            resolved_pi = (
                (verified_pi[addr], True)
                if addr in verified_pi
                else (_ext_find_pi_cwd(item, blocked_cwds["pi"], claimed["pi"]), False)
            )
            res = _ext_extract_pi(item, max_turns, force, resolved=resolved_pi)
        elif harness == "claude":
            if addr in verified_claude:
                p, sid = verified_claude[addr]
                res = _ext_extract_claude(item, max_turns, force, resolved=(p, sid, True))
            else:
                p = _ext_find_claude_cwd(item, blocked_cwds["claude"], claimed["claude"])
                res = _ext_extract_claude(item, max_turns, force, resolved=(p, p.stem if p is not None else "", False))
        elif harness == "codex":
            resolved_cx = (
                (verified_codex[addr], True)
                if addr in verified_codex
                else (_ext_find_codex_cwd(item, blocked_cwds["codex"], claimed["codex"]), False)
            )
            res = _ext_extract_codex(item, max_turns, force, resolved=resolved_cx)
        elif harness == "agy":
            res = _ext_extract_agy(item, max_turns, force)
        else:
            res = _ext_extract_opencode(
                item, max_turns, force, blocked_cwds=blocked_cwds["opencode"], claimed_sids=claimed["opencode"]
            )

        if res.get("unchanged"):
            results[addr] = {"unchanged": True, "sig": str(res.get("sig") or "")}
        else:
            results[addr] = {
                "unchanged": False,
                "sig": str(res.get("sig") or ""),
                "transcript": str(res.get("transcript") or ""),
                "heuristic": _ext_heuristic(
                    res.get("events") or [], str(item.get("status") or ""), str(item.get("status_msg") or "")
                ),
                "session_id": str(res.get("session_id") or ""),
                "session_verified": bool(res.get("session_verified")),
            }
    return results


# --- END EXTRACTOR ---
