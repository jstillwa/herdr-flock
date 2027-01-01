"""Per-harness session token usage, context window, and compaction probe helpers."""

from __future__ import annotations

import ast
import functools
import json
import logging
import math
import os
import re
import sqlite3
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from herdr_team import _summary_extract as _summary_extract_mod
from herdr_team import _summary_extract_common as _summary_extract_common_mod
from herdr_team._summary_extract import (
    _ext_find_agy_conv,
    _ext_find_codex_argv_tid,
    _ext_find_pi_verified,
    _ext_iter_pid_open_paths,
)
from herdr_team._summary_extract_common import (
    _ext_expand_path,
    _ext_home_dir,
    _ext_item_cwds,
    _ext_norm_cwds,
    _ext_realpath_key,
    _ext_sqlite_uri,
)
from herdr_team.herdr import HcRunner, HerdrError, hc_exec_python_script
from herdr_team.prompt_parsers import jsonl as _jsonl_mod
from herdr_team.prompt_parsers.jsonl import _slice_marked_source, encode_claude_project_dir, pi_dir_candidates

logger = logging.getLogger(__name__)

# --- BEGIN SESSION_USAGE ---
_SUPPORTED_USAGE_HARNESSES = frozenset({"pi", "claude", "codex", "agy"})
_COMPACTION_DROP_MIN_PREV = 50_000
_REPO_PROC_REL_PATH = (".agent", "project", "PROC-Bead-Workflow.md")
_REPO_PROC_MAX_BYTES = 16_000
_SESSION_META_MAX_BYTES = 65_536
_READ_CHUNK_BYTES = 1 << 20
_MAX_READ_BYTES = 64 << 20
_MAX_CLAUDE_MSGS = 10_000
_MAX_INT62 = (1 << 62) - 1
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

_MODEL_WINDOW_FALLBACKS: tuple[tuple[str, int], ...] = (
    *(
        (k, 200_000)
        for k in ("claude-opus-4", "claude-sonnet-4", "claude-haiku-4", "claude-3-7", "claude-3-5", "claude-3-")
    ),
    *((k, 1_048_576) for k in ("gemini-4", "gemini-3", "gemini-2.5", "gemini-2.0", "gemini-1.5")),
    ("gpt-4.1", 1_047_576),
    ("gpt-5", 400_000),
    ("gpt-4o", 128_000),
    *((k, 200_000) for k in ("o3-mini", "o4-mini", "o3", "o1", "sonnet", "opus", "haiku")),
)


def _clamp_nonneg(val: int) -> int:
    return 0 if val <= 0 else min(val, _MAX_INT62)


def _parse_optional_nonneg_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return _clamp_nonneg(val)
    if isinstance(val, float):
        return _clamp_nonneg(int(val)) if math.isfinite(val) else None
    if isinstance(val, str) and (stripped := val.strip()):
        try:
            return _clamp_nonneg(int(stripped))
        except ValueError:
            try:
                parsed = float(stripped)
            except ValueError:
                return None
            return _clamp_nonneg(int(parsed)) if math.isfinite(parsed) else None
    return None


def _nonneg_int(val: Any) -> int:
    return parsed if (parsed := _parse_optional_nonneg_int(val)) is not None else 0


def _is_pos_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _is_safe_session_id(val: str) -> bool:
    return bool(val and val not in (".", "..") and _SAFE_SESSION_ID_RE.fullmatch(val))


def _open_regular_nofollow(path: Path) -> int:
    try:
        if path.is_symlink():
            return -1
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
    except OSError:
        return -1
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
    except OSError:
        pass
    os.close(fd)
    return -1


def _is_safe_child_file(cand: Path, root: Path) -> bool:
    try:
        return (
            root.exists()
            and not cand.is_symlink()
            and cand.resolve().is_relative_to(root.resolve())
            and stat.S_ISREG(cand.lstat().st_mode)
        )
    except (OSError, ValueError):
        return False


def _read_bounded_bytes(path: Path, max_bytes: int) -> bytes | None:
    if (fd := _open_regular_nofollow(path)) < 0:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            return fh.read(max_bytes)
    except OSError:
        return None


