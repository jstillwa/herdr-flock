"""Canonical identifier validation helpers with zero domain dependencies."""

from __future__ import annotations

import re
from typing import Any

BEAD_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def is_valid_bead_id(value: Any) -> bool:
    """Return True if value is a safe, canonical bead identifier."""
    if not isinstance(value, str) or ".." in value:
        return False
    return BEAD_ID_RE.fullmatch(value) is not None


def validate_bead_id(value: Any) -> str:
    """Validate and return a canonical bead identifier, raising ValueError if invalid.

    Accepts strings matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ without '..'.
    Rejects non-strings, empty strings, leading '-', whitespace, '..', control
    characters, and trailing newlines.
    """
    if not isinstance(value, str):
        raise ValueError("invalid bead_id: must be a string")
    if not value:
        raise ValueError("invalid bead_id: must not be empty")
    preview = value[:80] + ("..." if len(value) > 80 else "")
    if ".." in value:
        raise ValueError(f"invalid bead_id: must not contain '..': {preview!r}")
    if BEAD_ID_RE.fullmatch(value) is None:
        raise ValueError(f"invalid bead_id: must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$: {preview!r}")
    return value


def validate_optional_bead_id(value: Any) -> str | None:
    """Validate an optional bead identifier; return None only for None or ''."""
    if value is None or value == "":
        return None
    return validate_bead_id(value)


def clean_bead_id(value: Any, *, strip: bool = False) -> str:
    """Return a valid bead identifier or '' for invalid/non-string input."""
    if not isinstance(value, str):
        return ""
    candidate = value.strip() if strip else value
    return candidate if is_valid_bead_id(candidate) else ""


__all__ = [
    "BEAD_ID_RE",
    "clean_bead_id",
    "is_valid_bead_id",
    "validate_bead_id",
    "validate_optional_bead_id",
]
