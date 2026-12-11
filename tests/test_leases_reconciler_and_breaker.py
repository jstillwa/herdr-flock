"""Tests for bead ownership leases, reconciler renewal/expiry, and breaker escalation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import IdentityContext
from tests._hub_fixtures import LeaseFakeBd as _FakeBd
from tests._hub_fixtures import _snap_with_terms

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / "agents"


def test_reconciler_renews_live_leases_and_frees_bead_on_expiry(tmp_path: Path) -> None:
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    store = HubStore(tmp_path / "expiry.db", strict_identity=True)
    bd = _FakeBd(
        {
            "bd-live": {
                "title": "Healthy worker",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder", "project:alpha"],
            },
            "bd-exp": {
                "title": "Abandoned worker",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder", "project:alpha"],
            },
            "bd-closed": {
                "title": "Already closed bead",
                "status": "closed",
                "assignee": "coder",
                "labels": ["agent:coder"],
            },
        }
    )
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("bead_lease_sec", "120")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, r_live = store.create_run_intent(
            bead_id="bd-live",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            lead_addr="core:hub-core-1/t0",
        )
        store.update_run(r_live["id"], {"status": "running"})

        _, r_exp = store.create_run_intent(
            bead_id="bd-exp",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t2",
            lead_addr="core:hub-core-1/t0",
        )
        store.update_run(r_exp["id"], {"status": "running"})

        _, r_closed = store.create_run_intent(
            bead_id="bd-closed",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t3",
            lead_addr="core:hub-core-1/t0",
        )
        store.update_run(r_closed["id"], {"status": "running"})
        # Queue a stale dispatch message for bd-exp that must be cancelled on expiry
        store.post_message(
            from_addr="core:hub-core-1/t0",
            to_addr="core:hub-core-1/t2",
            body="pending dispatch",
            bead_id="bd-exp",
            run_id=r_exp["id"],
            kind="dispatch",
            status="queued",
        )

        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        # Reconcile at t0 with all 3 live -> all 3 leases renewed
        snap_all = _snap_with_terms(
            [
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {
                    "address": "t1",
                    "state": "live",
                    "status": "working",
                    "turn": 2,
                    "labels": {"team.run": r_live["id"]},
                },
                {"address": "t2", "state": "live", "status": "working", "turn": 1, "labels": {"team.run": r_exp["id"]}},
                {
                    "address": "t3",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "labels": {"team.run": r_closed["id"]},
                },
            ]
        )
        res0 = reconcile_once(
            store,
            snap_all,
            bd_client=bd,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0,
        )
        assert sorted(res0["leases_renewed"]) == ["bd-closed", "bd-exp", "bd-live"]
        assert res0["leases_expired"] == []

        # t2 & t3 disappear/crash at t0 + 60s; t1 stays live at t0 + 90s and t0 + 130s
        snap_only_live = _snap_with_terms(
            [
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {
                    "address": "t1",
                    "state": "live",
                    "status": "working",
                    "turn": 3,
                    "labels": {"team.run": r_live["id"]},
                },
                {"address": "t2", "state": "finished", "exit_code": 1, "labels": {"team.run": r_exp["id"]}},
                {"address": "t3", "state": "finished", "exit_code": 0, "labels": {"team.run": r_closed["id"]}},
            ]
        )
        reconcile_once(
            store,
            snap_only_live,
            bd_client=bd,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=60),
        )
        reconcile_once(
            store,
            snap_only_live,
            bd_client=bd,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=90),
        )
        # Before t0+120s expiry: bd-exp still active, bd-live renewed to t0+210s
        assert store.get_bead_lease("bd-exp")["status"] == "active"

        # Past t0+120s (at t0+125s): bd-exp and bd-closed expire; bd-live was renewed at t0+90s so stays active!
        res_exp = reconcile_once(
            store,
            snap_only_live,
            bd_client=bd,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=125),
        )
        assert res_exp["leases_renewed"] == ["bd-live"]
        assert {lease["bead_id"] for lease in res_exp["leases_expired"]} == {"bd-exp", "bd-closed"}

        # bd-live remains active and bound
        assert store.get_bead_lease("bd-live")["status"] == "active"
        assert store.get_run(r_live["id"])["status"] == "running"

        # bd-exp was freed automatically in hub and bd
        assert store.get_bead_lease("bd-exp")["status"] == "expired"
        assert store.get_run(r_exp["id"])["status"] == "aborted"
        assert store.get_run(r_exp["id"])["outcome"] == "lease_expired"
        assert bd.issues["bd-exp"]["status"] == "open"
        assert bd.issues["bd-exp"]["assignee"] is None
        assert "agent:coder" not in bd.issues["bd-exp"]["labels"]
        assert "stage:failed" not in bd.issues["bd-exp"]["labels"]
        assert any("Ownership lease expired" in c["text"] for c in bd.issues["bd-exp"]["comments"])
        exp_dispatches = store.list_messages(bead_id="bd-exp", status="failed")
        assert any(m["kind"] == "dispatch" and m["last_error"] == "lease_expired" for m in exp_dispatches)

        # bd-closed stayed closed (never reopened by release_issue)
        assert bd.issues["bd-closed"]["status"] == "closed"
        assert store.get_bead_lease("bd-closed")["status"] == "expired"
    finally:
        store.close()


def test_breaker_escalation_notify_interrupt_release_and_recovery_reset(tmp_path: Path) -> None:
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    store = HubStore(tmp_path / "breaker.db", strict_identity=True)
    bd = _FakeBd(
        {
            "bd-temp": {
                "title": "Stuck temp loop",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder"],
            },
            "bd-pers": {
                "title": "Stuck persistent worker",
                "status": "in_progress",
                "assignee": "reviewer",
                "labels": ["agent:reviewer"],
            },
            "bd-recover": {
                "title": "Recovering worker",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder"],
            },
        }
    )
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "60")
        store.set_setting("loop_watchdog_count", "2")
        store.set_setting("bead_lease_sec", "300")
        store.set_setting("breaker_interrupt_sec", "45")
        store.set_setting("breaker_release_sec", "45")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, r_temp = store.create_run_intent(
            bead_id="bd-temp",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            lead_addr="core:hub-core-1/t0",
            is_temp=True,
        )
        store.update_run(r_temp["id"], {"status": "running"})

        _, r_pers = store.create_run_intent(
            bead_id="bd-pers",
            agent="reviewer",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t2",
            lead_addr="core:hub-core-1/t0",
            is_temp=False,
        )
        store.update_run(r_pers["id"], {"status": "running"})

        _, r_rec = store.create_run_intent(
            bead_id="bd-recover",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t3",
            lead_addr="core:hub-core-1/t0",
            is_temp=True,
        )
        store.update_run(r_rec["id"], {"status": "running"})

        interrupts: list[str] = []
        tail_by_term = {"t1": "Error: stream idle timeout", "t2": "Working step A", "t3": "Looping line"}
        rec_status = "working"

        def reader(addr: str) -> str:
            return tail_by_term.get(addr, "")

        def snap() -> dict[str, Any]:
            return _snap_with_terms(
                [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {
                        "address": "t1",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                        "labels": {"team.run": r_temp["id"]},
                    },
                    {
                        "address": "t2",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                        "labels": {"team.run": r_pers["id"]},
                    },
                    {
                        "address": "t3",
                        "state": "live",
                        "status": rec_status,
                        "turn": 1,
                        "labels": {"team.run": r_rec["id"]},
                    },
                ]
            )

        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        # Tick 1 (t0): starts working & loop streak=1
        reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0,
        )
        # Advance t2's tail so t2 triggers working ceiling at t0+60s rather than loop at t0+30s
        tail_by_term["t2"] = "Working step B"

        # Tick 2 (t0+30s): t1 and t3 hit loop_watchdog_count=2 -> stage='notified'
        r_notify = reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=30),
        )
        assert {e["bead_id"] for e in r_notify["breaker_escalations"] if e["stage"] == "notified"} == {
            "bd-temp",
            "bd-recover",
        }
        assert store.get_bead_lease("bd-temp")["escalation_stage"] == "notified"
        assert store.get_bead_lease("bd-recover")["escalation_stage"] == "notified"
        assert interrupts == []

        # t3 recovers (changes status to idle, then working with fresh tail) before t0+75s
        rec_status = "idle"
        tail_by_term["t3"] = "Fresh progress output"
        tail_by_term["t2"] = "Working step B2"
        reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=50),
        )
        assert store.get_bead_lease("bd-recover")["escalation_stage"] == "none"

        # Tick 4 (t0+80s):
        # - bd-temp crosses 45s after notify (t0+30+45 = t0+75) -> INTERRUPTED!
        # - bd-pers crosses 60s working ceiling (changed tail each tick) -> NOTIFIED!
        tail_by_term["t2"] = "Working step C"
        rec_status = "working"
        r_int = reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=80),
        )
        assert interrupts == ["t1"]
        assert any(e["bead_id"] == "bd-temp" and e["stage"] == "interrupted" for e in r_int["breaker_escalations"])
        assert any(e["bead_id"] == "bd-pers" and e["stage"] == "notified" for e in r_int["breaker_escalations"])
        assert store.get_bead_lease("bd-temp")["escalation_stage"] == "interrupted"

        # Tick 5 (t0+130s):
        # - bd-temp crosses 45s after interrupt (t0+80+45 = t0+125) -> RELEASED!
        # - bd-pers crosses 45s after notify (t0+80+45 = t0+125) -> INTERRUPTED!
        tail_by_term["t2"] = "Working step D"
        r_rel = reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=130),
        )
        assert interrupts == ["t1", "t2"]
        assert any(e["bead_id"] == "bd-temp" and e["stage"] == "released" for e in r_rel["breaker_escalations"])
        assert any(e["bead_id"] == "bd-pers" and e["stage"] == "interrupted" for e in r_rel["breaker_escalations"])

        # bd-temp freed in hub & bd
        assert store.get_bead_lease("bd-temp")["status"] == "released"
        assert store.get_bead_lease("bd-temp")["release_reason"] == "breaker:loop"
        assert store.get_run(r_temp["id"])["status"] == "aborted"
        assert store.get_run(r_temp["id"])["outcome"] == "breaker_released"
        assert bd.issues["bd-temp"]["status"] == "open"
        assert bd.issues["bd-temp"]["assignee"] is None
        assert "agent:coder" not in bd.issues["bd-temp"]["labels"]

        # Tick 6 (t0+180s): bd-pers crosses 45s after interrupt -> RELEASED!
        # Persistent run stays running with bead_id='' while bd-pers is freed.
        tail_by_term["t2"] = "Working step E"
        r_pers_rel = reconcile_once(
            store,
            snap(),
            bd_client=bd,
            hc_reader=reader,
            hc_interrupter=interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=180),
        )
        assert any(e["bead_id"] == "bd-pers" and e["stage"] == "released" for e in r_pers_rel["breaker_escalations"])
        pers_row = store.get_run(r_pers["id"])
        assert pers_row["status"] == "running"
        assert pers_row["bead_id"] == ""
        assert bd.issues["bd-pers"]["status"] == "open"
        assert bd.issues["bd-pers"]["assignee"] is None
        assert "agent:reviewer" not in bd.issues["bd-pers"]["labels"]

        # bd-recover was never released
        assert store.get_bead_lease("bd-recover")["status"] == "active"
        assert bd.issues["bd-recover"]["status"] == "in_progress"
    finally:
        store.close()


def test_default_config_breaker_is_notify_only_no_interrupt_or_release(tmp_path: Path) -> None:
    """Default config (breaker_interrupt_sec=0, breaker_release_sec=0) keeps watchdogs notify-only."""
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    store = HubStore(tmp_path / "notify_only_default.db", strict_identity=True)
    bd = _FakeBd(
        {
            "bd-def-work": {
                "title": "Long working run",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder"],
            },
            "bd-def-loop": {
                "title": "Looping run with default settings",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder"],
            },
        }
    )
    try:
        # Use default breaker settings (0, 0) and default lease setting (300)
        rt = store.read_runtime_settings()
        assert rt.bead_lease_sec == 300
        assert rt.breaker_interrupt_sec == 0
        assert rt.breaker_release_sec == 0
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "60")
        store.set_setting("loop_watchdog_count", "2")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, r_work = store.create_run_intent(
            bead_id="bd-def-work",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            lead_addr="core:hub-core-1/t0",
        )
        store.update_run(r_work["id"], {"status": "running"})

        _, r_loop = store.create_run_intent(
            bead_id="bd-def-loop",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t2",
            lead_addr="core:hub-core-1/t0",
        )
        store.update_run(r_loop["id"], {"status": "running"})

        interrupts: list[str] = []
        t1_tail = "Working A"

        def reader(addr: str) -> str:
            if addr == "t1":
                return t1_tail
            return "Repeating error tail"

        t0 = datetime(2026, 5, 3, 12, 0, 0, tzinfo=UTC)
        for step, offset_sec in enumerate((0, 30, 60, 180, 400, 900)):
            t1_tail = f"Working step {step}"
            snap = _snap_with_terms(
                [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {
                        "address": "t1",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                        "labels": {"team.run": r_work["id"]},
                    },
                    {
                        "address": "t2",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                        "labels": {"team.run": r_loop["id"]},
                    },
                ]
            )
            res = reconcile_once(
                store,
                snap,
                bd_client=bd,
                hc_reader=reader,
                hc_interrupter=interrupts.append,
                hub_machine="core:hub-core-1",
                identity_ctx=id_ctx,
                strict_identity=True,
                now_ts=t0 + timedelta(seconds=offset_sec),
            )
            assert res["breaker_escalations"] == []
            assert res["leases_released"] == []

        assert interrupts == []
        # Lead still received notify-only alerts for both runs (coalesced at t0+60)
        all_msgs = store.list_messages()
        assert any("bd-def-work" in m["body"] and "continuously working" in m["body"] for m in all_msgs)
        assert any("bd-def-loop" in m["body"] and "possible loop" in m["body"] for m in all_msgs)
        # Both leases remained active & un-escalated, runs stayed running, beads stayed claimed
        for bid, rid in (("bd-def-work", r_work["id"]), ("bd-def-loop", r_loop["id"])):
            lease = store.get_bead_lease(bid)
            assert lease is not None
            assert lease["status"] == "active"
            assert lease["escalation_stage"] == "none"
            assert store.get_run(rid)["status"] == "running"
            assert bd.issues[bid]["status"] == "in_progress"
            assert bd.issues[bid]["assignee"] == "coder"

        # Even with escalation opted in, advancing turns during 'working' prevents false escalation
        store.set_setting("breaker_interrupt_sec", "30")
        store.set_setting("breaker_release_sec", "30")
        t_prog = t0 + timedelta(seconds=1000)
        for turn in (2, 3, 4):
            t1_tail = f"Advancing turn {turn}"
            snap_prog = _snap_with_terms(
                [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {
                        "address": "t1",
                        "state": "live",
                        "status": "working",
                        "turn": turn,
                        "labels": {"team.run": r_work["id"]},
                    },
                ]
            )
            res_p = reconcile_once(
                store,
                snap_prog,
                bd_client=bd,
                hc_reader=reader,
                hc_interrupter=interrupts.append,
                hub_machine="core:hub-core-1",
                identity_ctx=id_ctx,
                strict_identity=True,
                now_ts=t_prog + timedelta(seconds=45 * (turn - 2)),
            )
            assert not any(e["bead_id"] == "bd-def-work" for e in res_p["breaker_escalations"])
        assert interrupts == []
        assert store.get_bead_lease("bd-def-work")["status"] == "active"

        # Lead run (team.lead=1) uses lead_working_watchdog_sec for working breaker escalation too
        store.set_setting("working_watchdog_sec", "1800")
        store.set_setting("lead_working_watchdog_sec", "14400")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("breaker_interrupt_sec", "30")
        bd.issues["bd-sub-lead"] = {
            "title": "Sub-lead orchestration",
            "status": "in_progress",
            "assignee": "planner",
            "labels": ["agent:planner", "project:alpha"],
        }
        _, r_sub_lead = store.create_run_intent(
            bead_id="bd-sub-lead",
            agent="planner",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t4",
            lead_addr="core:hub-core-1/t0",
            is_temp=False,
        )
        store.update_run(r_sub_lead["id"], {"status": "running"})
        t_lead0 = t0 + timedelta(seconds=2000)
        for offset_sec in (0, 2100):
            lead_snap = _snap_with_terms(
                [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t4", "state": "live", "status": "working", "turn": 1},
                ]
            )
            lead_snap["terminals"][1]["labels"] = {"team.run": r_sub_lead["id"], "team.lead": "1"}
            res_lead = reconcile_once(
                store,
                lead_snap,
                bd_client=bd,
                hc_reader=reader,
                hc_interrupter=interrupts.append,
                hub_machine="core:hub-core-1",
                identity_ctx=id_ctx,
                strict_identity=True,
                now_ts=t_lead0 + timedelta(seconds=offset_sec),
            )
            assert not any(e["bead_id"] == "bd-sub-lead" for e in res_lead["breaker_escalations"])
        assert store.get_bead_lease("bd-sub-lead")["escalation_stage"] == "none"
    finally:
        store.close()


def test_lease_on_unobserved_machine_is_not_freed_on_expiry(tmp_path: Path) -> None:
    # A Desktop that is asleep or hc-disconnected cannot renew; its live run must keep the bead.
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    store = HubStore(tmp_path / "unobserved.db", strict_identity=True)
    bd = _FakeBd(
        {
            "bd-away": {
                "title": "Work on a sleeping laptop",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder", "project:alpha"],
            },
        }
    )
    try:
        store.set_setting("bead_lease_sec", "120")
        _, run = store.create_run_intent(
            bead_id="bd-away",
            agent="coder",
            machine="core:laptop-core-9",
            terminal="core:laptop-core-9/t5",
        )
        store.update_run(run["id"], {"status": "running"})
        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        code, _ = store.acquire_bead_lease(
            "bd-away", agent="coder", run_id=run["id"], machine="core:laptop-core-9", lease_sec=120, now_ts=t0
        )
        assert code == 200

        snap = _snap_with_terms([{"address": "t0", "state": "live", "status": "idle", "turn": 1}])
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=600),
        )
        assert res["leases_expired"] == []
        assert store.get_bead_lease("bd-away")["status"] == "active"
        assert store.get_run(run["id"])["status"] == "running"
        assert bd.issues["bd-away"]["assignee"] == "coder"
    finally:
        store.close()
