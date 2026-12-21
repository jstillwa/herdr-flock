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


def test_claim_enforces_fifo_against_earlier_queued_messages(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "fifo.db")
    try:
        m_unres = store.post_message(from_addr="human", to_addr="t1", body="unresolved", status="queued")
        with store._tx() as conn:
            conn.execute("UPDATE messages SET identity_state = 'unresolved' WHERE id = ?", (m_unres["id"],))
        m1 = store.post_message(from_addr="human", to_addr="t1", body="first", status="queued")
        m2 = store.post_message(from_addr="human", to_addr="local/t1", body="second", status="queued")
        # Force identical created_at so rowid breaks the tie deterministically
        with store._tx() as conn:
            conn.execute(
                "UPDATE messages SET created_at = '2026-06-01T00:00:00+00:00' WHERE id IN (?, ?, ?)",
                (m_unres["id"], m1["id"], m2["id"]),
            )
        code_m2, payload_m2 = store.claim_message(
            m2["id"],
            owner="desktop",
            require_fifo=True,
            target_aliases=["t1", "local/t1"],
        )
        assert code_m2 == 409
        assert payload_m2["detail"] == "earlier_queued_message_exists"
        assert payload_m2["blocking_message_id"] == m1["id"]

        # expected_to_addrs alone (without target_aliases) must also enforce cross-alias FIFO
        code_m2_exp, payload_m2_exp = store.claim_message(
            m2["id"],
            owner="desktop",
            require_fifo=True,
            expected_to_addrs=["t1", "local/t1"],
        )
        assert code_m2_exp == 409
        assert payload_m2_exp["detail"] == "earlier_queued_message_exists"
        assert payload_m2_exp["blocking_message_id"] == m1["id"]

        # Unresolved earlier message must NOT block the canonical head m1
        code_m1, payload_m1 = store.claim_message(
            m1["id"],
            owner="desktop",
            require_fifo=True,
            target_aliases=["t1", "local/t1"],
        )
        assert code_m1 == 200
        assert payload_m1["status"] == "delivering"
    finally:
        store.close()


