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
    RecordingBeadsClient,
    _asgi_client,
    _auth_headers,
    _StatefulBeadsClient,
)


def test_reconciler_behavior_across_osc_exit_invisible_and_over_500_history(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "reconcile.db")
    bd = RecordingBeadsClient()
    try:
        # Seed >500 historical completed runs first so active runs sit beyond any 500-row cap
        for idx in range(520):
            code, r = store.create_run_intent(
                bead_id=f"hist-{idx}",
                agent="coder",
                machine="dev-host-1",
                max_concurrent_runs=1000,
            )
            assert code == 201
            store.update_run(r["id"], {"status": "completed", "outcome": "done"})

        _, r_live_done = store.create_run_intent(
            bead_id="bd-live-done",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            max_concurrent_runs=100,
        )
        store.update_run(r_live_done["id"], {"status": "running"})

        _, r_live_idle = store.create_run_intent(
            bead_id="bd-live-idle",
            agent="planner",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            max_concurrent_runs=100,
        )
        store.update_run(r_live_idle["id"], {"status": "running"})

        _, r_finished = store.create_run_intent(
            bead_id="bd-finished",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            max_concurrent_runs=100,
        )
        store.update_run(r_finished["id"], {"status": "running"})

        _, r_missing = store.create_run_intent(
            bead_id="bd-missing",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            max_concurrent_runs=100,
        )
        store.update_run(r_missing["id"], {"status": "running"})

        _, r_invisible = store.create_run_intent(
            bead_id="bd-invisible",
            agent="coder",
            machine="offline-box",
            terminal="offline-box/t1",
            max_concurrent_runs=100,
        )
        store.update_run(r_invisible["id"], {"status": "running"})

        snapshot = realistic_snapshot(
            machines=[
                {"name": "dev-host-1", "state": "connected"},
                {"name": "offline-box", "state": "disconnected"},
            ],
            terminals=[
                {
                    "address": "dev-host-1/t1",
                    "state": "live",
                    "status": "done",
                    "agent": "claude",
                    "labels": {"team.run": r_live_done["id"]},
                },
                {
                    "address": "dev-host-1/t2",
                    "state": "live",
                    "status": "idle",
                    "agent": "claude",
                    "labels": {"team.run": r_live_idle["id"]},
                },
                {
                    "address": "dev-host-1/t3",
                    "state": "finished",
                    "exit_code": 137,
                    "agent": "claude",
                    "labels": {"team.run": r_finished["id"]},
                },
            ],
        )

        later_ts = datetime.now(UTC) + timedelta(seconds=20)
        res = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=later_ts)
        exited_ids = {r["id"] for r in res["exited_unreported"]}
        assert exited_ids == {r_finished["id"], r_missing["id"]}

        # Live OSC done/idle stay running
        assert store.get_run(r_live_done["id"])["status"] == "running"
        assert store.get_run(r_live_idle["id"])["status"] == "running"

        # Invisible remote machine stays running
        assert store.get_run(r_invisible["id"])["status"] == "running"

        # Finished & missing runs marked exited_unreported, labeled failed, commented
        fin_row = store.get_run(r_finished["id"])
        assert fin_row["status"] == "exited_unreported"
        assert fin_row["exit_code"] == 137

        miss_row = store.get_run(r_missing["id"])
        assert miss_row["status"] == "exited_unreported"

        assert ("bd-finished", "stage:failed") in bd.labels
        assert ("bd-missing", "stage:failed") in bd.labels
        assert len(bd.comments) == 2
        assert any("dev-host-1/t3" in text and "137" in text for bid, text in bd.comments if bid == "bd-finished")
        assert any("dev-host-1/t4" in text for bid, text in bd.comments if bid == "bd-missing")

        # Repeated reconcile posts zero duplicate comments/labels
        res2 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=later_ts)
        assert res2["exited_unreported"] == []
        assert len(bd.comments) == 2
        assert len(bd.labels) == 2
    finally:
        store.close()


