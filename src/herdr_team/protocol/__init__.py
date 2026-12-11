"""Shipped versioned Herdr Flock worker protocol loader."""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from pathlib import Path

WORKER_PROTOCOL_FILENAME = "WORKER-PROTOCOL.md"
WORKER_PROTOCOL_VERSION = 1


def worker_protocol_path() -> Path:
    """Return the filesystem path to the shipped WORKER-PROTOCOL.md document."""
    return Path(__file__).resolve().parent / WORKER_PROTOCOL_FILENAME


@lru_cache(maxsize=1)
def load_worker_protocol() -> str:
    """Load the shipped WORKER-PROTOCOL.md text from package resources."""
    text = resources.files(__package__).joinpath(WORKER_PROTOCOL_FILENAME).read_text(encoding="utf-8")
    return text.strip()


__all__ = [
    "WORKER_PROTOCOL_FILENAME",
    "WORKER_PROTOCOL_VERSION",
    "load_worker_protocol",
    "worker_protocol_path",
]