def test_claim_destination_fence_rejects_retargeted_messages_and_batches(tmp_path: Path) -> None:
    app = create_app(tmp_path / "fence.db", HUB_TOKEN, start_scheduler=False, hub_machine="dev-box")
    store = app.state.store
    with _asgi_client(app) as client:
        m1 = store.post_message(from_addr="human", to_addr="dev-box/t1", body="first", status="queued")
        m2 = store.post_message(from_addr="human", to_addr="dev-box/t1", body="second", status="queued")
        store.retarget_delivery(["dev-box/t1"], "dev-box/t9", "dev-box")

        # 1. Store claim_message rejects stale target_aliases and expected_to_addrs
        c_alias, p_alias = store.claim_message(
            m1["id"], owner="hub", require_fifo=True, target_aliases=["dev-box/t1", "t1"]
        )
        assert c_alias == 409
        assert p_alias["detail"] == "target_retargeted"

        c_exp, p_exp = store.claim_message(m1["id"], owner="hub", expected_to_addrs=["dev-box/t1"])
        assert c_exp == 409
        assert p_exp["detail"] == "target_retargeted"

        # 2. HTTP claim route enforces expected_to_addrs (mismatch -> 409, empty -> 409, non-list -> 400, match -> 200)
        r_bad_type = client.post(
            f"/messages/{m1['id']}/claim",
            json={"expected_to_addrs": "dev-box/t9"},
            headers=_auth_headers(),
        )
        assert r_bad_type.status_code == 400

        r_empty = client.post(
            f"/messages/{m1['id']}/claim",
            json={"expected_to_addrs": []},
            headers=_auth_headers(),
        )
        assert r_empty.status_code == 409
        assert r_empty.json()["detail"] == "target_retargeted"

        r_mismatch = client.post(
            f"/messages/{m1['id']}/claim",
            json={"expected_to_addrs": ["dev-box/t1"]},
            headers=_auth_headers(),
        )
        assert r_mismatch.status_code == 409
        assert r_mismatch.json()["detail"] == "target_retargeted"

        # 3. claim_message_batch rejects retargeted head and stops before a retargeted tail
        b_code, b_payload = store.claim_message_batch(
            [m1["id"], m2["id"]],
            owner="hub",
            target_aliases=["dev-box/t1"],
        )
        assert b_code == 409
        assert b_payload["detail"] == "target_retargeted"

        m_ok = store.post_message(from_addr="human", to_addr="dev-box/t2", body="stay", status="queued")
        m_moved = store.post_message(from_addr="human", to_addr="dev-box/t2", body="move", status="queued")
        with store._tx() as conn:
            conn.execute("UPDATE messages SET to_addr = 'dev-box/t9' WHERE id = ?", (m_moved["id"],))
        b2_code, b2_payload = store.claim_message_batch(
            [m_ok["id"], m_moved["id"]],
            owner="hub",
            expected_to_addrs=["dev-box/t2"],
        )
        assert b2_code == 200
        assert [m["id"] for m in b2_payload["messages"]] == [m_ok["id"]]
        assert store.get_message(m_moved["id"])["status"] == "queued"

        # Matching expected_to_addrs succeeds via HTTP
        r_ok = client.post(
            f"/messages/{m1['id']}/claim",
            json={"expected_to_addrs": ["dev-box/t9"]},
            headers=_auth_headers(),
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["to_addr"] == "dev-box/t9"


def test_cancel_clears_lease_and_forbids_failed_ack_resurrection(tmp_path: Path) -> None:
    from herdr_team.hub.store_messages_delivery import cancel_dispatches_for_lease_conn

    store = HubStore(tmp_path / "cancel_failed.db")
    try:
        msg = store.post_message(
            from_addr="dev-box/lead",
            to_addr="dev-box/t1",
            body="Assigned bd-cancel",
            bead_id="bd-cancel",
            run_id="run-1",
            kind="dispatch",
            status="queued",
        )
        code, claimed = store.claim_message(msg["id"], owner="hub", lease_sec=60.0)
        assert code == 200
        token = claimed["claim_token"]
        assert token

        with store._tx() as conn:
            n = cancel_dispatches_for_lease_conn(conn, bead_id="bd-cancel", run_id="run-1", last_error="lease_expired")
        assert n == 1
        cancelled = store.get_message(msg["id"])
        assert cancelled is not None
        assert cancelled["status"] == "failed"
        assert cancelled["claim_token"] == ""
        assert cancelled["delivery_owner"] == ""
        assert cancelled["lease_expires_at"] is None
        assert cancelled["next_retry_at"] is None

        # Late acks (queued or delivered, with matching token or empty token) must NOT resurrect
        for ack_status in ("queued", "delivered"):
            for tok in (token, ""):
                a_code, a_payload = store.ack_message_delivery(
                    msg["id"],
                    status=ack_status,
                    claim_token=tok,
                    consume_attempt=False,
                )
                assert a_code == 409
                assert a_payload["detail"] == "message_already_failed"
        assert store.get_message(msg["id"])["status"] == "failed"

        # Even if a legacy failed row still has a matching claim_token, failed -> queued is rejected
        with store._tx() as conn:
            conn.execute("UPDATE messages SET claim_token = 'legacy-tok' WHERE id = ?", (msg["id"],))
        l_code, l_payload = store.ack_message_delivery(
            msg["id"],
            status="queued",
            claim_token="legacy-tok",
            consume_attempt=False,
        )
        assert l_code == 409
        assert l_payload["detail"] == "message_already_failed"
        assert store.get_message(msg["id"])["status"] == "failed"
    finally:
        store.close()


def test_claim_uses_live_clock_unless_force_now(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from herdr_team.hub.delivery import deliver_persistent_dispatch
    from herdr_team.terminals import TerminalIndex

    store = HubStore(tmp_path / "live_clock.db")
    try:
        stale_dt = datetime.now(UTC) - timedelta(seconds=120)
        stale_iso = stale_dt.isoformat()
        m1 = store.post_message(from_addr="human", to_addr="local/t1", body="single", status="queued")
        m2 = store.post_message(from_addr="human", to_addr="local/t2", body="batch", status="queued")
        m3 = store.post_message(from_addr="human", to_addr="local/t3", body="forced", status="queued")

        c1, p1 = store.claim_message(m1["id"], owner="hub", lease_sec=30.0, now_iso=stale_iso)
        assert c1 == 200
        exp1 = datetime.fromisoformat(p1["lease_expires_at"])
        assert exp1 > datetime.now(UTC) + timedelta(seconds=15)

        c2, p2 = store.claim_message_batch([m2["id"]], owner="hub", lease_sec=30.0, now_iso=stale_iso)
        assert c2 == 200
        exp2 = datetime.fromisoformat(p2["messages"][0]["lease_expires_at"])
        assert exp2 > datetime.now(UTC) + timedelta(seconds=15)

        c3, p3 = store.claim_message(m3["id"], owner="hub", lease_sec=5.0, now_iso=stale_iso, force_now=True)
        assert c3 == 200
        exp3 = datetime.fromisoformat(p3["lease_expires_at"])
        assert exp3 < datetime.now(UTC)

        # deliver_persistent_dispatch passes now_iso=None so slow pre-send tick clocks do not expire claims
        seen_exp: list[datetime] = []

        def _check_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            del addr, body
            for row in store.list_delivering_messages():
                if row["to_addr"] == "local/t4":
                    seen_exp.append(datetime.fromisoformat(row["lease_expires_at"]))
            return True, {}

        idx = TerminalIndex.from_snapshot({"terminals": [{"address": "t4", "state": "live", "status": "idle"}]})
        deliver_persistent_dispatch(
            store,
            idx,
            run_id="",
            agent="coder",
            prompt="hello",
            canonical_to="local/t4",
            send_addr="t4",
            target_machine="local",
            term_status="idle",
            hc_sender=_check_sender,
            lease_sec=30.0,
            now_ts=stale_dt,
        )
        assert len(seen_exp) == 1
        assert seen_exp[0] > datetime.now(UTC) + timedelta(seconds=15)
    finally:
        store.close()


def test_rejects_leaseless_delivering_status_on_post_and_patch(tmp_path: Path) -> None:
    from herdr_team.core.errors import BadRequestError

    app = create_app(tmp_path / "no_leaseless.db", HUB_TOKEN, start_scheduler=False, hub_machine="dev-box")
    store = app.state.store
    with _asgi_client(app) as client:
        with pytest.raises(BadRequestError, match="cannot_set_delivering_without_claim"):
            store.post_message(from_addr="human", to_addr="dev-box/t1", body="bad", status="delivering")

        r_post = client.post(
            "/messages",
            json={"from_addr": "human", "to_addr": "dev-box/t1", "body": "bad", "status": "delivering"},
            headers=_auth_headers(),
        )
        assert r_post.status_code == 400
        assert "cannot_set_delivering_without_claim" in r_post.text

        ok = store.post_message(from_addr="human", to_addr="dev-box/t1", body="ok", status="queued")
        with pytest.raises(BadRequestError, match="cannot_set_delivering_without_claim"):
            store.update_message(ok["id"], {"status": "delivering"})

        r_patch = client.patch(
            f"/messages/{ok['id']}",
            json={"status": "delivering"},
            headers=_auth_headers(),
        )
        assert r_patch.status_code == 400
        assert "cannot_set_delivering_without_claim" in r_patch.text
        assert store.get_message(ok["id"])["status"] == "queued"


def test_list_messages_supports_order_asc_and_to_addr_filter(tmp_path: Path) -> None:
    app = create_app(tmp_path / "list_order.db", HUB_TOKEN, start_scheduler=False, hub_machine="dev-box")
    store = app.state.store
    with _asgi_client(app) as client:
        m1 = store.post_message(from_addr="human", to_addr="dev-box/t1", body="oldest", status="queued")
        store.post_message(from_addr="human", to_addr="dev-box/t2", body="other", status="queued")
        m2 = store.post_message(from_addr="human", to_addr="dev-box/t1", body="newest", status="queued")
        with store._tx() as conn:
            conn.execute("UPDATE messages SET created_at = '2026-06-01T00:00:00+00:00'")

        r_asc = client.get(
            "/messages",
            params={"to_addr": "dev-box/t1", "order": "asc", "limit": 1},
            headers=_auth_headers(),
        )
        assert r_asc.status_code == 200
        assert [m["id"] for m in r_asc.json()["items"]] == [m1["id"]]

        r_desc = client.get(
            "/messages",
            params={"to_addr": "dev-box/t1", "order": "desc", "limit": 1},
            headers=_auth_headers(),
        )
        assert r_desc.status_code == 200
        assert [m["id"] for m in r_desc.json()["items"]] == [m2["id"]]

        r_bad = client.get("/messages", params={"order": "sideways"}, headers=_auth_headers())
        assert r_bad.status_code == 400


def test_list_pending_dispatch_beads_for_run_unbounded_past_500(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "pending_beads.db")
    try:
        m_q = store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="older queued dispatch",
            bead_id="bd-older",
            run_id="run-1",
            kind="dispatch",
            status="queued",
        )
        m_d = store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="delivering dispatch",
            bead_id="bd-inflight",
            run_id="run-1",
            kind="dispatch",
            status="queued",
        )
        assert store.claim_message(m_d["id"], owner="hub")[0] == 200
        store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="non-dispatch",
            bead_id="bd-req",
            run_id="run-1",
            kind="request",
            status="queued",
        )
        store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="delivered dispatch",
            bead_id="bd-done",
            run_id="run-1",
            kind="dispatch",
            status="delivered",
        )
        store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="other run dispatch",
            bead_id="bd-other",
            run_id="run-2",
            kind="dispatch",
            status="queued",
        )
        for i in range(550):
            store.post_message(
                from_addr="lead",
                to_addr="local/t9",
                body=f"noise {i}",
                bead_id=f"bd-noise-{i}",
                run_id="run-noise",
                kind="dispatch",
                status="queued",
            )
        assert m_q["status"] == "queued"
        assert store.list_pending_dispatch_beads_for_run("run-1") == {"bd-older", "bd-inflight"}
        assert store.list_pending_dispatch_beads_for_run("") == set()
    finally:
        store.close()


