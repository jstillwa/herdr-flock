"""Tests for turn-0 idle watchdog and unanswered Lead request silence detection."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from herdr_team.hub_server import HubStore, reconcile_once
from herdr_team.identity import IdentityContext
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import RecordingBeadsClient


def _seed_lead(store: HubStore, *, machine: str = "dev-host-1", terminal: str = "dev-host-1/t0") -> dict[str, Any]:
    _, lead = store.create_run_intent(
        bead_id="",
        agent="lead",
        machine=machine,
        terminal=terminal,
        is_temp=False,
    )
    return store.update_run(lead["id"], {"status": "running"}) or lead


def _set_msg_times(store: HubStore, msg_id: str, *, created_at: str, delivered_at: str | None = None) -> None:
    with store._tx(bump_revision=False) as conn:
        if delivered_at is not None:
            conn.execute(
                "UPDATE messages SET created_at = ?, delivered_at = ? WHERE id = ?",
                (created_at, delivered_at, msg_id),
            )
        else:
            conn.execute("UPDATE messages SET created_at = ? WHERE id = ?", (created_at, msg_id))


def test_turn0_idle_bead_worker_alerts_and_respects_suppression(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "turn0_idle.db")
    try:
        lead = _seed_lead(store)
        t0 = datetime.now(UTC)

        _, w_stall = store.create_run_intent(
            bead_id="bd-turn0-stall",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_stall["id"], {"status": "running"})
        with store._tx(bump_revision=False) as conn:
            conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (t0.isoformat(), w_stall["id"]))

        _, w_sub = store.create_run_intent(
            bead_id="bd-turn0-sub",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_sub["id"], {"status": "running"})
        with store._tx(bump_revision=False) as conn:
            conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (t0.isoformat(), w_sub["id"]))

        _, w_parent = store.create_run_intent(
            bead_id="bd-turn0-parent",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_parent["id"], {"status": "running"})
        with store._tx(bump_revision=False) as conn:
            conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (t0.isoformat(), w_parent["id"]))

        class _ChildBd(RecordingBeadsClient):
            def get_issue(self, bead_id: str, **_: Any) -> dict[str, Any]:
                if bead_id == "bd-turn0-parent":
                    return {
                        "id": bead_id,
                        "dependents": [
                            {"id": "bd-turn0-parent.1", "status": "open", "dependency_type": "parent-child"}
                        ],
                    }
                return {"id": bead_id}

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": lead["id"]}},
                {"address": "t1", "state": "live", "status": "idle", "turn": 0, "labels": {"team.run": w_stall["id"]}},
                {"address": "t2", "state": "live", "status": "done", "turn": 0, "labels": {"team.run": w_sub["id"]}},
                {"address": "t3", "state": "live", "status": "idle", "turn": 0, "labels": {"team.run": w_parent["id"]}},
            ]
        )

        # Too early (30s < 60s): no alert
        r_early = reconcile_once(
            store,
            snap,
            bd_client=_ChildBd(),
            hc_reader=lambda _: "Trust this folder?",
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t2": {"subagents": 1, "bg_jobs": 0}},
            now_ts=t0 + timedelta(seconds=30),
        )
        assert r_early["watchdog_alerts"] == []

        # Past idle_watchdog_sec (65s): only w_stall alerts; w_sub & w_parent stay suppressed
        r_fire = reconcile_once(
            store,
            snap,
            bd_client=_ChildBd(),
            hc_reader=lambda _: "Trust this folder?",
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t2": {"subagents": 1, "bg_jobs": 0}},
            now_ts=t0 + timedelta(seconds=65),
        )
        assert [(a["type"], a["bead_id"], a["turn"]) for a in r_fire["watchdog_alerts"]] == [
            ("idle", "bd-turn0-stall", 0)
        ]
        updated_stall = store.get_run(w_stall["id"])
        assert updated_stall is not None and updated_stall["notified_idle_turn"] == 0

        # Repeated reconcile at turn 0 produces no duplicate
        r_dup = reconcile_once(
            store,
            snap,
            bd_client=_ChildBd(),
            hc_reader=lambda _: "Trust this folder?",
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t2": {"subagents": 1, "bg_jobs": 0}},
            now_ts=t0 + timedelta(seconds=120),
        )
        assert r_dup["watchdog_alerts"] == []
    finally:
        store.close()


def test_persistent_teammate_silence_fires_once_per_request_and_rearms_on_new_request(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "silence_persistent.db")
    try:
        lead = _seed_lead(store)
        _, teammate = store.create_run_intent(
            bead_id="",
            agent="eastofwest",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(teammate["id"], {"status": "running"})

        t0 = datetime.now(UTC)
        req1 = store.post_message(
            from_addr="t0",
            to_addr="dev-host-1/t2",
            body="Please audit src/foo.py and report back.",
            kind="request",
            status="delivered",
        )
        _set_msg_times(store, req1["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 3, "labels": {"team.run": lead["id"]}},
                {
                    "address": "t2",
                    "state": "live",
                    "status": "idle",
                    "turn": 2,
                    "labels": {"team.run": teammate["id"]},
                },
            ]
        )

        # At 45s: below 60s threshold -> no alert
        r1 = reconcile_once(store, snap, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=45))
        assert r1["watchdog_alerts"] == []

        # Concurrent race at 65s: strictly 1 silence alert and 1 queued notice
        barrier = threading.Barrier(4)
        results: list[dict[str, Any]] = []
        lock = threading.Lock()

        def _worker() -> None:
            barrier.wait()
            res = reconcile_once(
                store,
                snap,
                hc_reader=lambda _: "idle prompt",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=65),
            )
            with lock:
                results.append(res)

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        all_alerts = [a for r in results for a in r["watchdog_alerts"]]
        assert len(all_alerts) == 1
        alert1 = all_alerts[0]
        assert alert1["type"] == "silence"
        assert alert1["request_msg_id"] == req1["id"]
        assert alert1["agent"] == "eastofwest"
        assert alert1["status"] == "idle"
        assert alert1["elapsed_s"] == 65

        teammate_after_1 = store.get_run(teammate["id"])
        assert teammate_after_1 is not None
        assert teammate_after_1["notified_request_msg_id"] == req1["id"]

        queued = store.list_messages(status="queued")
        assert len(queued) == 1
        assert queued[0]["to_addr"] == "dev-host-1/t0"
        assert "eastofwest" in queued[0]["body"]
        assert "dev-host-1/t2" in queued[0]["body"]
        assert "status=idle" in queued[0]["body"]
        assert "65s" in queued[0]["body"]
        assert req1["id"] in queued[0]["body"]
        assert "Please audit src/foo.py" in queued[0]["body"]

        # Subsequent tick (even after briefly working and going done without replying) does NOT duplicate req1
        reconcile_once(
            store,
            realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 3},
                    {"address": "t2", "state": "live", "status": "working", "turn": 3},
                ]
            ),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=80),
        )
        r_no_dup = reconcile_once(
            store,
            realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 3},
                    {"address": "t2", "state": "live", "status": "done", "turn": 3},
                ]
            ),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=150),
        )
        assert r_no_dup["watchdog_alerts"] == []

        # Second Lead request arrives at t0 + 200s while teammate remains idle -> fires once for req2
        t2_req = t0 + timedelta(seconds=200)
        req2 = store.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t2",
            body="Second follow-up check on foo.py",
            kind="request",
            status="delivered",
        )
        _set_msg_times(store, req2["id"], created_at=t2_req.isoformat(), delivered_at=t2_req.isoformat())

        assert (
            reconcile_once(store, snap, hub_machine="dev-host-1", now_ts=t2_req + timedelta(seconds=40))[
                "watchdog_alerts"
            ]
            == []
        )
        r_req2 = reconcile_once(
            store,
            snap,
            hc_reader=lambda _: "still idle",
            hub_machine="dev-host-1",
            now_ts=t2_req + timedelta(seconds=65),
        )
        assert [(a["type"], a["request_msg_id"]) for a in r_req2["watchdog_alerts"]] == [("silence", req2["id"])]
        teammate_after_2 = store.get_run(teammate["id"])
        assert teammate_after_2 is not None and teammate_after_2["notified_request_msg_id"] == req2["id"]
    finally:
        store.close()


def test_bead_worker_already_idle_notified_still_alerts_on_new_lead_request(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "bead_follow_up.db")
    try:
        lead = _seed_lead(store)
        _, worker = store.create_run_intent(
            bead_id="bd-follow",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        t0 = datetime.now(UTC)
        store.update_run(worker["id"], {"status": "running"})
        store.update_run_activity(
            worker["id"],
            last_turn=1,
            last_osc_status="idle",
            idle_since=t0.isoformat(),
            notified_idle_turn=1,
        )

        # Lead sends follow-up request while worker stays idle (notified_idle_turn remains >= 0)
        t_req = t0 + timedelta(seconds=100)
        req = store.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t1",
            body="Please run pytest and finish.",
            bead_id="bd-follow",
            run_id=worker["id"],
            kind="request",
            status="delivered",
        )
        _set_msg_times(store, req["id"], created_at=t_req.isoformat(), delivered_at=t_req.isoformat())

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 2, "labels": {"team.run": lead["id"]}},
                {"address": "t1", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": worker["id"]}},
            ]
        )
        res = reconcile_once(store, snap, hub_machine="dev-host-1", now_ts=t_req + timedelta(seconds=65))
        assert [(a["type"], a["request_msg_id"]) for a in res["watchdog_alerts"]] == [("silence", req["id"])]
    finally:
        store.close()


def test_silence_suppressions_and_exclusions(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "silence_suppressions.db")
    try:
        lead = _seed_lead(store)
        t0 = datetime.now(UTC)

        def _mk_teammate(term_bare: str, *, agent: str = "coder", is_lead: bool = False) -> dict[str, Any]:
            _, run = store.create_run_intent(
                bead_id="",
                agent=agent,
                machine="dev-host-1",
                terminal=f"dev-host-1/{term_bare}",
                lead_addr="dev-host-1/t0",
                is_temp=False,
            )
            upd = store.update_run(run["id"], {"status": "running"}) or run
            if is_lead:
                upd["is_lead"] = True
            return upd

        w_msg_reply = _mk_teammate("t1")
        w_q_reply = _mk_teammate("t2")
        w_working = _mk_teammate("t3")
        w_subagent = _mk_teammate("t4")
        w_queued = _mk_teammate("t5")
        w_non_req = _mk_teammate("t6")
        w_worked_then_idle = _mk_teammate("t7")
        w_lead_role = _mk_teammate("t8", agent="sublead")

        # 1. t1 received Lead request, then replied via message -> suppressed
        r1 = store.post_message(from_addr="dev-host-1/t0", to_addr="dev-host-1/t1", body="Do A", kind="request")
        _set_msg_times(store, r1["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())
        rep1 = store.post_message(from_addr="t1", to_addr="dev-host-1/t0", body="Ack, working", kind="report")
        _set_msg_times(
            store,
            rep1["id"],
            created_at=(t0 + timedelta(seconds=10)).isoformat(),
            delivered_at=(t0 + timedelta(seconds=10)).isoformat(),
        )

        # 2. t2 received Lead request, then asked a question -> suppressed
        r2 = store.post_message(from_addr="dev-host-1/t0", to_addr="dev-host-1/t2", body="Do B", kind="request")
        _set_msg_times(store, r2["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())
        q2 = store.create_question(
            bead_id="", question="Which branch?", terminal="dev-host-1/t2", run_id=w_q_reply["id"]
        )
        with store._tx(bump_revision=False) as conn:
            conn.execute(
                "UPDATE questions SET created_at = ? WHERE id = ?",
                ((t0 + timedelta(seconds=15)).isoformat(), q2["id"]),
            )

        # 3. t3, t4, t5 received Lead requests (suppressed by working / subagents / queued msg)
        for term in ("t3", "t4", "t5", "t8"):
            m = store.post_message(from_addr="dev-host-1/t0", to_addr=f"dev-host-1/{term}", body="Do X", kind="request")
            _set_msg_times(store, m["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())
        store.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t5",
            body="Pending queued msg",
            kind="note",
            status="queued",
        )

        # 4. t6 received human/note/report/dispatch/peer messages -> must NOT trigger silence
        for f_addr, knd in (
            ("human", "request"),
            ("dev-host-1/t0", "note"),
            ("dev-host-1/t0", "report"),
            ("dev-host-1/t0", "dispatch"),
            ("dev-host-1/t9", "request"),
        ):
            m = store.post_message(from_addr=f_addr, to_addr="dev-host-1/t6", body="Ignore me", kind=knd)
            _set_msg_times(store, m["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())

        # 5. t7 received request while working, later goes idle at t0+50 -> uses max(delivered_at, idle_since)
        r7 = store.post_message(from_addr="dev-host-1/t0", to_addr="dev-host-1/t7", body="Do 7", kind="request")
        _set_msg_times(store, r7["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())

        snap_init = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": lead["id"]}},
                {
                    "address": "t1",
                    "state": "live",
                    "status": "idle",
                    "turn": 1,
                    "labels": {"team.run": w_msg_reply["id"]},
                },
                {
                    "address": "t2",
                    "state": "live",
                    "status": "idle",
                    "turn": 1,
                    "labels": {"team.run": w_q_reply["id"]},
                },
                {
                    "address": "t3",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "labels": {"team.run": w_working["id"]},
                },
                {
                    "address": "t4",
                    "state": "live",
                    "status": "idle",
                    "turn": 1,
                    "labels": {"team.run": w_subagent["id"]},
                },
                {"address": "t5", "state": "live", "status": "idle", "turn": 1, "labels": {"team.run": w_queued["id"]}},
                {
                    "address": "t6",
                    "state": "live",
                    "status": "done",
                    "turn": 1,
                    "labels": {"team.run": w_non_req["id"]},
                },
                {
                    "address": "t7",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "labels": {"team.run": w_worked_then_idle["id"]},
                },
                {
                    "address": "t8",
                    "state": "live",
                    "status": "idle",
                    "turn": 1,
                    "labels": {"team.run": w_lead_role["id"]},
                },
            ]
        )
        reconcile_once(
            store,
            snap_init,
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t4": {"subagents": 1, "bg_jobs": 0}},
            agent_roles={"sublead": "lead"},
            now_ts=t0 + timedelta(seconds=10),
        )

        # t7 transitions from working to idle at t0+50s
        snap_t50 = realistic_snapshot(
            terminals=[
                *(t for t in snap_init["terminals"] if t["address"] != "t7"),
                {
                    "address": "t7",
                    "state": "live",
                    "status": "idle",
                    "turn": 2,
                    "labels": {"team.run": w_worked_then_idle["id"]},
                },
            ]
        )
        r_50 = reconcile_once(
            store,
            snap_t50,
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t4": {"subagents": 1, "bg_jobs": 0}},
            agent_roles={"sublead": "lead"},
            now_ts=t0 + timedelta(seconds=50),
        )
        assert r_50["watchdog_alerts"] == []

        r_65 = reconcile_once(
            store,
            snap_t50,
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t4": {"subagents": 1, "bg_jobs": 0}},
            agent_roles={"sublead": "lead"},
            now_ts=t0 + timedelta(seconds=65),
        )
        # At t0+65s, t7 has only been idle since t0+50s (15s < 60s), and all others are suppressed/excluded!
        assert r_65["watchdog_alerts"] == []

        # At t0+115s (65s after t7 entered idle at t0+50s), ONLY t7 fires!
        r_115 = reconcile_once(
            store,
            snap_t50,
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t4": {"subagents": 1, "bg_jobs": 0}},
            agent_roles={"sublead": "lead"},
            now_ts=t0 + timedelta(seconds=115),
        )
        assert [(a["type"], a["run_id"]) for a in r_115["watchdog_alerts"]] == [("silence", w_worked_then_idle["id"])]
    finally:
        store.close()


def test_silence_canonical_identity_aliases_and_watchdog_report_exclusion(tmp_path: Path) -> None:
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-1", "name": "hub-box"}},
        {"machines": [{"id": "peer-1", "name": "worker-box", "state": "connected"}]},
    )
    store = HubStore(tmp_path / "silence_canon.db", strict_identity=True)
    try:
        _seed_lead(store, machine="core:hub-1", terminal="core:hub-1/t0")
        _, worker = store.create_run_intent(
            bead_id="bd-wd-excl",
            agent="coder",
            machine="core:peer-1",
            terminal="core:peer-1/t4",
            lead_addr="core:hub-1/t0",
            is_temp=False,
        )
        t0 = datetime.now(UTC)
        store.update_run(worker["id"], {"status": "running"})
        store.update_run_activity(
            worker["id"],
            last_turn=1,
            last_osc_status="idle",
            idle_since=t0.isoformat(),
            notified_idle_turn=1,
        )

        # Lead request delivered using canonical addr
        req = store.post_message(
            from_addr="core:hub-1/t0",
            to_addr="core:peer-1/t4",
            body="Respond to this check",
            bead_id="bd-wd-excl",
            kind="request",
            status="delivered",
        )
        _set_msg_times(store, req["id"], created_at=t0.isoformat(), delivered_at=t0.isoformat())

        # Watchdog's own prior report with from_addr=core:peer-1/t4 MUST NOT suppress silence detection
        wd_msg = store.post_message(
            from_addr="core:peer-1/t4",
            to_addr="core:hub-1/t0",
            body="[kind=report: terminal, do not reply with ack] Watchdog: coder (core:peer-1/t4) stopped at turn 1",
            bead_id="bd-wd-excl",
            kind="report",
            status="delivered",
        )
        _set_msg_times(
            store,
            wd_msg["id"],
            created_at=(t0 + timedelta(seconds=5)).isoformat(),
            delivered_at=(t0 + timedelta(seconds=5)).isoformat(),
        )

        snap = {
            "identity_version": 1,
            "observer_machine": "core:hub-1",
            "local_machine": "core:hub-1",
            "captured_at": (t0 + timedelta(seconds=70)).isoformat(),
            "complete_machines": ["core:hub-1", "core:peer-1"],
            "machines": [{"id": "core:peer-1", "name": "worker-box", "state": "connected"}],
            "terminals": [
                {"address": "core:hub-1/t0", "machine": "core:hub-1", "state": "live", "status": "idle", "turn": 1},
                {
                    "address": "core:peer-1/t4",
                    "machine": "core:peer-1",
                    "state": "live",
                    "status": "done",
                    "turn": 1,
                    "labels": {"team.run": worker["id"]},
                },
            ],
        }
        res = reconcile_once(
            store,
            snap,
            hub_machine="core:hub-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=70),
        )
        assert [(a["type"], a["request_msg_id"]) for a in res["watchdog_alerts"]] == [("silence", req["id"])]
    finally:
        store.close()
