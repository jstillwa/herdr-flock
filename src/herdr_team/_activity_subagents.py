"""Pi and Claude JSONL subagent activity detectors."""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from herdr_team.prompts import encode_claude_project_dir, pi_dir_candidates

_CLAUDE_SUBAGENT_TOOLS = frozenset({"Agent", "Task", "TaskExecute"})
_MAX_CLAUDE_TAIL_BYTES = 65536
_PI_MAX_AGE_SEC = 1200


def _norm_cwd(path_str: str) -> list[str]:
    cleaned = (path_str or "").strip()
    if not cleaned:
        return []
    candidates = [os.path.normpath(cleaned).rstrip("/") or "/"]
    try:
        resolved = os.path.realpath(cleaned).rstrip("/") or "/"
        if resolved not in candidates:
            candidates.append(resolved)
    except OSError:
        pass
    return candidates


def _cwds_match(cwd_a: str, cwd_b: str) -> bool:
    norms_a = set(_norm_cwd(cwd_a))
    norms_b = set(_norm_cwd(cwd_b))
    if not norms_a or not norms_b:
        return False
    return bool(norms_a & norms_b)


def _parse_timestamp_sec(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        return val / 1000.0 if val > 1e12 else val
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            val = float(text)
            return val / 1000.0 if val > 1e12 else val
        except ValueError:
            pass
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _default_tmp_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in (os.environ.get("TMPDIR"), "/tmp", tempfile.gettempdir()):
        if not candidate:
            continue
        p = Path(candidate)
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        roots.append(p)
    return roots


def _scan_pi_subagent_runs(
    *,
    tmp_roots: list[Path] | None = None,
    now_ts: float | None = None,
) -> list[dict[str, str]]:
    """Scan pi-subagents async status.json artifacts once per tick."""
    roots = list(tmp_roots) if tmp_roots is not None else _default_tmp_roots()
    now = float(now_ts) if now_ts is not None else time.time()
    scanned: list[dict[str, str]] = []
    seen_files: set[str] = set()

    for root in roots:
        try:
            root_path = Path(root)
            if not root_path.is_dir():
                continue
            status_files = sorted(root_path.glob("pi-subagents-uid-*/async-subagent-runs/*/status.json"))
        except OSError:
            continue

        for status_file in status_files:
            try:
                real_key = str(status_file.resolve())
            except OSError:
                real_key = str(status_file)
            if real_key in seen_files:
                continue
            seen_files.add(real_key)

            try:
                raw_text = status_file.read_text(encoding="utf-8", errors="replace")
                data = json.loads(raw_text)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue

            if str(data.get("state") or "").strip().lower() != "running":
                continue

            ts = None
            for key in ("updatedAt", "lastUpdate", "lastActivityAt", "startedAt"):
                ts = _parse_timestamp_sec(data.get(key))
                if ts is not None:
                    break
            if ts is None:
                try:
                    ts = status_file.stat().st_mtime
                except OSError:
                    continue
            if now - ts > _PI_MAX_AGE_SEC:
                continue

            rec_cwd = str(data.get("cwd") or "").strip()
            if not rec_cwd and isinstance(data.get("meta"), dict):
                rec_cwd = str(data["meta"].get("cwd") or "").strip()
            if not rec_cwd:
                meta_path = status_file.parent / "meta.json"
                try:
                    if meta_path.is_file():
                        meta_obj = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
                        if isinstance(meta_obj, dict):
                            rec_cwd = str(meta_obj.get("cwd") or "").strip()
                except (OSError, ValueError):
                    pass

            label = str(data.get("agent") or "").strip()
            if not label and isinstance(data.get("steps"), list):
                for step in data["steps"]:
                    if isinstance(step, dict) and str(step.get("status") or "").lower() in ("running", "working"):
                        label = str(step.get("agent") or step.get("label") or "").strip()
                        if label:
                            break

            scanned.append(
                {
                    "cwd": rec_cwd,
                    "session_id": str(data.get("sessionId") or "").strip(),
                    "label": label,
                }
            )
    return scanned


def _match_pi_subagents(cwd: str, scanned_runs: list[dict[str, str]]) -> dict[str, Any]:
    """Match pre-scanned running pi-subagent runs against a single terminal cwd."""
    count = 0
    labels: list[str] = []
    candidates: list[str] | None = None

    for run in scanned_runs:
        rec_cwd = run["cwd"]
        if rec_cwd:
            if not cwd or not _cwds_match(cwd, rec_cwd):
                continue
        else:
            if not cwd:
                continue
            session_id = run["session_id"]
            if not session_id or "--" not in session_id:
                continue
            if candidates is None:
                candidates = [cand for c in dict.fromkeys([*_norm_cwd(cwd), cwd]) for cand in pi_dir_candidates(c)]
            if not candidates or not any(cand in session_id for cand in candidates):
                continue

        count += 1
        label = run["label"]
        if label and label not in labels and len(labels) < 3:
            labels.append(label)

    if count == 0:
        return {"subagents": 0, "summary": ""}
    if count == 1:
        summary = f"pi subagent ({labels[0]})" if labels else "1 pi subagent"
    else:
        summary = f"{count} pi subagents"
        if labels:
            summary += f" ({', '.join(labels)})"
    return {"subagents": count, "summary": summary}


def detect_pi_subagents(
    cwd: str,
    *,
    tmp_roots: list[Path] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Scan pi-subagents async status.json artifacts for live running subagents."""
    scanned = _scan_pi_subagent_runs(tmp_roots=tmp_roots, now_ts=now_ts)
    return _match_pi_subagents(cwd, scanned)


def _realpath_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _resolve_claude_session_file(
    pids: list[int],
    cwd: str,
    projects_root: Path,
    sessions_dir: Path,
    *,
    max_age_sec: int = 1200,
    now: float | None = None,
) -> Path | None:
    if not pids or not sessions_dir.is_dir() or not projects_root.is_dir():
        return None
    eff_now = time.time() if now is None else now
    for pid in pids:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            continue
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
        mcwd = str(meta.get("cwd") or cwd or "").strip()
        target: Path | None = None
        for raw_c in dict.fromkeys([*(_norm_cwd(mcwd)), mcwd]):
            if not raw_c:
                continue
            enc = encode_claude_project_dir(raw_c)
            if enc and (cand := projects_root / enc / f"{sid}.jsonl").is_file():
                target = cand
                break
        if target is None:
            hits = list(projects_root.glob(f"*/{sid}.jsonl"))
            if hits:
                target = hits[0]
        if target is not None:
            try:
                mtime = target.stat().st_mtime
            except OSError:
                continue
            if max_age_sec >= 0 and (eff_now - mtime) > max_age_sec:
                return None
            return target
    return None


def _scan_claude_dir_files(
    cwd: str,
    projects_root: Path,
    *,
    max_age_sec: int = 1200,
    now: float | None = None,
    dir_cache: dict[str, list[tuple[float, Path]]] | None = None,
) -> list[tuple[float, Path]]:
    clean_cwd = (cwd or "").strip()
    if not clean_cwd:
        return []
    eff_now = time.time() if now is None else now
    recent_files: list[tuple[float, Path]] = []
    seen_dirs: set[str] = set()
    for raw_path in _norm_cwd(clean_cwd) + [clean_cwd]:
        enc = encode_claude_project_dir(raw_path)
        if not enc:
            continue
        cand = projects_root / enc
        key = str(cand)
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        if dir_cache is not None and key in dir_cache:
            recent_files.extend(dir_cache[key])
            continue
        dir_entries: list[tuple[float, Path]] = []
        try:
            if cand.is_dir():
                for jf in cand.glob("*.jsonl"):
                    try:
                        mtime = jf.stat().st_mtime
                    except OSError:
                        continue
                    if max_age_sec >= 0 and (eff_now - mtime) > max_age_sec:
                        continue
                    dir_entries.append((mtime, jf))
        except OSError:
            dir_entries = []
        if dir_cache is not None:
            dir_cache[key] = dir_entries
        recent_files.extend(dir_entries)
    recent_files.sort(key=lambda item: (item[0], str(item[1])), reverse=True)
    return recent_files


def _parse_claude_jsonl_tail(target: Path) -> dict[str, Any]:
    try:
        with target.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size > _MAX_CLAUDE_TAIL_BYTES:
                fh.seek(size - _MAX_CLAUDE_TAIL_BYTES)
            else:
                fh.seek(0)
            chunk = fh.read(_MAX_CLAUDE_TAIL_BYTES)
    except OSError:
        return {"subagents": 0, "bg_jobs": 0, "summary": ""}

    text = chunk.decode("utf-8", errors="replace")
    open_subagents: dict[str, str] = {}
    open_bg_jobs: dict[str, str] = {}

    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        blocks: list[Any] = []
        msg = obj.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            blocks = msg["content"]
        elif isinstance(obj.get("content"), list):
            blocks = obj["content"]

        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "tool_use":
                tuid = str(block.get("id") or "").strip()
                name = str(block.get("name") or "").strip()
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                if not tuid:
                    continue
                if name in _CLAUDE_SUBAGENT_TOOLS:
                    open_subagents[tuid] = name
                elif name == "Bash" and inp.get("run_in_background") is True:
                    open_bg_jobs[tuid] = "Bash(bg)"
            elif btype == "tool_result":
                tuid = str(block.get("tool_use_id") or "").strip()
                if tuid:
                    open_subagents.pop(tuid, None)
                    open_bg_jobs.pop(tuid, None)

    sub_count = len(open_subagents)
    bg_count = len(open_bg_jobs)
    summary_parts: list[str] = []
    if sub_count == 1:
        summary_parts.append("1 claude subagent")
    elif sub_count > 1:
        summary_parts.append(f"{sub_count} claude subagents")
    if bg_count == 1:
        summary_parts.append("1 claude bg job")
    elif bg_count > 1:
        summary_parts.append(f"{bg_count} claude bg jobs")

    return {
        "subagents": sub_count,
        "bg_jobs": bg_count,
        "summary": ", ".join(summary_parts),
    }


def detect_claude_open_subagents(
    cwd: str,
    *,
    claude_projects_dir: Path | None = None,
    claude_sessions_dir: Path | None = None,
    pids: list[int] | None = None,
    max_age_sec: int = 1200,
) -> dict[str, Any]:
    """Detect unmatched Agent/Task or background Bash tool_use blocks in Claude JSONL tail."""
    clean_cwd = (cwd or "").strip()
    if not clean_cwd and not pids:
        return {"subagents": 0, "bg_jobs": 0, "summary": ""}

    root = Path(claude_projects_dir) if claude_projects_dir is not None else Path("~/.claude/projects").expanduser()
    sessions_root = (
        Path(claude_sessions_dir) if claude_sessions_dir is not None else Path("~/.claude/sessions").expanduser()
    )
    try:
        if not root.is_dir():
            return {"subagents": 0, "bg_jobs": 0, "summary": ""}
    except OSError:
        return {"subagents": 0, "bg_jobs": 0, "summary": ""}

    now = time.time()
    if pids:
        verified = _resolve_claude_session_file(
            list(pids),
            clean_cwd,
            root,
            sessions_root,
            max_age_sec=max_age_sec,
            now=now,
        )
        if verified is not None:
            return _parse_claude_jsonl_tail(verified)

    if not clean_cwd:
        return {"subagents": 0, "bg_jobs": 0, "summary": ""}

    recent_files = _scan_claude_dir_files(clean_cwd, root, max_age_sec=max_age_sec, now=now)
    if not recent_files:
        return {"subagents": 0, "bg_jobs": 0, "summary": ""}
    return _parse_claude_jsonl_tail(recent_files[0][1])
