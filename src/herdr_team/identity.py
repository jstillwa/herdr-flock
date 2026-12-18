"""Canonical core identity, local hc discovery, normalization, and route translation."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from herdr_team._identity_validators import (
    CORE_PREFIX,
    HUMAN_SENTINEL,
    IDENTITY_CAPABILITY,
    IDENTITY_VERSION,
    SERVICE_SENDERS,
    IdentityError,
    IdentityRebindError,
    IdentityUnavailableError,
    IdentityUnresolvedError,
    InvalidIdentityError,
    TargetAmbiguousError,
    TargetUnresolvedError,
    UnreachableMachineError,
    _parse_utc_iso,
    format_canonical_machine,
    format_canonical_terminal,
    is_canonical_machine,
    is_canonical_terminal,
    is_safe_core_id,
    is_safe_terminal_id,
    parse_canonical_machine,
    parse_canonical_terminal,
    validate_durable_machine,
    validate_message_identity,
    validate_question_identity,
    validate_run_identity,
    validate_snapshot_envelope,
)
from herdr_team.core.time import _utc_iso


@dataclass(frozen=True)
class MachineBinding:
    """Observer-local alias binding to a remote permanent core ID."""

    core_id: str
    canonical_machine: str
    alias: str
    state: str = ""
    host: str = ""
    target: str = ""
    via: bool = False


@dataclass(frozen=True)
class IdentityContext:
    """Observer-local core identity and remote alias-to-core bindings."""

    own_core_id: str
    own_machine: str
    own_name: str
    machines_by_id: dict[str, MachineBinding]
    alias_to_machine: dict[str, str]
    machine_to_alias: dict[str, str]
    discovered_at: str

    @classmethod
    def from_discovery(
        cls,
        server_status: dict[str, Any],
        machine_ls: dict[str, Any],
        *,
        discovered_at: str | None = None,
    ) -> IdentityContext:
        """Build an IdentityContext from `hc server status --json` and `hc machine ls --json`."""
        if not isinstance(server_status, dict):
            raise IdentityUnavailableError("hc server status did not return a JSON object")
        core = server_status.get("core")
        if not isinstance(core, dict):
            raise IdentityUnavailableError("hc server status missing 'core' object")
        raw_id = core.get("id")
        if not is_safe_core_id(raw_id):
            raise IdentityUnavailableError(f"hc server status returned missing or invalid core.id ({raw_id!r})")
        own_core_id = str(raw_id)
        own_machine = format_canonical_machine(own_core_id)
        own_name = str(core.get("name") or "").strip()

        if not isinstance(machine_ls, dict) or not isinstance(machine_ls.get("machines"), list):
            raise IdentityUnavailableError("hc machine ls missing 'machines' list")

        machines_by_id: dict[str, MachineBinding] = {}
        alias_to_machine: dict[str, str] = {}
        machine_to_alias: dict[str, str] = {}

        for idx, entry in enumerate(machine_ls["machines"]):
            if not isinstance(entry, dict):
                raise IdentityUnavailableError(f"hc machine ls entry[{idx}] must be an object")
            m_id_raw = entry.get("id")
            if not is_safe_core_id(m_id_raw):
                raise IdentityUnavailableError(f"hc machine ls entry[{idx}] missing or invalid id ({m_id_raw!r})")
            m_core_id = str(m_id_raw)
            m_canon = format_canonical_machine(m_core_id)
            if m_canon == own_machine:
                raise IdentityUnavailableError(f"hc machine ls entry[{idx}] duplicates local core id '{own_core_id}'")

            alias_raw = entry.get("name")
            if not isinstance(alias_raw, str) or not alias_raw.strip():
                raise IdentityUnavailableError(f"hc machine ls entry[{idx}] missing remote alias 'name'")
            alias = alias_raw.strip()
            if alias == "local" or "/" in alias or alias.startswith(CORE_PREFIX):
                raise IdentityUnavailableError(f"hc machine ls entry[{idx}] has unsafe alias '{alias}'")

            if alias in alias_to_machine and alias_to_machine[alias] != m_canon:
                raise IdentityUnavailableError(
                    f"Ambiguous alias '{alias}' maps to multiple cores: {alias_to_machine[alias]} and {m_canon}"
                )
            if m_canon in machines_by_id and machines_by_id[m_canon].alias != alias:
                raise IdentityUnavailableError(
                    f"Duplicate core '{m_canon}' has conflicting aliases: {machines_by_id[m_canon].alias} and {alias}"
                )

            binding = MachineBinding(
                core_id=m_core_id,
                canonical_machine=m_canon,
                alias=alias,
                state=str(entry.get("state") or "").strip().lower(),
                host=str(entry.get("host") or "").strip(),
                target=str(entry.get("target") or "").strip(),
                via=bool(entry.get("via", False)),
            )
            machines_by_id[m_canon] = binding
            alias_to_machine[alias] = m_canon
            machine_to_alias[m_canon] = alias

        return cls(
            own_core_id=own_core_id,
            own_machine=own_machine,
            own_name=own_name,
            machines_by_id=machines_by_id,
            alias_to_machine=alias_to_machine,
            machine_to_alias=machine_to_alias,
            discovered_at=discovered_at or _utc_iso(),
        )

    def normalize_machine(self, raw_machine: str) -> str:
        """Normalize 'local', '', alias, `core:<id>`, or the local core hostname into canonical `core:<id>`."""
        clean = (raw_machine or "").strip()
        if not clean or clean == "local":
            return self.own_machine
        if is_canonical_machine(clean):
            return clean
        if clean in self.alias_to_machine:
            return self.alias_to_machine[clean]
        if self.own_name and clean.lower() == self.own_name.lower():
            return self.own_machine
        raise InvalidIdentityError(f"Unknown or unresolvable machine '{clean}' on observer {self.own_machine}")

    def normalize_terminal(
        self,
        raw_addr: str,
        *,
        allow_empty: bool = False,
        allow_human: bool = False,
    ) -> str:
        """Normalize bare, `local/<id>`, `<alias>/<id>`, or canonical key into canonical terminal key."""
        clean = (raw_addr or "").strip()
        if not clean:
            if allow_empty:
                return ""
            raise InvalidIdentityError("Terminal address is required")
        if clean == HUMAN_SENTINEL:
            if allow_human:
                return HUMAN_SENTINEL
            raise InvalidIdentityError("Sentinel 'human' is not allowed for this terminal field")
        if is_canonical_terminal(clean):
            return clean
        if clean.startswith(CORE_PREFIX):
            raise InvalidIdentityError(f"Malformed canonical terminal '{clean}'")
        if "/" not in clean:
            if not is_safe_terminal_id(clean):
                raise InvalidIdentityError(f"Invalid terminal identifier '{clean}'")
            return f"{self.own_machine}/{clean}"

        prefix, term_id = clean.split("/", 1)
        if not prefix or not is_safe_terminal_id(term_id):
            raise InvalidIdentityError(f"Invalid terminal address '{clean}'")
        if prefix == "local":
            return f"{self.own_machine}/{term_id}"
        if prefix in self.alias_to_machine:
            return f"{self.alias_to_machine[prefix]}/{term_id}"
        raise InvalidIdentityError(f"Unknown machine prefix '{prefix}' in '{clean}' on observer {self.own_machine}")

    def route_for_machine(self, canonical_machine: str) -> str | None:
        """Return None for local execution, or observer-local alias for a connected remote core."""
        if not is_canonical_machine(canonical_machine):
            raise InvalidIdentityError(f"route_for_machine requires canonical 'core:<id>', got {canonical_machine!r}")
        if canonical_machine == self.own_machine:
            return None
        binding = self.machines_by_id.get(canonical_machine)
        if binding is None:
            raise UnreachableMachineError(f"Machine {canonical_machine} is not paired with observer {self.own_machine}")
        if binding.state != "connected":
            raise UnreachableMachineError(
                f"Machine {canonical_machine} (alias '{binding.alias}') is {binding.state or 'disconnected'}"
            )
        return binding.alias

    def route_for_terminal(self, canonical_terminal: str) -> str:
        """Convert canonical `core:<id>/<term>` to an observer-local hc target (`<term>` or `<alias>/<term>`)."""
        mach, term_id = parse_canonical_terminal(canonical_terminal)
        alias = self.route_for_machine(mach)
        return term_id if alias is None else f"{alias}/{term_id}"

    def verify_consistent(self, fresh: IdentityContext) -> IdentityContext:
        """Raise IdentityRebindError if local core ID or any alias binding changed."""
        if fresh.own_machine != self.own_machine:
            raise IdentityRebindError(f"Local core identity changed from {self.own_machine} to {fresh.own_machine}")
        for alias, old_mach in self.alias_to_machine.items():
            new_mach = fresh.alias_to_machine.get(alias)
            if new_mach is not None and new_mach != old_mach:
                raise IdentityRebindError(f"Alias '{alias}' rebound from {old_mach} to {new_mach}")
        for mach, old_alias in self.machine_to_alias.items():
            new_alias = fresh.machine_to_alias.get(mach)
            if new_alias is not None and new_alias != old_alias:
                raise IdentityRebindError(f"Machine {mach} alias changed from '{old_alias}' to '{new_alias}'")
        return fresh

    def enrich_snapshot(
        self,
        snapshot: dict[str, Any],
        *,
        complete: bool = True,
        complete_machines: list[str] | None = None,
        captured_at: str | None = None,
    ) -> dict[str, Any]:
        """Enrich a raw `hc ls --all --json` payload with canonical identity envelope and IDs."""
        if not isinstance(snapshot, dict):
            raise InvalidIdentityError("hc ls snapshot must be a JSON object")
        raw_terminals = snapshot.get("terminals")
        if not isinstance(raw_terminals, list):
            raise InvalidIdentityError("hc ls snapshot missing 'terminals' list")

        raw_machines = snapshot.get("machines") or []
        if not isinstance(raw_machines, list):
            raise InvalidIdentityError("hc ls snapshot 'machines' must be a list")

        enriched_machines: list[dict[str, Any]] = []
        connected_remote_ids: list[str] = []
        for idx, entry in enumerate(raw_machines):
            if isinstance(entry, dict):
                m_name = str(entry.get("name") or "").strip()
                m_state = str(entry.get("state") or "").strip().lower()
                m_id_raw = str(entry.get("id") or "").strip()
                extra = dict(entry)
            elif isinstance(entry, str) and entry.strip():
                m_name = entry.strip()
                m_state = ""
                m_id_raw = ""
                extra = {"name": m_name}
            else:
                raise InvalidIdentityError(f"Invalid snapshot machines[{idx}] entry")

            if m_id_raw:
                canon = m_id_raw if is_canonical_machine(m_id_raw) else format_canonical_machine(m_id_raw)
                if m_name and m_name in self.alias_to_machine and self.alias_to_machine[m_name] != canon:
                    raise IdentityRebindError(
                        f"Snapshot alias '{m_name}' disagrees with discovered binding {self.alias_to_machine[m_name]}"
                    )
            elif m_name in self.alias_to_machine:
                canon = self.alias_to_machine[m_name]
            else:
                raise IdentityUnavailableError(
                    f"Snapshot machine alias '{m_name}' has no core ID binding on {self.own_machine}"
                )

            binding = self.machines_by_id.get(canon)
            eff_state = m_state or (binding.state if binding else "")
            enriched_machines.append(
                {
                    **extra,
                    "id": canon,
                    "machine": canon,
                    "name": m_name or (binding.alias if binding else ""),
                    "state": eff_state,
                }
            )
            if (not eff_state or eff_state == "connected") and canon not in connected_remote_ids:
                connected_remote_ids.append(canon)

        enriched_terminals: list[dict[str, Any]] = []
        for idx, term in enumerate(raw_terminals):
            if not isinstance(term, dict):
                raise InvalidIdentityError(f"Snapshot terminals[{idx}] must be an object")
            raw_addr = str(term.get("address") or "").strip()
            canon_addr = self.normalize_terminal(raw_addr, allow_empty=False, allow_human=False)
            canon_mach, _ = parse_canonical_terminal(canon_addr)
            if term.get("machine"):
                norm_term_mach = self.normalize_machine(str(term["machine"]))
                if norm_term_mach != canon_mach:
                    raise InvalidIdentityError(
                        f"Snapshot terminals[{idx}] machine '{term['machine']}' disagrees with address '{raw_addr}'"
                    )
            enriched_terminals.append(
                {
                    **term,
                    "address": canon_addr,
                    "machine": canon_mach,
                }
            )

        if complete_machines is not None:
            eff_complete: list[str] = []
            for cm in complete_machines:
                if not is_canonical_machine(cm):
                    raise InvalidIdentityError(f"complete_machines entry '{cm}' must be canonical 'core:<id>'")
                if cm not in eff_complete:
                    eff_complete.append(cm)
        elif not complete:
            eff_complete = []
        else:
            eff_complete = [self.own_machine, *connected_remote_ids]

        eff_captured = _parse_utc_iso(captured_at) if captured_at is not None else _utc_iso()
        return {
            **snapshot,
            "identity_version": IDENTITY_VERSION,
            "observer_machine": self.own_machine,
            "local_machine": self.own_machine,
            "captured_at": eff_captured,
            "complete_machines": eff_complete,
            "machines": enriched_machines,
            "terminals": enriched_terminals,
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialize discovery state for diagnostics and CLI JSON output."""
        return {
            "identity_version": IDENTITY_VERSION,
            "own_machine": self.own_machine,
            "own_core_id": self.own_core_id,
            "own_name": self.own_name,
            "discovered_at": self.discovered_at,
            "machines": [
                {
                    "id": b.canonical_machine,
                    "core_id": b.core_id,
                    "name": b.alias,
                    "state": b.state,
                    "host": b.host,
                    "target": b.target,
                    "via": b.via,
                }
                for b in sorted(self.machines_by_id.values(), key=lambda x: (x.alias, x.canonical_machine))
            ],
        }