def _read_bounded_json_dict(path: Path, root: Path, max_bytes: int) -> dict[str, Any] | None:
    if not _is_safe_child_file(path, root) or (raw := _read_bounded_bytes(path, max_bytes)) is None:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def infer_context_window(harness: str, model: str, reported: int = 0) -> int:
    """Return the reported context window or a known model fallback, else 0."""
    del harness
    if (rep := _nonneg_int(reported)) > 0:
        return rep
    norm = (model or "").strip().lower()
    if not norm:
        return 0
    if "claude" in norm and ("1m" in norm or "[1m]" in norm):
        return 1_000_000
    return next((window for needle, window in _MODEL_WINDOW_FALLBACKS if needle in norm), 0)


def _new_usage_state(harness: str) -> dict[str, Any]:
    base = {"context_tokens": 0, "explicit_compactions": 0, "reported_window": 0, "model": ""}
    if harness == "claude":
        return {
            **base,
            "claude_msgs": {},
            "claude_evicted_new": 0,
            "claude_evicted_total": 0,
            "unkeyed_new": 0,
            "unkeyed_total": 0,
            "summary_compactions": 0,
        }
    return {**base, "new_tokens": 0, "total_tokens": 0, "prev_context_tokens": 0, "drop_compactions": 0}


def _apply_pi_record(obj: dict[str, Any], state: dict[str, Any]) -> None:
    otype = str(obj.get("type") or "")
    if otype == "compaction":
        state["explicit_compactions"] = _clamp_nonneg(state["explicit_compactions"] + 1)
        return
    msg = obj.get("message") if otype == "message" else None
    usage = msg.get("usage") if (isinstance(msg, dict) and str(msg.get("role") or "").lower() == "assistant") else None
    if not isinstance(usage, dict):
        return
    inp, out = _nonneg_int(usage.get("input")), _nonneg_int(usage.get("output"))
    cr, cw = _nonneg_int(usage.get("cacheRead")), _nonneg_int(usage.get("cacheWrite"))
    reas, total_tok = _nonneg_int(usage.get("reasoning")), _nonneg_int(usage.get("totalTokens"))
    base_total = inp + out + cr + cw
    eff_reas = reas if (reas > 0 and (total_tok == 0 or total_tok >= base_total + reas)) else 0
    state["new_tokens"] = _clamp_nonneg(state["new_tokens"] + inp + cw + out + eff_reas)
    state["total_tokens"] = _clamp_nonneg(
        state["total_tokens"] + (total_tok if total_tok > 0 else base_total + eff_reas)
    )
    state["context_tokens"] = _clamp_nonneg(inp + cr + cw)
    if isinstance(msg.get("model"), str) and msg["model"].strip():
        state["model"] = msg["model"].strip()


def _apply_claude_record(obj: dict[str, Any], state: dict[str, Any]) -> None:
    otype = str(obj.get("type") or "")
    if otype == "system" and str(obj.get("subtype") or "") == "compact_boundary":
        state["explicit_compactions"] = _clamp_nonneg(state["explicit_compactions"] + 1)
    if obj.get("isCompactSummary") is True:
        state["summary_compactions"] = _clamp_nonneg(state["summary_compactions"] + 1)
    msg = obj.get("message") if otype == "assistant" else None
    usage = msg.get("usage") if isinstance(msg, dict) else None
    if not isinstance(usage, dict):
        return
    inp = _nonneg_int(usage.get("input_tokens"))
    cc = _nonneg_int(usage.get("cache_creation_input_tokens"))
    cr = _nonneg_int(usage.get("cache_read_input_tokens"))
    out = _nonneg_int(usage.get("output_tokens"))
    if msg_id := str(msg.get("id") or "").strip():
        msgs = state["claude_msgs"]
        if msg_id not in msgs and len(msgs) >= _MAX_CLAUDE_MSGS:
            ev = msgs.pop(next(iter(msgs)))
            state["claude_evicted_new"] = _clamp_nonneg(state["claude_evicted_new"] + ev[0] + ev[1] + ev[3])
            state["claude_evicted_total"] = _clamp_nonneg(state["claude_evicted_total"] + sum(ev))
        msgs[msg_id] = [inp, cc, cr, out]
    else:
        state["unkeyed_new"] = _clamp_nonneg(state["unkeyed_new"] + inp + cc + out)
        state["unkeyed_total"] = _clamp_nonneg(state["unkeyed_total"] + inp + cc + cr + out)
    state["context_tokens"] = _clamp_nonneg(inp + cc + cr)
    if isinstance(msg.get("model"), str) and msg["model"].strip():
        state["model"] = msg["model"].strip()


