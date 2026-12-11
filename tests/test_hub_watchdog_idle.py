"""Tests for team-hub reconciler, self-healing, watchdog alerts, loop breakers, and shared poller."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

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
    RecordingBeadsClient,
    _auth_headers,
)


def test_settings_idle_watchdog_sec_validation_and_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "wd_settings.db"
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            assert hub.get_settings()["idle_watchdog_sec"] == 60
            s1 = hub.update_settings(idle_watchdog_sec=0)
            assert s1["idle_watchdog_sec"] == 0
            s2 = hub.update_settings(idle_watchdog_sec=120)
            assert s2["idle_watchdog_sec"] == 120

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            for bad_wd in (-1, 3601, True, False, "60", 1.5, None):
                resp = raw.patch(
                    "/settings",
                    json={"idle_watchdog_sec": bad_wd},
                    headers=_auth_headers(),
                )
                assert resp.status_code == 400, f"Expected 400 for {bad_wd!r}, got {resp.status_code}"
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
            assert hub2.get_settings()["idle_watchdog_sec"] == 120
    finally:
        app2.state.store.close()


def test_watchdog_alerts_crash_idle_error_blocked_and_disabled_mode(tmp_path: Path) -> None:
    import sqlite3

    # Verify idempotent migration on legacy runs table missing watchdog columns
    db_path = tmp_path / "watchdog.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            bead_id TEXT NOT NULL,
            agent TEXT NOT NULL,
            machine TEXT NOT NULL,
            repo TEXT NOT NULL DEFAULT '',
            worktree TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '',
            base_commit TEXT NOT NULL DEFAULT '',
            base_branch TEXT NOT NULL DEFAULT '',
            terminal TEXT NOT NULL DEFAULT '',
            lead_addr TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            outcome TEXT,
            exit_code INTEGER,
            hops INTEGER NOT NULL DEFAULT 0,
            max_hops INTEGER NOT NULL DEFAULT 20,
            worktree_kept INTEGER NOT NULL DEFAULT 1,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.close()

    store = HubStore(db_path)
    bd = RecordingBeadsClient()
    read_calls: list[str] = []

    def fake_reader(addr: str) -> str:
        read_calls.append(addr)
        return "line 1 ignored\n\nline 2\nline 3\nline 4\nline 5\nline 6 final output\n"

    try:
        # Active Lead run so to_agent resolves to "michael"
        _, lead_run = store.create_run_intent(
            bead_id="",
            agent="michael",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead_run["id"], {"status": "running"})

        # Bead worker for idle/done tests
        _, w_idle = store.create_run_intent(
            bead_id="bd-idle",
            agent="coder",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_idle["id"], {"status": "running"})
        assert w_idle["notified_idle_turn"] == -1
        assert w_idle["notified_blocked_turn"] == -1

        # Ad-hoc / persistent standby run without bead_id must NEVER trigger Alert 2
        _, w_adhoc = store.create_run_intent(
            bead_id="",
            agent="planner",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(w_adhoc["id"], {"status": "running"})

        # Worker for immediate error alert
        _, w_err = store.create_run_intent(
            bead_id="bd-err",
            agent="reviewer",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_err["id"], {"status": "running"})

        # Worker for grace-window blocked alert
        _, w_blk = store.create_run_intent(
            bead_id="bd-blk",
            agent="tester",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_blk["id"], {"status": "running"})

        # Worker for crash alert
        _, w_crash = store.create_run_intent(
            bead_id="bd-crash",
            agent="coder",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t5",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_crash["id"], {"status": "running"})

        # Worker with lead_addr="human" should NOT queue Lead notices
        _, w_human = store.create_run_intent(
            bead_id="bd-human",
            agent="coder",
            machine="dev-host-1",
            project="herdr",
            terminal="dev-host-1/t6",
            lead_addr="human",
        )
        store.update_run(w_human["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        def make_snapshot(
            *,
            idle_status: Any = "done",
            idle_turn: int = 1,
            err_status: str = "working",
            blk_status: str = "working",
            crash_state: str = "live",
        ) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {
                        "address": "t0",
                        "state": "live",
                        "status": "idle",
                        "turn": 3,
                        "labels": {"team.run": lead_run["id"]},
                    },
                    {
                        "address": "t1",
                        "state": "live",
                        "status": idle_status,
                        "turn": idle_turn,
                        "labels": {"team.run": w_idle["id"]},
                    },
                    {
                        "address": "t2",
                        "state": "live",
                        "status": "idle",
                        "turn": 5,
                        "labels": {"team.run": w_adhoc["id"]},
                    },
                    {
                        "address": "t3",
                        "state": "live",
                        "status": err_status,
                        "turn": 2,
                        "report": {"msg": "API auth expired"},
                        "labels": {"team.run": w_err["id"]},
                    },
                    {
                        "address": "t4",
                        "state": "live",
                        "status": blk_status,
                        "turn": 1,
                        "report": {"msg": "Waiting on permission prompt"},
                        "labels": {"team.run": w_blk["id"]},
                    },
                    {
                        "address": "t5",
                        "state": crash_state,
                        "exit_code": 137 if crash_state == "finished" else None,
                        "status": "working",
                        "turn": 1,
                        "labels": {"team.run": w_crash["id"]},
                    },
                    {
                        "address": "t6",
                        "state": "finished",
                        "exit_code": 1,
                        "labels": {"team.run": w_human["id"]},
                    },
                ],
            )

        # Tick 1 (t0): starts idle_since for w_idle & w_blk; immediate error on w_err; crash on w_crash (and w_human skipped)
        r1 = reconcile_once(
            store,
            make_snapshot(
                idle_status={"state": "done"},
                idle_turn=1,
                err_status="error",
                blk_status="blocked",
                crash_state="finished",
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0,
        )
        alert_types_1 = sorted(a["type"] for a in r1["watchdog_alerts"])
        assert alert_types_1 == ["crash", "error"]
        assert read_calls == ["t3"]

        msgs_1 = store.list_messages(status="queued")
        assert len(msgs_1) == 1
        coalesced_1 = msgs_1[0]
        assert coalesced_1["to_addr"] == "dev-host-1/t0"
        assert coalesced_1["to_agent"] == "michael"
        assert coalesced_1["kind"] == "report"
        assert coalesced_1["body"].startswith("[kind=report: terminal, do not reply with ack]")
        assert "Watchdog (2 alerts):" in coalesced_1["body"]
        assert "bd-err" in coalesced_1["body"]
        assert "API auth expired" in coalesced_1["body"]
        assert "line 6 final output" in coalesced_1["body"]
        assert "exited unexpectedly (code 137) on bead bd-crash" in coalesced_1["body"]
        assert store.list_messages(bead_id="bd-human") == []

        # Tick 2 (t0 + 45s): below default 60s grace window -> 0 new alerts
        r2 = reconcile_once(
            store,
            make_snapshot(
                idle_status="idle", idle_turn=1, err_status="error", blk_status="blocked", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=45),
        )
        assert r2["watchdog_alerts"] == []

        # Tick 3 (t0 + 65s): crosses 60s grace window -> alerts for w_idle (turn 1) & w_blk, skips w_adhoc
        read_calls.clear()
        r3 = reconcile_once(
            store,
            make_snapshot(
                idle_status="idle", idle_turn=1, err_status="error", blk_status="blocked", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=65),
        )
        assert sorted(a["type"] for a in r3["watchdog_alerts"]) == ["blocked", "idle"]
        assert set(read_calls) == {"t1", "t4"}
        assert [m for m in store.list_messages() if m["run_id"] == w_adhoc["id"]] == []  # w_adhoc never alerted!

        msgs_3 = store.list_messages(status="queued")
        assert len(msgs_3) == 2  # 1 coalesced from tick 1 + 1 coalesced from tick 3
        coalesced_3 = next(m for m in msgs_3 if "bd-idle" in m["body"])
        assert "Watchdog (2 alerts):" in coalesced_3["body"]
        assert "stopped at turn 1 (status=idle) on bead bd-idle for 65s" in coalesced_3["body"]
        assert "line 6 final output" in coalesced_3["body"]
        assert "line 1 ignored" not in coalesced_3["body"]
        assert "blocked at turn 1 on bead bd-blk for 65s" in coalesced_3["body"]
        assert "Waiting on permission prompt" in coalesced_3["body"]

        # Tick 4 (t0 + 95s): repeated reconcile at turn=1 produces ZERO duplicates
        r4 = reconcile_once(
            store,
            make_snapshot(
                idle_status="done", idle_turn=1, err_status="error", blk_status="blocked", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=95),
        )
        assert r4["watchdog_alerts"] == []

        # Tick 5: w_idle resumes working -> clears idle_since; then stops at turn=2 -> new grace window & alert
        reconcile_once(
            store,
            make_snapshot(
                idle_status="working", idle_turn=2, err_status="working", blk_status="working", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=100),
        )
        w_idle_after_work = store.get_run(w_idle["id"])
        assert w_idle_after_work is not None
        assert w_idle_after_work["idle_since"] is None
        assert w_idle_after_work["last_turn"] == 2
        assert w_idle_after_work["last_osc_status"] == "working"

        reconcile_once(
            store,
            make_snapshot(
                idle_status="done", idle_turn=2, err_status="working", blk_status="working", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=110),
        )
        r6 = reconcile_once(
            store,
            make_snapshot(
                idle_status="done", idle_turn=2, err_status="working", blk_status="working", crash_state="finished"
            ),
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=175),
        )
        assert [a["type"] for a in r6["watchdog_alerts"]] == ["idle"]
        assert len(store.list_messages(bead_id="bd-idle")) == 1  # tick 3 was coalesced; tick 6 is standalone

        # idle_watchdog_sec = 0 disables idle & blocked/error alerts while keeping crash alerts enabled!
        store.set_setting("idle_watchdog_sec", "0")
        _, w_zero_idle = store.create_run_intent(
            bead_id="bd-zero-idle",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t7",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_zero_idle["id"], {"status": "running"})
        _, w_zero_crash = store.create_run_intent(
            bead_id="bd-zero-crash",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t8",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_zero_crash["id"], {"status": "running"})

        zero_snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 3, "labels": {"team.run": lead_run["id"]}},
                {"address": "t1", "state": "live", "status": "done", "turn": 2, "labels": {"team.run": w_idle["id"]}},
                {"address": "t2", "state": "live", "status": "idle", "turn": 5, "labels": {"team.run": w_adhoc["id"]}},
                {"address": "t3", "state": "live", "status": "working", "turn": 2, "labels": {"team.run": w_err["id"]}},
                {"address": "t4", "state": "live", "status": "working", "turn": 1, "labels": {"team.run": w_blk["id"]}},
                {
                    "address": "t7",
                    "state": "live",
                    "status": "error",
                    "turn": 1,
                    "labels": {"team.run": w_zero_idle["id"]},
                },
                {"address": "t8", "state": "finished", "exit_code": 2, "labels": {"team.run": w_zero_crash["id"]}},
            ],
        )
        r_zero = reconcile_once(
            store,
            zero_snap,
            bd_client=bd,
            hc_reader=fake_reader,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=300),
        )
        assert [a["type"] for a in r_zero["watchdog_alerts"]] == ["crash"]
        assert store.list_messages(bead_id="bd-zero-idle") == []
        assert len(store.list_messages(bead_id="bd-zero-crash")) == 1
    finally:
        store.close()


def test_reconciler_watchdog_edge_cases(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "wd_edges.db")
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="planner",
            machine="hub-box",
            terminal="hub-box/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        # 1. done/idle at turn=0 on bead-bound run starts grace and alerts
        _, w_turn0 = store.create_run_intent(
            bead_id="bd-turn0",
            agent="coder",
            machine="hub-box",
            terminal="hub-box/t1",
            lead_addr="hub-box/t0",
        )
        store.update_run(w_turn0["id"], {"status": "running"})

        # 2. error on ad-hoc run clears prior idle_since and alerts with "ad-hoc run"
        _, w_err_adhoc = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="hub-box",
            terminal="hub-box/t2",
            lead_addr="hub-box/t0",
        )
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        store.update_run(w_err_adhoc["id"], {"status": "running", "idle_since": t0.isoformat()})

        # 3. blocked on ad-hoc run starts grace window then alerts with "ad-hoc run"
        _, w_blk_adhoc = store.create_run_intent(
            bead_id="",
            agent="reviewer",
            machine="hub-box",
            terminal="hub-box/t3",
            lead_addr="hub-box/t0",
        )
        store.update_run(w_blk_adhoc["id"], {"status": "running"})

        # 4. self-lead suppression when lead_addr aliases run terminal (t4 vs hub-box/t4)
        _, w_self_lead = store.create_run_intent(
            bead_id="bd-self",
            agent="coder",
            machine="hub-box",
            terminal="hub-box/t4",
            lead_addr="t4",
        )
        store.update_run(w_self_lead["id"], {"status": "running"})

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": lead["id"]}},
                {"address": "t1", "state": "live", "status": "done", "turn": 0, "labels": {"team.run": w_turn0["id"]}},
                {
                    "address": "t2",
                    "state": "live",
                    "status": "error",
                    "turn": 1,
                    "labels": {"team.run": w_err_adhoc["id"]},
                },
                {
                    "address": "t3",
                    "state": "live",
                    "status": "blocked",
                    "turn": 1,
                    "labels": {"team.run": w_blk_adhoc["id"]},
                },
                {
                    "address": "t4",
                    "state": "live",
                    "status": "error",
                    "turn": 1,
                    "labels": {"team.run": w_self_lead["id"]},
                },
            ],
        )

        r1 = reconcile_once(store, snap, hc_reader=lambda _: "tail", hub_machine="hub-box", now_ts=t0)
        assert [a["type"] for a in r1["watchdog_alerts"]] == ["error"]
        assert r1["watchdog_alerts"][0]["run_id"] == w_err_adhoc["id"]

        w_err_after = store.get_run(w_err_adhoc["id"])
        assert w_err_after is not None and w_err_after["idle_since"] is None
        err_msgs = [m for m in store.list_messages() if m["run_id"] == w_err_adhoc["id"]]
        assert len(err_msgs) == 1 and "on ad-hoc run." in err_msgs[0]["body"]

        w_turn0_after = store.get_run(w_turn0["id"])
        assert w_turn0_after is not None and w_turn0_after["idle_since"] == t0.isoformat()
        assert [m for m in store.list_messages() if m["run_id"] == w_self_lead["id"]] == []

        # Tick 2 past 60s grace window: blocked ad-hoc run and turn=0 bead worker alert; self-lead remains silent
        r2 = reconcile_once(
            store,
            snap,
            hc_reader=lambda _: "tail",
            hub_machine="hub-box",
            now_ts=t0 + timedelta(seconds=65),
        )
        assert sorted(a["type"] for a in r2["watchdog_alerts"]) == ["blocked", "idle"]
        assert {a["run_id"] for a in r2["watchdog_alerts"]} == {w_blk_adhoc["id"], w_turn0["id"]}
        assert [m for m in store.list_messages() if m["run_id"] == w_self_lead["id"]] == []
    finally:
        store.close()


def test_concurrent_reconcile_produces_strictly_one_watchdog_idle_alert(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "concurrent_wd.db")
    try:
        _, lead_run = store.create_run_intent(
            bead_id="",
            agent="michael",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead_run["id"], {"status": "running"})

        _, w_run = store.create_run_intent(
            bead_id="bd-race-wd",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t9",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_run["id"], {"status": "running"})

        snapshot = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": lead_run["id"]}},
                {"address": "t9", "state": "live", "status": "done", "turn": 1, "labels": {"team.run": w_run["id"]}},
            ],
        )
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, hub_machine="dev-host-1", now_ts=t0)

        barrier = threading.Barrier(6)
        results: list[dict[str, Any]] = []
        results_lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            r = reconcile_once(
                store,
                snapshot,
                hc_reader=lambda _: "done line",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=70),
            )
            with results_lock:
                results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        total_alerts = sum(len(r["watchdog_alerts"]) for r in results)
        assert total_alerts == 1
        assert len(store.list_messages(bead_id="bd-race-wd")) == 1
    finally:
        store.close()


def test_watchdog_tracks_error_and_blocked_separately_on_same_turn(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "err_blk_sep.db")
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, worker = store.create_run_intent(
            bead_id="bd-eb",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        def make_snap(status: str, turn: int = 1) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                    {"address": "t1", "state": "live", "status": status, "turn": turn},
                ],
            )

        # Turn 1 blocked -> grace starts -> alert fires at t0 + 65s
        reconcile_once(store, make_snap("blocked", 1), hub_machine="dev-host-1", now_ts=t0)
        r_blk = reconcile_once(
            store,
            make_snap("blocked", 1),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=65),
        )
        assert [a["type"] for a in r_blk["watchdog_alerts"]] == ["blocked"]

        # Same turn 1 transitions to error -> MUST fire separate error notice immediately
        r_err = reconcile_once(
            store,
            make_snap("error", 1),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=70),
        )
        assert [a["type"] for a in r_err["watchdog_alerts"]] == ["error"]

        msgs = store.list_messages(bead_id="bd-eb")
        assert len(msgs) == 2
        row = store.get_run(worker["id"])
        assert row is not None
        assert row["notified_blocked_turn"] == 1
        assert row["notified_error_turn"] == 1

        # Repeated tick at error turn 1 does not duplicate
        r_dup = reconcile_once(
            store,
            make_snap("error", 1),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=90),
        )
        assert r_dup["watchdog_alerts"] == []
    finally:
        store.close()