def test_concurrent_reconcile_never_posts_duplicate_bd_comments(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "concurrent.db")
    bd = RecordingBeadsClient()
    try:
        _, run = store.create_run_intent(
            bead_id="bd-race",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t9",
        )
        store.update_run(run["id"], {"status": "running"})

        snapshot = realistic_snapshot(
            machines=[{"name": "dev-host-1", "state": "connected"}],
            terminals=[
                {
                    "address": "dev-host-1/t9",
                    "state": "finished",
                    "exit_code": 1,
                    "labels": {"team.run": run["id"]},
                }
            ],
        )

        barrier = threading.Barrier(6)
        results: list[dict[str, Any]] = []
        results_lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            r = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1")
            with results_lock:
                results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        total_transitioned = sum(len(r["exited_unreported"]) for r in results)
        assert total_transitioned == 1
        assert bd.labels == [("bd-race", "stage:failed")]
        assert len(bd.comments) == 1
    finally:
        store.close()


def test_reconcile_running_grace_and_self_healing(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "grace_heal.db")
    try:
        # (a) running_grace_sec protects transient missing/shell runs up to 15s,
        # while still marking explicit finished / mismatched-run terminals immediately.
        _, r_missing = store.create_run_intent(
            bead_id="bd-miss",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
        )
        _, r_shell = store.create_run_intent(
            bead_id="bd-shell",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
        )
        _, r_finished = store.create_run_intent(
            bead_id="bd-fin",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
        )
        # Note: r_other ("labels": {"team.run": "unrelated-run-id"}) removed because real
        # `hc ls --all --json` omits terminal `labels` on running runs.
        for r in (r_missing, r_shell, r_finished):
            store.update_run(r["id"], {"status": "running"})

        started_dt = max(datetime.fromisoformat(r["started_at"]) for r in (r_missing, r_shell, r_finished))
        snap_grace = realistic_snapshot(
            machines=[{"name": "dev-host-1", "state": "connected"}],
            terminals=[
                {"address": "dev-host-1/t2", "state": "live", "agent": "bash"},
                {
                    "address": "dev-host-1/t3",
                    "state": "finished",
                    "exit_code": 137,
                    "agent": "claude",
                },
            ],
        )

        early = reconcile_once(
            store,
            snap_grace,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=started_dt + timedelta(seconds=3),
        )
        early_exited = {r["id"] for r in early["exited_unreported"]}
        assert early_exited == {r_finished["id"]}
        assert store.get_run(r_missing["id"])["status"] == "running"
        assert store.get_run(r_shell["id"])["status"] == "running"
        assert store.get_run(r_finished["id"])["status"] == "exited_unreported"

        late = reconcile_once(
            store,
            snap_grace,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=started_dt + timedelta(seconds=16),
        )
        late_exited = {r["id"] for r in late["exited_unreported"]}
        assert late_exited == {r_missing["id"], r_shell["id"]}
        assert store.get_run(r_missing["id"])["status"] == "exited_unreported"
        assert store.get_run(r_shell["id"])["status"] == "exited_unreported"

        # (b) Self-healing: live non-shell terminals heal false-positive exited_unreported
        # runs back to running (clearing ended_at/exit_code), while finished/shell do not.
        # Note: r_no_heal_other ("labels": {"team.run": "some-other-run"}) removed because real
        # `hc ls --all --json` omits terminal `labels` on exited/live non-starting runs.
        _, r_heal_match = store.create_run_intent(
            bead_id="bd-h1",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t10",
        )
        _, r_heal_unlabeled = store.create_run_intent(
            bead_id="bd-h2",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t11",
        )
        _, r_no_heal_fin = store.create_run_intent(
            bead_id="bd-nh1",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t12",
        )
        _, r_no_heal_shell = store.create_run_intent(
            bead_id="bd-nh2",
            agent="greta",
            machine="dev-host-1",
            terminal="dev-host-1/t13",
        )
        for idx_num, r in enumerate(
            (r_heal_match, r_heal_unlabeled, r_no_heal_fin, r_no_heal_shell),
            start=1,
        ):
            store.transition_active_run_exited(
                r["id"],
                ended_at="2026-04-10T12:00:00Z",
                exit_code=idx_num,
            )

        snap_heal = realistic_snapshot(
            machines=[{"name": "dev-host-1", "state": "connected"}],
            terminals=[
                {
                    "address": "dev-host-1/t10",
                    "state": "live",
                    "status": "done",
                    "agent": "claude",
                },
                {
                    "address": "dev-host-1/t11",
                    "state": "live",
                    "status": "working",
                    "agent": "pi",
                },
                {
                    "address": "dev-host-1/t12",
                    "state": "finished",
                    "exit_code": 1,
                    "agent": "claude",
                },
                {
                    "address": "dev-host-1/t13",
                    "state": "live",
                    "agent": "zsh",
                },
            ],
        )

        res_heal = reconcile_once(
            store,
            snap_heal,
            hub_machine="dev-host-1",
            now_ts=started_dt + timedelta(seconds=20),
        )
        healed_ids = {r["id"] for r in res_heal["healed_runs"]}
        assert healed_ids == {r_heal_match["id"], r_heal_unlabeled["id"]}

        for healed_id in (r_heal_match["id"], r_heal_unlabeled["id"]):
            row = store.get_run(healed_id)
            assert row is not None
            assert row["status"] == "running"
            assert row["ended_at"] is None
            assert row["exit_code"] is None

        # Calling heal_exited_run on an already-running run returns None (atomic guard)
        assert store.heal_exited_run(r_heal_match["id"]) is None

        for unhealed_id in (r_no_heal_fin["id"], r_no_heal_shell["id"]):
            row = store.get_run(unhealed_id)
            assert row is not None
            assert row["status"] == "exited_unreported"
            assert row["ended_at"] == "2026-04-10T12:00:00Z"
            assert row["exit_code"] is not None
    finally:
        store.close()


