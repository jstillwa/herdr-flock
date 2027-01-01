"""Background session usage probe manager and protocol-refresh preparation."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from herdr_team.agents import AgentProfile, build_context_rules_prompt_section
from herdr_team.hub._reconciler_watchdog_helpers import _is_lead_run
from herdr_team.hub._store_runs_usage import format_run_usage
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    UnreachableMachineError,
    is_canonical_machine,
    is_canonical_terminal,
    qualify_run_terminal,
)
from herdr_team.protocol_refresh import _truncate_utf8, build_protocol_refresh_text
from herdr_team.session_usage import (
    _REPO_PROC_MAX_BYTES,
    _read_local_repo_proc,
    lookup_terminal,
    probe_local_runs_usage,
    probe_remote_runs_usage,
)

if TYPE_CHECKING:
    from herdr_team.hub.context import HubContext

logger = logging.getLogger("herdr_team.hub_server")

_ACTIVE_RUN_STATUSES = frozenset({"starting", "running"})


def canonical_run_terminal(
    run: Mapping[str, Any],
    *,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
) -> str:
    """Resolve the canonical terminal address key used in /snapshot terminal_usage."""
    r_term = str(run.get("terminal") or "").strip()
    if not r_term:
        return ""
    r_mach = str(run.get("machine") or "").strip()
    if identity_ctx is not None and not is_canonical_terminal(r_term):
        try:
            return qualify_run_terminal(r_mach, r_term, identity_ctx=identity_ctx) or r_term
        except Exception:
            return r_term
    if "/" not in r_term:
        prefix = r_mach or hub_machine or "local"
        return f"{prefix}/{r_term}"
    return r_term


def _local_machine_info(ctx: HubContext) -> tuple[str, set[str]]:
    local_machine = str(getattr(ctx, "hub_machine", "") or "").strip() or "local"
    local_names = {local_machine, "local"}
    id_ctx = getattr(ctx, "identity_context", None)
    if id_ctx is not None:
        for attr in ("own_machine", "own_name"):
            val = str(getattr(id_ctx, attr, "") or "").strip()
            if val:
                local_names.add(val)
    return local_machine, local_names


def _run_machine_key(run: Mapping[str, Any]) -> str:
    raw_mach = str(run.get("machine") or "").strip()
    if raw_mach:
        return raw_mach
    r_term = str(run.get("terminal") or "").strip()
    if "/" in r_term:
        return r_term.split("/", 1)[0].strip()
    return ""


def _build_terminals_by_addr(
    snapshot: Mapping[str, Any] | None,
    *,
    local_machine: str,
    identity_ctx: IdentityContext | None,
) -> dict[str, Mapping[str, Any]]:
    by_addr: dict[str, Mapping[str, Any]] = {}
    if not isinstance(snapshot, Mapping):
        return by_addr
    terminals = snapshot.get("terminals")
    if not isinstance(terminals, Sequence) or isinstance(terminals, (str, bytes)):
        return by_addr

    def _put(key: str, term: Mapping[str, Any]) -> None:
        if not key:
            return
        prev = by_addr.get(key)
        is_live = str(term.get("state") or "").strip().lower() == "live"
        if prev is None or (is_live and str(prev.get("state") or "").strip().lower() != "live"):
            by_addr[key] = term

    for term in terminals:
        if not isinstance(term, Mapping):
            continue
        raw_addr = str(term.get("address") or "").strip()
        if not raw_addr:
            continue
        _put(raw_addr, term)
        bare = raw_addr.rsplit("/", 1)[-1]
        _put(bare, term)
        if identity_ctx is not None and not is_canonical_terminal(raw_addr):
            try:
                norm_addr = identity_ctx.normalize_terminal(raw_addr, allow_empty=True)
                if norm_addr:
                    _put(norm_addr, term)
            except Exception:
                pass
        if "/" not in raw_addr:
            _put(f"{local_machine}/{raw_addr}", term)
            _put(f"local/{raw_addr}", term)
    return by_addr


def _resolve_remote_route(ctx: HubContext, machine: str) -> str | None:
    id_ctx = getattr(ctx, "identity_context", None)
    if id_ctx is None:
        return machine
    if not is_canonical_machine(machine):
        if getattr(ctx, "strict_identity", False) or machine.startswith("core:"):
            logger.warning("Skipping remote usage probe for non-canonical machine %r", machine)
            return None
        return machine
    try:
        routed = id_ctx.route_for_machine(machine)
    except (InvalidIdentityError, UnreachableMachineError) as exc:
        logger.warning("Skipping remote usage probe for %s: %s", machine, exc)
        return None
    clean_route = str(routed or "").strip()
    if not clean_route:
        logger.warning("Skipping remote usage probe for %s: empty or local route", machine)
        return None
    return clean_route


def _enrich_run_for_probe(
    run: Mapping[str, Any],
    terminals_by_addr: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    copy_run = dict(run)
    term = lookup_terminal(copy_run, terminals_by_addr)
    if term is not None:
        fg = term.get("foreground") if isinstance(term.get("foreground"), Mapping) else {}
        fg_pid = fg.get("pid")
        if isinstance(fg_pid, int) and not isinstance(fg_pid, bool) and fg_pid > 0:
            if not copy_run.get("fg_pid"):
                copy_run["fg_pid"] = fg_pid
            if not copy_run.get("pid"):
                copy_run["pid"] = fg_pid
        elif not copy_run.get("pid"):
            term_pid = term.get("pid")
            if isinstance(term_pid, int) and not isinstance(term_pid, bool) and term_pid > 0:
                copy_run["pid"] = term_pid
        fg_argv = fg.get("argv")
        if isinstance(fg_argv, list) and not copy_run.get("fg_argv"):
            copy_run["fg_argv"] = list(fg_argv)
        if not copy_run.get("cwd") and term.get("cwd"):
            copy_run["cwd"] = term["cwd"]
    return copy_run


def _collect_probe_targets(
    ctx: HubContext,
    active_runs: Sequence[Mapping[str, Any]],
    terminals_by_addr: Mapping[str, Mapping[str, Any]],
    *,
    local_machine: str,
    local_names: set[str],
) -> tuple[
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    dict[str, str],
    set[str],
    set[tuple[str, str]],
    set[str],
]:
    local_runs: list[dict[str, Any]] = []
    remote_by_machine: dict[str, list[dict[str, Any]]] = {}
    addr_by_run_id: dict[str, str] = {}
    active_addrs: set[str] = set()
    active_repo_keys: set[tuple[str, str]] = set()
    active_remote_machines: set[str] = set()

    for run in active_runs:
        if not isinstance(run, Mapping):
            continue
        if str(run.get("status") or "") not in _ACTIVE_RUN_STATUSES:
            continue
        enriched = _enrich_run_for_probe(run, terminals_by_addr)
        run_id = str(enriched.get("id") or "").strip()
        canon_addr = canonical_run_terminal(
            enriched,
            hub_machine=local_machine,
            identity_ctx=ctx.identity_context,
        )
        if run_id and canon_addr:
            addr_by_run_id[run_id] = canon_addr
        if canon_addr:
            active_addrs.add(canon_addr)
        raw_mach = _run_machine_key(enriched)
        repo_key = str(enriched.get("repo") or "").strip() or str(enriched.get("worktree") or "").strip()
        if not raw_mach or raw_mach in local_names:
            local_runs.append(enriched)
            if repo_key:
                active_repo_keys.add((local_machine, repo_key))
                if raw_mach:
                    active_repo_keys.add((raw_mach, repo_key))
        else:
            remote_by_machine.setdefault(raw_mach, []).append(enriched)
            active_remote_machines.add(raw_mach)
            if repo_key:
                active_repo_keys.add((raw_mach, repo_key))

    return (
        local_runs,
        remote_by_machine,
        addr_by_run_id,
        active_addrs,
        active_repo_keys,
        active_remote_machines,
    )


class UsageProbeManager:
    """Throttles local/remote session usage probes and caches repo workflow docs."""

    def __init__(
        self,
        ctx: HubContext,
        *,
        local_probe: Callable[..., tuple[dict[str, dict[str, Any]], dict[str, str]]] | None = None,
        remote_probe: Callable[..., tuple[dict[str, dict[str, Any]], dict[str, str]]] | None = None,
        clock: Callable[[], float] | None = None,
        local_interval_s: float = 30.0,
        remote_interval_s: float = 60.0,
        remote_timeout_s: float = 10.0,
    ) -> None:
        self._ctx = ctx
        self._local_probe = local_probe or probe_local_runs_usage
        self._remote_probe = remote_probe or probe_remote_runs_usage
        self._clock = clock or time.monotonic
        self._local_interval_s = float(local_interval_s)
        self._remote_interval_s = float(remote_interval_s)
        self._remote_timeout_s = float(remote_timeout_s)
        self._lock = threading.Lock()
        self._probe_run_lock = threading.Lock()
        self._parse_cache: dict[str, Any] = {}
        self._terminal_usage: dict[str, dict[str, Any]] = {}
        self._repo_proc_cache: dict[tuple[str, str], str] = {}
        self._usage_version: int = 0
        self._last_local_probe: float = -1e9
        self._last_remote_probe: dict[str, float] = {}

    @property
    def usage_version(self) -> int:
        """Monotonic counter bumped whenever cached terminal usage changes."""
        with self._lock:
            return self._usage_version

    def usage_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a shallow copy of cached canonical_addr -> usage dicts."""
        with self._lock:
            return {k: dict(v) for k, v in self._terminal_usage.items()}

    def snapshot_with_version(self) -> tuple[int, dict[str, dict[str, Any]]]:
        """Return (usage_version, shallow copy of terminal_usage) atomically under lock."""
        with self._lock:
            return self._usage_version, {k: dict(v) for k, v in self._terminal_usage.items()}

    def get_cached_repo_proc(self, machine: str, repo: str) -> str:
        """Return cached `.agent/project/PROC-Bead-Workflow.md` text for (machine, repo)."""
        clean_machine = (machine or "").strip()
        clean_repo = (repo or "").strip()
        if not clean_machine or not clean_repo:
            return ""
        with self._lock:
            return self._repo_proc_cache.get((clean_machine, clean_repo), "")

    def refresh(
        self,
        snapshot: Mapping[str, Any] | None,
        active_runs: Sequence[Mapping[str, Any]],
    ) -> None:
        """Probe due local/remote active runs outside DB locks and persist observed usage."""
        with self._probe_run_lock:
            self._refresh_locked(snapshot, active_runs)

    def _refresh_locked(
        self,
        snapshot: Mapping[str, Any] | None,
        active_runs: Sequence[Mapping[str, Any]],
    ) -> None:
        ctx = self._ctx
        local_machine, local_names = _local_machine_info(ctx)
        terminals_by_addr = _build_terminals_by_addr(
            snapshot,
            local_machine=local_machine,
            identity_ctx=ctx.identity_context,
        )
        (
            local_runs,
            remote_by_machine,
            addr_by_run_id,
            active_addrs,
            active_repo_keys,
            active_remote_machines,
        ) = _collect_probe_targets(
            ctx,
            active_runs,
            terminals_by_addr,
            local_machine=local_machine,
            local_names=local_names,
        )

        now = float(self._clock())
        run_local = False
        due_remotes: list[tuple[str, list[dict[str, Any]]]] = []
        with self._lock:
            known_usage_keys = set(self._terminal_usage)
            known_proc_keys = set(self._repo_proc_cache)
            known_remote_keys = set(self._last_remote_probe)
            if local_runs and (now - self._last_local_probe) >= self._local_interval_s:
                self._last_local_probe = now
                run_local = True
            for machine, m_runs in sorted(remote_by_machine.items()):
                last_at = self._last_remote_probe.get(machine, -1e9)
                if (now - last_at) >= self._remote_interval_s:
                    self._last_remote_probe[machine] = now
                    due_remotes.append((machine, m_runs))

        probe_batches: list[tuple[str, dict[str, dict[str, Any]], dict[str, str]]] = []
        local_probe_ok = False
        live_session_paths: set[str] = set()
        if not local_runs:
            self._parse_cache.clear()
        elif run_local:
            try:
                l_usage, l_proc = self._local_probe(
                    local_runs,
                    terminals_by_addr=terminals_by_addr,
                    cache=self._parse_cache,
                )
                l_usage_dict = dict(l_usage or {})
                local_probe_ok = True
                live_session_paths = {
                    sp
                    for u in l_usage_dict.values()
                    if isinstance(u, Mapping) and (sp := str(u.get("session_path") or "").strip())
                }
                probe_batches.append((local_machine, l_usage_dict, dict(l_proc or {})))
            except Exception as exc:
                logger.debug("Local usage probe failed: %s", exc)

        if local_probe_ok:
            for stale_path in [k for k in self._parse_cache if k not in live_session_paths]:
                self._parse_cache.pop(stale_path, None)

        for machine, m_runs in due_remotes:
            routed_machine = _resolve_remote_route(ctx, machine)
            if routed_machine is None:
                continue
            try:
                r_usage, r_proc = self._remote_probe(
                    routed_machine,
                    m_runs,
                    timeout=self._remote_timeout_s,
                )
                probe_batches.append((machine, dict(r_usage or {}), dict(r_proc or {})))
            except Exception as exc:
                logger.debug("Remote usage probe failed for %s: %s", machine, exc)

        new_repo_proc, updated_terminal_usage = self._persist_probe_batches(
            probe_batches,
            addr_by_run_id=addr_by_run_id,
            local_machine=local_machine,
        )

        with self._lock:
            self._last_remote_probe = {
                k: v
                for k, v in self._last_remote_probe.items()
                if k in active_remote_machines or k not in known_remote_keys
            }
            next_proc = {
                k: v for k, v in self._repo_proc_cache.items() if k in active_repo_keys or k not in known_proc_keys
            }
            next_proc.update(new_repo_proc)
            self._repo_proc_cache = next_proc

            next_usage = {
                k: dict(v) for k, v in self._terminal_usage.items() if k in active_addrs or k not in known_usage_keys
            }
            next_usage.update(updated_terminal_usage)
            if next_usage != self._terminal_usage:
                self._terminal_usage = next_usage
                self._usage_version += 1

    def _persist_probe_batches(
        self,
        probe_batches: Sequence[tuple[str, dict[str, dict[str, Any]], dict[str, str]]],
        *,
        addr_by_run_id: Mapping[str, str],
        local_machine: str,
    ) -> tuple[dict[tuple[str, str], str], dict[str, dict[str, Any]]]:
        ctx = self._ctx
        new_repo_proc: dict[tuple[str, str], str] = {}
        updated_terminal_usage: dict[str, dict[str, Any]] = {}
        has_usage_obs = any(bool(u) for _, u, _ in probe_batches)
        rt = None
        if has_usage_obs:
            try:
                rt = ctx.store.read_runtime_settings()
            except Exception as exc:
                logger.warning("Failed to read runtime settings for usage probe: %s", exc)

        for machine_key, usage_map, repo_proc_map in probe_batches:
            for repo_key, proc_text in repo_proc_map.items():
                clean_repo = str(repo_key or "").strip()
                clean_proc = _truncate_utf8(str(proc_text or "").strip(), _REPO_PROC_MAX_BYTES)
                if clean_repo and clean_proc:
                    new_repo_proc[(machine_key, clean_repo)] = clean_proc
            if rt is None:
                continue
            for run_id, raw_usage in usage_map.items():
                if not isinstance(raw_usage, Mapping):
                    continue
                try:
                    updated = ctx.store.record_run_usage(
                        str(run_id),
                        raw_usage,
                        reinject_tokens=rt.protocol_reinject_tokens,
                        reinject_on_compact=rt.protocol_reinject_on_compact,
                    )
                except Exception as exc:
                    logger.warning("Failed to record run usage for %s: %s", run_id, exc)
                    continue
                if updated is None:
                    continue
                formatted = format_run_usage(updated)
                addr = addr_by_run_id.get(str(run_id)) or canonical_run_terminal(
                    updated,
                    hub_machine=local_machine,
                    identity_ctx=ctx.identity_context,
                )
                if formatted is not None and addr:
                    updated_terminal_usage[addr] = formatted
        return new_repo_proc, updated_terminal_usage

    def _find_cached_terminal_for_run(self, run: Mapping[str, Any]) -> Mapping[str, Any] | None:
        run_id = str(run.get("id") or "").strip()
        local_machine, _ = _local_machine_info(self._ctx)
        canon_addr = canonical_run_terminal(
            run,
            hub_machine=local_machine,
            identity_ctx=self._ctx.identity_context,
        )
        raw_addr = str(run.get("terminal") or "").strip()
        with self._ctx.activity_lock:
            terminals = self._ctx.cached_terminals_locked()
        for term in terminals:
            labels = term.get("labels")
            if run_id and isinstance(labels, Mapping) and str(labels.get("team.run") or "").strip() == run_id:
                return term
        for term in terminals:
            t_addr = str(term.get("address") or "").strip()
            if t_addr and t_addr in (canon_addr, raw_addr):
                return term
        return None

    def prepare_refresh_for_run(self, run_id: str) -> dict[str, Any] | None:
        """Build a pending `<role-context-refresh>` payload without any remote I/O."""
        ctx = self._ctx
        run = ctx.store.get_run(run_id)
        if run is None:
            return None
        target_tokens = int(run.get("session_new_tokens") or 0)
        target_compactions = int(run.get("session_compactions") or 0)
        if not run.get("protocol_refresh_pending"):
            return {
                "pending": False,
                "refresh_text": "",
                "target_tokens": target_tokens,
                "target_compactions": target_compactions,
                "reason": "",
            }

        profile: AgentProfile | None = None
        agent_slug = str(run.get("agent") or "").strip()
        if agent_slug:
            with ctx.snapshot_lock:
                entries, _ = ctx.read_roster_and_sync_revision()
            for p, _, _ in entries:
                if p.slug == agent_slug:
                    profile = p
                    break

        live_term = self._find_cached_terminal_for_run(run)
        agent_roles = {profile.slug: profile.role} if profile is not None and profile.role else {}
        is_lead = _is_lead_run(run, live_term, agent_roles=agent_roles)

        role_memory_md = ""
        if agent_slug:
            try:
                state = ctx.store.get_agent_state(agent_slug, scope="global")
                role_memory_md = str(state.get("memory_md") or "")
            except Exception:
                role_memory_md = ""

        context_rules_section = build_context_rules_prompt_section(
            ctx.store,
            project=str(run.get("project") or ""),
            folder=(profile.folder if profile is not None else ""),
            agent=agent_slug,
        )

        local_machine, local_names = _local_machine_info(ctx)
        raw_mach = _run_machine_key(run)
        repo = str(run.get("repo") or "").strip()
        worktree = str(run.get("worktree") or "").strip()
        repo_key = repo or worktree
        repo_proc_md = ""
        if repo_key:
            repo_proc_md = self.get_cached_repo_proc(raw_mach, repo_key)
            if not repo_proc_md and (not raw_mach or raw_mach in local_names):
                repo_proc_md = self.get_cached_repo_proc(local_machine, repo_key)
                if not repo_proc_md:
                    roots = [r for r in (worktree, repo) if r]
                    repo_proc_md = _truncate_utf8(_read_local_repo_proc(roots), _REPO_PROC_MAX_BYTES)
                    if repo_proc_md:
                        with self._lock:
                            self._repo_proc_cache[(local_machine, repo_key)] = repo_proc_md

        reason = str(run.get("protocol_refresh_reason") or "")
        refresh_text = build_protocol_refresh_text(
            profile=profile,
            run=run,
            is_lead=is_lead,
            reason=reason,
            role_memory_md=role_memory_md,
            context_rules_section=context_rules_section,
            repo_proc_md=repo_proc_md,
        )
        return {
            "pending": True,
            "refresh_text": refresh_text,
            "target_tokens": target_tokens,
            "target_compactions": target_compactions,
            "reason": reason,
        }


def hub_refresh_callbacks(
    ctx: HubContext,
) -> tuple[Callable[[str], dict[str, Any] | None], Callable[[str, int, int, str, int], Any]]:
    """Return (prepare_fn, ack_fn) callbacks bound to a HubContext."""

    def _prepare(run_id: str) -> dict[str, Any] | None:
        probe = getattr(ctx, "usage_probe", None)
        if probe is None:
            return None
        return probe.prepare_refresh_for_run(run_id)

    def _ack(
        run_id: str,
        target_tokens: int,
        target_compactions: int,
        reason: str = "",
        refresh_bytes: int = 0,
    ) -> Any:
        rt = ctx.store.read_runtime_settings()
        return ctx.store.ack_protocol_refresh(
            run_id,
            target_tokens=target_tokens,
            target_compactions=target_compactions,
            reason=reason,
            refresh_bytes=refresh_bytes,
            reinject_tokens=int(rt.protocol_reinject_tokens),
            reinject_on_compact=bool(rt.protocol_reinject_on_compact),
        )

    return _prepare, _ack


__all__ = ["UsageProbeManager", "canonical_run_terminal", "hub_refresh_callbacks"]
