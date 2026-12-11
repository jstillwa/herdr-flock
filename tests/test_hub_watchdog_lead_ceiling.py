"""Tests for lead continuous-work watchdog ceiling (4h default) and stripped lead label recovery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from herdr_team.hub_server import HubStore, create_app, reconcile_once
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner, realistic_snapshot
from tests._hub_fixtures import HUB_TOKEN, _auth_headers


def test_watchdog_lead_continuous_working_ceiling_separate_from_workers(tmp_path: Path) -> None:
    """Lead runs (team.lead, --as-lead, role='Team Lead') use lead_working_watchdog_sec (~4h)."""
    store = HubStore(tmp_path / "lead_working_ceiling.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("stall_watchdog_sec", "0")
        rt_defaults = store.read_runtime_settings()
        assert rt_defaults.working_watchdog_sec == 1800
        assert rt_defaults.lead_working_watchdog_sec == 14400

        _, parent_lead = store.create_run_intent(
            bead_id="",
            agent="orchestrator",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(parent_lead["id"], {"status": "running"})

        # 1. Lead via terminal label team.lead=1 (e.g. from --as-lead spawn)
        _, sub_lead_label = store.create_run_intent(
            bead_id="bd-sub-label",
            agent="refactor-coord",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(sub_lead_label["id"], {"status": "running"})

        # 2. Lead via terminal label team.role='Team Lead'
        _, sub_lead_role = store.create_run_intent(
            bead_id="bd-sub-role",
            agent="coord",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(sub_lead_role["id"], {"status": "running"})

        # 3. Lead via agent profile role 'Team Lead' passed via agent_roles
        _, sub_lead_prof = store.create_run_intent(
            bead_id="bd-sub-prof",
            agent="refactor-lead",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(sub_lead_prof["id"], {"status": "running"})

        # 4. Temp worker & persistent non-lead worker -> keep 30-min (1800s) ceiling
        _, worker_temp = store.create_run_intent(
            bead_id="bd-w-temp",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t0",
            is_temp=True,
        )
        store.update_run(worker_temp["id"], {"status": "running"})

        _, worker_pers = store.create_run_intent(
            bead_id="bd-w-pers",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t5",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(worker_pers["id"], {"status": "running"})

        def make_snap(turn: int, *, status: str = "working") -> dict[str, Any]:
            snap = realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": status, "turn": turn},
                    {"address": "t2", "state": "live", "status": status, "turn": turn},
                    {"address": "t3", "state": "live", "status": status, "turn": turn},
                    {"address": "t4", "state": "live", "status": status, "turn": turn},
                    {"address": "t5", "state": "live", "status": status, "turn": turn},
                ],
            )
            snap["terminals"][1]["labels"] = {"team.lead": "1"}
            snap["terminals"][2]["labels"] = {"team.role": "Team Lead"}
            return snap

        agent_roles = {"refactor-lead": "Team Lead", "coder": "Implementer", "reviewer": "Reviewer"}
        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        # Start working at t0
        r_start = reconcile_once(
            store,
            make_snap(1),
            hc_reader=lambda _: "working...",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t0,
        )
        assert r_start["watchdog_alerts"] == []

        # At 35 min (2100s): workers alert, lead runs do NOT alert
        r_35m = reconcile_once(
            store,
            make_snap(1),
            hc_reader=lambda _: "working...",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t0 + timedelta(minutes=35),
        )
        assert [a["type"] for a in r_35m["watchdog_alerts"]] == ["working", "working"]
        assert sorted(a["bead_id"] for a in r_35m["watchdog_alerts"]) == ["bd-w-pers", "bd-w-temp"]
        for lead_rid in (sub_lead_label["id"], sub_lead_role["id"], sub_lead_prof["id"]):
            row = store.get_run(lead_rid)
            assert row is not None and row["working_notified"] is False

        # At 3h 59m (14340s): still no alerts for lead runs
        r_pre4h = reconcile_once(
            store,
            make_snap(1),
            hc_reader=lambda _: "working...",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t0 + timedelta(seconds=14340),
        )
        assert r_pre4h["watchdog_alerts"] == []

        # At 4h (14400s): all lead runs hit the 14400s lead ceiling once
        r_4h = reconcile_once(
            store,
            make_snap(1),
            hc_reader=lambda _: "working...",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t0 + timedelta(hours=4),
        )
        assert sorted(a["bead_id"] for a in r_4h["watchdog_alerts"]) == [
            "bd-sub-label",
            "bd-sub-prof",
            "bd-sub-role",
        ]
        assert all(a["type"] == "working" for a in r_4h["watchdog_alerts"])
        lead_msgs = [
            m
            for m in store.list_messages()
            if m.get("kind") == "report" and "bd-sub-label" in m["body"] and "ceiling 14400s" in m["body"]
        ]
        assert len(lead_msgs) == 1

        # working_watchdog_sec=0 + lead_working_watchdog_sec=600 still checks leads
        reconcile_once(
            store,
            make_snap(2, status="done"),
            hc_reader=lambda _: "done",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t0 + timedelta(hours=4, minutes=1),
        )
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("lead_working_watchdog_sec", "600")
        t_ep2 = t0 + timedelta(hours=4, minutes=2)
        reconcile_once(
            store,
            make_snap(3, status="working"),
            hc_reader=lambda _: "working",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t_ep2,
        )
        r_lead_only = reconcile_once(
            store,
            make_snap(3, status="working"),
            hc_reader=lambda _: "working",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t_ep2 + timedelta(seconds=600),
        )
        assert sorted(a["bead_id"] for a in r_lead_only["watchdog_alerts"]) == [
            "bd-sub-label",
            "bd-sub-prof",
            "bd-sub-role",
        ]

        # lead_working_watchdog_sec=0 disables lead alerts while worker ceiling works
        reconcile_once(
            store,
            make_snap(4, status="done"),
            hc_reader=lambda _: "done",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t_ep2 + timedelta(seconds=610),
        )
        store.set_setting("working_watchdog_sec", "1800")
        store.set_setting("lead_working_watchdog_sec", "0")
        t_ep3 = t_ep2 + timedelta(seconds=620)
        reconcile_once(
            store,
            make_snap(5, status="working"),
            hc_reader=lambda _: "working",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t_ep3,
        )
        r_lead_off = reconcile_once(
            store,
            make_snap(5, status="working"),
            hc_reader=lambda _: "working",
            hub_machine="dev-host-1",
            agent_roles=agent_roles,
            now_ts=t_ep3 + timedelta(hours=5),
        )
        assert sorted(a["bead_id"] for a in r_lead_off["watchdog_alerts"]) == ["bd-w-pers", "bd-w-temp"]
    finally:
        store.close()


def test_watchdog_post_reconcile_recovers_stripped_lead_labels(tmp_path: Path) -> None:
    """POST /reconcile enriches team.lead / team.role labels stripped by realistic hc ls."""
    t_now = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
    hc = RealisticHcRunner(
        terminals=[
            {"address": "t0", "state": "live", "status": "idle", "turn": 1},
            {
                "address": "t1",
                "state": "live",
                "status": "working",
                "turn": 1,
                "labels": {"team.lead": "1"},
            },
            {
                "address": "t2",
                "state": "live",
                "status": "working",
                "turn": 1,
                "labels": {"team.role": "Team Lead"},
            },
            {"address": "t3", "state": "live", "status": "working", "turn": 1},
        ],
        core_name="dev-host-1",
    )
    app = create_app(
        db_path=tmp_path / "post_reconcile_lead.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_reader=lambda _: "working...",
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("stall_watchdog_sec", "0")
        _, r_lead = store.create_run_intent(
            bead_id="bd-rec-lead",
            agent="sub-lead",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(r_lead["id"], {"status": "running"})
        _, r_role = store.create_run_intent(
            bead_id="bd-rec-role",
            agent="coord",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(r_role["id"], {"status": "running"})
        _, r_worker = store.create_run_intent(
            bead_id="bd-rec-worker",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
            is_temp=True,
        )
        store.update_run(r_worker["id"], {"status": "running"})

        with httpx.Client(
            base_url="http://testserver",
            transport=SyncASGITransport(app),
            headers=_auth_headers(),
        ) as client:
            app.state.ctx.now_ts = t_now
            r0 = client.post("/reconcile")
            assert r0.status_code == 200
            assert r0.json()["watchdog_alerts"] == []

            app.state.ctx.now_ts = t_now + timedelta(minutes=35)
            r35 = client.post("/reconcile")
            assert r35.status_code == 200
            alerts = r35.json()["watchdog_alerts"]
            assert [(a["type"], a["bead_id"]) for a in alerts] == [("working", "bd-rec-worker")]
    finally:
        store.close()


def test_watchdog_lead_loop_suppressed_by_default_and_configurable_separately(tmp_path: Path) -> None:
    """Lead/orchestrator runs (including hc wait leads referenced by child lead_addr) suppress loop alerts by default."""
    db_path = tmp_path / "lead_loop_ceiling.db"
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("lead_working_watchdog_sec", "0")
        store.set_setting("stall_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "3")
        rt = store.read_runtime_settings()
        assert rt.lead_loop_watchdog_count == 0

        _, top_lead = store.create_run_intent(
            bead_id="",
            agent="orchestrator",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(top_lead["id"], {"status": "running"})

        # Lead via team.lead=1 label
        _, sub_lead_lbl = store.create_run_intent(
            bead_id="",
            agent="planner-neon",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(sub_lead_lbl["id"], {"status": "running"})

        # Lead identified via active child referencing its terminal (even if labels/role are generic)
        _, child_ref_lead = store.create_run_intent(
            bead_id="",
            agent="planner-neon",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(child_ref_lead["id"], {"status": "running"})

        # Regular worker under t2 -> trips loop_watchdog_count=3
        _, worker = store.create_run_intent(
            bead_id="bd-loop-w",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t2",
            is_temp=True,
        )
        store.update_run(worker["id"], {"status": "running"})

        def make_snap() -> dict[str, Any]:
            snap = realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": "working", "turn": 1},
                    {"address": "t2", "state": "live", "status": "working", "turn": 1},
                    {"address": "t3", "state": "live", "status": "working", "turn": 1},
                ],
            )
            snap["terminals"][1]["labels"] = {"team.lead": "1"}
            return snap

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        wait_tail = "$ hc wait dev-host-1/t3\nWaiting for terminal dev-host-1/t3..."

        # Across 5 ticks, worker t3 fires once at tick 3; leads t1 and t2 never fire and never accrue loop streak
        all_alerts: list[dict[str, Any]] = []
        for idx in range(5):
            res = reconcile_once(
                store,
                make_snap(),
                hc_reader=lambda _addr: wait_tail,
                hub_machine="dev-host-1",
                agent_roles={"planner-neon": "Planner (Neon) -- plan author", "coder": "Implementer"},
                now_ts=t0 + timedelta(seconds=30 * idx),
            )
            all_alerts.extend(res["watchdog_alerts"])

        assert len(all_alerts) == 1
        assert all_alerts[0]["type"] == "loop"
        assert all_alerts[0]["run_id"] == worker["id"]
        for lid in (sub_lead_lbl["id"], child_ref_lead["id"]):
            l_row = store.get_run(lid)
            assert l_row is not None
            assert l_row["loop_notified"] is False
            assert l_row["screen_sig_streak"] == 0

        # Raised lead_loop_watchdog_count=4 via PATCH /settings activates lead loop check at threshold 4
        with httpx.Client(
            base_url="http://testserver",
            transport=SyncASGITransport(app),
            headers=_auth_headers(),
        ) as client:
            for bad in (-1, 1, 501, True, False, "4", None):
                assert client.patch("/settings", json={"lead_loop_watchdog_count": bad}).status_code == 400
            ok = client.patch("/settings", json={"lead_loop_watchdog_count": 4, "loop_watchdog_count": 0})
            assert ok.status_code == 200
            assert ok.json()["lead_loop_watchdog_count"] == 4

        lead_alerts: list[dict[str, Any]] = []
        for idx in range(4):
            res = reconcile_once(
                store,
                make_snap(),
                hc_reader=lambda _addr: wait_tail,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(minutes=10 + idx),
            )
            lead_alerts.extend(res["watchdog_alerts"])
        assert sorted(a["run_id"] for a in lead_alerts) == sorted([sub_lead_lbl["id"], child_ref_lead["id"]])
        assert all(a["type"] == "loop" and a["streak"] == 4 for a in lead_alerts)
    finally:
        store.close()
