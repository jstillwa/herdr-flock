"""Canonical UTC timestamp and ISO-8601 helpers."""

from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> datetime:
    """Return the current UTC-aware datetime."""
    return datetime.now(UTC)


def normalize_utc(ts: datetime | None = None) -> datetime:
    """Return a UTC-aware datetime, defaulting None to now and naive values to UTC."""
    dt = ts if ts is not None else utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def utc_iso(ts: datetime | float | None = None) -> str:
    """Format a datetime, UNIX timestamp, or current UTC time as ISO-8601."""
    if ts is None:
        dt = utc_now()
    elif isinstance(ts, datetime):
        dt = normalize_utc(ts)
    else:
        dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.isoformat()


def parse_iso(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp, normalizing naive or offset values to UTC."""
    return normalize_utc(datetime.fromisoformat(ts))


_utc_now = utc_now
_utc_iso = utc_iso
_parse_iso = parse_iso

__all__ = [
    "_parse_iso",
    "_utc_iso",
    "_utc_now",
    "normalize_utc",
    "parse_iso",
    "utc_iso",
    "utc_now",
]
