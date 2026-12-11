"""Tests for messaging reliability (queueing, name resolution, friendly targets, delivery engine)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubError
from herdr_team.hub_server import deliver_queued_messages_once
from herdr_team.identity import discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import HUB_TOKEN
from tests._hub_fixtures import make_messaging_env as _make_env


def test_hub_deliver_matches_terminal_by_name_and_preserves_fairness_and_exit_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        # Queue by bare name, machine/name, and canonical address to the SAME local terminal
        m_name = store.post_message(
            from_addr="dev-box/t2",
            to_addr="lead-abc123",
            body="By bare name",
            status="queued",
        )
        m_addr = store.post_message(
            from_addr="dev-box/t2",
            to_addr="dev-box/t1",
            body="By address",
            status="queued",
        )
        m_mach_name = store.post_message(
            from_addr="dev-box/t2",
            to_addr="dev-box/lead-abc123",
            body="By machine/name",
            status="queued",
        )
        # Queue to remote terminal by bare name
        m_remote_name = store.post_message(
            from_addr="dev-box/t1",
            to_addr="worker-bd-1",
            body="To remote by name",
            status="queued",
        )
        # Queue to genuinely finished terminal by name (with no live duplicate)
        m_exited_name = store.post_message(
            from_addr="dev-box/t1",
            to_addr="dead-worker-9",
            body="To dead worker",
            status="queued",
        )
        # Queue to completely absent terminal
        m_missing = store.post_message(
            from_addr="dev-box/t1",
            to_addr="ghost-terminal",
            body="To ghost",
            status="queued",
        )

        # Snapshot omits local_machine (real hc ls --all --json behavior)
        # Also includes a finished terminal sharing name "lead-abc123" to ensure live wins!
        snapshot = {
            "machines": [{"name": "worker-box", "state": "connected"}],
            "terminals": [
                {"address": "t0", "name": "lead-abc123", "state": "finished", "exit_code": 1},
                {"address": "t1", "name": "lead-abc123", "state": "live", "status": "idle"},
                {"address": "worker-box/t55", "name": "worker-bd-1", "state": "live", "status": "done"},
                {"address": "t99", "name": "dead-worker-9", "state": "finished", "exit_code": 0},
            ],
        }

        sent_calls: list[tuple[str, str]] = []

        def fake_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            sent_calls.append((addr, body))
            return True, {}

        # Tick 1: delivers m_name (to t1) + m_remote_name (to worker-box/t55),
        # defers m_addr & m_mach_name (1 per target per tick across name+address aliases!),
        # and fails m_exited_name + m_missing!
        tick1 = deliver_queued_messages_once(store, snapshot, hc_sender=fake_sender, hub_machine="dev-box")
        assert [m["id"] for m in tick1["delivered"]] == [m_name["id"], m_remote_name["id"]]
        assert {m["id"] for m in tick1["failed"]} == {m_exited_name["id"], m_missing["id"]}
        assert sent_calls == [("t1", "By bare name"), ("worker-box/t55", "To remote by name")]
        assert store.get_message(m_addr["id"])["status"] == "queued"
        assert store.get_message(m_mach_name["id"])["status"] == "queued"
        assert store.get_message(m_exited_name["id"])["last_error"] == "target terminal exited"

        # Tick 2 & Tick 3 drain the remaining aliases to t1
        sent_calls.clear()
        tick2 = deliver_queued_messages_once(store, snapshot, hc_sender=fake_sender, hub_machine="dev-box")
        assert [m["id"] for m in tick2["delivered"]] == [m_addr["id"]]
        assert sent_calls == [("t1", "By address")]

        sent_calls.clear()
        tick3 = deliver_queued_messages_once(store, snapshot, hc_sender=fake_sender, hub_machine="dev-box")
        assert [m["id"] for m in tick3["delivered"]] == [m_mach_name["id"]]
        assert sent_calls == [("t1", "By machine/name")]
    finally:
        hub.close()
        store.close()


def test_delete_message_endpoint_and_hub_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        m1 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Cancel me via HTTP",
            status="queued",
        )
        m2 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Cancel me via HubClient",
            status="queued",
        )

        # Raw DELETE /messages/{msg_id} returns 200 {"deleted": True, "id": ...}
        resp_ok = hub._client.delete(f"/messages/{m1['id']}")
        assert resp_ok.status_code == 200
        assert resp_ok.json() == {"deleted": True, "id": m1["id"]}
        assert store.get_message(m1["id"]) is None

        # Raw DELETE /messages/{unknown} returns 404
        resp_404 = hub._client.delete("/messages/msg-unknown-999")
        assert resp_404.status_code == 404
        assert resp_404.json()["detail"] == "message_not_found"

        # HubClient.delete_message succeeds on queued message and raises HubError(404) on unknown ID
        deleted = hub.delete_message(m2["id"])
        assert deleted == {"deleted": True, "id": m2["id"]}
        assert hub.list_messages(status="queued") == []

        with pytest.raises(HubError) as exc_info:
            hub.delete_message("msg-unknown-999")
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "message_not_found"
    finally:
        hub.close()
        store.close()


def test_post_send_ack_failure_retries_only_ack_never_resends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        snapshot = {
            "machines": [],
            "terminals": [{"address": "t10", "state": "live", "status": "idle"}],
        }
        m1 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Once only immediate ack retry",
            status="queued",
        )
        send_count_1 = 0

        def sender_1(addr: str, body: str) -> bool:
            nonlocal send_count_1
            send_count_1 += 1
            return True

        orig_ack = store.ack_message_delivery
        ack_calls = 0

        def flaky_ack_once(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            nonlocal ack_calls
            ack_calls += 1
            if ack_calls == 1:
                raise RuntimeError("transient sqlite lock on ack")
            return orig_ack(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(store, "ack_message_delivery", flaky_ack_once)
            res1 = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=sender_1,
                hub_machine=cfg.hub_machine,
                ack_retries=3,
            )
        assert send_count_1 == 1
        assert ack_calls == 2
        assert [m["id"] for m in res1["delivered"]] == [m1["id"]]
        assert store.get_message(m1["id"])["status"] == "delivered"

        # Case 2: Ack fails for ALL immediate retries in tick 1; tick 2 flushes pending ack ONLY (never re-sends)
        m2 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Once only cross-tick ack retry",
            status="queued",
        )
        send_count_2 = 0

        def sender_2(addr: str, body: str) -> bool:
            nonlocal send_count_2
            send_count_2 += 1
            return True

        def failing_ack(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            raise RuntimeError("hub db temporarily unavailable")

        with monkeypatch.context() as mp:
            mp.setattr(store, "ack_message_delivery", failing_ack)
            tick1 = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=sender_2,
                hub_machine=cfg.hub_machine,
                ack_retries=2,
            )
        assert send_count_2 == 1
        assert tick1["delivered"] == []
        assert any("ack failed" in e for e in tick1["errors"])
        mid_row = store.get_message(m2["id"])
        assert mid_row is not None
        assert mid_row["status"] == "delivering"

        # Tick 2: ack recovers -> flushes pending ack, marks delivered, hc_sender NOT called again
        tick2 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=sender_2,
            hub_machine=cfg.hub_machine,
        )
        assert send_count_2 == 1
        assert [m["id"] for m in tick2["delivered"]] == [m2["id"]]
        assert store.get_message(m2["id"])["status"] == "delivered"

        # Case 3: POST /messages/{id}/deliver ack failure -> retries ack only, never re-sends
        m3 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Single deliver ack retry",
            status="queued",
        )
        send_count_3 = 0
        single_ack_calls = 0

        def sender_3(addr: str, body: str) -> bool:
            nonlocal send_count_3
            send_count_3 += 1
            return True

        def flaky_single_ack(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            nonlocal single_ack_calls
            single_ack_calls += 1
            if single_ack_calls == 1:
                raise RuntimeError("transient ack error")
            return orig_ack(*args, **kwargs)

        app.state.ctx.hc_sender = sender_3
        with (
            monkeypatch.context() as mp,
            httpx.Client(base_url="http://testserver", transport=SyncASGITransport(app)) as raw,
        ):
            mp.setattr(store, "ack_message_delivery", flaky_single_ack)
            resp3 = raw.post(
                f"/messages/{m3['id']}/deliver",
                json=snapshot,
                headers={"Authorization": f"Bearer {HUB_TOKEN}"},
            )
        assert resp3.status_code == 200
        out3 = resp3.json()
        assert send_count_3 == 1
        assert single_ack_calls == 2
        assert out3["status"] == "delivered"
    finally:
        hub.close()
        store.close()


def test_two_consumers_and_cancel_during_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        snapshot = {
            "machines": [],
            "terminals": [{"address": "t10", "state": "live", "status": "idle"}],
        }
        m1 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="First FIFO message",
            status="queued",
        )
        m2 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Second FIFO message",
            status="queued",
        )

        entered_send = threading.Event()
        release_send = threading.Event()
        sent_bodies: list[str] = []

        def slow_sender(addr: str, body: str) -> bool:
            sent_bodies.append(body)
            entered_send.set()
            assert release_send.wait(timeout=5.0)
            return True

        worker_result: dict[str, Any] = {}

        def run_consumer_1() -> None:
            worker_result["res"] = deliver_queued_messages_once(
                store,
                snapshot,
                hc_sender=slow_sender,
                hub_machine=cfg.hub_machine,
            )

        t = threading.Thread(target=run_consumer_1)
        t.start()
        assert entered_send.wait(timeout=5.0)

        # While m1 is actively delivering:
        mid = store.get_message(m1["id"])
        assert mid is not None
        assert mid["status"] == "delivering"
        assert mid["delivery_owner"] == f"hub:{cfg.hub_machine}"
        assert mid["claim_token"]
        assert mid["lease_expires_at"]

        # 1. Second consumer (Desktop via POST /messages/{id}/claim) gets 409 on m1
        with pytest.raises(HubError) as claim_err:
            hub.claim_message(m1["id"], owner="desktop", require_fifo=True)
        assert claim_err.value.status_code == 409
        assert claim_err.value.detail == "message_already_delivering"

        # 2. Second consumer with require_fifo=True also gets 409 on m2 for the same target
        with pytest.raises(HubError) as fifo_err:
            hub.claim_message(m2["id"], owner="desktop", require_fifo=True)
        assert fifo_err.value.status_code == 409
        assert fifo_err.value.detail == "target_delivery_in_progress"

        # 3. Separate HubStore consumer against same SQLite DB cannot claim/send m1 or m2 either
        other_store = HubStore(tmp_path / "hub.db")
        try:
            other_sent: list[str] = []
            other_tick = deliver_queued_messages_once(
                other_store,
                snapshot,
                hc_sender=lambda addr, body: other_sent.append(body) or True,
                hub_machine="other-consumer",
            )
            assert other_sent == []
            assert other_tick["delivered"] == []
        finally:
            other_store.close()

        # 4. Cancel and delete refuse with 409 message_is_delivering while m1 is delivering
        with pytest.raises(HubError) as del_err:
            hub.delete_message(m1["id"])
        assert del_err.value.status_code == 409
        assert del_err.value.detail == "message_is_delivering"

        with pytest.raises(HubError) as patch_err:
            hub.update_message(m1["id"], status="failed", last_error="cancel")
        assert patch_err.value.status_code == 409
        assert patch_err.value.detail == "message_is_delivering"

        # Release Consumer 1 -> finishes m1 cleanly (only 1 send!)
        release_send.set()
        t.join(timeout=5.0)
        assert [m["id"] for m in worker_result["res"]["delivered"]] == [m1["id"]]
        assert sent_bodies == ["First FIFO message"]
        assert store.get_message(m1["id"])["status"] == "delivered"

        # Now Desktop claims m2 via HTTP route, sends, and acks
        claimed_2 = hub.claim_message(m2["id"], owner="desktop", lease_sec=30.0)
        assert claimed_2["status"] == "delivering"
        assert claimed_2["delivery_owner"] == "desktop"
        assert claimed_2["attempts"] == 1
        acked_2 = hub.ack_message(
            m2["id"],
            status="delivered",
            claim_token=claimed_2["claim_token"],
            delivered_to="dev-box/t10",
        )
        assert acked_2["status"] == "delivered"
        assert acked_2["claim_token"] == ""
        assert acked_2["delivery_owner"] == ""
    finally:
        release_send.set()
        hub.close()
        store.close()


def test_delivery_lease_expiry_and_reclaim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    cfg, app, hub, _, _ = _make_env(tmp_path, monkeypatch)
    store = app.state.store
    try:
        snapshot = {
            "machines": [],
            "terminals": [{"address": "t10", "state": "live", "status": "idle"}],
        }
        msg = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Lease expiry test",
            status="queued",
        )

        # Consumer A claims with a short lease and crashes before acknowledging
        claimed_a = hub.claim_message(msg["id"], owner="desktop", lease_sec=0.05)
        assert claimed_a["status"] == "delivering"
        assert claimed_a["claim_token"]

        # Before expiry, delete is refused with 409
        with pytest.raises(HubError) as active_del:
            hub.delete_message(msg["id"])
        assert active_del.value.status_code == 409

        time.sleep(0.08)

        # After expiry, hub delivery tick reclaims expired lease -> queued, then claims and delivers once
        sent: list[str] = []
        tick = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda addr, body: sent.append(body) or True,
            hub_machine=cfg.hub_machine,
        )
        assert sent == ["Lease expiry test"]
        assert [m["id"] for m in tick["delivered"]] == [msg["id"]]
        final = store.get_message(msg["id"])
        assert final is not None
        assert final["status"] == "delivered"
        assert final["attempts"] == 2

        # Another expired-lease case: reclaim returns to queued and allows delete + stale-token rejection
        msg2 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Expire then reclaim and reject stale ack",
            status="queued",
        )
        claimed_1 = hub.claim_message(msg2["id"], owner="consumer-1", lease_sec=0.05)
        time.sleep(0.08)

        reclaimed_ids = store.reclaim_expired_message_leases()
        assert msg2["id"] in reclaimed_ids
        requeued = store.get_message(msg2["id"])
        assert requeued is not None
        assert requeued["status"] == "queued"
        assert requeued["delivery_owner"] == ""
        assert requeued["lease_expires_at"] is None

        # Consumer 2 claims msg2 -> overwrites claim_token
        claimed_2 = hub.claim_message(msg2["id"], owner="consumer-2", lease_sec=30.0)
        assert claimed_2["claim_token"] != claimed_1["claim_token"]

        # Stale Consumer 1 waking up with old claim_token gets 409 claim_token_mismatch
        with pytest.raises(HubError) as stale_ack:
            hub.ack_message(msg2["id"], status="delivered", claim_token=claimed_1["claim_token"])
        assert stale_ack.value.status_code == 409
        assert stale_ack.value.detail == "claim_token_mismatch"

        # Consumer 2 finishes normally
        done_2 = hub.ack_message(msg2["id"], status="delivered", claim_token=claimed_2["claim_token"])
        assert done_2["status"] == "delivered"

        # Expired lease also unblocks DELETE once lease expires
        msg3 = store.post_message(
            from_addr="human",
            to_addr="dev-box/t10",
            body="Expire then delete",
            status="queued",
        )
        hub.claim_message(msg3["id"], owner="desktop", lease_sec=0.05)
        time.sleep(0.08)
        deleted = hub.delete_message(msg3["id"])
        assert deleted == {"deleted": True, "id": msg3["id"]}
        assert store.get_message(msg3["id"]) is None
    finally:
        hub.close()
        store.close()


def test_post_message_maps_legacy_delivered_false_and_preserves_failure_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    _, app, _, _, _ = _make_env(tmp_path, monkeypatch)
    headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
    with TestClient(app) as client:
        r_legacy_false = client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "dev-box/t1",
                "body": "Failed send",
                "delivered": False,
                "last_error": "terminal not found",
                "to_agent": "coder",
                "project": "herdr-app",
            },
            headers=headers,
        )
        assert r_legacy_false.status_code == 201
        d1 = r_legacy_false.json()
        assert d1["status"] == "failed"
        assert d1["delivered_at"] is None
        assert d1["last_error"] == "terminal not found"
        assert d1["to_agent"] == "coder"
        assert d1["project"] == "herdr-app"

        r_legacy_true = client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "dev-box/t2",
                "body": "Succeeded send",
                "delivered": True,
            },
            headers=headers,
        )
        assert r_legacy_true.status_code == 201
        d2 = r_legacy_true.json()
        assert d2["status"] == "delivered"
        assert d2["delivered_at"] is not None

        r_bad_delivered = client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "dev-box/t3",
                "body": "Bad delivered type",
                "delivered": "nope",
            },
            headers=headers,
        )
        assert r_bad_delivered.status_code == 400


def test_send_and_assign_preserve_fifo_behind_queued_messages_and_steer_stays_immediate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    store = app.state.store
    id_ctx = discover_identity_context(hc_runner=hc)
    try:
        lead_run = hub.create_run_intent(
            "", "planner", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t10", is_temp=False
        )
        hub.update_run(lead_run["id"], status="running")
        other_run = hub.create_run_intent(
            "", "reviewer", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t20", is_temp=False
        )
        hub.update_run(other_run["id"], status="running")

        # Both terminals are now IDLE, while older message sits queued under canonical addr
        hc.ls_payload = {
            "machines": [],
            "terminals": [
                {
                    "address": "t10",
                    "name": "planner-lead",
                    "state": "live",
                    "status": "idle",
                    "labels": {
                        "team.run": lead_run["id"],
                        "team.persistent": "1",
                        "team.agent": "planner",
                        "team.project": "alpha",
                    },
                },
                {
                    "address": "t20",
                    "name": "reviewer-lead",
                    "state": "live",
                    "status": "idle",
                    "labels": {
                        "team.run": other_run["id"],
                        "team.persistent": "1",
                        "team.agent": "reviewer",
                        "team.project": "alpha",
                    },
                },
            ],
        }
        sent_to_hc: list[tuple[str, str]] = []

        def record_hc_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
            sent_to_hc.append((argv[-2], argv[-1]))
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        hc.send_handler = record_hc_send

        older = store.post_message(
            from_addr="human",
            to_addr="core:dev-box-core/t10",
            body="Older queued task",
            status="queued",
            project="alpha",
        )

        # 1. Ordinary `team send` to idle t10 must enqueue behind `older`, NOT call hc send
        res_send = cli.send_message(
            target="local/t10",
            message="Newer direct send",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            kind="note",
            project="alpha",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_send["sent"] is False
        assert res_send["queued"] is True
        assert sent_to_hc == []

        # 2. `team assign` (which calls send_message with mode="send") also preserves FIFO
        res_assign = cli.assign_bead(
            agent_name="planner",
            bead_id="bd-2",
            cfg=cfg,
            bd_client=bd,
            hub_client=hub,
            project="alpha",
            hc_runner=hc,
        )
        assert res_assign["assigned"] is True
        assert res_assign["sent"] is False
        assert res_assign["queued"] is True
        assert sent_to_hc == []

        # 3. `--no-queue` (queue_on_busy=False) refuses instead of overtaking older queued work
        with pytest.raises(cli.CliError) as no_q_err:
            cli.send_message(
                target="local/t10",
                message="Must not overtake",
                hub_client=hub,
                bd_client=bd,
                mode="send",
                queue_on_busy=False,
                project="alpha",
                hc_runner=hc,
                hub_machine=cfg.hub_machine,
            )
        assert no_q_err.value.payload["error"] == "busy"
        assert sent_to_hc == []

        # 4. Unrelated recipient t20 with empty queue delivers directly
        res_other = cli.send_message(
            target="local/t20",
            message="Unrelated direct send",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            kind="note",
            project="alpha",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_other["sent"] is True
        assert res_other["queued"] is False
        assert len(sent_to_hc) == 1
        assert sent_to_hc[0][0] == "t20"

        # 5. `mode="steer"` stays an explicit immediate operator choice
        res_steer = cli.send_message(
            target="local/t10",
            message="Urgent steer",
            hub_client=hub,
            bd_client=bd,
            mode="steer",
            kind="request",
            project="alpha",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_steer["sent"] is True
        assert sent_to_hc[-1] == ("t10", "Urgent steer")

        # 6. Hub delivery drains t10 strictly in FIFO order: older -> newer send -> assign dispatch
        hub_delivered: list[str] = []

        def fake_hub_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            hub_delivered.append(body)
            return True, {}

        enriched_ls = id_ctx.enrich_snapshot(hc.ls_payload)
        t1 = deliver_queued_messages_once(
            store,
            enriched_ls,
            hc_sender=fake_hub_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        t2 = deliver_queued_messages_once(
            store,
            enriched_ls,
            hc_sender=fake_hub_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        t3 = deliver_queued_messages_once(
            store,
            enriched_ls,
            hc_sender=fake_hub_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in t1["delivered"]] == [older["id"]]
        assert [m["id"] for m in t2["delivered"]] == [res_send["message"]["id"]]
        assert [m["id"] for m in t3["delivered"]] == [res_assign["message"]["id"]]
        assert hub_delivered[0] == "Older queued task"
        assert "Newer direct send" in hub_delivered[1]
        assert "Assigned bead bd-2" in hub_delivered[2]
    finally:
        hub.close()
        store.close()
