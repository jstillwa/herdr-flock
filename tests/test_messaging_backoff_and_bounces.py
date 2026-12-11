"""Tests for messaging reliability (queueing, name resolution, friendly targets, delivery engine)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.hub_server import deliver_queued_messages_once
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import HUB_TOKEN
from tests._hub_fixtures import make_messaging_env as _make_env


def test_persistent_dispatch_checks_queue_visibility_and_uses_delivery_lock_and_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from herdr_team.dispatch import dispatch_persistent_target

    _cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch, hub_machine="host-b")
    store = app.state.store
    try:
        r_alpha = hub.create_run_intent(
            "",
            "coder",
            "host-a",
            project="alpha",
            terminal="host-a/t-alpha",
            is_temp=False,
        )
        hub.update_run(r_alpha["id"], status="running")

        snapshot: dict[str, Any] = {
            "local_machine": "host-b",
            "machines": [
                {"name": "host-a", "state": "connected"},
                {"name": "host-b", "state": "connected"},
            ],
            "terminals": [
                {
                    "address": "host-a/t-alpha",
                    "name": "coder-alpha",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": r_alpha["id"]},
                }
            ],
        }
        sent_calls: list[tuple[str, str]] = []

        # 1. Existing older queued message under alias -> persistent dispatch queues instead of overtaking
        older = store.post_message(
            from_addr="human",
            to_addr="coder-alpha",
            body="Older queued work",
            status="queued",
            project="alpha",
        )
        res_fifo = dispatch_persistent_target(
            store,
            {"agent": "coder", "project": "alpha", "machine": "host-a", "prompt": "Second dispatch"},
            hc_runner=lambda _: snapshot,
            hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {}),
            hub_machine="host-b",
            source_label="webhook",
        )
        assert "Queued prompt" in res_fifo["summary"]
        assert sent_calls == []

        # Draining delivers older first, then second dispatch
        d1 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {}),
            hub_machine="host-b",
        )
        d2 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {}),
            hub_machine="host-b",
        )
        assert [m["id"] for m in d1["delivered"]] == [older["id"]]
        assert len(d2["delivered"]) == 1
        assert [b for _, b in sent_calls] == ["Older queued work", "Second dispatch"]
        sent_calls.clear()

        # 2. Target machine not in visible_machines -> queues instead of calling hc_sender
        disconnected_snapshot = {
            "local_machine": "host-b",
            "machines": [
                {"name": "host-a", "state": "disconnected"},
                {"name": "host-b", "state": "connected"},
            ],
            "terminals": snapshot["terminals"],
        }
        res_hidden = dispatch_persistent_target(
            store,
            {"agent": "coder", "project": "alpha", "machine": "host-a", "prompt": "Hidden host prompt"},
            hc_runner=lambda _: disconnected_snapshot,
            hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {}),
            hub_machine="host-b",
            source_label="automation",
        )
        assert "Queued prompt" in res_hidden["summary"]
        assert sent_calls == []
        # Drain hidden prompt before next test
        deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {}),
            hub_machine="host-b",
        )
        sent_calls.clear()

        # 3. When queue is empty & visible & idle: takes _delivery_lock, claims queued->delivering before send,
        #    and retries only ack on transient ack failure (never re-sends)
        observed_in_flight: list[dict[str, Any]] = []
        orig_ack = store.ack_message_delivery
        ack_calls = 0

        def flaky_ack_once(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            nonlocal ack_calls
            ack_calls += 1
            if ack_calls == 1:
                raise RuntimeError("transient ack error")
            return orig_ack(*args, **kwargs)

        def inspecting_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            sent_calls.append((addr, body))
            observed_in_flight.extend(store.list_delivering_messages())
            return True, {}

        lock_acquired = threading.Event()
        release_lock = threading.Event()
        dispatch_done = threading.Event()
        dispatch_res: dict[str, Any] = {}

        def hold_lock() -> None:
            with store._delivery_lock:
                lock_acquired.set()
                assert release_lock.wait(timeout=5.0)

        locker = threading.Thread(target=hold_lock)
        locker.start()
        assert lock_acquired.wait(timeout=5.0)

        def run_dispatch() -> None:
            with monkeypatch.context() as mp:
                mp.setattr(store, "ack_message_delivery", flaky_ack_once)
                dispatch_res["out"] = dispatch_persistent_target(
                    store,
                    {"agent": "coder", "project": "alpha", "machine": "host-a", "prompt": "Locked claimed send"},
                    hc_runner=lambda _: snapshot,
                    hc_sender=inspecting_sender,
                    hub_machine="host-b",
                    source_label="webhook",
                )
            dispatch_done.set()

        dispatcher = threading.Thread(target=run_dispatch)
        dispatcher.start()
        # Dispatch must wait on _delivery_lock
        assert not dispatch_done.wait(timeout=0.05)
        release_lock.set()
        locker.join(timeout=5.0)
        assert dispatch_done.wait(timeout=5.0)
        dispatcher.join(timeout=5.0)

        assert "Delivered prompt" in dispatch_res["out"]["summary"]
        assert sent_calls == [("host-a/t-alpha", "Locked claimed send")]
        assert ack_calls == 2
        assert len(observed_in_flight) == 1
        assert observed_in_flight[0]["status"] == "delivering"
        assert observed_in_flight[0]["delivery_owner"] == "hub:host-b"
        assert observed_in_flight[0]["claim_token"]
        delivered_msgs = [m for m in store.list_messages() if m["body"] == "Locked claimed send"]
        assert len(delivered_msgs) == 1
        assert delivered_msgs[0]["status"] == "delivered"

        # 4. Dead-terminal error from hc_sender marks claimed message failed and raises RuntimeError
        with pytest.raises(RuntimeError, match="finished"):
            dispatch_persistent_target(
                store,
                {"agent": "coder", "project": "alpha", "machine": "host-a", "prompt": "Dead target send"},
                hc_runner=lambda _: snapshot,
                hc_sender=lambda addr, body: (False, {"kind": "status_mismatch", "message": "terminal is finished"}),
                hub_machine="host-b",
                source_label="automation",
            )
        failed_msgs = [m for m in store.list_messages() if m["body"] == "Dead target send"]
        assert len(failed_msgs) == 1
        assert failed_msgs[0]["status"] == "failed"
    finally:
        hub.close()
        store.close()


def test_target_busy_for_two_minutes_does_not_consume_budget_and_delivers_when_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        msg = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Deliver once user clears draft or stops working",
            status="queued",
        )
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        busy_responses: list[tuple[str, Any]] = [
            ("working", (False, {"kind": "busy", "message": "terminal is working"})),
            ("blocked", (False, {"kind": "blocked", "message": "permission prompt"})),
            ("idle", (False, {"kind": "draft_in_progress", "message": "terminal has unfinished draft"})),
            ("idle", (False, {"kind": "status_mismatch", "message": "waiting on input"})),
            ("idle", (False, "unfinished-draft")),
        ]
        sent: list[tuple[str, str]] = []

        # Simulate 30 ticks at 5s intervals = 150s (> 2 minutes, > 12 ticks)
        for tick_num in range(30):
            term_status, sender_result = busy_responses[tick_num % len(busy_responses)]
            snap = {
                "machines": [],
                "terminals": [{"address": "t10", "state": "live", "status": term_status}],
            }

            def busy_sender(addr: str, body: str, res: Any = sender_result) -> Any:
                return res

            tick = deliver_queued_messages_once(
                store,
                snap,
                hc_sender=busy_sender,
                hub_machine=cfg.hub_machine,
                max_attempts=12,
                now_ts=t0 + timedelta(seconds=5 * tick_num),
            )
            assert tick["delivered"] == []
            assert tick["failed"] == []
            assert tick["errors"] == []
            assert tick["deferred"] >= 1
            cur = store.get_message(msg["id"])
            assert cur is not None
            assert cur["status"] == "queued"
            assert cur["attempts"] == 0
            assert cur["next_retry_at"] is None

        # Partial failure budget previously consumed (e.g. 3 real failures) is also preserved across busy ticks
        store.update_message(msg["id"], {"attempts": 3, "next_retry_at": None})
        idle_snap = {
            "machines": [],
            "terminals": [{"address": "t10", "state": "live", "status": "idle"}],
        }
        draft_tick = deliver_queued_messages_once(
            store,
            idle_snap,
            hc_sender=lambda _a, _b: (False, {"kind": "unfinished_draft", "message": "unfinished draft"}),
            hub_machine=cfg.hub_machine,
            max_attempts=12,
            now_ts=t0 + timedelta(seconds=155),
        )
        assert draft_tick["failed"] == []
        mid = store.get_message(msg["id"])
        assert mid is not None
        assert mid["status"] == "queued"
        assert mid["attempts"] == 3
        assert mid["next_retry_at"] is None

        # Next tick when idle and draft cleared delivers immediately without waiting for backoff
        done_tick = deliver_queued_messages_once(
            store,
            idle_snap,
            hc_sender=lambda addr, body: sent.append((addr, body)) or (True, {}),
            hub_machine=cfg.hub_machine,
            max_attempts=12,
            now_ts=t0 + timedelta(seconds=160),
        )
        assert [m["id"] for m in done_tick["delivered"]] == [msg["id"]]
        assert sent == [("t10", "Deliver once user clears draft or stops working")]
        final = store.get_message(msg["id"])
        assert final is not None
        assert final["status"] == "delivered"
        assert final["attempts"] == 4
        assert final["next_retry_at"] is None
    finally:
        hub.close()
        store.close()


def test_real_failure_exponential_backoff_fifo_and_eventual_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        m1 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="First failing target",
            status="queued",
        )
        m2 = store.post_message(
            from_addr="human",
            to_addr="t10",
            body="Second queued behind m1 (must keep FIFO)",
            status="queued",
        )
        m3 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t20",
            body="Independent target delivers normally",
            status="queued",
        )
        snapshot = {
            "machines": [],
            "terminals": [
                {"address": "t10", "state": "live", "status": "idle"},
                {"address": "t20", "state": "live", "status": "idle"},
            ],
        }
        calls: list[tuple[str, str]] = []
        t10_failing = True

        def flaky_sender(addr: str, body: str) -> Any:
            calls.append((addr, body))
            if addr == "t10" and t10_failing:
                return False, {"kind": "hc_error", "message": "ssh connection refused"}
            return True, {}

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        # Failure 1 at t0 -> attempts=1, next_retry_at = t0 + 5s; m3 delivers; m2 blocked by FIFO
        r1 = deliver_queued_messages_once(
            store, snapshot, hc_sender=flaky_sender, hub_machine=cfg.hub_machine, max_attempts=4, now_ts=t0
        )
        assert [m["id"] for m in r1["delivered"]] == [m3["id"]]
        assert len(r1["errors"]) == 1
        row1 = store.get_message(m1["id"])
        assert row1 is not None
        assert row1["status"] == "queued"
        assert row1["attempts"] == 1
        assert row1["next_retry_at"] == (t0 + timedelta(seconds=5)).isoformat()
        assert store.get_message(m2["id"])["status"] == "queued"

        # At t0 + 4s: m1 is in backoff; m2 must NOT jump ahead of m1!
        calls.clear()
        r_wait1 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=4),
        )
        assert calls == []
        assert r_wait1["delivered"] == []
        assert r_wait1["deferred"] >= 2

        # Failure 2 at t0 + 5s -> attempts=2, next_retry_at = t0 + 5s + 10s = t0 + 15s
        r2 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=5),
        )
        assert len(r2["errors"]) == 1
        row2 = store.get_message(m1["id"])
        assert row2["attempts"] == 2
        assert row2["next_retry_at"] == (t0 + timedelta(seconds=15)).isoformat()

        # At t0 + 14s: still in backoff
        calls.clear()
        deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=14),
        )
        assert calls == []

        # Failure 3 at t0 + 15s -> attempts=3, next_retry_at = t0 + 15s + 20s = t0 + 35s
        r3 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=15),
        )
        assert len(r3["errors"]) == 1
        row3 = store.get_message(m1["id"])
        assert row3["attempts"] == 3
        assert row3["next_retry_at"] == (t0 + timedelta(seconds=35)).isoformat()

        # Failure 4 at t0 + 35s -> attempts=4 == max_attempts -> status="failed", next_retry_at=None
        r4 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=35),
        )
        assert [m["id"] for m in r4["failed"]] == [m1["id"]]
        row4 = store.get_message(m1["id"])
        assert row4["status"] == "failed"
        assert row4["attempts"] == 4
        assert row4["next_retry_at"] is None

        # Next tick delivers m2 once m1 is no longer queued and t10 recovers
        calls.clear()
        t10_failing = False
        r5 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=flaky_sender,
            hub_machine=cfg.hub_machine,
            max_attempts=4,
            now_ts=t0 + timedelta(seconds=40),
        )
        assert [m["id"] for m in r5["delivered"]] == [m2["id"]]
    finally:
        hub.close()
        store.close()


def test_manual_redeliver_checks_status_liveness_and_stops_at_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        live_snap = {
            "machines": [],
            "terminals": [
                {"address": "t10", "state": "live", "status": "idle"},
                {"address": "t11", "state": "live", "status": "blocked"},
                {"address": "t12", "state": "finished", "exit_code": 0},
            ],
        }
        send_calls: list[tuple[str, str]] = []
        mode = "error"

        def controlled_sender(addr: str, body: str) -> Any:
            send_calls.append((addr, body))
            if mode == "busy":
                return False, {"kind": "status_mismatch", "message": "terminal has unfinished draft"}
            if mode == "ok":
                return True, {}
            return False, {"kind": "hc_error", "message": "transport down"}

        app.state.ctx.hc_sender = controlled_sender

        # 1. Failed message cannot be manually re-delivered
        with httpx.Client(base_url="http://testserver", transport=SyncASGITransport(app)) as raw:
            headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
            m_failed = store.post_message(
                from_addr="human",
                to_addr="dev-box/t10",
                body="Already failed",
                status="failed",
                attempts=12,
            )
            err_failed = raw.post(f"/messages/{m_failed['id']}/deliver", json=live_snap, headers=headers)
            assert err_failed.status_code == 409
            assert err_failed.json()["detail"] == "message_not_queued"
            assert send_calls == []
            assert store.get_message(m_failed["id"])["attempts"] == 12

            # 2. Missing / finished terminal marks failed without calling hc_sender
            m_missing = store.post_message(
                from_addr="human",
                to_addr="dev-box/t404",
                body="Missing terminal",
                status="queued",
            )
            err_missing = raw.post(f"/messages/{m_missing['id']}/deliver", json=live_snap, headers=headers)
            assert err_missing.status_code == 409
            assert err_missing.json()["detail"] == "target_terminal_exited"
            assert store.get_message(m_missing["id"])["status"] == "failed"
            assert send_calls == []

            m_finished = store.post_message(
                from_addr="human",
                to_addr="dev-box/t12",
                body="Finished terminal",
                status="queued",
            )
            err_finished = raw.post(f"/messages/{m_finished['id']}/deliver", json=live_snap, headers=headers)
            assert err_finished.status_code == 409
            assert err_finished.json()["detail"] == "target_terminal_exited"
            assert store.get_message(m_finished["id"])["status"] == "failed"
            assert send_calls == []

            # 3. Blocked terminal is refused without calling hc_sender or consuming attempts
            m_blocked = store.post_message(
                from_addr="human",
                to_addr="dev-box/t11",
                body="Blocked terminal",
                status="queued",
            )
            err_blocked = raw.post(f"/messages/{m_blocked['id']}/deliver", json=live_snap, headers=headers)
            assert err_blocked.status_code == 409
            assert err_blocked.json()["detail"] == "target_terminal_blocked"
            assert store.get_message(m_blocked["id"])["status"] == "queued"
            assert store.get_message(m_blocked["id"])["attempts"] == 0
            assert send_calls == []

            # 4. Busy/unfinished-draft error during manual re-deliver does not consume attempts
            m_limit = store.post_message(
                from_addr="human",
                to_addr="dev-box/t10",
                body="Bounded manual retries",
                status="queued",
            )
            mode = "busy"
            err_busy = raw.post(f"/messages/{m_limit['id']}/deliver", json=live_snap, headers=headers)
            assert err_busy.status_code == 409
            assert "target_busy" in err_busy.json()["detail"]
            row_after_busy = store.get_message(m_limit["id"])
            assert row_after_busy["status"] == "queued"
            assert row_after_busy["attempts"] == 0
            assert row_after_busy["next_retry_at"] is None

            # 5. Real failures stop at max_attempts=12 and refuse further re-delivery
            mode = "error"
            for expected_attempt in range(1, 13):
                err_real = raw.post(f"/messages/{m_limit['id']}/deliver", json=live_snap, headers=headers)
                assert err_real.status_code == 502
                cur = store.get_message(m_limit["id"])
                assert cur is not None
                assert cur["attempts"] == expected_attempt
                if expected_attempt < 12:
                    assert cur["status"] == "queued"
                    assert cur["next_retry_at"] is not None
                else:
                    assert cur["status"] == "failed"
                    assert cur["next_retry_at"] is None

            # 13th manual attempt must stop immediately without incrementing attempts
            calls_before_13 = len(send_calls)
            err_13 = raw.post(f"/messages/{m_limit['id']}/deliver", json=live_snap, headers=headers)
            assert err_13.status_code == 409
            assert err_13.json()["detail"] == "message_not_queued"
            assert len(send_calls) == calls_before_13
            assert store.get_message(m_limit["id"])["attempts"] == 12

        # 6. Desktop /messages/{id}/ack with busy last_error does not consume failure budget
        m_ack_busy = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Desktop busy release",
            status="queued",
        )
        claimed = hub.claim_message(m_ack_busy["id"], owner="desktop")
        assert claimed["attempts"] == 1
        acked = hub.ack_message(
            m_ack_busy["id"],
            status="queued",
            claim_token=claimed["claim_token"],
            last_error="cannot send: terminal has unfinished draft",
            max_attempts=0,
        )
        assert acked["status"] == "queued"
        assert acked["attempts"] == 0
        assert acked["next_retry_at"] is None
    finally:
        hub.close()
        store.close()


def test_backoff_cap_and_persistent_dispatch_busy_vs_real_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    from herdr_team.dispatch import dispatch_persistent_target
    from herdr_team.hub.delivery import (
        compute_retry_delay_sec,
        deliver_persistent_dispatch,
    )
    from herdr_team.terminals import TerminalIndex

    assert [compute_retry_delay_sec(n) for n in range(1, 9)] == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]

    _cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch, hub_machine="dev-box")
    store = app.state.store
    try:
        r_run = hub.create_run_intent("", "coder", "dev-box", project="alpha", terminal="dev-box/t10", is_temp=False)
        hub.update_run(r_run["id"], status="running")
        snapshot = {
            "local_machine": "dev-box",
            "machines": [],
            "terminals": [
                {
                    "address": "t10",
                    "name": "coder-alpha",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": r_run["id"]},
                }
            ],
        }
        # 1. Busy/unfinished-draft on persistent dispatch -> queued with attempts=0 and next_retry_at=None
        res_busy = dispatch_persistent_target(
            store,
            {"agent": "coder", "project": "alpha", "machine": "dev-box", "prompt": "Busy prompt"},
            hc_runner=lambda _: snapshot,
            hc_sender=lambda _a, _b: (False, {"kind": "status_mismatch", "message": "unfinished draft"}),
            hub_machine="dev-box",
            source_label="automation",
        )
        assert "Queued prompt" in res_busy["summary"]
        busy_msgs = [m for m in store.list_messages() if m["body"] == "Busy prompt"]
        assert len(busy_msgs) == 1
        assert busy_msgs[0]["status"] == "queued"
        assert busy_msgs[0]["attempts"] == 0
        assert busy_msgs[0]["next_retry_at"] is None
        store.delete_message(busy_msgs[0]["id"])

        # 2. Real failure on persistent dispatch -> queued with attempts=1 and next_retry_at set
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        index = TerminalIndex.from_snapshot(snapshot, hub_machine="dev-box", active_runs=store.list_active_runs())
        res_err = deliver_persistent_dispatch(
            store,
            index,
            run_id=r_run["id"],
            agent="coder",
            prompt="Failing prompt",
            canonical_to="dev-box/t10",
            send_addr="t10",
            target_machine="dev-box",
            term_status="idle",
            term_name="coder-alpha",
            msg_project="alpha",
            hc_sender=lambda _a, _b: (False, {"kind": "hc_error", "message": "connection reset"}),
            hub_machine="dev-box",
            now_ts=t0,
        )
        assert "Queued prompt" in res_err["summary"]
        err_msgs = [m for m in store.list_messages() if m["body"] == "Failing prompt"]
        assert len(err_msgs) == 1
        assert err_msgs[0]["status"] == "queued"
        assert err_msgs[0]["attempts"] == 1
        assert err_msgs[0]["next_retry_at"] == (t0 + timedelta(seconds=5)).isoformat()
    finally:
        hub.close()
        store.close()