def test_post_reconcile_applies_default_grace_and_rejects_partial_snapshots(tmp_path: Path) -> None:
    bd = RecordingBeadsClient()
    app = create_app(
        db_path=tmp_path / "reconcile_grace_http.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=lambda _: {},
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        # Seed lead + new local worker run (real hc ls shape: bare terminal IDs, machine='local')
        r_lead = client.post(
            "/runs/intent",
            json={
                "bead_id": "",
                "agent": "lead",
                "machine": "local",
                "terminal": "t1g",
                "is_temp": False,
            },
            headers=_auth_headers(),
        )
        assert r_lead.status_code == 201
        lead_id = r_lead.json()["id"]
        assert client.patch(f"/runs/{lead_id}", json={"status": "running"}, headers=_auth_headers()).status_code == 200

        r_new = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-new-grace",
                "agent": "implementer",
                "machine": "local",
                "terminal": "t1h",
                "lead_addr": "t1g",
            },
            headers=_auth_headers(),
        )
        assert r_new.status_code == 201
        new_id = r_new.json()["id"]
        assert client.patch(f"/runs/{new_id}", json={"status": "running"}, headers=_auth_headers()).status_code == 200

        rev_before = app.state.store.revision

        # 1. Partial/malformed snapshots (missing or non-list terminals) return 400 and change nothing
        for bad_payload in (
            {},
            {"machines": []},
            {"terminals": None},
            {"terminals": "t1g"},
            {"terminals": {"t1g": {}}},
        ):
            r_bad = client.post("/reconcile", json=bad_payload, headers=_auth_headers())
            assert r_bad.status_code == 400
            assert r_bad.json()["detail"] == "terminals_must_be_list"

        # Empty body falling back to hc_runner returning {} (missing terminals) also returns 400
        r_empty_hc = client.post("/reconcile", headers=_auth_headers())
        assert r_empty_hc.status_code == 400

        assert app.state.store.revision == rev_before
        assert app.state.activity_cache == {}
        assert client.get(f"/runs/{new_id}", headers=_auth_headers()).json()["status"] == "running"
        assert client.get("/messages", headers=_auth_headers()).json()["items"] == []
        assert bd.labels == []
        assert bd.comments == []

        # 2. Real hc ls shape (no labels, no local_machine) missing the new run within 15s grace
        partial_live_snap = {
            "machines": [],
            "terminals": [
                {"address": "t1g", "state": "live", "status": "idle", "agent": "pi"},
            ],
        }
        r_early = client.post("/reconcile", json=partial_live_snap, headers=_auth_headers())
        assert r_early.status_code == 200
        early_body = r_early.json()
        assert early_body["exited_unreported"] == []
        assert early_body["watchdog_alerts"] == []
        assert client.get(f"/runs/{new_id}", headers=_auth_headers()).json()["status"] == "running"
        assert client.get("/messages", headers=_auth_headers()).json()["items"] == []
        assert bd.labels == []
        assert bd.comments == []

        # 3. Same missing run older than the 15s default grace -> exited_unreported, notice, bd label/comment
        started_dt = datetime.fromisoformat(client.get(f"/runs/{new_id}", headers=_auth_headers()).json()["started_at"])
        app.state.ctx.now_ts = started_dt + timedelta(seconds=20)
        r_late = client.post("/reconcile", json=partial_live_snap, headers=_auth_headers())
        assert r_late.status_code == 200
        late_body = r_late.json()
        assert [r["id"] for r in late_body["exited_unreported"]] == [new_id]
        assert len(late_body["watchdog_alerts"]) == 1
        assert late_body["watchdog_alerts"][0]["type"] == "crash"
        assert client.get(f"/runs/{new_id}", headers=_auth_headers()).json()["status"] == "exited_unreported"
        msgs = client.get("/messages", headers=_auth_headers()).json()["items"]
        assert len(msgs) == 1
        assert msgs[0]["run_id"] == new_id
        assert ("bd-new-grace", "stage:failed") in bd.labels
        assert len(bd.comments) == 1


