"""Characterization tests pinning exact behavior of all three hub delivery paths before extraction."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.hub.delivery import (
    deliver_persistent_dispatch,
    deliver_queued_messages_once,
)
from herdr_team.hub_server import create_app
from herdr_team.identity import IdentityContext
from herdr_team.terminals import TerminalIndex
from tests._hub_fixtures import HUB_TOKEN, SyncASGITransport


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {HUB_TOKEN}"}


def _make_id_ctx() -> IdentityContext:
    return IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "hub"}},
        {"machines": [{"id": "remote-core-2", "name": "box-2", "state": "connected"}]},
    )


def test_char_drain_batch_pending_ack_bounce_batching_and_visibility(
    tmp_path: Path,
) -> None:
    id_ctx = _make_id_ctx()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:hub-core-1",
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        snap = id_ctx.enrich_snapshot(
            {
                "machines": [{"id": "remote-core-2", "name": "box-2", "state": "connected"}],
                "terminals": [
                    {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
                    {"address": "t2", "name": "worker", "state": "live", "status": "idle"},
                    {"address": "t3", "name": "gone", "state": "finished", "exit_code": 0},
                    {"address": "box-2/t4", "name": "remote", "state": "live", "status": "idle"},
                ],
            },
            complete_machines=["core:hub-core-1"],
        )

        # 1. Sentinel + non-complete machine skipped
        m_human = store.post_message(from_addr="core:hub-core-1/t1", to_addr="human", body="Hi human", status="queued")
        m_incomplete = store.post_message(
            from_addr="core:hub-core-1/t1",
            to_addr="core:remote-core-2/t4",
            body="Remote machine omitted from complete_machines",
            status="queued",
        )

        # 2. Report batching for t2 (2 contiguous report messages)
        store.set_batch_watchdog_reports(True)
        r1 = store.post_message(
            from_addr="watchdog",
            to_addr="core:hub-core-1/t2",
            body="[kind=report: terminal, do not reply with ack] Update 1",
            kind="report",
            bead_id="bd-1",
            from_agent="watchdog",
            status="queued",
        )
        r2 = store.post_message(
            from_addr="watchdog",
            to_addr="core:hub-core-1/t2",
            body="[kind=report: terminal, do not reply with ack] Update 2",
            kind="report",
            bead_id="bd-2",
            from_agent="watchdog",
            status="queued",
        )
        # Non-report queued behind reports stays deferred for next tick
        m_after_batch = store.post_message(
            from_addr="core:hub-core-1/t1",
            to_addr="core:hub-core-1/t2",
            body="Normal request after batch",
            kind="request",
            status="queued",
        )

        # 3. Message to exited t3 from live t1 -> bounces back to t1
        m_to_dead = store.post_message(
            from_addr="core:hub-core-1/t1",
            to_addr="core:hub-core-1/t3",
            body="Ping finished worker",
            bead_id="bd-bounce",
            project="herdr-app",
            from_agent="lead",
            to_agent="gone",
            status="queued",
        )

        sent: list[tuple[str, str]] = []

        def sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            sent.append((addr, body))
            return True, {}

        res = deliver_queued_messages_once(
            store,
            snap,
            hc_sender=sender,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0,
        )
        assert res["skipped"] == 2
        assert {m["id"] for m in res["delivered"]} == {r1["id"], r2["id"]}
        assert [m["id"] for m in res["failed"]] == [m_to_dead["id"]]
        assert len(sent) == 1
        assert sent[0][0] == "t2"
        assert "Watchdog & Report Batch (2 updates):" in sent[0][1]
        assert store.get_message(m_after_batch["id"])["status"] == "queued"
        assert store.get_message(m_human["id"])["status"] == "queued"
        assert store.get_message(m_incomplete["id"])["status"] == "queued"

        dead_row = store.get_message(m_to_dead["id"])
        assert dead_row is not None
        assert dead_row["bounced_to"] == "core:hub-core-1/t1"
        bounces = [m for m in store.list_messages(to_addr="core:hub-core-1/t1", status="queued")]
        assert len(bounces) == 1
        assert "gone (core:hub-core-1/t3) exited" in bounces[0]["body"]
        assert bounces[0]["bead_id"] == "bd-bounce"
        assert bounces[0]["project"] == "herdr-app"
    finally:
        store.close()


def test_char_drain_batch_pending_ack_flush_posts_bounce_and_timeout_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    id_ctx = _make_id_ctx()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:hub-core-1",
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [
                    {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
                    {"address": "t2", "name": "worker", "state": "live", "status": "idle"},
                ],
            }
        )
        m1 = store.post_message(
            from_addr="core:hub-core-1/t1",
            to_addr="core:hub-core-1/t2",
            body="Dead on send with ack outage",
            from_agent="lead",
            to_agent="worker",
            bead_id="bd-ack-bounce",
            project="herdr-app",
            status="queued",
        )
        m2 = store.post_message(
            from_addr="core:hub-core-1/t1",
            to_addr="core:hub-core-1/t2",
            body="Timeout message",
            status="queued",
        )

        # Fail ack during dead send so pending ack records bounce details
        with monkeypatch.context() as mp:
            mp.setattr(store, "ack_message_delivery", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db down")))
            r1 = deliver_queued_messages_once(
                store,
                snap,
                hc_sender=lambda _a, _b: (False, {"kind": "not_found", "message": "gone"}),
                hub_machine="core:hub-core-1",
                identity_ctx=id_ctx,
                strict_identity=True,
                ack_retries=1,
                now_ts=t0,
            )
        assert r1["failed"] == []
        assert any("release ack failed" in e for e in r1["errors"])
        assert m1["id"] in store._pending_message_acks

        # Next tick: ack recovers -> flush posts bounce for m1, then sends m2 which raises TimeoutExpired -> backoff
        def timeout_sender(addr: str, body: str) -> Any:
            raise subprocess.TimeoutExpired(cmd=["hc", "send", addr], timeout=15)

        r2 = deliver_queued_messages_once(
            store,
            snap,
            hc_sender=timeout_sender,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=1),
        )
        assert [m["id"] for m in r2["failed"]] == [m1["id"]]
        assert not store._pending_message_acks
        bounces = [m for m in store.list_messages(to_addr="core:hub-core-1/t1", status="queued")]
        assert len(bounces) == 1
        assert "Dead on send with ack outage" in bounces[0]["body"]

        m2_row = store.get_message(m2["id"])
        assert m2_row is not None
        assert m2_row["status"] == "queued"
        assert m2_row["attempts"] == 1
        assert "timed out" in m2_row["last_error"].lower()
        assert m2_row["next_retry_at"] == (t0 + timedelta(seconds=6)).isoformat()
    finally:
        store.close()


def test_char_single_message_endpoint_semantics_and_rfb_bounce(
    tmp_path: Path,
) -> None:
    id_ctx = _make_id_ctx()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:hub-core-1",
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        snap = id_ctx.enrich_snapshot(
            {
                "machines": [{"id": "remote-core-2", "name": "box-2", "state": "connected"}],
                "terminals": [
                    {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
                    {"address": "t2", "name": "worker", "state": "live", "status": "working"},
                    {"address": "t3", "name": "blocked", "state": "live", "status": "blocked"},
                    {"address": "t4", "name": "gone", "state": "finished", "exit_code": 0},
                    {"address": "box-2/t5", "name": "remote", "state": "live", "status": "idle"},
                ],
            },
            complete_machines=["core:hub-core-1"],
        )
        with httpx.Client(base_url="http://testserver", transport=SyncASGITransport(app)) as raw:
            headers = _auth_headers()

            # 404 on unknown id
            assert raw.post("/messages/missing-id/deliver", json=snap, headers=headers).status_code == 404

            # 400 on already delivered
            m_del = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="done",
                status="delivered",
            )
            r_del = raw.post(f"/messages/{m_del['id']}/deliver", json=snap, headers=headers)
            assert r_del.status_code == 400
            assert r_del.json()["detail"] == "message_already_delivered"

            # 409 on already delivering
            m_ing = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="in flight",
                status="queued",
            )
            store.claim_message(m_ing["id"], owner="test")
            r_ing = raw.post(f"/messages/{m_ing['id']}/deliver", json=snap, headers=headers)
            assert r_ing.status_code == 409
            assert r_ing.json()["detail"] == "message_already_delivering"

            # 400 on sentinel target
            m_sent = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="human",
                body="to human",
                status="queued",
            )
            r_sent = raw.post(f"/messages/{m_sent['id']}/deliver", json=snap, headers=headers)
            assert r_sent.status_code == 400
            assert r_sent.json()["detail"] == "invalid_identity"

            # 400 on target machine omitted from complete_machines
            m_incomp = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:remote-core-2/t5",
                body="to incomplete remote",
                status="queued",
            )
            r_incomp = raw.post(f"/messages/{m_incomp['id']}/deliver", json=snap, headers=headers)
            assert r_incomp.status_code == 400
            assert r_incomp.json()["detail"] == "target_not_visible_on_hub"

            # 409 on blocked terminal
            m_blk = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t3",
                body="to blocked",
                status="queued",
            )
            r_blk = raw.post(f"/messages/{m_blk['id']}/deliver", json=snap, headers=headers)
            assert r_blk.status_code == 409
            assert r_blk.json()["detail"] == "target_terminal_blocked"

            # 200 on working terminal EVEN WITH future next_retry_at and an older queued message ahead of it
            app.state.ctx.hc_sender = lambda addr, body: (True, {})
            future_retry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
            m_older = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="older queued",
                status="queued",
            )
            m_working = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="override working + ignore backoff + bypass fifo",
                status="queued",
                next_retry_at=future_retry,
            )
            r_work = raw.post(f"/messages/{m_working['id']}/deliver", json=snap, headers=headers)
            assert r_work.status_code == 200
            assert r_work.json()["status"] == "delivered"
            assert store.get_message(m_older["id"])["status"] == "queued"

            # 409 + rfb bounce when hc_sender returns dead (not_found)
            app.state.ctx.hc_sender = lambda addr, body: (False, {"kind": "not_found", "message": "t2 vanished"})
            m_dead_send = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="dead during single send",
                from_agent="lead",
                to_agent="worker",
                bead_id="bd-rfb-single",
                project="herdr-app",
                status="queued",
            )
            r_dead_send = raw.post(f"/messages/{m_dead_send['id']}/deliver", json=snap, headers=headers)
            assert r_dead_send.status_code == 409
            assert r_dead_send.json()["detail"] == "target_terminal_exited: t2 vanished"
            dead_row = store.get_message(m_dead_send["id"])
            assert dead_row is not None
            assert dead_row["status"] == "failed"
            assert dead_row["bounced_to"] == "core:hub-core-1/t1"
            assert any(
                "dead during single send" in m["body"]
                for m in store.list_messages(to_addr="core:hub-core-1/t1", status="queued")
            )

            # 409 on finished terminal also bounces
            m_fin = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t4",
                body="to finished t4",
                from_agent="lead",
                to_agent="gone",
                bead_id="bd-rfb-fin",
                project="herdr-app",
                status="queued",
            )
            r_fin = raw.post(f"/messages/{m_fin['id']}/deliver", json=snap, headers=headers)
            assert r_fin.status_code == 409
            assert r_fin.json()["detail"] == "target_terminal_exited"
            assert store.get_message(m_fin["id"])["bounced_to"] == "core:hub-core-1/t1"

            # 400 on unreachable_machine (valid canonical terminal for disconnected/unknown machine)
            m_unreach = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:missing-core-9/t9",
                body="to unreachable",
                status="queued",
            )
            r_unreach = raw.post(f"/messages/{m_unreach['id']}/deliver", json=snap, headers=headers)
            assert r_unreach.status_code == 400
            assert r_unreach.json()["detail"] == "target_not_visible_on_hub"
            assert r_unreach.json()["error"] == "unreachable_machine"

            # 502 when ack raises during ok single deliver -> records pending ack
            app.state.ctx.hc_sender = lambda addr, body: (True, {})
            m_ack_err = store.post_message(
                from_addr="core:hub-core-1/t1",
                to_addr="core:hub-core-1/t2",
                body="ack fails on single deliver",
                status="queued",
            )
            orig_ack = store.ack_message_delivery
            store.ack_message_delivery = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ack db error"))  # type: ignore[method-assign]
            try:
                r_ack_err = raw.post(f"/messages/{m_ack_err['id']}/deliver", json=snap, headers=headers)
            finally:
                store.ack_message_delivery = orig_ack  # type: ignore[method-assign]
            assert r_ack_err.status_code == 502
            assert "ack_failed" in r_ack_err.json()["detail"]
            assert m_ack_err["id"] in store._pending_message_acks
    finally:
        store.close()


def test_char_persistent_dispatch_semantics(tmp_path: Path) -> None:
    id_ctx = _make_id_ctx()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:hub-core-1",
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        _code, run = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="core:hub-core-1",
            project="herdr-app",
            terminal="core:hub-core-1/t2",
            is_temp=False,
        )
        store.update_run(run["id"], {"status": "running"})
        snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t2", "name": "coder", "state": "live", "status": "idle"}],
            }
        )
        index = TerminalIndex.from_snapshot(
            snap,
            hub_machine="core:hub-core-1",
            active_runs=store.list_active_runs(),
            identity_ctx=id_ctx,
        )

        # Working status queues without sending
        res_working = deliver_persistent_dispatch(
            store,
            index,
            run_id=run["id"],
            agent="coder",
            prompt="While working",
            canonical_to="core:hub-core-1/t2",
            send_addr="t2",
            target_machine="core:hub-core-1",
            term_status="working",
            term_name="coder",
            msg_project="herdr-app",
            hc_sender=lambda _a, _b: (_ for _ in ()).throw(AssertionError("should not send")),
            hub_machine="core:hub-core-1",
        )
        assert "Queued prompt" in res_working["summary"]

        # Unreachable machine queues without sending
        res_unreach = deliver_persistent_dispatch(
            store,
            index,
            run_id=run["id"],
            agent="coder",
            prompt="Unreachable",
            canonical_to="core:unknown-9/t9",
            send_addr="unknown/t9",
            target_machine="core:unknown-9",
            term_status="idle",
            term_name="coder",
            msg_project="herdr-app",
            hc_sender=lambda _a, _b: (_ for _ in ()).throw(AssertionError("should not send")),
            hub_machine="core:hub-core-1",
        )
        assert "Queued prompt" in res_unreach["summary"]
    finally:
        store.close()


def test_delivery_core_port_conformance_and_hub_free_imports(tmp_path: Path) -> None:
    import ast

    from herdr_team.delivery import HubClientStoreAdapter, MessageStorePort, deliver_one, drain_batch
    from herdr_team.hub.store_core import HubStore
    from herdr_team.hub_client import HubClient

    store = HubStore(tmp_path / "port.db")
    try:
        assert isinstance(store, MessageStorePort)
        assert callable(deliver_one)
        assert callable(drain_batch)
    finally:
        store.close()

    client = HubClient("http://testserver", token="t")
    try:
        assert isinstance(HubClientStoreAdapter(client), MessageStorePort)
    finally:
        client.close()

    for mod_path in (
        Path("src/herdr_team/delivery.py"),
        Path("src/herdr_team/_delivery_helpers.py"),
    ):
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("herdr_team.hub"), f"{mod_path} must not import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("herdr_team.hub"), f"{mod_path} must not import {node.module}"
