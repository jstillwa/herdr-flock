"""Cross-harness native session writers (pi, claude, codex) and context.md fallback."""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from herdr_team import _summary_extract as _summary_extract_mod
from herdr_team import _summary_extract_common as _summary_extract_common_mod
from herdr_team import session_conv as _session_conv_mod
from herdr_team import session_readers as _session_readers_mod
from herdr_team.herdr import HcRunner
from herdr_team.prompt_parsers import jsonl as _jsonl_mod
from herdr_team.prompt_parsers.jsonl import _slice_marked_source, encode_claude_project_dir, pi_dir_candidates
from herdr_team.session_conv import (
    CODEX_NOISE_RE,
    DEFAULT_CONTEXT_MAX_BYTES,
    Turn,
    active_chain,
    cap_turns,
    find_session_path,
    omitted_note,
    readable_count,
    render_context_markdown,
    run_remote_json_script,
    safe_id,
    store_root,
    text_turn,
    writable_turns,
)
from herdr_team.session_readers import (
    claude_parse_entries,
    read_claude_turns,
    read_codex_turns,
    read_pi_turns,
)

# --- BEGIN SESSION_WRITER ---
_VERSION_TOKEN_RE = re.compile(r"\d+\.\d+(?:\.\d+)?[0-9A-Za-z.+-]*")
_BIN_VERSION_CACHE: dict[str, str] = {}


def uuid4() -> str:
    """Return a random UUIDv4 string."""
    return str(uuid.uuid4())


