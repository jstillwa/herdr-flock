"""Tests for team-hub reconciler, self-healing, watchdog alerts, loop breakers, and shared poller."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.hub_client import HubClient
from herdr_team.hub_server import (
    HubStore,
    create_app,
    reconcile_once,
)
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import (
    HUB_TOKEN,
    _auth_headers,
)


def test_settings_working_watchdog_and_loop_count_validation_and_persistence(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "wd_working_settings.db"
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            s0 = hub.get_settings()
            assert s0["working_watchdog_sec"] == 1800
            assert s0["lead_working_watchdog_sec"] == 14400
            assert s0["loop_watchdog_count"] == 5

            s1 = hub.update_settings(working_watchdog_sec=0, lead_working_watchdog_sec=0, loop_watchdog_count=0)
            assert s1["working_watchdog_sec"] == 0
            assert s1["lead_working_watchdog_sec"] == 0
            assert s1["loop_watchdog_count"] == 0

            s2 = hub.update_settings(working_watchdog_sec=600, lead_working_watchdog_sec=7200, loop_watchdog_count=3)
            assert s2["working_watchdog_sec"] == 600
            assert s2["lead_working_watchdog_sec"] == 7200
            assert s2["loop_watchdog_count"] == 3

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            for bad_wwd in (-1, 86401, True, False, "300", 1.5, None):
                resp = raw.patch(
                    "/settings",
                    json={"working_watchdog_sec": bad_wwd},
                    headers=_auth_headers(),
                )
                assert resp.status_code == 400
                resp_lead = raw.patch(
                    "/settings",
                    json={"lead_working_watchdog_sec": bad_wwd},
                    headers=_auth_headers(),
                )
                assert resp_lead.status_code == 400
            for bad_lwc in (-1, 1, 101, True, False, "5", 1.5, None):
                resp = raw.patch(
                    "/settings",
                    json={"loop_watchdog_count": bad_lwc},
                    headers=_auth_headers(),
                )
                assert resp.status_code == 400
    finally:
        app.state.store.close()

    app2 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport2 = SyncASGITransport(app2)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport2) as hub2:
            persisted = hub2.get_settings()
            assert persisted["working_watchdog_sec"] == 600
            assert persisted["lead_working_watchdog_sec"] == 7200
            assert persisted["loop_watchdog_count"] == 3
    finally:
        app2.state.store.close()


def test_watchdog_continuous_working_ceiling_one_notice_per_episode_and_disabled(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path / "working_ceiling.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "300")
        store.set_setting("loop_watchdog_count", "0")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, worker = store.create_run_intent(
            bead_id="bd-work-ceil",
            agent="swe-lead",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        read_calls: list[str] = []

        def fake_reader(addr: str) -> str:
            read_calls.append(addr)
            return "stream idle timeout\nretrying request"

        def make_snap(status: str, turn: int) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {
                        "address": "t0",
                        "state": "live",
                        "status": "idle",
                        "turn": 1,
                    },
                    {
                        "address": "t1",
                        "state": "live",
                        "status": status,
                        "turn": turn,
                    },
                ],
            )

        # Ticks at t0, t0+100s (turn advances!), t0+299s -> working_since stays t0, no alert yet
        r1 = reconcile_once(
            store,
            make_snap("working", 1),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0,
        )
        r2 = reconcile_once(
            store,
            make_snap("working", 2),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=100),
        )
        r3 = reconcile_once(
            store,
            make_snap("working", 3),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=299),
        )
        assert r1["watchdog_alerts"] == []
        assert r2["watchdog_alerts"] == []
        assert r3["watchdog_alerts"] == []
        assert read_calls == []
        mid_row = store.get_run(worker["id"])
        assert mid_row is not None
        assert mid_row["working_since"] == t0.isoformat()
        assert mid_row["working_notified"] is False

        # Crosses 300s ceiling -> exactly one "working" lead notice, run stays running (notify-only)
        r4 = reconcile_once(
            store,
            make_snap("working", 4),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=300),
        )
        assert len(r4["watchdog_alerts"]) == 1
        assert r4["watchdog_alerts"][0]["type"] == "working"
        assert r4["watchdog_alerts"][0]["elapsed_s"] == 300
        assert read_calls == ["t1"]

        row_notified = store.get_run(worker["id"])
        assert row_notified is not None
        assert row_notified["status"] == "running"
        assert row_notified["working_notified"] is True

        msgs = store.list_messages(bead_id="bd-work-ceil")
        assert len(msgs) == 1
        assert "continuously working" in msgs[0]["body"]
        assert "ceiling 300s" in msgs[0]["body"]
        assert "stream idle timeout" in msgs[0]["body"]

        # Subsequent working ticks in same episode produce zero duplicates
        r5 = reconcile_once(
            store,
            make_snap("working", 5),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=450),
        )
        assert r5["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-work-ceil")) == 1

        # Transitioning out of working ("done") clears working episode state
        reconcile_once(
            store,
            make_snap("done", 5),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=460),
        )
        cleared = store.get_run(worker["id"])
        assert cleared is not None
        assert cleared["working_since"] is None
        assert cleared["working_notified"] is False

        # New working episode starts at t0+500s and emits one new notice at t0+800s
        t1 = t0 + timedelta(seconds=500)
        reconcile_once(
            store,
            make_snap("working", 6),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t1,
        )
        r_new = reconcile_once(
            store,
            make_snap("working", 6),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t1 + timedelta(seconds=300),
        )
        assert [a["type"] for a in r_new["watchdog_alerts"]] == ["working"]
        assert len(store.list_messages(bead_id="bd-work-ceil")) == 2

        # Setting working_watchdog_sec=0 disables ceiling alerts cleanly
        reconcile_once(
            store,
            make_snap("idle", 6),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t1 + timedelta(seconds=310),
        )
        store.set_setting("working_watchdog_sec", "0")
        t2 = t1 + timedelta(seconds=400)
        reconcile_once(
            store,
            make_snap("working", 7),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t2,
        )
        r_off = reconcile_once(
            store,
            make_snap("working", 7),
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t2 + timedelta(seconds=5000),
        )
        assert r_off["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-work-ceil")) == 2
    finally:
        store.close()


def test_watchdog_repeated_screen_tail_loop_breaker(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "loop_breaker.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "4")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, worker = store.create_run_intent(
            bead_id="bd-loop",
            agent="swe-lead",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        current_tail = "Error: stream idle timeout\nRetrying..."

        def make_snap(status: str = "working", turn: int = 1) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {
                        "address": "t0",
                        "state": "live",
                        "status": "idle",
                        "turn": 1,
                    },
                    {
                        "address": "t1",
                        "state": "live",
                        "status": status,
                        "turn": turn,
                    },
                ],
            )

        # 3 consecutive observations of same tail -> streak=3, no alert yet
        for idx in range(3):
            res = reconcile_once(
                store,
                make_snap("working", 1),
                hc_reader=lambda _: current_tail,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=30 * idx),
            )
            assert res["watchdog_alerts"] == []
        assert store.get_run(worker["id"])["screen_sig_streak"] == 3

        # 4th consecutive observation -> one "possible loop" lead notice, run remains running
        r4 = reconcile_once(
            store,
            make_snap("working", 1),
            hc_reader=lambda _: current_tail,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=90),
        )
        assert len(r4["watchdog_alerts"]) == 1
        assert r4["watchdog_alerts"][0]["type"] == "loop"
        assert r4["watchdog_alerts"][0]["streak"] == 4
        row4 = store.get_run(worker["id"])
        assert row4 is not None
        assert row4["status"] == "running"
        assert row4["loop_notified"] is True
        msgs1 = store.list_messages(bead_id="bd-loop")
        assert len(msgs1) == 1
        assert "possible loop" in msgs1[0]["body"].lower()
        assert "stream idle timeout" in msgs1[0]["body"]

        # 5th observation with same tail -> zero duplicate alerts
        r5 = reconcile_once(
            store,
            make_snap("working", 1),
            hc_reader=lambda _: current_tail,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=120),
        )
        assert r5["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-loop")) == 1

        # Empty screen tail resets streak and never fires a loop alert
        reconcile_once(
            store,
            make_snap("working", 1),
            hc_reader=lambda _: "",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=150),
        )
        after_empty = store.get_run(worker["id"])
        assert after_empty is not None
        assert after_empty["screen_sig_streak"] == 0
        assert after_empty["last_screen_sig"] == ""
        assert after_empty["loop_notified"] is False

        # New different screen tail starts new streak; 4 consecutive observations fire 1 new notice
        current_tail = "Running pytest tests/test_hub.py\nWaiting..."
        for idx in range(3):
            r_new = reconcile_once(
                store,
                make_snap("working", 2),
                hc_reader=lambda _: current_tail,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=180 + 30 * idx),
            )
            assert r_new["watchdog_alerts"] == []
        r_fire2 = reconcile_once(
            store,
            make_snap("working", 2),
            hc_reader=lambda _: current_tail,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=270),
        )
        assert [a["type"] for a in r_fire2["watchdog_alerts"]] == ["loop"]
        assert len(store.list_messages(bead_id="bd-loop")) == 2

        # Leaving working ("idle") resets loop state
        reconcile_once(
            store,
            make_snap("idle", 2),
            hc_reader=lambda _: current_tail,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=300),
        )
        after_idle = store.get_run(worker["id"])
        assert after_idle is not None
        assert after_idle["last_screen_sig"] == ""
        assert after_idle["screen_sig_streak"] == 0
        assert after_idle["loop_notified"] is False

        # loop_watchdog_count=0 disables loop detection and avoids calling hc_reader
        store.set_setting("loop_watchdog_count", "0")
        calls: list[str] = []
        for idx in range(5):
            r_dis = reconcile_once(
                store,
                make_snap("working", 3),
                hc_reader=lambda addr: calls.append(addr) or "stuck",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=330 + 30 * idx),
            )
            assert r_dis["watchdog_alerts"] == []
        assert calls == []
    finally:
        store.close()


def test_watchdog_working_and_loop_outbox_atomicity_and_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HubStore(tmp_path / "work_loop_atomicity.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "60")
        store.set_setting("loop_watchdog_count", "2")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, worker = store.create_run_intent(
            bead_id="bd-wl-race",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "t1", "state": "live", "status": "working", "turn": 1},
            ],
        )
        reconcile_once(store, snap, hc_reader=lambda _: "same error", hub_machine="dev-host-1", now_ts=t0)

        # Injected post_message failure rolls back both working_notified and loop_notified
        orig_post_message = store.post_message

        def fail_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("transient db/outbox failure")

        monkeypatch.setattr(store, "post_message", fail_post)
        r_fail = reconcile_once(
            store,
            snap,
            hc_reader=lambda _: "same error",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=65),
        )
        assert len(r_fail["errors"]) == 1
        assert r_fail["watchdog_alerts"] == []
        row_fail = store.get_run(worker["id"])
        assert row_fail is not None
        assert row_fail["working_notified"] is False
        assert row_fail["loop_notified"] is False
        assert store.list_messages(bead_id="bd-wl-race") == []

        # Concurrent retries after post_message recovers -> strictly 1 working + 1 loop alert
        monkeypatch.setattr(store, "post_message", orig_post_message)
        barrier = threading.Barrier(6)
        results: list[dict[str, Any]] = []
        results_lock = threading.Lock()

        def run_worker() -> None:
            barrier.wait()
            res = reconcile_once(
                store,
                snap,
                hc_reader=lambda _: "same error",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=70),
            )
            with results_lock:
                results.append(res)

        threads = [threading.Thread(target=run_worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        all_alerts = [a for r in results for a in r["watchdog_alerts"]]
        assert sorted(a["type"] for a in all_alerts) == ["loop", "working"]
        race_msgs = store.list_messages(bead_id="bd-wl-race")
        assert len(race_msgs) == 1
        assert "Watchdog (2 alerts):" in race_msgs[0]["body"]
        assert "continuously working" in race_msgs[0]["body"]
        assert "possible loop" in race_msgs[0]["body"]
    finally:
        store.close()


def test_heal_resets_working_and_loop_state_and_v11_migration(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy_v10.db"
    store = HubStore(db_path)
    store.close()

    # Simulate a pre-v11 DB missing working/loop columns and version 11 marker
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM schema_version WHERE version >= 11")
    conn.commit()
    conn.close()

    store2 = HubStore(db_path)
    try:
        _, run = store2.create_run_intent(
            bead_id="bd-heal-wl",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
        )
        store2.update_run(
            run["id"],
            {
                "status": "running",
                "working_since": "2026-04-10T12:00:00+00:00",
                "working_notified": True,
                "last_screen_sig": "abc123",
                "screen_sig_streak": 4,
                "loop_notified": True,
            },
        )
        store2.transition_active_run_exited(
            run["id"],
            ended_at="2026-04-10T12:05:00+00:00",
            exit_code=1,
        )
        healed = store2.heal_exited_run(run["id"])
        assert healed is not None
        assert healed["status"] == "running"
        assert healed["working_since"] is None
        assert healed["working_notified"] is False
        assert healed["last_screen_sig"] == ""
        assert healed["screen_sig_streak"] == 0
        assert healed["loop_notified"] is False
    finally:
        store2.close()


def test_watchdog_skips_screen_read_and_loop_check_for_non_hub_machine_runs(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path / "non_hub_screen.db")
    try:
        store.set_setting("idle_watchdog_sec", "60")
        store.set_setting("working_watchdog_sec", "300")
        store.set_setting("loop_watchdog_count", "5")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="local",
            terminal="t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        # Non-hub machine run (machine="dev-host-1" on hub_machine="local")
        _, remote_worker = store.create_run_intent(
            bead_id="bd-remote-worker",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t2j",
            lead_addr="t0",
        )
        store.update_run(remote_worker["id"], {"status": "running"})

        # Hub-machine run (machine="local" on hub_machine="local")
        _, hub_worker = store.create_run_intent(
            bead_id="bd-hub-worker",
            agent="coder",
            machine="local",
            terminal="t3",
            lead_addr="t0",
        )
        store.update_run(hub_worker["id"], {"status": "running"})

        read_calls: list[str] = []

        def const_reader(addr: str) -> str:
            read_calls.append(addr)
            return "constant idle shell tail"

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        # 1. Non-hub worker alone across 10 working observations (< 300s ceiling):
        #    - never calls hc_reader
        #    - produces zero loop notices
        #    - keeps last_screen_sig="" and screen_sig_streak=0
        remote_only_snap = realistic_snapshot(
            machines=[{"name": "dev-host-1", "state": "connected"}],
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "dev-host-1/t2j", "state": "live", "status": "working", "turn": 1},
            ],
        )
        for idx in range(10):
            res = reconcile_once(
                store,
                remote_only_snap,
                hc_reader=const_reader,
                hub_machine="local",
                now_ts=t0 + timedelta(seconds=20 * idx),
            )
            assert res["watchdog_alerts"] == []
        assert read_calls == []
        rw_row = store.get_run(remote_worker["id"])
        assert rw_row is not None
        assert rw_row["last_screen_sig"] == ""
        assert rw_row["screen_sig_streak"] == 0
        assert rw_row["loop_notified"] is False

        # 2. Working-time ceiling stays enabled for non-hub runs, without "Last output" or hc_reader call
        res_ceil = reconcile_once(
            store,
            remote_only_snap,
            hc_reader=const_reader,
            hub_machine="local",
            now_ts=t0 + timedelta(seconds=300),
        )
        assert [a["type"] for a in res_ceil["watchdog_alerts"]] == ["working"]
        assert read_calls == []
        ceil_msgs = store.list_messages(bead_id="bd-remote-worker")
        assert len(ceil_msgs) == 1
        assert "continuously working" in ceil_msgs[0]["body"]
        assert "Last output:" not in ceil_msgs[0]["body"]

        # 3. Error alert for non-hub run also skips hc_reader and omits "Last output"
        remote_err_snap = realistic_snapshot(
            machines=[{"name": "dev-host-1", "state": "connected"}],
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "dev-host-1/t2j", "state": "live", "status": "error", "turn": 2, "report": {"msg": "boom"}},
            ],
        )
        res_err = reconcile_once(
            store,
            remote_err_snap,
            hc_reader=const_reader,
            hub_machine="local",
            now_ts=t0 + timedelta(seconds=310),
        )
        assert [a["type"] for a in res_err["watchdog_alerts"]] == ["error"]
        assert read_calls == []
        err_msg = [m for m in store.list_messages(bead_id="bd-remote-worker") if "reported error" in m["body"]]
        assert len(err_msg) == 1
        assert "Last output:" not in err_msg[0]["body"]

        # 4. Hub-machine run (t3 on local) still reads tail and triggers loop notice at streak 5
        hub_snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "t3", "state": "live", "status": "working", "turn": 1},
            ],
        )
        for idx in range(4):
            r_pre = reconcile_once(
                store,
                hub_snap,
                hc_reader=const_reader,
                hub_machine="local",
                now_ts=t0 + timedelta(seconds=400 + 20 * idx),
            )
            assert r_pre["watchdog_alerts"] == []
        r_loop = reconcile_once(
            store,
            hub_snap,
            hc_reader=const_reader,
            hub_machine="local",
            now_ts=t0 + timedelta(seconds=480),
        )
        assert [a["type"] for a in r_loop["watchdog_alerts"]] == ["loop"]
        assert read_calls == ["t3", "t3", "t3", "t3", "t3"]
        hub_msgs = store.list_messages(bead_id="bd-hub-worker")
        assert len(hub_msgs) == 1
        assert "possible loop" in hub_msgs[0]["body"].lower()
        assert "Last output: constant idle shell tail" in hub_msgs[0]["body"]
    finally:
        store.close()


def _forbid_real_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    import herdr_team.herdr as herdr_mod

    def _no_real_hc(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"watchdog screen read escaped the injected hc_runner: {args!r}")

    monkeypatch.setattr(herdr_mod.subprocess, "run", _no_real_hc)


def test_capture_screen_tail_uses_injected_hc_runner_not_live_hc(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from herdr_team.hub._reconciler_watchdog_helpers import _capture_raw_screen_tail, _capture_screen_tail

    _forbid_real_subprocess(monkeypatch)
    calls: list[list[str]] = []

    def fake_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="line one\nline two\n", stderr="")

    raw = _capture_raw_screen_tail("t4", None, lines=60, hc_runner=fake_hc)
    assert raw == "line one\nline two\n"
    assert _capture_screen_tail("t4", hc_runner=fake_hc) == "line one | line two"
    assert calls == [["hc", "read", "--lines", "60", "t4"], ["hc", "read", "--lines", "20", "t4"]]
    # An explicit hc_reader still wins over the runner.
    assert _capture_raw_screen_tail("t4", lambda _addr: "reader text", hc_runner=fake_hc) == "reader text"
    assert len(calls) == 2


def test_adapt_hc_runner_routes_plain_text_read_off_the_json_default(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    import herdr_team.hub.context as context_mod
    from herdr_team.herdr import default_json_hc_runner, hc_read
    from herdr_team.hub.context import adapt_hc_runner

    _forbid_real_subprocess(monkeypatch)
    text_calls: list[list[str]] = []

    def fake_text_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        text_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="$ plain screen text\n", stderr="")

    monkeypatch.setattr(context_mod, "default_hc_runner", fake_text_runner)
    assert hc_read("t4", lines=60, runner=adapt_hc_runner(default_json_hc_runner)) == "$ plain screen text\n"
    assert text_calls == [["hc", "read", "--lines", "60", "t4"]]

    hub_calls: list[list[str]] = []

    def fake_hub_runner(args: list[str]) -> dict[str, Any]:
        hub_calls.append(list(args))
        return {"output": "fake"}

    assert hc_read("t4", lines=20, runner=adapt_hc_runner(fake_hub_runner)) == '{"output": "fake"}'
    assert hub_calls == [["read", "--lines", "20", "t4"]]
    assert len(text_calls) == 1
