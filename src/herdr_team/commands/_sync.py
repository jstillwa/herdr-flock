"""Staged directory reconciliation and sync-ownership manifest helpers."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Sequence
from pathlib import Path

from herdr_team.agents import FileParseError
from herdr_team.core.atomic_io import atomic_write_text, write_temp_file

SYNC_MANIFEST_NAME = ".herdr-sync.json"


def _is_safe_child_name(name: str, target: Path, extensions: tuple[str, ...]) -> bool:
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or ".." in name
        or not name.endswith(extensions)
    ):
        return False
    resolved_target = target.resolve(strict=False)
    candidate = (resolved_target / name).resolve(strict=False)
    return candidate.parent == resolved_target


def _read_manifest(target: Path) -> set[str]:
    manifest_path = target / SYNC_MANIFEST_NAME
    if not manifest_path.exists():
        return set()
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FileParseError(f"{manifest_path}: failed to read sync manifest: {exc}", path=manifest_path) from exc
    if not isinstance(data, dict):
        raise FileParseError(f"{manifest_path}: sync manifest must be a JSON object", path=manifest_path)
    managed = data.get("managed", [])
    if not isinstance(managed, list) or not all(isinstance(entry, str) for entry in managed):
        raise FileParseError(f"{manifest_path}: sync manifest 'managed' must be a list of strings", path=manifest_path)
    return set(managed)


def _write_temp_file(target: Path, *, prefix: str, content: str) -> Path:
    return write_temp_file(target, content, prefix=prefix, suffix=".tmp", fsync=False, make_parents=False)


def update_sync_manifest(
    target_dir: str | Path,
    *,
    extensions: tuple[str, ...],
    add: Iterable[str] = (),
    remove: Iterable[str] = (),
) -> None:
    """Record or untrack managed filenames in <target_dir>/.herdr-sync.json."""
    target = Path(target_dir).expanduser()
    manifest_path = target / SYNC_MANIFEST_NAME
    add_set = {name for name in add if _is_safe_child_name(name, target, extensions)}
    remove_set = {name for name in remove if _is_safe_child_name(name, target, extensions)}
    if not manifest_path.exists() and not add_set:
        return
    target.mkdir(parents=True, exist_ok=True)
    existing = _read_manifest(target)
    updated = sorted((existing - remove_set) | add_set)
    atomic_write_text(manifest_path, json.dumps({"version": 1, "managed": updated}, indent=2) + "\n")


def stage_write_files(
    target_dir: str | Path,
    files: Sequence[tuple[str, str]],
) -> list[str]:
    """Stage and atomically replace a batch of (filename, content) files in target_dir."""
    target = Path(target_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, Path]] = []
    try:
        for filename, content in files:
            dest_path = target / filename
            tmp_path = _write_temp_file(target, prefix=f".stage-{dest_path.stem}-", content=content)
            staged.append((dest_path, tmp_path))
    except Exception:
        for _, tmp_path in staged:
            tmp_path.unlink(missing_ok=True)
        raise

    backups: list[tuple[Path, bytes | None]] = []
    written: list[str] = []
    try:
        for dest_path, tmp_path in staged:
            prev_bytes = dest_path.read_bytes() if dest_path.is_file() else None
            os.replace(tmp_path, dest_path)
            backups.append((dest_path, prev_bytes))
            written.append(str(dest_path))
    except Exception:
        for dest_path, prev_bytes in reversed(backups):
            try:
                if prev_bytes is None:
                    dest_path.unlink(missing_ok=True)
                else:
                    dest_path.write_bytes(prev_bytes)
            except OSError:
                pass
        for _, tmp_path in staged:
            tmp_path.unlink(missing_ok=True)
        raise
    return written


def staged_sync_directory(
    target_dir: str | Path,
    desired_files: Sequence[tuple[str, str, str]],
    *,
    extensions: tuple[str, ...],
    legacy_cleanup_filenames: Iterable[str] = (),
) -> list[str]:
    """Stage writes, replace files atomically, prune only stale managed files, and commit manifest."""
    target = Path(target_dir).expanduser()
    existing_managed = _read_manifest(target) if target.is_dir() else set()
    scoped_managed = {name for name in existing_managed if _is_safe_child_name(name, target, extensions)}

    desired_filenames = {filename for _, filename, _ in desired_files}
    stale_filenames = sorted(name for name in scoped_managed if name not in desired_filenames)
    next_managed = sorted((existing_managed - scoped_managed) | desired_filenames)
    manifest_content = json.dumps({"version": 1, "managed": next_managed}, indent=2) + "\n"

    target.mkdir(parents=True, exist_ok=True)
    staged_pairs: list[tuple[Path, Path]] = []
    manifest_tmp: Path | None = None
    try:
        for slug, filename, content in desired_files:
            dest_path = target / filename
            tmp_path = _write_temp_file(target, prefix=f".sync-{slug}-", content=content)
            staged_pairs.append((dest_path, tmp_path))
        manifest_tmp = _write_temp_file(target, prefix=".sync-manifest-", content=manifest_content)
    except Exception:
        for _, tmp_path in staged_pairs:
            tmp_path.unlink(missing_ok=True)
        if manifest_tmp is not None:
            manifest_tmp.unlink(missing_ok=True)
        raise

    backups: list[tuple[Path, bytes | None]] = []
    try:
        for dest_path, tmp_path in staged_pairs:
            prev_bytes = dest_path.read_bytes() if dest_path.is_file() else None
            os.replace(tmp_path, dest_path)
            backups.append((dest_path, prev_bytes))
    except Exception:
        for dest_path, prev_bytes in reversed(backups):
            try:
                if prev_bytes is None:
                    dest_path.unlink(missing_ok=True)
                else:
                    dest_path.write_bytes(prev_bytes)
            except OSError:
                pass
        for _, tmp_path in staged_pairs:
            tmp_path.unlink(missing_ok=True)
        manifest_tmp.unlink(missing_ok=True)
        raise

    removed: list[str] = []
    resolved_target = target.resolve(strict=False)
    for stale_name in stale_filenames:
        stale_path = target / stale_name
        if stale_path.resolve(strict=False).parent == resolved_target and (
            stale_path.is_file() or stale_path.is_symlink()
        ):
            stale_path.unlink()
            removed.append(stale_path.stem)

    for legacy_name in sorted(set(legacy_cleanup_filenames)):
        if legacy_name in desired_filenames or not _is_safe_child_name(legacy_name, target, extensions):
            continue
        legacy_path = target / legacy_name
        if legacy_path.is_file() or legacy_path.is_symlink():
            legacy_path.unlink()

    try:
        os.replace(manifest_tmp, target / SYNC_MANIFEST_NAME)
    except Exception:
        manifest_tmp.unlink(missing_ok=True)
        raise

    return removed