def _record_context_drop(state: dict[str, Any], cur_ctx: int) -> None:
    prev_ctx = state["prev_context_tokens"]
    if prev_ctx >= _COMPACTION_DROP_MIN_PREV and cur_ctx * 2 <= prev_ctx:
        state["drop_compactions"] = _clamp_nonneg(state["drop_compactions"] + 1)
    state["prev_context_tokens"] = cur_ctx
    state["context_tokens"] = cur_ctx


def _apply_codex_record(obj: dict[str, Any], state: dict[str, Any]) -> None:
    otype, payload = str(obj.get("type") or ""), obj.get("payload")
    if not isinstance(payload, dict):
        return
    if otype == "session_meta":
        if isinstance(payload.get("model"), str) and payload["model"].strip():
            state["model"] = payload["model"].strip()
        return
    if otype != "event_msg":
        return
    ptype = str(payload.get("type") or "")
    if "compact" in ptype.lower():
        state["explicit_compactions"] = _clamp_nonneg(state["explicit_compactions"] + 1)
    info = payload.get("info") if ptype == "token_count" else None
    if not isinstance(info, dict):
        return
    if isinstance(ttu := info.get("total_token_usage"), dict):
        tot = _nonneg_int(ttu.get("total_tokens"))
        state["total_tokens"] = tot
        state["new_tokens"] = _clamp_nonneg(tot - _nonneg_int(ttu.get("cached_input_tokens")))
    if (
        isinstance(ltu := info.get("last_token_usage"), dict)
        and (cur_ctx := _parse_optional_nonneg_int(ltu.get("input_tokens"))) is not None
    ):
        _record_context_drop(state, cur_ctx)
    if (mcw := _nonneg_int(info.get("model_context_window"))) > 0:
        state["reported_window"] = mcw


def _apply_agy_record(obj: dict[str, Any], state: dict[str, Any]) -> None:
    otype = str(obj.get("type") or obj.get("kind") or "")
    lower = otype.lower()
    if "compact" in lower or "checkpoint" in lower:
        state["explicit_compactions"] = _clamp_nonneg(state["explicit_compactions"] + 1)
    if otype.upper() != "PLANNER_RESPONSE":
        return
    nested, top_inp = obj.get("plannerResponse"), obj.get("input_tokens")
    src = obj if ((top_inp is not None and not isinstance(top_inp, bool)) or not isinstance(nested, dict)) else nested
    inp = _parse_optional_nonneg_int(src.get("input_tokens"))
    cr, out = _nonneg_int(src.get("cache_read_tokens")), _nonneg_int(src.get("output_tokens"))
    eff_inp = inp if inp is not None else 0
    state["new_tokens"] = _clamp_nonneg(state["new_tokens"] + max(0, eff_inp - cr) + out)
    state["total_tokens"] = _clamp_nonneg(state["total_tokens"] + eff_inp + out)
    if inp is not None:
        _record_context_drop(state, inp)


_RECORD_HANDLERS = {
    "pi": _apply_pi_record,
    "claude": _apply_claude_record,
    "codex": _apply_codex_record,
    "agy": _apply_agy_record,
}


def _build_usage_dict(
    harness: str, path: Path, state: dict[str, Any], *, model: str, mtime_ns: int, size: int
) -> dict[str, Any]:
    explicit = _clamp_nonneg(state["explicit_compactions"])
    if harness == "claude":
        msgs = list(state["claude_msgs"].values())
        new_tokens = _clamp_nonneg(
            state["unkeyed_new"] + state.get("claude_evicted_new", 0) + sum(v[0] + v[1] + v[3] for v in msgs)
        )
        total_tokens = _clamp_nonneg(
            state["unkeyed_total"] + state.get("claude_evicted_total", 0) + sum(sum(v) for v in msgs)
        )
        compactions = explicit if explicit > 0 else _clamp_nonneg(state["summary_compactions"])
    else:
        new_tokens, total_tokens = _clamp_nonneg(state["new_tokens"]), _clamp_nonneg(state["total_tokens"])
        compactions = explicit if explicit > 0 else _clamp_nonneg(state["drop_compactions"])
    context_tokens = _clamp_nonneg(state["context_tokens"])
    context_window = infer_context_window(
        harness, (model or state.get("model") or "").strip(), state["reported_window"]
    )
    context_pct = round(100.0 * context_tokens / context_window, 1) if context_window > 0 else None
    return {
        "harness": harness,
        "session_path": str(path),
        "new_tokens": new_tokens,
        "total_tokens": total_tokens,
        "context_tokens": context_tokens,
        "context_window": context_window,
        "context_pct": context_pct,
        "compactions": compactions,
        "file_mtime_ns": mtime_ns,
        "file_size": size,
    }


