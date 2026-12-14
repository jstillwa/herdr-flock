"""Atomic temporary-file and text/binary file replacement helpers."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def write_temp_bytes(
    target_dir: Path | str,
    data: bytes,
    *,
    prefix: str = ".",
    suffix: str = ".tmp",
    mode: int | None = None,
    fsync: bool = True,
    make_parents: bool = True,
) -> Path:
    """Write ``data`` to a new temporary file inside ``target_dir`` and return its path."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    target = Path(target_dir)
    if make_parents:
        target.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(target))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            if mode is not None and hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), mode)
            fh.write(data)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
    except Exception:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def write_temp_file(
    target_dir: Path | str,
    content: str,
    *,
    prefix: str = ".",
    suffix: str = ".tmp",
    mode: int | None = None,
    fsync: bool = True,
    make_parents: bool = True,
) -> Path:
    """Write UTF-8 ``content`` to a new temporary file inside ``target_dir`` and return its path."""
    # Kept self-contained because _worktree_trust and _repo_knowledge_git embed via inspect.getsource.
    if not isinstance(content, str):
        raise TypeError("content must be str")
    target = Path(target_dir)
    if make_parents:
        target.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(target))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            if mode is not None and hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), mode)
            fh.write(content)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
    except Exception:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def atomic_write_bytes(
    dest: Path | str,
    data: bytes,
    *,
    prefix: str | None = None,
    suffix: str = ".tmp",
    mode: int | None = None,
    fsync: bool = True,
    make_parents: bool = True,
) -> Path:
    """Atomically write ``data`` to ``dest`` via a same-directory temp file and ``os.replace``."""
    dest_path = Path(dest)
    eff_prefix = prefix if prefix is not None else f".{dest_path.stem or dest_path.name.lstrip('.')}-"
    tmp_path = write_temp_bytes(
        dest_path.parent,
        data,
        prefix=eff_prefix,
        suffix=suffix,
        mode=mode,
        fsync=fsync,
        make_parents=make_parents,
    )
    try:
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest_path


def atomic_write_text(
    dest: Path | str,
    content: str,
    *,
    prefix: str | None = None,
    suffix: str = ".tmp",
    mode: int | None = None,
    fsync: bool = True,
    make_parents: bool = True,
) -> Path:
    """Atomically write UTF-8 ``content`` to ``dest`` via a same-directory temp file and ``os.replace``."""
    # Kept self-contained with write_temp_file for inspect.getsource remote snippet embedding.
    dest_path = Path(dest)
    eff_prefix = prefix if prefix is not None else f".{dest_path.stem or dest_path.name.lstrip('.')}-"
    tmp_path = write_temp_file(
        dest_path.parent,
        content,
        prefix=eff_prefix,
        suffix=suffix,
        mode=mode,
        fsync=fsync,
        make_parents=make_parents,
    )
    try:
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest_path


__all__ = ["atomic_write_bytes", "atomic_write_text", "write_temp_bytes", "write_temp_file"]
