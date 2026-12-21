"""Shared local JSONL diagnostic logging, redaction, and log-reading primitives."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import sys
import threading
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from herdr_team.core.time import parse_iso, utc_iso, utc_now

DEFAULT_HUB_LOG_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_HUB_LOG_BACKUPS = 3
DEFAULT_CLI_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_CLI_LOG_BACKUPS = 2
MAX_DIAG_DETAIL_CHARS = 500
VALID_DIAG_SOURCES: frozenset[str] = frozenset({"hub", "client", "cli", "drain"})

LEVEL_ORDER: dict[str, int] = {
    "debug": 10,
    "info": 20,
    "warn": 30,
    "error": 40,
}

_BEARER_RE = re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"\b(authorization|auth[_-]?token|hub[_-]?token|bd[_-]?token|api[_-]?key|token|secret|password)"
    r"((?:\\?[\"'])?\s*[:=]\s*)"
    r"(\\\"(?:\\\\\\\\|\\\\\\\"|\\\\[^\"\\]|\\(?![\"\\])|[^\"\\])*(?:\\\"|(?=$))"
    r"|\"(?:\\.|[^\"\\])*(?:\"|(?=$))"
    r"|'(?:\\.|[^'\\])*(?:'|(?=$))"
    r"|[^\s,;}\]]+)",
    re.IGNORECASE,
)
_CTRL_WS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_RELATIVE_SINCE_RE = re.compile(r"^(\d+)\s*([smhd])$", re.IGNORECASE)
_DRAIN_NONZERO_FAIL_RE = re.compile(r"\b(?:failed|errors)=[1-9]\d*\b")
_DRAIN_ISO_PREFIX_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+(?:(DEBUG|INFO|WARN|WARNING|ERROR)\s+)?(.*)$"
)
_DRAIN_TAIL_MAX_BYTES = 256 * 1024
_CLI_LOG_LOCK = threading.Lock()


def default_state_dir(home_dir: Path | str | None = None) -> Path:
    """Return the local herdr-team state directory (respecting ``HERDR_TEAM_STATE_DIR``)."""
    env_dir = os.environ.get("HERDR_TEAM_STATE_DIR", "").strip()
    if env_dir and home_dir is None:
        return Path(env_dir).expanduser()
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".local" / "state" / "herdr-team"


def _default_drain_log_path(base: Path, *, explicit_state_dir: bool) -> Path:
    primary = base / "drain.log"
    if explicit_state_dir or primary.is_file() or primary.with_name("drain.log.jsonl").is_file():
        return primary
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data) / "herdr-team" / "drain.log"
    return primary


def drain_log_paths(state_dir: Path | str | None = None) -> tuple[Path, Path]:
    """Return ``(drain_text_log_path, drain_jsonl_log_path)`` in the same canonical directory."""
    explicit = state_dir is not None or bool(os.environ.get("HERDR_TEAM_STATE_DIR", "").strip())
    base = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
    text_path = _default_drain_log_path(base, explicit_state_dir=explicit)
    return text_path, text_path.with_name("drain.log.jsonl")


def diag_log_paths(state_dir: Path | str | None = None) -> dict[str, Path]:
    """Return canonical diagnostic log file paths keyed by source."""
    base = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
    drain_text, _ = drain_log_paths(state_dir)
    return {
        "hub": base / "hub.log.jsonl",
        "client": base / "client.log.jsonl",
        "cli": base / "cli.log.jsonl",
        "drain": drain_text,
    }


def normalize_diag_level(raw: str | int | None) -> str:
    """Normalize a level string or Python logging numeric level into debug|info|warn|error."""
    if isinstance(raw, int):
        if raw >= logging.ERROR:
            return "error"
        if raw >= logging.WARNING:
            return "warn"
        if raw >= logging.INFO:
            return "info"
        return "debug"
    clean = str(raw or "").strip().lower()
    if clean in ("error", "err", "critical", "fatal"):
        return "error"
    if clean in ("warn", "warning"):
        return "warn"
    if clean == "info":
        return "info"
    if clean == "debug":
        return "debug"
    return "info"


def sanitize_diag_url(raw: str | None) -> str:
    """Strip userinfo, query parameters, and fragments from a URL or HTTP path."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "://" in text:
        try:
            parts = urlsplit(text)
            netloc = parts.hostname or ""
            if ":" in netloc and not netloc.startswith("["):
                netloc = f"[{netloc}]"
            if parts.port is not None:
                netloc = f"{netloc}:{parts.port}"
            cleaned = urlunsplit((parts.scheme, netloc, parts.path or "/", "", ""))
            return sanitize_diag_text(cleaned, max_len=240)
        except ValueError:
            pass
    no_frag = text.split("#", 1)[0]
    no_query = no_frag.split("?", 1)[0]
    return sanitize_diag_text(no_query, max_len=240)


