"""Tests for `team inbox` operator inbox overview command."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.identity import discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import HUB_TOKEN, FlexibleHcRunner

OWN_CORE = "own-core-000000000000000000000001"
OTHER_CORE = "oth-core-000000000000000000000002"


def _make_inbox_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TeamConfig, Any, HubClient, FlexibleHcRunner]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    own_hc = FlexibleHcRunner(
        core_id=OWN_CORE,
        core_name="local-box",
        machines_ls=[
            {"id": OTHER_CORE, "name": "remote-box", "state": "connected"},
        ],
        ls_payload={
            "machines": [{"name": "remote-box", "state": "connected"}],
            "terminals": [
                {"address": "t1g", "name": "planner-neon", "state": "live", "status": "idle"},
            ],
        },
    )
    id_ctx = discover_identity_context(hc_runner=own_hc)
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=lambda argv: json.loads(own_hc(["hc", *argv]).stdout),
        hub_machine=f"core:{OWN_CORE}",
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    client = HubClient(
        "http://testserver",
        token=HUB_TOKEN,
        transport=SyncASGITransport(app),
    )
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local-box",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(tmp_path / "repo"),
    )
    return cfg, app, client, own_hc


def test_inbox_cli_help_and_dispatch_registration(capsys: pytest.CaptureFixture[str]) -> None:
    parser = cli.build_parser()
    subparsers_actions = [a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)]
    assert subparsers_actions
    assert "inbox" in subparsers_actions[0].choices

    with pytest.raises(SystemExit) as root_exit:
        parser.parse_args(["--help"])
    assert root_exit.value.code == 0
    root_help = capsys.readouterr().out
    assert "inbox" in root_help

    with pytest.raises(SystemExit) as inbox_exit:
        parser.parse_args(["inbox", "--help"])
    assert inbox_exit.value.code == 0
    inbox_help = capsys.readouterr().out
    assert "--json" in inbox_help
    assert "--limit" in inbox_help


def test_inbox_empty_state_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg, app, client, own_hc = _make_inbox_env(tmp_path, monkeypatch)
    try:
        rc = cli.main(["inbox"], cfg=cfg, hub_client=client, hc_runner=own_hc)
        assert rc == 0
        out = capsys.readouterr().out
        assert "0 items" in out

        rc_json = cli.main(["inbox", "--json"], cfg=cfg, hub_client=client, hc_runner=own_hc)
        assert rc_json == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["own_machine"] == f"core:{OWN_CORE}"
        assert payload["total"] == 0
        assert payload["buckets"] == []
    finally:
        client.close()
        app.state.store.close()


def test_inbox_buckets_classification_filtering_and_json_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg, app, client, own_hc = _make_inbox_env(tmp_path, monkeypatch)
    lead_addr = f"core:{OWN_CORE}/t1g"
    worker_addr = f"core:{OWN_CORE}/t7v"
    remote_addr = f"core:{OTHER_CORE}/t99"
    try:
        # 1. Queued action messages (request and note)
        m_req = client.post_message(
            from_addr=worker_addr,
            to_addr=lead_addr,
            body="herdr-t7i.40 ready for merge review",
            bead_id="herdr-t7i.40",
            kind="request",
            status="queued",
            from_agent="implementer",
            to_agent="planner-neon",
            project="herdr-app",
        )
        m_note = client.post_message(
            from_addr="human",
            to_addr=lead_addr,
            body="[kind=note: terminal, do not reply with ack] Pause after current batch",
            kind="note",
            status="queued",
            from_agent="human",
            to_agent="planner-neon",
            project="herdr-app",
        )

        # 2. Pending human question (+ an answered one that must be excluded)
        q_pending = client.create_question(
            bead_id="herdr-t7i.40",
            question="Which output format should inbox use?",
            agent="implementer",
            terminal=worker_addr,
            lead_addr=lead_addr,
            options=["Grouped table", "Flat list"],
            recommended=0,
        )
        q_answered = client.create_question(
            bead_id="herdr-t7i.39",
            question="Already answered?",
            agent="implementer",
            terminal=worker_addr,
            lead_addr=lead_addr,
            options=["Yes", "No"],
        )
        ans_res = client.answer_question(q_answered["id"], "Yes", chosen=[0])
        for key in ("reply_message", "lead_message"):
            out_msg = ans_res.get(key)
            if isinstance(out_msg, dict) and out_msg.get("id"):
                client.update_message(out_msg["id"], status="delivered")

        # 3. Shepherd retry / respawn family
        m_retry_dispatch = client.post_message(
            from_addr="automation",
            to_addr=worker_addr,
            body="Spawned implementer (herdr-app): Retry task after Shepherd triage",
            kind="dispatch",
            status="delivered",
            from_agent="shepherd",
            to_agent="implementer",
            project="herdr-app",
        )
        m_no_bead = client.post_message(
            from_addr=worker_addr,
            to_addr=lead_addr,
            body="No TEAM_BEAD_ID set after Shepherd retry; standing down.",
            kind="report",
            status="delivered",
            from_agent="implementer",
            to_agent="planner-neon",
            project="herdr-app",
        )

        # 4. Watchdog alerts (aggregated N alerts + single-agent)
        m_wd_multi = client.post_message(
            from_addr="watchdog",
            to_addr=lead_addr,
            body=(
                "[kind=report: terminal, do not reply with ack] Watchdog (2 alerts):\n"
                f"- implementer ({OWN_CORE}/t7a) reported error at turn 1 on bead herdr-1.\n"
                f"- reviewer ({OWN_CORE}/t7b) stopped at turn 3 on bead herdr-2."
            ),
            kind="report",
            status="delivered",
            from_agent="watchdog",
            to_agent="planner-neon",
            project="herdr-app",
        )
        m_wd_single = client.post_message(
            from_addr=worker_addr,
            to_addr=lead_addr,
            body=(
                "[kind=report: terminal, do not reply with ack] "
                f"Watchdog: coder ({worker_addr}) exited unexpectedly (code 1) on bead herdr-3."
            ),
            bead_id="herdr-3",
            kind="report",
            status="delivered",
            from_agent="coder",
            to_agent="planner-neon",
            project="herdr-app",
        )

        # 5. Held webhook event (+ an approved/rejected one that must be excluded)
        wh = client.create_webhook(
            "ci-alert",
            "CI Alert",
            target_mode="persistent",
            agent="planner-neon",
            project="herdr-app",
            machine=f"core:{OWN_CORE}",
            require_approval=True,
        )
        store = app.state.store
        _, ev_held, _ = store.admit_webhook_event(
            webhook_id=wh["webhook"]["id"],
            webhook_slug="ci-alert",
            webhook_name="CI Alert",
            replay_key="rk-inbox-held",
            status="held",
            event_type="check_run",
            rendered_prompt="CI failed on main for herdr-app",
        )
        assert ev_held is not None
        store.admit_webhook_event(
            webhook_id=wh["webhook"]["id"],
            webhook_slug="ci-alert",
            webhook_name="CI Alert",
            replay_key="rk-inbox-rejected",
            status="rejected",
            event_type="push",
            rendered_prompt="Old rejected event",
        )

        # Exclusions:
        # - Generic completion report (non-watchdog)
        m_comp = client.post_message(
            from_addr=worker_addr,
            to_addr=lead_addr,
            body="[kind=report: terminal, do not reply with ack] implementer completed bead herdr-t7i.38 (outcome: review).",
            bead_id="herdr-t7i.38",
            kind="report",
            status="delivered",
            from_agent="implementer",
            to_agent="planner-neon",
            project="herdr-app",
        )
        # - /exit notes (both delivered and queued)
        m_exit_deliv = client.post_message(
            from_addr="human",
            to_addr=worker_addr,
            body="/exit",
            kind="note",
            status="delivered",
            from_agent="human",
            to_agent="implementer",
        )
        m_exit_queued = client.post_message(
            from_addr="human",
            to_addr=worker_addr,
            body="[kind=note: terminal, do not reply with ack] /exit",
            kind="note",
            status="queued",
            from_agent="human",
            to_agent="implementer",
        )
        # - Normal non-retry dispatch whose title happens to say "Shepherd triage"
        m_normal_dispatch = client.post_message(
            from_addr=lead_addr,
            to_addr=worker_addr,
            body="Spawned implementer on herdr-t7i.41 (Shepherd triage: lead stops are not failures)",
            bead_id="herdr-t7i.41",
            kind="dispatch",
            status="delivered",
            from_agent="planner-neon",
            to_agent="implementer",
        )
        # - Delivered non-retry request
        m_deliv_req = client.post_message(
            from_addr=lead_addr,
            to_addr=worker_addr,
            body="Normal delivered instruction",
            kind="request",
            status="delivered",
        )
        # - Message addressed to another machine
        m_remote = client.post_message(
            from_addr=lead_addr,
            to_addr=remote_addr,
            body="Queued request for remote box",
            kind="request",
            status="queued",
        )
        # - Unresolved identity row inserted directly into DB
        with sqlite3.connect(str(tmp_path / "hub.db")) as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    id, from_addr, to_addr, bead_id, run_id, kind, mode, body,
                    created_at, status, from_agent, to_agent, project, identity_state
                ) VALUES (?, ?, ?, ?, '', 'request', 'send', ?, '2026-12-04T23:59:59+00:00', 'queued', '', '', '', 'unresolved')
                """,
                ("msg-unresolved-1", "legacy-sender", lead_addr, "herdr-99", "Unresolved queued request"),
            )
            conn.commit()

        # Run --json
        rc_json = cli.main(["inbox", "--json"], cfg=cfg, hub_client=client, hc_runner=own_hc)
        assert rc_json == 1
        data = json.loads(capsys.readouterr().out)
        assert data["own_machine"] == f"core:{OWN_CORE}"
        assert data["total"] == 8

        bucket_names = [b["name"] for b in data["buckets"]]
        assert bucket_names == [
            "queued_action_messages",
            "pending_questions",
            "shepherd_retry",
            "watchdog_alerts",
            "held_webhooks",
        ]
        by_name = {b["name"]: b for b in data["buckets"]}

        # Check bucket 1: queued_action_messages
        b1 = by_name["queued_action_messages"]
        assert b1["count"] == 2
        assert {it["id"] for it in b1["items"]} == {m_req["id"], m_note["id"]}
        for it in b1["items"]:
            assert {"id", "kind", "from", "to", "bead_id", "project", "created_at", "body"} <= set(it.keys())

        # Check bucket 2: pending_questions
        b2 = by_name["pending_questions"]
        assert b2["count"] == 1
        q_item = b2["items"][0]
        assert q_item["id"] == q_pending["id"]
        assert q_item["bead_id"] == "herdr-t7i.40"
        assert q_item["agent"] == "implementer"
        assert q_item["question"] == "Which output format should inbox use?"
        assert q_item["options"] == ["Grouped table", "Flat list"]

        # Check bucket 3: shepherd_retry
        b3 = by_name["shepherd_retry"]
        assert b3["count"] == 2
        assert {it["id"] for it in b3["items"]} == {m_retry_dispatch["id"], m_no_bead["id"]}

        # Check bucket 4: watchdog_alerts
        b4 = by_name["watchdog_alerts"]
        assert b4["count"] == 2
        wd_by_id = {it["id"]: it for it in b4["items"]}
        assert wd_by_id[m_wd_multi["id"]]["alerts"] == [
            f"implementer ({OWN_CORE}/t7a) reported error at turn 1 on bead herdr-1.",
            f"reviewer ({OWN_CORE}/t7b) stopped at turn 3 on bead herdr-2.",
        ]
        assert wd_by_id[m_wd_single["id"]]["alerts"] == [
            f"coder ({worker_addr}) exited unexpectedly (code 1) on bead herdr-3.",
        ]

        # Check bucket 5: held_webhooks
        b5 = by_name["held_webhooks"]
        assert b5["count"] == 1
        assert b5["items"][0]["id"] == ev_held["id"]

        # Verify excluded IDs never appear anywhere
        all_ids = {it["id"] for b in data["buckets"] for it in b["items"]}
        for excluded_id in (
            q_answered["id"],
            m_comp["id"],
            m_exit_deliv["id"],
            m_exit_queued["id"],
            m_normal_dispatch["id"],
            m_deliv_req["id"],
            m_remote["id"],
            "msg-unresolved-1",
        ):
            assert excluded_id not in all_ids

        # Run human-readable table
        rc_txt = cli.main(["inbox"], cfg=cfg, hub_client=client, hc_runner=own_hc)
        assert rc_txt == 1
        text_out = capsys.readouterr().out
        assert "Queued action messages (2):" in text_out
        assert "Pending human questions (1):" in text_out
        assert "Shepherd retry / respawn (2):" in text_out
        assert "Watchdog alerts (2):" in text_out
        assert "Held webhook events (1):" in text_out
        assert "Summary: 8 item(s) across 5 bucket(s)" in text_out
        # Watchdog renders per-bullet alert lines rather than raw Watchdog (2 alerts): header
        assert f"implementer ({OWN_CORE}/t7a) reported error at turn 1 on bead herdr-1." in text_out
        assert f"reviewer ({OWN_CORE}/t7b) stopped at turn 3 on bead herdr-2." in text_out
        assert "Watchdog (2 alerts):" not in text_out
        assert "[kind=report:" not in text_out
        # Question options rendered
        assert "Grouped table, Flat list" in text_out
    finally:
        client.close()
        app.state.store.close()


