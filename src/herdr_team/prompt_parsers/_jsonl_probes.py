"""JSONL prompt probe helpers for Claude Code, Pi, and Codex."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir, pi_dir_candidates

# --- BEGIN PROMPT_PROBES ---
_PI_MAP_MAX_BYTES = 65536


def _pi_map_pid_alive(pid: int) -> bool:
    if pid <= 0 or os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _is_secure_pi_path(st: os.stat_result, *, is_dir: bool) -> bool:
    import stat

    mode = st.st_mode
    if stat.S_ISLNK(mode) or (not stat.S_ISDIR(mode) if is_dir else not stat.S_ISREG(mode)):
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return os.name == "nt" or (stat.S_IMODE(mode) & 0o077) == 0


def _is_safe_pi_id(raw: str) -> str:
    import re

    clean = (raw or "").strip()
    if not clean or clean in (".", "..") or re.fullmatch(r"[A-Za-z0-9_.:-]+", clean) is None:
        return ""
    return clean


def _read_secure_pi_map(map_dir: Path, name: str, *, is_pid_file: bool, bare_id: str, pids: list[int]) -> Path | None:
    import stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    dir_fd = -1
    try:
        if os.name != "nt" and os.open in os.supports_dir_fd:
            dflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
            dir_fd = os.open(map_dir, dflags)
            if not _is_secure_pi_path(os.fstat(dir_fd), is_dir=True):
                return None
            fd = os.open(name, flags, dir_fd=dir_fd)
        else:
            if not _is_secure_pi_path(os.lstat(map_dir), is_dir=True):
                return None
            mf = map_dir / name
            if os.name == "nt" and not _is_secure_pi_path(os.lstat(mf), is_dir=False):
                return None
            fd = os.open(mf, flags)
    except OSError:
        return None
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if not _is_secure_pi_path(st, is_dir=False) or st.st_size > _PI_MAP_MAX_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        while total <= _PI_MAP_MAX_BYTES:
            if not (chunk := os.read(fd, _PI_MAP_MAX_BYTES + 1 - total)):
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > _PI_MAP_MAX_BYTES:
            return None
        raw = b"".join(chunks).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    if not raw.startswith("{"):
        return None
    try:
        meta = json.loads(raw)
    except ValueError:
        return None
    mp = meta.get("pid") if isinstance(meta, dict) else None
    if not isinstance(mp, int) or isinstance(mp, bool) or mp <= 0:
        return None
    if is_pid_file:
        if str(mp) != name:
            return None
    else:
        raw_hc_id = meta.get("hcTerminalId")
        clean_hc_id = raw_hc_id.strip() if isinstance(raw_hc_id, str) else ""
        if raw_hc_id is not None and clean_hc_id != bare_id:
            return None
        if pids:
            if mp not in pids:
                return None
        elif clean_hc_id != bare_id or not _pi_map_pid_alive(mp):
            return None
    raw_sf = meta.get("sessionFile") or meta.get("session_file") or meta.get("path")
    if not isinstance(raw_sf, str) or not (sf := raw_sf.strip()):
        return None
    cand = Path(sf).expanduser()
    try:
        cst = os.lstat(cand)
        if stat.S_ISLNK(cst.st_mode) or not stat.S_ISREG(cst.st_mode):
            return None
        if hasattr(os, "getuid") and cst.st_uid != os.getuid():
            return None
    except OSError:
        return None
    return cand


def _normalize_questions(raw_qs: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for q in raw_qs:
        if not isinstance(q, dict):
            continue
        opts: list[dict[str, str]] = []
        for opt in q.get("options") or []:
            if isinstance(opt, dict):
                opts.append(
                    {
                        "label": str(opt.get("label") or opt.get("title") or opt.get("text") or ""),
                        "description": str(opt.get("description") or ""),
                    }
                )
            elif isinstance(opt, str) and opt.strip():
                opts.append({"label": opt.strip(), "description": ""})
        header = str(q.get("header") or q.get("title") or "")
        question = str(q.get("question") or q.get("prompt") or "")
        multi = bool(q.get("multiSelect", q.get("multi_select", False)))
        out.append(
            {
                "header": header,
                "question": question,
                "multiSelect": multi,
                "options": opts,
            }
        )
    return out


def _norm_txt(s: str) -> str:
    return " ".join((s or "").lower().split())


def _norm_screen(s: str) -> str:
    cleaned = []
    for ln in (s or "").splitlines():
        st = ln.lstrip().removeprefix("\u2502")
        cleaned.append(st.strip())
    return " ".join(" ".join(cleaned).lower().split())


def _match_candidates(cands: list[tuple[Any, ...]], needle: str) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    first_m: list[tuple[Any, ...]] = []
    any_m: list[tuple[Any, ...]] = []
    if not needle:
        return first_m, any_m
    for cand in cands:
        qs = cand[3]
        for qi, q in enumerate(qs):
            nq = _norm_txt(q.get("question") or "")
            if not nq:
                continue
            prefix = nq[: min(40, len(nq))]
            if nq in needle or prefix in needle or (len(needle) >= 20 and needle in nq):
                if qi == 0:
                    first_m.append(cand)
                else:
                    any_m.append(cand)
                break
    return first_m, any_m


def _select_candidate(
    candidates: list[tuple[Any, ...]],
    expected_msg: str,
    screen_text: str,
    session_verified: bool,
) -> dict[str, Any] | None:
    norm_expected = _norm_txt(expected_msg)
    norm_screen = _norm_screen(screen_text)
    chosen = None

    if norm_expected:
        first_matches, any_matches = _match_candidates(candidates, norm_expected)
        if first_matches:
            first_matches.sort(key=lambda c: (c[0], c[1]))
            chosen = first_matches[0]
        elif any_matches:
            any_matches.sort(key=lambda c: (c[0], c[1]))
            chosen = any_matches[0]

    if chosen is None and norm_screen:
        first_matches, any_matches = _match_candidates(candidates, norm_screen)
        if first_matches:
            first_matches.sort(key=lambda c: (c[0], c[1]))
            chosen = first_matches[0]
        elif any_matches:
            any_matches.sort(key=lambda c: (c[0], c[1]))
            chosen = any_matches[0]

    if chosen is None:
        if session_verified:
            if (not norm_expected and not norm_screen) or (not norm_screen and len(norm_expected) < 20):
                candidates.sort(key=lambda c: (c[0], c[1]))
                chosen = candidates[0]
        else:
            distinct_files = {c[4] for c in candidates}
            if not norm_expected and not norm_screen and len(distinct_files) == 1:
                candidates.sort(key=lambda c: (c[0], c[1]))
                chosen = candidates[0]

    if chosen is None:
        return None
    return {
        "tool_use_id": chosen[2],
        "questions": chosen[3],
        "session_file": chosen[4],
    }


def _parse_pids_arg(raw: str) -> list[int]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [p for p in parsed if isinstance(p, int) and not isinstance(p, bool) and p > 0]


def _norm_cwd(p: str) -> str:
    s = (p or "").strip()
    if len(s) > 1:
        s = s.rstrip("/")
    return s


def _target_cwds(raw_cwd: str) -> set[str]:
    targets: set[str] = set()
    if raw_cwd:
        targets.add(_norm_cwd(raw_cwd))
        try:
            targets.add(_norm_cwd(str(Path(raw_cwd).resolve())))
        except OSError:
            pass
    return targets


def _collect_existing_dirs(paths: list[Path]) -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for d in paths:
        key = str(d)
        if key not in seen and d.is_dir():
            seen.add(key)
            dirs.append(d)
    return dirs


def _iter_blocks(obj: Any) -> list[Any]:
    if not isinstance(obj, dict):
        return []
    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        return msg["content"]
    if isinstance(obj.get("content"), list):
        return obj["content"]
    return []


def _probe_claude(argv: list[str]) -> dict[str, Any] | None:
    encoded_dir = argv[0] if len(argv) > 0 else ""
    expected_msg = argv[1] if len(argv) > 1 else ""
    raw_cwd = argv[2] if len(argv) > 2 else ""
    pids = _parse_pids_arg(argv[3] if len(argv) > 3 else "")
    screen_text = argv[4] if len(argv) > 4 else ""

    projects_root = Path("~/.claude/projects").expanduser()
    if not projects_root.is_dir():
        return None

    jsonl_files: list[Path] = []
    seen_files: set[str] = set()
    pid_session_resolved = False
    session_verified = False

    sessions_dir = Path("~/.claude/sessions").expanduser()
    if pids and sessions_dir.is_dir():
        for pid in pids:
            mf = sessions_dir / f"{pid}.json"
            if not mf.is_file():
                continue
            try:
                meta = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            meta_pid = meta.get("pid")
            if isinstance(meta_pid, int) and not isinstance(meta_pid, bool) and meta_pid != pid:
                continue
            sid = str(meta.get("sessionId") or meta.get("session_id") or "").strip()
            if not sid:
                continue
            pid_session_resolved = True
            mcwd = str(meta.get("cwd") or "").strip()
            cand_dirs: list[Path] = []
            for c in (mcwd, raw_cwd):
                if not c:
                    continue
                if enc := encode_claude_project_dir(c):
                    cand_dirs.append(projects_root / enc)
                try:
                    if enc_res := encode_claude_project_dir(str(Path(c).resolve())):
                        cand_dirs.append(projects_root / enc_res)
                except OSError:
                    pass
            found_file = None
            for d in cand_dirs:
                jf = d / f"{sid}.jsonl"
                if jf.is_file():
                    found_file = jf
                    break
            if found_file is None and (hits := list(projects_root.glob(f"*/{sid}.jsonl"))):
                found_file = hits[0]
            if found_file is not None and str(found_file) not in seen_files:
                seen_files.add(str(found_file))
                jsonl_files.append(found_file)
                session_verified = True

    if not pid_session_resolved:
        raw_candidates: list[Path] = []
        if encoded_dir:
            raw_candidates.append(projects_root / encoded_dir)
        if raw_cwd:
            if enc_raw := encode_claude_project_dir(raw_cwd):
                raw_candidates.append(projects_root / enc_raw)
            try:
                if enc_res := encode_claude_project_dir(str(Path(raw_cwd).resolve())):
                    raw_candidates.append(projects_root / enc_res)
            except OSError:
                pass
        for d in _collect_existing_dirs(raw_candidates):
            for f in d.glob("*.jsonl"):
                if str(f) not in seen_files:
                    seen_files.add(str(f))
                    jsonl_files.append(f)

    if not jsonl_files:
        return None

    jsonl_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    jsonl_files = jsonl_files[:5]

    candidates: list[tuple[Any, ...]] = []
    for file_idx, jf in enumerate(jsonl_files):
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                tail = list(deque(fh, maxlen=120))
        except OSError:
            continue
        answered_ids: set[str] = set()
        ask_blocks: list[tuple[int, str, list[Any]]] = []
        for line_idx, line in enumerate(tail):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            for block in _iter_blocks(obj):
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_result":
                    if tuid := block.get("tool_use_id"):
                        answered_ids.add(str(tuid))
                elif btype == "tool_use" and block.get("name") == "AskUserQuestion":
                    bid = str(block.get("id") or "")
                    inp = block.get("input")
                    if bid and isinstance(inp, dict) and isinstance(inp.get("questions"), list):
                        ask_blocks.append((line_idx, bid, inp["questions"]))
        for line_idx, bid, raw_qs in ask_blocks:
            if bid in answered_ids:
                continue
            if norm_qs := _normalize_questions(raw_qs):
                candidates.append((file_idx, -line_idx, bid, norm_qs, str(jf)))

    if not candidates:
        return None
    return _select_candidate(candidates, expected_msg, screen_text, session_verified)


def _probe_pi(argv: list[str]) -> dict[str, Any] | None:
    encoded_dir = argv[0] if len(argv) > 0 else ""
    expected_msg = argv[1] if len(argv) > 1 else ""
    raw_cwd = argv[2] if len(argv) > 2 else ""
    pids = _parse_pids_arg(argv[3] if len(argv) > 3 else "")
    terminal_id = argv[4] if len(argv) > 4 else ""
    screen_text = argv[5] if len(argv) > 5 else ""

    target_cwds = _target_cwds(raw_cwd)
    jsonl_files: list[Path] = []
    seen_files: set[str] = set()
    pid_session_resolved = False
    session_verified = False

    rdirs: list[str] = []
    for env_k in ("XDG_RUNTIME_DIR", "TMPDIR"):
        val = os.environ.get(env_k)
        if val and val not in rdirs:
            rdirs.append(val)
    if hasattr(os, "getuid"):
        uid_dir = f"/run/user/{os.getuid()}"
        if uid_dir not in rdirs:
            rdirs.append(uid_dir)
    tmp_def = tempfile.gettempdir()
    if tmp_def not in rdirs:
        rdirs.append(tmp_def)
    if "/tmp" not in rdirs:
        rdirs.append("/tmp")

    safe_tid = _is_safe_pi_id(terminal_id)
    map_names = [(str(pid), True) for pid in pids]
    if safe_tid:
        map_names.append((f"hc-{safe_tid}", False))

    for rdir in rdirs:
        map_dir = Path(rdir) / "herdr-pi"
        for name, is_pid_file in map_names:
            cand = _read_secure_pi_map(map_dir, name, is_pid_file=is_pid_file, bare_id=safe_tid, pids=pids)
            if cand is None:
                continue
            pid_session_resolved = True
            if str(cand) not in seen_files:
                seen_files.add(str(cand))
                jsonl_files.append(cand)
                session_verified = True
            if is_pid_file:
                break

    if not pid_session_resolved:
        sessions_root = Path("~/.pi/agent/sessions").expanduser()
        if sessions_root.is_dir():
            primary_candidates: list[Path] = []
            fallback_candidates: list[Path] = []
            if encoded_dir:
                primary_candidates.append(sessions_root / encoded_dir)
            if raw_cwd:
                cwd_variants = [raw_cwd]
                try:
                    resolved = str(Path(raw_cwd).resolve())
                    if resolved not in cwd_variants:
                        cwd_variants.append(resolved)
                except OSError:
                    pass
                for variant in cwd_variants:
                    cands = pi_dir_candidates(variant)
                    if not cands:
                        continue
                    primary_candidates.append(sessions_root / cands[0])
                    if len(cands) > 1:
                        fallback_candidates.append(sessions_root / cands[1])

            for d in _collect_existing_dirs(primary_candidates):
                for f in d.glob("*.jsonl"):
                    if str(f) not in seen_files:
                        seen_files.add(str(f))
                        jsonl_files.append(f)

            if not jsonl_files:
                for d in _collect_existing_dirs(fallback_candidates):
                    for f in d.glob("*.jsonl"):
                        if str(f) not in seen_files:
                            seen_files.add(str(f))
                            jsonl_files.append(f)

    if not jsonl_files:
        return None

    jsonl_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    jsonl_files = jsonl_files[:5]

    candidates: list[tuple[Any, ...]] = []
    for file_idx, jf in enumerate(jsonl_files):
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                tail = list(deque(fh, maxlen=200))
        except OSError:
            continue
        session_cwd = ""
        answered_lines: dict[str, int] = {}
        ask_blocks: list[tuple[int, str, list[Any]]] = []
        for line_idx, line in enumerate(tail):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("type") == "session" and obj.get("cwd"):
                session_cwd = _norm_cwd(str(obj.get("cwd")))
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            if msg.get("role") == "toolResult" and (tid := (msg.get("toolCallId") or msg.get("tool_use_id"))):
                answered_lines[str(tid)] = line_idx
            blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype in ("tool_result", "toolResult"):
                    if tid := (block.get("tool_use_id") or block.get("toolCallId")):
                        answered_lines[str(tid)] = line_idx
                elif btype in ("toolCall", "tool_use") and block.get("name") == "ask_user_question":
                    bid = str(block.get("id") or "")
                    raw_args = block.get("arguments") if "arguments" in block else block.get("input")
                    if isinstance(raw_args, str):
                        try:
                            raw_args = json.loads(raw_args)
                        except ValueError:
                            raw_args = None
                    if bid and isinstance(raw_args, dict) and isinstance(raw_args.get("questions"), list):
                        ask_blocks.append((line_idx, bid, raw_args["questions"]))
        if not session_verified and target_cwds and session_cwd and session_cwd not in target_cwds:
            continue
        for line_idx, bid, raw_qs in ask_blocks:
            if answered_lines.get(bid, -1) > line_idx:
                continue
            if norm_qs := _normalize_questions(raw_qs):
                candidates.append((file_idx, -line_idx, bid, norm_qs, str(jf)))

    if not candidates:
        return None
    return _select_candidate(candidates, expected_msg, screen_text, session_verified)


def _find_open_codex_rollouts(sessions_root: Path, pids: list[int]) -> list[Path]:
    if not pids:
        return []
    found: list[Path] = []
    seen: set[str] = set()
    root_str = str(sessions_root)
    root_res = str(sessions_root.resolve()) if sessions_root.exists() else root_str
    for pid in pids:
        fd_dir = Path(f"/proc/{pid}/fd")
        if fd_dir.is_dir():
            try:
                for entry in fd_dir.iterdir():
                    try:
                        target = os.readlink(entry)
                    except OSError:
                        continue
                    if (
                        target.endswith(".jsonl")
                        and "rollout-" in Path(target).name
                        and (target.startswith((root_str, root_res)))
                    ):
                        p = Path(target)
                        if p.is_file() and str(p) not in seen:
                            seen.add(str(p))
                            found.append(p)
            except OSError:
                pass
        if found:
            continue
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
                for line in (proc.stdout or "").splitlines():
                    if not line.startswith("n"):
                        continue
                    target = line[1:].strip()
                    if (
                        target.endswith(".jsonl")
                        and "rollout-" in Path(target).name
                        and (target.startswith((root_str, root_res)))
                    ):
                        p = Path(target)
                        if p.is_file() and str(p) not in seen:
                            seen.add(str(p))
                            found.append(p)
        except (OSError, subprocess.SubprocessError):
            pass
    return found


def _extract_head_cwd(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= 20:
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("type") in ("session_meta", "turn_context"):
                    p = obj.get("payload")
                    if isinstance(p, dict) and p.get("cwd"):
                        return _norm_cwd(str(p.get("cwd")))
    except OSError:
        pass
    return ""


def _probe_codex(argv: list[str]) -> dict[str, Any] | None:
    raw_cwd = argv[0] if len(argv) > 0 else ""
    expected_msg = argv[1] if len(argv) > 1 else ""
    pids = _parse_pids_arg(argv[2] if len(argv) > 2 else "")
    screen_text = argv[3] if len(argv) > 3 else ""

    sessions_root = Path("~/.codex/sessions").expanduser()
    target_cwds = _target_cwds(raw_cwd)

    rollout_files = _find_open_codex_rollouts(sessions_root, pids)
    session_verified = bool(rollout_files)

    if not rollout_files:
        if not sessions_root.is_dir():
            return None
        if not target_cwds and not expected_msg and not screen_text:
            return None
        all_files = sorted(sessions_root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not all_files:
            return None
        for rf in all_files[:25]:
            if target_cwds:
                rec_cwd = _extract_head_cwd(rf)
                if not rec_cwd or rec_cwd not in target_cwds:
                    continue
            rollout_files.append(rf)
            if len(rollout_files) >= 5:
                break

    if not rollout_files:
        return None

    candidates: list[tuple[Any, ...]] = []
    for file_idx, rf in enumerate(rollout_files):
        try:
            with rf.open("r", encoding="utf-8", errors="replace") as fh:
                tail = list(deque(fh, maxlen=200))
        except OSError:
            continue
        tail_cwd = ""
        answered_lines: dict[str, int] = {}
        ask_blocks: list[tuple[int, str, list[Any]]] = []
        for line_idx, line in enumerate(tail):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            otype = obj.get("type")
            payload = obj.get("payload")
            if otype in ("session_meta", "turn_context") and isinstance(payload, dict) and payload.get("cwd"):
                tail_cwd = _norm_cwd(str(payload.get("cwd")))
            if otype == "response_item" and isinstance(payload, dict):
                ptype = payload.get("type")
                if ptype == "function_call_output":
                    if cid := str(payload.get("call_id") or ""):
                        answered_lines[cid] = line_idx
                elif ptype == "function_call" and payload.get("name") in ("request_user_input", "ask_user_question"):
                    cid = str(payload.get("call_id") or payload.get("id") or "")
                    raw_args = payload.get("arguments")
                    if isinstance(raw_args, str):
                        try:
                            raw_args = json.loads(raw_args)
                        except ValueError:
                            raw_args = None
                    if cid and isinstance(raw_args, dict) and isinstance(raw_args.get("questions"), list):
                        ask_blocks.append((line_idx, cid, raw_args["questions"]))
        if not session_verified and target_cwds and tail_cwd and tail_cwd not in target_cwds:
            continue
        for line_idx, cid, raw_qs in ask_blocks:
            if answered_lines.get(cid, -1) > line_idx:
                continue
            if norm_qs := _normalize_questions(raw_qs):
                candidates.append((file_idx, -line_idx, cid, norm_qs, str(rf)))

    if not candidates:
        return None
    return _select_candidate(candidates, expected_msg, screen_text, session_verified)


# --- END PROMPT_PROBES ---
