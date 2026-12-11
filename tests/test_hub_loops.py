"""Integration tests for team-hub lifespan scheduler, poller, and delivery loops."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import herdr_team.hub.app as app_mod
from herdr_team.hub.app import create_app
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "test-hub-loops-token-9876"


class _RecordingBeadsClient:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.labels: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        with self._lock:
            self.labels.append((bead_id, label))
        return {"id": bead_id, "label": label}

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        with self._lock:
            self.comments.append((bead_id, text))
        return {"bead_id": bead_id, "text": text}


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 4.0, desc: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {desc} within {timeout:.1f}s")


def _past_iso(seconds: int = 120) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_lifespan_loops_run_reconcile_delivery_and_automations_with_realistic_hc(
    tmp_path: Path,
) -> None:
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        machines=[
            {"id": "worker-core-2", "name": "worker-2", "state": "connected"},
            {"id": "offline-core-3", "name": "offline-3", "state": "disconnected"},
        ],
        terminals=[
            {
                "address": "t1",
                "name": "starting-worker",
                "state": "live",
                "status": "idle",
                "agent": "pi",
                "cwd": str(tmp_path),
                "labels": {},
            },
            {
                "address": "worker-2/t2",
                "name": "remote-worker",
                "state": "live",
                "status": "idle",
                "agent": "pi",
                "cwd": str(tmp_path),
            },
            {
                "address": "t3",
                "name": "exited-worker",
                "state": "finished",
                "status": "exited",
                "exit_code": 1,
                "agent": "pi",
            },
        ],
    )

    bd = _RecordingBeadsClient()
    delivered_lock = threading.Lock()
    delivered: list[tuple[str, str]] = []
    auto_lock = threading.Lock()
    auto_invocations: list[str] = []

    def hc_sender(addr: str, body: str) -> bool:
        with delivered_lock:
            delivered.append((addr, body))
        return True

    def auto_runner(auto: dict[str, Any]) -> dict[str, Any]:
        with auto_lock:
            auto_invocations.append(str(auto["id"]))
        return {"summary": "loop-ok"}

    app = create_app(
        db_path=tmp_path / "loops.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        hc_sender=hc_sender,
        automation_runner=auto_runner,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=0.02,
        delivery_interval_sec=0.02,
    )
    store = app.state.store

    # 1) Starting run without terminal address yet: adopted via hc ls --label + hc get
    code_s, starting_run = store.create_run_intent(
        bead_id="bd-start-1",
        agent="coder",
        machine="core:hub-core-1",
        repo=str(tmp_path),
    )
    assert code_s == 201
    hc.terminals[0]["labels"] = {"team.run": starting_run["id"]}

    # 2) Running run bound to finished terminal t3: reconciled to exited_unreported
    code_c, crashed_run = store.create_run_intent(
        bead_id="bd-crash-1",
        agent="coder",
        machine="core:hub-core-1",
        terminal="core:hub-core-1/t3",
        repo=str(tmp_path),
    )
    assert code_c == 201
    adopted = store.adopt_starting_run(
        crashed_run["id"],
        terminal="core:hub-core-1/t3",
        updated_at=_past_iso(60),
    )
    assert adopted is not None

    # 3) Queued message addressed to remote canonical terminal on connected worker-2
    queued_msg = store.post_message(
        from_addr="human",
        to_addr="core:worker-core-2/t2",
        body="hello-from-loop",
        status="queued",
    )

    # 4) Due scheduled automation
    auto = store.create_automation(
        name="loop-auto",
        agent="coder",
        prompt="run periodic check",
        machine="core:hub-core-1",
        repo=str(tmp_path),
        interval_sec=60,
        next_run_at=_past_iso(30),
    )

    with TestClient(app) as client:

        def _all_done() -> bool:
            r_start = store.get_run(starting_run["id"])
            r_crash = store.get_run(crashed_run["id"])
            msg = store.get_message(queued_msg["id"])
            runs = store.list_automation_runs(automation_id=auto["id"])
            return (
                r_start is not None
                and r_start["status"] == "running"
                and r_crash is not None
                and r_crash["status"] == "exited_unreported"
                and msg is not None
                and msg["status"] == "delivered"
                and len(runs) >= 1
                and runs[0]["status"] == "succeeded"
            )

        _wait_until(_all_done, desc="poller, reconciler, delivery, and automation loops")

        r_start = store.get_run(starting_run["id"])
        assert r_start is not None
        assert r_start["terminal"] == "core:hub-core-1/t1"

        r_crash = store.get_run(crashed_run["id"])
        assert r_crash is not None
        assert r_crash["exit_code"] == 1
        assert ("bd-crash-1", "stage:failed") in bd.labels

        msg_after = store.get_message(queued_msg["id"])
        assert msg_after is not None
        assert msg_after["to_addr"] == "core:worker-core-2/t2"
        assert msg_after["delivered_at"]
        with delivered_lock:
            assert delivered == [("worker-2/t2", "hello-from-loop")]

        with auto_lock:
            assert auto["id"] in auto_invocations
        auto_runs = store.list_automation_runs(automation_id=auto["id"])
        assert auto_runs[0]["summary"] == "loop-ok"

        # HTTP routes remain responsive and activity cache was populated by poller loop
        headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
        health = client.get("/healthz", headers=headers)
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        act = client.get("/activity", headers=headers)
        assert act.status_code == 200
        assert "core:hub-core-1/t1" in act.json()["items"]

    # Lifespan exit closes store cleanly
    with pytest.raises(sqlite3.ProgrammingError):
        store.list_runs()

    # RealisticHcRunner contract exercised: server status, machine ls, ls --all, ls --label, and get
    subcmds = [tuple(call[1:3]) for call in hc.calls]
    assert ("server", "status") in subcmds
    assert ("machine", "ls") in subcmds
    assert ("ls", "--all") in subcmds
    assert any(call[1] == "ls" and "--label" in call for call in hc.calls)
    assert any(call[1] == "get" for call in hc.calls)


def test_lifespan_loops_survive_exceptions_across_all_phases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        terminals=[
            {
                "address": "t1",
                "name": "worker-1",
                "state": "live",
                "status": "idle",
                "agent": "pi",
                "cwd": str(tmp_path),
            }
        ],
    )

    precheck_failed = threading.Event()
    poll_failed = threading.Event()
    reconcile_failed = threading.Event()
    reconcile_recovered = threading.Event()
    delivery_failed = threading.Event()
    delivery_recovered = threading.Event()
    auto_list_failed = threading.Event()
    auto_claim_failed = threading.Event()
    auto_good_ran = threading.Event()
    auto_exec_failed = threading.Event()

    delivered: list[tuple[str, str]] = []
    precheck_calls = 0
    poll_calls = 0
    reconcile_calls = 0
    deliver_calls = 0

    orig_flush = app_mod.flush_pending_message_acks
    orig_reconcile = app_mod.reconcile_once
    orig_deliver = app_mod.deliver_queued_messages_once

    def flaky_hc_runner(args: list[str]) -> dict[str, Any]:
        nonlocal poll_calls
        if args == ["ls", "--all", "--json"]:
            poll_calls += 1
            if poll_calls == 1:
                poll_failed.set()
                raise RuntimeError("boom-poll-snapshot")
        return hc.hub_runner(args)

    def flaky_flush(*args: Any, **kwargs: Any) -> Any:
        nonlocal precheck_calls
        precheck_calls += 1
        if precheck_calls == 1:
            precheck_failed.set()
            raise RuntimeError("boom-delivery-precheck")
        return orig_flush(*args, **kwargs)

    def flaky_reconcile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal reconcile_calls
        reconcile_calls += 1
        if reconcile_calls == 1:
            reconcile_failed.set()
            raise RuntimeError("boom-reconcile-tick")
        res = orig_reconcile(*args, **kwargs)
        reconcile_recovered.set()
        return res

    def flaky_deliver(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal deliver_calls
        deliver_calls += 1
        if deliver_calls == 1:
            delivery_failed.set()
            raise RuntimeError("boom-delivery-tick")
        res = orig_deliver(*args, **kwargs)
        if res.get("delivered"):
            delivery_recovered.set()
        return res

    def auto_runner(auto: dict[str, Any]) -> dict[str, Any]:
        if auto["name"] == "auto-exec-fail":
            auto_exec_failed.set()
            raise RuntimeError("boom-auto-exec")
        auto_good_ran.set()
        return {"summary": "survived"}

    monkeypatch.setattr(app_mod, "flush_pending_message_acks", flaky_flush)
    monkeypatch.setattr(app_mod, "reconcile_once", flaky_reconcile)
    monkeypatch.setattr(app_mod, "deliver_queued_messages_once", flaky_deliver)

    app = create_app(
        db_path=tmp_path / "exceptions.db",
        hub_token=HUB_TOKEN,
        hc_runner=flaky_hc_runner,
        hc_sender=lambda addr, body: delivered.append((addr, body)) or True,
        automation_runner=auto_runner,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=0.015,
        delivery_interval_sec=0.015,
    )
    store = app.state.store

    auto_claim_err = store.create_automation(
        name="auto-claim-fail",
        agent="coder",
        prompt="claim error",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(60),
    )
    auto_exec_err = store.create_automation(
        name="auto-exec-fail",
        agent="coder",
        prompt="exec error",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(50),
    )
    auto_good = store.create_automation(
        name="auto-good",
        agent="coder",
        prompt="good run",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(40),
    )

    orig_list_due = store.list_due_automations
    orig_claim = store.claim_automation_run
    list_due_calls = 0

    def flaky_list_due(now_iso: str) -> list[dict[str, Any]]:
        nonlocal list_due_calls
        list_due_calls += 1
        if list_due_calls == 1:
            auto_list_failed.set()
            raise RuntimeError("boom-list-due")
        return orig_list_due(now_iso)

    def flaky_claim(aid: str, **kwargs: Any) -> tuple[str, dict[str, Any] | None]:
        if aid == auto_claim_err["id"] and not auto_claim_failed.is_set():
            auto_claim_failed.set()
            raise RuntimeError("boom-claim-one")
        return orig_claim(aid, **kwargs)

    monkeypatch.setattr(store, "list_due_automations", flaky_list_due)
    monkeypatch.setattr(store, "claim_automation_run", flaky_claim)

    queued = store.post_message(
        from_addr="human",
        to_addr="core:hub-core-1/t1",
        body="recover-after-errors",
        status="queued",
    )

    with caplog.at_level(logging.ERROR, logger="herdr_team.hub"), TestClient(app):
        assert precheck_failed.wait(timeout=3.0)
        assert poll_failed.wait(timeout=3.0)
        assert reconcile_failed.wait(timeout=3.0)
        assert delivery_failed.wait(timeout=3.0)
        assert reconcile_recovered.wait(timeout=3.0)
        assert delivery_recovered.wait(timeout=3.0)
        assert auto_list_failed.wait(timeout=3.0)
        assert auto_claim_failed.wait(timeout=3.0)
        assert auto_exec_failed.wait(timeout=3.0)
        assert auto_good_ran.wait(timeout=3.0)

        _wait_until(
            lambda: (
                (m := store.get_message(queued["id"])) is not None
                and m["status"] == "delivered"
                and len(store.list_automation_runs(automation_id=auto_exec_err["id"])) >= 1
                and store.list_automation_runs(automation_id=auto_exec_err["id"])[0]["status"] == "failed"
                and len(store.list_automation_runs(automation_id=auto_good["id"])) >= 1
                and store.list_automation_runs(automation_id=auto_good["id"])[0]["status"] == "succeeded"
            ),
            desc="all recovery assertions after exceptions",
        )
        assert delivered == [("t1", "recover-after-errors")]

    messages = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "Scheduler delivery precheck failed" in messages
    assert "Scheduler terminal snapshot poll failed" in messages
    assert "Scheduler reconcile loop failed" in messages
    assert "Scheduler delivery loop failed" in messages
    assert "Scheduler automation loop failed" in messages
    assert "Scheduler claim failed for automation" in messages


def test_lifespan_automation_concurrency_cap_and_clean_shutdown(tmp_path: Path) -> None:
    hc = RealisticHcRunner(core_id="hub-core-1", core_name="hub-box")

    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    inflight_started = threading.Event()
    inflight_release = threading.Event()
    completed_names: list[str] = []
    lock = threading.Lock()

    def gated_auto_runner(auto: dict[str, Any]) -> dict[str, Any]:
        name = str(auto["name"])
        if name == "cap-first":
            first_started.set()
            assert first_release.wait(timeout=3.0)
        elif name == "cap-second":
            second_started.set()
        elif name == "shutdown-inflight":
            inflight_started.set()
            inflight_release.wait(timeout=2.0)
        with lock:
            completed_names.append(name)
        return {"summary": name}

    # Part 1: max_concurrent_runs=1 caps automation loop until active task finishes
    app = create_app(
        db_path=tmp_path / "cap.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        automation_runner=gated_auto_runner,
        max_concurrent_runs=1,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=0.015,
        delivery_interval_sec=0.015,
    )
    store = app.state.store
    store.create_automation(
        name="cap-first",
        agent="coder",
        prompt="first",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(90),
    )
    store.create_automation(
        name="cap-second",
        agent="coder",
        prompt="second",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(60),
    )

    with TestClient(app):
        assert first_started.wait(timeout=3.0)
        # Allow multiple automation ticks while cap-first is running; cap-second must wait
        time.sleep(0.08)
        assert not second_started.is_set()
        first_release.set()
        assert second_started.wait(timeout=3.0)
        _wait_until(
            lambda: "cap-first" in completed_names and "cap-second" in completed_names,
            desc="both capped automations to finish",
        )

    # Part 2: immediate clean shutdown when loops are sleeping on stop_event (long intervals)
    idle_app = create_app(
        db_path=tmp_path / "idle_shutdown.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=60.0,
        delivery_interval_sec=60.0,
    )
    t0 = time.monotonic()
    with TestClient(idle_app):
        time.sleep(0.02)
    assert time.monotonic() - t0 < 2.0
    with pytest.raises(sqlite3.ProgrammingError):
        idle_app.state.store.list_runs()

    # Part 3: clean shutdown while an automation task is in flight in automation_tasks
    inflight_app = create_app(
        db_path=tmp_path / "inflight_shutdown.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        automation_runner=gated_auto_runner,
        discover_identity=True,
        start_scheduler=True,
        reconcile_interval_sec=0.015,
        delivery_interval_sec=0.015,
    )
    inflight_app.state.store.create_automation(
        name="shutdown-inflight",
        agent="coder",
        prompt="in-flight",
        machine="core:hub-core-1",
        interval_sec=60,
        next_run_at=_past_iso(30),
    )

    def _release_soon() -> None:
        time.sleep(0.05)
        inflight_release.set()

    with TestClient(inflight_app):
        assert inflight_started.wait(timeout=3.0)
        releaser = threading.Thread(target=_release_soon, daemon=True)
        releaser.start()
    releaser.join(timeout=2.0)
    with pytest.raises(sqlite3.ProgrammingError):
        inflight_app.state.store.list_runs()