def test_inbox_omits_empty_buckets_and_sorts_newest_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg, app, client, own_hc = _make_inbox_env(tmp_path, monkeypatch)
    lead_addr = f"core:{OWN_CORE}/t1g"
    worker_addr = f"core:{OWN_CORE}/t7v"
    try:
        with sqlite3.connect(str(tmp_path / "hub.db")) as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    id, from_addr, to_addr, bead_id, run_id, kind, mode, body,
                    created_at, status, from_agent, to_agent, project, identity_state
                ) VALUES
                ('m-older', ?, ?, 'b-1', '', 'request', 'send', 'Older request', '2026-12-04T10:00:00+00:00', 'queued', 'coder', 'lead', 'proj', 'canonical'),
                ('m-newer', ?, ?, 'b-2', '', 'request', 'send', 'Newer request', '2026-12-04T12:00:00+00:00', 'queued', 'coder', 'lead', 'proj', 'canonical')
                """,
                (worker_addr, lead_addr, worker_addr, lead_addr),
            )
            conn.commit()

        rc = cli.main(["inbox", "--json"], cfg=cfg, hub_client=client, hc_runner=own_hc)
        assert rc == 1
        data = json.loads(capsys.readouterr().out)
        assert [b["name"] for b in data["buckets"]] == ["queued_action_messages"]
        assert [it["id"] for it in data["buckets"][0]["items"]] == ["m-newer", "m-older"]
    finally:
        client.close()
        app.state.store.close()