def _read_and_apply_lines(path: Path, offset: int, harness: str, state: dict[str, Any]) -> tuple[int, bool]:
    handler = _RECORD_HANDLERS.get(harness)
    if handler is None or (fd := _open_regular_nofollow(path)) < 0:
        return offset, False
    cur_offset, bytes_read, carry = offset, 0, b""
    try:
        with os.fdopen(fd, "rb") as fh:
            if os.fstat(fh.fileno()).st_size < offset:
                return offset, False
            fh.seek(offset)
            while bytes_read < _MAX_READ_BYTES and (
                chunk := fh.read(min(_READ_CHUNK_BYTES, _MAX_READ_BYTES - bytes_read))
            ):
                bytes_read += len(chunk)
                buf = carry + chunk
                if (last_nl := buf.rfind(b"\n")) < 0:
                    carry = buf
                    continue
                complete, carry = buf[: last_nl + 1], buf[last_nl + 1 :]
                for raw_line in complete.splitlines():
                    if not (stripped := raw_line.strip()):
                        continue
                    try:
                        obj = json.loads(stripped.decode("utf-8", errors="replace"))
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(obj, dict):
                        handler(obj, state)
                cur_offset += len(complete)
    except OSError:
        return cur_offset, False
    return cur_offset, True


def parse_session_usage(
    harness: str, path: Path, *, cache: dict[str, Any] | None = None, model: str = ""
) -> dict[str, Any]:
    """Parse token usage and compaction counts from a harness JSONL session file."""
    norm_h, key = (harness or "").strip().lower(), str(path)
    try:
        st = path.lstat()
    except OSError:
        return _build_usage_dict(norm_h, path, _new_usage_state(norm_h), model=model, mtime_ns=0, size=0)
    if not stat.S_ISREG(st.st_mode):
        return _build_usage_dict(norm_h, path, _new_usage_state(norm_h), model=model, mtime_ns=0, size=0)
    mtime_ns, size, ino = st.st_mtime_ns, st.st_size, st.st_ino
    cached = cache.get(key) if cache is not None else None
    if isinstance(cached, dict) and cached.get("harness") == norm_h:
        prev_mtime, prev_size = int(cached.get("mtime_ns") or 0), int(cached.get("size") or 0)
        prev_offset, same_file = (
            int(cached.get("offset") or 0),
            (cached.get("ino") is not None and cached.get("ino") == ino),
        )
        if same_file and size == prev_size and mtime_ns == prev_mtime:
            return _build_usage_dict(norm_h, path, cached["state"], model=model, mtime_ns=mtime_ns, size=size)
        if same_file and size >= prev_size and size > prev_offset and mtime_ns >= prev_mtime:
            state = cached["state"]
            new_offset, read_ok = _read_and_apply_lines(path, prev_offset, norm_h, state)
            if new_offset > prev_offset:
                cached["offset"] = new_offset
            if read_ok:
                cached.update(
                    ino=ino, mtime_ns=mtime_ns, size=(new_offset if (size - prev_offset) > _MAX_READ_BYTES else size)
                )
            return _build_usage_dict(norm_h, path, state, model=model, mtime_ns=mtime_ns, size=size)
    state = _new_usage_state(norm_h)
    new_offset, read_ok = _read_and_apply_lines(path, 0, norm_h, state)
    if cache is not None and read_ok:
        cache[key] = {
            "harness": norm_h,
            "ino": ino,
            "mtime_ns": mtime_ns,
            "size": new_offset if size > _MAX_READ_BYTES else size,
            "offset": new_offset,
            "state": state,
        }
    return _build_usage_dict(norm_h, path, state, model=model, mtime_ns=mtime_ns, size=size)