def qualify_run_terminal(
    machine: Any,
    terminal: Any,
    *,
    identity_ctx: IdentityContext | None = None,
) -> str:
    """Qualify a run's terminal from its recorded machine; reject conflicting prefixes."""
    mach = str(machine or "").strip()
    term = str(terminal or "").strip()
    if not term:
        return ""

    if is_canonical_machine(mach):
        if is_canonical_terminal(term):
            t_mach, _ = parse_canonical_terminal(term)
            if t_mach != mach:
                raise InvalidIdentityError(f"Run terminal '{term}' conflicts with recorded machine '{mach}'")
            return term
        if "/" not in term and is_safe_terminal_id(term):
            return f"{mach}/{term}"
        if identity_ctx is not None:
            norm = identity_ctx.normalize_terminal(term)
            norm_mach, _ = parse_canonical_terminal(norm)
            if norm_mach != mach:
                raise InvalidIdentityError(f"Run terminal '{term}' ({norm}) conflicts with recorded machine '{mach}'")
            return norm
        raise InvalidIdentityError(f"Invalid terminal '{term}' for canonical machine '{mach}'")

    if is_canonical_terminal(term):
        t_mach, _ = parse_canonical_terminal(term)
        if mach and mach != "local" and t_mach != mach:
            raise InvalidIdentityError(f"Run terminal '{term}' conflicts with recorded machine '{mach}'")
        return term

    if identity_ctx is not None:
        eff_mach = identity_ctx.normalize_machine(mach) if mach else identity_ctx.own_machine
        norm = identity_ctx.normalize_terminal(term)
        norm_mach, _ = parse_canonical_terminal(norm)
        if norm_mach != eff_mach:
            raise InvalidIdentityError(
                f"Run terminal '{term}' ({norm}) conflicts with recorded machine '{mach}' ({eff_mach})"
            )
        return norm

    if "/" in term:
        prefix, _ = term.split("/", 1)
        if mach and mach != "local" and prefix != mach:
            raise InvalidIdentityError(f"Run terminal '{term}' conflicts with recorded machine '{mach}'")
        return term
    if mach and mach != "local":
        return f"{mach}/{term}"
    return term


