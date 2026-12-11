"""Regression tests for append-only run_events (v21) and GET /events SSE revision push."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi.testclient import TestClient

from herdr_team.hub.app import create_app
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION
from herdr_team.hub.store_core import HubStore

HUB_TOKEN = "test-run-events-sse-token"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {HUB_TOKEN}"}


def test_run_events_migration_and_append_only_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    store = HubStore(db_path)
    try:
        version_row = store._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        assert version_row is not None
        assert int(version_row[0]) == LATEST_SCHEMA_VERSION
        assert LATEST_SCHEMA_VERSION >= 25

        cols = {str(r[1]) for r in store._conn.execute("PRAGMA table_info(run_events)").fetchall()}
        assert {"id", "run_id", "ts", "kind", "payload"}.issubset(cols)

        # 1. Status transitions: starting -> running -> exited_unreported -> running -> completed
        code, run = store.create_run_intent(
            bead_id="herdr-ev1",
            agent="coder",
            machine="box-1",
            terminal="box-1/t1",
            lead_addr="box-1/t0",
            project="proj",
        )
        assert code == 201
        run_id = str(run["id"])

        adopted = store.adopt_starting_run(run_id, terminal="box-1/t1")
        assert adopted is not None and adopted["status"] == "running"

        # OSC status change records run.osc_status only when status changes
        store.update_run_activity(
            run_id,
            last_turn=1,
            last_osc_status="working",
            idle_since=None,
            working_since="2026-12-01T00:00:00Z",
        )
        store.update_run_activity(
            run_id,
            last_turn=2,
            last_osc_status="working",
            idle_since=None,
        )
        store.update_run_activity(
            run_id,
            last_turn=2,
            last_osc_status="blocked",
            idle_since="2026-12-01T00:01:00Z",
        )

        # Watchdog notice + message in one transaction
        notice_res = store.claim_watchdog_notice_with_message(
            run_id,
            kind="blocked",
            turn=2,
            message={
                "from_addr": "box-1/t1",
                "to_addr": "box-1/t0",
                "bead_id": "herdr-ev1",
                "run_id": run_id,
                "kind": "report",
                "mode": "send",
                "status": "queued",
                "body": "Watchdog: blocked at turn 2",
            },
        )
        assert notice_res is not None
        _, notice_msg = notice_res

        # Claim + ack requeue + claim + ack delivered + delete on another message
        c_code, claimed = store.claim_message(notice_msg["id"], owner="hub:box-1")
        assert c_code == 200
        r_code, _ = store.ack_message_delivery(
            notice_msg["id"],
            status="queued",
            claim_token=claimed["claim_token"],
            last_error="busy",
            consume_attempt=False,
        )
        assert r_code == 200
        c2_code, claimed2 = store.claim_message(notice_msg["id"], owner="hub:box-1")
        assert c2_code == 200
        d_code, _ = store.ack_message_delivery(
            notice_msg["id"],
            status="delivered",
            claim_token=claimed2["claim_token"],
            recipient_addr="box-1/t0",
        )
        assert d_code == 200

        # Crash transition + heal + complete
        crash_res = store.transition_active_run_exited_with_notice(
            run_id,
            ended_at="2026-12-01T00:02:00Z",
            exit_code=1,
            notice_message=None,
        )
        assert crash_res is not None
        healed = store.heal_exited_run(run_id)
        assert healed is not None
        # Non-status update should NOT emit duplicate run.status event
        store.update_run(run_id, {"hops": 1})
        done = store.update_run(run_id, {"status": "completed", "outcome": "done"})
        assert done is not None

        # Question reply message
        q = store.create_question(
            bead_id="herdr-ev1",
            question="Proceed?",
            run_id=run_id,
            agent="coder",
            terminal="box-1/t1",
            lead_addr="box-1/t0",
        )
        answered = store.answer_question(q["id"], answer="yes")
        assert answered is not None and "reply_message" in answered and "lead_message" in answered

        # Delete queued reply message
        assert store.delete_message(answered["reply_message"]["id"]) is True

        events = list(reversed(store.list_run_events(run_id=run_id, limit=100)))
        kinds = [e["kind"] for e in events]
        assert kinds == [
            "run.status",  # -> starting
            "run.status",  # starting -> running
            "run.osc_status",  # '' -> working
            "run.osc_status",  # working -> blocked (no duplicate for working@turn2)
            "watchdog.notice",  # blocked notice
            "message.posted",  # watchdog notice message
            "message.claimed",  # claim 1
            "message.requeued",  # requeue
            "message.claimed",  # claim 2
            "message.delivered",  # delivered
            "run.status",  # running -> exited_unreported
            "watchdog.notice",  # crash notice
            "run.status",  # exited_unreported -> running
            "run.status",  # running -> completed
            "message.posted",  # answer_question reply
            "message.posted",  # answer_question lead notice
            "message.deleted",  # delete_message
        ]

        status_transitions = [
            (e["payload_data"]["from_status"], e["payload_data"]["to_status"])
            for e in events
            if e["kind"] == "run.status"
        ]
        assert status_transitions == [
            (None, "starting"),
            ("starting", "running"),
            ("running", "exited_unreported"),
            ("exited_unreported", "running"),
            ("running", "completed"),
        ]

        # All timestamps and JSON payloads are well-formed
        for ev in events:
            assert ev["run_id"] == run_id
            assert isinstance(ev["ts"], str) and (ev["ts"].endswith("+00:00") or "T" in ev["ts"])
            parsed = json.loads(ev["payload"])
            assert isinstance(parsed, dict)
    finally:
        store.close()


def test_events_sse_auth_bounds_and_testclient_stream_close(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "sse_auth.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        sse_heartbeat_sec=0.05,
    )
    with TestClient(app) as client:
        unauth = client.get("/events")
        assert unauth.status_code == 401

        assert client.get("/events?max_events=0", headers=_auth_headers()).status_code == 400
        assert client.get("/events?max_duration_sec=0", headers=_auth_headers()).status_code == 400

        health = client.get("/healthz", headers=_auth_headers())
        assert health.status_code == 200
        assert "events" in health.json()["features"]

        snap = client.get("/snapshot", headers=_auth_headers())
        assert snap.status_code == 200
        assert "events" in snap.json()["features"]
        rev = int(snap.json()["revision"])

        # Bounded by max_events=1 -> terminates immediately after initial frame
        with client.stream("GET", "/events?max_events=1", headers=_auth_headers()) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            body = "".join(resp.iter_text())
        assert f"id: {rev}" in body
        data_lines = [ln[5:].strip() for ln in body.splitlines() if ln.startswith("data:")]
        assert len(data_lines) == 1
        assert json.loads(data_lines[0]) == {"revision": rev}

        # Bounded by max_duration_sec when already at latest revision -> emits keepalive and exits
        t0 = time.monotonic()
        with client.stream(
            "GET",
            f"/events?since={rev}&max_duration_sec=0.14",
            headers=_auth_headers(),
        ) as resp_idle:
            assert resp_idle.status_code == 200
            idle_body = "".join(resp_idle.iter_text())
        assert time.monotonic() - t0 < 2.0
        assert ": keepalive" in idle_body
        assert "data:" not in idle_body
        assert len(app.state.store._revision_listeners) == 0


def test_events_sse_emits_only_revision_on_bumps_disconnect_and_shutdown(tmp_path: Path) -> None:
    async def _run() -> None:
        app = create_app(
            db_path=tmp_path / "sse_stream.db",
            hub_token=HUB_TOKEN,
            start_scheduler=False,
            sse_heartbeat_sec=0.06,
        )
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        sock.setblocking(False)
        port = sock.getsockname()[1]

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            timeout_graceful_shutdown=1.0,
        )
        server = uvicorn.Server(config)
        serve_task = asyncio.create_task(server.serve(sockets=[sock]))

        start_deadline = asyncio.get_running_loop().time() + 5.0
        while not server.started:
            if serve_task.done():
                await serve_task
                raise AssertionError("uvicorn server exited before starting")
            if asyncio.get_running_loop().time() > start_deadline:
                raise TimeoutError("uvicorn server failed to start within 5s")
            await asyncio.sleep(0.01)

        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                timeout=httpx.Timeout(3.0),
            ) as client:
                received: list[dict[str, Any]] = []
                saw_keepalive = False

                async with client.stream(
                    "GET",
                    "/events?max_events=3&max_duration_sec=5.0",
                    headers=_auth_headers(),
                ) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["content-type"].startswith("text/event-stream")
                    lines = resp.aiter_lines()

                    async def _next_event() -> dict[str, Any]:
                        nonlocal saw_keepalive
                        data_lines: list[str] = []
                        event_id: str | None = None
                        async for line in lines:
                            if line.startswith(":"):
                                saw_keepalive = True
                                continue
                            if line == "":
                                if data_lines:
                                    payload = json.loads("\n".join(data_lines))
                                    return {"id": event_id, "payload": payload}
                                continue
                            if line.startswith("id:"):
                                event_id = line[3:].strip()
                            elif line.startswith("data:"):
                                data_lines.append(line[5:].strip())
                        raise AssertionError("SSE stream ended unexpectedly")

                    # 1. Initial revision frame contains ONLY {"revision": ...}
                    ev0 = await asyncio.wait_for(_next_event(), timeout=2.0)
                    received.append(ev0)
                    assert list(ev0["payload"].keys()) == ["revision"]
                    initial_rev = ev0["payload"]["revision"]
                    assert ev0["id"] == str(initial_rev)

                    # 2. Mutate run -> SSE immediately pushes bumped revision (and nothing else)
                    create_resp = await client.post(
                        "/runs/intent",
                        headers=_auth_headers(),
                        json={"bead_id": "herdr-sse-1", "agent": "coder", "machine": "box-1"},
                    )
                    assert create_resp.status_code == 201
                    ev1 = await asyncio.wait_for(_next_event(), timeout=2.0)
                    received.append(ev1)
                    assert list(ev1["payload"].keys()) == ["revision"]
                    assert ev1["payload"]["revision"] > initial_rev

                    # 3. Wait past heartbeat_sec and mutate again -> keepalive comment + next revision
                    await asyncio.sleep(0.12)
                    msg_resp = await client.post(
                        "/messages",
                        headers=_auth_headers(),
                        json={
                            "from_addr": "human",
                            "to_addr": "box-1/t1",
                            "body": "hello",
                            "run_id": create_resp.json()["id"],
                        },
                    )
                    assert msg_resp.status_code == 201
                    ev2 = await asyncio.wait_for(_next_event(), timeout=2.0)
                    received.append(ev2)
                    assert list(ev2["payload"].keys()) == ["revision"]
                    assert ev2["payload"]["revision"] > ev1["payload"]["revision"]
                    assert saw_keepalive is True

                # 4. Reconnect with Last-Event-ID equal to latest revision does NOT emit stale event
                latest_rev = received[-1]["payload"]["revision"]
                async with client.stream(
                    "GET",
                    "/events?max_events=1&max_duration_sec=5.0",
                    headers={**_auth_headers(), "Last-Event-ID": str(latest_rev)},
                ) as resp2:
                    assert resp2.status_code == 200
                    lines2 = resp2.aiter_lines()

                    async def _trigger_bump() -> None:
                        await asyncio.sleep(0.05)
                        await client.post(
                            "/runs/intent",
                            headers=_auth_headers(),
                            json={"bead_id": "herdr-sse-2", "agent": "coder", "machine": "box-1"},
                        )

                    async def _read_one() -> dict[str, Any]:
                        data_lines2: list[str] = []
                        async for line in lines2:
                            if line.startswith(":"):
                                continue
                            if line == "" and data_lines2:
                                return json.loads("\n".join(data_lines2))
                            if line.startswith("data:"):
                                data_lines2.append(line[5:].strip())
                        raise AssertionError("SSE reconnect stream ended before bump")

                    bump_task = asyncio.create_task(_trigger_bump())
                    try:
                        parsed = await asyncio.wait_for(_read_one(), timeout=2.0)
                        assert list(parsed.keys()) == ["revision"]
                        assert parsed["revision"] > latest_rev
                    finally:
                        await bump_task

                # 5. Client disconnect while idle unregisters SSE listener promptly
                async with client.stream(
                    "GET",
                    "/events?max_duration_sec=5.0",
                    headers=_auth_headers(),
                ) as resp3:
                    assert resp3.status_code == 200
                    async for line in resp3.aiter_lines():
                        if line == "":
                            break
                # Wait briefly for ASGI disconnect to unregister listener
                for _ in range(40):
                    if len(app.state.store._revision_listeners) == 0:
                        break
                    await asyncio.sleep(0.025)
                assert len(app.state.store._revision_listeners) == 0

                # 6. App shutdown wakes any open SSE stream immediately
                async with client.stream(
                    "GET",
                    "/events?max_duration_sec=30.0",
                    headers=_auth_headers(),
                ) as resp4:
                    assert resp4.status_code == 200
                    lines4 = resp4.aiter_lines()
                    async for line in lines4:
                        if line == "":
                            break
                    app.state.ctx.mark_shutting_down()
                    app.state.store.notify_revision_listeners()

                    async def _drain_closed() -> None:
                        async for _ in lines4:
                            pass

                    await asyncio.wait_for(_drain_closed(), timeout=2.0)
                    assert len(app.state.store._revision_listeners) == 0
        finally:
            app.state.ctx.mark_shutting_down()
            app.state.store.notify_revision_listeners()
            server.should_exit = True
            await asyncio.wait_for(serve_task, timeout=5.0)
            sock.close()

    asyncio.run(asyncio.wait_for(_run(), timeout=15.0))


def test_run_events_query_filtering_handoff_event_and_snapshot(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "run_events_query.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.get("/run-events").status_code == 401
        assert client.get("/run-events?since_id=-1", headers=_auth_headers()).status_code == 400

        # Create two runs on different beads
        r1 = client.post(
            "/runs/intent",
            headers=_auth_headers(),
            json={
                "bead_id": "herdr-tl-1",
                "agent": "coder",
                "machine": "box-1",
                "terminal": "box-1/t2",
                "lead_addr": "box-1/t1",
                "project": "proj-a",
            },
        ).json()
        r2 = client.post(
            "/runs/intent",
            headers=_auth_headers(),
            json={
                "bead_id": "herdr-tl-2",
                "agent": "reviewer",
                "machine": "box-1",
                "terminal": "box-1/t3",
                "lead_addr": "box-1/t1",
                "project": "proj-a",
            },
        ).json()

        # Patch run status + post message without run_id but with bead_id + create handoff
        assert (
            client.patch(
                f"/runs/{r1['id']}",
                headers=_auth_headers(),
                json={"status": "running", "terminal": "box-1/t2"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/messages",
                headers=_auth_headers(),
                json={
                    "from_addr": "box-1/t1",
                    "to_addr": "box-1/t2",
                    "bead_id": "herdr-tl-1",
                    "kind": "dispatch",
                    "body": "start work",
                },
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/handoffs",
                headers=_auth_headers(),
                json={
                    "bead_id": "herdr-tl-1",
                    "run_id": r1["id"],
                    "agent": "coder",
                    "project": "proj-a",
                    "outcome": "review",
                    "files": ["src/app.py"],
                    "verification": {"cmd": "pytest -q", "exit_code": 0},
                    "next": "reviewer",
                },
            ).status_code
            == 201
        )

        # Query by bead_id includes run.status, message.posted (without run_id), and handoff.created
        res1 = client.get("/run-events?bead_id=herdr-tl-1&limit=50", headers=_auth_headers())
        assert res1.status_code == 200
        items1 = res1.json()["items"]
        kinds1 = [it["kind"] for it in items1]
        assert "run.status" in kinds1
        assert "message.posted" in kinds1
        assert "handoff.created" in kinds1
        assert all(it["bead_id"] == "herdr-tl-1" for it in items1)
        handoff_ev = next(it for it in items1 if it["kind"] == "handoff.created")
        assert handoff_ev["payload_data"]["verification_passed"] is True
        assert handoff_ev["agent"] == "coder"

        # Query by run_id isolates r2
        res2 = client.get(f"/run-events?run_id={r2['id']}", headers=_auth_headers())
        assert res2.status_code == 200
        items2 = res2.json()["items"]
        assert len(items2) == 1
        assert items2[0]["bead_id"] == "herdr-tl-2"

        # Query by kind + since_id
        min_id = min(it["id"] for it in items1)
        res_since = client.get(
            f"/run-events?bead_id=herdr-tl-1&since_id={min_id}&kind=handoff.created",
            headers=_auth_headers(),
        )
        assert res_since.status_code == 200
        since_items = res_since.json()["items"]
        assert len(since_items) == 1
        assert since_items[0]["id"] > min_id

        # Limit clamps cleanly to 1..1000 like other list routes
        res_limit_low = client.get("/run-events?bead_id=herdr-tl-1&limit=0", headers=_auth_headers())
        assert res_limit_low.status_code == 200
        assert len(res_limit_low.json()["items"]) == 1
        res_limit_high = client.get("/run-events?bead_id=herdr-tl-1&limit=5000", headers=_auth_headers())
        assert res_limit_high.status_code == 200
        assert len(res_limit_high.json()["items"]) == len(items1)

        # Snapshot includes run_events and advertises feature
        snap = client.get("/snapshot", headers=_auth_headers()).json()
        assert "run_events" in snap["features"]
        assert isinstance(snap["run_events"], list)
        assert any(ev["kind"] == "handoff.created" and ev["bead_id"] == "herdr-tl-1" for ev in snap["run_events"])