def _newest_unclaimed(files: list[Path], claimed: set[str]) -> Path | None:
    if not files:
        return None
    cand = max(files, key=lambda p: (p.lstat().st_mtime, str(p)))
    return cand if _ext_realpath_key(cand) not in claimed else None


def _codex_query_rollout(db_path: Path, queries: Sequence[tuple[str, Sequence[str]]], sroot: Path) -> Path | None:
    try:
        conn = sqlite3.connect(_ext_sqlite_uri(db_path), uri=True)
        try:
            for sql, params in queries:
                row = conn.execute(sql, params).fetchone()
                if row and row[0]:
                    cand = _ext_expand_path(str(row[0]).strip())
                    return cand if _is_safe_child_file(cand, sroot) else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return None


def _find_claude_verified_home(item: dict[str, Any], home: Path) -> Path | None:
    sdir, pdir, cwds = home / ".claude" / "sessions", home / ".claude" / "projects", _ext_item_cwds(item)
    for k in ("fg_pid", "pid"):
        if not _is_pos_int(raw_pid := item.get(k)):
            continue
        meta = _read_bounded_json_dict(sdir / f"{raw_pid}.json", sdir, _SESSION_META_MAX_BYTES)
        if meta is None or not pdir.is_dir():
            continue
        mp = meta.get("pid")
        if isinstance(mp, int) and not isinstance(mp, bool) and mp != raw_pid:
            continue
        if not _is_safe_session_id(sid := str(meta.get("sessionId") or meta.get("session_id") or "").strip()):
            continue
        mcwd = str(meta.get("cwd") or (cwds[0] if cwds else "")).strip()
        for c in _ext_norm_cwds(mcwd):
            if _is_safe_child_file(cand := pdir / encode_claude_project_dir(c) / f"{sid}.jsonl", pdir):
                return cand
        for hit in pdir.glob(f"*/{sid}.jsonl"):
            if _is_safe_child_file(hit, pdir):
                return hit
    return None


def _find_claude_cwd_home(item: dict[str, Any], home: Path, blocked: set[str], claimed: set[str]) -> Path | None:
    pdir = home / ".claude" / "projects"
    if not pdir.is_dir():
        return None
    for raw_cwd in _ext_item_cwds(item):
        norm_list = [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked]
        files = [
            f
            for c in norm_list
            if (d := pdir / encode_claude_project_dir(c)).is_dir()
            for f in d.glob("*.jsonl")
            if _is_safe_child_file(f, pdir)
        ]
        if cand := _newest_unclaimed(files, claimed):
            return cand
    return None


def _find_pi_cwd_home(item: dict[str, Any], home: Path, blocked: set[str], claimed: set[str]) -> Path | None:
    sroot = home / ".pi" / "agent" / "sessions"
    if not sroot.is_dir():
        return None
    for raw_cwd in _ext_item_cwds(item):
        files: list[Path] = []
        for norm_cwd in (c for c in _ext_norm_cwds(raw_cwd) if c not in blocked):
            if not (cands := pi_dir_candidates(norm_cwd)):
                continue
            p_dir = sroot / cands[0]
            p_files = [f for f in p_dir.glob("*.jsonl") if _is_safe_child_file(f, sroot)] if p_dir.is_dir() else []
            if p_files:
                files.extend(p_files)
            elif len(cands) > 1 and (fb_dir := sroot / cands[1]).is_dir():
                files.extend(f for f in fb_dir.glob("*.jsonl") if _is_safe_child_file(f, sroot))
        if cand := _newest_unclaimed(files, claimed):
            return cand
    return None


def _find_codex_verified_home(item: dict[str, Any], home: Path) -> Path | None:
    sroot, db_path = home / ".codex" / "sessions", home / ".codex" / "state_5.sqlite"
    for target in _ext_iter_pid_open_paths(item):
        cand = Path(target)
        if target.endswith(".jsonl") and "rollout-" in cand.name and _is_safe_child_file(cand, sroot):
            return cand
    if not (tid := _ext_find_codex_argv_tid(item)) or not db_path.is_file():
        return None
    return _codex_query_rollout(
        db_path, [("SELECT rollout_path FROM threads WHERE archived = 0 AND id = ? LIMIT 1", (tid,))], sroot
    )


