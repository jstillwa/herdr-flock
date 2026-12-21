"""Session-scoped git template repository helpers to avoid repeated `git init`/`commit` per test."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

_GIT_ENV_STRIP_KEYS: frozenset[str] = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
    }
)


def sanitized_git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of `base` (default `os.environ`) without inherited repo-targeting `GIT_*` vars."""
    src = os.environ if base is None else base
    return {k: v for k, v in src.items() if k not in _GIT_ENV_STRIP_KEYS}


_DEFAULT_FILES: tuple[tuple[str, str], ...] = (("README.md", "initial\n"),)

_TEMPLATE_ROOT: Path | None = None
_FALLBACK_TEMP_DIR: tempfile.TemporaryDirectory[str] | None = None
_TEMPLATE_CACHE: dict[tuple[tuple[str, str], ...], tuple[Path, str]] = {}


def set_git_template_root(root: Path) -> None:
    """Configure the session-scoped directory holding template git repositories."""
    global _TEMPLATE_ROOT
    _TEMPLATE_ROOT = root
    _TEMPLATE_CACHE.clear()


def _ensure_template_root() -> Path:
    global _TEMPLATE_ROOT, _FALLBACK_TEMP_DIR
    if _TEMPLATE_ROOT is None:
        _FALLBACK_TEMP_DIR = tempfile.TemporaryDirectory(prefix="herdr-git-tpl-")
        atexit.register(_FALLBACK_TEMP_DIR.cleanup)
        _TEMPLATE_ROOT = Path(_FALLBACK_TEMP_DIR.name)
    _TEMPLATE_ROOT.mkdir(parents=True, exist_ok=True)
    return _TEMPLATE_ROOT


def get_or_create_git_template(files: dict[str, str] | None = None) -> tuple[Path, str]:
    """Return `(template_dir, head_sha)`, creating and caching the template repo once per session."""
    key = tuple(sorted(files.items())) if files is not None else _DEFAULT_FILES
    cached = _TEMPLATE_CACHE.get(key)
    if cached is not None and cached[0].is_dir():
        return cached

    root = _ensure_template_root()
    tpl_dir = root / f"tpl_{len(_TEMPLATE_CACHE)}"
    if tpl_dir.exists():
        shutil.rmtree(tpl_dir)
    tpl_dir.mkdir(parents=True, exist_ok=True)

    git_env = sanitized_git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=tpl_dir, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tpl_dir, env=git_env, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=tpl_dir, env=git_env, check=True)
    for rel_path, content in key:
        target = tpl_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tpl_dir, env=git_env, check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=tpl_dir,
        env=git_env,
        check=True,
        capture_output=True,
    )
    rev = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=tpl_dir,
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    )
    head_sha = rev.stdout.strip()
    _TEMPLATE_CACHE[key] = (tpl_dir, head_sha)
    return tpl_dir, head_sha


def copy_git_template(repo_dir: Path, files: dict[str, str] | None = None) -> str:
    """Copy a session-scoped template git repository into `repo_dir` and return its HEAD SHA."""
    tpl_dir, head_sha = get_or_create_git_template(files)
    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(tpl_dir, repo_dir, dirs_exist_ok=True)
    return head_sha
