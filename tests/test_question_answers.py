"""Unit and integration tests for question answer handling (herdr-t7i.25 items 1-4)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub_client import HubError
from herdr_team.hub_server import create_app, deliver_queued_messages_once
from herdr_team.identity import discover_identity_context
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers
from tests._hub_fixtures import make_messaging_env as _make_env


def test_item1_answer_notifies_lead_on_hub_and_cli_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Answering a question notifies the asking worker's lead_addr across Hub API and CLI paths."""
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
        )
        hub.update_run(worker_run["id"], status="running")

        # 1a. CLI answer delivers to worker AND notifies idle lead immediately
        q_cli = cli.ask_question(
            bead_id="bd-1",
            question="Pick cache?",
            options=["LRU", "LFU"],
            run_id=worker_run["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        sends: list[tuple[str, str]] = []
        hc.send_handler = lambda argv: (
            sends.append((argv[-2], argv[-1]))
            or subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        )
        rc = cli.main(
            ["answer", q_cli["id"], "LFU", "--chosen", "2", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["delivered_to"] == "core:dev-box-core/t1"
        assert out["lead_notified"] is True
        assert out["lead_queued"] is False
        assert out["lead_message"]["status"] == "delivered"
        assert out["lead_message"]["to_addr"] == "core:dev-box-core/t0"
        assert [addr for addr, _ in sends] == ["t1", "t0"]
        assert q_cli["id"] in sends[1][1]
        assert "LFU" in sends[1][1]

        # 1b. CLI answer when lead is busy exits 0 (worker got answer; lead notice safely queued & delivered later)
        q_busy_lead = cli.ask_question(
            bead_id="bd-1",
            question="Run smoke?",
            run_id=worker_run["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        sends.clear()

        def worker_ok_lead_busy(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target_arg = argv[-2] if len(argv) >= 2 else ""
            if target_arg == "t0":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "t0 is working, not idle"}}),
                    stderr="",
                )
            sends.append((target_arg, argv[-1]))
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        hc.send_handler = worker_ok_lead_busy
        rc2 = cli.main(
            ["answer", q_busy_lead["id"], "Yes", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["delivered_to"] == "core:dev-box-core/t1"
        assert out2["lead_notified"] is False
        assert out2["lead_queued"] is True
        assert out2["lead_message"]["status"] == "queued"
        assert out2["lead_message"]["to_addr"] == "core:dev-box-core/t0"

        idle_snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t0", "name": "planner", "state": "live", "status": "idle"}],
            }
        )
        deliv_calls: list[tuple[str, str]] = []
        deliv = deliver_queued_messages_once(
            store,
            idle_snap,
            hc_sender=lambda addr, body: deliv_calls.append((addr, body)) or (True, {}),
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in deliv["delivered"]] == [out2["lead_message"]["id"]]
        assert deliv_calls[0][0] == "t0"

        # 1c. Direct Hub API POST /questions/{qid}/answer queues both worker reply and lead notice
        q_hub = hub.create_question(
            "bd-1",
            "Hub direct?",
            run_id=worker_run["id"],
            agent="coder",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
        )
        ans_hub = hub.answer_question(q_hub["id"], "Direct yes")
        assert ans_hub["reply_message"]["to_addr"] == "core:dev-box-core/t1"
        assert ans_hub["reply_message"]["status"] == "queued"
        assert ans_hub["lead_message"]["to_addr"] == "core:dev-box-core/t0"
        assert ans_hub["lead_message"]["status"] == "queued"
        assert q_hub["id"] in ans_hub["lead_message"]["body"]

        # 1d. Self-question (terminal == lead_addr) does not create duplicate lead_message
        q_self = hub.create_question(
            "bd-1",
            "Self check?",
            terminal="core:dev-box-core/t0",
            lead_addr="core:dev-box-core/t0",
        )
        ans_self = hub.answer_question(q_self["id"], "Ok")
        assert ans_self["reply_message"]["to_addr"] == "core:dev-box-core/t0"
        assert "lead_message" not in ans_self
    finally:
        hub.close()
        store.close()


def test_item2_rejects_reanswer_unless_force_on_hub_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Second answer on an already-answered question is rejected unless --force / force=True."""
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    try:
        worker_run = hub.create_run_intent(
            "bd-2",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
        )
        hub.update_run(worker_run["id"], status="running")
        q = cli.ask_question(
            bead_id="bd-2",
            question="Pick mode?",
            options=["Fast", "Safe"],
            run_id=worker_run["id"],
            agent="coder",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )

        # First answer succeeds
        assert (
            cli.main(
                ["answer", q["id"], "Fast", "--chosen", "1", "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        capsys.readouterr()

        # Second CLI answer without --force fails and preserves original answer
        send_calls_before = len([c for c in hc.calls if len(c) > 1 and c[1] == "send"])
        rc_dup = cli.main(
            ["answer", q["id"], "Safe", "--chosen", "2", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_dup == 1
        err_out = json.loads(capsys.readouterr().out)
        assert err_out["error"] == "question_already_answered"
        assert len([c for c in hc.calls if len(c) > 1 and c[1] == "send"]) == send_calls_before
        stored = hub.get_question(q["id"])
        assert stored["answer"] == "Fast"
        assert stored["chosen"] == [0]

        # Direct Hub API call without force returns 409 Conflict and does not overwrite
        with pytest.raises(HubError) as exc_info:
            hub.answer_question(q["id"], "Safe", chosen=[1])
        assert exc_info.value.status_code == 409
        assert "question_already_answered" in str(exc_info.value)
        assert hub.get_question(q["id"])["answer"] == "Fast"

        # CLI --force overwrites and notifies
        rc_force = cli.main(
            ["answer", q["id"], "Safe", "--chosen", "2", "--force", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_force == 0
        force_out = json.loads(capsys.readouterr().out)
        assert force_out["question"]["answer"] == "Safe"
        assert force_out["question"]["chosen"] == [1]

        # Hub API force=True also succeeds
        hub_forced = hub.answer_question(q["id"], "Fast again", chosen=[0], force=True)
        assert hub_forced["answer"] == "Fast again"
        assert hub_forced["chosen"] == [0]
    finally:
        hub.close()
        app.state.store.close()


def test_item3_cli_chosen_one_based_validation_and_help(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI --chosen is 1-based (stored 0-based), validates range on CLI & Hub, and shows numbered options."""
    # Check `team answer --help` describes 1-based numbering
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args(["answer", "--help"])
    assert help_exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "1-based" in help_text
    assert "1..N" in help_text
    assert "0-based" in help_text
    assert "--force" in help_text

    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=False)
    bd.issues["bd-3"] = {"title": "Tier task", "labels": [], "comments": []}
    try:
        q3 = hub.create_question(
            "bd-3",
            "Choose tier?",
            options=["Small", "Medium", "Large"],
            multi=True,
        )
        # Out-of-range CLI --chosen 0 and --chosen 4 rejected with numbered options
        for bad_arg in ("0", "4", "-1"):
            rc_bad = cli.main(
                ["answer", q3["id"], "Medium", "--chosen", bad_arg, "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            assert rc_bad == 1
            bad_out = json.loads(capsys.readouterr().out)
            assert bad_out["error"] == "chosen_out_of_range"
            assert bad_out["valid_range"] == "1..3"
            assert bad_out["options"] == ["1. Small", "2. Medium", "3. Large"]
            assert hub.get_question(q3["id"])["status"] == "pending"

        # Valid 1-based choices 1 and 3 store 0-based [0, 2]
        rc_ok = cli.main(
            ["answer", q3["id"], "Small, Large", "--chosen", "1", "--chosen", "3", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_ok == 0
        ok_out = json.loads(capsys.readouterr().out)
        assert ok_out["question"]["chosen"] == [0, 2]

        # Question with no options rejects any --chosen
        q_empty = hub.create_question("bd-3", "Free text?")
        rc_empty = cli.main(
            ["answer", q_empty["id"], "Hello", "--chosen", "1", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_empty == 1
        empty_out = json.loads(capsys.readouterr().out)
        assert empty_out["error"] == "chosen_out_of_range"
    finally:
        hub.close()
        app.state.store.close()


def test_item3_hub_rejects_out_of_range_chosen(tmp_path: Path) -> None:
    """Hub POST /questions/{qid}/answer validates 0-based chosen indices against len(options)."""
    app = create_app(
        db_path=tmp_path / "hub_chosen_range.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        q_resp = client.post(
            "/questions",
            json={"bead_id": "bd-3", "question": "Pick one?", "options": ["A", "B", "C"]},
            headers=_auth_headers(),
        )
        assert q_resp.status_code == 201
        qid = q_resp.json()["id"]

        # Index 3 on a 3-option question (0..2) must be rejected with 400
        bad = client.post(
            f"/questions/{qid}/answer",
            json={"answer": "C", "chosen": [3]},
            headers=_auth_headers(),
        )
        assert bad.status_code == 400
        assert "chosen_out_of_range" in bad.json()["detail"]
        assert "1: A, 2: B, 3: C" in bad.json()["detail"]
        assert client.get(f"/questions/{qid}", headers=_auth_headers()).json()["status"] == "pending"

        # Index 2 is valid (0-based 3rd option)
        good = client.post(
            f"/questions/{qid}/answer",
            json={"answer": "C", "chosen": [2]},
            headers=_auth_headers(),
        )
        assert good.status_code == 200
        assert good.json()["chosen"] == [2]

        # Question with no options rejects chosen=[0]
        q_no_opts = client.post(
            "/questions",
            json={"bead_id": "bd-3b", "question": "Details?"},
            headers=_auth_headers(),
        ).json()["id"]
        bad_empty = client.post(
            f"/questions/{q_no_opts}/answer",
            json={"answer": "text", "chosen": [0]},
            headers=_auth_headers(),
        )
        assert bad_empty.status_code == 400
        assert "chosen_out_of_range" in bad_empty.json()["detail"]


def test_item4_terminal_reply_marks_question_answered_and_notifies_lead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reply typed into the agent's own terminal resolves the pending question and notifies lead_addr."""
    _cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    bd.issues["bd-4"] = {"title": "Terminal reply task", "labels": [], "comments": []}
    store = app.state.store
    id_ctx = discover_identity_context(hc_runner=hc)
    try:
        lead_run = hub.create_run_intent(
            "", "planner", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t0", is_temp=False
        )
        hub.update_run(lead_run["id"], status="running")
        worker_run = hub.create_run_intent(
            "bd-4",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
            max_hops=5,
        )
        hub.update_run(worker_run["id"], status="running", hops=3)

        monkeypatch.setenv("HC_TERMINAL_ID", "t1")
        monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
        monkeypatch.setenv("TEAM_RUN_ID", worker_run["id"])
        hc.ls_payload = {
            "machines": [],
            "terminals": [
                {"address": "t0", "name": "planner", "state": "live", "status": "idle", "turn": 1},
                {
                    "address": "t1",
                    "name": "coder",
                    "state": "live",
                    "status": "working",
                    "turn": 0,
                    "labels": {"team.run": worker_run["id"]},
                },
            ],
        }
        q = cli.ask_question(
            bead_id="bd-4",
            question="Use WAL mode?",
            options=["Yes", "No"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert q["asked_turn"] == 0
        assert "stage:needs-human" in bd.issues["bd-4"]["labels"]

        def make_snap(status: str, turn: int) -> dict[str, Any]:
            return id_ctx.enrich_snapshot(
                {
                    "machines": [],
                    "terminals": [
                        {"address": "t0", "name": "planner", "state": "live", "status": "idle", "turn": 1},
                        {
                            "address": "t1",
                            "name": "coder",
                            "state": "live",
                            "status": status,
                            "turn": turn,
                            "labels": {"team.run": worker_run["id"]},
                        },
                    ],
                }
            )

        # Tick 1: worker still finishing its `team ask` turn -> stays pending
        r1 = reconcile_once(
            store,
            make_snap("working", 0),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert r1["questions_answered_in_terminal"] == []
        assert hub.get_question(q["id"])["status"] == "pending"

        # Tick 2: worker finishes turn -> done at turn 1 -> records terminal_wait_turn=1, still pending
        r2 = reconcile_once(
            store,
            make_snap("done", 1),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert r2["questions_answered_in_terminal"] == []
        q_waiting = hub.get_question(q["id"])
        assert q_waiting["status"] == "pending"
        assert q_waiting["terminal_wait_turn"] == 1

        # Tick 3: operator replies directly in worker terminal -> worker becomes working (turn 1)
        r3 = reconcile_once(
            store,
            make_snap("working", 1),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [item["id"] for item in r3["questions_answered_in_terminal"]] == [q["id"]]
        q_done = hub.get_question(q["id"])
        assert q_done["status"] == "answered"
        assert q_done["answer_source"] == "terminal"
        assert q_done["answer"] == "(answered in terminal)"
        assert hub.get_run(worker_run["id"])["hops"] == 0
        assert "stage:needs-human" not in bd.issues["bd-4"]["labels"]
        assert any(q["id"] in c and "answered in terminal" in c for c in bd.issues["bd-4"]["comments"])

        # Lead is notified, and worker does NOT get a duplicate message echoed back to t1
        bd4_msgs = hub.list_messages(bead_id="bd-4")
        assert len(bd4_msgs) == 1
        assert bd4_msgs[0]["to_addr"] == "core:dev-box-core/t0"
        assert bd4_msgs[0]["status"] == "queued"
        assert q["id"] in bd4_msgs[0]["body"]

        # Terminal answer is provisional: explicit CLI/Inbox answer overwrites WITHOUT --force and notifies lead
        sends_after_term: list[tuple[str, str]] = []
        hc.send_handler = lambda argv: (
            sends_after_term.append((argv[-2], argv[-1]))
            or subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        )
        ans_explicit = cli.answer_question(
            question_id=q["id"],
            answer="Yes",
            chosen=[0],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert ans_explicit["question"]["answer"] == "Yes"
        assert ans_explicit["question"]["chosen"] == [0]
        assert ans_explicit["question"]["answer_source"] == "cli"
        assert ans_explicit["delivered_to"] == "core:dev-box-core/t1"
        assert ans_explicit["lead_notified"] is True
        assert [addr for addr, _ in sends_after_term] == ["t1", "t0"]

        # Once explicitly answered, a real second answer WITHOUT --force is rejected
        with pytest.raises(cli.CliError, match="already answered"):
            cli.answer_question(
                question_id=q["id"],
                answer="No",
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )

        # Fast-reply case: worker advances >= asked_turn + 2 before first idle observation
        q_fast = store.create_question(
            bead_id="bd-4",
            question="Fast terminal reply?",
            run_id=worker_run["id"],
            agent="coder",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
            asked_turn=1,
        )
        r_fast = reconcile_once(
            store,
            make_snap("done", 3),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [item["id"] for item in r_fast["questions_answered_in_terminal"]] == [q_fast["id"]]
        assert hub.get_question(q_fast["id"])["answer_source"] == "terminal"

        # Direct Hub API answer without force also overwrites provisional terminal answer
        hub_overwrite = hub.answer_question(q_fast["id"], "Hub final answer")
        assert hub_overwrite["answer"] == "Hub final answer"
        assert hub_overwrite["answer_source"] == "hub"
        assert hub_overwrite["lead_message"]["to_addr"] == "core:dev-box-core/t0"

        # Hub-delivered message (e.g. lead `team send` note) while waiting does NOT mark question answered in terminal
        q_lead_msg = store.create_question(
            bead_id="bd-4",
            question="Stay pending on lead note?",
            run_id=worker_run["id"],
            agent="coder",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
            asked_turn=3,
        )
        reconcile_once(
            store,
            make_snap("done", 4),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert hub.get_question(q_lead_msg["id"])["terminal_wait_turn"] == 4

        # Hub delivers a lead note to the worker terminal after the question was created
        hub.post_message(
            from_addr="core:dev-box-core/t0",
            to_addr="core:dev-box-core/t1",
            body="FYI check logs while waiting",
            bead_id="bd-4",
            run_id=worker_run["id"],
            kind="note",
            status="delivered",
        )
        r_after_note_work = reconcile_once(
            store,
            make_snap("working", 4),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert r_after_note_work["questions_answered_in_terminal"] == []
        assert hub.get_question(q_lead_msg["id"])["status"] == "pending"

        r_after_note_done = reconcile_once(
            store,
            make_snap("done", 5),
            bd_client=bd,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert r_after_note_done["questions_answered_in_terminal"] == []
        assert hub.get_question(q_lead_msg["id"])["status"] == "pending"
    finally:
        hub.close()
        store.close()


def test_answer_cli_batches_label_removal_and_hub_endpoint_async_followup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI batches both needs-human labels into one update_issue call; Hub sync_bd/deliver returns fast and syncs async."""
    _cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    id_ctx = discover_identity_context(hc_runner=hc)
    try:
        # 1. CLI answer batches stage:needs-human + needs-human into a single update_issue call
        bd.issues["bd-batch"] = {"title": "Batch task", "labels": ["stage:needs-human", "needs-human"], "comments": []}
        update_calls: list[dict[str, Any]] = []
        orig_update = bd.update_issue

        def tracking_update(bead_id: str, **kwargs: Any) -> dict[str, Any]:
            update_calls.append({"bead_id": bead_id, **kwargs})
            return orig_update(bead_id, **kwargs)

        bd.update_issue = tracking_update
        q_cli = cli.ask_question(
            bead_id="bd-batch",
            question="Ready?",
            options=["Yes", "No"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        update_calls.clear()
        cli.answer_question(
            question_id=q_cli["id"],
            answer="Yes",
            chosen=[0],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert len(update_calls) == 1
        assert update_calls[0]["bead_id"] == "bd-batch"
        assert set(update_calls[0]["remove_labels"]) == {"stage:needs-human", "needs-human"}
        assert bd.issues["bd-batch"]["labels"] == []
    finally:
        hub.close()
        app.state.store.close()

    # 2. Hub POST /questions/{qid}/answer with sync_bd=True, deliver=True returns fast and runs bd+delivery async
    bd_gate = threading.Event()
    bd_log: list[tuple[str, Any]] = []
    send_log: list[tuple[str, str]] = []

    class _SlowBd:
        def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
            bd_gate.wait(timeout=2.0)
            bd_log.append(("comment", bead_id, text))
            return {"bead_id": bead_id, "text": text}

        def update_issue(self, bead_id: str, *, remove_labels: list[str] | None = None, **_: Any) -> dict[str, Any]:
            bd_log.append(("remove_labels", bead_id, list(remove_labels or [])))
            return {"id": bead_id}

    def fake_hc(argv: list[str]) -> dict[str, Any]:
        if argv[:1] == ["ls"]:
            return {
                "machines": [],
                "terminals": [
                    {"address": "t1", "name": "coder", "state": "live", "status": "idle"},
                    {"address": "t0", "name": "planner", "state": "live", "status": "idle"},
                ],
            }
        return {"core": {"id": "dev-box-core", "name": "dev-box"}}

    async_app = create_app(
        db_path=tmp_path / "hub_fast_answer.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:dev-box-core",
        identity_context=id_ctx,
        start_scheduler=False,
        bd_client=_SlowBd(),
        hc_runner=fake_hc,
        hc_sender=lambda addr, body: send_log.append((addr, body)) or (True, {}),
    )
    sup = async_app.state.ctx.supervisor
    assert sup is not None

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=async_app)
        async with httpx.AsyncClient(base_url="http://testserver", transport=transport) as ac:
            q_resp = await ac.post(
                "/questions",
                json={
                    "bead_id": "bd-fast",
                    "question": "Pick DB?",
                    "options": ["SQLite", "Postgres"],
                    "terminal": "core:dev-box-core/t1",
                    "lead_addr": "core:dev-box-core/t0",
                },
                headers=_auth_headers(),
            )
            assert q_resp.status_code == 201
            qid = q_resp.json()["id"]

            # Answer endpoint returns immediately BEFORE bd_gate opens!
            ans_resp = await ac.post(
                f"/questions/{qid}/answer",
                json={
                    "answer": "SQLite",
                    "chosen": [0],
                    "answer_source": "hub",
                    "sync_bd": True,
                    "deliver": True,
                },
                headers=_auth_headers(),
            )
            assert ans_resp.status_code == 200
            body = ans_resp.json()
            assert body["status"] == "answered"
            assert body["bd_sync_scheduled"] is True
            assert body["reply_message"]["status"] == "queued"
            assert bd_log == []
            assert send_log == []
            assert len(sup.question_tasks) == 1

            # Release background bd sync and await completion
            bd_gate.set()
            await asyncio.gather(*list(sup.question_tasks))
            await asyncio.sleep(0)
            assert len(sup.question_tasks) == 0
            assert bd_log[0][0] == "comment"
            assert bd_log[0][1] == "bd-fast"
            assert qid in bd_log[0][2]
            assert bd_log[1] == ("remove_labels", "bd-fast", ["stage:needs-human", "needs-human"])
            assert len(send_log) == 2
            assert {addr for addr, _ in send_log} == {"t1", "t0"}

            # Messages are now delivered in store
            msgs_resp = await ac.get("/messages?bead_id=bd-fast", headers=_auth_headers())
            assert msgs_resp.status_code == 200
            assert all(m["status"] == "delivered" for m in msgs_resp.json()["items"])

        await sup.shutdown()

    asyncio.run(_exercise())


def test_ask_question_attributes_calling_lead_over_completed_or_other_worker_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a Lead terminal calls `team ask <bead>` without --run/--agent, attribute to the caller, not a dead/other worker."""
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    del cfg
    try:
        lead_run = hub.create_run_intent(
            "",
            "planner-neon",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t0",
            is_temp=False,
        )
        hub.update_run(lead_run["id"], status="running")

        worker_run = hub.create_run_intent(
            "bd-1",
            "devops",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t1",
            lead_addr="core:dev-box-core/t0",
        )
        hub.update_run(worker_run["id"], status="completed")

        # Lead terminal t0 calls `team ask bd-1` without TEAM_AGENT_NAME / TEAM_RUN_ID env vars
        monkeypatch.setenv("HC_TERMINAL_ID", "t0")
        monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
        monkeypatch.delenv("TEAM_RUN_ID", raising=False)
        monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

        q_after_complete = cli.ask_question(
            bead_id="bd-1",
            question="Who publishes protected PRs?",
            options=["Maintainer", "Service"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert q_after_complete["terminal"] == "core:dev-box-core/t0"
        assert q_after_complete["agent"] == "planner-neon"
        assert q_after_complete["run_id"] == lead_run["id"]

        # Even when worker_run is running on t1, Lead t0 asking without --run attributes to Lead t0
        hub.update_run(worker_run["id"], status="running")
        q_while_worker_live = cli.ask_question(
            bead_id="bd-1",
            question="Confirm release channel?",
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert q_while_worker_live["terminal"] == "core:dev-box-core/t0"
        assert q_while_worker_live["agent"] == "planner-neon"
        assert q_while_worker_live["run_id"] == lead_run["id"]

        # Passing explicit run_id still binds to the explicitly specified worker run
        q_explicit = cli.ask_question(
            bead_id="bd-1",
            question="Explicit worker question?",
            run_id=worker_run["id"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert q_explicit["terminal"] == "core:dev-box-core/t1"
        assert q_explicit["agent"] == "devops"
        assert q_explicit["run_id"] == worker_run["id"]
    finally:
        hub.close()
        app.state.store.close()
