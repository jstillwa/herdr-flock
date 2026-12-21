"""Canonical terminal lookup, status extraction, and address normalization."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from herdr_team._terminal_helpers import (
    _iter_snapshot_machines,
    extract_status,
    format_terminal_addr,
    infer_local_machine_for_snapshot,
    is_live_terminal,
    local_send_addr,
    normalize_repo_path,
    terminal_machine,
    visible_machines_from_snapshot,
)
from herdr_team._terminals_resolve import (
    collect_persistent_terminals_impl,
    has_pending_message_for_recipient_impl,
    resolve_index_target,
    resolve_message_target_impl,
)
from herdr_team.identity import (
    HUMAN_SENTINEL,
    IDENTITY_CAPABILITY,
    IDENTITY_VERSION,
    SERVICE_SENDERS,
    IdentityCache,
    IdentityContext,
    IdentityError,
    IdentityRebindError,
    IdentityUnavailableError,
    IdentityUnresolvedError,
    InvalidIdentityError,
    TargetAmbiguousError,
    TargetUnresolvedError,
    UnreachableMachineError,
    discover_identity_context,
    format_canonical_machine,
    format_canonical_terminal,
    is_canonical_machine,
    is_canonical_terminal,
    parse_canonical_machine,
    parse_canonical_terminal,
    qualify_run_terminal,
    validate_message_identity,
    validate_question_identity,
    validate_run_identity,
    validate_snapshot_envelope,
)

SHEPHERD_LABEL = "team.shepherd"
SHELL_AGENTS: frozenset[str] = frozenset({"sh", "bash", "zsh", "fish", "pwsh", "dash", "nu", "ksh", "csh", "tcsh"})

__all__ = [
    "HUMAN_SENTINEL",
    "IDENTITY_CAPABILITY",
    "IDENTITY_VERSION",
    "SERVICE_SENDERS",
    "SHELL_AGENTS",
    "SHEPHERD_LABEL",
    "IdentityCache",
    "IdentityContext",
    "IdentityError",
    "IdentityRebindError",
    "IdentityUnavailableError",
    "IdentityUnresolvedError",
    "InvalidIdentityError",
    "TargetAmbiguousError",
    "TargetUnresolvedError",
    "TerminalIndex",
    "UnreachableMachineError",
    "collect_live_persistent_terminals",
    "discover_identity_context",
    "extract_status",
    "format_canonical_machine",
    "format_canonical_terminal",
    "format_terminal_addr",
    "infer_local_machine_for_snapshot",
    "is_canonical_machine",
    "is_canonical_terminal",
    "is_live_terminal",
    "local_send_addr",
    "match_run_by_terminal",
    "parse_canonical_machine",
    "parse_canonical_terminal",
    "qualify_run_terminal",
    "resolve_message_target",
    "terminal_machine",
    "validate_message_identity",
    "validate_question_identity",
    "validate_run_identity",
    "validate_snapshot_envelope",
    "visible_machines_from_snapshot",
]


def match_run_by_terminal(
    runs: list[dict[str, Any]],
    addr: str,
    *,
    local_machine: str = "",
    hub_machine: str = "",
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any] | None:
    """Find a run record matching a terminal address (exact or machine-qualified)."""
    clean = (addr or "").strip()
    if not clean or not runs:
        return None
    idx = TerminalIndex.from_snapshot(
        {"local_machine": (identity_ctx.own_machine if identity_ctx else (local_machine or hub_machine or "local"))},
        local_machine_hint=local_machine,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
    )
    return idx.match_run(clean, runs=runs)


@dataclass
class TerminalIndex:
    """Single source of truth for terminal matching, status, and address normalization."""

    snapshot: dict[str, Any]
    terminals: list[dict[str, Any]]
    live_terminals: list[dict[str, Any]]
    finished_terminals: list[dict[str, Any]]
    snapshot_local: str
    default_local: str
    hub_machine: str
    local_aliases: set[str]
    remote_machines: set[str]
    visible_machines: set[str]
    active_runs: list[dict[str, Any]]
    identity_ctx: IdentityContext | None = None

    @classmethod
    def from_snapshot(
        cls,
        snapshot: dict[str, Any],
        *,
        local_machine_hint: str = "",
        hub_machine: str = "",
        active_runs: list[dict[str, Any]] | None = None,
        hostname: str | None = None,
        identity_ctx: IdentityContext | None = None,
    ) -> TerminalIndex:
        snap = snapshot if isinstance(snapshot, dict) else {}
        if identity_ctx is not None:
            if "identity_version" not in snap and isinstance(snap.get("terminals"), list):
                snap = identity_ctx.enrich_snapshot(snap)
            snap_local = str(
                snap.get("observer_machine") or snap.get("local_machine") or identity_ctx.own_machine
            ).strip()
            clean_hub = (hub_machine or identity_ctx.own_machine).strip()
            remote_machines = {
                m["id"]
                for m in (snap.get("machines") or [])
                if isinstance(m, dict) and m.get("id") and m["id"] != snap_local
            } | set(identity_ctx.machines_by_id.keys())
            local_aliases = {snap_local, "local"} if snap_local == identity_ctx.own_machine else {snap_local}
            visible_machines = {snap_local}
            for m in snap.get("machines") or []:
                if isinstance(m, dict):
                    m_id = str(m.get("id") or m.get("machine") or "").strip()
                    m_state = str(m.get("state") or "").strip().lower()
                    if m_id and (not m_state or m_state == "connected"):
                        visible_machines.add(m_id)
            terminals = [t for t in (snap.get("terminals") or []) if isinstance(t, dict)]
            live_terminals = [t for t in terminals if is_live_terminal(t) and str(t.get("address") or "").strip()]
            finished_terminals = [
                t for t in terminals if not (is_live_terminal(t) and str(t.get("address") or "").strip())
            ]
            return cls(
                snapshot=snap,
                terminals=terminals,
                live_terminals=live_terminals,
                finished_terminals=finished_terminals,
                snapshot_local=snap_local,
                default_local=snap_local,
                hub_machine=clean_hub,
                local_aliases=local_aliases,
                remote_machines=remote_machines,
                visible_machines=visible_machines,
                active_runs=list(active_runs or []),
                identity_ctx=identity_ctx,
            )

        del hostname
        snap_local = str(snap.get("observer_machine") or snap.get("local_machine") or "").strip()
        clean_hint = (local_machine_hint or "").strip()
        clean_hub = (hub_machine or "").strip()

        remote_machines = {name for name, _ in _iter_snapshot_machines(snap) if name != "local"}

        local_aliases: set[str] = set()
        if not snap_local or snap_local == "local":
            local_aliases.add("local")
        if snap_local:
            local_aliases.add(snap_local)
        if (
            clean_hint
            and clean_hint not in remote_machines
            and (not snap_local or snap_local == "local" or clean_hint != "local")
        ):
            local_aliases.add(clean_hint)
        if not snap_local and clean_hub and clean_hub not in remote_machines:
            local_aliases.add(clean_hub)

        fallback_local = snap_local or clean_hint or clean_hub or "local"
        default_local, visible_machines = visible_machines_from_snapshot(snap, fallback_local)

        terminals = [t for t in (snap.get("terminals") or []) if isinstance(t, dict)]
        live_terminals = [t for t in terminals if is_live_terminal(t) and str(t.get("address") or "").strip()]
        finished_terminals = [t for t in terminals if not (is_live_terminal(t) and str(t.get("address") or "").strip())]

        return cls(
            snapshot=snap,
            terminals=terminals,
            live_terminals=live_terminals,
            finished_terminals=finished_terminals,
            snapshot_local=snap_local,
            default_local=default_local,
            hub_machine=clean_hub,
            local_aliases=local_aliases,
            remote_machines=remote_machines,
            visible_machines=visible_machines,
            active_runs=list(active_runs or []),
        )

    @property
    def reconcilable_machines(self) -> set[str]:
        """Return machines that are both visible and included in snapshot complete_machines."""
        raw_complete = self.snapshot.get("complete_machines")
        if isinstance(raw_complete, list):
            return self.visible_machines & {str(m).strip() for m in raw_complete if str(m).strip()}
        return set(self.visible_machines)

    def canonicalize_terminal(
        self,
        raw_addr: str,
        *,
        allow_empty: bool = False,
        allow_human: bool = False,
    ) -> str:
        """Normalize a terminal reference into canonical `core:<id>/<terminal-id>` using identity_ctx."""
        if self.identity_ctx is None:
            raise IdentityUnavailableError("IdentityContext is required for canonical normalization")
        return self.identity_ctx.normalize_terminal(raw_addr, allow_empty=allow_empty, allow_human=allow_human)

    def route_for_terminal(self, canonical_terminal: str) -> str:
        """Translate a canonical terminal key into an observer-local hc target."""
        if self.identity_ctx is None:
            raise IdentityUnavailableError("IdentityContext is required for observer route translation")
        return self.identity_ctx.route_for_terminal(canonical_terminal)

    def route_for_machine(self, canonical_machine: str) -> str | None:
        """Translate a canonical machine ID into None (local) or verified observer alias."""
        if self.identity_ctx is None:
            raise IdentityUnavailableError("IdentityContext is required for observer route translation")
        return self.identity_ctx.route_for_machine(canonical_machine)

    def _resolve_query_prefix(self, clean_query: str) -> tuple[str, str] | None:
        if "/" not in clean_query:
            return None
        prefix, tail = clean_query.split("/", 1)
        if not prefix or not tail:
            return None
        if self.identity_ctx is not None:
            if is_canonical_machine(prefix):
                return prefix, tail
            if prefix == "local":
                if self.snapshot_local != self.identity_ctx.own_machine:
                    return None
                return self.identity_ctx.own_machine, tail
            if prefix in self.identity_ctx.alias_to_machine:
                return self.identity_ctx.alias_to_machine[prefix], tail
            return None
        if prefix in self.local_aliases:
            return self.default_local, tail
        if prefix in self.remote_machines:
            return prefix, tail
        return None

    def _term_machine_id(self, term: dict[str, Any]) -> str:
        t_mach = str(term.get("machine") or "").strip()
        if t_mach:
            return t_mach
        addr = str(term.get("address") or "").strip()
        if "/" in addr:
            prefix = addr.split("/", 1)[0].strip()
            if prefix in self.local_aliases:
                return self.default_local
            return prefix
        return self.default_local

    def _match_in_pool(
        self,
        pool: list[dict[str, Any]],
        clean_query: str,
        *,
        allow_name: bool = True,
    ) -> list[dict[str, Any]]:
        for term in pool:
            if str(term.get("address") or "").strip() == clean_query:
                return [term]

        if "/" not in clean_query:
            for term in pool:
                addr = str(term.get("address") or "").strip()
                if "/" in addr:
                    t_mach, t_bare = addr.split("/", 1)
                    if t_bare == clean_query and t_mach in self.local_aliases:
                        return [term]

            if allow_name:
                return [term for term in pool if str(term.get("name") or "").strip() == clean_query]
            return []

        resolved = self._resolve_query_prefix(clean_query)
        if resolved is None:
            return []
        t_mach, t_bare = resolved
        is_local_target = t_mach in self.local_aliases or t_mach == self.default_local

        for term in pool:
            addr = str(term.get("address") or "").strip()
            if is_local_target and "/" not in addr and addr == t_bare:
                return [term]
            if "/" in addr:
                term_mach, term_bare = addr.split("/", 1)
                if term_bare == t_bare and (
                    term_mach == t_mach or (is_local_target and term_mach in self.local_aliases)
                ):
                    return [term]

        if allow_name:
            name_hits: list[dict[str, Any]] = []
            for term in pool:
                t_name = str(term.get("name") or "").strip()
                if t_name != t_bare:
                    continue
                term_mach = self._term_machine_id(term)
                if term_mach == t_mach or (is_local_target and term_mach in self.local_aliases):
                    name_hits.append(term)
            return name_hits
        return []

    def match_all(
        self,
        query: str,
        *,
        live_only: bool = True,
        allow_name: bool = True,
    ) -> list[dict[str, Any]]:
        """Return all terminals matching exact address or friendly name in priority pool."""
        clean = (query or "").strip()
        if not clean:
            return []
        pools = [self.live_terminals] if live_only else [self.live_terminals, self.finished_terminals]
        for pool in pools:
            if hits := self._match_in_pool(pool, clean, allow_name=allow_name):
                return hits
        return []

    def match(
        self,
        query: str,
        *,
        live_only: bool = True,
        allow_name: bool = True,
    ) -> dict[str, Any] | None:
        """Match a terminal by exact address, <machine>/<addr>, bare name, or <machine>/<name>."""
        hits = self.match_all(query, live_only=live_only, allow_name=allow_name)
        return hits[0] if len(hits) == 1 else None

    def status_of(self, query: str, *, live_only: bool = True) -> str | None:
        """Return normalized status string for the matched terminal, or None if not found."""
        matched = self.match(query, live_only=live_only)
        if matched is None:
            return None
        term_status, _, _ = extract_status(matched)
        if term_status:
            return term_status
        raw_status = matched.get("status")
        if raw_status is not None and not isinstance(raw_status, dict):
            return ""
        report = matched.get("report")
        if isinstance(report, dict) and report.get("state") is not None:
            return ""
        return None

    def same_terminal(self, a: str, b: str) -> bool:
        """Return True if two terminal addresses refer to the same terminal."""
        ca, cb = (a or "").strip(), (b or "").strip()
        if not ca or not cb:
            return False
        if ca == cb:
            return True
        ma, ba = ca.split("/", 1) if "/" in ca else ("", ca)
        mb, bb = cb.split("/", 1) if "/" in cb else ("", cb)
        if not ba or ba != bb or ("/" in ca and not ma) or ("/" in cb and not mb):
            return False
        if ma and mb:
            return ma == mb or (ma in self.local_aliases and mb in self.local_aliases)
        return (ma in self.local_aliases) if ma else (mb in self.local_aliases)

    def match_run(
        self,
        addr: str,
        runs: list[dict[str, Any]] | None = None,
        *,
        machine_hint: str = "",
    ) -> dict[str, Any] | None:
        """Find the first run matching a terminal address using canonical keys or local_aliases."""
        clean = (addr or "").strip()
        pool = self.active_runs if runs is None else runs
        if not clean or not pool:
            return None

        eff_hint = (machine_hint or "").strip()
        if self.identity_ctx is not None:
            try:
                if is_canonical_terminal(clean):
                    canon_addr = clean
                elif eff_hint and "/" not in clean:
                    canon_addr = format_canonical_terminal(self.identity_ctx.normalize_machine(eff_hint), clean)
                else:
                    canon_addr = self.identity_ctx.normalize_terminal(clean)
            except InvalidIdentityError:
                return None

            for r in pool:
                if r.get("identity_state") == "unresolved":
                    continue
                try:
                    r_canon = qualify_run_terminal(
                        r.get("machine") or "",
                        r.get("terminal") or "",
                        identity_ctx=self.identity_ctx,
                    )
                except InvalidIdentityError:
                    continue
                if r_canon and r_canon == canon_addr:
                    return r
            return None

        local_aliases = self.local_aliases | {"local"}
        entries = [
            (r, str(r.get("terminal") or "").strip(), str(r.get("machine") or "").strip() or "local") for r in pool
        ]

        if "/" in clean:
            mach, bare = clean.split("/", 1)
            if not mach or not bare:
                return None
            return (
                next((r for r, rt, _ in entries if rt == clean), None)
                or next((r for r, rt, rm in entries if rm == mach and rt in (bare, f"{rm}/{bare}")), None)
                or next(
                    (
                        r
                        for r, rt, rm in entries
                        if rt and ("/" in rt or rm in local_aliases) and self.same_terminal(clean, rt)
                    ),
                    None,
                )
            )

        if eff_hint and eff_hint not in local_aliases:
            return next((r for r, rt, rm in entries if rm == eff_hint and rt in (clean, f"{eff_hint}/{clean}")), None)

        if eff_hint:
            hit = next(
                (r for r, rt, rm in entries if rt == f"{eff_hint}/{clean}" or (rm == eff_hint and rt == clean)),
                None,
            )
            if hit is not None:
                return hit

        return next((r for r, rt, rm in entries if rt == clean and rm in local_aliases), None) or next(
            (
                r
                for r, rt, _ in entries
                if "/" in rt and rt.split("/", 1)[1] == clean and rt.split("/", 1)[0] in local_aliases
            ),
            None,
        )

    def queue_address_key(self, address: str) -> str:
        """Qualify a matched address with the snapshot's local machine for delivery fairness."""
        return address if "/" in address else f"{self.default_local}/{address}"

    def local_send_addr(self, term_or_addr: dict[str, Any] | str, hub_machine: str = "") -> str:
        """Translate canonical or hub-prefixed address to an observer-local hc target."""
        addr = (
            str(term_or_addr.get("address") or "").strip()
            if isinstance(term_or_addr, dict)
            else str(term_or_addr or "").strip()
        )
        if self.identity_ctx is not None and is_canonical_terminal(addr):
            return self.identity_ctx.route_for_terminal(addr)
        return local_send_addr(addr, (hub_machine or self.hub_machine or "").strip())

    def canonical_addr(
        self,
        term: dict[str, Any],
        *,
        matched_run: dict[str, Any] | None = None,
        requested_target: str = "",
    ) -> str:
        """Normalize a terminal address to canonical `core:<id>/<id>` (or legacy `<machine>/<addr>`)."""
        addr = str(term.get("address") or "").strip()
        if self.identity_ctx is not None:
            if not addr:
                return ""
            canon = self.identity_ctx.normalize_terminal(addr)
            if matched_run is not None and is_canonical_machine(matched_run.get("machine")):
                qualify_run_terminal(matched_run.get("machine") or "", canon, identity_ctx=self.identity_ctx)
            return canon

        if not addr or "/" in addr:
            return addr

        labels = term.get("labels") or {}
        label_run_id = str(labels.get("team.run") or "").strip() if isinstance(labels, dict) else ""
        candidate_runs = [
            r
            for r in (
                matched_run,
                next((r for r in self.active_runs if str(r.get("id") or "").strip() == label_run_id), None)
                if label_run_id
                else None,
                self.match_run(addr),
            )
            if r is not None
        ]

        for r in candidate_runs:
            r_term = str(r.get("terminal") or "").strip()
            r_mach = str(r.get("machine") or "").strip()
            if "/" in r_term and r_term.split("/", 1)[1] == addr:
                return r_term
            if r_mach and r_mach != "local":
                return f"{r_mach}/{addr}"
            if r_term == addr:
                return addr

        if self.snapshot_local and self.snapshot_local != "local":
            return f"{self.snapshot_local}/{addr}"
        if self.hub_machine and self.hub_machine != "local" and self.hub_machine not in self.remote_machines:
            return f"{self.hub_machine}/{addr}"
        if "/" in requested_target:
            req_mach, req_bare = requested_target.split("/", 1)
            if req_mach and (req_bare == addr or req_bare == str(term.get("name") or "").strip()):
                return f"{req_mach}/{addr}"
        return addr

    def find_for_run(self, run: dict[str, Any], *, live_only: bool = True) -> dict[str, Any] | None:
        """Locate the terminal corresponding to a hub run record using recorded machine first."""
        run_id = str(run.get("id") or "").strip()
        r_mach = str(run.get("machine") or "").strip()
        r_term = str(run.get("terminal") or "").strip()
        qualified_term = qualify_run_terminal(r_mach, r_term, identity_ctx=self.identity_ctx) if r_term else ""
        eff_mach = ""
        if self.identity_ctx is not None and r_mach:
            eff_mach = self.identity_ctx.normalize_machine(r_mach)
        elif r_mach:
            eff_mach = self.default_local if r_mach in self.local_aliases else r_mach

        pool = self.live_terminals if live_only else self.terminals
        if run_id:
            for term in pool:
                labels = term.get("labels") or {}
                if isinstance(labels, dict) and str(labels.get("team.run") or "").strip() == run_id:
                    t_mach = self._term_machine_id(term)
                    if eff_mach and t_mach != eff_mach:
                        continue
                    if qualified_term and not self.same_terminal(str(term.get("address") or ""), qualified_term):
                        continue
                    return term
        if qualified_term:
            return self.match(
                qualified_term,
                live_only=live_only,
                allow_name=False,
            )
        return None

    def find_shepherd(self, *, label_filtered: bool = False) -> dict[str, Any] | None:
        """Find the live Shepherd terminal, preferring idle/working/running over done/empty."""
        candidates: list[dict[str, Any]] = []
        for term in self.terminals:
            if not is_live_terminal(term):
                continue
            labels = term.get("labels")
            if isinstance(labels, dict):
                if str(labels.get(SHEPHERD_LABEL) or "") != "1":
                    continue
            elif not label_filtered and str(term.get("name") or "").strip() != "shepherd":
                continue
            candidates.append(term)

        if not candidates:
            return None

        def _rank(term: dict[str, Any]) -> tuple[int, str]:
            status, _, _ = extract_status(term)
            pri = 0 if status in ("idle", "working", "running") else (1 if status in ("done", "") else 2)
            return (pri, str(term.get("address") or ""))

        return min(candidates, key=_rank)

    def _ensure_active_runs(self, hub_client: Any) -> list[dict[str, Any]]:
        if self.active_runs or hub_client is None:
            return self.active_runs
        try:
            self.active_runs = list(
                hub_client.list_runs(status="running", limit=200) + hub_client.list_runs(status="starting", limit=200)
            )
        except Exception:
            self.active_runs = []
        return self.active_runs

    def resolve_target(
        self,
        target: str,
        *,
        project: str = "",
        resolved_run: dict[str, Any] | None = None,
        lead_env: str = "",
        hub_client: Any = None,
        caller_parent: str = "",
        caller_cwd: str = "",
    ) -> tuple[str, str]:
        """Resolve a terminal addr, 'lead'/'orchestrator', or project-scoped slug/prefix."""
        return resolve_index_target(
            self,
            target,
            project=project,
            resolved_run=resolved_run,
            lead_env=lead_env,
            hub_client=hub_client,
            caller_parent=caller_parent,
            caller_cwd=caller_cwd,
        )

    def collect_persistent_terminals(
        self,
        active_runs: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect live persistent terminals enriched with active run metadata."""
        return collect_persistent_terminals_impl(
            self,
            active_runs,
            normalize_repo_fn=normalize_repo_path,
            terminal_machine_fn=terminal_machine,
        )


def collect_live_persistent_terminals(
    snapshot: dict[str, Any],
    active_runs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect live persistent terminals from a snapshot and active runs list."""
    return TerminalIndex.from_snapshot(snapshot, active_runs=active_runs).collect_persistent_terminals()


def resolve_message_target(
    msg: dict[str, Any],
    snapshot_or_index: dict[str, Any] | TerminalIndex,
    *,
    active_runs: Sequence[dict[str, Any]] = (),
    recent_runs: Sequence[dict[str, Any]] = (),
    hub_machine: str = "local",
) -> tuple[str, str, str, dict[str, Any] | None]:
    """Resolve (target_machine, target_key, local_send_addr, matched_term) for hub delivery."""
    del active_runs, recent_runs
    index = (
        snapshot_or_index
        if isinstance(snapshot_or_index, TerminalIndex)
        else TerminalIndex.from_snapshot(snapshot_or_index, hub_machine=hub_machine)
    )
    return resolve_message_target_impl(msg, index, hub_machine=hub_machine)


def has_pending_message_for_recipient(
    pending_messages: Sequence[dict[str, Any]],
    index: TerminalIndex,
    *,
    canonical_to: str,
    aliases: Iterable[str] = (),
    active_runs: Sequence[dict[str, Any]] = (),
    recent_runs: Sequence[dict[str, Any]] = (),
    hub_machine: str = "local",
) -> bool:
    """Return True if any queued/delivering message targets the same recipient."""
    del active_runs, recent_runs
    return has_pending_message_for_recipient_impl(
        pending_messages,
        index,
        canonical_to=canonical_to,
        aliases=aliases,
        hub_machine=hub_machine,
    )
