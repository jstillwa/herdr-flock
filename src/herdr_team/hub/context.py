"""Shared runtime context passed to FastAPI hub route builders."""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from herdr_team._config_upgrade import DEFAULT_UPGRADE_REPO, validate_github_repo_slug
from herdr_team.activity import probe_terminals_activity
from herdr_team.config import RUNTIME_SETTINGS_SCHEMA, BoolSettingSpec, JsonObjectSettingSpec
from herdr_team.core import HUB_API_VERSION
from herdr_team.core.time import _utc_iso
from herdr_team.herdr import (
    adapt_hc_runner_for_raw_exec,
    compute_effective_permissions_for_run,
    default_hc_runner,
)
from herdr_team.hub import _bd_snapshot
from herdr_team.hub._roster_watch import RosterWatcher
from herdr_team.hub._usage_probe import UsageProbeManager, hub_refresh_callbacks
from herdr_team.hub.http import json_response_maybe_gzip
from herdr_team.hub.roster_loader import (
    _AgentEntry,
    _FileCache,
    _list_agent_entries,
    _load_readonly_file_runbooks,
    _load_readonly_file_teams,
)
from herdr_team.identity import (
    IDENTITY_CAPABILITY,
    IDENTITY_VERSION,
    IdentityContext,
    IdentityRebindError,
    discover_identity_context,
    is_canonical_terminal,
    qualify_run_terminal,
    validate_snapshot_envelope,
)
from herdr_team.terminals import TerminalIndex
from herdr_team.updates import empty_updates_payload, fetch_github_updates, load_updates_cache

logger = logging.getLogger("herdr_team.hub_server")

if TYPE_CHECKING:
    from herdr_team.hub.runtime import HubSupervisor
    from herdr_team.hub.store_core import HubStore


def adapt_hc_runner(hc_runner: Callable[[list[str]], Any]) -> Callable[..., Any]:
    """Adapt hub-style hc_runner(args) to herdr.HcRunner; raw `hc read`/`hc exec` bypass JSON default."""
    return adapt_hc_runner_for_raw_exec(hc_runner, raw_runner=default_hc_runner)


DEFAULT_HUB_FEATURES: tuple[str, ...] = (
    "snapshot",
    "snapshot_hot",
    "events",
    "context_rules",
    "webhooks",
    "activity",
    "usage",
    "agents_convert",
    "assignments",
    "handoffs",
    "leases",
    "chains",
    "wave_automations",
    "merge_queue",
    "shepherd_copilot",
    "runbooks",
    "run_events",
    "message_retarget",
    "updates",
)