def test_reconcile_once_is_noop_on_missing_or_non_list_terminals(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "reconcile_noop.db")
    bd = RecordingBeadsClient()
    try:
        _, run = store.create_run_intent(
            bead_id="bd-noop",
            agent="coder",
            machine="local",
            terminal="t1",
        )
        store.update_run(run["id"], {"status": "running"})
        rev_before = store.revision

        for bad_snap in ({}, {"machines": []}, {"terminals": "bad"}, {"terminals": 123}, None):
            res = reconcile_once(
                store,
                bad_snap,  # type: ignore[arg-type]
                bd_client=bd,
                now_ts=datetime.now(UTC) + timedelta(seconds=60),
            )
            assert res["checked"] == 0
            assert res["exited_unreported"] == []
            assert res["healed_runs"] == []
            assert res["watchdog_alerts"] == []

        assert store.revision == rev_before
        assert store.get_run(run["id"])["status"] == "running"
        assert store.list_messages() == []
        assert bd.labels == []
        assert bd.comments == []
    finally:
        store.close()


def test_reconcile_oscillation_emits_at_most_one_crash_notice_per_exit_episode(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "oscillation.db")
    bd = _StatefulBeadsClient()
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
            bead_id="bd-osc",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})
        t0 = datetime.fromisoformat(worker["started_at"])

        snap_missing = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
            ],
        )
        snap_live = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "live", "status": "working", "agent": "pi"},
            ],
        )

        # Cycle 1: running -> exited_unreported emits exactly 1 crash notice + failed label + comment
        r1 = reconcile_once(
            store, snap_missing, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=20)
        )
        assert [r["id"] for r in r1["exited_unreported"]] == [worker["id"]]
        assert len(r1["watchdog_alerts"]) == 1
        assert r1["watchdog_alerts"][0]["type"] == "crash"
        assert bd.add_calls == [("bd-osc", "stage:failed")]
        assert len(bd.comments) == 1
        assert len(store.list_messages(bead_id="bd-osc")) == 1
        assert store.get_run(worker["id"])["crash_notified"] is True

        # Cycle 2: heals back to running and removes reconciler-added stage:failed label
        r2 = reconcile_once(store, snap_live, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=25))
        assert [r["id"] for r in r2["healed_runs"]] == [worker["id"]]
        assert bd.remove_calls == [("bd-osc", "stage:failed")]
        assert "stage:failed" not in bd.issue_labels["bd-osc"]
        healed_worker = store.get_run(worker["id"])
        assert healed_worker is not None
        assert healed_worker["crash_notified"] is False
        assert healed_worker["last_healed_at"] == (t0 + timedelta(seconds=25)).isoformat()

        # Cycle 3: oscillates back to exited_unreported within cooldown -> ZERO duplicate messages, comments, or labels
        r3 = reconcile_once(
            store, snap_missing, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30)
        )
        assert [r["id"] for r in r3["exited_unreported"]] == [worker["id"]]
        assert r3["watchdog_alerts"] == []
        assert bd.add_calls == [("bd-osc", "stage:failed")]
        assert len(bd.comments) == 1
        assert len(store.list_messages(bead_id="bd-osc")) == 1
        assert "stage:failed" not in bd.issue_labels["bd-osc"]
    finally:
        store.close()


