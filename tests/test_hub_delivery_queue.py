"""Tests for team-hub message delivery loop, queued dispatch, rotation, and offline backlog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from herdr_team.hub_server import (
    HubStore,
    create_app,
    deliver_queued_messages_once,
)
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


@pytest.mark.parametrize("delivery", ["automatic", "manual", "desktop_local", "desktop_alias"])
def test_deliver_queued_dispatch_binds_unassigned_persistent_run(tmp_path: Path, delivery: str) -> None:
    app = create_app(
        tmp_path / "deliver_dispatch.db",
        HUB_TOKEN,
        start_scheduler=False,
        hub_machine="dev-host-1",
        hc_sender=lambda addr, body: (True, {}),
    )
    store = app.state.store
    with _asgi_client(app) as client:
        _, run = store.create_run_intent(
            bead_id="",
            agent="hanno",
            machine="local" if delivery == "desktop_alias" else "dev-host-1",
            project="herdr-app",
            terminal="t2" if delivery == "desktop_alias" else "dev-host-1/t2",
            is_temp=False,
        )
        store.update_run(
            run["id"], {"status": "running", "notified_idle_turn": 3, "idle_since": "2026-04-10T12:00:00+00:00"}
        )

        q = store.post_message(
            from_addr="dev-host-1/t1",
            to_addr="coder" if delivery == "desktop_alias" else "dev-host-1/t2",
            body="Assigned bead herdr-2: Next task",
            bead_id="herdr-2",
            run_id=run["id"],
            kind="dispatch",
            mode="send",
            status="queued",
            from_agent="michael",
            to_agent="hanno",
            project="herdr-app",
        )
        snapshot = {
            "machines": [],
            "terminals": [{"address": "t2", "state": "live", "status": "idle"}],
        }
        if delivery == "automatic":
            resp = client.post("/messages/deliver", json=snapshot, headers=_auth_headers())
            assert resp.status_code == 200
            assert [m["id"] for m in resp.json()["delivered"]] == [q["id"]]
        elif delivery == "manual":
            resp = client.post(f"/messages/{q['id']}/deliver", json=snapshot, headers=_auth_headers())
            assert resp.status_code == 200
            assert resp.json()["status"] == "delivered"
        else:
            ack = {"status": "delivered"}
            if delivery == "desktop_alias":
                ack["delivered_to"] = "local/t2"
            resp = client.patch(f"/messages/{q['id']}", json=ack, headers=_auth_headers())
            assert resp.status_code == 200
        updated_run = store.get_run(run["id"])
        assert updated_run is not None
        assert updated_run["bead_id"] == "herdr-2"
        assert updated_run["notified_idle_turn"] == -1
        assert updated_run["idle_since"] is None


@pytest.mark.parametrize("delivery", ["automatic", "manual", "desktop"])
@pytest.mark.parametrize("conflict", ["sender_run", "other_machine", "desktop_on_named_hub", "bead_taken"])
def test_dispatch_only_binds_the_recipient_and_an_unclaimed_bead(
    tmp_path: Path,
    delivery: str,
    conflict: str,
) -> None:
    hub_machine = "dev-host-1" if conflict == "desktop_on_named_hub" else "local"
    app = create_app(
        tmp_path / "dispatch.db",
        HUB_TOKEN,
        start_scheduler=False,
        hub_machine=hub_machine,
        hc_sender=lambda *_: True,
    )
    store = app.state.store
    with _asgi_client(app) as client:
        _, linked = store.create_run_intent(
            agent="coder",
            is_temp=False,
            machine="remote" if conflict == "other_machine" else "local",
            terminal="t1" if conflict == "sender_run" else "t2",
        )
        store.update_run(linked["id"], {"notified_idle_turn": 3, "idle_since": "before"})
        # Hub delivery also accepts the recipient's terminal name.
        target = f"{hub_machine}/t2" if delivery == "desktop" else "worker"
        msg = store.post_message(
            from_addr="t1",
            to_addr=target,
            body="take this",
            kind="dispatch",
            run_id=linked["id"],
            bead_id="bd-1",
            status="queued",
        )
        if conflict == "bead_taken":
            store.create_run_intent(agent="other", machine="local", terminal="t3", bead_id="bd-1")
        snapshot = {"terminals": [{"address": "t2", "name": "worker", "state": "live", "status": "idle"}]}
        if delivery == "desktop":
            result = client.patch(f"/messages/{msg['id']}", json={"status": "delivered"}, headers=_auth_headers())
        else:
            path = "/messages/deliver" if delivery == "automatic" else f"/messages/{msg['id']}/deliver"
            result = client.post(path, json=snapshot, headers=_auth_headers())
        assert result.status_code == 200
        assert store.get_message(msg["id"])["status"] == "delivered"
        run = store.get_run(linked["id"])
        assert (run["bead_id"], run["notified_idle_turn"], run["idle_since"]) == ("", 3, "before")


def test_delivery_tick_excludes_cancelled_messages_and_their_replacements(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "replace.db")
    try:

        def enqueue(addr: str) -> dict[str, Any]:
            return store.post_message(from_addr="human", to_addr=addr, body="work", status="queued")

        first = enqueue("t1")
        for _ in range(199):
            enqueue("offline/t1")
        cancelled = enqueue("t2")
        replacements = []

        def replace(addr: str, body: str) -> bool:
            assert store.delete_message(cancelled["id"])
            replacements.append(enqueue("new-terminal"))
            return True

        tick = deliver_queued_messages_once(store, {"terminals": [{"address": "t1"}]}, hc_sender=replace)
        assert [msg["id"] for msg in tick["delivered"]] == [first["id"]]
        assert tick["failed"] == []
        assert store.get_message(replacements[0]["id"])["status"] == "queued"
    finally:
        store.close()


def test_queue_target_rotation_keeps_fifo_across_aliases_and_limits_failures(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "rotate.db")
    try:

        def enqueue(addr: str, body: str) -> None:
            store.post_message(from_addr="human", to_addr=addr, body=body, status="queued")

        enqueue("zz-worker", "oldest")
        enqueue("a-alias", "same terminal")
        for i in range(200):
            enqueue(f"offline/t{i}", "waiting")
            enqueue("dead", "exited")
        enqueue("z-ready", "next page")
        snap = {
            "terminals": [
                {"address": "a1", "name": "zz-worker"},
                {"address": "local/a1", "name": "a-alias"},
                {"address": "z-ready"},
            ]
        }
        sent = []

        def sender(addr: str, body: str) -> bool:
            sent.append(body)
            return True

        first = deliver_queued_messages_once(store, snap, hc_sender=sender)
        assert sent == ["oldest"]
        assert len(first["failed"]) == 1
        deliver_queued_messages_once(store, snap, hc_sender=sender)
        assert sent == ["oldest", "next page"]
        deliver_queued_messages_once(store, snap, hc_sender=sender)
        assert sent == ["oldest", "next page", "same terminal"]
    finally:
        store.close()


def test_queue_tick_delivers_past_offline_backlog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = HubStore(tmp_path / "queue.db")
    try:
        for _ in range(200):
            store.post_message(from_addr="human", to_addr="offline/t1", body="waiting", status="queued")
        ready = [
            store.post_message(from_addr="human", to_addr=addr, body=body, status="queued")
            for addr, body in [("local/t2", "first"), ("local/t2", "second"), ("local/t3", "other")]
        ]
        snapshot = {
            "machines": [],
            "terminals": [{"address": addr, "state": "live", "status": "idle"} for addr in ("t2", "t3")],
        }
        sent = []
        reads = []
        get_message = store.get_message

        def read(msg_id: str) -> dict[str, Any] | None:
            reads.append(msg_id)
            return get_message(msg_id)

        monkeypatch.setattr(store, "get_message", read)
        result = deliver_queued_messages_once(store, snapshot, hc_sender=lambda addr, body: sent.append(body) or True)
        assert reads == [ready[0]["id"], ready[2]["id"]]
        assert result["skipped"] == 200
        assert sent == ["first", "other"]
        assert [store.get_message(m["id"])["status"] for m in ready] == ["delivered", "queued", "delivered"]
    finally:
        store.close()


def test_idle_delivery_loop_skips_hc_and_ps_when_queue_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from fastapi.testclient import TestClient

    import herdr_team.activity as activity_mod

    hc_calls = 0
    ps_calls = 0
    delivered: list[tuple[str, str]] = []

    def counting_hc(args: list[str]) -> dict[str, Any]:
        nonlocal hc_calls
        hc_calls += 1
        return {
            "local_machine": "local",
            "machines": [],
            "terminals": [{"address": "t1", "state": "live", "status": "idle", "agent": "pi", "pid": 1}],
        }

    def counting_ps() -> str:
        nonlocal ps_calls
        ps_calls += 1
        return ""

    monkeypatch.setattr(activity_mod, "_default_ps_runner", counting_ps)

    app = create_app(
        db_path=tmp_path / "idle_delivery.db",
        hub_token=HUB_TOKEN,
        hc_runner=counting_hc,
        hc_sender=lambda addr, body: delivered.append((addr, body)) or True,
        start_scheduler=True,
        reconcile_interval_sec=60.0,
        delivery_interval_sec=0.02,
    )
    with TestClient(app):
        # Also include a human-addressed queued message (must not trigger terminal hc/ps polls)
        app.state.store.post_message(from_addr="local/t1", to_addr="human", body="report", status="queued")
        time.sleep(0.18)
        assert hc_calls == 0
        assert ps_calls == 0

        # Enqueue a terminal message -> delivery polls hc ls once and delivers without running ps
        app.state.store.post_message(from_addr="human", to_addr="local/t1", body="ping", status="queued")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not delivered:
            time.sleep(0.02)
        assert delivered == [("t1", "ping")]
        calls_after_delivery = hc_calls
        assert calls_after_delivery >= 1
        assert ps_calls == 0

        # Queue empty again -> no further hc or ps calls from delivery
        time.sleep(0.12)
        assert hc_calls == calls_after_delivery
        assert ps_calls == 0
