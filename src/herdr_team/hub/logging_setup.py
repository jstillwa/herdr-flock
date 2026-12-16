"""Hub process logging setup (stderr for journald + rotating 0600 JSONL file)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from herdr_team.core.diag_log import (
    DEFAULT_HUB_LOG_BACKUPS,
    DEFAULT_HUB_LOG_MAX_BYTES,
    JsonlLogFormatter,
    OwnerOnlyRotatingFileHandler,
    sanitize_diag_text,
)

_HANDLER_TAG = "_herdr_hub_diag_handler"
_DISABLED_VALUES: frozenset[str] = frozenset({"", "none", "off", "false", "0"})

_LEVEL_NAMES: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def resolve_log_level(raw: str | None = None) -> int:
    """Parse a human log level name into a Python logging level integer."""
    clean = str(raw or "INFO").strip().upper()
    return _LEVEL_NAMES.get(clean, logging.INFO)


def is_log_file_enabled(log_file: str | Path | None) -> bool:
    """Return True when ``log_file`` points to an active file target."""
    if log_file is None:
        return False
    return str(log_file).strip().lower() not in _DISABLED_VALUES


def detach_hub_logging(handlers: list[logging.Handler]) -> None:
    """Remove and close a specific set of handlers from the ``herdr_team`` package logger."""
    pkg_logger = logging.getLogger("herdr_team")
    for handler in list(handlers):
        try:
            pkg_logger.removeHandler(handler)
        finally:
            try:
                handler.close()
            except Exception:
                pass


def attach_hub_log_file(
    log_file: str | Path,
    *,
    log_level: str = "INFO",
    max_bytes: int = DEFAULT_HUB_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_HUB_LOG_BACKUPS,
) -> list[logging.Handler]:
    """Attach one rotating 0600 JSONL file handler without removing existing handlers."""
    if not is_log_file_enabled(log_file):
        return []
    level = resolve_log_level(log_level)
    pkg_logger = logging.getLogger("herdr_team")
    if pkg_logger.level == logging.NOTSET or pkg_logger.level > level:
        pkg_logger.setLevel(level)
    pkg_logger.propagate = True

    dest = Path(log_file).expanduser()
    file_handler = OwnerOnlyRotatingFileHandler(
        str(dest),
        maxBytes=max(1024, int(max_bytes)),
        backupCount=max(0, int(backup_count)),
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(JsonlLogFormatter(source="hub"))
    setattr(file_handler, _HANDLER_TAG, True)
    pkg_logger.addHandler(file_handler)
    return [file_handler]


def configure_hub_logging(
    *,
    log_file: str | Path | None = None,
    log_level: str = "INFO",
    stderr: bool = True,
    max_bytes: int = DEFAULT_HUB_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_HUB_LOG_BACKUPS,
) -> list[logging.Handler]:
    """Configure process-wide hub logging to stderr and an optional rotating 0600 JSONL file."""
    level = resolve_log_level(log_level)
    pkg_logger = logging.getLogger("herdr_team")
    existing = [h for h in pkg_logger.handlers if getattr(h, _HANDLER_TAG, False)]
    detach_hub_logging(existing)

    pkg_logger.setLevel(level)
    pkg_logger.propagate = True
    attached: list[logging.Handler] = []

    if stderr:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(level)
        stream_handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
        )
        setattr(stream_handler, _HANDLER_TAG, True)
        pkg_logger.addHandler(stream_handler)
        attached.append(stream_handler)

    if is_log_file_enabled(log_file):
        assert log_file is not None
        attached.extend(
            attach_hub_log_file(
                log_file,
                log_level=log_level,
                max_bytes=max_bytes,
                backup_count=backup_count,
            )
        )

    return attached


def format_http_diag_message(
    *,
    event: str,
    method: str,
    path: str,
    status: int,
    duration_ms: float,
    diag_error: dict[str, Any] | None = None,
) -> str:
    """Format a concise single-line human message for HTTP error/timeout/slow logs."""
    info = diag_error if isinstance(diag_error, dict) else {}
    parts = [f"HTTP {status} {method} {path} ({duration_ms:.1f}ms)"]
    if event == "http_slow":
        parts[0] = f"HTTP slow {status} {method} {path} ({duration_ms:.1f}ms)"
    meta: list[str] = []
    if info.get("error"):
        meta.append(str(info["error"]))
    if info.get("command"):
        meta.append(f"cmd={info['command']}")
    if meta:
        parts.append(f"[{' '.join(meta)}]")
    if info.get("detail"):
        parts.append(f"- {sanitize_diag_text(info['detail'], max_len=300)}")
    return " ".join(parts)


__all__ = [
    "attach_hub_log_file",
    "configure_hub_logging",
    "detach_hub_logging",
    "format_http_diag_message",
    "is_log_file_enabled",
    "resolve_log_level",
]