def test_heal_live_exited_runs_not_capped_at_50(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "heal_60.db")
    try:
        terminals: list[dict[str, Any]] = []
        run_ids: list[str] = []
        for idx in range(60):
            _, run = store.create_run_intent(
                bead_id=f"bd-h-{idx}",
                agent="coder",
                machine="dev-host-1",
                terminal=f"dev-host-1/t{idx}",
            )
            store.transition_active_run_exited(run["id"], ended_at="2026-04-10T12:00:00Z", exit_code=1)
            run_ids.append(run["id"])
            terminals.append(
                {
                    "address": f"dev-host-1/t{idx}",
                    "state": "live",
                    "status": "working",
                    "agent": "pi",
                    "labels": {"team.run": run["id"]},
                }
            )

        snap = realistic_snapshot(terminals=terminals)
        res = reconcile_once(store, snap, hub_machine="dev-host-1")
        assert {r["id"] for r in res["healed_runs"]} == set(run_ids)
        assert all(store.get_run(rid)["status"] == "running" for rid in run_ids)
    finally:
        store.close()


def test_shared_poller_feeds_reconcile_and_delivery_with_single_hc_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import herdr_team.hub.app as app_mod

    hc_calls = 0
    reconcile_done = threading.Event()
    delivery_done = threading.Event()
    delivered: list[tuple[str, str]] = []

    def counting_hc(args: list[str]) -> dict[str, Any]:
        nonlocal hc_calls
        assert args == ["ls", "--all", "--json"]
        hc_calls += 1
        return {
            "local_machine": "local",
            "machines": [],
            "terminals": [{"address": "t1", "state": "live", "status": "idle", "agent": "pi"}],
        }

    orig_reconcile = app_mod.reconcile_once
    orig_deliver = app_mod.deliver_queued_messages_once
    hc_at_first_both: list[int] = []

    def wrapped_reconcile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_reconcile(*args, **kwargs)
        reconcile_done.set()
        return res

    def wrapped_deliver(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_deliver(*args, **kwargs)
        hc_at_first_both.append(hc_calls)
        delivery_done.set()
        return res

    monkeypatch.setattr(app_mod, "reconcile_once", wrapped_reconcile)
    monkeypatch.setattr(app_mod, "deliver_queued_messages_once", wrapped_deliver)

    app = create_app(
        db_path=tmp_path / "shared_poller.db",
        hub_token=HUB_TOKEN,
        hc_runner=counting_hc,
        hc_sender=lambda addr, body: delivered.append((addr, body)) or True,
        start_scheduler=True,
        reconcile_interval_sec=0.05,
        delivery_interval_sec=0.05,
    )
    app.state.store.post_message(from_addr="human", to_addr="local/t1", body="shared-tick", status="queued")
    with TestClient(app):
        assert reconcile_done.wait(timeout=2.0)
        assert delivery_done.wait(timeout=2.0)
        assert delivered == [("t1", "shared-tick")]
        assert hc_at_first_both[0] == 1


def test_reconciler_skips_stage_failed_and_comment_when_bead_closed(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "closed_bead_exit.db")
    bd = _StatefulBeadsClient(
        initial_labels={
            "bd-closed-lead": ["project:herdr-app"],
            "bd-closed-nolead": ["project:herdr-app", "area:watchdog"],
            "bd-open": ["project:herdr-app"],
            "bd-closed-chain": ["project:herdr-app"],
        },
        initial_statuses={
            "bd-closed-lead": "closed",
            "bd-closed-nolead": "CLOSED",
            "bd-open": "in_progress",
            "bd-closed-chain": "closed",
        },
    )
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, r_closed_lead = store.create_run_intent(
            bead_id="bd-closed-lead",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_closed_lead["id"], {"status": "running"})

        _, r_closed_nolead = store.create_run_intent(
            bead_id="bd-closed-nolead",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="human",
        )
        store.update_run(r_closed_nolead["id"], {"status": "running"})

        _, r_open = store.create_run_intent(
            bead_id="bd-open",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_open["id"], {"status": "running"})

        # Also test chain escalation path on worker exit for a closed bead
        chain = store.create_chain(
            name="test-chain",
            trigger_event="bead.review",
            steps=[{"id": "step-1", "name": "Review", "target_mode": "temp", "agent": "reviewer"}],
        )
        _, r_closed_chain = store.create_run_intent(
            bead_id="bd-closed-chain",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_closed_chain["id"], {"status": "running"})
        chain_run = store.start_chain_run(chain["id"], bead_id="bd-closed-chain")
        assert chain_run is not None
        store.update_chain_run(chain_run["id"], {"current_run_id": r_closed_chain["id"]})

        snapshot = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {
                    "address": "t1",
                    "state": "finished",
                    "exit_code": 143,
                    "agent": "claude",
                    "labels": {"team.run": r_closed_lead["id"]},
                },
                {
                    "address": "t2",
                    "state": "finished",
                    "exit_code": 0,
                    "agent": "claude",
                    "labels": {"team.run": r_closed_nolead["id"]},
                },
                {
                    "address": "t3",
                    "state": "finished",
                    "exit_code": 1,
                    "agent": "claude",
                    "labels": {"team.run": r_open["id"]},
                },
                {
                    "address": "t4",
                    "state": "finished",
                    "exit_code": 1,
                    "agent": "claude",
                    "labels": {"team.run": r_closed_chain["id"]},
                },
            ],
        )

        t0 = datetime.fromisoformat(r_open["started_at"])
        res = reconcile_once(
            store,
            snapshot,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=20),
        )
        exited_ids = {r["id"] for r in res["exited_unreported"]}
        assert exited_ids == {
            r_closed_lead["id"],
            r_closed_nolead["id"],
            r_open["id"],
            r_closed_chain["id"],
        }

        # All runs are still marked exited_unreported in the hub
        for rid in exited_ids:
            row = store.get_run(rid)
            assert row is not None
            assert row["status"] == "exited_unreported"

        # Closed beads: labels unchanged, zero comments, reconciler_added_failed=False, no triage proposal
        assert bd.issue_labels["bd-closed-lead"] == ["project:herdr-app"]
        assert bd.issue_labels["bd-closed-nolead"] == ["project:herdr-app", "area:watchdog"]
        assert bd.issue_labels["bd-closed-chain"] == ["project:herdr-app"]
        assert store.get_run(r_closed_lead["id"])["reconciler_added_failed"] is False
        assert store.get_run(r_closed_nolead["id"])["reconciler_added_failed"] is False
        assert store.get_run(r_closed_chain["id"])["reconciler_added_failed"] is False
        assert store.list_copilot_proposals(kind="triage", run_id=r_closed_lead["id"]) == []
        assert store.list_copilot_proposals(kind="triage", run_id=r_closed_nolead["id"]) == []
        assert store.list_copilot_proposals(kind="triage", run_id=r_closed_chain["id"]) == []

        # Open bead: stage:failed + comment added as today
        assert bd.add_calls == [("bd-open", "stage:failed")]
        assert "stage:failed" in bd.issue_labels["bd-open"]
        assert store.get_run(r_open["id"])["reconciler_added_failed"] is True
        assert len(bd.comments) == 1
        assert bd.comments[0][0] == "bd-open"
        assert "exited (code 1) without calling team complete" in bd.comments[0][1]
        assert len(store.list_copilot_proposals(kind="triage", run_id=r_open["id"])) == 1
    finally:
        store.close()