def _find_codex_cwd_home(item: dict[str, Any], home: Path, blocked: set[str], claimed: set[str]) -> Path | None:
    sroot, db_path = home / ".codex" / "sessions", home / ".codex" / "state_5.sqlite"
    if not db_path.is_file():
        return None
    queries: list[tuple[str, Sequence[str]]] = []
    for raw_cwd in _ext_item_cwds(item):
        if cwds := [c for c in _ext_norm_cwds(raw_cwd) if c not in blocked]:
            ph = ",".join("?" for _ in cwds)
            for extra in (" AND source IN ('vscode', 'cli')", ""):
                sql = f"SELECT rollout_path FROM threads WHERE archived = 0 AND cwd IN ({ph}){extra} ORDER BY updated_at DESC LIMIT 1"  # nosec B608
                queries.append((sql, cwds))
    cand = _codex_query_rollout(db_path, queries, sroot) if queries else None
    return cand if (cand is not None and _ext_realpath_key(cand) not in claimed) else None


def _find_agy_transcript_home(item: dict[str, Any], home: Path) -> Path | None:
    if not _is_safe_session_id(conv := _ext_find_agy_conv(item)):
        return None
    groot = home / ".gemini"
    for sub in ("antigravity/brain", "antigravity-cli/brain", "brain"):
        sub_root = groot / sub
        if _is_safe_child_file(cand := sub_root / conv / ".system_generated" / "logs" / "transcript.jsonl", sub_root):
            return cand
    return None


def _read_local_repo_proc(roots: Sequence[str]) -> str:
    for root in roots:
        if not (clean := (root or "").strip()):
            continue
        base, cur = Path(clean), Path(clean)
        try:
            for part in _REPO_PROC_REL_PATH:
                cur = cur / part
                if cur.is_symlink():
                    cur = Path()
                    break
            if not cur.parts or not cur.resolve().is_relative_to(base.resolve()):
                continue
        except (OSError, ValueError):
            continue
        raw = _read_bounded_bytes(cur, _REPO_PROC_MAX_BYTES)
        if raw is not None and (text := raw.decode("utf-8", errors="ignore").strip()):
            return text
    return ""


def _resolve_items_and_parse(
    items: list[dict[str, Any]], *, home: Path, cache: dict[str, Any] | None = None, deadline: float | None = None
) -> dict[str, dict[str, Any]]:
    verified: dict[str, Path] = {}
    claimed: dict[str, set[str]] = {h: set() for h in ("pi", "claude", "codex")}
    unverified_counts: dict[str, dict[str, int]] = {h: {} for h in ("pi", "claude", "codex")}
    valid = [
        (rid, h, it)
        for it in items
        if (rid := str(it.get("run_id") or "").strip())
        and (h := str(it.get("harness") or "").strip().lower()) in _SUPPORTED_USAGE_HARNESSES
    ]
    ver_finders = {
        "pi": lambda it: _ext_find_pi_verified(it),
        "claude": lambda it: _find_claude_verified_home(it, home),
        "codex": lambda it: _find_codex_verified_home(it, home),
        "agy": lambda it: _find_agy_transcript_home(it, home),
    }
    cwd_finders = {"pi": _find_pi_cwd_home, "claude": _find_claude_cwd_home, "codex": _find_codex_cwd_home}
    for run_id, harness, item in valid:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if (found := ver_finders[harness](item)) is not None:
            verified[run_id] = found
            if harness in claimed:
                claimed[harness].add(_ext_realpath_key(found))
        elif harness in unverified_counts:
            for nc in {nc for raw in _ext_item_cwds(item) for nc in _ext_norm_cwds(raw)}:
                unverified_counts[harness][nc] = unverified_counts[harness].get(nc, 0) + 1
    blocked = {h: {nc for nc, cnt in counts.items() if cnt > 1} for h, counts in unverified_counts.items()}
    usage_by_run: dict[str, dict[str, Any]] = {}
    for run_id, harness, item in valid:
        if deadline is not None and time.monotonic() >= deadline:
            break
        path = verified.get(run_id)
        if path is None and harness in cwd_finders:
            path = cwd_finders[harness](item, home, blocked[harness], claimed[harness])
        if path is not None:
            usage_by_run[run_id] = parse_session_usage(harness, path, cache=cache, model=str(item.get("model") or ""))
    return usage_by_run