def uuid7(now_ms: int | None = None) -> str:
    """Return a time-ordered UUIDv7 string."""
    ms = int(time.time_ns() // 1_000_000) if now_ms is None else int(now_ms)
    raw = bytearray(os.urandom(16))
    for i in range(6):
        raw[i] = (ms >> (40 - 8 * i)) & 0xFF
    raw[6] = (raw[6] & 0x0F) | 0x70
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def bin_version(bin_name: str) -> str:
    """Return cached first version token of `<bin_name> --version`, or '0.0.0'."""
    if bin_name in _BIN_VERSION_CACHE:
        return _BIN_VERSION_CACHE[bin_name]
    resolved = shutil.which(bin_name)
    if not resolved:
        _BIN_VERSION_CACHE[bin_name] = "0.0.0"
        return "0.0.0"
    try:
        proc = subprocess.run(
            [resolved, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        m = _VERSION_TOKEN_RE.search(proc.stdout or "")
        ver = m.group(0) if m else "0.0.0"
    except (OSError, subprocess.SubprocessError):
        ver = "0.0.0"
    _BIN_VERSION_CACHE[bin_name] = ver
    return ver


def _ensure_within(root: Path, target: Path) -> None:
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise PermissionError(f"{target} is outside {root}") from exc


def _nearest_existing_ancestor(path: Path) -> Path:
    cur = path
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return cur


def _write_all_and_sync(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write")
        written += n
    os.fsync(fd)


def create_excl(root: Path | str, path: Path | str, data: bytes) -> tuple[int, int]:
    """Atomically create a new private file under root with O_CREAT|O_EXCL and fsync."""
    root_p = Path(root)
    target_p = Path(path)
    if not target_p.is_absolute():
        raise ValueError(f"path must be absolute: {path!r}")
    if ".." in target_p.parts:
        raise ValueError(f"path must not contain '..': {path!r}")

    root_p.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(root_p, 0o700)

    ancestor = _nearest_existing_ancestor(target_p.parent)
    if ancestor.is_symlink():
        raise PermissionError(f"symlinked ancestor refused: {ancestor}")
    _ensure_within(root_p, ancestor)

    if target_p.parent.exists():
        _ensure_within(root_p, target_p.parent)
    else:
        target_p.parent.mkdir(parents=True, exist_ok=True)
        _ensure_within(root_p, target_p.parent)
    if os.name == "posix":
        cur = target_p.parent
        resolved_root = root_p.resolve()
        while cur.resolve() != resolved_root:
            os.chmod(cur, 0o700)
            cur = cur.parent

    if target_p.is_symlink() or target_p.exists():
        raise FileExistsError(f"target already exists: {target_p}")
    _ensure_within(root_p, target_p.parent)

    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(target_p), flags, 0o600)
    succeeded = False
    try:
        _write_all_and_sync(fd, data)
        st = os.fstat(fd)
        succeeded = True
        return int(st.st_dev), int(st.st_ino)
    finally:
        try:
            os.close(fd)
        finally:
            if not succeeded:
                target_p.unlink(missing_ok=True)


def _append_owned_file(
    root: Path,
    path: Path,
    data: bytes,
    *,
    expected_size: int | None = None,
    expected_identity: tuple[int, int] | None = None,
) -> int:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe append path {path!r}")
    if path.is_symlink():
        raise PermissionError(f"refusing symlink {path}")
    _ensure_within(root, path.parent)
    lst = os.lstat(path)
    if not stat.S_ISREG(lst.st_mode):
        raise PermissionError(f"{path} is not a regular file")
    if os.name == "posix" and lst.st_nlink != 1:
        raise PermissionError(f"{path} has multiple hard links")

    flags = os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"{path} is not a regular file")
        if os.name == "posix":
            if st.st_nlink != 1:
                raise PermissionError(f"{path} has multiple hard links")
            if expected_identity is not None and (int(st.st_dev), int(st.st_ino)) != expected_identity:
                raise PermissionError(f"{path} was replaced")
        if expected_size is not None and st.st_size != expected_size:
            raise ValueError(f"{path}: size {st.st_size} != expected {expected_size}")
        _write_all_and_sync(fd, data)
        return int(st.st_size) + len(data)
    finally:
        os.close(fd)


def _iso_ms(dt: datetime) -> str:
    utc = dt.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def _step_ms(dt: datetime, ms: int) -> datetime:
    return datetime.fromtimestamp(dt.timestamp() + ms / 1000.0, tz=UTC)


def _json_line(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def write_pi_session(
    turns: Sequence[Turn],
    dest_cwd: str,
    *,
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write a new version-3 Pi JSONL session file and verify it reads back."""
    root_str = store_root("pi", home=home, env=env)
    if not root_str:
        raise ValueError("pi store root unavailable")
    root = Path(root_str)
    dir_cands = pi_dir_candidates(dest_cwd)
    if not dir_cands:
        raise ValueError(f"invalid destination cwd for pi: {dest_cwd!r}")

    native = uuid7()
    base_dt = (now or datetime.now(UTC)).astimezone(UTC)
    stamp = _iso_ms(base_dt)
    file_stamp = stamp.replace(":", "-").replace(".", "-")
    path = root / dir_cands[0] / f"{file_stamp}_{native}.jsonl"

    written = writable_turns(turns, tail="")
    lines = [_json_line({"type": "session", "version": 3, "id": native, "timestamp": stamp, "cwd": dest_cwd})]
    parent_id: str | None = None
    for idx, turn in enumerate(written):
        cur_dt = _step_ms(base_dt, idx)
        msg: dict[str, Any] = {
            "role": turn.role,
            "content": [{"type": "text", "text": turn.text}],
            "timestamp": int(cur_dt.timestamp() * 1000),
        }
        if turn.role == "assistant":
            msg.update(
                {
                    "api": "anthropic-messages",
                    "provider": "herdr-move",
                    "model": "import",
                    "stopReason": "stop",
                    "usage": {
                        "input": 0,
                        "output": 0,
                        "cacheRead": 0,
                        "cacheWrite": 0,
                        "totalTokens": 0,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
                    },
                }
            )
        eid = os.urandom(4).hex()
        lines.append(
            _json_line(
                {
                    "type": "message",
                    "id": eid,
                    "parentId": parent_id,
                    "timestamp": _iso_ms(cur_dt),
                    "message": msg,
                }
            )
        )
        parent_id = eid

    data = b"".join(lines)
    dev, ino = create_excl(root, path, data)
    want = readable_count(written)
    try:
        got, cursor, _ = read_pi_turns(path, cursor="", final=False)
        if len(got) < want:
            raise ValueError(f"self-check: read back {len(got)} of {want} turns")
    except BaseException:
        path.unlink(missing_ok=True)
        raise

    return {
        "mode": "native",
        "harness": "pi",
        "session": str(path),
        "session_id": native,
        "path": str(path),
        "cursor": cursor,
        "dev": dev,
        "ino": ino,
        "turns_written": len(written),
        "turns_verified": len(got),
    }


def claude_tail(path: Path) -> tuple[str, str, list[str], int]:
    """Return (parent_uuid, last_role, dangling_tool_use_ids, file_size) for a Claude session."""
    objs, entries, size = claude_parse_entries(path)
    on = active_chain(entries)
    answered: set[str] = set()
    for obj in objs:
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        content = msg.get("content")
        if isinstance(content, list):
            for blk in content:
                if (
                    isinstance(blk, dict)
                    and blk.get("type") == "tool_result"
                    and (tuid := str(blk.get("tool_use_id") or ""))
                ):
                    answered.add(tuid)

    parent = ""
    tail = ""
    msg_id = ""
    dangling: list[str] = []
    for obj, entry in zip(objs, entries, strict=True):
        if entry.id not in on:
            continue
        if not obj.get("isApiErrorMessage"):
            parent = entry.id
        if not entry.content:
            continue
        tail = str(obj.get("type") or "")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        if tail == "assistant" and str(msg.get("id") or "") != msg_id:
            msg_id = str(msg.get("id") or "")
            dangling = []
        content = msg.get("content")
        if tail == "assistant" and isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "tool_use":
                    cid = str(blk.get("id") or "")
                    if cid and cid not in answered:
                        dangling.append(cid)
    return parent, tail, dangling, size


def _build_claude_lines(
    turns: Sequence[Turn],
    *,
    native: str,
    dest_cwd: str,
    version: str,
    parent: str,
    dangling: Sequence[str],
    base_dt: datetime,
) -> bytes:
    base = {
        "sessionId": native,
        "cwd": dest_cwd,
        "version": version,
        "gitBranch": "",
        "isSidechain": False,
        "userType": "external",
        "entrypoint": "cli",
    }
    buf: list[bytes] = []
    step = 0
    cur_parent = parent

    def _put(typ: str, msg: dict[str, Any]) -> None:
        nonlocal cur_parent, step
        uid = uuid4()
        rec = {
            "type": typ,
            "uuid": uid,
            "parentUuid": cur_parent or None,
            "message": msg,
            "timestamp": _iso_ms(_step_ms(base_dt, step)),
            **base,
        }
        buf.append(_json_line(rec))
        cur_parent = uid
        step += 1

    if dangling:
        res_blocks = [
            {
                "type": "tool_result",
                "tool_use_id": cid,
                "content": "interrupted by herdr-move",
                "is_error": True,
            }
            for cid in dangling
        ]
        _put("user", {"role": "user", "content": res_blocks})

    for turn in turns:
        msg: dict[str, Any] = {"role": turn.role, "content": [{"type": "text", "text": turn.text}]}
        if turn.role == "assistant":
            msg["id"] = "msg_" + uuid4().replace("-", "")
            msg["type"] = "message"
            msg["model"] = "herdr-move-import"
            msg["stop_reason"] = "end_turn"
            msg["stop_sequence"] = None
            msg["usage"] = {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }
        _put(turn.role, msg)

    return b"".join(buf)


def write_claude_session(
    turns: Sequence[Turn],
    dest_cwd: str,
    *,
    native: str = "",
    bin_name: str = "claude",
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
    now: datetime | None = None,
    expected_identity: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Write a UUIDv4 Claude JSONL session (or append/repair dangling tool_use on existing)."""
    root_str = store_root("claude", home=home, env=env)
    if not root_str:
        raise ValueError("claude store root unavailable")
    root = Path(root_str)
    version = bin_version(bin_name)
    base_dt = (now or datetime.now(UTC)).astimezone(UTC)

    if not native:
        new_id = uuid4()
        path = root / "projects" / encode_claude_project_dir(dest_cwd) / f"{new_id}.jsonl"
        written = writable_turns(turns, tail="")
        data = _build_claude_lines(
            written,
            native=new_id,
            dest_cwd=dest_cwd,
            version=version,
            parent="",
            dangling=(),
            base_dt=base_dt,
        )
        dev, ino = create_excl(root, path, data)
        want = readable_count(written)
        try:
            got, cursor, _ = read_claude_turns(path, cursor="", final=False)
            if len(got) < want:
                raise ValueError(f"self-check: read back {len(got)} of {want} turns")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return {
            "mode": "native",
            "harness": "claude",
            "session": new_id,
            "session_id": new_id,
            "path": str(path),
            "cursor": cursor,
            "dev": dev,
            "ino": ino,
            "turns_written": len(written),
            "turns_verified": len(got),
        }

    if not safe_id(native):
        raise ValueError(f"unsafe claude session id {native!r}")
    path_opt = find_session_path("claude", native, cwd=dest_cwd, home=home, env=env)
    if path_opt is None:
        raise FileNotFoundError(f"claude session {native!r} not found")
    parent, tail, dangling, old_size = claude_tail(path_opt)
    eff_tail = "user" if dangling else tail
    written = writable_turns(turns, tail=eff_tail)
    data = _build_claude_lines(
        written,
        native=native,
        dest_cwd=dest_cwd,
        version=version,
        parent=parent,
        dangling=dangling,
        base_dt=base_dt,
    )
    new_size = _append_owned_file(
        root,
        path_opt,
        data,
        expected_size=old_size,
        expected_identity=expected_identity,
    )
    got, cursor, _ = read_claude_turns(path_opt, cursor=str(old_size), final=False)
    want = readable_count(written)
    if len(got) < want:
        raise ValueError(f"self-check: read back {len(got)} of {want} turns")
    return {
        "mode": "native",
        "harness": "claude",
        "session": native,
        "session_id": native,
        "path": str(path_opt),
        "cursor": cursor or str(new_size),
        "repaired_dangling": list(dangling),
        "turns_written": len(written),
        "turns_verified": len(got),
    }


def _codex_records(turns: Sequence[Turn], *, base_dt: datetime) -> bytes:
    buf: list[bytes] = []
    step = 0

    def _emit(typ: str, payload: dict[str, Any]) -> None:
        nonlocal step
        rec: dict[str, Any] = {"timestamp": _iso_ms(_step_ms(base_dt, step)), "type": typ, "payload": payload}
        buf.append(_json_line(rec))
        step += 1

    turn_id = ""
    last_agent = ""

    def _close_task() -> None:
        if turn_id:
            _emit("event_msg", {"type": "task_complete", "turn_id": turn_id, "last_agent_message": last_agent})

    for turn in turns:
        if not turn.text:
            continue
        if turn.role == "user":
            _close_task()
            turn_id = ""
        if not turn_id:
            turn_id = uuid7(int(base_dt.timestamp() * 1000) + step)
            last_agent = ""
            _emit("event_msg", {"type": "task_started", "turn_id": turn_id})
        if turn.role == "user":
            _emit("event_msg", {"type": "user_message", "message": turn.text, "images": []})
            _emit(
                "response_item",
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": turn.text}]},
            )
        else:
            last_agent = turn.text
            _emit("event_msg", {"type": "agent_message", "message": turn.text})
            _emit(
                "response_item",
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": turn.text}]},
            )
    _close_task()
    return b"".join(buf)


def write_codex_session(
    turns: Sequence[Turn],
    dest_cwd: str,
    *,
    bin_name: str = "codex",
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write a new importer-style Codex rollout JSONL file and verify it reads back."""
    root_str = store_root("codex", home=home, env=env)
    if not root_str:
        raise ValueError("codex store root unavailable")
    root = Path(root_str)

    keep = [
        t
        for t in turns
        if text_turn("codex", t.role, t.text).text != ""
        and not (t.role == "user" and CODEX_NOISE_RE.match(t.text.strip()))
    ]
    base_dt = (now or datetime.now(UTC)).astimezone(UTC)
    native = uuid7(int(base_dt.timestamp() * 1000))
    ts_str = _iso_ms(base_dt)
    meta_line = _json_line(
        {
            "timestamp": ts_str,
            "type": "session_meta",
            "payload": {
                "id": native,
                "timestamp": ts_str,
                "cwd": dest_cwd,
                "originator": "herdr-move",
                "cli_version": bin_version(bin_name),
                "source": "cli",
                "model_provider": "openai",
            },
        }
    )
    records = _codex_records(keep, base_dt=base_dt)
    data = meta_line + records
    day_dir = root / "sessions" / base_dt.strftime("%Y") / base_dt.strftime("%m") / base_dt.strftime("%d")
    path = day_dir / f"rollout-{base_dt.strftime('%Y-%m-%dT%H-%M-%S')}-{native}.jsonl"
    dev, ino = create_excl(root, path, data)

    try:
        got, cursor, _ = read_codex_turns(path, cursor="", final=False)
        if len(got) < len(keep):
            raise ValueError(f"self-check: read back {len(got)} of {len(keep)} turns")
    except BaseException:
        path.unlink(missing_ok=True)
        raise

    return {
        "mode": "native",
        "harness": "codex",
        "session": native,
        "session_id": native,
        "path": str(path),
        "cursor": cursor,
        "dev": dev,
        "ino": ino,
        "turns_written": len(keep),
        "turns_verified": len(got),
    }


def write_context_file(
    turns: Sequence[Turn],
    omitted: int = 0,
    *,
    context_dir: Path | str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write a private context-<ts>.md fallback file and return metadata."""
    root = Path(context_dir) if context_dir else (Path(tempfile.gettempdir()) / "herdr-move")
    base_dt = (now or datetime.now(UTC)).astimezone(UTC)
    fname = f"context-{base_dt.strftime('%Y%m%dT%H%M%SZ')}-{os.urandom(4).hex()}.md"
    path = root / fname
    md = render_context_markdown(turns, omitted=omitted)
    create_excl(root, path, md.encode("utf-8"))
    return {
        "mode": "context_file",
        "session": "",
        "session_id": "",
        "path": "",
        "context_path": str(path),
        "omitted": omitted,
        "turns_written": len(turns),
        "turns_verified": len(turns),
    }


def materialize_session_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Materialize canonical turns onto a destination host for target harness."""
    harness = str(payload.get("harness") or "").strip().lower()
    if harness not in ("pi", "claude", "codex", "agy"):
        return {"ok": False, "mode": "error", "error": f"unsupported target harness {harness!r}"}

    dest_cwd = str(payload.get("dest_cwd") or payload.get("cwd") or "").strip()
    raw_turns = payload.get("turns") or []
    turns = [Turn.from_dict(t) for t in raw_turns if isinstance(t, dict) and str(t.get("text") or "").strip()]
    budget = int(payload.get("budget_bytes") or DEFAULT_CONTEXT_MAX_BYTES)
    env = payload.get("env")
    home = payload.get("home")
    context_dir = payload.get("context_dir")
    fallback_on_error = bool(payload.get("fallback_on_error", True))

    if not turns:
        return {
            "ok": True,
            "mode": "empty",
            "harness": harness,
            "session": "",
            "session_id": "",
            "path": "",
            "context_path": "",
            "omitted": 0,
            "turns_written": 0,
            "turns_verified": 0,
            "error": "",
        }

    kept, omitted = cap_turns(turns, budget=budget)
    if harness == "agy":
        res = write_context_file(kept, omitted=omitted, context_dir=context_dir)
        return {"ok": True, "harness": harness, "native_error": "", "error": "", **res}

    if not dest_cwd:
        if fallback_on_error:
            res = write_context_file(kept, omitted=omitted, context_dir=context_dir)
            return {"ok": True, "harness": harness, "native_error": "missing dest_cwd", "error": "", **res}
        return {"ok": False, "mode": "error", "harness": harness, "error": "missing dest_cwd"}

    native_turns = [omitted_note(omitted), *kept] if omitted > 0 else kept
    try:
        if harness == "pi":
            res = write_pi_session(native_turns, dest_cwd, home=home, env=env)
        elif harness == "claude":
            res = write_claude_session(
                native_turns,
                dest_cwd,
                bin_name=str(payload.get("bin") or "claude"),
                home=home,
                env=env,
            )
        else:
            res = write_codex_session(
                native_turns,
                dest_cwd,
                bin_name=str(payload.get("bin") or "codex"),
                home=home,
                env=env,
            )
        return {"ok": True, "omitted": omitted, "context_path": "", "native_error": "", "error": "", **res}
    except (OSError, ValueError, PermissionError) as exc:
        if not fallback_on_error:
            return {"ok": False, "mode": "error", "harness": harness, "error": str(exc)}
        res = write_context_file(kept, omitted=omitted, context_dir=context_dir)
        return {"ok": True, "harness": harness, "native_error": str(exc), "error": "", **res}


# --- END SESSION_WRITER ---


@functools.lru_cache(maxsize=1)
def build_remote_writer_script() -> str:
    """Assemble the self-contained Python session-writer script for hc_exec_python_script()."""
    preamble = (
        "from __future__ import annotations\n\n"
        "import json, os, re, shutil, sqlite3, stat, subprocess, sys, tempfile, time, uuid\n"
        "from collections.abc import Sequence\n"
        "from dataclasses import dataclass\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "from typing import Any\n\n"
    )
    parts = [
        preamble,
        _slice_marked_source(_jsonl_mod.__file__, "SESSION_DIRS"),
        _slice_marked_source(_summary_extract_common_mod.__file__, "EXTRACTOR_COMMON"),
        _slice_marked_source(_summary_extract_mod.__file__, "EXTRACTOR"),
        _slice_marked_source(_session_conv_mod.__file__, "SESSION_CONV"),
        _slice_marked_source(_session_readers_mod.__file__, "SESSION_READER"),
        _slice_marked_source(__file__, "SESSION_WRITER"),
        "print(json.dumps(materialize_session_payload(json.loads(sys.stdin.read()))))\n",
    ]
    return "\n\n".join(parts)


def run_session_write(
    payload: dict[str, Any],
    *,
    on: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Run session materialization locally or remotely via hc_exec_python_script()."""
    if on in (None, "local"):
        return materialize_session_payload(payload)
    return run_remote_json_script(
        build_remote_writer_script(),
        payload,
        on=on,
        runner=runner,
        error_extra={"mode": "error"},
    )