@dataclass
class HubContext:
    """Runtime dependencies and shared caches for hub HTTP routes."""

    store: HubStore
    db_path: str | Path
    hub_machine: str
    bd_client: Any
    agents_dir: str | Path | None
    teams_dir: str | Path | None
    hc_runner: Callable[[list[str]], Any]
    hc_sender: Callable[[str, str], Any]
    hc_reader: Callable[[str], str] | None
    team_cli_runner: Callable[[list[str]], Any]
    automation_runner: Callable[[dict[str, Any]], Any] | None
    now_ts: Any
    runbooks_dir: str | Path | None = None
    hc_interrupter: Callable[[str], Any] | None = None
    cmd_runner: Any = None
    merge_runner: Callable[..., dict[str, Any]] | None = None
    hub_display_name: str = ""
    hub_version: str = ""
    hub_git_sha: str = ""
    updates_repo: str = DEFAULT_UPGRADE_REPO
    updates_interval_hours: int = 6
    updates_fetcher: Callable[..., dict[str, Any]] | None = None
    identity_context: IdentityContext | None = None
    strict_identity: bool = False
    discover_identity: bool = False
    advertise_identity_capability: bool = False
    sse_heartbeat_sec: float = 15.0
    bd_snapshot_ttl_sec: float = 5.0
    identity_ttl_sec: float = 60.0
    shutdown_event: threading.Event = field(default_factory=threading.Event)
    activity_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    activity_meta: dict[str, Any] = field(
        default_factory=lambda: {"version": int(time.time() * 1000), "updated_at": None}
    )
    activity_lock: threading.Lock = field(default_factory=threading.Lock)
    snapshot_lock: threading.Lock = field(default_factory=threading.Lock)
    _updates_cache: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _updates_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _updates_refresh_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _last_build_stamp: str = field(default="", init=False, repr=False)
    _terminals_by_machine: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict, init=False, repr=False)
    has_terminal_snapshot: bool = field(default=False, init=False, repr=False)
    _last_bd_snapshot: tuple[list[dict[str, Any]], set[str]] = field(
        default_factory=lambda: ([], set()), init=False, repr=False
    )
    _last_bd_snapshot_at: float = field(default=0.0, init=False, repr=False)
    _has_bd_snapshot: bool = field(default=False, init=False, repr=False)
    _last_bd_digest: str | None = field(default=None, init=False, repr=False)
    _bd_sync_meta: dict[str, Any] = field(
        default_factory=lambda: {
            "fetch_gen": 0,
            "committed_gen": 0,
            "issues_legacy_until": 0.0,
            "ready_legacy_until": 0.0,
        },
        init=False,
        repr=False,
    )
    _snapshot_gz_cache: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _snapshot_gz_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _hot_snapshot_gz_cache: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _hot_snapshot_gz_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _last_identity_refresh_at: float = field(default=0.0, init=False, repr=False)
    _last_identity_runner: Any = field(default=None, init=False, repr=False)
    _agent_cache: _FileCache[_AgentEntry] = field(default_factory=dict)
    _team_cache: _FileCache[dict[str, Any]] = field(default_factory=dict)
    _runbook_cache: _FileCache[dict[str, Any]] = field(default_factory=dict)
    _last_roster: tuple[list[_AgentEntry], dict[str, dict[str, Any]]] | None = field(
        default=None, init=False, repr=False
    )
    _last_runbooks: dict[str, dict[str, Any]] | None = field(default=None, init=False, repr=False)
    _roster_watcher: RosterWatcher | None = field(default=None, init=False, repr=False)
    close_hooks: list[Callable[[], None]] = field(default_factory=list)
    wave_seen_state: dict[str, dict[str, tuple[str, str, str, bool, str]]] = field(
        default_factory=dict, init=False, repr=False
    )
    supervisor: HubSupervisor | None = field(default=None, repr=False)
    usage_probe: UsageProbeManager = field(init=False, repr=False)

    def notify_wave_event(self) -> None:
        """Wake the background automation loop to re-evaluate active wave automations."""
        if self.supervisor is not None:
            self.supervisor.wake_waves()

    def __post_init__(self) -> None:
        watcher = RosterWatcher((self.agents_dir, self.teams_dir, self.runbooks_dir))
        self._roster_watcher = watcher
        self.close_hooks.append(watcher.close)
        if self.identity_context is not None:
            self._last_identity_refresh_at = time.monotonic()
            self._last_identity_runner = self.hc_runner
        self.updates_repo = validate_github_repo_slug(self.updates_repo)
        self._last_build_stamp = f"{self.hub_version}|{self.hub_git_sha}"
        self._updates_cache = load_updates_cache(self.updates_cache_path(), self.updates_repo)
        self.usage_probe = UsageProbeManager(self)
        self.store.protocol_refresh_hooks = hub_refresh_callbacks(self)

    def close(self) -> None:
        """Run registered resource cleanup callbacks (watchers, file descriptors)."""
        self.mark_shutting_down()
        for hook in list(self.close_hooks):
            try:
                hook()
            except Exception as exc:
                logger.debug("close hook failed: %s", exc)
        self.close_hooks.clear()

    def mark_shutting_down(self) -> None:
        self.shutdown_event.set()

    def is_shutting_down(self) -> bool:
        return self.shutdown_event.is_set() or self.store.is_closed

    def dispatch_webhook_async(self, eid: str) -> None:
        """Queue a webhook event for tracked background dispatch."""
        if self.supervisor is not None:
            self.supervisor.spawn_webhook(eid)

    def dispatch_chain_async(self, cr_id: str, step_ctx: dict[str, Any]) -> None:
        """Queue a chain step for tracked background dispatch."""
        if self.supervisor is not None:
            self.supervisor.spawn_chain(cr_id, step_ctx)

    def dispatch_question_answer_async(
        self,
        qid: str,
        *,
        bead_id: str = "",
        answer: str = "",
        sync_bd: bool = False,
        deliver: bool = False,
    ) -> None:
        """Queue background bd sync and message delivery after answering a question."""
        if self.supervisor is not None:
            self.supervisor.spawn_question_answer_followup(
                qid,
                bead_id=bead_id,
                answer=answer,
                sync_bd=sync_bd,
                deliver=deliver,
            )

    def dispatch_merge_queue_async(self, repo_key: str) -> None:
        """Notify the per-repo background merge queue worker if scheduler is active."""
        if self.supervisor is not None and repo_key:
            self.supervisor.spawn_merge_queue(repo_key)

    def hc_adapter(self) -> Callable[..., Any]:
        """Adapt HubContext.hc_runner(args) to herdr.HcRunner(['hc', *args])."""
        return adapt_hc_runner(self.hc_runner)

    def resolve_identity_context(self, *, force_refresh: bool = False) -> IdentityContext | None:
        """Return cached IdentityContext or discover it locally when strict/refreshing."""
        if self.identity_context is not None and not force_refresh:
            return self.identity_context
        if not force_refresh and not self.strict_identity:
            return self.identity_context
        fresh = discover_identity_context(hc_runner=self.hc_adapter())
        if self.identity_context is not None:
            self.identity_context.verify_consistent(fresh)
        self.identity_context = fresh
        return fresh

    def refresh_identity_bindings(self, force: bool = False) -> IdentityContext | None:
        """Refresh remote alias bindings when local discovery is enabled, rejecting local core wipes."""
        if not self.discover_identity:
            return self.resolve_identity_context() if self.strict_identity else self.identity_context
        if (
            not force
            and self.identity_context is not None
            and self.identity_ttl_sec > 0
            and self._last_identity_runner is self.hc_runner
            and self._last_identity_refresh_at > 0.0
            and (time.monotonic() - self._last_identity_refresh_at) < self.identity_ttl_sec
        ):
            return self.identity_context
        fresh = discover_identity_context(hc_runner=self.hc_adapter())
        if self.identity_context is not None and fresh.own_machine != self.identity_context.own_machine:
            raise IdentityRebindError(
                f"Local core identity changed from {self.identity_context.own_machine} to {fresh.own_machine}"
            )
        self.identity_context = fresh
        self._last_identity_refresh_at = time.monotonic()
        self._last_identity_runner = self.hc_runner
        return fresh

    def capabilities(self) -> list[str]:
        """Return active backend capability flags."""
        if self.strict_identity and self.advertise_identity_capability:
            return [IDENTITY_CAPABILITY]
        return []

    def features(self) -> list[str]:
        """Return active hub API feature flags."""
        return [*DEFAULT_HUB_FEATURES, *self.capabilities()]

    @staticmethod
    def _semantic_activity(items: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for key in sorted(items):
            entry = items[key]
            if isinstance(entry, dict):
                out[key] = {k: v for k, v in entry.items() if k != "checked_at"}
        return out

    def poll_terminal_snapshot(self) -> tuple[dict[str, Any] | None, IdentityContext | None]:
        """Fetch one `hc ls --all --json` snapshot and resolve identity bindings."""
        snapshot = self.hc_runner(["ls", "--all", "--json"])
        if not isinstance(snapshot, dict):
            return None, self.identity_context
        if self.strict_identity:
            id_ctx = self.refresh_identity_bindings()
            if id_ctx is not None and "identity_version" not in snapshot:
                snapshot = id_ctx.enrich_snapshot(snapshot)
        else:
            id_ctx = self.identity_context
        return snapshot, id_ctx

    def refresh_activity_cache(self, snapshot: dict[str, Any]) -> bool:
        terminals_list = snapshot.get("terminals")
        if not isinstance(terminals_list, list):
            return False
        if self.strict_identity:
            validate_snapshot_envelope(snapshot)
            if snapshot.get("observer_machine") != self.hub_machine:
                # Never probe foreign snapshot PIDs/cwds with the hub's local scanner.
                return False
        probed = probe_terminals_activity(
            terminals_list,
            local_machine=self.hub_machine,
            canonical_keys_only=self.strict_identity,
        )
        new_semantic = self._semantic_activity(probed)
        with self.activity_lock:
            old_semantic = self._semantic_activity(self.activity_cache)
            changed = new_semantic != old_semantic
            self.activity_cache.clear()
            self.activity_cache.update(probed)
            self.activity_meta["updated_at"] = _utc_iso()
            if changed:
                self.activity_meta["version"] = int(self.activity_meta.get("version") or 0) + 1
        return changed

    def activity_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a thread-safe shallow copy of the cached terminal activity map."""
        with self.activity_lock:
            return {k: dict(v) for k, v in self.activity_cache.items()}

    def refresh_usage_cache(self, snapshot: Mapping[str, Any] | None) -> None:
        self.usage_probe.refresh(snapshot, self.store.list_active_runs())

    @staticmethod
    def _semantic_terminal_entry(term: Mapping[str, Any], *, address: str = "") -> dict[str, Any]:
        labels = term.get("labels")
        clean_labels: dict[str, str] = {}
        if isinstance(labels, Mapping):
            for key in (
                "team.run",
                "team.bead",
                "team.agent",
                "team.project",
                "team.lead",
                "team.role",
                "team.title",
                "team.harness",
                "team.model",
                "team.thinking",
                "team.bypass",
                "team.groups",
                "team.enforce_groups",
                "team.edit_regex",
                "team.readonly",
            ):
                val = str(labels.get(key) or "").strip()
                if val:
                    clean_labels[key] = val
        prog = term.get("program")
        clean_prog = dict(prog) if isinstance(prog, Mapping) else None
        raw_turn = term.get("turn")
        turn = 0 if isinstance(raw_turn, bool) or raw_turn is None else raw_turn
        return {
            "address": address or str(term.get("address") or "").strip(),
            "name": str(term.get("name") or "").strip(),
            "state": str(term.get("state") or "").strip().lower(),
            "status": term.get("status"),
            "turn": turn,
            "agent": str(term.get("agent") or "").strip(),
            "program": clean_prog,
            "labels": clean_labels,
        }

    def record_terminal_snapshot(
        self,
        snapshot: dict[str, Any],
        *,
        identity_ctx: IdentityContext | None = None,
    ) -> bool:
        """Store latest known terminals per covered machine; return True if assignment fields changed."""
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("terminals"), list):
            return False
        eff_ctx = identity_ctx or self.identity_context
        index = TerminalIndex.from_snapshot(
            snapshot,
            hub_machine=self.hub_machine,
            identity_ctx=eff_ctx,
        )
        if isinstance(snapshot.get("complete_machines"), list):
            covered = {str(m).strip() for m in snapshot["complete_machines"] if str(m).strip()}
        else:
            covered = set(index.visible_machines)
        if not covered:
            return False

        next_by_machine: dict[str, dict[str, dict[str, Any]]] = {m: {} for m in covered}
        for term in index.terminals:
            mach = index._term_machine_id(term)
            if mach not in next_by_machine:
                continue
            raw_addr = str(term.get("address") or "").strip()
            if not raw_addr:
                continue
            addr = raw_addr
            if eff_ctx is not None and not is_canonical_terminal(raw_addr):
                try:
                    if mach == eff_ctx.own_machine:
                        addr = eff_ctx.normalize_terminal(raw_addr, allow_empty=True) or raw_addr
                    else:
                        addr = f"{mach}/{raw_addr.split('/', 1)[-1]}"
                except Exception:
                    addr = raw_addr
            entry = self._semantic_terminal_entry(term, address=addr)
            prev = next_by_machine[mach].get(addr)
            if prev is None or (entry["state"] == "live" and prev["state"] != "live"):
                next_by_machine[mach][addr] = entry

        with self.activity_lock:
            old_subset = {m: self._terminals_by_machine.get(m, {}) for m in covered}
            changed = old_subset != next_by_machine
            for m, items in next_by_machine.items():
                self._terminals_by_machine[m] = items
            self.has_terminal_snapshot = True
        return changed

    def agent_roles_map(self) -> dict[str, str]:
        """Return slug -> role mapping from the cached agent roster."""
        with self.snapshot_lock:
            entries, _ = self.read_roster_and_sync_revision()
        return {p.slug: p.role for p, _, _ in entries if p.slug and p.role}

    def cached_terminals_locked(self) -> list[dict[str, Any]]:
        """Return shallow copies of all cached terminals (caller holds activity_lock)."""
        out: list[dict[str, Any]] = []
        for by_addr in self._terminals_by_machine.values():
            for entry in by_addr.values():
                out.append(dict(entry))
        return out

    def cached_terminal_index(self) -> TerminalIndex | None:
        """Build a TerminalIndex from cached terminal snapshots, or None if unavailable."""
        return _bd_snapshot.build_terminal_index_from_cache(self)

    def resolve_bd_snapshot_locked(
        self,
        beads: list[dict[str, Any]],
        ready_ids: set[str],
        *,
        bd_ok: bool,
        fetch_gen: int,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        """Commit or fall back BD snapshot state under activity_lock and return effective data."""
        return _bd_snapshot.resolve_bd_snapshot_locked(self, beads, ready_ids, bd_ok=bd_ok, fetch_gen=fetch_gen)

    def json_snapshot_response(
        self,
        request: Any,
        payload: dict[str, Any],
        *,
        headers: dict[str, str],
        cache_key: Any,
        hot: bool = False,
    ) -> Any:
        """Serialize a snapshot payload using the hub's shared gzip response cache."""
        gz_cache = self._hot_snapshot_gz_cache if hot else self._snapshot_gz_cache
        gz_lock = self._hot_snapshot_gz_lock if hot else self._snapshot_gz_lock
        return json_response_maybe_gzip(
            request,
            payload,
            headers=headers,
            gz_cache=gz_cache,
            gz_cache_lock=gz_lock,
            cache_key=cache_key,
        )

    def enrich_runs_effective_permissions(
        self,
        runs: list[dict[str, Any]],
        *,
        terminals: Sequence[Mapping[str, Any]] | None = None,
        entries: Sequence[_AgentEntry] | None = None,
    ) -> list[dict[str, Any]]:
        """Derive missing effective_permissions launch metadata from cached terminal labels or agent profiles."""
        if not runs:
            return runs
        if not any(
            not r.get("harness") or r.get("bypass_permissions") is None or r.get("groups") is None for r in runs
        ):
            return runs

        eff_entries = entries
        if eff_entries is None:
            with self.snapshot_lock:
                eff_entries, _ = self.read_roster_and_sync_revision()
        eff_terminals = terminals
        if eff_terminals is None:
            with self.activity_lock:
                eff_terminals = self.cached_terminals_locked()

        profiles_by_slug = {p.slug: p for p, _, _ in eff_entries}
        by_run_id: dict[str, Mapping[str, Any]] = {}
        by_addr: dict[str, Mapping[str, Any]] = {}
        for term in eff_terminals:
            if not isinstance(term, Mapping):
                continue
            is_live = str(term.get("state") or "").strip().lower() == "live"
            t_labels = term.get("labels")
            if isinstance(t_labels, Mapping):
                trun = str(t_labels.get("team.run") or "").strip()
                if trun:
                    prev = by_run_id.get(trun)
                    if prev is None or (is_live and str(prev.get("state") or "").strip().lower() != "live"):
                        by_run_id[trun] = term
            raw_addr = str(term.get("address") or "").strip()
            if raw_addr:
                norm_addr = raw_addr
                if self.identity_context is not None and not is_canonical_terminal(raw_addr):
                    try:
                        norm_addr = self.identity_context.normalize_terminal(raw_addr, allow_empty=True) or raw_addr
                    except Exception:
                        norm_addr = raw_addr
                prev_addr = by_addr.get(norm_addr)
                if prev_addr is None or (is_live and str(prev_addr.get("state") or "").strip().lower() != "live"):
                    by_addr[norm_addr] = term
                if norm_addr != raw_addr:
                    prev_raw = by_addr.get(raw_addr)
                    if prev_raw is None or (is_live and str(prev_raw.get("state") or "").strip().lower() != "live"):
                        by_addr[raw_addr] = term

        for run in runs:
            if run.get("harness") and run.get("bypass_permissions") is not None and run.get("groups") is not None:
                continue
            rid = str(run.get("id") or "").strip()
            matched_term = by_run_id.get(rid) if rid else None
            if matched_term is None and str(run.get("status") or "") in ("starting", "running"):
                r_term = str(run.get("terminal") or "").strip()
                r_mach = str(run.get("machine") or "").strip()
                if r_term:
                    cand_addr = r_term
                    if self.identity_context is not None and not is_canonical_terminal(r_term):
                        try:
                            cand_addr = (
                                qualify_run_terminal(r_mach, r_term, identity_ctx=self.identity_context) or r_term
                            )
                        except Exception:
                            cand_addr = r_term
                    elif "/" not in r_term and r_mach:
                        cand_addr = f"{r_mach}/{r_term}"
                    cand = by_addr.get(cand_addr) or by_addr.get(r_term)
                    if cand is not None and str(cand.get("state") or "").strip().lower() == "live":
                        c_labels = cand.get("labels")
                        c_run = str(c_labels.get("team.run") or "").strip() if isinstance(c_labels, Mapping) else ""
                        if not c_run or c_run == rid:
                            matched_term = cand
            agent_slug = str(run.get("agent") or "").strip()
            matched_profile = profiles_by_slug.get(agent_slug) if agent_slug else None
            if matched_term is not None or matched_profile is not None:
                run["effective_permissions"] = compute_effective_permissions_for_run(
                    run,
                    terminal=matched_term,
                    profile=matched_profile,
                )
        return runs

    def has_fresh_bd_snapshot(self) -> bool:
        """Return True when cached bd snapshot data is populated and still within TTL."""
        if not self._has_bd_snapshot or self.bd_snapshot_ttl_sec <= 0:
            return False
        return (time.monotonic() - self._last_bd_snapshot_at) < self.bd_snapshot_ttl_sec

    def has_watched_roster_dirs(self) -> bool:
        """Return True when any filesystem roster directory is configured for watching."""
        return self._roster_watcher is not None and self._roster_watcher._backend != "none"

    def fetch_bd_snapshot_raw(self, force: bool = False) -> tuple[list[dict[str, Any]], set[str], bool, int]:
        """Fetch (beads, ready_ids, ok, fetch_gen) outside locks without publishing freshness early."""
        return _bd_snapshot.fetch_bd_snapshot_raw(self, force=force)

    def fetch_bd_snapshot_data(self, force: bool = False) -> tuple[list[dict[str, Any]], set[str], bool]:
        """Fetch (beads, ready_ids, ok) from bd_client outside locks, updating TTL cache atomically."""
        beads, ready_ids, ok, fetch_gen = self.fetch_bd_snapshot_raw(force=force)
        if ok:
            with self.activity_lock:
                if fetch_gen >= int(self._bd_sync_meta.get("committed_gen", 0)):
                    self._last_bd_snapshot = ([dict(b) for b in beads], set(ready_ids))
                    self._last_bd_snapshot_at = time.monotonic()
                    self._has_bd_snapshot = True
                    self._bd_sync_meta["committed_gen"] = fetch_gen
        return beads, ready_ids, ok

    @staticmethod
    def _compute_bd_digest(beads: list[dict[str, Any]], ready_ids: set[str]) -> str:
        return _bd_snapshot.compute_bd_digest(beads, ready_ids)

    def sync_bd_snapshot_and_revision(
        self,
        beads: list[dict[str, Any]],
        ready_ids: set[str],
        *,
        fetch_gen: int | None = None,
    ) -> bool:
        """Atomically publish cached bd snapshot and bump store revision when assignment inputs change."""
        return _bd_snapshot.sync_bd_snapshot_and_revision(self, beads, ready_ids, fetch_gen=fetch_gen)

    def _sync_roster_watcher_locked(self) -> None:
        if self._roster_watcher is None:
            return
        file_sigs: dict[Path, tuple[int, ...]] = {p: sig for p, (sig, _) in self._agent_cache.items()}
        file_sigs.update({p: sig for p, (sig, _) in self._team_cache.items()})
        file_sigs.update({p: sig for p, (sig, _) in self._runbook_cache.items()})
        self._roster_watcher.sync(file_sigs)

    def refresh_roster_cache_locked(self) -> tuple[list[_AgentEntry], dict[str, dict[str, Any]]]:
        """Refresh the cached filesystem roster under snapshot_lock without bumping revision."""
        if self._roster_watcher is not None:
            self._roster_watcher.has_changes()
        entries = _list_agent_entries(self.agents_dir, self._agent_cache)
        file_teams = _load_readonly_file_teams(self.teams_dir, self._team_cache)
        self._last_runbooks = _load_readonly_file_runbooks(
            self.runbooks_dir,
            self._runbook_cache,
            include_builtin=False,
        )
        self._sync_roster_watcher_locked()
        roster = (entries, file_teams)
        self._last_roster = roster
        return roster

    def read_roster_and_sync_revision(self) -> tuple[list[_AgentEntry], dict[str, dict[str, Any]]]:
        """Read roster files under snapshot_lock in O(1) when unchanged, bumping revision on external edits."""
        if (
            self._last_roster is not None
            and self._roster_watcher is not None
            and not self._roster_watcher.has_changes()
        ):
            return self._last_roster
        entries = _list_agent_entries(self.agents_dir, self._agent_cache)
        file_teams = _load_readonly_file_teams(self.teams_dir, self._team_cache)
        file_runbooks = _load_readonly_file_runbooks(
            self.runbooks_dir,
            self._runbook_cache,
            include_builtin=False,
        )
        self._sync_roster_watcher_locked()
        roster = (entries, file_teams)
        if (self._last_roster is not None and roster != self._last_roster) or (
            self._last_runbooks is not None and file_runbooks != self._last_runbooks
        ):
            self.store.bump_revision()
        self._last_roster = roster
        self._last_runbooks = file_runbooks
        return roster

    def merged_teams_list(
        self,
        project: str | None = None,
        *,
        db_teams: list[dict[str, Any]] | None = None,
        file_teams: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        merged = _load_readonly_file_teams(self.teams_dir) if file_teams is None else file_teams.copy()
        for item in self.store.list_teams() if db_teams is None else db_teams:
            merged[item["slug"]] = item
        items = [merged[k] for k in sorted(merged)]
        if project:
            items = [t for t in items if t.get("project") == project]
        return items

    def merged_runbooks_list(
        self,
        project: str | None = None,
        *,
        db_runbooks: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        merged = _load_readonly_file_runbooks(
            self.runbooks_dir,
            self._runbook_cache,
            include_builtin=True,
        )
        for item in self.store.list_runbooks() if db_runbooks is None else db_runbooks:
            merged[item["slug"]] = item
        items = [merged[k] for k in sorted(merged)]
        if project:
            items = [r for r in items if r.get("project") == project]
        return items

    def settings_payload(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        if snapshot is not None:
            rt_dict: dict[str, Any] = {}
            for spec in RUNTIME_SETTINGS_SCHEMA:
                if isinstance(spec, JsonObjectSettingSpec):
                    rt_dict[spec.name] = snapshot.get(spec.name, spec.default_value())
                elif isinstance(spec, BoolSettingSpec):
                    rt_dict[spec.name] = bool(snapshot.get(spec.name, spec.default))
                else:
                    rt_dict[spec.name] = snapshot.get(spec.name, spec.default)
            active_runs = snapshot["active_runs"]
            active_temp_runs = snapshot["active_temp_runs"]
        else:
            rt_dict = self.store.read_runtime_settings().to_dict()
            active = self.store.list_active_runs()
            active_runs = len(active)
            active_temp_runs = sum(1 for r in active if r.get("is_temp", True))
        return {
            "hub_machine": self.hub_machine,
            "hub_display_name": self.hub_display_name,
            "identity_version": IDENTITY_VERSION,
            "capabilities": self.capabilities(),
            **rt_dict,
            "active_runs": active_runs,
            "active_temp_runs": active_temp_runs,
            "bd_url": getattr(self.bd_client, "base_url", ""),
            "db_path": str(self.db_path),
        }

    def ensure_build_stamp_revision(self, app_version: str) -> None:
        """Bump store revision if the running hub version or git SHA changed."""
        stamp = f"{app_version}|{self.hub_git_sha}"
        if stamp == self._last_build_stamp:
            return
        prev = self._last_build_stamp
        self._last_build_stamp = stamp
        if prev and not self.store.is_closed:
            self.store.bump_revision()

    def updates_cache_path(self) -> Path:
        return Path(self.db_path).parent / "update-cache.json"

    @staticmethod
    def _normalize_updates(repo: str, raw: Mapping[str, Any] | None) -> dict[str, Any]:
        out = empty_updates_payload(repo)
        if not isinstance(raw, Mapping):
            return out
        for key in ("repo", "checked_at", "releases_etag", "main_etag", "unreleased_changelog", "last_error"):
            if key in raw:
                out[key] = str(raw.get(key) or "")
        if not out["repo"]:
            out["repo"] = repo
        releases = raw.get("releases")
        if isinstance(releases, list):
            out["releases"] = [dict(item) for item in releases if isinstance(item, Mapping)]
        main_obj = raw.get("main")
        if isinstance(main_obj, Mapping):
            main_copy = dict(main_obj)
            commits = main_copy.get("commits")
            if isinstance(commits, list):
                main_copy["commits"] = [dict(c) for c in commits if isinstance(c, Mapping)]
            out["main"] = main_copy
        return out

    @staticmethod
    def _updates_signature(payload: Mapping[str, Any]) -> tuple[str, str, str]:
        releases = payload.get("releases")
        latest_tag = ""
        if isinstance(releases, list) and releases and isinstance(releases[0], Mapping):
            latest_tag = str(releases[0].get("tag_name") or "").strip()
        main_obj = payload.get("main")
        main_sha = str(main_obj.get("sha") or "").strip() if isinstance(main_obj, Mapping) else ""
        last_error = str(payload.get("last_error") or "").strip()
        return latest_tag, main_sha, last_error

    def updates_payload(self) -> dict[str, Any]:
        """Return a thread-safe copy of the cached GitHub updates payload."""
        with self._updates_lock:
            return copy.deepcopy(self._updates_cache)

    def refresh_updates(self, force: bool = False) -> dict[str, Any]:
        """Refresh cached GitHub updates and bump revision when tag, SHA, or error changes."""
        fetcher = self.updates_fetcher or fetch_github_updates
        cache_path = self.updates_cache_path()
        with self._updates_refresh_lock:
            try:
                fetched = fetcher(
                    repo=self.updates_repo,
                    cache_path=cache_path,
                    force=bool(force),
                    interval_hours=self.updates_interval_hours,
                )
                normalized = self._normalize_updates(self.updates_repo, fetched)
            except Exception as exc:
                logger.debug("Updates refresh failed: %s", exc)
                with self._updates_lock:
                    normalized = copy.deepcopy(self._updates_cache)
                normalized["last_error"] = str(exc)

            with self._updates_lock:
                changed = self._updates_signature(normalized) != self._updates_signature(self._updates_cache)
                self._updates_cache = normalized
                result = copy.deepcopy(normalized)
            if changed and not self.store.is_closed:
                self.store.bump_revision()
            return result


__all__ = ["DEFAULT_HUB_FEATURES", "HUB_API_VERSION", "HubContext"]
