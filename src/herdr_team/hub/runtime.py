"""Hub runtime options, dependencies, and background task supervisor."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from herdr_team._config_upgrade import DEFAULT_UPGRADE_REPO
from herdr_team.chains import dispatch_chain_step
from herdr_team.core.stage_labels import NEEDS_HUMAN_LABELS
from herdr_team.core.time import _utc_iso
from herdr_team.hub._reconciler_starting import enrich_reconcile_labels
from herdr_team.hub._retention import run_retention_loop
from herdr_team.hub._runtime_helpers import (
    _emit_reconcile_errors,
    _invoke_reconcile_with_sink,
    _log_background_task_error,
    _log_scheduler_error,
    _renew_claim_loop,
)
from herdr_team.hub._usage_probe import hub_refresh_callbacks
from herdr_team.hub.delivery import (
    deliver_queued_messages_once,
    flush_pending_message_acks,
)
from herdr_team.hub.logging_setup import attach_hub_log_file, detach_hub_logging
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.scheduler import dispatch_webhook_event, run_claimed_automation
from herdr_team.hub.wave import wave_has_pending_work
from herdr_team.hub.webhook_catalog import (
    _DEFAULT_WEBHOOK_ADMISSION_LIMIT,
    _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC,
    _DEFAULT_WEBHOOK_REPLAY_TTL_SEC,
)
from herdr_team.identity import IdentityContext
from herdr_team.merge_queue import process_next_merge_queue_item

logger = logging.getLogger("herdr_team.hub_server")

if TYPE_CHECKING:
    from herdr_team.hub.context import HubContext


@dataclass(frozen=True)
class HubOptions:
    """Configuration options controlling hub identity, limits, and loop cadence."""

    max_concurrent_runs: int = 8
    webhook_replay_ttl_sec: float = _DEFAULT_WEBHOOK_REPLAY_TTL_SEC
    webhook_admission_limit: int = _DEFAULT_WEBHOOK_ADMISSION_LIMIT
    webhook_admission_window_sec: float = _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC
    hub_machine: str = "local"
    hub_display_name: str = ""
    identity_context: IdentityContext | None = None
    discover_identity: bool = False
    strict_identity: bool | None = None
    advertise_identity_capability: bool = False
    agents_dir: str | Path | None = None
    teams_dir: str | Path | None = None
    runbooks_dir: str | Path | None = None
    start_scheduler: bool = True
    reconcile_interval_sec: float = 30.0
    delivery_interval_sec: float = 5.0
    sse_heartbeat_sec: float = 15.0
    hub_git_sha: str = ""
    updates_repo: str = DEFAULT_UPGRADE_REPO
    updates_interval_hours: int = 6
    updates_auto_check: bool = True
    log_file: str | Path | None = None
    log_level: str = "INFO"
    slow_request_ms: float = 2000.0


@dataclass
class HubDeps:
    """Injectable external clients, runners, clocks, and loop hooks for team-hub."""

    bd_client: Any = None
    hc_runner: Callable[[list[str]], Any] | None = None
    hc_sender: Callable[[str, str], Any] | None = None
    hc_reader: Callable[[str], str] | None = None
    hc_interrupter: Callable[[str], Any] | None = None
    cmd_runner: Any = None
    merge_runner: Callable[..., dict[str, Any]] | None = None
    team_cli_runner: Callable[[list[str]], Any] | None = None
    automation_runner: Callable[[dict[str, Any]], Any] | None = None
    now_ts: datetime | None = None
    reconcile_fn: Callable[..., dict[str, Any]] | None = None
    deliver_fn: Callable[..., dict[str, Any]] | None = None
    flush_acks_fn: Callable[..., Any] | None = None
    updates_fetcher: Callable[..., dict[str, Any]] | None = None


_OPTION_FIELDS = frozenset(f.name for f in fields(HubOptions))
_DEP_FIELDS = frozenset(f.name for f in fields(HubDeps))


def resolve_hub_options_and_deps(
    options: HubOptions | None,
    deps: HubDeps | None,
    kwargs: dict[str, Any],
) -> tuple[HubOptions, HubDeps]:
    """Merge optional HubOptions/HubDeps with legacy create_app keyword arguments."""
    opt_updates: dict[str, Any] = {}
    dep_updates: dict[str, Any] = {}
    for key, val in kwargs.items():
        if key in _OPTION_FIELDS:
            opt_updates[key] = val
        elif key in _DEP_FIELDS:
            dep_updates[key] = val
        else:
            raise TypeError(f"create_app() got an unexpected keyword argument {key!r}")

    eff_options = options or HubOptions()
    if opt_updates:
        eff_options = replace(eff_options, **opt_updates)
    eff_deps = deps or HubDeps()
    if dep_updates:
        eff_deps = replace(eff_deps, **dep_updates)
    return eff_options, eff_deps


_AUTOMATION_CLAIM_LEASE_SEC = 300.0
_AUTOMATION_CLAIM_HEARTBEAT_SEC = 60.0


def _invoke_deliver(deliver_fn: Callable[..., Any], ctx: HubContext, snapshot: dict[str, Any], *, id_ctx: Any) -> Any:
    prep_fn, ack_fn = hub_refresh_callbacks(ctx)
    kw: dict[str, Any] = {
        "hc_sender": ctx.hc_sender,
        "hub_machine": ctx.hub_machine,
        "identity_ctx": id_ctx,
        "strict_identity": ctx.strict_identity,
        "now_ts": ctx.now_ts,
    }
    if deliver_fn is deliver_queued_messages_once:
        return deliver_fn(ctx.store, snapshot, prepare_refresh_fn=prep_fn, ack_refresh_fn=ack_fn, **kw)
    params = inspect.signature(deliver_fn).parameters
    varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    for name, fn in (("prepare_refresh_fn", prep_fn), ("ack_refresh_fn", ack_fn)):
        if varkw or name in params:
            kw[name] = fn
    return deliver_fn(ctx.store, snapshot, **kw)


class HubSupervisor:
    """Owns background hub loops and tracked async task lifecycles."""

    def __init__(
        self,
        ctx: HubContext,
        *,
        options: HubOptions | None = None,
        deps: HubDeps | None = None,
    ) -> None:
        self.ctx = ctx
        self.options = options or HubOptions()
        self.deps = deps or HubDeps()
        self.stop_event: asyncio.Event | None = None
        self.wave_wake_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wave_recheck_pending: bool = False
        self._scheduler_active: bool = False
        self._stopping: bool = False
        self.poller_task: asyncio.Task[None] | None = None
        self.automation_task: asyncio.Task[None] | None = None
        self.updates_task: asyncio.Task[None] | None = None
        self.retention_task: asyncio.Task[None] | None = None
        self.automation_tasks: set[asyncio.Task[None]] = set()
        self.webhook_tasks: set[asyncio.Task[None]] = set()
        self.chain_tasks: set[asyncio.Task[None]] = set()
        self.question_tasks: set[asyncio.Task[None]] = set()
        self.merge_queue_tasks: dict[str, asyncio.Task[None]] = {}
        self._diag_handlers: list[logging.Handler] = (
            attach_hub_log_file(self.options.log_file, log_level=self.options.log_level)
            if self.options.log_file is not None
            else []
        )

    @property
    def is_stopping(self) -> bool:
        return (
            self._stopping or self.ctx.is_shutting_down() or (self.stop_event is not None and self.stop_event.is_set())
        )

    def wake_waves(self) -> None:
        """Schedule a wave automation re-evaluation on the running event loop."""
        self._wave_recheck_pending = True
        loop = self._loop
        wake_event = self.wave_wake_event
        if loop is not None and wake_event is not None:
            try:
                loop.call_soon_threadsafe(wake_event.set)
            except RuntimeError:
                pass

    def spawn_webhook(self, eid: str) -> asyncio.Task[None] | None:
        """Spawn a tracked background task to dispatch a webhook event."""
        if self.is_stopping:
            return None
        ctx = self.ctx

        async def _run_one() -> None:
            try:
                await asyncio.to_thread(
                    dispatch_webhook_event,
                    ctx.store,
                    eid,
                    hc_runner=ctx.hc_runner,
                    hc_sender=ctx.hc_sender,
                    team_cli_runner=ctx.team_cli_runner,
                    hub_machine=ctx.hub_machine,
                    identity_ctx=ctx.identity_context,
                    identity_resolver=(
                        (lambda: ctx.refresh_identity_bindings(force=True)) if ctx.strict_identity else None
                    ),
                    bd_client=ctx.bd_client,
                )
            except Exception as exc:
                _log_background_task_error("webhook dispatch", eid, exc)

        bg = asyncio.create_task(_run_one())
        self.webhook_tasks.add(bg)
        bg.add_done_callback(self.webhook_tasks.discard)
        return bg

    def spawn_chain(self, cr_id: str, step_ctx: dict[str, Any]) -> asyncio.Task[None] | None:
        """Spawn a tracked background task to advance a workflow chain step."""
        if self.is_stopping:
            return None
        ctx = self.ctx

        async def _run_one() -> None:
            try:
                cr = await asyncio.to_thread(ctx.store.get_chain_run, cr_id)
                if cr is None or cr.get("status") != "running":
                    return
                exp_step = step_ctx.get("expected_step_id")
                exp_hops = step_ctx.get("expected_hops")
                if exp_step is not None and str(cr.get("current_step_id") or "") != str(exp_step):
                    return
                if exp_hops is not None and int(cr.get("hops") or 0) != int(exp_hops):
                    return
                id_ctx = (
                    await asyncio.to_thread(ctx.refresh_identity_bindings)
                    if ctx.strict_identity
                    else ctx.identity_context
                )
                await asyncio.to_thread(
                    dispatch_chain_step,
                    ctx.store,
                    step_ctx["chain"],
                    cr,
                    step_ctx["step"],
                    outcome=str(step_ctx.get("outcome") or ""),
                    prev_step=str(step_ctx.get("prev_step") or ""),
                    verdict=str(step_ctx.get("verdict") or ""),
                    expected_step_id=(None if exp_step is None else str(exp_step)),
                    expected_hops=(None if exp_hops is None else int(exp_hops)),
                    hc_runner=ctx.hc_runner,
                    hc_sender=ctx.hc_sender,
                    team_cli_runner=ctx.team_cli_runner,
                    hub_machine=ctx.hub_machine,
                    identity_ctx=id_ctx,
                    bd_client=ctx.bd_client,
                )
            except Exception as exc:
                _log_background_task_error("chain step dispatch", cr_id, exc)

        bg = asyncio.create_task(_run_one())
        self.chain_tasks.add(bg)
        bg.add_done_callback(self.chain_tasks.discard)
        return bg

    def spawn_question_answer_followup(
        self,
        qid: str,
        *,
        bead_id: str = "",
        answer: str = "",
        sync_bd: bool = False,
        deliver: bool = False,
    ) -> asyncio.Task[None] | None:
        """Spawn a tracked background task to sync bd and/or deliver queued answer replies."""
        if self.is_stopping or (not sync_bd and not deliver):
            return None
        ctx = self.ctx

        async def _run_followup() -> None:
            try:
                if sync_bd and ctx.bd_client is not None and bead_id:

                    def _sync_bd() -> None:
                        if callable(getattr(ctx.bd_client, "add_comment", None)):
                            try:
                                ctx.bd_client.add_comment(bead_id, f"[Answer {qid}] {answer}")
                            except Exception as exc:
                                logger.warning("Background answer comment failed for %s on %s: %s", qid, bead_id, exc)
                        if callable(getattr(ctx.bd_client, "update_issue", None)):
                            try:
                                ctx.bd_client.update_issue(
                                    bead_id,
                                    remove_labels=list(NEEDS_HUMAN_LABELS),
                                )
                                return
                            except Exception as exc:
                                logger.debug("Background remove_labels failed for %s: %s", bead_id, exc)
                        if callable(getattr(ctx.bd_client, "remove_label", None)):
                            for lbl in NEEDS_HUMAN_LABELS:
                                try:
                                    ctx.bd_client.remove_label(bead_id, lbl)
                                except Exception:
                                    pass

                    await asyncio.to_thread(_sync_bd)

                if deliver and not self.is_stopping:

                    def _deliver_now() -> None:
                        if not ctx.store.has_queued_delivery_targets():
                            return
                        snapshot, id_ctx = ctx.poll_terminal_snapshot()
                        deliver_fn = self.deps.deliver_fn or deliver_queued_messages_once
                        _invoke_deliver(deliver_fn, ctx, snapshot, id_ctx=id_ctx)

                    await asyncio.to_thread(_deliver_now)
            except Exception as exc:
                _log_background_task_error("question answer followup", qid, exc)

        bg = asyncio.create_task(_run_followup())
        self.question_tasks.add(bg)
        bg.add_done_callback(self.question_tasks.discard)
        return bg

    def spawn_merge_queue(self, repo_key: str) -> asyncio.Task[None] | None:
        """Spawn or reuse a per-repo serialized merge queue worker when scheduler is active."""
        clean_key = (repo_key or "").strip()
        if not clean_key or not self._scheduler_active or self.is_stopping:
            return None
        existing = self.merge_queue_tasks.get(clean_key)
        if existing is not None and not existing.done():
            return existing
        ctx = self.ctx

        async def _drain_repo() -> None:
            try:
                while not self.is_stopping:
                    id_ctx = (
                        await asyncio.to_thread(ctx.refresh_identity_bindings)
                        if ctx.strict_identity
                        else ctx.identity_context
                    )
                    status, _ = await asyncio.to_thread(
                        process_next_merge_queue_item,
                        ctx.store,
                        repo_key=clean_key,
                        hc_runner=ctx.hc_runner,
                        hc_sender=ctx.hc_sender,
                        cmd_runner=ctx.cmd_runner,
                        hub_machine=ctx.hub_machine,
                        identity_ctx=id_ctx,
                        bd_client=ctx.bd_client,
                    )
                    if status != "ok":
                        break
            except Exception as exc:
                _log_background_task_error("merge queue worker", clean_key, exc)
            finally:
                if self.merge_queue_tasks.get(clean_key) is asyncio.current_task():
                    self.merge_queue_tasks.pop(clean_key, None)
                if not self.is_stopping and self._scheduler_active:
                    try:
                        if clean_key in await asyncio.to_thread(ctx.store.list_ready_merge_repo_keys):
                            self.spawn_merge_queue(clean_key)
                    except Exception as exc:
                        logger.debug("Merge queue recheck failed for %s: %s", clean_key, exc)

        bg = asyncio.create_task(_drain_repo())
        self.merge_queue_tasks[clean_key] = bg
        return bg

    def spawn_automation(
        self,
        payload: dict[str, Any],
        *,
        id_ctx: IdentityContext | None = None,
    ) -> asyncio.Task[None] | None:
        """Spawn a tracked background task to execute one claimed automation run."""
        if self.is_stopping:
            return None
        ctx = self.ctx
        auto = payload["automation"]
        ar = payload["automation_run"]
        claim_token = payload["claim_token"]
        eff_ctx = id_ctx if id_ctx is not None else ctx.identity_context

        async def _run_one() -> None:
            hb_task = asyncio.create_task(
                _renew_claim_loop(
                    ctx.store,
                    str(auto["id"]),
                    claim_token,
                    interval_sec=_AUTOMATION_CLAIM_HEARTBEAT_SEC,
                    lease_sec=_AUTOMATION_CLAIM_LEASE_SEC,
                )
            )
            try:
                await asyncio.to_thread(
                    run_claimed_automation,
                    ctx.store,
                    auto,
                    ar=ar,
                    claim_token=claim_token,
                    automation_runner=ctx.automation_runner,
                    bd_client=ctx.bd_client,
                    hc_runner=ctx.hc_runner,
                    cmd_runner=ctx.cmd_runner,
                    hc_sender=ctx.hc_sender,
                    team_cli_runner=ctx.team_cli_runner,
                    hub_machine=ctx.hub_machine,
                    identity_ctx=eff_ctx,
                    merge_runner=ctx.merge_runner,
                    wave_seen_state=ctx.wave_seen_state,
                )
            except Exception as exc:
                _log_background_task_error("automation", str(auto.get("id") or ""), exc)
            finally:
                hb_task.cancel()
                try:
                    await hb_task
                except (asyncio.CancelledError, Exception):
                    pass
                if (
                    auto.get("kind") == "wave"
                    and self._wave_recheck_pending
                    and not self.is_stopping
                    and self.wave_wake_event is not None
                ):
                    self.wave_wake_event.set()

        bg = asyncio.create_task(_run_one())
        self.automation_tasks.add(bg)
        bg.add_done_callback(self.automation_tasks.discard)
        return bg

    async def _terminal_poller_loop(self) -> None:
        ctx = self.ctx
        stop_event = self.stop_event
        assert stop_event is not None
        flush_acks_fn = self.deps.flush_acks_fn or flush_pending_message_acks
        reconcile_fn = self.deps.reconcile_fn or reconcile_once
        deliver_fn = self.deps.deliver_fn or deliver_queued_messages_once

        loop = asyncio.get_running_loop()
        reconcile_period = max(0.005, float(self.options.reconcile_interval_sec))
        delivery_period = max(0.005, float(self.options.delivery_interval_sec))
        base = loop.time()
        next_reconcile_at = base + reconcile_period
        next_delivery_at = base + delivery_period

        while not stop_event.is_set():
            now = loop.time()
            wait_sec = max(0.0, min(next_reconcile_at, next_delivery_at) - now)
            if wait_sec > 0.0:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=wait_sec)
                    break
                except TimeoutError:
                    pass
            if stop_event.is_set():
                break

            tick_now = loop.time()
            reconcile_due = tick_now >= next_reconcile_at
            delivery_due = tick_now >= next_delivery_at

            try:
                need_delivery = False
                if delivery_due:
                    try:
                        if await asyncio.to_thread(ctx.store.has_delivery_work):
                            await asyncio.to_thread(
                                flush_acks_fn,
                                ctx.store,
                                local_machine=ctx.hub_machine,
                            )
                            await asyncio.to_thread(ctx.store.reclaim_expired_message_leases)
                            need_delivery = await asyncio.to_thread(ctx.store.has_queued_delivery_targets)
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_delivery_precheck_error", "delivery", "Scheduler delivery precheck failed", exc
                        )

                snapshot: dict[str, Any] | None = None
                id_ctx: IdentityContext | None = None
                if reconcile_due or need_delivery:
                    try:
                        snapshot, id_ctx = await asyncio.to_thread(ctx.poll_terminal_snapshot)
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_snapshot_poll_error", "hc", "Scheduler terminal snapshot poll failed", exc
                        )

                if reconcile_due and snapshot is not None:
                    try:
                        await asyncio.to_thread(ctx.refresh_activity_cache, snapshot)
                        try:
                            await asyncio.to_thread(ctx.refresh_usage_cache, snapshot)
                        except Exception as exc:
                            _log_scheduler_error(
                                "scheduler_usage_probe_error", "usage", "Scheduler usage probe failed", exc
                            )
                        activity_snap = ctx.activity_snapshot()
                        enriched = await asyncio.to_thread(
                            enrich_reconcile_labels, ctx.store, snapshot, ctx.hc_runner, identity_ctx=id_ctx
                        )
                        if await asyncio.to_thread(ctx.record_terminal_snapshot, enriched, identity_ctx=id_ctx):
                            await asyncio.to_thread(ctx.store.bump_revision)
                        agent_roles = await asyncio.to_thread(ctx.agent_roles_map)
                        pending_chains: list[tuple[str, dict[str, Any]]] = []
                        rec_res = await asyncio.to_thread(
                            _invoke_reconcile_with_sink,
                            reconcile_fn,
                            ctx,
                            enriched,
                            id_ctx=id_ctx,
                            activity_snap=activity_snap,
                            agent_roles=agent_roles,
                            pending_chains=pending_chains,
                        )
                        if isinstance(rec_res, Mapping):
                            _emit_reconcile_errors(rec_res.get("errors") or ())
                        for d_cr_id, d_step_ctx in pending_chains:
                            self.spawn_chain(d_cr_id, d_step_ctx)
                        if isinstance(rec_res, Mapping) and (
                            rec_res.get("exited_unreported")
                            or rec_res.get("healed_runs")
                            or rec_res.get("leases_released")
                        ):
                            ctx.notify_wave_event()
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_reconcile_error", "reconciler", "Scheduler reconcile loop failed", exc
                        )
                elif need_delivery and snapshot is not None:
                    try:
                        if await asyncio.to_thread(ctx.record_terminal_snapshot, snapshot, identity_ctx=id_ctx):
                            await asyncio.to_thread(ctx.store.bump_revision)
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_snapshot_cache_error",
                            "snapshot",
                            "Scheduler terminal snapshot cache update failed",
                            exc,
                        )

                if need_delivery and snapshot is not None:
                    try:
                        await asyncio.to_thread(_invoke_deliver, deliver_fn, ctx, snapshot, id_ctx=id_ctx)
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_delivery_error", "delivery", "Scheduler delivery loop failed", exc
                        )

                if self._scheduler_active:
                    try:
                        for rk in await asyncio.to_thread(ctx.store.list_ready_merge_repo_keys):
                            self.spawn_merge_queue(rk)
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_merge_queue_error", "merge_queue", "Scheduler merge queue check failed", exc
                        )
            finally:
                done_now = loop.time()
                if reconcile_due:
                    while next_reconcile_at <= done_now:
                        next_reconcile_at += reconcile_period
                if delivery_due:
                    while next_delivery_at <= done_now:
                        next_delivery_at += delivery_period

    async def _automation_loop(self) -> None:
        ctx = self.ctx
        stop_event = self.stop_event
        wake_event = self.wave_wake_event
        assert stop_event is not None and wake_event is not None

        while not stop_event.is_set():
            stop_wait = asyncio.create_task(stop_event.wait())
            wake_wait = asyncio.create_task(wake_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {stop_wait, wake_wait},
                    timeout=self.options.reconcile_interval_sec,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                for task in pending:
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                if stop_event.is_set():
                    break
                if wake_wait in done:
                    wake_event.clear()
            except asyncio.CancelledError:
                stop_wait.cancel()
                wake_wait.cancel()
                raise

            self._wave_recheck_pending = False
            try:
                limit = max(1, (await asyncio.to_thread(ctx.store.read_runtime_settings)).max_concurrent_runs)
                available = limit - len(self.automation_tasks)
                if available <= 0:
                    continue
                now_iso = _utc_iso()
                due_sched = await asyncio.to_thread(ctx.store.list_due_automations, now_iso)
                candidates: list[tuple[dict[str, Any], str]] = []
                seen_ids: set[str] = set()
                for auto in due_sched:
                    aid = str(auto["id"])
                    if auto.get("kind") == "wave" and ctx.automation_runner is None:
                        continue
                    seen_ids.add(aid)
                    candidates.append((auto, "schedule"))

                if ctx.bd_client is not None:
                    waves = await asyncio.to_thread(ctx.store.list_enabled_wave_automations, now_iso)
                    for wave_auto in waves:
                        aid = str(wave_auto["id"])
                        if aid in seen_ids:
                            continue
                        if ctx.automation_runner is not None:
                            seen_ids.add(aid)
                            candidates.append((wave_auto, "wave"))
                            continue
                        try:
                            has_work = await asyncio.to_thread(
                                wave_has_pending_work,
                                ctx.store,
                                wave_auto,
                                bd_client=ctx.bd_client,
                                seen_state=ctx.wave_seen_state,
                            )
                        except Exception as exc:
                            _log_scheduler_error("wave_precheck_error", aid, f"Wave precheck {aid} failed", exc)
                            continue
                        if has_work:
                            seen_ids.add(aid)
                            candidates.append((wave_auto, "wave"))

                tick_id_ctx = ctx.identity_context
                if candidates and ctx.strict_identity:
                    tick_id_ctx = await asyncio.to_thread(ctx.refresh_identity_bindings)
                for auto, trig_source in candidates:
                    if available <= 0 or stop_event.is_set():
                        break
                    try:
                        status, payload = await asyncio.to_thread(
                            ctx.store.claim_automation_run, str(auto["id"]), trigger_source=trig_source
                        )
                    except Exception as exc:
                        _log_scheduler_error(
                            "scheduler_automation_claim_error",
                            str(auto.get("id") or ""),
                            f"Scheduler claim failed for automation {auto.get('id')}",
                            exc,
                        )
                        continue
                    if status == "ok" and payload is not None:
                        self.spawn_automation(payload, id_ctx=tick_id_ctx)
                        available -= 1
            except Exception as exc:
                _log_scheduler_error(
                    "scheduler_automation_loop_error", "automation", "Scheduler automation loop failed", exc
                )

    async def _updates_loop(self) -> None:
        stop_event = self.stop_event
        assert stop_event is not None
        period_sec = max(60.0, float(self.options.updates_interval_hours) * 3600.0)
        delay_sec = 15.0
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay_sec)
                break
            except TimeoutError:
                pass
            if stop_event.is_set():
                break
            try:
                await asyncio.to_thread(self.ctx.refresh_updates, force=False)
            except Exception as exc:
                _log_scheduler_error("scheduler_updates_error", "updates", "Scheduler updates check failed", exc)
            delay_sec = period_sec

    async def startup(self) -> None:
        """Recover orphaned tasks and start background scheduler loops when enabled."""
        self._loop = asyncio.get_running_loop()
        self.stop_event = asyncio.Event()
        self.wave_wake_event = asyncio.Event()
        self._wave_recheck_pending = False
        self._stopping = False

        try:
            interrupted_webhooks, orphaned_webhooks = await asyncio.to_thread(
                self.ctx.store.recover_orphaned_webhook_events
            )
            if interrupted_webhooks:
                logger.warning(
                    "Recovered %d orphaned dispatching webhook event(s) as failed on startup",
                    len(interrupted_webhooks),
                )
            for ev in orphaned_webhooks:
                self.spawn_webhook(str(ev["id"]))
        except Exception:
            logger.exception("Failed to recover orphaned webhook events on startup")

        try:
            recovered_merges = await asyncio.to_thread(self.ctx.store.recover_orphaned_merge_queue_items)
            if recovered_merges:
                logger.warning(
                    "Recovered %d orphaned processing merge_queue item(s) back to queued on startup",
                    len(recovered_merges),
                )
        except Exception:
            logger.exception("Failed to recover orphaned merge_queue items on startup")

        if self.options.start_scheduler:
            self._scheduler_active = True
            try:
                for rk in await asyncio.to_thread(self.ctx.store.list_ready_merge_repo_keys):
                    self.spawn_merge_queue(rk)
            except Exception:
                logger.exception("Failed to start merge queue workers on startup")
            self.poller_task = asyncio.create_task(self._terminal_poller_loop())
            self.automation_task = asyncio.create_task(self._automation_loop())
            if self.options.updates_auto_check:
                self.updates_task = asyncio.create_task(self._updates_loop())
            self.retention_task = asyncio.create_task(run_retention_loop(self.ctx, stop_event=self.stop_event))

    async def shutdown(self) -> None:
        """Signal shutdown, cancel and await all tracked tasks, and close context/store."""
        self._stopping = True
        self._scheduler_active = False
        if self.stop_event is not None:
            self.stop_event.set()
        self.ctx.mark_shutting_down()
        self.ctx.store.notify_revision_listeners()

        updates_task = self.updates_task
        bg_tasks: list[asyncio.Task[None] | None] = [
            self.poller_task,
            self.automation_task,
            self.retention_task,
            *list(self.automation_tasks),
            *list(self.webhook_tasks),
            *list(self.chain_tasks),
            *list(self.question_tasks),
            *list(self.merge_queue_tasks.values()),
        ]
        if updates_task is not None:
            updates_task.cancel()
        for bg_task in bg_tasks:
            if bg_task is not None:
                bg_task.cancel()
        for bg_task in bg_tasks:
            if bg_task is not None:
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass
        if updates_task is not None:
            try:
                await asyncio.wait_for(updates_task, timeout=1.5)
            except (asyncio.CancelledError, TimeoutError):
                pass
        self.poller_task = None
        self.automation_task = None
        self.updates_task = None
        self.retention_task = None
        self.ctx.close()
        self.ctx.store.close()
        if self._diag_handlers:
            detach_hub_logging(self._diag_handlers)
            self._diag_handlers = []