def _probe_usage_payload(
    payload: dict[str, Any],
    *,
    home: Path | None = None,
    cache: dict[str, Any] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    eff_home = home if home is not None else _ext_home_dir()
    items = [it for it in (payload.get("items") or []) if isinstance(it, dict)]
    usage = _resolve_items_and_parse(items, home=eff_home, cache=cache, deadline=deadline)
    repo_proc: dict[str, str] = {}
    for entry in payload.get("repos") or []:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if not isinstance(entry, dict):
            continue
        repo_key = str(entry.get("repo") or "").strip()
        roots = [str(r) for r in (entry.get("roots") or []) if isinstance(r, str) and r.strip()]
        if repo_key and roots and repo_key not in repo_proc and (text := _read_local_repo_proc(roots)):
            repo_proc[repo_key] = text
    return {"usage": usage, "repo_proc": repo_proc}


# --- END SESSION_USAGE ---


def lookup_terminal(
    run: Mapping[str, Any], terminals_by_addr: Mapping[str, Mapping[str, Any]] | None
) -> Mapping[str, Any]:
    """Return the terminal mapping matching ``run`` from ``terminals_by_addr``, else ``{}``."""
    if not terminals_by_addr or not isinstance(run, Mapping):
        return {}
    if not (terminal_addr := str(run.get("terminal") or "").strip()):
        return {}
    if hit := terminals_by_addr.get(terminal_addr):
        return hit
    return terminals_by_addr.get(terminal_addr.rsplit("/", 1)[-1], {})


def _build_probe_payload(
    runs: Sequence[Mapping[str, Any]], *, terminals_by_addr: Mapping[str, Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    repo_roots: dict[str, list[str]] = {}
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        run_id, harness = str(run.get("id") or "").strip(), str(run.get("harness") or "").strip().lower()
        terminal_addr = str(run.get("terminal") or "").strip()
        term = lookup_terminal(run, terminals_by_addr)
        fg = term.get("foreground") if isinstance(term.get("foreground"), Mapping) else {}
        fg_pid = fg.get("pid") if _is_pos_int(fg.get("pid")) else run.get("fg_pid")
        pid = term.get("pid") if _is_pos_int(term.get("pid")) else run.get("pid")
        fg_argv_raw = fg.get("argv") if (isinstance(fg.get("argv"), list) and fg.get("argv")) else run.get("fg_argv")
        cwds = list(
            dict.fromkeys(
                clean
                for raw in (term.get("cwd"), run.get("worktree"), run.get("cwd"), run.get("repo"))
                if (clean := str(raw or "").strip())
            )
        )
        if run_id and harness in _SUPPORTED_USAGE_HARNESSES:
            item: dict[str, Any] = {
                "run_id": run_id,
                "harness": harness,
                "model": str(run.get("model") or ""),
                "bare_id": terminal_addr.rsplit("/", 1)[-1] if terminal_addr else "",
                "cwds": cwds,
                "cwd": cwds[0] if cwds else "",
                "fg_argv": list(fg_argv_raw) if isinstance(fg_argv_raw, list) else [],
            }
            if _is_pos_int(fg_pid):
                item["fg_pid"] = fg_pid
            if _is_pos_int(pid):
                item["pid"] = pid
            items.append(item)
        repo, worktree = str(run.get("repo") or "").strip(), str(run.get("worktree") or "").strip()
        if repo_key := (repo or worktree):
            roots = repo_roots.setdefault(repo_key, [])
            for cand in (worktree, repo):
                if cand and cand not in roots:
                    roots.append(cand)
    return {"items": items, "repos": [{"repo": k, "roots": v} for k, v in repo_roots.items()]}


def probe_local_runs_usage(
    runs: Sequence[Mapping[str, Any]],
    *,
    terminals_by_addr: Mapping[str, Mapping[str, Any]] | None = None,
    cache: dict[str, Any] | None = None,
    home: Path | None = None,
    deadline_s: float = 5.0,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Probe token usage and repo bead workflow docs for local runs."""
    if not runs:
        return {}, {}
    deadline = time.monotonic() + float(deadline_s) if deadline_s and deadline_s > 0 else None
    res = _probe_usage_payload(
        _build_probe_payload(runs, terminals_by_addr=terminals_by_addr), home=home, cache=cache, deadline=deadline
    )
    return dict(res.get("usage") or {}), dict(res.get("repo_proc") or {})


def _slice_ast_defs(path: Path | str, tag: str, names: tuple[str, ...]) -> str:
    src = _slice_marked_source(path, tag)
    lines, wanted, found = src.splitlines(), set(names), {}
    for node in ast.parse(src).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        else:
            continue
        if name in wanted and node.end_lineno is not None:
            found[name] = "\n".join(lines[node.lineno - 1 : node.end_lineno])
    if missing := [n for n in names if n not in found]:
        raise RuntimeError(f"Missing symbols in {tag}: {', '.join(missing)}")
    return "\n\n".join(found[n] for n in names)


_COMMON_SCRIPT_DEFS = ("_ext_home_dir", "_ext_expand_path", "_ext_sqlite_uri", "_ext_norm_cwds") + (
    "_ext_item_cwds",
    "_ext_realpath_key",
    "_ext_argv_flag_value",
)
_EXTRACTOR_SCRIPT_DEFS = (
    ("_PI_MAP_MAX_BYTES", "_PI_SAFE_ID_RE", "_CODEX_VALUE_FLAGS", "_ext_pi_map_pid_alive")
    + ("_ext_is_secure_pi_path", "_ext_open_pi_map", "_ext_read_secure_pi_map", "_ext_find_pi_verified")
    + ("_ext_iter_pid_open_paths", "_ext_skip_codex_flag", "_ext_find_codex_argv_tid", "_ext_find_agy_conv")
)


@functools.lru_cache(maxsize=1)
def _remote_usage_script() -> str:
    preamble = (
        "from __future__ import annotations\n\n"
        "import json, math, os, posixpath, re, sqlite3, stat, subprocess, sys, tempfile, time\n"
        "from collections.abc import Sequence\nfrom pathlib import Path\nfrom typing import Any\n\n"
    )
    shared = _slice_marked_source(_jsonl_mod.__file__, "SESSION_DIRS")
    common = _slice_ast_defs(_summary_extract_common_mod.__file__, "EXTRACTOR_COMMON", _COMMON_SCRIPT_DEFS)
    extractor = _slice_ast_defs(_summary_extract_mod.__file__, "EXTRACTOR", _EXTRACTOR_SCRIPT_DEFS)
    usage = _slice_marked_source(__file__, "SESSION_USAGE")
    return (
        f"{preamble}{shared}\n\n{common}\n\n{extractor}\n\n{usage}\n\n"
        "print(json.dumps(_probe_usage_payload(json.loads(sys.stdin.read()))))\n"
    )


def probe_remote_runs_usage(
    machine: str, runs: Sequence[Mapping[str, Any]], *, runner: HcRunner | None = None, timeout: float = 10.0
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Probe token usage and repo bead workflow docs for runs on a remote machine."""
    clean_machine = (machine or "").strip()
    if not clean_machine or not runs:
        return {}, {}
    if clean_machine.startswith("-"):
        logger.warning("Refusing remote usage probe for option-like machine name: %r", clean_machine)
        return {}, {}
    try:
        proc = hc_exec_python_script(
            _remote_usage_script(),
            [],
            on=clean_machine,
            input_text=json.dumps(_build_probe_payload(runs)),
            runner=runner,
            timeout=timeout,
        )
    except HerdrError as exc:
        logger.warning("Remote usage probe failed for machine %s: %s", clean_machine, exc)
        return {}, {}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.debug("Remote usage probe error for machine %s: %s", clean_machine, exc)
        return {}, {}
    if int(getattr(proc, "returncode", 1)) != 0 or not (stdout := (getattr(proc, "stdout", "") or "").strip()):
        return {}, {}
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return {}, {}
    if not isinstance(parsed, dict):
        return {}, {}
    return (
        parsed["usage"] if isinstance(parsed.get("usage"), dict) else {},
        parsed["repo_proc"] if isinstance(parsed.get("repo_proc"), dict) else {},
    )


__all__ = [
    "_REPO_PROC_MAX_BYTES",
    "infer_context_window",
    "lookup_terminal",
    "parse_session_usage",
    "probe_local_runs_usage",
    "probe_remote_runs_usage",
]