def resolve_observer_machine_route(
    raw_machine: str | None,
    identity_ctx: IdentityContext,
) -> tuple[str, str | None]:
    """Translate a machine label/alias/canonical ID into `(canonical_machine, hc_on_alias_or_none)`."""
    clean = (raw_machine or "").strip()
    if not clean or clean == "local":
        return identity_ctx.own_machine, None
    canonical = identity_ctx.normalize_machine(clean)
    hc_on = identity_ctx.route_for_machine(canonical)
    return canonical, hc_on


def discover_identity_context(
    *,
    hc_runner: Callable[..., Any] | None = None,
) -> IdentityContext:
    """Discover local core ID and observer alias bindings without consulting any hub or hostname."""
    from herdr_team.herdr import HerdrError, hc_machine_ls, hc_server_status

    try:
        server_status = hc_server_status(runner=hc_runner)
        machine_ls = hc_machine_ls(runner=hc_runner)
    except IdentityUnavailableError:
        raise
    except subprocess.TimeoutExpired:
        raise
    except HerdrError as exc:
        if exc.kind == "timeout":
            raise
        raise IdentityUnavailableError(f"Failed local hc identity discovery: {exc}") from exc
    except Exception as exc:
        raise IdentityUnavailableError(f"Failed local hc identity discovery: {exc}") from exc
    return IdentityContext.from_discovery(server_status, machine_ls)


