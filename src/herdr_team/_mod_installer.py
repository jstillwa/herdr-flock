"""Cross-platform atomic Herdr Desktop mod installer and safe tarball extractor."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from herdr_team._install_meta import resolve_herdr_home, resolve_user_home, write_install_meta
from herdr_team.core.atomic_io import atomic_write_bytes, atomic_write_text

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]

_MAX_BACKUPS = 3
_MAX_TAR_MEMBERS = 10_000
_MAX_TAR_BYTES = 250 * 1024 * 1024
_READ_CHUNK_BYTES = 65536
_PRESERVED_TOOLING_FILES: frozenset[str] = frozenset({"gpui-kit.d.ts", "jsconfig.json"})
_PRUNABLE_SUFFIXES: frozenset[str] = frozenset({".js", ".py", ".ps1"})
_LINK_HANDLER_PRIORITY: dict[str, int] = {"port-forward": 0, "remote-files": 1}
_DRIVE_PREFIX_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")
logger = logging.getLogger(__name__)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_READ_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _validate_archive_relpath(raw: str, label: str) -> PurePosixPath:
    if not raw or "\x00" in raw:
        raise ValueError(f"Unsafe tarball {label}: empty or NUL byte")
    if raw.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(raw):
        raise ValueError(f"Unsafe tarball {label}: absolute path {raw!r}")
    parts = [part for part in re.split(r"[/\\]+", raw) if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError(f"Unsafe tarball {label}: path traversal {raw!r}")
    if not parts:
        raise ValueError(f"Unsafe tarball {label}: resolves to archive root")
    return PurePosixPath(*parts)


def _validate_tar_members(
    members: Iterable[tarfile.TarInfo],
    dest_resolved: Path,
) -> list[tuple[tarfile.TarInfo, Path]]:
    validated: list[tuple[tarfile.TarInfo, Path]] = []
    total_bytes = 0
    for count, member in enumerate(members, 1):
        if count > _MAX_TAR_MEMBERS:
            raise ValueError(f"Tarball exceeds member limit (> {_MAX_TAR_MEMBERS})")
        # Reject symlinks, hardlinks, FIFOs, and device nodes outright to prevent symlink-chain zip-slip.
        if not (member.isreg() or member.isdir()):
            raise ValueError(f"Unsupported tarball entry type for {member.name!r}: {member.type!r}")
        if member.size < 0:
            raise ValueError(f"Invalid negative size for tarball entry {member.name!r}")
        total_bytes += member.size
        if total_bytes > _MAX_TAR_BYTES:
            raise ValueError(f"Tarball exceeds extracted size limit ({_MAX_TAR_BYTES} bytes)")
        rel = _validate_archive_relpath(member.name, "entry")
        rel_path = Path(*rel.parts)
        target = (dest_resolved / rel_path).resolve()
        if target != dest_resolved and dest_resolved not in target.parents:
            raise ValueError(f"Tarball entry escapes destination: {member.name!r}")
        validated.append((member, rel_path))
    return validated


def _ensure_within_dest(out_path: Path, dest_resolved: Path) -> None:
    parent_resolved = out_path.parent.resolve()
    if parent_resolved != dest_resolved and dest_resolved not in parent_resolved.parents:
        raise ValueError(f"Tarball write target escapes destination: {out_path}")
    if out_path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink in extraction target: {out_path}")


def safe_extract_tarball(
    archive_path: Path | str,
    dest_dir: Path | str,
    *,
    expected_sha256: str | None = None,
) -> Path:
    """Verify and safely extract a ``.tar.gz`` archive after pre-scanning every entry."""
    archive = Path(archive_path)
    dest = Path(dest_dir)

    if expected_sha256 is not None:
        exp = expected_sha256.strip().lower()
        actual = _file_sha256(archive)
        if not hmac.compare_digest(actual, exp):
            raise ValueError(f"Tarball SHA-256 mismatch: expected {exp}, got {actual}")

    dest_resolved = dest.resolve()
    with tarfile.open(archive, "r:*") as tf:
        validated = _validate_tar_members(tf, dest_resolved)
        dest.mkdir(parents=True, exist_ok=True)
        written_bytes = 0
        for member, rel_path in validated:
            out_path = dest / rel_path
            if member.isdir():
                out_path.mkdir(parents=True, exist_ok=True)
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            _ensure_within_dest(out_path, dest_resolved)
            extracted = tf.extractfile(member)
            if extracted is None:
                raise ValueError(f"Failed to read tarball member: {member.name!r}")
            with extracted, out_path.open("wb") as out_fh:
                while chunk := extracted.read(_READ_CHUNK_BYTES):
                    written_bytes += len(chunk)
                    if written_bytes > _MAX_TAR_BYTES:
                        raise ValueError(f"Tarball exceeds extracted size limit ({_MAX_TAR_BYTES} bytes)")
                    out_fh.write(chunk)
            if os.name == "posix":
                out_path.chmod(0o755 if (member.mode & 0o111) else 0o644)
    return dest


def _discover_and_validate_mods(src_mods: Path) -> list[Path]:
    if not src_mods.is_dir():
        raise FileNotFoundError(f"Missing mods directory: {src_mods}")
    mod_dirs = sorted(p for p in src_mods.iterdir() if p.is_dir() and not p.is_symlink())
    if not mod_dirs:
        raise ValueError(f"No mods found under {src_mods}")
    for src_mod in mod_dirs:
        manifest_path = src_mod / "mod.json"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise FileNotFoundError(f"Missing {manifest_path}")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"Invalid mod.json in {src_mod}: {exc}") from exc
        if not isinstance(manifest, dict):
            raise ValueError(f"Invalid mod.json structure in {src_mod}")
        main_ok = (src_mod / "main.js").is_file() and not (src_mod / "main.js").is_symlink()
        link_ok = (src_mod / "link.js").is_file() and not (src_mod / "link.js").is_symlink()
        if not main_ok and not link_ok:
            raise FileNotFoundError(f"Missing main.js or link.js in {src_mod}")
    return mod_dirs


def _run_herdr_checks(mod_dirs: list[Path], *, cmd_runner: CmdRunner | None) -> None:
    herdr_bin = shutil.which("herdr-app")
    if herdr_bin is None and (cmd_runner is None or cmd_runner is subprocess.run):
        return
    exe = herdr_bin or "herdr-app"
    runner = cmd_runner or subprocess.run
    for src_mod in mod_dirs:
        pre_existing = {name for name in _PRESERVED_TOOLING_FILES if (src_mod / name).exists()}
        try:
            proc = runner([exe, "check", str(src_mod)], capture_output=True, text=True, check=False, timeout=60)
        finally:
            for name in _PRESERVED_TOOLING_FILES:
                if name not in pre_existing:
                    (src_mod / name).unlink(missing_ok=True)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"herdr-app check failed for {src_mod.name}: {detail}")


def _backup_existing_mods(dest_mods: Path, mod_dirs: list[Path], backups_dir: Path) -> Path | None:
    existing = [dest_mods / src_mod.name for src_mod in mod_dirs if (dest_mods / src_mod.name).is_dir()]
    if not existing:
        return None
    backups_dir.mkdir(parents=True, exist_ok=True)
    base_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    backup_dir = backups_dir / base_stamp
    counter = 1
    while backup_dir.exists():
        backup_dir = backups_dir / f"{base_stamp}-{counter:03d}"
        counter += 1
    backup_dir.mkdir(parents=True, exist_ok=False)
    for mod_path in existing:
        shutil.copytree(mod_path, backup_dir / mod_path.name)

    all_backups = sorted((p for p in backups_dir.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    for stale in all_backups[_MAX_BACKUPS:]:
        shutil.rmtree(stale, ignore_errors=True)
    return backup_dir


def _prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for dirpath, _, _ in os.walk(root, topdown=False):
        current = Path(dirpath)
        if current == root:
            continue
        try:
            if not any(current.iterdir()):
                current.rmdir()
        except OSError:
            pass


def _install_single_mod(
    src_mod: Path,
    dest_mod: Path,
    *,
    install_meta: Mapping[str, Any] | None,
) -> None:
    dest_mod.mkdir(parents=True, exist_ok=True)

    # Copy mod.json FIRST so Herdr sees place/link rules before main.js triggers hot-reload.
    atomic_write_bytes(dest_mod / "mod.json", (src_mod / "mod.json").read_bytes())

    for src_file in sorted(src_mod.iterdir()):
        if not src_file.is_file() or src_file.is_symlink() or src_file.name == "main.js":
            continue
        if src_file.suffix in _PRUNABLE_SUFFIXES:
            atomic_write_bytes(dest_mod / src_file.name, src_file.read_bytes())

    for subdir_name in ("icons", "views"):
        src_sub = src_mod / subdir_name
        if not src_sub.is_dir() or src_sub.is_symlink():
            continue
        for src_file in sorted(p for p in src_sub.rglob("*") if p.is_file() and not p.is_symlink()):
            rel = src_file.relative_to(src_mod)
            atomic_write_bytes(dest_mod / rel, src_file.read_bytes())

    for dest_file in list(dest_mod.rglob("*")):
        if not dest_file.is_file() or dest_file.name in _PRESERVED_TOOLING_FILES:
            continue
        rel = dest_file.relative_to(dest_mod)
        if dest_file.suffix in _PRUNABLE_SUFFIXES and not (src_mod / rel).is_file():
            dest_file.unlink(missing_ok=True)

    dest_icons = dest_mod / "icons"
    if dest_icons.is_dir():
        for dest_file in list(dest_icons.rglob("*")):
            if dest_file.is_file():
                rel = dest_file.relative_to(dest_mod)
                if not (src_mod / rel).is_file():
                    dest_file.unlink(missing_ok=True)

    _prune_empty_dirs(dest_mod / "views")
    _prune_empty_dirs(dest_icons)

    if install_meta is not None:
        write_install_meta(
            dest_mod,
            version=str(install_meta.get("version") or ""),
            git_sha=str(install_meta.get("git_sha") or ""),
            channel=str(install_meta.get("channel") or "releases"),
            tag=str(install_meta.get("tag") or ""),
            source=str(install_meta.get("source") or "tarball"),
        )

    # Copy main.js LAST so Herdr Desktop hot-reloads a complete mod tree.
    main_js = src_mod / "main.js"
    if main_js.is_file() and not main_js.is_symlink():
        atomic_write_bytes(dest_mod / "main.js", main_js.read_bytes())


def _sync_layouts(src_mods: Path, src_layouts: Path, dest_layouts: Path) -> tuple[list[str], list[str]]:
    dest_layouts.mkdir(parents=True, exist_ok=True)
    installed_layouts: list[str] = []
    for name in ("team.json", "team.svg"):
        src_file = src_layouts / name
        if src_file.is_file() and not src_file.is_symlink():
            atomic_write_bytes(dest_layouts / name, src_file.read_bytes())
            installed_layouts.append(name)

    handlers: list[str] = []
    for mod_dir in sorted(p for p in src_mods.iterdir() if p.is_dir() and not p.is_symlink()):
        manifest_path = mod_dir / "mod.json"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            continue
        try:
            meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        lh = meta.get("link_handlers") if isinstance(meta, dict) else None
        if isinstance(lh, list) and len(lh) > 0:
            handlers.append(mod_dir.name)
    handlers.sort(key=lambda name: (_LINK_HANDLER_PRIORITY.get(name, 2), name))

    updated_layouts: list[str] = []
    if not handlers:
        return installed_layouts, updated_layouts

    for layout_path in sorted(dest_layouts.glob("*.json")):
        if not layout_path.is_file():
            continue
        try:
            data = json.loads(layout_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        existing = data.get("link_handlers")
        if not isinstance(existing, list):
            continue
        updated = list(existing)
        for mod_name in handlers:
            if mod_name not in updated:
                if mod_name == "port-forward" and "remote-files" in updated:
                    updated.insert(updated.index("remote-files"), mod_name)
                else:
                    updated.append(mod_name)
        if updated == existing:
            continue
        data["link_handlers"] = updated
        atomic_write_text(layout_path, json.dumps(data, indent=2) + "\n")
        updated_layouts.append(layout_path.name)

    return installed_layouts, updated_layouts


def _snapshot_layouts(dest_layouts: Path) -> dict[Path, bytes | None]:
    snapshots: dict[Path, bytes | None] = {}
    for name in ("team.json", "team.svg"):
        target = dest_layouts / name
        snapshots[target] = target.read_bytes() if target.is_file() else None
    if dest_layouts.is_dir():
        for layout_path in sorted(dest_layouts.glob("*.json")):
            if layout_path.is_file() and layout_path not in snapshots:
                snapshots[layout_path] = layout_path.read_bytes()
    return snapshots


def _rollback_mod_install(
    *,
    dest_mods: Path,
    attempted_mods: list[str],
    mod_existed: Mapping[str, bool],
    backup_dir: Path | None,
    layout_snapshots: Mapping[Path, bytes | None],
    layouts_touched: bool,
) -> None:
    for mod_name in attempted_mods:
        dest_mod = dest_mods / mod_name
        try:
            if mod_existed.get(mod_name):
                src_bak = backup_dir / mod_name if backup_dir is not None else None
                if src_bak is not None and src_bak.is_dir():
                    restore_tmp = dest_mods / f".{mod_name}.restore-{os.getpid()}"
                    old_tmp = dest_mods / f".{mod_name}.failed-{os.getpid()}"
                    shutil.rmtree(restore_tmp, ignore_errors=True)
                    shutil.rmtree(old_tmp, ignore_errors=True)
                    shutil.copytree(src_bak, restore_tmp)
                    if dest_mod.exists():
                        os.rename(dest_mod, old_tmp)
                    os.rename(restore_tmp, dest_mod)
                    shutil.rmtree(old_tmp, ignore_errors=True)
            elif dest_mod.exists():
                shutil.rmtree(dest_mod, ignore_errors=True)
        except OSError as exc:
            logger.warning("Failed to roll back mod %s: %s", mod_name, exc)
    if not layouts_touched:
        return
    for layout_path, orig_bytes in layout_snapshots.items():
        try:
            if orig_bytes is None:
                layout_path.unlink(missing_ok=True)
            else:
                atomic_write_bytes(layout_path, orig_bytes)
        except OSError as exc:
            logger.warning("Failed to roll back layout %s: %s", layout_path, exc)


def install_mods_from_source(
    source_root: Path | str,
    *,
    herdr_home: Path | str | None = None,
    backup_root: Path | str | None = None,
    install_meta: Mapping[str, Any] | None = None,
    run_check: bool = True,
    cmd_runner: CmdRunner | None = None,
) -> dict[str, Any]:
    """Validate, back up, and atomically install bundled Herdr Desktop mods and layouts."""
    src_root = Path(source_root).expanduser().resolve()
    src_mods = src_root / "herdr" / "mods"
    src_layouts = src_root / "herdr" / "layouts"
    home = resolve_herdr_home(herdr_home)
    dest_mods = home / "mods"
    dest_layouts = home / "layouts"
    backups_dir = (
        Path(backup_root).expanduser()
        if backup_root is not None
        else resolve_user_home() / ".local" / "state" / "herdr-team" / "mod-backups"
    )

    mod_dirs = _discover_and_validate_mods(src_mods)
    if run_check:
        _run_herdr_checks(mod_dirs, cmd_runner=cmd_runner)

    mod_existed = {src_mod.name: (dest_mods / src_mod.name).is_dir() for src_mod in mod_dirs}
    layout_snapshots = _snapshot_layouts(dest_layouts)
    backup_dir = _backup_existing_mods(dest_mods, mod_dirs, backups_dir)
    dest_mods.mkdir(parents=True, exist_ok=True)

    installed_mods: list[str] = []
    attempted_mods: list[str] = []
    layouts_touched = False
    try:
        for src_mod in mod_dirs:
            attempted_mods.append(src_mod.name)
            _install_single_mod(src_mod, dest_mods / src_mod.name, install_meta=install_meta)
            installed_mods.append(src_mod.name)
        layouts_touched = True
        installed_layouts, updated_layouts = _sync_layouts(src_mods, src_layouts, dest_layouts)
    except BaseException:
        _rollback_mod_install(
            dest_mods=dest_mods,
            attempted_mods=attempted_mods,
            mod_existed=mod_existed,
            backup_dir=backup_dir,
            layout_snapshots=layout_snapshots,
            layouts_touched=layouts_touched,
        )
        raise
    return {
        "ok": True,
        "herdr_home": str(home),
        "installed_mods": installed_mods,
        "installed_layouts": installed_layouts,
        "updated_layouts": updated_layouts,
        "backup_dir": str(backup_dir) if backup_dir is not None else "",
    }


__all__ = ["install_mods_from_source", "safe_extract_tarball"]
