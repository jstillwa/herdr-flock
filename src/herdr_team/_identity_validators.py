"""Canonical identity exceptions, constants, formatters, and validators."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

IDENTITY_VERSION = 1
IDENTITY_CAPABILITY = "absolute_machine_identity_v1"
CORE_PREFIX = "core:"
HUMAN_SENTINEL = "human"
SERVICE_SENDERS = frozenset({"automation", "webhook", "watchdog"})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_ID_LEN = 128
_MAX_TERM_LEN = 64


class IdentityError(ValueError):
    """Base error for canonical machine/terminal identity failures."""

    code: str = "invalid_identity"
    status_code: int = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.payload = payload or {"error": self.code, "detail": self.code, "message": message}


class InvalidIdentityError(IdentityError):
    """Raised when a wire/storage identity field violates the canonical contract."""

    code = "invalid_identity"
    status_code = 400


class IdentityUnresolvedError(IdentityError):
    """Raised when an operation targets a quarantined legacy row awaiting repair."""

    code = "identity_unresolved"
    status_code = 409


class IdentityUnavailableError(IdentityError):
    """Raised when local hc identity discovery fails or returns malformed/ambiguous data."""

    code = "identity_unavailable"
    status_code = 503


class UnreachableMachineError(IdentityError):
    """Raised when a valid canonical machine has no connected route from this observer."""

    code = "unreachable_machine"
    status_code = 400


class IdentityRebindError(IdentityError):
    """Raised when an alias-to-core binding or local core ID changed before an effect."""

    code = "identity_rebound"
    status_code = 409


class TargetUnresolvedError(IdentityError):
    """Raised when a target terminal or scoped friendly name cannot be resolved."""

    code = "unresolved_target"
    status_code = 404


class TargetAmbiguousError(IdentityError):
    """Raised when a scoped friendly name matches multiple live terminals."""

    code = "ambiguous_target"
    status_code = 409


def is_safe_core_id(raw_id: Any) -> bool:
    """Return True if raw_id is a valid non-prefixed opaque CoreInfo.id."""
    if not isinstance(raw_id, str):
        return False
    if not raw_id or len(raw_id) > _MAX_ID_LEN:
        return False
    if raw_id.startswith(CORE_PREFIX) or raw_id == "local":
        return False
    return _SAFE_ID_RE.fullmatch(raw_id) is not None


def is_safe_terminal_id(term_id: Any) -> bool:
    """Return True if term_id is a valid bare terminal identifier."""
    if not isinstance(term_id, str):
        return False
    if not term_id or len(term_id) > _MAX_TERM_LEN:
        return False
    return _SAFE_ID_RE.fullmatch(term_id) is not None


def is_canonical_machine(value: Any) -> bool:
    """Return True if value matches `core:<id>` with safe opaque id."""
    if not isinstance(value, str) or not value.startswith(CORE_PREFIX):
        return False
    return is_safe_core_id(value[len(CORE_PREFIX) :])


def is_canonical_terminal(value: Any) -> bool:
    """Return True if value matches `core:<id>/<terminal-id>`."""
    if not isinstance(value, str) or "/" not in value:
        return False
    mach_part, term_part = value.split("/", 1)
    return is_canonical_machine(mach_part) and is_safe_terminal_id(term_part)


def parse_canonical_machine(value: Any) -> str:
    """Validate `core:<id>` and return the raw core ID."""
    if not is_canonical_machine(value):
        raise InvalidIdentityError(f"Invalid canonical machine '{value}'; expected 'core:<id>'")
    return str(value)[len(CORE_PREFIX) :]


def parse_canonical_terminal(value: Any) -> tuple[str, str]:
    """Validate `core:<id>/<terminal-id>` and return `(canonical_machine, terminal_id)`."""
    if not is_canonical_terminal(value):
        raise InvalidIdentityError(f"Invalid canonical terminal '{value}'; expected 'core:<id>/<terminal-id>'")
    mach_part, term_part = str(value).split("/", 1)
    return mach_part, term_part


def format_canonical_machine(core_id: str) -> str:
    """Format a raw opaque CoreInfo.id as `core:<id>`."""
    if not is_safe_core_id(core_id):
        raise InvalidIdentityError(f"Invalid raw core id '{core_id}'")
    return f"{CORE_PREFIX}{core_id}"


def format_canonical_terminal(machine_or_id: str, terminal_id: str) -> str:
    """Format `(core:<id> | <id>, <terminal-id>)` as `core:<id>/<terminal-id>`."""
    mach = machine_or_id if is_canonical_machine(machine_or_id) else format_canonical_machine(machine_or_id)
    if not is_safe_terminal_id(terminal_id):
        raise InvalidIdentityError(f"Invalid terminal id '{terminal_id}'")
    return f"{mach}/{terminal_id}"


def validate_run_identity(
    machine: Any,
    terminal: Any = "",
    lead_addr: Any = "",
) -> tuple[str, str, str]:
    """Validate canonical machine, optional matching terminal, and optional/human lead_addr."""
    if not isinstance(machine, str) or not is_canonical_machine(machine):
        raise InvalidIdentityError(f"runs.machine must be canonical 'core:<id>', got {machine!r}")
    if not isinstance(terminal, str):
        raise InvalidIdentityError("runs.terminal must be a string")
    if terminal:
        term_mach, _ = parse_canonical_terminal(terminal)
        if term_mach != machine:
            raise InvalidIdentityError(f"runs.terminal '{terminal}' does not match runs.machine '{machine}'")
    if not isinstance(lead_addr, str):
        raise InvalidIdentityError("runs.lead_addr must be a string")
    if lead_addr and lead_addr != HUMAN_SENTINEL and not is_canonical_terminal(lead_addr):
        raise InvalidIdentityError(
            f"runs.lead_addr must be empty, 'human', or 'core:<id>/<terminal-id>', got {lead_addr!r}"
        )
    return machine, terminal, lead_addr


def validate_message_identity(
    from_addr: Any,
    to_addr: Any,
    *,
    delivered_to: Any = None,
) -> tuple[str, str, str | None]:
    """Validate canonical message endpoints and documented sentinels."""
    if not isinstance(from_addr, str) or not from_addr:
        raise InvalidIdentityError("messages.from_addr is required")
    if from_addr != HUMAN_SENTINEL and from_addr not in SERVICE_SENDERS and not is_canonical_terminal(from_addr):
        raise InvalidIdentityError(
            f"messages.from_addr must be canonical 'core:<id>/<terminal-id>' or sentinel, got {from_addr!r}"
        )

    if not isinstance(to_addr, str) or not to_addr:
        raise InvalidIdentityError("messages.to_addr is required")
    if to_addr != HUMAN_SENTINEL and not is_canonical_terminal(to_addr):
        raise InvalidIdentityError(
            f"messages.to_addr must be canonical 'core:<id>/<terminal-id>' or 'human', got {to_addr!r}"
        )

    if delivered_to is not None and (not isinstance(delivered_to, str) or not is_canonical_terminal(delivered_to)):
        raise InvalidIdentityError(f"delivered_to must be canonical 'core:<id>/<terminal-id>', got {delivered_to!r}")
    return from_addr, to_addr, delivered_to


def validate_question_identity(
    terminal: Any = "",
    lead_addr: Any = "",
) -> tuple[str, str]:
    """Validate optional canonical terminal and optional/human lead_addr on questions."""
    if not isinstance(terminal, str):
        raise InvalidIdentityError("questions.terminal must be a string")
    if terminal and not is_canonical_terminal(terminal):
        raise InvalidIdentityError(f"questions.terminal must be empty or 'core:<id>/<terminal-id>', got {terminal!r}")
    if not isinstance(lead_addr, str):
        raise InvalidIdentityError("questions.lead_addr must be a string")
    if lead_addr and lead_addr != HUMAN_SENTINEL and not is_canonical_terminal(lead_addr):
        raise InvalidIdentityError(
            f"questions.lead_addr must be empty, 'human', or 'core:<id>/<terminal-id>', got {lead_addr!r}"
        )
    return terminal, lead_addr


def validate_durable_machine(
    machine: Any,
    *,
    field_name: str = "machine",
) -> str:
    """Validate durable automation/webhook machine selector (empty or canonical 'core:<id>')."""
    if not isinstance(machine, str):
        raise InvalidIdentityError(f"{field_name} must be a string")
    clean = machine.strip()
    if not clean:
        return ""
    if not is_canonical_machine(clean):
        raise InvalidIdentityError(f"{field_name} must be empty or canonical 'core:<id>', got {machine!r}")
    return clean


def _parse_utc_iso(ts: Any, *, field_name: str = "captured_at") -> str:
    if not isinstance(ts, str) or not ts.strip():
        raise InvalidIdentityError(f"Snapshot '{field_name}' must be a non-empty UTC ISO timestamp")
    raw = ts.strip()
    iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise InvalidIdentityError(f"Invalid UTC timestamp '{ts}' for '{field_name}'") from exc
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0):
        raise InvalidIdentityError(f"Timestamp '{ts}' for '{field_name}' must be UTC")
    return raw


def validate_snapshot_envelope(snapshot: Any) -> dict[str, Any]:
    """Validate external reconcile/delivery snapshot identity provenance before any side effects."""
    if not isinstance(snapshot, dict):
        raise InvalidIdentityError("Snapshot body must be a JSON object")

    ver = snapshot.get("identity_version")
    if isinstance(ver, bool) or ver != IDENTITY_VERSION:
        raise InvalidIdentityError(f"Snapshot 'identity_version' must be {IDENTITY_VERSION}, got {ver!r}")

    observer = snapshot.get("observer_machine")
    if not isinstance(observer, str) or not is_canonical_machine(observer):
        raise InvalidIdentityError(f"Snapshot 'observer_machine' must be canonical 'core:<id>', got {observer!r}")

    if "local_machine" in snapshot and snapshot["local_machine"] is not None:
        local_m = snapshot["local_machine"]
        if not isinstance(local_m, str) or local_m != observer:
            raise InvalidIdentityError(
                f"Snapshot 'local_machine' ({local_m!r}) must match 'observer_machine' ({observer!r})"
            )

    _parse_utc_iso(snapshot.get("captured_at"), field_name="captured_at")

    complete_machines = snapshot.get("complete_machines")
    if not isinstance(complete_machines, list):
        raise InvalidIdentityError("Snapshot 'complete_machines' must be a list of canonical core IDs")
    for idx, entry in enumerate(complete_machines):
        if not isinstance(entry, str) or not is_canonical_machine(entry):
            raise InvalidIdentityError(
                f"Snapshot complete_machines[{idx}] must be canonical 'core:<id>', got {entry!r}"
            )

    if "machines" in snapshot and snapshot["machines"] is not None:
        machines = snapshot["machines"]
        if not isinstance(machines, list):
            raise InvalidIdentityError("Snapshot 'machines' must be a list")
        for idx, entry in enumerate(machines):
            if not isinstance(entry, dict):
                raise InvalidIdentityError(f"Snapshot machines[{idx}] must be an object")
            m_id = entry.get("id")
            m_mach = entry.get("machine")
            if m_id is not None and (not isinstance(m_id, str) or not is_canonical_machine(m_id)):
                raise InvalidIdentityError(f"Snapshot machines[{idx}].id must be canonical 'core:<id>', got {m_id!r}")
            if m_mach is not None and (not isinstance(m_mach, str) or not is_canonical_machine(m_mach)):
                raise InvalidIdentityError(
                    f"Snapshot machines[{idx}].machine must be canonical 'core:<id>', got {m_mach!r}"
                )
            if m_id is not None and m_mach is not None and m_id != m_mach:
                raise InvalidIdentityError(f"Snapshot machines[{idx}] id '{m_id}' disagrees with machine '{m_mach}'")
            if entry.get("name") == "local":
                raise InvalidIdentityError(f"Snapshot machines[{idx}].name cannot be 'local'")

    terminals = snapshot.get("terminals")
    if not isinstance(terminals, list):
        raise InvalidIdentityError("Snapshot 'terminals' must be a list")
    for idx, term in enumerate(terminals):
        if not isinstance(term, dict):
            raise InvalidIdentityError(f"Snapshot terminals[{idx}] must be an object")
        addr = term.get("address")
        mach = term.get("machine")
        if not isinstance(addr, str) or not is_canonical_terminal(addr):
            raise InvalidIdentityError(
                f"Snapshot terminals[{idx}].address must be canonical 'core:<id>/<terminal-id>', got {addr!r}"
            )
        if not isinstance(mach, str) or not is_canonical_machine(mach):
            raise InvalidIdentityError(f"Snapshot terminals[{idx}].machine must be canonical 'core:<id>', got {mach!r}")
        addr_mach, _ = parse_canonical_terminal(addr)
        if addr_mach != mach:
            raise InvalidIdentityError(f"Snapshot terminals[{idx}] address '{addr}' disagrees with machine '{mach}'")

    return snapshot