class IdentityCache:
    """Thread-safe bounded discovery cache with rebind checks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: IdentityContext | None = None

    def get(
        self,
        *,
        hc_runner: Callable[..., Any] | None = None,
        force_refresh: bool = False,
    ) -> IdentityContext:
        with self._lock:
            if not force_refresh and self._cached is not None:
                return self._cached
        fresh = discover_identity_context(hc_runner=hc_runner)
        with self._lock:
            if self._cached is not None:
                self._cached.verify_consistent(fresh)
            self._cached = fresh
            return fresh

    def verify_before_effect(
        self,
        *,
        hc_runner: Callable[..., Any] | None = None,
    ) -> IdentityContext:
        """Re-discover and fail with IdentityRebindError if any alias/core binding shifted."""
        with self._lock:
            prev = self._cached
        fresh = discover_identity_context(hc_runner=hc_runner)
        if prev is not None:
            prev.verify_consistent(fresh)
        with self._lock:
            self._cached = fresh
        return fresh


__all__ = [
    "CORE_PREFIX",
    "HUMAN_SENTINEL",
    "IDENTITY_CAPABILITY",
    "IDENTITY_VERSION",
    "SERVICE_SENDERS",
    "IdentityCache",
    "IdentityContext",
    "IdentityError",
    "IdentityRebindError",
    "IdentityUnavailableError",
    "IdentityUnresolvedError",
    "InvalidIdentityError",
    "MachineBinding",
    "TargetAmbiguousError",
    "TargetUnresolvedError",
    "UnreachableMachineError",
    "_parse_utc_iso",
    "_utc_iso",
    "discover_identity_context",
    "format_canonical_machine",
    "format_canonical_terminal",
    "is_canonical_machine",
    "is_canonical_terminal",
    "is_safe_core_id",
    "is_safe_terminal_id",
    "parse_canonical_machine",
    "parse_canonical_terminal",
    "qualify_run_terminal",
    "resolve_observer_machine_route",
    "validate_durable_machine",
    "validate_message_identity",
    "validate_question_identity",
    "validate_run_identity",
    "validate_snapshot_envelope",
]