def test_reconciler_deferred_crash_skips_closed_bead(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "closed_deferred_crash.db")
    bd = _StatefulBeadsClient(
        initial_labels={"bd-def-closed": ["project:herdr-app"]},
        initial_statuses={"bd-def-closed": "in_progress"},
    )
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
            bead_id="bd-def-closed",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})
        t0 = datetime.fromisoformat(worker["started_at"])

        snap_missing = realistic_snapshot(
            terminals=[{"address": "t0", "state": "live", "status": "idle", "agent": "pi"}],
        )
        snap_live = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "live", "status": "working", "agent": "pi"},
            ],
        )

        # Initial exit -> heal -> early re-exit inside cooldown (deferred crash)
        reconcile_once(store, snap_missing, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=20))
        heal_ts = t0 + timedelta(seconds=25)
        reconcile_once(store, snap_live, bd_client=bd, hub_machine="dev-host-1", now_ts=heal_ts)
        reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=10),
        )
        assert len(bd.comments) == 1
        assert "stage:failed" not in bd.issue_labels["bd-def-closed"]

        # Bead is closed before cooldown expires; past cooldown, deferred crash adds no label or comment
        bd.issue_statuses["bd-def-closed"] = "closed"
        reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=130),
        )
        assert bd.issue_labels["bd-def-closed"] == ["project:herdr-app"]
        assert bd.add_calls == [("bd-def-closed", "stage:failed")]
        assert len(bd.comments) == 1
        got = store.get_run(worker["id"])
        assert got is not None
        assert got["reconciler_added_failed"] is False
    finally:
        store.close()


