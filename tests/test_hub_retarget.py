"""Tests for POST /messages/retarget, retarget_messages, retarget_questions, and HubClient.retarget_delivery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.core.errors import BadRequestError
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.store_messages import retarget_messages
from herdr_team.hub.store_questions import retarget_questions
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from herdr_team.identity import InvalidIdentityError, discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import HUB_TOKEN, IdentityHcRunner, _asgi_client, _auth_headers


def test_retarget_messages_handles_variants_expired_leases_and_projects(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "retarget_msgs.db", strict_identity=False)
    try:
        db = store.db
        now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
        expired_iso = (now - timedelta(seconds=30)).isoformat()
        active_iso = (now + timedelta(seconds=60)).isoformat()
        retry_iso = (now + timedelta(seconds=120)).isoformat()

        # 1. Queued canonical match with next_retry_at & bounced_to set
        q_canon = store.post_message(
            from_addr="core:src1/lead",
            to_addr="core:src1/t1",
            body="canon queued",
            bead_id="b-1",
            project="proj-a",
            status="queued",
            next_retry_at=retry_iso,
            bounced_to="core:src1/lead",
        )
        # 2. Queued raw variant match ("t1")
        q_raw = store.post_message(
            from_addr="human",
            to_addr="t1",
            body="raw queued",
            bead_id="b-1",
            project="proj-a",
            status="queued",
        )
        # 3. Queued local/t1 match (when "local/t1" is also listed or via raw/canonical)
        q_local = store.post_message(
            from_addr="human",
            to_addr="local/t1",
            body="local queued",
            bead_id="b-1",
            project="proj-a",
            status="queued",
        )
        # 4. Expired delivering lease for canonical target -> should be reclaimed & retargeted
        q_expired = store.post_message(
            from_addr="human",
            to_addr="core:src1/t1",
            body="expired lease",
            bead_id="b-1",
            project="proj-a",
            status="queued",
        )
        code_exp, claimed_exp = store.claim_message(
            q_expired["id"],
            owner="hub",
            lease_sec=5.0,
            now_iso=(now - timedelta(seconds=40)).isoformat(),
            force_now=True,
        )
        assert code_exp == 200
        assert claimed_exp["status"] == "delivering"
        assert claimed_exp["lease_expires_at"] < expired_iso

        # 5. Active (non-expired) delivering lease -> must NOT be touched
        q_active = store.post_message(
            from_addr="human",
            to_addr="core:src1/t1",
            body="active lease",
            bead_id="b-1",
            project="proj-a",
            status="queued",
        )
        code_act, claimed_act = store.claim_message(
            q_active["id"],
            owner="hub",
            lease_sec=120.0,
            now_iso=(now - timedelta(seconds=40)).isoformat(),
            force_now=True,
        )
        assert code_act == 200
        assert claimed_act["lease_expires_at"] >= active_iso

        # 6. Delivered and failed messages -> must NOT be touched
        m_delivered = store.post_message(
            from_addr="human",
            to_addr="core:src1/t1",
            body="already delivered",
            project="proj-a",
            status="delivered",
        )
        m_failed = store.post_message(
            from_addr="human",
            to_addr="core:src1/t1",
            body="already failed",
            project="proj-a",
            status="failed",
        )

        # 7. Other project using same raw terminal name & another machine's terminal -> untouched
        m_other_proj = store.post_message(
            from_addr="human",
            to_addr="t1",
            body="other project",
            project="proj-b",
            status="queued",
        )
        m_other_mach = store.post_message(
            from_addr="human",
            to_addr="core:other1/t1",
            body="other machine",
            project="proj-a",
            status="queued",
        )

        rev_before = store.revision
        res = retarget_messages(
            db,
            ["core:src1/t1", "local/t1"],
            "core:dst1/t9",
            "core:dst1",
            project="proj-a",
            now_iso=now.isoformat(),
        )
        assert store.revision > rev_before
        assert res["to_terminal"] == "core:dst1/t9"
        assert res["to_machine"] == "core:dst1"
        assert res["reclaimed"] == 1
        assert res["reclaimed_ids"] == [q_expired["id"]]
        assert set(res["message_ids"]) == {q_canon["id"], q_raw["id"], q_local["id"], q_expired["id"]}
        assert res["retargeted"] == 4

        for mid in (q_canon["id"], q_raw["id"], q_local["id"], q_expired["id"]):
            msg = store.get_message(mid)
            assert msg is not None
            assert msg["status"] == "queued"
            assert msg["to_addr"] == "core:dst1/t9"
            assert msg["next_retry_at"] is None
            assert msg["bounced_to"] == ""
            assert msg["delivery_owner"] == ""
            assert msg["claim_token"] == ""
            assert msg["lease_expires_at"] is None

        # Active lease, delivered, failed, other project, other machine all untouched
        act_msg = store.get_message(q_active["id"])
        assert act_msg is not None
        assert act_msg["status"] == "delivering"
        assert act_msg["to_addr"] == "core:src1/t1"

        deliv_msg = store.get_message(m_delivered["id"])
        assert deliv_msg is not None and deliv_msg["to_addr"] == "core:src1/t1"

        fail_msg = store.get_message(m_failed["id"])
        assert fail_msg is not None and fail_msg["to_addr"] == "core:src1/t1"

        other_proj_msg = store.get_message(m_other_proj["id"])
        assert other_proj_msg is not None and other_proj_msg["to_addr"] == "t1"

        other_mach_msg = store.get_message(m_other_mach["id"])
        assert other_mach_msg is not None and other_mach_msg["to_addr"] == "core:other1/t1"

        # queue_targets triggers updated properly for delivery loop
        qt_rows = {
            str(r["to_addr"]): int(r["queued_count"])
            for r in store._conn.execute("SELECT to_addr, queued_count FROM queue_targets").fetchall()
        }
        assert "core:src1/t1" not in qt_rows
        assert "local/t1" not in qt_rows
        assert qt_rows["core:dst1/t9"] == 4
        assert qt_rows["t1"] == 1  # only proj-b remains on raw t1
        assert qt_rows["core:other1/t1"] == 1
    finally:
        store.close()


def test_retarget_questions_updates_pending_terminal_and_lead_addr_only(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "retarget_qs.db", strict_identity=False)
    try:
        _, run_a = store.create_run_intent(
            bead_id="b-a",
            agent="coder",
            machine="core:src1",
            project="proj-a",
            terminal="core:src1/t1",
        )
        _, run_b = store.create_run_intent(
            bead_id="b-b",
            agent="coder",
            machine="core:src1",
            project="proj-b",
            terminal="t1",
        )

        # 1. Pending question asked by moved worker (terminal matches, lead_addr differs)
        q_worker = store.create_question(
            bead_id="b-a",
            question="Proceed with option A?",
            run_id=run_a["id"],
            agent="coder",
            terminal="core:src1/t1",
            lead_addr="core:src1/lead",
        )
        # 2. Pending question where moved agent is the Lead (lead_addr matches raw variant)
        q_for_lead = store.create_question(
            bead_id="b-a2",
            question="Approve plan?",
            run_id=run_a["id"],
            agent="reviewer",
            terminal="core:src1/t2",
            lead_addr="t1",
        )
        # 3. Pending question where both terminal and lead_addr match
        q_both = store.create_question(
            bead_id="b-a3",
            question="Self lead question?",
            run_id=run_a["id"],
            agent="lead",
            terminal="core:src1/t1",
            lead_addr="core:src1/t1",
        )
        # 4. Already answered question -> must NOT be touched
        q_answered = store.create_question(
            bead_id="b-a4",
            question="Already answered?",
            run_id=run_a["id"],
            agent="coder",
            terminal="core:src1/t1",
            lead_addr="core:src1/lead",
        )
        store.answer_question(q_answered["id"], answer="Yes")

        # 5. Question belonging to another project -> must NOT be touched
        q_other_proj = store.create_question(
            bead_id="b-b",
            question="Other project question?",
            run_id=run_b["id"],
            agent="coder",
            terminal="t1",
            lead_addr="t1",
        )

        res = retarget_questions(
            store.db,
            ["core:src1/t1"],
            "core:dst1/t9",
            "core:dst1",
            project="proj-a",
        )
        assert res["retargeted"] == 3
        assert set(res["question_ids"]) == {q_worker["id"], q_for_lead["id"], q_both["id"]}

        got_worker = store.get_question(q_worker["id"])
        assert got_worker is not None
        assert got_worker["terminal"] == "core:dst1/t9"
        assert got_worker["lead_addr"] == "core:src1/lead"

        got_for_lead = store.get_question(q_for_lead["id"])
        assert got_for_lead is not None
        assert got_for_lead["terminal"] == "core:src1/t2"
        assert got_for_lead["lead_addr"] == "core:dst1/t9"

        got_both = store.get_question(q_both["id"])
        assert got_both is not None
        assert got_both["terminal"] == "core:dst1/t9"
        assert got_both["lead_addr"] == "core:dst1/t9"

        got_answered = store.get_question(q_answered["id"])
        assert got_answered is not None
        assert got_answered["terminal"] == "core:src1/t1"
        assert got_answered["lead_addr"] == "core:src1/lead"

        got_other = store.get_question(q_other_proj["id"])
        assert got_other is not None
        assert got_other["terminal"] == "t1"
        assert got_other["lead_addr"] == "t1"
    finally:
        store.close()


def test_post_messages_retarget_http_and_hub_client_strict_identity(tmp_path: Path) -> None:
    hc = IdentityHcRunner(
        server_status={"core": {"id": "dst1", "name": "dst-box"}, "live": 1},
        machine_ls={"machines": [{"id": "src1", "name": "src-box", "state": "connected"}]},
    )
    id_ctx = discover_identity_context(hc_runner=hc)
    sent: list[tuple[str, str]] = []

    def _sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent.append((addr, body))
        return True, {}

    app = create_app(
        db_path=tmp_path / "retarget_http.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_machine="core:dst1",
        identity_context=id_ctx,
        strict_identity=True,
        hc_sender=_sender,
    )
    store = app.state.store
    with _asgi_client(app) as raw_client:
        hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))

        hz = hub.healthz()
        assert "message_retarget" in hz["features"]

        _, run_a = store.create_run_intent(
            bead_id="b-move",
            agent="coder",
            machine="core:src1",
            project="proj-a",
            terminal="core:src1/t1",
            lead_addr="core:src1/lead",
        )
        _, run_other = store.create_run_intent(
            bead_id="b-other",
            agent="coder",
            machine="core:src1",
            project="proj-b",
            terminal="core:src1/t2",
            lead_addr="core:src1/lead",
        )

        q_msg = hub.post_message(
            "core:src1/lead",
            "core:src1/t1",
            "Pick up moved work",
            bead_id="b-move",
            run_id=run_a["id"],
            status="queued",
            project="proj-a",
        )
        delivered_msg = hub.post_message(
            "core:src1/lead",
            "core:src1/t1",
            "Already delivered",
            bead_id="b-move",
            run_id=run_a["id"],
            status="delivered",
            project="proj-a",
        )
        other_proj_msg = hub.post_message(
            "core:src1/lead",
            "core:src1/t2",
            "Other project queued",
            bead_id="b-other",
            run_id=run_other["id"],
            status="queued",
            project="proj-b",
        )

        pending_q = hub.create_question(
            "b-move",
            "Need clarification?",
            run_id=run_a["id"],
            agent="coder",
            terminal="core:src1/t1",
            lead_addr="core:src1/lead",
        )
        other_q = hub.create_question(
            "b-other",
            "Other project pending?",
            run_id=run_other["id"],
            agent="coder",
            terminal="core:src1/t2",
            lead_addr="core:src1/lead",
        )

        res = hub.retarget_delivery(
            ["core:src1/t1"],
            "core:dst1/t9",
            "core:dst1",
            project="proj-a",
        )
        assert res["messages"] == 1
        assert res["questions"] == 1
        assert res["message_ids"] == [q_msg["id"]]
        assert res["question_ids"] == [pending_q["id"]]
        assert res["to_terminal"] == "core:dst1/t9"
        assert res["to_machine"] == "core:dst1"

        # Delivered and other project records remain untouched
        assert store.get_message(delivered_msg["id"])["to_addr"] == "core:src1/t1"
        assert store.get_message(other_proj_msg["id"])["to_addr"] == "core:src1/t2"
        assert store.get_question(other_q["id"])["terminal"] == "core:src1/t2"

        # Answering the retargeted question routes the reply message to the NEW terminal
        answered = hub.answer_question(pending_q["id"], "Use option B")
        assert answered["reply_message"]["to_addr"] == "core:dst1/t9"

        # Delivering queued messages delivers the retargeted message + answer reply to the new terminal
        snap = id_ctx.enrich_snapshot(
            {
                "machines": [{"id": "core:src1", "name": "src-box", "state": "connected"}],
                "terminals": [
                    {"address": "t9", "state": "live", "status": "idle"},
                ],
            }
        )
        d_resp = raw_client.post("/messages/deliver", json=snap, headers=_auth_headers())
        assert d_resp.status_code == 200
        assert any(addr == "t9" and "Pick up moved work" in body for addr, body in sent)

        # Validation errors return 400
        for bad_payload in (
            {},
            {"from_terminals": [], "to_terminal": "core:dst1/t9"},
            {"from_terminals": [123], "to_terminal": "core:dst1/t9"},
            {"from_terminals": ["core:src1/t1"], "to_terminal": ""},
            {"from_terminals": ["core:src1/t1"], "to_terminal": "local/t9"},
            {"from_terminals": ["core:src1/t1"], "to_terminal": "core:dst1/t9", "to_machine": "core:other"},
        ):
            r_bad = raw_client.post("/messages/retarget", json=bad_payload, headers=_auth_headers())
            assert r_bad.status_code == 400, (bad_payload, r_bad.text)


def test_retarget_delivery_rolls_back_atomically_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = HubStore(tmp_path / "atomic_rollback.db", strict_identity=False)
    try:
        q_msg = store.post_message(
            from_addr="human",
            to_addr="core:src1/t1",
            body="queued",
            status="queued",
        )
        q_item = store.create_question(
            bead_id="b-1",
            question="Wait?",
            terminal="core:src1/t1",
        )

        def _boom(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("simulated question retarget failure")

        monkeypatch.setattr("herdr_team.hub.store_core.retarget_questions", _boom)
        with pytest.raises(RuntimeError, match="simulated question retarget failure"):
            store.retarget_delivery(["core:src1/t1"], "core:dst1/t9", "core:dst1")

        # Message retarget must have rolled back atomically!
        msg_after = store.get_message(q_msg["id"])
        assert msg_after is not None and msg_after["to_addr"] == "core:src1/t1"
        q_after = store.get_question(q_item["id"])
        assert q_after is not None and q_after["terminal"] == "core:src1/t1"
    finally:
        store.close()


def test_retarget_validation_errors_in_store() -> None:
    store = HubStore(":memory:", strict_identity=True)
    try:
        with pytest.raises(BadRequestError):
            retarget_messages(store.db, ["core:src1/t1"], "", "core:dst1")
        with pytest.raises(BadRequestError):
            retarget_questions(store.db, ["core:src1/t1"], "human", "core:dst1")
        with pytest.raises(InvalidIdentityError):
            retarget_messages(store.db, ["core:src1/t1"], "local/t9", "local")
        with pytest.raises(InvalidIdentityError):
            retarget_questions(store.db, ["core:src1/t1"], "core:dst1/t9", "core:other")
    finally:
        store.close()


def test_hub_client_retarget_delivery_subclient_parity() -> None:
    seen: list[tuple[str, str, str]] = []

    def handler(request: Any) -> Any:
        import json as _json

        import httpx

        raw_body = request.content.decode("utf-8")
        seen.append((request.method, request.url.path, raw_body))
        parsed = _json.loads(raw_body)
        if not parsed.get("from_terminals"):
            return httpx.Response(400, json={"detail": "from_terminals is required"})
        return httpx.Response(200, json={"messages": 2, "questions": 1})

    import httpx

    with HubClient("http://hub.local", "tok", transport=httpx.MockTransport(handler)) as hub:
        r1 = hub.retarget_delivery(["core:src1/t1"], "core:dst1/t9", "core:dst1")
        r2 = hub.messages.retarget_delivery("core:src1/t1", "core:dst1/t9", "core:dst1", project="proj-a")
        assert r1 == {"messages": 2, "questions": 1}
        assert r2 == {"messages": 2, "questions": 1}
        with pytest.raises(HubError) as exc_info:
            hub.retarget_delivery([], "core:dst1/t9")
        assert exc_info.value.status_code == 400
    assert len(seen) == 3
    assert seen[0][0:2] == ("POST", "/messages/retarget")
    assert seen[1][0:2] == ("POST", "/messages/retarget")


def test_retarget_protects_human_sentinel(tmp_path: Path) -> None:
    from herdr_team.hub.store_messages_delivery import expand_terminal_variants

    assert "human" not in expand_terminal_variants(["human", "box/human"])
    assert "local/human" not in expand_terminal_variants(["human", "box/human"])
    assert expand_terminal_variants(["box/human"]) == {"box/human"}

    app = create_app(
        db_path=tmp_path / "retarget_human.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_machine="dev-box",
    )
    store = app.state.store
    with _asgi_client(app) as client:
        human_msg = store.post_message(
            from_addr="dev-box/t1",
            to_addr="human",
            body="Do not retarget me",
            status="queued",
        )
        human_q = store.create_question(
            bead_id="b-human",
            question="Need human decision?",
            terminal="dev-box/t2",
            lead_addr="human",
        )
        r_bad = client.post(
            "/messages/retarget",
            json={"from_terminals": ["human"], "to_terminal": "dev-box/t9"},
            headers=_auth_headers(),
        )
        assert r_bad.status_code == 400
        assert "cannot_retarget_human_sentinel" in r_bad.text

        r_prefixed = client.post(
            "/messages/retarget",
            json={"from_terminals": ["box/human"], "to_terminal": "dev-box/t9"},
            headers=_auth_headers(),
        )
        assert r_prefixed.status_code == 200
        assert r_prefixed.json()["messages"] == 0
        assert r_prefixed.json()["questions"] == 0
        assert store.get_message(human_msg["id"])["to_addr"] == "human"
        assert store.get_question(human_q["id"])["lead_addr"] == "human"


def test_retarget_relinks_dispatch_run_id_explicit_and_auto(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "retarget_run_id.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_machine="dev-box",
    )
    store = app.state.store
    with _asgi_client(app) as client:
        _, r1 = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="dev-box",
            project="proj-a",
            terminal="dev-box/t1",
            is_temp=False,
        )
        store.update_run(r1["id"], {"status": "running"})
        _, r2 = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="dev-box",
            project="proj-a",
            terminal="dev-box/t2",
            is_temp=False,
        )
        store.update_run(r2["id"], {"status": "running"})
        _, r_stopped = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="dev-box",
            project="proj-a",
            terminal="dev-box/t3",
            is_temp=False,
        )
        store.stop_run(r_stopped["id"], reason="moved")

        # 1. Explicit to_run_id relinks dispatch message; non-dispatch keeps source run_id
        d_explicit = store.post_message(
            from_addr="dev-box/lead",
            to_addr="dev-box/t1",
            body="Assigned bd-exp",
            bead_id="bd-exp",
            run_id=r1["id"],
            kind="dispatch",
            project="proj-a",
            status="queued",
        )
        req_msg = store.post_message(
            from_addr="dev-box/lead",
            to_addr="dev-box/t1",
            body="FYI note",
            run_id=r1["id"],
            kind="request",
            project="proj-a",
            status="queued",
        )
        r_bad_run = client.post(
            "/messages/retarget",
            json={
                "from_terminals": ["dev-box/t1"],
                "to_terminal": "dev-box/t2",
                "to_run_id": "missing-run",
            },
            headers=_auth_headers(),
        )
        assert r_bad_run.status_code == 400
        assert "to_run_id_not_found" in r_bad_run.text

        r_stopped_target = client.post(
            "/messages/retarget",
            json={
                "from_terminals": ["dev-box/t1"],
                "to_terminal": "dev-box/t2",
                "to_run_id": r_stopped["id"],
            },
            headers=_auth_headers(),
        )
        assert r_stopped_target.status_code == 400
        assert "to_run_id_not_active" in r_stopped_target.text

        r_ok = client.post(
            "/messages/retarget",
            json={
                "from_terminals": ["dev-box/t1"],
                "to_terminal": "dev-box/t2",
                "to_machine": "dev-box",
                "to_run_id": r2["id"],
                "project": "proj-a",
            },
            headers=_auth_headers(),
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["to_run_id"] == r2["id"]
        assert store.get_message(d_explicit["id"])["run_id"] == r2["id"]
        assert store.get_message(req_msg["id"])["run_id"] == r1["id"]

        code, claimed = store.claim_message(d_explicit["id"], owner="hub")
        assert code == 200
        ack_code, _ = store.ack_message_delivery(
            d_explicit["id"],
            status="delivered",
            claim_token=claimed["claim_token"],
            recipient_addr="dev-box/t2",
            local_machine="dev-box",
        )
        assert ack_code == 200
        assert store.get_run(r2["id"])["bead_id"] == "bd-exp"
        assert store.get_run(r1["id"])["bead_id"] == ""

        # 2. Auto-relink when source run is stopped and target terminal has unique active persistent run
        store.update_run(r2["id"], {"bead_id": ""})
        d_auto = store.post_message(
            from_addr="dev-box/lead",
            to_addr="dev-box/t3",
            body="Assigned bd-auto",
            bead_id="bd-auto",
            run_id=r_stopped["id"],
            kind="dispatch",
            project="proj-a",
            status="queued",
        )
        r_auto = client.post(
            "/messages/retarget",
            json={
                "from_terminals": ["dev-box/t3"],
                "to_terminal": "dev-box/t2",
                "to_machine": "dev-box",
                "project": "proj-a",
            },
            headers=_auth_headers(),
        )
        assert r_auto.status_code == 200
        assert store.get_message(d_auto["id"])["run_id"] == r2["id"]
        code2, claimed2 = store.claim_message(d_auto["id"], owner="hub")
        assert code2 == 200
        ack_code2, _ = store.ack_message_delivery(
            d_auto["id"],
            status="delivered",
            claim_token=claimed2["claim_token"],
            recipient_addr="dev-box/t2",
            local_machine="dev-box",
        )
        assert ack_code2 == 200
        assert store.get_run(r2["id"])["bead_id"] == "bd-auto"
