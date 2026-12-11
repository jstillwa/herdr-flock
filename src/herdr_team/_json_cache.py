"""Locked read-merge-write helpers for 0o600 JSON cache files."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from herdr_team.core.atomic_io import atomic_write_text

if sys.platform != "win32":
    import fcntl


@contextlib.contextmanager
def locked_sidecar(dest: Path) -> Iterator[Path]:
    """Acquire an exclusive sidecar file lock for ``dest``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock_path = dest.parent / f".{dest.name.lstrip('.')}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked_msvcrt = False
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        if sys.platform == "win32":  # pragma: no cover
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked_msvcrt = True
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield lock_path
    finally:
        try:
            if sys.platform == "win32":  # pragma: no cover
                if locked_msvcrt:
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_cache_payload(path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read a JSON cache file, aborting with ValueError on non-object roots."""
    if not path.is_file():
        return {"version": 1}, {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {"version": 1}, {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path}, got {type(loaded).__name__}")
    if "entries" in loaded and not isinstance(loaded["entries"], dict):
        raise ValueError(f"Expected JSON object for 'entries' in {path}, got {type(loaded['entries']).__name__}")
    raw_entries = loaded.get("entries") or {}
    entries = {str(k): dict(v) for k, v in raw_entries.items() if isinstance(v, dict)}
    return loaded, entries


def write_cache_atomic(dest: Path, payload: dict[str, Any], *, prefix: str) -> Path:
    """Atomically write ``payload`` as JSON with 0o600 permissions."""
    text = json.dumps(payload, indent=2) + "\n"
    return atomic_write_text(dest, text, prefix=prefix, suffix=".json.tmp", mode=0o600, fsync=True)


def update_json_cache(
    dest: Path,
    updates: dict[str, dict[str, Any]],
    *,
    updated_at: str,
    prefix: str,
    evict: Iterable[str] = (),
    replace_all: bool = False,
) -> Path:
    """Lock, validate, merge ``updates`` (or replace when requested), and atomically write."""
    with locked_sidecar(dest):
        payload, entries = read_cache_payload(dest)
        if replace_all:
            entries = {str(k): dict(v) for k, v in updates.items()}
        else:
            for key in evict:
                entries.pop(key, None)
            for key, val in updates.items():
                entries[str(key)] = dict(val)
        payload["version"] = 1
        payload["updated_at"] = updated_at
        payload["entries"] = entries
        return write_cache_atomic(dest, payload, prefix=prefix)
