"""Tests for team-hub reconciler, self-healing, watchdog alerts, loop breakers, and shared poller."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.hub_server import (
    HubStore,
    create_app,
    reconcile_once,
)
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import (
    HUB_TOKEN,
    _asgi_client,
    _auth_headers,
)


def test_watchdog_suppresses_idle_on_activity_probe_and_reads_context_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = HubStore(tmp_path / "wd_activity.db")
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, w_sub = store.create_run_intent(
            bead_id="bd-sub",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_sub["id"], {"status": "running"})

        _, w_blk = store.create_run_intent(
            bead_id="bd-blk-act",
            agent="tester",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_blk["id"], {"status": "running"})

        _, w_remote = store.create_run_intent(
            bead_id="bd-remote-act",
            agent="coder",
            machine="remote-box",
            terminal="remote-box/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_remote["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        def make_snap(blk_status: str = "blocked") -> dict[str, Any]:
            return {
                "machines": [{"name": "remote-box", "state": "connected"}],
                "terminals": [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": "done", "turn": 1},
                    {"address": "t2", "state": "live", "status": blk_status, "turn": 1},
                    {"address": "remote-box/t1", "state": "live", "status": "done", "turn": 1},
                ],
            }

        # Bare "t1" activity belongs to hub_machine ("dev-host-1"), NOT "remote-box/t1";
        # "blocked" on t2 is NOT suppressed by bg_jobs.
        act_sub = {
            "t1": {"subagents": 1, "bg_jobs": 0},
            "dev-host-1/t1": {"subagents": 1, "bg_jobs": 0},
            "dev-host-1/t2": {"subagents": 0, "bg_jobs": 2},
        }
        reconcile_once(store, make_snap(), hub_machine="dev-host-1", activity_cache=act_sub, now_ts=t0)
        r_65 = reconcile_once(
            store,
            make_snap(),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            activity_cache=act_sub,
            now_ts=t0 + timedelta(seconds=65),
        )
        assert sorted(a["bead_id"] for a in r_65["watchdog_alerts"]) == ["bd-blk-act", "bd-remote-act"]
        assert store.get_run(w_sub["id"])["idle_since"] is None

        # Switch from subagents to bg_jobs -> still suppressed and idle_since stays None
        act_bg = {"dev-host-1/t1": {"subagents": 0, "bg_jobs": 1}}
        r_120 = reconcile_once(
            store,
            make_snap(blk_status="working"),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            activity_cache=act_bg,
            now_ts=t0 + timedelta(seconds=120),
        )
        assert r_120["watchdog_alerts"] == []
        assert store.get_run(w_sub["id"])["idle_since"] is None

        # Activity clears at t0+200s -> starts fresh 60s grace window, does NOT fire until t0+260s
        act_clear = {"dev-host-1/t1": {"subagents": 0, "bg_jobs": 0}}
        r_200 = reconcile_once(
            store,
            make_snap(blk_status="working"),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            activity_cache=act_clear,
            now_ts=t0 + timedelta(seconds=200),
        )
        assert r_200["watchdog_alerts"] == []
        assert store.get_run(w_sub["id"])["idle_since"] == (t0 + timedelta(seconds=200)).isoformat()

        r_250 = reconcile_once(
            store,
            make_snap(blk_status="working"),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            activity_cache=act_clear,
            now_ts=t0 + timedelta(seconds=250),
        )
        assert r_250["watchdog_alerts"] == []

        r_265 = reconcile_once(
            store,
            make_snap(blk_status="working"),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            activity_cache=act_clear,
            now_ts=t0 + timedelta(seconds=265),
        )
        assert [(a["type"], a["bead_id"]) for a in r_265["watchdog_alerts"]] == [("idle", "bd-sub")]
    finally:
        store.close()

    # Full-stack POST /reconcile passes ctx.activity_snapshot() to reconcile_once
    import json

    cwd_dir = tmp_path / "proj"
    cwd_dir.mkdir()
    pi_dir = tmp_path / "pi-subagents-uid-1000" / "async-subagent-runs" / "run-1"
    pi_dir.mkdir(parents=True)
    now_utc = datetime.now(UTC)
    (pi_dir / "status.json").write_text(
        json.dumps({"state": "running", "cwd": str(cwd_dir), "agent": "scout", "updatedAt": now_utc.isoformat()}),
        encoding="utf-8",
    )
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    app = create_app(
        db_path=tmp_path / "http_act.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        s = app.state.store
        _, lead2 = s.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        s.update_run(lead2["id"], {"status": "running"})
        _, worker2 = s.create_run_intent(
            bead_id="bd-http-sub",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        # Pre-seed an old idle_since so if activity were ignored, /reconcile would alert immediately
        s.update_run(
            worker2["id"],
            {
                "status": "running",
                "last_osc_status": "done",
                "last_turn": 1,
                "idle_since": (now_utc - timedelta(seconds=120)).isoformat(),
            },
        )
        resp = client.post(
            "/reconcile",
            json={
                "terminals": [
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": "done", "turn": 1, "agent": "pi", "cwd": str(cwd_dir)},
                ]
            },
            headers=_auth_headers(),
        )
        assert resp.status_code == 200
        assert resp.json()["watchdog_alerts"] == []
        assert s.get_run(worker2["id"])["idle_since"] is None


def test_watchdog_suppresses_idle_when_bead_has_open_children(tmp_path: Path) -> None:
    class _ChildrenBeadsClient:
        def __init__(self) -> None:
            self.children_open = True
            self.fail = False
            self.get_calls: list[str] = []

        def get_issue(
            self,
            bead_id: str,
            include_comments: bool = True,
            include_dependents: bool = False,
            brief_deps: bool = False,
        ) -> dict[str, Any]:
            self.get_calls.append(bead_id)
            if self.fail:
                raise RuntimeError("bd serve unreachable")
            if bead_id == "bd-parent-dep":
                return {
                    "id": bead_id,
                    "dependents": [
                        {
                            "id": "bd-parent-dep.1",
                            "status": "in_progress" if self.children_open else "closed",
                            "dependency_type": "parent-child",
                        },
                        {
                            "id": "bd-unrelated-blocker",
                            "status": "open",
                            "dependency_type": "blocks",
                        },
                    ],
                }
            return {"id": bead_id}

        def list_issues(self, all_issues: bool = False, parent: str | None = None, **_: Any) -> list[dict[str, Any]]:
            if self.fail:
                raise RuntimeError("bd serve unreachable")
            if parent == "bd-parent-list" and self.children_open:
                return [{"id": "bd-kid-1", "parent_id": "bd-parent-list", "status": "open"}]
            return []

    store = HubStore(tmp_path / "wd_children.db")
    bd = _ChildrenBeadsClient()
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _, w1 = store.create_run_intent(
            bead_id="bd-parent-dep",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w1["id"], {"status": "running"})
        _, w2 = store.create_run_intent(
            bead_id="bd-parent-list",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w2["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "t1", "state": "live", "status": "done", "turn": 1},
                {"address": "t2", "state": "live", "status": "idle", "turn": 1},
            ],
        )

        # Open children suppress both workers and keep idle_since cleared
        r1 = reconcile_once(store, snap, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        r2 = reconcile_once(store, snap, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=120))
        assert r1["watchdog_alerts"] == [] and r2["watchdog_alerts"] == []
        assert store.get_run(w1["id"])["idle_since"] is None
        assert store.get_run(w2["id"])["idle_since"] is None

        # Once children close at t0+130s, grace restarts fresh and fires 1 coalesced alert at t0+195s
        bd.children_open = False
        r3 = reconcile_once(store, snap, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=130))
        assert r3["watchdog_alerts"] == []
        assert store.get_run(w1["id"])["idle_since"] == (t0 + timedelta(seconds=130)).isoformat()

        r4 = reconcile_once(store, snap, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=180))
        assert r4["watchdog_alerts"] == []

        r5 = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=195),
        )
        assert sorted(a["bead_id"] for a in r5["watchdog_alerts"]) == ["bd-parent-dep", "bd-parent-list"]
        msgs = store.list_messages(status="queued")
        assert len(msgs) == 1
        assert "Watchdog (2 alerts):" in msgs[0]["body"]

        # bd_client errors fail open without crashing reconciler
        bd.fail = True
        r_err = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=210),
        )
        assert r_err["errors"] == []
    finally:
        store.close()


def test_watchdog_one_alert_per_idle_episode_across_turns_and_status_toggles(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "wd_episode.db")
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
            bead_id="bd-ep",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)

        def snap(status: str, turn: int) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": status, "turn": turn},
                ],
            )

        # Episode 1: enters done at t0; at t0+30s activity suppresses (clears idle_since);
        # resumes idle at t0+40s -> alerts once at t0+105s.
        reconcile_once(store, snap("done", 1), hub_machine="dev-host-1", now_ts=t0)
        reconcile_once(
            store,
            snap("done", 1),
            hub_machine="dev-host-1",
            activity_cache={"dev-host-1/t1": {"subagents": 0, "bg_jobs": 1}},
            now_ts=t0 + timedelta(seconds=30),
        )
        assert store.get_run(worker["id"])["idle_since"] is None
        reconcile_once(store, snap("idle", 1), hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=40))
        assert (
            reconcile_once(
                store,
                snap("idle", 1),
                hc_reader=lambda _: "tail",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=90),
            )["watchdog_alerts"]
            == []
        )

        r_ep1 = reconcile_once(
            store,
            snap("done", 1),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=105),
        )
        assert [a["type"] for a in r_ep1["watchdog_alerts"]] == ["idle"]

        # Same idle episode: turn advances (1 -> 2 -> 3) and status toggles done <-> idle without working
        # MUST NOT reset idle_since or emit a second alert!
        for dt_s, st, tr in ((120, "idle", 2), (190, "done", 2), (260, "idle", 3)):
            r_same = reconcile_once(
                store,
                snap(st, tr),
                hc_reader=lambda _: "tail",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=dt_s),
            )
            assert r_same["watchdog_alerts"] == []
            row = store.get_run(worker["id"])
            assert row is not None
            assert row["idle_since"] == (t0 + timedelta(seconds=40)).isoformat()
        assert len(store.list_messages(bead_id="bd-ep")) == 1

        # Resuming working (even at the same turn=3!) ends episode 1 and resets notified_idle_turn
        reconcile_once(store, snap("working", 3), hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=270))
        after_work = store.get_run(worker["id"])
        assert after_work is not None
        assert after_work["idle_since"] is None
        assert after_work["notified_idle_turn"] == -1

        # Episode 2 at same turn=3: starts grace at t0+280s -> alerts once at t0+345s
        reconcile_once(store, snap("done", 3), hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=280))
        r_ep2 = reconcile_once(
            store,
            snap("done", 3),
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=345),
        )
        assert [a["type"] for a in r_ep2["watchdog_alerts"]] == ["idle"]
        assert len(store.list_messages(bead_id="bd-ep")) == 2
    finally:
        store.close()


def test_watchdog_coalesces_alerts_per_lead_and_isolates_distinct_leads(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "wd_coalesce.db")
    try:
        _, lead_a = store.create_run_intent(
            bead_id="",
            agent="lead-a",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead_a["id"], {"status": "running"})
        _, lead_b = store.create_run_intent(
            bead_id="",
            agent="lead-b",
            machine="dev-host-1",
            terminal="dev-host-1/t9",
            is_temp=False,
        )
        store.update_run(lead_b["id"], {"status": "running"})

        # Lead A workers (mixing bare "t0" alias and "dev-host-1/t0")
        _, wa1 = store.create_run_intent(
            bead_id="bd-a1",
            agent="coder1",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="t0",
        )
        _, wa2 = store.create_run_intent(
            bead_id="bd-a2",
            agent="coder2",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        _, wa3 = store.create_run_intent(
            bead_id="bd-a3",
            agent="coder3",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        # Lead B workers
        _, wb1 = store.create_run_intent(
            bead_id="bd-b1",
            agent="rev1",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t9",
        )
        _, wb2 = store.create_run_intent(
            bead_id="bd-b2",
            agent="rev2",
            machine="dev-host-1",
            terminal="dev-host-1/t5",
            lead_addr="t9",
        )
        for r in (wa1, wa2, wa3, wb1, wb2):
            store.update_run(r["id"], {"status": "running"})

        t0 = datetime(2026, 4, 10, 12, 0, 0, tzinfo=UTC)
        snap_start = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "t9", "state": "live", "status": "idle", "turn": 1},
                {"address": "t1", "state": "live", "status": "done", "turn": 1},
                {"address": "t2", "state": "live", "status": "blocked", "turn": 1},
                {"address": "t3", "state": "live", "status": "working", "turn": 1},
                {"address": "t4", "state": "live", "status": "idle", "turn": 1},
                {"address": "t5", "state": "live", "status": "working", "turn": 1},
            ],
        )
        reconcile_once(store, snap_start, hub_machine="dev-host-1", now_ts=t0)

        snap_fire = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                {"address": "t9", "state": "live", "status": "idle", "turn": 1},
                {"address": "t1", "state": "live", "status": "done", "turn": 1},
                {"address": "t2", "state": "live", "status": "blocked", "turn": 1, "report": {"msg": "Permit?"}},
                {"address": "t3", "state": "finished", "exit_code": 1},
                {"address": "t4", "state": "live", "status": "idle", "turn": 1},
                {"address": "t5", "state": "live", "status": "error", "turn": 1, "report": {"msg": "Boom"}},
            ],
        )

        # Concurrent race across 6 threads emits strictly 1 coalesced message per lead
        barrier = threading.Barrier(6)
        results: list[dict[str, Any]] = []
        lock = threading.Lock()

        def worker_fn() -> None:
            barrier.wait()
            res = reconcile_once(
                store,
                snap_fire,
                hc_reader=lambda _: "tail",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=65),
            )
            with lock:
                results.append(res)

        threads = [threading.Thread(target=worker_fn) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        all_alerts = [a for r in results for a in r["watchdog_alerts"]]
        assert sorted(a["bead_id"] for a in all_alerts) == ["bd-a1", "bd-a2", "bd-a3", "bd-b1", "bd-b2"]

        queued = store.list_messages(status="queued")
        assert len(queued) == 2
        msg_a = next(m for m in queued if m["to_addr"] == "dev-host-1/t0")
        msg_b = next(m for m in queued if m["to_addr"] == "dev-host-1/t9")
        assert msg_a["to_agent"] == "lead-a"
        assert "Watchdog (3 alerts):" in msg_a["body"]
        assert all(bid in msg_a["body"] for bid in ("bd-a1", "bd-a2", "bd-a3"))
        assert msg_b["to_agent"] == "lead-b"
        assert "Watchdog (2 alerts):" in msg_b["body"]
        assert all(bid in msg_b["body"] for bid in ("bd-b1", "bd-b2"))
        assert {a["message_id"] for a in all_alerts if a["bead_id"].startswith("bd-a")} == {msg_a["id"]}
        assert {a["message_id"] for a in all_alerts if a["bead_id"].startswith("bd-b")} == {msg_b["id"]}
    finally:
        store.close()


def test_live_repro_multi_client_reconcile_screen_tail_and_alias_isolation(tmp_path: Path) -> None:
    """Regression for:
    1) Hub watchdog reading its own bare t24 for a client run (core:A/t24).
    2) Client B reconcile falsely marking Client A's live run (core:A/t34) exited.
    3) Foreign snapshot granting hub fake connectivity or triggering local activity probes.
    4) Hub delivering using its OWN alias map even when another observer used a different alias.
    """
    from herdr_team.identity import IdentityContext

    hub_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-H", "name": "hub-box"}},
        {
            "machines": [
                {"id": "client-a-core", "name": "hub-alias-for-a", "state": "connected"},
                {"id": "client-b-core", "name": "hub-alias-for-b", "state": "disconnected"},
            ]
        },
    )

    hub_hc_calls: list[list[str]] = []
    sent_calls: list[tuple[str, str]] = []
    read_calls: list[str] = []

    def hub_hc_runner(args: list[str]) -> dict[str, Any]:
        hub_hc_calls.append(list(args))
        return {"machines": [], "terminals": []}

    app = create_app(
        db_path=tmp_path / "live_repro.db",
        hub_token=HUB_TOKEN,
        hc_runner=hub_hc_runner,
        hc_sender=lambda addr, body: sent_calls.append((addr, body)) or (True, {"ok": True}),
        hc_reader=lambda addr: read_calls.append(addr) or "hub shell logout",
        identity_context=hub_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store: HubStore = app.state.store
        store.set_setting("working_watchdog_sec", "60")
        store.set_setting("loop_watchdog_count", "3")

        # Lead on Hub (core:hub-core-H/t0), worker A1 on core:client-a-core/t24, worker A2 on core:client-a-core/t34
        lead_r = client.post(
            "/runs/intent",
            json={"agent": "lead", "machine": "core:hub-core-H", "terminal": "core:hub-core-H/t0", "is_temp": False},
            headers=_auth_headers(),
        ).json()
        client.patch(f"/runs/{lead_r['id']}", json={"status": "running"}, headers=_auth_headers())

        w24 = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-24",
                "agent": "implementer",
                "machine": "core:client-a-core",
                "terminal": "core:client-a-core/t24",
                "lead_addr": "core:hub-core-H/t0",
            },
            headers=_auth_headers(),
        ).json()
        client.patch(f"/runs/{w24['id']}", json={"status": "running"}, headers=_auth_headers())

        w34 = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-34",
                "agent": "coder",
                "machine": "core:client-a-core",
                "terminal": "core:client-a-core/t34",
                "lead_addr": "core:hub-core-H/t0",
            },
            headers=_auth_headers(),
        ).json()
        client.patch(f"/runs/{w34['id']}", json={"status": "running"}, headers=_auth_headers())

        # 1. Reconcile from Client B (standalone peer) does NOT see Client A's runs -> leaves both running!
        now_utc = datetime.now(UTC)
        snap_b = {
            "identity_version": 1,
            "observer_machine": "core:client-b-core",
            "local_machine": "core:client-b-core",
            "captured_at": now_utc.isoformat(),
            "complete_machines": ["core:client-b-core"],
            "machines": [],
            "terminals": [
                {"address": "core:client-b-core/t99", "machine": "core:client-b-core", "state": "live", "pid": 999999},
            ],
        }
        rec_b = client.post("/reconcile", json=snap_b, headers=_auth_headers())
        assert rec_b.status_code == 200
        assert rec_b.json()["exited_unreported"] == []
        assert client.get(f"/runs/{w24['id']}", headers=_auth_headers()).json()["status"] == "running"
        assert client.get(f"/runs/{w34['id']}", headers=_auth_headers()).json()["status"] == "running"
        assert read_calls == []
        assert client.get("/activity", headers=_auth_headers()).json()["items"] == {}

        # 2. Client A's own reconcile reports t24 working across 4 ticks -> NEVER calls hc_reader on hub's t24!
        for step in range(4):
            snap_a = {
                "identity_version": 1,
                "observer_machine": "core:client-a-core",
                "local_machine": "core:client-a-core",
                "captured_at": (now_utc + timedelta(seconds=20 * step)).isoformat(),
                "complete_machines": ["core:client-a-core"],
                "machines": [],
                "terminals": [
                    {
                        "address": "core:client-a-core/t24",
                        "machine": "core:client-a-core",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                    },
                    {
                        "address": "core:client-a-core/t34",
                        "machine": "core:client-a-core",
                        "state": "live",
                        "status": "working",
                        "turn": 1,
                    },
                ],
            }
            res_a = reconcile_once(
                store,
                snap_a,
                hc_reader=lambda addr: read_calls.append(addr) or "hub shell logout",
                hub_machine="core:hub-core-H",
                identity_ctx=hub_ctx,
                strict_identity=True,
                now_ts=now_utc + timedelta(seconds=20 * step),
            )
            assert res_a["exited_unreported"] == []
        assert read_calls == []
        assert client.get(f"/runs/{w24['id']}", headers=_auth_headers()).json()["last_screen_sig"] == ""

        # 3. Foreign snapshot from Client A claiming core:client-b-core is connected to A
        #    MUST NOT grant Hub connectivity to core:client-b-core (disconnected on Hub)!
        client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "core:client-b-core/t12",
                "body": "stay deferred",
                "status": "queued",
            },
            headers=_auth_headers(),
        )
        client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "core:client-a-core/t24",
                "body": "via hub alias",
                "status": "queued",
            },
            headers=_auth_headers(),
        )
        foreign_snap = {
            "identity_version": 1,
            "observer_machine": "core:client-a-core",
            "local_machine": "core:client-a-core",
            "captured_at": now_utc.isoformat(),
            "complete_machines": ["core:client-a-core", "core:client-b-core"],
            "machines": [{"id": "core:client-b-core", "name": "a-alias-for-b", "state": "connected"}],
            "terminals": [
                {
                    "address": "core:client-a-core/t24",
                    "machine": "core:client-a-core",
                    "state": "live",
                    "status": "idle",
                },
                {
                    "address": "core:client-b-core/t12",
                    "machine": "core:client-b-core",
                    "state": "live",
                    "status": "idle",
                },
            ],
        }
        deliv = client.post("/messages/deliver", json=foreign_snap, headers=_auth_headers())
        assert deliv.status_code == 200
        d_json = deliv.json()
        # 1 coalesced working alert for core:hub-core-H/t0 + 1 deferred for core:client-b-core/t12
        assert d_json["skipped"] == 2
        assert [m["to_addr"] for m in d_json["delivered"]] == ["core:client-a-core/t24"]
        # Hub used its OWN alias ("hub-alias-for-a/t24"), NEVER a foreign alias or raw core: ID!
        assert sent_calls == [("hub-alias-for-a/t24", "via hub alias")]
        deferred_b = [
            m
            for m in client.get("/messages", headers=_auth_headers()).json()["items"]
            if m["to_addr"] == "core:client-b-core/t12"
        ]
        assert len(deferred_b) == 1 and deferred_b[0]["status"] == "queued" and deferred_b[0]["attempts"] == 0

        # 4. Alias rename on Hub updates routing transparently on next tick
        hub_ctx_renamed = IdentityContext.from_discovery(
            {"core": {"id": "hub-core-H", "name": "hub-box"}},
            {
                "machines": [
                    {"id": "client-a-core", "name": "hub-renamed-a", "state": "connected"},
                    {"id": "client-b-core", "name": "hub-alias-for-b", "state": "disconnected"},
                ]
            },
        )
        app.state.ctx.identity_context = hub_ctx_renamed
        client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "core:client-a-core/t24",
                "body": "after rename",
                "status": "queued",
            },
            headers=_auth_headers(),
        )
        deliv2 = client.post("/messages/deliver", json=foreign_snap, headers=_auth_headers())
        assert deliv2.status_code == 200
        assert sent_calls[-1] == ("hub-renamed-a/t24", "after rename")
