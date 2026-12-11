"""Tests for team-hub reconciler, self-healing, watchdog alerts, loop breakers, and shared poller."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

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
    _StatefulBeadsClient,
)


def test_heal_resets_idle_and_notified_turns_and_removes_only_reconciler_added_failed(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "heal_labels.db")
    bd = _StatefulBeadsClient(
        initial_labels={
            "bd-pre-failed": ["stage:failed", "agent:coder"],
            "bd-pre-legacy": ["failed", "agent:coder"],
            "bd-legacy-added": ["failed"],
        }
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

        _, r_added = store.create_run_intent(
            bead_id="bd-rec-failed",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        t0 = datetime.fromisoformat(r_added["started_at"])
        store.update_run(
            r_added["id"],
            {
                "status": "running",
                "idle_since": t0.isoformat(),
                "notified_idle_turn": 2,
                "notified_blocked_turn": 2,
                "notified_error_turn": 1,
            },
        )

        _, r_pre = store.create_run_intent(
            bead_id="bd-pre-failed",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_pre["id"], {"status": "running"})

        _, r_pre_legacy = store.create_run_intent(
            bead_id="bd-pre-legacy",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_pre_legacy["id"], {"status": "running"})

        _, r_legacy_added = store.create_run_intent(
            bead_id="bd-legacy-added",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(
            r_legacy_added["id"],
            {"status": "exited_unreported", "reconciler_added_failed": True},
        )

        snap_missing = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
            ],
        )
        r_exit = reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=20),
        )
        assert {r["id"] for r in r_exit["exited_unreported"]} == {r_added["id"], r_pre["id"], r_pre_legacy["id"]}
        assert bd.add_calls == [("bd-rec-failed", "stage:failed")]
        assert store.get_run(r_added["id"])["reconciler_added_failed"] is True
        assert store.get_run(r_pre["id"])["reconciler_added_failed"] is False
        assert store.get_run(r_pre_legacy["id"])["reconciler_added_failed"] is False

        snap_live = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "live", "status": "working", "agent": "pi"},
                {"address": "t2", "state": "live", "status": "working", "agent": "pi"},
                {"address": "t3", "state": "live", "status": "working", "agent": "pi"},
                {"address": "t4", "state": "live", "status": "working", "agent": "pi"},
            ],
        )
        r_heal = reconcile_once(
            store,
            snap_live,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=25),
        )
        assert {r["id"] for r in r_heal["healed_runs"]} == {
            r_added["id"],
            r_pre["id"],
            r_pre_legacy["id"],
            r_legacy_added["id"],
        }

        # Only reconciler-added stage:failed (and pre-upgrade reconciler-added legacy failed) removed
        assert set(bd.remove_calls) == {
            ("bd-rec-failed", "stage:failed"),
            ("bd-legacy-added", "failed"),
        }
        assert "stage:failed" not in bd.issue_labels["bd-rec-failed"]
        assert "failed" not in bd.issue_labels["bd-legacy-added"]
        assert "stage:failed" in bd.issue_labels["bd-pre-failed"]
        assert "failed" in bd.issue_labels["bd-pre-legacy"]

        # Heal reset idle_since and all notified turns
        healed_added = store.get_run(r_added["id"])
        assert healed_added is not None
        assert healed_added["status"] == "running"
        assert healed_added["idle_since"] is None
        assert healed_added["notified_idle_turn"] == -1
        assert healed_added["notified_blocked_turn"] == -1
        assert healed_added["notified_error_turn"] == -1
        assert healed_added["reconciler_added_failed"] is False
    finally:
        store.close()


def test_watchdog_outbox_atomicity_retries_after_injected_post_message_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HubStore(tmp_path / "outbox_retry.db")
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

        _, w_blk = store.create_run_intent(
            bead_id="bd-blk-retry",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_blk["id"], {"status": "running"})

        _, w_err = store.create_run_intent(
            bead_id="bd-err-retry",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_err["id"], {"status": "running"})

        _, w_crash = store.create_run_intent(
            bead_id="bd-crash-retry",
            agent="tester",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(w_crash["id"], {"status": "running"})

        t0 = datetime.fromisoformat(w_crash["started_at"])
        snap_grace = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "live", "status": "blocked", "turn": 1},
                {"address": "t2", "state": "live", "status": "working", "turn": 1},
                {"address": "t3", "state": "live", "status": "working", "turn": 1},
            ],
        )
        # Start blocked grace window for w_blk
        reconcile_once(store, snap_grace, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)

        snap_trigger = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "live", "status": "blocked", "turn": 1},
                {"address": "t2", "state": "live", "status": "error", "turn": 1},
                {"address": "t3", "state": "finished", "exit_code": 1},
            ],
        )

        orig_post_message = store.post_message

        def fail_post_message(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("injected post_message failure")

        # Tick 1 with failing post_message -> rolls back all claims/transitions cleanly
        monkeypatch.setattr(store, "post_message", fail_post_message)
        r_fail = reconcile_once(
            store,
            snap_trigger,
            bd_client=bd,
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=65),
        )
        assert len(r_fail["errors"]) == 1
        assert r_fail["watchdog_alerts"] == []
        assert r_fail["exited_unreported"] == []
        assert store.list_messages() == []
        assert store.get_run(w_blk["id"])["notified_blocked_turn"] == -1
        assert store.get_run(w_err["id"])["notified_error_turn"] == -1
        crash_after_fail = store.get_run(w_crash["id"])
        assert crash_after_fail["status"] == "running"
        assert crash_after_fail["crash_notified"] is False
        assert bd.add_calls == []
        assert bd.comments == []

        # Tick 2 with restored post_message -> all three notices coalesce into 1 lead message
        monkeypatch.setattr(store, "post_message", orig_post_message)
        r_retry = reconcile_once(
            store,
            snap_trigger,
            bd_client=bd,
            hc_reader=lambda _: "tail",
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=70),
        )
        assert r_retry["errors"] == []
        assert sorted(a["type"] for a in r_retry["watchdog_alerts"]) == ["blocked", "crash", "error"]
        retry_msgs = store.list_messages(status="queued")
        assert len(retry_msgs) == 1
        assert "Watchdog (3 alerts):" in retry_msgs[0]["body"]
        assert "bd-blk-retry" in retry_msgs[0]["body"]
        assert "bd-err-retry" in retry_msgs[0]["body"]
        assert "bd-crash-retry" in retry_msgs[0]["body"]
        assert bd.add_calls == [("bd-crash-retry", "stage:failed")]
        assert len(bd.comments) == 1
    finally:
        store.close()


def test_heal_rearms_crash_notice_after_cooldown_and_v12_migration(tmp_path: Path) -> None:
    import sqlite3

    from herdr_team.hub.store_runs import DEFAULT_CRASH_REARM_COOLDOWN_SEC

    db_path = tmp_path / "heal_rearm_v12.db"
    store = HubStore(db_path)
    store.close()

    # Simulate pre-v12 schema version marker and verify migration v12 idempotency
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM schema_version WHERE version >= 12")
    conn.commit()
    conn.close()

    store2 = HubStore(db_path)
    bd = _StatefulBeadsClient()
    try:
        assert DEFAULT_CRASH_REARM_COOLDOWN_SEC == 120.0
        _, lead = store2.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store2.update_run(lead["id"], {"status": "running"})

        _, worker = store2.create_run_intent(
            bead_id="bd-rearm",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store2.update_run(worker["id"], {"status": "running"})
        t0 = datetime.fromisoformat(worker["started_at"])

        assert store2.get_run(worker["id"]) is not None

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

        # 1. False spawn-time exit -> 1 notice, 1 comment, 1 stage:failed label
        r1 = reconcile_once(
            store2,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=20),
        )
        assert [r["id"] for r in r1["exited_unreported"]] == [worker["id"]]
        assert [a["type"] for a in r1["watchdog_alerts"]] == ["crash"]
        assert bd.add_calls == [("bd-rearm", "stage:failed")]
        assert len(bd.comments) == 1
        assert len(store2.list_messages(bead_id="bd-rearm")) == 1
        assert store2.get_run(worker["id"])["crash_notified"] is True

        # 2. Heal -> clears crash_notified, records last_healed_at, removes reconciler label
        heal1_ts = t0 + timedelta(seconds=25)
        r2 = reconcile_once(
            store2,
            snap_live,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal1_ts,
        )
        assert [r["id"] for r in r2["healed_runs"]] == [worker["id"]]
        after_heal1 = store2.get_run(worker["id"])
        assert after_heal1 is not None
        assert after_heal1["crash_notified"] is False
        assert after_heal1["last_healed_at"] == heal1_ts.isoformat()
        assert after_heal1["reconciler_added_failed"] is False
        assert "stage:failed" not in bd.issue_labels["bd-rearm"]

        # 3. Flap 10s after heal, then heal again before cooldown ends -> zero new notices
        flap_ts = heal1_ts + timedelta(seconds=10)
        r3 = reconcile_once(
            store2,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=flap_ts,
        )
        assert [r["id"] for r in r3["exited_unreported"]] == [worker["id"]]
        assert r3["watchdog_alerts"] == []
        assert bd.add_calls == [("bd-rearm", "stage:failed")]
        assert len(bd.comments) == 1
        assert len(store2.list_messages(bead_id="bd-rearm")) == 1

        # 4. Heal again before cooldown ends -> zero notices; wait past cooldown, then real exit -> 1 new notice, comment, and label
        heal2_ts = heal1_ts + timedelta(seconds=30)
        r4 = reconcile_once(
            store2,
            snap_live,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal2_ts,
        )
        assert [r["id"] for r in r4["healed_runs"]] == [worker["id"]]
        assert r4["watchdog_alerts"] == []
        assert store2.get_run(worker["id"])["last_healed_at"] == heal2_ts.isoformat()

        real_crash_ts = heal2_ts + timedelta(seconds=DEFAULT_CRASH_REARM_COOLDOWN_SEC + 1)
        r5 = reconcile_once(
            store2,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=real_crash_ts,
        )
        assert [r["id"] for r in r5["exited_unreported"]] == [worker["id"]]
        assert [a["type"] for a in r5["watchdog_alerts"]] == ["crash"]
        assert len(store2.list_messages(bead_id="bd-rearm")) == 2
        assert len(bd.comments) == 2
        assert bd.add_calls == [("bd-rearm", "stage:failed"), ("bd-rearm", "stage:failed")]
        assert "stage:failed" in bd.issue_labels["bd-rearm"]
        after_real_crash = store2.get_run(worker["id"])
        assert after_real_crash is not None
        assert after_real_crash["crash_notified"] is True
        assert after_real_crash["reconciler_added_failed"] is True
    finally:
        store2.close()


def test_heal_defers_crash_notice_within_cooldown_and_emits_once_expired(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "heal_defer.db")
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
            bead_id="bd-defer",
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

        # Initial false exit + heal
        reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=20),
        )
        heal_ts = t0 + timedelta(seconds=25)
        r_heal = reconcile_once(
            store,
            snap_live,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts,
        )
        assert [r["id"] for r in r_heal["healed_runs"]] == [worker["id"]]
        assert len(store.list_messages(bead_id="bd-defer")) == 1
        assert len(bd.comments) == 1
        assert "stage:failed" not in bd.issue_labels["bd-defer"]

        # Exit 10s after heal and stay exited -> deferred, no notice yet
        r_exit_early = reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=10),
        )
        assert [r["id"] for r in r_exit_early["exited_unreported"]] == [worker["id"]]
        assert r_exit_early["watchdog_alerts"] == []
        assert store.get_run(worker["id"])["crash_notified"] is False

        # Reconcile at +30s -> still inside 120s cooldown -> no notice
        r_30 = reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=30),
        )
        assert r_30["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-defer")) == 1
        assert len(bd.comments) == 1
        assert "stage:failed" not in bd.issue_labels["bd-defer"]

        # Reconcile at +130s -> past cooldown and still exited -> emits exactly 1 notice, comment, and label
        r_130 = reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=130),
        )
        assert [a["type"] for a in r_130["watchdog_alerts"]] == ["crash"]
        assert len(store.list_messages(bead_id="bd-defer")) == 2
        assert len(bd.comments) == 2
        assert bd.add_calls == [("bd-defer", "stage:failed"), ("bd-defer", "stage:failed")]
        assert "stage:failed" in bd.issue_labels["bd-defer"]
        after_defer = store.get_run(worker["id"])
        assert after_defer is not None
        assert after_defer["crash_notified"] is True
        assert after_defer["reconciler_added_failed"] is True

        # Subsequent reconcile at +160s -> zero duplicates
        r_160 = reconcile_once(
            store,
            snap_missing,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=heal_ts + timedelta(seconds=160),
        )
        assert r_160["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-defer")) == 2
        assert len(bd.comments) == 2
    finally:
        store.close()


def test_provider_error_stall_detection_recovery_and_lead_human_notices(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "provider_stall.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("stall_watchdog_sec", "300")

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})

        _, worker = store.create_run_intent(
            bead_id="bd-stall-w",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(worker["id"], {"status": "running"})

        _, solo_lead = store.create_run_intent(
            bead_id="bd-stall-solo",
            agent="orchestrator",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="human",
            is_temp=False,
        )
        store.update_run(solo_lead["id"], {"status": "running"})

        t0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
        tails: dict[str, str] = {
            "t1": (
                "Editing src/foo.py\n"
                "Error: 503 UNAVAILABLE: high demand\n"
                "Retrying in 2s (attempt 1/15)...\n"
                "Error: 503 UNAVAILABLE: high demand\n"
                "Retrying in 4s (attempt 2/15)...\n"
                "\x1b[31mRetry failed after 15 attempts: Request timed out ```</tag>\x1b[0m\n"
            ),
            "t2": ("Error: 429 Too Many Requests\nError: 503 Service Unavailable\nAPI Error: overloaded_error\n"),
        }

        def make_snap(w_turn: int = 1, w_status: str = "working", s_turn: int = 1) -> dict[str, Any]:
            return realistic_snapshot(
                terminals=[
                    {"address": "t0", "state": "live", "status": "idle", "turn": 1},
                    {"address": "t1", "state": "live", "status": w_status, "turn": w_turn},
                    {"address": "t2", "state": "live", "status": "working", "turn": s_turn},
                ],
            )

        # 1. Tick at t0 and t0+299s: below threshold -> NOT stalled yet
        reconcile_once(store, make_snap(), hc_reader=lambda a: tails.get(a, ""), hub_machine="dev-host-1", now_ts=t0)
        r_pre = reconcile_once(
            store,
            make_snap(),
            hc_reader=lambda a: tails.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=299),
        )
        assert r_pre["watchdog_alerts"] == []
        assert store.get_run(worker["id"])["stall_reason"] == ""
        assert store.get_run(solo_lead["id"])["stall_reason"] == ""

        # 2. Normal working output on t1 even after >=300s -> NOT stalled
        normal_tail = "Running uv run pytest\ntest_503_handling PASSED\nAll checks green\n"
        tails_normal = {"t1": normal_tail, "t2": normal_tail}
        r_norm = reconcile_once(
            store,
            make_snap(),
            hc_reader=lambda a: tails_normal.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=310),
        )
        assert r_norm["watchdog_alerts"] == []
        assert store.get_run(worker["id"])["stall_reason"] == ""

        # 3. At t0+315s with 503/429 loop tails -> both flag stall_reason='provider_error',
        #    sanitized stall_detail, run_events 'run.stalled', and ONE watchdog notice per episode!
        r_stall = reconcile_once(
            store,
            make_snap(),
            hc_reader=lambda a: tails.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=315),
        )
        assert sorted(a["type"] for a in r_stall["watchdog_alerts"]) == ["stall", "stall"]
        w_row = store.get_run(worker["id"])
        assert w_row is not None
        assert w_row["stall_reason"] == "provider_error"
        assert w_row["stall_detail"] == "Retry failed after 15 attempts: Request timed out ` ` `< /tag>"
        assert w_row["stall_notified"] is True
        assert w_row["stall_auto_interrupted"] is False

        s_row = store.get_run(solo_lead["id"])
        assert s_row is not None
        assert s_row["stall_reason"] == "provider_error"
        assert s_row["stall_detail"] == "API Error: overloaded_error"
        assert s_row["stall_notified"] is True

        # Lead got 1 queued report; human got 1 delivered report
        w_msgs = store.list_messages(bead_id="bd-stall-w")
        assert len(w_msgs) == 1
        assert w_msgs[0]["to_addr"] == "dev-host-1/t0"
        assert w_msgs[0]["status"] == "queued"
        assert "stalled on model api errors" in w_msgs[0]["body"].lower()

        h_msgs = store.list_messages(bead_id="bd-stall-solo")
        assert len(h_msgs) == 1
        assert h_msgs[0]["to_addr"] == "human"
        assert h_msgs[0]["status"] == "delivered"

        # run_events recorded run.stalled + watchdog.notice
        w_events = store.list_run_events(run_id=worker["id"])
        assert any(
            ev["kind"] == "run.stalled" and ev["payload_data"].get("stall_reason") == "provider_error"
            for ev in w_events
        )
        assert any(
            ev["kind"] == "watchdog.notice" and ev["payload_data"].get("notice_kind") == "stall" for ev in w_events
        )

        # 4. Subsequent ticks while still stalled send ZERO duplicate notices
        r_repeat = reconcile_once(
            store,
            make_snap(),
            hc_reader=lambda a: tails.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=360),
        )
        assert r_repeat["watchdog_alerts"] == []
        assert len(store.list_messages(bead_id="bd-stall-w")) == 1
        assert len(store.list_messages(bead_id="bd-stall-solo")) == 1

        # 5. Recovery: t1 advances turn (1 -> 2), t2 output recovers to normal work -> both clear!
        tails["t2"] = "Now editing src/main.py\nRunning build...\n"
        r_rec = reconcile_once(
            store,
            make_snap(w_turn=2, s_turn=1),
            hc_reader=lambda a: tails.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=390),
        )
        assert r_rec["watchdog_alerts"] == []
        w_cleared = store.get_run(worker["id"])
        s_cleared = store.get_run(solo_lead["id"])
        assert w_cleared is not None and w_cleared["stall_reason"] == "" and w_cleared["stall_notified"] is False
        assert s_cleared is not None and s_cleared["stall_reason"] == "" and s_cleared["stall_notified"] is False
        assert any(ev["kind"] == "run.stall_cleared" for ev in store.list_run_events(run_id=worker["id"]))
        assert any(ev["kind"] == "run.stall_cleared" for ev in store.list_run_events(run_id=solo_lead["id"]))

        # 6. A new stall episode on t1 after recovery sends one fresh notice
        reconcile_once(
            store,
            make_snap(w_turn=2, s_turn=1),
            hc_reader=lambda a: tails.get(a, ""),
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=700),
        )
        assert store.get_run(worker["id"])["stall_reason"] == "provider_error"
        assert len(store.list_messages(bead_id="bd-stall-w")) == 2
    finally:
        store.close()


def test_stalled_agent_non_interrupting_default_opt_in_interrupt_and_queued_attention_items(
    tmp_path: Path,
) -> None:
    from herdr_team.hub_server import deliver_queued_messages_once

    interrupts: list[str] = []
    sent: list[tuple[str, str]] = []
    app = create_app(
        db_path=tmp_path / "stall_attention.db",
        hub_token=HUB_TOKEN,
        hc_reader=lambda _: "Error: 503 UNAVAILABLE\nError: 503 UNAVAILABLE\nError: 503 UNAVAILABLE\n",
        hc_interrupter=lambda addr: interrupts.append(addr),
        hc_sender=lambda addr, body: sent.append((addr, body)) or (True, {"ok": True}),
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app)) as hub:
            # Default settings: stall_watchdog_sec=300, stall_auto_interrupt=False
            s0 = hub.get_settings()
            assert s0["stall_watchdog_sec"] == 300
            assert s0["stall_auto_interrupt"] is False

            run = hub.create_run_intent(
                "bd-q",
                "lead-agent",
                "dev-host-1",
                terminal="dev-host-1/t1dg",
                lead_addr="human",
                is_temp=False,
            )
            hub.update_run(run["id"], status="running")

            # Two queued reports waiting on stalled t1dg
            m1 = hub.post_message("dev-host-1/t2", "dev-host-1/t1dg", "Report 1", kind="report", status="queued")
            m2 = hub.post_message("dev-host-1/t3", "dev-host-1/t1dg", "Report 2", kind="report", status="queued")

            t0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
            snap_working = realistic_snapshot(
                terminals=[{"address": "t1dg", "state": "live", "status": "working", "turn": 4}],
            )
            reconcile_once(
                store,
                snap_working,
                hc_reader=app.state.ctx.hc_reader,
                hc_interrupter=app.state.ctx.hc_interrupter,
                hub_machine="dev-host-1",
                now_ts=t0,
            )
            reconcile_once(
                store,
                snap_working,
                hc_reader=app.state.ctx.hc_reader,
                hc_interrupter=app.state.ctx.hc_interrupter,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=305),
            )

            # Default is non-interrupting: no hc_interrupt called, and delivery leaves messages queued!
            assert interrupts == []
            deliv = deliver_queued_messages_once(
                store,
                snap_working,
                hc_sender=app.state.ctx.hc_sender,
                hub_machine="dev-host-1",
            )
            assert deliv["delivered"] == []
            assert sent == []
            assert store.get_message(m1["id"])["status"] == "queued"
            assert store.get_message(m2["id"])["status"] == "queued"

            # GET /snapshot exposes stalled_agent_queue attention item ('2 messages waiting')
            snap_resp = hub.get_snapshot()
            att = snap_resp["attention_items"]
            assert len(att) == 1
            assert att[0]["kind"] == "stalled_agent_queue"
            assert att[0]["run_id"] == run["id"]
            assert att[0]["queued_count"] == 2
            assert att[0]["summary"] == "2 messages waiting"
            assert att[0]["stall_reason"] == "provider_error"
            assert set(att[0]["message_ids"]) == {m1["id"], m2["id"]}

            # Dismiss removes it from /snapshot attention_items
            hub.update_run(run["id"], stall_dismissed=True)
            assert hub.get_snapshot()["attention_items"] == []
            hub.update_run(run["id"], stall_dismissed=False)
            assert len(hub.get_snapshot()["attention_items"]) == 1

            # Opt-in hub setting stall_auto_interrupt=True triggers hc_interrupt ONCE per episode
            hub.update_settings(stall_auto_interrupt=True)
            reconcile_once(
                store,
                snap_working,
                hc_reader=app.state.ctx.hc_reader,
                hc_interrupter=app.state.ctx.hc_interrupter,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=335),
            )
            assert interrupts == ["t1dg"]
            reconcile_once(
                store,
                snap_working,
                hc_reader=app.state.ctx.hc_reader,
                hc_interrupter=app.state.ctx.hc_interrupter,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=365),
            )
            assert interrupts == ["t1dg"]

            # Once terminal becomes idle after interrupt, normal delivery delivers queued messages & recovery clears attention item
            snap_idle = realistic_snapshot(
                terminals=[{"address": "t1dg", "state": "live", "status": "idle", "turn": 4}],
            )
            reconcile_once(
                store,
                snap_idle,
                hc_reader=app.state.ctx.hc_reader,
                hc_interrupter=app.state.ctx.hc_interrupter,
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=370),
            )
            assert store.get_run(run["id"])["stall_reason"] == ""
            assert hub.get_snapshot()["attention_items"] == []

            d1 = deliver_queued_messages_once(
                store, snap_idle, hc_sender=app.state.ctx.hc_sender, hub_machine="dev-host-1"
            )
            d2 = deliver_queued_messages_once(
                store, snap_idle, hc_sender=app.state.ctx.hc_sender, hub_machine="dev-host-1"
            )
            assert len(d1["delivered"]) + len(d2["delivered"]) == 2
    finally:
        store.close()


def test_detect_provider_error_tail_real_screen_fixture_and_negatives(tmp_path: Path) -> None:
    from herdr_team.hub._reconciler_watchdog_helpers import _detect_provider_error_tail

    # Exact real t1dg screen shape (ASCII-normalized via \uXXXX escapes)
    real_screen = (
        ' Error: 503: {"type":"UNAVAILABLE","code":"503","message":"This model is currently experiencing high demand. Spikes in demand are usually\n'
        ' temporary. Please try again later."}\n'
        ' Error: 503: {"type":"UNAVAILABLE","code":"503","message":"This model is currently experiencing high demand. Spikes in demand are usually\n'
        ' temporary. Please try again later."}\n'
        " Error: Request timed out.: This operation was aborted (20)\n"
        " Error: Request timed out.: This operation was aborted (20)\n"
        " Error: Retry failed after 15 attempts: Request timed out.: This operation was aborted (20)\n"
        " .\n"
        "\u2500\u2500 \u280f Working \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\n"
        "\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\n"
        "~/git/github.com/example/repo\n"
        "\u219183M \u2193261k R163M $277.776 72.8%/1.0M (auto)                         (gateway) provider/model \u2022 high\n"
        "ctx: 24 sections, 0 pointers ~7975 tok (both) \u25cf \U0001f434 ponytail: \u26a1 FULL\n"
    )
    matched, detail = _detect_provider_error_tail(real_screen)
    assert matched is True
    assert detail == "Error: Retry failed after 15 attempts: Request timed out.: This operation was aborted (20)"

    # Synthetic 3x 503 + Retry failed followed by Working status bar
    synth_with_status = (
        "Error: 503 UNAVAILABLE: high demand\n"
        "Error: 503 UNAVAILABLE: high demand\n"
        "Error: 503 UNAVAILABLE: high demand\n"
        "Retry failed after 15 attempts\n"
        "\u2500\u2500 Working \u2500\u2500\n"
    )
    m_synth, d_synth = _detect_provider_error_tail(synth_with_status)
    assert m_synth is True
    assert d_synth == "Retry failed after 15 attempts"

    # Wrapped error ending on continuation line above chrome
    wrapped_end = (
        ' Error: 503: {"type":"UNAVAILABLE","code":"503","message":"This model is currently experiencing high demand. Spikes in demand are usually\n'
        ' temporary. Please try again later."}\n'
        ' Error: 503: {"type":"UNAVAILABLE","code":"503","message":"This model is currently experiencing high demand. Spikes in demand are usually\n'
        ' temporary. Please try again later."}\n'
        ' Error: 503: {"type":"UNAVAILABLE","code":"503","message":"This model is currently experiencing high demand. Spikes in demand are usually\n'
        ' temporary. Please try again later."}\n'
        "\u2500\u2500 \u280f Working \u2500\u2500\n"
        "~/git/github.com/example/repo\n"
    )
    m_wrap, d_wrap = _detect_provider_error_tail(wrapped_end)
    assert m_wrap is True
    assert "503" in d_wrap

    # Negatives: normal agent work AFTER errors, normal working output, and test-runner 503 mentions
    recovered_after_errors = (
        "Error: 503 UNAVAILABLE: high demand\n"
        "Error: 503 UNAVAILABLE: high demand\n"
        "Error: 503 UNAVAILABLE: high demand\n"
        "I am editing src/app.py now.\n"
        "\u25cf Edit(src/app.py)\n"
        "\u2500\u2500 \u280f Working \u2500\u2500\n"
        "~/git/github.com/example/repo\n"
    )
    assert _detect_provider_error_tail(recovered_after_errors) == (False, "")

    normal_work = (
        "Reading src/main.py\n"
        "diff --git a/src/main.py b/src/main.py\n"
        "+ def ok(): return True\n"
        "\u2500\u2500 \u280f Working \u2500\u2500\n"
        "~/git/github.com/example/repo\n"
        "\u21911k \u21932k $0.12 5.0%/1.0M\n"
    )
    assert _detect_provider_error_tail(normal_work) == (False, "")

    test_output_mentions_503 = (
        "Running uv run pytest\n"
        "tests/test_retry.py::test_503_unavailable PASSED\n"
        "tests/test_retry.py::test_429_rate_limit PASSED\n"
        "503 tests passed in 2.4s\n"
        "\u2500\u2500 \u280f Working \u2500\u2500\n"
    )
    assert _detect_provider_error_tail(test_output_mentions_503) == (False, "")

    # End-to-end reconciler check with real_screen fixture
    store = HubStore(tmp_path / "real_fixture.db")
    try:
        store.set_setting("idle_watchdog_sec", "0")
        store.set_setting("working_watchdog_sec", "0")
        store.set_setting("loop_watchdog_count", "0")
        store.set_setting("stall_watchdog_sec", "300")
        _, run = store.create_run_intent(
            bead_id="bd-real",
            agent="mdbin-lead",
            machine="dev-host-1",
            terminal="dev-host-1/t1dg",
            lead_addr="human",
            is_temp=False,
        )
        store.update_run(run["id"], {"status": "running"})
        t0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
        snap = realistic_snapshot(terminals=[{"address": "t1dg", "state": "live", "status": "working", "turn": 3}])
        reconcile_once(store, snap, hc_reader=lambda _: real_screen, hub_machine="dev-host-1", now_ts=t0)
        res = reconcile_once(
            store,
            snap,
            hc_reader=lambda _: real_screen,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=305),
        )
        assert [a["type"] for a in res["watchdog_alerts"]] == ["stall"]
        got = store.get_run(run["id"])
        assert got is not None
        assert got["stall_reason"] == "provider_error"
        assert "Retry failed after 15 attempts" in got["stall_detail"]
        assert got["stall_auto_interrupted"] is False
    finally:
        store.close()