def test_reconcile_tick_contract_and_direct_helper_invocation(tmp_path: Path) -> None:
    import dataclasses
    import inspect

    from herdr_team import hub as hub_pkg
    from herdr_team.hub import _reconciler_leases as leases_mod
    from herdr_team.hub import _reconciler_watchdog as wd_mod
    from herdr_team.hub.reconciler import ReconcileTick
    from herdr_team.terminals import TerminalIndex

    assert dataclasses.is_dataclass(ReconcileTick)
    assert hub_pkg.ReconcileTick is ReconcileTick
    assert wd_mod.ReconcileTick is ReconcileTick

    for fn in (
        wd_mod.evaluate_run_watchdog,
        wd_mod._evaluate_working_watchdog,
        wd_mod.coalesce_and_dispatch_watchdog_notices,
        leases_mod.process_leases_and_breakers,
    ):
        assert len(inspect.signature(fn).parameters) <= 6, f"{fn.__name__} still has too many parameters"

    store = HubStore(tmp_path / "tick.db")
    try:
        _, run = store.create_run_intent(
            bead_id="bd-tick-1",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
        )
        run = store.update_run(run["id"], {"status": "running"}) or run
        t0 = datetime.fromisoformat(run["started_at"])
        snap = realistic_snapshot(
            terminals=[{"address": "t1", "state": "live", "status": "working", "turn": 1, "agent": "pi"}],
        )
        index = TerminalIndex.from_snapshot(snap, hub_machine="dev-host-1")
        tick = ReconcileTick(
            store=store,
            index=index,
            hub_machine="dev-host-1",
            local_machine=index.default_local,
            visible_machines=index.visible_machines,
            complete_machines=None,
            reconcilable_machines=index.visible_machines,
            all_active_runs=[run],
            now_dt=t0,
            now_iso=t0.isoformat(),
            idle_watchdog_sec=60,
            working_watchdog_sec=600,
            loop_watchdog_count=5,
            stall_watchdog_sec=300,
            stall_auto_interrupt=False,
            bead_lease_sec=600,
            breaker_interrupt_sec=120,
            breaker_release_sec=120,
            starting_timeout_sec=90.0,
            running_grace_sec=15.0,
            crash_rearm_cooldown_sec=120.0,
        )
        live_term = index.find_for_run(run, live_only=True)
        assert live_term is not None
        assert wd_mod.evaluate_run_watchdog(tick, run, live_term, term_display="dev-host-1/t1") == []
        tick.live_observations.append(
            {
                "run": run,
                "live_term": live_term,
                "term_display": "dev-host-1/t1",
                "term_status": "working",
                "term_turn": 1,
                "prev_turn": 0,
            }
        )
        renewed, expired, released, escalations = leases_mod.process_leases_and_breakers(tick)
        assert renewed == ["bd-tick-1"]
        assert expired == []
        assert released == []
        assert escalations == []
    finally:
        store.close()


