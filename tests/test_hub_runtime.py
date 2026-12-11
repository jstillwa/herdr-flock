"""Unit tests for HubOptions, HubDeps, and HubSupervisor task lifecycle."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import herdr_team.hub.runtime as runtime_mod
from herdr_team.hub.app import create_app
from herdr_team.hub.context import HubContext
from herdr_team.hub.runtime import HubDeps, HubOptions, HubSupervisor, resolve_hub_options_and_deps

HUB_TOKEN = "runtime-test-token-1234"


def test_resolve_hub_options_and_deps_and_create_app_contract(tmp_path: Path) -> None:
    opts = HubOptions(max_concurrent_runs=4, start_scheduler=False, hub_machine="core:box-1")
    deps = HubDeps(hc_runner=lambda _args: {"terminals": [], "machines": []})
    merged_opts, merged_deps = resolve_hub_options_and_deps(
        opts,
        deps,
        {"reconcile_interval_sec": 12.5, "hc_sender": lambda _a, _b: True},
    )
    assert merged_opts.max_concurrent_runs == 4
    assert merged_opts.start_scheduler is False
    assert merged_opts.reconcile_interval_sec == 12.5
    assert merged_deps.hc_runner is deps.hc_runner
    assert merged_deps.hc_sender is not None

    with pytest.raises(TypeError, match="unexpected keyword argument 'nonexistent_flag'"):
        resolve_hub_options_and_deps(None, None, {"nonexistent_flag": 1})

    app = create_app(
        db_path=tmp_path / "opts.db",
        hub_token=HUB_TOKEN,
        options=opts,
        deps=deps,
    )
    try:
        ctx = app.state.ctx
        assert isinstance(ctx.supervisor, HubSupervisor)
        assert app.state.supervisor is ctx.supervisor
        assert ctx.supervisor.options.max_concurrent_runs == 4
        assert ctx.supervisor.options.start_scheduler is False
        assert ctx.hub_machine == "core:box-1"

        # Legacy late-bound callback slots and duplicate fallback sets are gone from HubContext.
        for removed in (
            "_fallback_webhook_tasks",
            "_fallback_chain_tasks",
            "webhook_dispatcher",
            "chain_dispatcher",
            "wave_wake_callback",
            "merge_queue_dispatcher",
        ):
            assert not hasattr(ctx, removed), f"HubContext still exposes {removed}"
    finally:
        app.state.store.close()


def test_supervisor_webhook_chain_and_automation_task_tracking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(
        db_path=tmp_path / "tasks.db",
        hub_token=HUB_TOKEN,
        options=HubOptions(start_scheduler=False, hub_machine="dev-box"),
        deps=HubDeps(hc_runner=lambda _args: {"terminals": [], "machines": []}),
    )
    ctx: HubContext = app.state.ctx
    sup = ctx.supervisor
    assert sup is not None

    entered = threading.Event()
    release = threading.Event()
    webhook_calls: list[str] = []
    chain_calls: list[str] = []
    auto_calls: list[str] = []

    def fake_dispatch_webhook(_store: Any, eid: str, **_kwargs: Any) -> dict[str, Any]:
        webhook_calls.append(eid)
        entered.set()
        release.wait(timeout=2.0)
        return {"id": eid, "status": "dispatched"}

    def fake_dispatch_chain(_store: Any, _chain: Any, cr: dict[str, Any], _step: Any, **_kwargs: Any) -> None:
        chain_calls.append(str(cr["id"]))

    def fake_run_auto(_store: Any, auto: dict[str, Any], **_kwargs: Any) -> None:
        auto_calls.append(str(auto["id"]))

    monkeypatch.setattr(runtime_mod, "dispatch_webhook_event", fake_dispatch_webhook)
    monkeypatch.setattr(runtime_mod, "dispatch_chain_step", fake_dispatch_chain)
    monkeypatch.setattr(runtime_mod, "run_claimed_automation", fake_run_auto)
    monkeypatch.setattr(ctx.store, "get_chain_run", lambda cr_id: {"id": cr_id, "status": "running"})

    async def _exercise() -> None:
        # 1) Pre-startup webhook dispatch via HubContext routes through supervisor and tracks task.
        ctx.dispatch_webhook_async("ev-1")
        assert len(sup.webhook_tasks) == 1
        assert await asyncio.to_thread(entered.wait, 2.0)
        release.set()
        await asyncio.gather(*list(sup.webhook_tasks))
        await asyncio.sleep(0)
        assert len(sup.webhook_tasks) == 0
        assert webhook_calls == ["ev-1"]

        # 2) Chain dispatch tracks and discards on completion.
        ctx.dispatch_chain_async("cr-1", {"chain": {"id": "c1"}, "step": {"id": "s1"}})
        assert len(sup.chain_tasks) == 1
        await asyncio.gather(*list(sup.chain_tasks))
        await asyncio.sleep(0)
        assert len(sup.chain_tasks) == 0
        assert chain_calls == ["cr-1"]

        # 3) Merge queue dispatch is gated off when scheduler is inactive.
        ctx.dispatch_merge_queue_async("repo-a")
        assert sup.merge_queue_tasks == {}

        # 4) Wave automation wakes wave_wake_event if recheck was flagged mid-run.
        sup.wave_wake_event = asyncio.Event()
        sup.stop_event = asyncio.Event()
        ctx.notify_wave_event()
        assert sup._wave_recheck_pending is True
        sup.wave_wake_event.clear()

        auto_task = sup.spawn_automation(
            {
                "automation": {"id": "auto-w1", "kind": "wave"},
                "automation_run": {"id": "ar-1"},
                "claim_token": "tok-1",
            }
        )
        assert auto_task is not None
        assert auto_task in sup.automation_tasks
        await auto_task
        await asyncio.sleep(0)
        assert len(sup.automation_tasks) == 0
        assert auto_calls == ["auto-w1"]
        assert sup.wave_wake_event.is_set()

        await sup.shutdown()
        assert sup.spawn_webhook("ev-after") is None
        assert sup.spawn_chain("cr-after", {"chain": {}, "step": {}}) is None
        assert sup.spawn_automation({"automation": {"id": "a"}, "automation_run": {}, "claim_token": "t"}) is None

    asyncio.run(_exercise())


def test_supervisor_merge_queue_dedup_and_recheck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(
        db_path=tmp_path / "mq.db",
        hub_token=HUB_TOKEN,
        options=HubOptions(start_scheduler=True, reconcile_interval_sec=60.0, delivery_interval_sec=60.0),
        deps=HubDeps(hc_runner=lambda _args: {"terminals": [], "machines": []}),
    )
    ctx: HubContext = app.state.ctx
    sup = ctx.supervisor
    assert sup is not None

    first_entered = threading.Event()
    first_release = threading.Event()
    calls: list[str] = []
    ready_once = True

    def fake_process_next(_store: Any, *, repo_key: str | None = None, **_kwargs: Any) -> tuple[str, None]:
        nonlocal ready_once
        calls.append(str(repo_key))
        if len(calls) == 1:
            first_entered.set()
            first_release.wait(timeout=2.0)
            return "ok", None
        if len(calls) == 2:
            return "empty", None
        ready_once = False
        return "empty", None

    def fake_ready_repos() -> list[str]:
        return ["repo-1"] if ready_once and len(calls) == 2 else []

    monkeypatch.setattr(runtime_mod, "process_next_merge_queue_item", fake_process_next)
    monkeypatch.setattr(ctx.store, "list_ready_merge_repo_keys", fake_ready_repos)

    async def _exercise() -> None:
        await sup.startup()
        try:
            t1 = sup.spawn_merge_queue("repo-1")
            t2 = sup.spawn_merge_queue("repo-1")
            assert t1 is not None and t2 is t1
            assert set(sup.merge_queue_tasks) == {"repo-1"}

            assert await asyncio.to_thread(first_entered.wait, 2.0)
            first_release.set()

            # Wait for initial worker + recheck-triggered worker to drain and clear map.
            deadline = time.monotonic() + 3.0
            while (sup.merge_queue_tasks or len(calls) < 3) and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(calls) == 3
            assert sup.merge_queue_tasks == {}
        finally:
            await sup.shutdown()

    asyncio.run(_exercise())


def test_supervisor_startup_and_shutdown_order_and_inflight_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(
        db_path=tmp_path / "order.db",
        hub_token=HUB_TOKEN,
        options=HubOptions(start_scheduler=True, reconcile_interval_sec=60.0, delivery_interval_sec=60.0),
        deps=HubDeps(hc_runner=lambda _args: {"terminals": [], "machines": []}),
    )
    ctx: HubContext = app.state.ctx
    sup = ctx.supervisor
    assert sup is not None

    events: list[str] = []

    orig_recover_wh = ctx.store.recover_orphaned_webhook_events
    orig_recover_mq = ctx.store.recover_orphaned_merge_queue_items
    orig_ready_mq = ctx.store.list_ready_merge_repo_keys
    orig_notify_rev = ctx.store.notify_revision_listeners
    orig_ctx_close = ctx.close
    orig_store_close = ctx.store.close

    def rec_wh() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        events.append("recover_webhooks")
        orig_recover_wh()
        return [], [{"id": "orphan-wh-1"}]

    def rec_mq() -> list[dict[str, Any]]:
        events.append("recover_merges")
        return orig_recover_mq()

    def ready_mq() -> list[str]:
        events.append("ready_merges")
        orig_ready_mq()
        return ["repo-startup"]

    def track_notify() -> None:
        events.append("notify_revision_listeners")
        orig_notify_rev()

    def track_ctx_close() -> None:
        events.append("ctx_close")
        orig_ctx_close()

    def track_store_close() -> None:
        events.append("store_close")
        orig_store_close()

    wh_started = threading.Event()
    wh_release = threading.Event()

    def slow_webhook(_store: Any, eid: str, **_kwargs: Any) -> dict[str, Any]:
        events.append(f"webhook:{eid}")
        wh_started.set()
        wh_release.wait(timeout=2.0)
        return {"id": eid, "status": "dispatched"}

    monkeypatch.setattr(ctx.store, "recover_orphaned_webhook_events", rec_wh)
    monkeypatch.setattr(ctx.store, "recover_orphaned_merge_queue_items", rec_mq)
    monkeypatch.setattr(ctx.store, "list_ready_merge_repo_keys", ready_mq)
    monkeypatch.setattr(ctx.store, "notify_revision_listeners", track_notify)
    monkeypatch.setattr(ctx, "close", track_ctx_close)
    monkeypatch.setattr(ctx.store, "close", track_store_close)
    monkeypatch.setattr(runtime_mod, "dispatch_webhook_event", slow_webhook)
    monkeypatch.setattr(runtime_mod, "process_next_merge_queue_item", lambda *_a, **_kw: ("empty", None))

    async def _exercise() -> None:
        await sup.startup()
        try:
            assert events.index("recover_webhooks") < events.index("recover_merges") < events.index("ready_merges")
            assert events.index("recover_webhooks") < events.index("webhook:orphan-wh-1")
            assert sup.poller_task is not None
            assert sup.automation_task is not None
            assert await asyncio.to_thread(wh_started.wait, 2.0)
        finally:
            await sup.shutdown()

        assert sup.poller_task is None
        assert sup.automation_task is None
        assert sup.stop_event is not None and sup.stop_event.is_set()
        assert ctx.is_shutting_down()
        assert ctx.store.is_closed

        notify_idx = events.index("notify_revision_listeners")
        ctx_close_idx = events.index("ctx_close")
        store_close_idx = events.index("store_close")
        assert notify_idx < ctx_close_idx < store_close_idx

    try:
        asyncio.run(_exercise())
    finally:
        wh_release.set()
