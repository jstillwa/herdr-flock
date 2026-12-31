"""Token path resolution and reading helpers for herdr-team."""

from __future__ import annotations

from pathlib import Path

DEFAULT_BD_TOKEN_FILE = "~/.config/herdr-team/bd-token"
DEFAULT_HUB_TOKEN_FILE = "~/.config/herdr-team/hub-token"
_DEFAULT_TOKEN_FALLBACKS: dict[str, str] = {
    DEFAULT_BD_TOKEN_FILE: "~/.local/state/herdr-team/bd-token",
    DEFAULT_HUB_TOKEN_FILE: "~/.local/state/herdr-team/hub-token",
}


def _resolve_default_token_file(default_path: str) -> str:
    """Return the ~/.local/state fallback string when the ~/.config default is absent."""
    fallback = _DEFAULT_TOKEN_FALLBACKS.get(default_path)
    if not fallback:
        return default_path
    if Path(default_path).expanduser().is_file():
        return default_path
    if Path(fallback).expanduser().is_file():
        return fallback
    return default_path


def resolve_token_path(path: str | Path) -> Path:
    """Resolve a token file path, falling back to ~/.local/state for canonical ~/.config defaults."""
    expanded = Path(path).expanduser()
    if expanded.is_file():
        return expanded
    raw = str(path).strip()
    fallback_raw = _DEFAULT_TOKEN_FALLBACKS.get(raw)
    if fallback_raw is None:
        for default_raw, cand_raw in _DEFAULT_TOKEN_FALLBACKS.items():
            if expanded == Path(default_raw).expanduser():
                fallback_raw = cand_raw
                break
    if fallback_raw is not None:
        fallback_path = Path(fallback_raw).expanduser()
        if fallback_path.is_file():
            return fallback_path
    return expanded


def read_token(path: str | Path) -> str:
    """Read a Bearer token from disk without logging or echoing its value."""
    expanded = resolve_token_path(path)
    if not expanded.is_file():
        raise FileNotFoundError(f"Token file not found: {expanded}")
    token = expanded.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError(f"Token file is empty: {expanded}")
    return token


def _token_is_loaded(path: str | Path) -> bool:
    try:
        expanded = resolve_token_path(path)
        if not expanded.is_file():
            return False
        return bool(expanded.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return False
