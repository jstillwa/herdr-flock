"""Shipped versioned Herdr Flock worker and lead protocol loaders."""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from pathlib import Path

WORKER_PROTOCOL_FILENAME = "WORKER-PROTOCOL.md"
WORKER_PROTOCOL_VERSION = 2
LEAD_PROTOCOL_FILENAME = "LEAD-PROTOCOL.md"
LEAD_PROTOCOL_VERSION = 1


def worker_protocol_path() -> Path:
    """Return the filesystem path to the shipped WORKER-PROTOCOL.md document."""
    return Path(__file__).resolve().parent / WORKER_PROTOCOL_FILENAME


def lead_protocol_path() -> Path:
    """Return the filesystem path to the shipped LEAD-PROTOCOL.md document."""
    return Path(__file__).resolve().parent / LEAD_PROTOCOL_FILENAME


@lru_cache(maxsize=1)
def load_worker_protocol() -> str:
    """Load the shipped WORKER-PROTOCOL.md text from package resources."""
    text = resources.files(__package__).joinpath(WORKER_PROTOCOL_FILENAME).read_text(encoding="utf-8")
    return text.strip()


@lru_cache(maxsize=1)
def load_lead_protocol() -> str:
    """Load the shipped LEAD-PROTOCOL.md text from package resources."""
    text = resources.files(__package__).joinpath(LEAD_PROTOCOL_FILENAME).read_text(encoding="utf-8")
    return text.strip()


def load_protocol(*, is_lead: bool = False) -> str:
    """Load the role-appropriate shipped protocol (lead vs worker)."""
    return load_lead_protocol() if is_lead else load_worker_protocol()


__all__ = [
    "LEAD_PROTOCOL_FILENAME",
    "LEAD_PROTOCOL_VERSION",
    "WORKER_PROTOCOL_FILENAME",
    "WORKER_PROTOCOL_VERSION",
    "lead_protocol_path",
    "load_lead_protocol",
    "load_protocol",
    "load_worker_protocol",
    "worker_protocol_path",
]