def test_reconcile_starting_adoption_failure_never_reobserves_previous_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.hub import reconciler as rec_mod
    from herdr_team.hub.reconciler import ReconcileTick
    from herdr_team.terminals import TerminalIndex

    def _make_tick(
        store: HubStore, snap: dict[str, Any], active_runs: list[dict[str, Any]], now_dt: datetime
    ) -> ReconcileTick:
        index = TerminalIndex.from_snapshot(snap, hub_machine="dev-host-1")
        return ReconcileTick(
            store=store,
            index=index,
            hub_machine="dev-host-1",
            local_machine=index.default_local,
            visible_machines=index.visible_machines,
            complete_machines=None,
            reconcilable_machines=index.visible_machines,
            all_active_runs=active_runs,
            now_dt=now_dt,
            now_iso=now_dt.isoformat(),
            idle_watchdog_sec=60,
            working_watchdog_sec=600,
            loop_watchdog_count=5,
            stall_watchdog_sec=300,
            stall_auto_interrupt=False,
            bead_lease_sec=600,
            breaker_interrupt_sec=120,
            breaker_release_sec=120,
            starting_timeout_sec=0.0,
            running_grace_sec=15.0,
            crash_rearm_cooldown_sec=120.0,
        )

    store = HubStore(tmp_path / "adopt_starting.db")
    try:
        from herdr_team.hub import _reconciler_leases as leases_mod

        # Call site 1: try_adopt_starting_run with [run_ok, run_mismatch, run_none, run_exc].
        _, run_ok = store.create_run_intent(bead_id="bd-ok-1", agent="coder", machine="dev-host-1")
        _, run_mismatch = store.create_run_intent(
            bead_id="bd-bad-mis",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t99",
        )
        _, run_none = store.create_run_intent(bead_id="bd-bad-none", agent="coder", machine="dev-host-1")
        _, run_exc = store.create_run_intent(bead_id="bd-bad-exc", agent="coder", machine="dev-host-1")

        snap1: dict[str, Any] = {
            "machines": [],
            "terminals": [
                {
                    "address": "t1",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "agent": "pi",
                    "labels": {"team.run": run_ok["id"]},
                },
                {
                    "address": "t2",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "agent": "pi",
                    "labels": {"team.run": run_mismatch["id"]},
                },
                {
                    "address": "t3",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "agent": "pi",
                    "labels": {"team.run": run_none["id"]},
                },
                {
                    "address": "t4",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "agent": "pi",
                    "labels": {"team.run": run_exc["id"]},
                },
            ],
        }

        # Call site 2: timeout fallback adopt_starting_run_with_terminal with unlabeled terminals.
        _, run_ok2 = store.create_run_intent(
            bead_id="bd-ok-2",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t11",
        )
        _, run_none2 = store.create_run_intent(
            bead_id="bd-bad-none-2",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t12",
        )
        _, run_exc2 = store.create_run_intent(
            bead_id="bd-bad-exc-2",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t13",
        )

        snap2 = realistic_snapshot(
            terminals=[
                {"address": "t11", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
                {"address": "t12", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
                {"address": "t13", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
            ],
        )

        orig_adopt = store.adopt_starting_run

        def flaky_adopt(run_id: str, *, terminal: str, updated_at: str) -> dict[str, Any] | None:
            if run_id in {run_none["id"], run_none2["id"]}:
                return None
            if run_id in {run_exc["id"], run_exc2["id"]}:
                raise RuntimeError("adopt boom")
            return orig_adopt(run_id, terminal=terminal, updated_at=updated_at)

        monkeypatch.setattr(store, "adopt_starting_run", flaky_adopt)

        now_dt = datetime.fromisoformat(run_ok["started_at"]) + timedelta(seconds=10)
        tick1 = _make_tick(store, snap1, [run_ok, run_mismatch, run_none, run_exc], now_dt)
        for run in (run_ok, run_mismatch, run_none, run_exc):
            assert rec_mod._reconcile_active_run(tick1, run) == 1
        assert [r["id"] for r in tick1.adopted_runs] == [run_ok["id"]]
        assert [obs["run"]["id"] for obs in tick1.live_observations] == [run_ok["id"]]
        assert len(tick1.errors) == 2
        renewed1, _, _, _ = leases_mod.process_leases_and_breakers(tick1)
        assert renewed1 == ["bd-ok-1"]

        tick2 = _make_tick(store, snap2, [run_ok2, run_none2, run_exc2], now_dt)
        for run in (run_ok2, run_none2, run_exc2):
            assert rec_mod._reconcile_active_run(tick2, run) == 1
        assert [r["id"] for r in tick2.adopted_runs] == [run_ok2["id"]]
        assert [obs["run"]["id"] for obs in tick2.live_observations] == [run_ok2["id"]]
        assert len(tick2.errors) == 1
        renewed2, _, _, _ = leases_mod.process_leases_and_breakers(tick2)
        assert renewed2 == ["bd-ok-2"]
    finally:
        store.close()