def _redact_secret_kv(match: re.Match[str]) -> str:
    key, sep, val = match.group(1), match.group(2), match.group(3)
    if val.startswith('\\"'):
        return f'{key}{sep}\\"[REDACTED]\\"'
    if val.startswith('"'):
        return f'{key}{sep}"[REDACTED]"'
    if val.startswith("'"):
        return f"{key}{sep}'[REDACTED]'"
    return f"{key}{sep}[REDACTED]"


def sanitize_diag_text(raw: Any, *, max_len: int = MAX_DIAG_DETAIL_CHARS) -> str:
    """Redact credentials, flatten control characters, and cap length for diagnostic output."""
    text = str(raw or "")
    if not text:
        return ""
    text = _BEARER_RE.sub(r"\1 [REDACTED]", text)
    text = _SECRET_KV_RE.sub(_redact_secret_kv, text)
    text = _CTRL_WS_RE.sub(" ", text).strip()
    if max_len > 3 and len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text[:max_len]


def build_diag_record(
    *,
    source: str,
    level: str | int,
    event: str,
    ts: str | None = None,
    method: str = "",
    target: str = "",
    status: int | None = None,
    duration_ms: float | None = None,
    timeout_ms: float | None = None,
    command: str = "",
    error: str = "",
    detail: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a compact, redacted diagnostic event dictionary."""
    rec: dict[str, Any] = {
        "ts": ts or utc_iso(),
        "source": str(source or "hub").strip().lower(),
        "level": normalize_diag_level(level),
        "event": sanitize_diag_text(event or "log", max_len=64),
    }
    if method:
        rec["method"] = sanitize_diag_text(method.upper(), max_len=16)
    if target:
        rec["target"] = (
            sanitize_diag_url(target)
            if ("://" in target or target.startswith("/"))
            else sanitize_diag_text(target, max_len=240)
        )
    if status is not None:
        rec["status"] = int(status)
    if duration_ms is not None:
        rec["duration_ms"] = round(float(duration_ms), 1)
    if timeout_ms is not None:
        rec["timeout_ms"] = round(float(timeout_ms))
    if command:
        rec["command"] = sanitize_diag_text(command, max_len=120)
    if error:
        rec["error"] = sanitize_diag_text(error, max_len=80)
    if detail:
        rec["detail"] = sanitize_diag_text(detail, max_len=MAX_DIAG_DETAIL_CHARS)
    if extra:
        for key, val in extra.items():
            if key in rec or val is None or val == "":
                continue
            if isinstance(val, (int, float, bool)):
                rec[str(key)] = val
            else:
                rec[str(key)] = sanitize_diag_text(val, max_len=240)
    return rec


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _open_append_private(path: Path, encoding: str = "utf-8"):
    _ensure_private_dir(path.parent)
    if os.name == "posix":
        fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        return os.fdopen(fd, "a", encoding=encoding)
    return path.open("a", encoding=encoding)


class OwnerOnlyRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that creates log files with owner-only 0600 permissions on POSIX."""

    def _open(self):  # type: ignore[override]
        return _open_append_private(Path(self.baseFilename), encoding=self.encoding or "utf-8")


class JsonlLogFormatter(logging.Formatter):
    """Format Python LogRecords into compact single-line diagnostic JSONL records."""

    def __init__(self, *, source: str = "hub") -> None:
        super().__init__()
        self._source = source

    def format(self, record: logging.LogRecord) -> str:
        diag = getattr(record, "diag", None)
        diag_map = diag if isinstance(diag, dict) else {}
        msg = record.getMessage()
        detail = str(diag_map.get("detail") or msg or "")
        error = str(diag_map.get("error") or "")
        if record.exc_info and record.exc_info[0] is not None:
            exc_name = record.exc_info[0].__name__
            exc_msg = str(record.exc_info[1] or "")
            if not error:
                error = exc_name
            if exc_msg and exc_msg not in detail:
                detail = f"{detail}: {exc_name}: {exc_msg}" if detail else f"{exc_name}: {exc_msg}"

        extra_fields: dict[str, Any] = {}
        reserved = {"event", "method", "target", "status", "duration_ms", "timeout_ms", "command", "error", "detail"}
        for key, val in diag_map.items():
            if key not in reserved:
                extra_fields[key] = val
        if record.name and record.name != "herdr_team.hub_server":
            extra_fields.setdefault("logger", record.name)

        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        payload = build_diag_record(
            source=self._source,
            level=record.levelno,
            event=str(diag_map.get("event") or "log"),
            ts=ts,
            method=str(diag_map.get("method") or ""),
            target=str(diag_map.get("target") or ""),
            status=diag_map.get("status"),
            duration_ms=diag_map.get("duration_ms"),
            timeout_ms=diag_map.get("timeout_ms"),
            command=str(diag_map.get("command") or ""),
            error=error,
            detail=detail,
            extra=extra_fields or None,
        )
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def _rotate_file_if_needed(path: Path, *, max_bytes: int, backup_count: int) -> None:
    if max_bytes <= 0 or not path.is_file():
        return
    try:
        if path.stat().st_size < max_bytes:
            return
    except OSError:
        return
    for idx in range(backup_count, 0, -1):
        src = path if idx == 1 else Path(f"{path}.{idx - 1}")
        dst = Path(f"{path}.{idx}")
        if src.exists():
            try:
                os.replace(src, dst)
            except OSError:
                pass


def append_jsonl_event(
    path: Path | str,
    record: dict[str, Any],
    *,
    max_bytes: int = DEFAULT_CLI_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_CLI_LOG_BACKUPS,
) -> bool:
    """Best-effort append of one JSONL diagnostic event with size rotation and 0600 permissions."""
    dest = Path(path).expanduser()
    line = json.dumps(record, separators=(",", ":"), ensure_ascii=True) + "\n"
    with _CLI_LOG_LOCK:
        try:
            _rotate_file_if_needed(dest, max_bytes=max_bytes, backup_count=backup_count)
            with _open_append_private(dest, encoding="utf-8") as fh:
                fh.write(line)
            return True
        except OSError:
            return False


def parse_since_arg(raw: str | None, *, now: datetime | None = None) -> datetime | None:
    """Parse a relative duration (``15m``, ``2h``, ``7d``) or ISO-8601 timestamp into UTC datetime."""
    clean = str(raw or "").strip()
    if not clean:
        return None
    ref = now or utc_now()
    rel = _RELATIVE_SINCE_RE.match(clean)
    if rel:
        qty = int(rel.group(1))
        unit = rel.group(2).lower()
        delta = {
            "s": timedelta(seconds=qty),
            "m": timedelta(minutes=qty),
            "h": timedelta(hours=qty),
            "d": timedelta(days=qty),
        }[unit]
        return ref - delta
    return parse_iso(clean)


def _read_jsonl_file_entries(path: Path, *, default_source: str, max_files: int = 2) -> list[dict[str, Any]]:
    candidates: list[Path] = []
    if max_files > 1:
        backup = Path(f"{path}.1")
        if backup.is_file():
            candidates.append(backup)
    if path.is_file():
        candidates.append(path)

    entries: list[dict[str, Any]] = []
    for candidate in candidates:
        try:
            raw_lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw_line in raw_lines:
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            parsed.setdefault("source", default_source)
            parsed["level"] = normalize_diag_level(parsed.get("level"))
            parsed.setdefault("event", "log")
            parsed.setdefault("ts", "")
            entries.append(parsed)
    return entries


def _read_tail_lines(path: Path, *, max_bytes: int = _DRAIN_TAIL_MAX_BYTES) -> list[str]:
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
            raw = fh.read()
            nl = raw.find(b"\n")
            if nl >= 0:
                raw = raw[nl + 1 :]
        else:
            raw = fh.read()
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    return text.splitlines()


def _group_drain_raw_lines(raw_lines: list[str]) -> list[str]:
    grouped: list[str] = []
    for raw_line in raw_lines:
        if not raw_line.strip():
            continue
        is_indented = raw_line[:1] in (" ", "\t")
        if is_indented and grouped:
            grouped[-1] = f"{grouped[-1]} | {raw_line.strip()}"
        else:
            grouped.append(raw_line.strip())
    return grouped


def _parse_drain_text_line(line: str, fallback_ts: str) -> dict[str, Any]:
    match = _DRAIN_ISO_PREFIX_RE.match(line)
    if match:
        ts = match.group(1)
        explicit_lvl = match.group(2)
        body = match.group(3).strip()
        is_fanout = explicit_lvl is not None
    else:
        ts = fallback_ts
        explicit_lvl = None
        body = line
        is_fanout = False

    lower = body.lower()
    is_timeout = "timed out" in lower or "timeout" in lower
    is_err = (
        (explicit_lvl is not None and normalize_diag_level(explicit_lvl) == "error")
        or is_timeout
        or "drain tick error" in lower
        or "error:" in lower
        or "traceback" in lower
        or bool(_DRAIN_NONZERO_FAIL_RE.search(lower))
    )
    level = normalize_diag_level(explicit_lvl) if explicit_lvl else ("error" if is_err else "info")
    if "recovered" in lower and level == "info":
        event = "drain_recovered"
    elif is_timeout:
        event = "drain_timeout"
    elif is_err:
        event = "drain_error"
    else:
        event = "drain_tick"
    return {
        "ts": ts,
        "source": "drain",
        "level": level,
        "event": event,
        "detail": sanitize_diag_text(body),
        "_fanout": is_fanout,
    }


def _read_drain_log_entries(path: Path) -> list[dict[str, Any]]:
    jsonl_path = path.with_name("drain.log.jsonl")
    jsonl_entries = _read_jsonl_file_entries(jsonl_path, default_source="drain") if jsonl_path.is_file() else []
    min_jsonl_dt: datetime | None = None
    for item in jsonl_entries:
        raw_ts = str(item.get("ts") or "").strip()
        if raw_ts:
            try:
                dt = parse_iso(raw_ts)
                if min_jsonl_dt is None or dt < min_jsonl_dt:
                    min_jsonl_dt = dt
            except ValueError:
                pass

    text_entries: list[dict[str, Any]] = []
    if path.is_file():
        try:
            mtime = (
                datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )
            grouped = _group_drain_raw_lines(_read_tail_lines(path))
        except OSError:
            grouped = []
            mtime = ""
        for logical in grouped[-500:]:
            rec = _parse_drain_text_line(logical, mtime)
            is_fanout = bool(rec.pop("_fanout", False))
            if is_fanout and min_jsonl_dt is not None:
                try:
                    if parse_iso(str(rec["ts"])) >= min_jsonl_dt:
                        continue
                except ValueError:
                    pass
            text_entries.append(rec)

    return [*text_entries, *jsonl_entries]


def _entry_sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
    raw_ts = str(item.get("ts") or "").strip()
    if raw_ts:
        try:
            return (1, parse_iso(raw_ts).timestamp(), raw_ts)
        except ValueError:
            pass
    return (0, 0.0, raw_ts)


def read_diag_logs(
    *,
    state_dir: Path | str | None = None,
    sources: list[str] | tuple[str, ...] | None = None,
    min_level: str = "warn",
    since: datetime | None = None,
    grep: str = "",
    event_filter: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Read, filter, and chronologically merge local diagnostic log records."""
    paths = diag_log_paths(state_dir)
    selected = list(sources) if sources else ["hub", "client", "cli", "drain"]
    min_rank = LEVEL_ORDER.get(normalize_diag_level(min_level), LEVEL_ORDER["warn"])
    grep_needle = str(grep or "").strip().lower()
    ev_needle = str(event_filter or "").strip().lower()

    collected: list[dict[str, Any]] = []
    for src in selected:
        if src not in paths:
            continue
        if src == "drain":
            collected.extend(_read_drain_log_entries(paths[src]))
        else:
            collected.extend(_read_jsonl_file_entries(paths[src], default_source=src))

    filtered: list[dict[str, Any]] = []
    for entry in collected:
        rank = LEVEL_ORDER.get(normalize_diag_level(entry.get("level")), LEVEL_ORDER["info"])
        if rank < min_rank:
            continue
        if since is not None:
            raw_ts = str(entry.get("ts") or "").strip()
            if not raw_ts:
                continue
            try:
                if parse_iso(raw_ts) < since:
                    continue
            except ValueError:
                continue
        if ev_needle and ev_needle not in str(entry.get("event") or "").lower():
            continue
        if grep_needle:
            haystack = json.dumps(entry, separators=(",", ":"), ensure_ascii=True).lower()
            if grep_needle not in haystack:
                continue
        filtered.append(entry)

    filtered.sort(key=_entry_sort_key)
    if limit > 0 and len(filtered) > limit:
        return filtered[-limit:]
    return filtered


def summarize_diag_logs(
    entries: list[dict[str, Any]],
    *,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute counts by source/level/event, timeout total, and top failing targets/commands."""
    by_source: Counter[str] = Counter()
    by_level: Counter[str] = Counter()
    by_event: Counter[str] = Counter()
    top_targets: Counter[str] = Counter()
    timeouts = 0

    for entry in entries:
        src = str(entry.get("source") or "unknown")
        lvl = normalize_diag_level(entry.get("level"))
        ev = str(entry.get("event") or "log")
        by_source[src] += 1
        by_level[lvl] += 1
        by_event[ev] += 1
        if "timeout" in ev.lower() or str(entry.get("error") or "").lower() == "timeout" or entry.get("status") == 504:
            timeouts += 1
        label = str(entry.get("command") or entry.get("target") or "").strip()
        if label:
            top_targets[label] += 1

    files_info: dict[str, dict[str, Any]] = {}
    for src, path in diag_log_paths(state_dir).items():
        exists = path.is_file()
        size = 0
        if exists:
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
        files_info[src] = {"path": str(path), "exists": exists, "bytes": size}

    return {
        "total": len(entries),
        "timeouts": timeouts,
        "by_source": dict(by_source.most_common()),
        "by_level": dict(by_level.most_common()),
        "by_event": dict(by_event.most_common(15)),
        "top_targets": [{"target": k, "count": v} for k, v in top_targets.most_common(10)],
        "files": files_info,
    }


def log_subprocess_timeout(
    log: logging.Logger,
    command: str,
    timeout_sec: float | None,
    detail: str,
) -> None:
    """Emit a structured warning record for a subprocess timeout."""
    timeout_ms = round(float(timeout_sec) * 1000) if timeout_sec is not None else None
    log.warning(
        "%s",
        detail,
        extra={
            "diag": {
                "event": "subprocess_timeout",
                "command": command,
                "timeout_ms": timeout_ms,
                "error": "timeout",
                "detail": detail,
            }
        },
    )


__all__ = [
    "DEFAULT_CLI_LOG_BACKUPS",
    "DEFAULT_CLI_LOG_MAX_BYTES",
    "DEFAULT_HUB_LOG_BACKUPS",
    "DEFAULT_HUB_LOG_MAX_BYTES",
    "LEVEL_ORDER",
    "MAX_DIAG_DETAIL_CHARS",
    "VALID_DIAG_SOURCES",
    "JsonlLogFormatter",
    "OwnerOnlyRotatingFileHandler",
    "append_jsonl_event",
    "build_diag_record",
    "default_state_dir",
    "diag_log_paths",
    "drain_log_paths",
    "log_subprocess_timeout",
    "normalize_diag_level",
    "parse_since_arg",
    "read_diag_logs",
    "sanitize_diag_text",
    "sanitize_diag_url",
    "summarize_diag_logs",
]
