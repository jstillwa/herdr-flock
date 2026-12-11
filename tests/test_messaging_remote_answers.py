"""Tests for messaging reliability (queueing, name resolution, friendly targets, delivery engine)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app, deliver_queued_messages_once
from herdr_team.identity import discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import HUB_TOKEN, FlexibleHcRunner
from tests._hub_fixtures import make_messaging_env as _make_env
from tests._spawn_fixtures import FakeBeadsClient


def test_remote_worker_completion_fallback_and_answer_to_origin_lead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker on core:B reports completion and questions back to origin lead core:A via Hub."""
    from herdr_team.identity import IdentityContext

    hub_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-H", "name": "hub"}},
        {
            "machines": [
                {"id": "origin-core-A", "name": "hub-to-a", "state": "connected"},
                {"id": "worker-core-B", "name": "hub-to-b", "state": "connected"},
            ]
        },
    )
    worker_b_hc = FlexibleHcRunner(
        core_id="worker-core-B",
        core_name="worker-b",
        machines_ls=[],
        ls_payload={
            "machines": [],
            "terminals": [{"address": "t12", "name": "coder-b", "state": "live", "status": "idle"}],
        },
    )
    b_sends: list[list[str]] = []
    worker_b_hc.send_handler = lambda argv: (
        b_sends.append(list(argv)) or subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
    )

    hub_hc = FlexibleHcRunner(
        core_id="hub-core-H",
        core_name="hub",
        machines_ls=[
            {"id": "origin-core-A", "name": "hub-to-a", "state": "connected"},
            {"id": "worker-core-B", "name": "hub-to-b", "state": "connected"},
        ],
    )
    hub_sends: list[tuple[str, str]] = []

    app = create_app(
        db_path=tmp_path / "remote_complete.db",
        hub_token=HUB_TOKEN,
        identity_context=hub_ctx,
        strict_identity=True,
        hc_sender=lambda addr, body: hub_sends.append((addr, body)) or (True, {"ok": True}),
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient({"bd-1": {"title": "Remote task"}})
    try:
        lead_run = hub.create_run_intent(
            "", "planner", "core:origin-core-A", project="alpha", terminal="core:origin-core-A/t12", is_temp=False
        )
        hub.update_run(lead_run["id"], status="running")
        worker_run = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:worker-core-B",
            project="alpha",
            terminal="core:worker-core-B/t12",
            lead_addr="core:origin-core-A/t12",
        )
        hub.update_run(worker_run["id"], status="running")

        monkeypatch.setenv("HC_TERMINAL_ID", "t12")
        monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
        monkeypatch.setenv("TEAM_RUN_ID", worker_run["id"])

        q = cli.ask_question(
            bead_id="bd-1",
            question="Proceed with deploy?",
            hub_client=hub,
            bd_client=bd,
            hc_runner=worker_b_hc,
        )
        assert q["terminal"] == "core:worker-core-B/t12"
        assert q["lead_addr"] == "core:origin-core-A/t12"

        def fail_b_succeed_a(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if argv[-2] == "hub-to-b/t12":
                return subprocess.CompletedProcess(
                    argv, 1, stdout=json.dumps({"error": {"kind": "not_found", "message": "exited"}}), stderr=""
                )
            hub_sends.append((argv[-2], argv[-1]))
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        hub_hc.send_handler = fail_b_succeed_a
        ans = cli.answer_question(
            question_id=q["id"],
            answer="Yes, deploy",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hub_hc,
        )
        assert ans["delivered_to"] == "core:origin-core-A/t12"
        assert hub_sends[-1][0] == "hub-to-a/t12"

        hub_sends.clear()
        comp = cli.complete_bead(
            bead_id="bd-1",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            note="Done remotely",
            run_id=worker_run["id"],
            hc_runner=worker_b_hc,
        )
        assert comp["outcome"] == "review"
        assert b_sends == []
        queued = hub.list_messages(bead_id="bd-1", status="queued")
        assert len(queued) == 1
        assert queued[0]["from_addr"] == "core:worker-core-B/t12"
        assert queued[0]["to_addr"] == "core:origin-core-A/t12"

        hub_snap = hub_ctx.enrich_snapshot(
            {
                "machines": [{"name": "hub-to-a", "state": "connected"}],
                "terminals": [{"address": "hub-to-a/t12", "state": "live", "status": "idle"}],
            }
        )
        deliv = deliver_queued_messages_once(
            app.state.store,
            hub_snap,
            hc_sender=lambda addr, body: hub_sends.append((addr, body)) or (True, {"ok": True}),
            hub_machine="core:hub-core-H",
            identity_ctx=hub_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in deliv["delivered"]] == [queued[0]["id"]]
        assert hub_sends[0][0] == "hub-to-a/t12"
    finally:
        hub.close()
        app.state.store.close()


def test_answer_queues_reply_durably_when_both_hc_sends_fail_and_exits_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`team answer` writes the reply atomically to the outbox, leaves it queued on failed sends, and exits non-zero."""
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    store = app.state.store
    id_ctx = discover_identity_context(hc_runner=hc)
    try:
        lead_run = hub.create_run_intent(
            "", "planner", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t0", is_temp=False
        )
        hub.update_run(lead_run["id"], status="running")
        worker_run = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
            max_hops=5,
        )
        hub.update_run(worker_run["id"], status="running", hops=3)

        # 1. Worker dead (not_found), lead blocked -> both fail -> exits 1, queued reply targeted to lead (t0)
        q1 = cli.ask_question(
            bead_id="bd-1",
            question="Use option A or B?",
            options=["Option A", "Option B"],
            run_id=worker_run["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert q1["terminal"] == "core:dev-box-core/t1"
        assert q1["lead_addr"] == "core:dev-box-core/t0"

        def both_fail_worker_dead_lead_blocked(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target_arg = argv[-2] if len(argv) >= 2 else ""
            if target_arg == "t1":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "not_found", "message": "terminal t1 not found"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "blocked", "message": "terminal t0 is blocked"}}),
                stderr="",
            )

        hc.send_handler = both_fail_worker_dead_lead_blocked
        rc1 = cli.main(
            ["answer", q1["id"], "Option A", "--chosen", "1", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc1 == 1
        out1 = json.loads(capsys.readouterr().out)
        assert out1["question"]["status"] == "answered"
        assert out1["question"]["chosen"] == [0]
        assert out1["delivered_to"] == ""
        assert out1["queued"] is True
        assert out1["error"] == "reply_queued_delivery_failed"
        assert "blocked" in out1["delivery_error"]
        assert out1["message"]["status"] == "queued"
        assert out1["message"]["to_addr"] == "core:dev-box-core/t0"
        assert out1["message"]["attempts"] == 0
        assert out1["message"]["project"] == "alpha"
        assert hub.get_run(worker_run["id"])["hops"] == 0
        assert "stage:needs-human" not in bd.issues["bd-1"]["labels"]

        queued_bd1 = hub.list_messages(bead_id="bd-1", status="queued")
        assert len(queued_bd1) == 1
        assert queued_bd1[0]["id"] == out1["message"]["id"]
        assert f"Answer to {q1['id']} (bd-1): Option A" in queued_bd1[0]["body"]

        # Once lead becomes idle, hub delivery delivers the queued reply cleanly
        delivered_calls: list[tuple[str, str]] = []
        idle_snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t0", "name": "planner-lead", "state": "live", "status": "idle"}],
            }
        )
        deliv = deliver_queued_messages_once(
            store,
            idle_snap,
            hc_sender=lambda addr, body: delivered_calls.append((addr, body)) or (True, {}),
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in deliv["delivered"]] == [queued_bd1[0]["id"]]
        assert delivered_calls[0][0] == "t0"

        # 2. Worker blocked (live) and lead transport fails -> stays queued to worker (t1), exits 1
        q2 = cli.ask_question(
            bead_id="bd-1",
            question="Confirm retry?",
            run_id=worker_run["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )

        def both_fail_worker_blocked_lead_err(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target_arg = argv[-2] if len(argv) >= 2 else ""
            if target_arg == "t1":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "blocked", "message": "worker t1 blocked"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="connection refused")

        hc.send_handler = both_fail_worker_blocked_lead_err
        rc2 = cli.main(
            ["answer", q2["id"], "Confirmed", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc2 == 1
        out2 = json.loads(capsys.readouterr().out)
        assert out2["queued"] is True
        assert out2["message"]["status"] == "queued"
        assert out2["message"]["to_addr"] == "core:dev-box-core/t1"
        assert out2["message"]["to_agent"] == "coder"

        # 3. Direct POST /questions/{qid}/answer atomically enqueues reply in outbox in the same transaction
        worker_run2 = hub.create_run_intent(
            "bd-2",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t2",
            lead_addr="core:dev-box-core/t0",
            max_hops=4,
        )
        hub.update_run(worker_run2["id"], status="running", hops=2)
        q3 = cli.ask_question(
            bead_id="bd-2",
            question="Direct hub answer?",
            run_id=worker_run2["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        answered_direct = hub.answer_question(q3["id"], "Yes direct")
        assert answered_direct["status"] == "answered"
        assert answered_direct["reply_message"]["status"] == "queued"
        assert answered_direct["reply_message"]["to_addr"] == "core:dev-box-core/t2"
        assert answered_direct["reply_message"]["project"] == "alpha"
        assert answered_direct["lead_message"]["status"] == "queued"
        assert answered_direct["lead_message"]["to_addr"] == "core:dev-box-core/t0"
        assert hub.get_run(worker_run2["id"])["hops"] == 0
        queued_bd2 = hub.list_messages(bead_id="bd-2", status="queued")
        assert {m["id"] for m in queued_bd2} == {
            answered_direct["reply_message"]["id"],
            answered_direct["lead_message"]["id"],
        }
    finally:
        hub.close()
        store.close()


def test_exited_delivery_bounces_to_live_sender_and_prevents_loops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exited/finished/unknown recipients bounce back to live senders, keep human unchanged, label gone senders, and never loop."""
    _cfg, app, hub, _, _hc = _make_env(tmp_path, monkeypatch, strict=True)
    store = app.state.store
    id_ctx = app.state.ctx.identity_context
    assert id_ctx is not None
    try:
        # 1. Live terminal sender (t1) -> finished target (t2) + unknown target (t404) + dead send-time error (t3)
        long_body = "A" * 350
        m_fin = store.post_message(
            from_addr="core:dev-box-core/t1",
            to_addr="core:dev-box-core/t2",
            body=long_body,
            bead_id="herdr-rfb",
            project="herdr-app",
            from_agent="lead",
            to_agent="coder",
            status="queued",
        )
        m_unk = store.post_message(
            from_addr="core:dev-box-core/t1",
            to_addr="core:dev-box-core/t404",
            body="Ping missing target",
            bead_id="herdr-rfb",
            project="herdr-app",
            from_agent="lead",
            to_agent="reviewer",
            status="queued",
        )
        m_dead_send = store.post_message(
            from_addr="core:dev-box-core/t1",
            to_addr="core:dev-box-core/t3",
            body="Ping died during send",
            bead_id="herdr-rfb",
            project="herdr-app",
            from_agent="lead",
            to_agent="tester",
            status="queued",
        )
        # 2. Human sender -> finished target (t2): unchanged behavior, no bounce
        m_human = store.post_message(
            from_addr="human",
            to_addr="core:dev-box-core/t2",
            body="Human message to finished worker",
            bead_id="herdr-rfb",
            project="herdr-app",
            to_agent="coder",
            status="queued",
        )
        # 3. Gone sender (t99 finished) -> finished target (t2): no bounce, labeled undeliverable
        m_gone_sender = store.post_message(
            from_addr="core:dev-box-core/t99",
            to_addr="core:dev-box-core/t2",
            body="From exited worker",
            bead_id="herdr-rfb",
            project="herdr-app",
            from_agent="old-worker",
            to_agent="coder",
            status="queued",
        )

        snapshot = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [
                    {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
                    {"address": "t2", "name": "coder", "state": "finished", "exit_code": 0},
                    {"address": "t3", "name": "tester", "state": "live", "status": "idle"},
                    {"address": "t99", "name": "old-worker", "state": "finished", "exit_code": 0},
                ],
            }
        )

        delivered_calls: list[tuple[str, str]] = []

        def fake_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            if addr == "t3":
                return False, {"kind": "not_found", "message": "terminal t3 not found"}
            delivered_calls.append((addr, body))
            return True, {}

        # Tick 1: fails m_fin (finished), m_unk (unknown), m_dead_send (err_kind=dead) -> bounces to t1
        # Note: m_human and m_gone_sender share target t2 so they are deferred to later ticks (1 per target per tick).
        res1 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert {m["id"] for m in res1["failed"]} == {m_fin["id"], m_unk["id"], m_dead_send["id"]}
        for mid in (m_fin["id"], m_unk["id"], m_dead_send["id"]):
            row = store.get_message(mid)
            assert row is not None
            assert row["status"] == "failed"
            assert row["bounced_to"] == "core:dev-box-core/t1"

        bounces = [
            m
            for m in store.list_messages(to_addr="core:dev-box-core/t1", status="queued")
            if m["body"].startswith("[kind=report: terminal, do not reply with ack] Delivery failed:")
        ]
        assert len(bounces) == 3
        by_preview = {m["body"]: m for m in bounces}
        fin_b = next(b for body, b in by_preview.items() if "coder (core:dev-box-core/t2) exited" in body)
        assert fin_b["kind"] == "report"
        assert fin_b["from_addr"] == "watchdog"
        assert fin_b["bead_id"] == "herdr-rfb"
        assert fin_b["project"] == "herdr-app"
        assert fin_b["to_agent"] == "lead"
        assert "Original (truncated): " + ("A" * 297) + "..." in fin_b["body"]
        assert len("A" * 297 + "...") == 300
        assert any("reviewer (core:dev-box-core/t404) exited" in body for body in by_preview)
        assert any("tester (core:dev-box-core/t3) exited" in body for body in by_preview)

        # Tick 2 & 3: drain human + gone-sender messages for t2, and deliver 1 bounce per tick to t1
        res2 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in res2["failed"]] == [m_human["id"]]
        human_row = store.get_message(m_human["id"])
        assert human_row is not None
        assert human_row["status"] == "failed"
        assert human_row["last_error"] == "target terminal exited"
        assert human_row["bounced_to"] == ""

        res3 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in res3["failed"]] == [m_gone_sender["id"]]
        gone_row = store.get_message(m_gone_sender["id"])
        assert gone_row is not None
        assert gone_row["status"] == "failed"
        assert gone_row["last_error"] == "undeliverable: recipient exited"
        assert gone_row["bounced_to"] == ""

        # Still only 3 bounces total (human & gone-sender produced 0 new bounces)
        all_bounces = [
            m
            for m in store.list_messages(limit=200)
            if m["body"].startswith("[kind=report: terminal, do not reply with ack] Delivery failed:")
        ]
        assert len(all_bounces) == 3

        # 4. No bounce loops: if t1 exits before remaining queued bounces deliver,
        # the queued bounces fail with 'undeliverable: recipient exited' and NEVER create new bounces!
        snap_t1_gone = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [
                    {"address": "t1", "name": "lead", "state": "finished", "exit_code": 0},
                ],
            }
        )
        res_loop = deliver_queued_messages_once(
            store,
            snap_t1_gone,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert len(res_loop["failed"]) == 1
        failed_bounce = store.get_message(res_loop["failed"][0]["id"])
        assert failed_bounce is not None
        assert failed_bounce["status"] == "failed"
        assert failed_bounce["bounced_to"] == ""
        assert failed_bounce["last_error"] == "undeliverable: recipient exited"
        all_bounces_after = [
            m
            for m in store.list_messages(limit=200)
            if m["body"].startswith("[kind=report: terminal, do not reply with ack] Delivery failed:")
        ]
        assert len(all_bounces_after) == 3

        # 5. Single-message POST /messages/{id}/deliver and POST /messages/{id}/ack also bounce to live sender
        snap_t4_live = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [
                    {"address": "t4", "name": "planner", "state": "live", "status": "idle"},
                    {"address": "t2", "name": "coder", "state": "finished", "exit_code": 0},
                ],
            }
        )
        with httpx.Client(base_url="http://testserver", transport=SyncASGITransport(app)) as raw:
            headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
            m_single = store.post_message(
                from_addr="core:dev-box-core/t4",
                to_addr="core:dev-box-core/t2",
                body="Single deliver ping",
                bead_id="herdr-rfb",
                project="herdr-app",
                status="queued",
            )
            r_single = raw.post(f"/messages/{m_single['id']}/deliver", json=snap_t4_live, headers=headers)
            assert r_single.status_code == 409
            assert r_single.json()["detail"] == "target_terminal_exited"
            m_single_row = store.get_message(m_single["id"])
            assert m_single_row is not None
            assert m_single_row["bounced_to"] == "core:dev-box-core/t4"
            assert any(
                "Single deliver ping" in m["body"]
                for m in store.list_messages(to_addr="core:dev-box-core/t4", status="queued")
            )

            # Seed terminal snapshot in HubContext and verify ack with target terminal exited bounces
            app.state.ctx.record_terminal_snapshot(snap_t4_live, identity_ctx=id_ctx)
            m_ack_exit = store.post_message(
                from_addr="core:dev-box-core/t4",
                to_addr="core:dev-box-core/t2",
                body="Drain ack ping",
                bead_id="herdr-rfb",
                project="herdr-app",
                status="queued",
            )
            claimed = hub.claim_message(m_ack_exit["id"], owner="desktop")
            acked = hub.ack_message(
                m_ack_exit["id"],
                status="failed",
                claim_token=claimed["claim_token"],
                last_error="target terminal exited",
            )
            assert acked["status"] == "failed"
            assert acked["bounced_to"] == "core:dev-box-core/t4"
            assert any(
                "Drain ack ping" in m["body"]
                for m in store.list_messages(to_addr="core:dev-box-core/t4", status="queued")
            )
    finally:
        hub.close()
        store.close()