def test_lease_cancel_clears_claim_token_and_blocks_resurrection(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "lease_cancel_ack.db")
    try:
        _, run = store.create_run_intent(
            bead_id="bd-c41",
            agent="coder",
            machine="local",
            terminal="local/t1",
        )
        store.update_run(run["id"], {"status": "running"})
        msg = store.post_message(
            from_addr="lead",
            to_addr="local/t1",
            body="do work",
            bead_id="bd-c41",
            run_id=run["id"],
            kind="dispatch",
            status="queued",
        )
        code, claimed = store.claim_message(msg["id"], owner="hub")
        assert code == 200
        old_token = claimed["claim_token"]
        assert old_token

        rel = store.release_expired_or_breaker_lease(
            "bd-c41",
            run_id=run["id"],
            status="released",
            reason="breaker:loop",
        )
        assert rel is not None

        cancelled = store.get_message(msg["id"])
        assert cancelled is not None
        assert cancelled["status"] == "failed"
        assert cancelled["claim_token"] == ""
        assert cancelled["delivery_owner"] == ""
        assert cancelled["lease_expires_at"] is None
        assert cancelled["next_retry_at"] is None
        assert cancelled["last_error"] == "breaker:loop"

        ack_code, ack_payload = store.ack_message_delivery(
            msg["id"],
            status="queued",
            claim_token=old_token,
        )
        assert ack_code == 409
        assert ack_payload["detail"] == "message_already_failed"
        assert store.get_message(msg["id"])["status"] == "failed"
    finally:
        store.close()
