"""Integration tests for `team send`, `ask`/`answer`, `complete`, and `clean` flows."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.hub_client import HubClient
from herdr_team.identity import TargetAmbiguousError, discover_identity_context
from herdr_team.terminals import TerminalIndex
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import (
    HUB_TOKEN,
)


def test_send_modes_report_marker_and_hop_limits(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1", lead_addr="local/t0", max_hops=2)
    hub.update_run(run["id"], status="running")
    hc.ls_terminals = [
        {"address": "t1", "state": "live", "status": "working"},
        {"address": "t0", "state": "live", "status": "idle"},
        {"address": "t2", "state": "live", "status": "idle"},
    ]

    # 1. --mode send --no-queue returns busy error on status_mismatch
    def busy_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--if" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is working"}}),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.send_handler = busy_send
    rc_busy = cli.main(
        ["send", "local/t1", "Ping", "--mode", "send", "--no-queue", "--bead", "bd-1", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_busy == 1
    busy_out = json.loads(capsys.readouterr().out)
    assert busy_out["error"] == "busy"

    # 2. --mode steer succeeds even when terminal is working
    rc_steer = cli.main(
        ["send", "local/t1", "Steer msg", "--mode", "steer", "--bead", "bd-1", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_steer == 0
    capsys.readouterr()

    # 3. --kind report prefixes terminal non-ack marker and does not increment hops
    hc.send_handler = None
    rc_report = cli.main(
        [
            "send",
            "local/t0",
            "All tests pass",
            "--mode",
            "steer",
            "--kind",
            "report",
            "--from",
            "local/t1",
            "--run",
            run["id"],
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_report == 0
    rep_out = json.loads(capsys.readouterr().out)
    assert rep_out["message"]["body"].startswith("[kind=report: terminal, do not reply with ack]")
    assert hub.get_run(run["id"])["hops"] == 0

    # 4. Peer requests increment hops and refuse over max_hops=2
    for expected_hop in (1, 2):
        rc_peer = cli.main(
            [
                "send",
                "local/t2",
                f"Peer request {expected_hop}",
                "--mode",
                "steer",
                "--kind",
                "request",
                "--from",
                "local/t1",
                "--run",
                run["id"],
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_peer == 0
        capsys.readouterr()
        assert hub.get_run(run["id"])["hops"] == expected_hop

    rc_over = cli.main(
        [
            "send",
            "local/t2",
            "Peer request 3",
            "--mode",
            "steer",
            "--kind",
            "request",
            "--from",
            "local/t1",
            "--run",
            run["id"],
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_over == 1
    over_out = json.loads(capsys.readouterr().out)
    assert over_out["error"] == "max_hops_exceeded"
    assert "stage:needs-human" in bd.issues["bd-1"]["labels"]


def test_send_busy_retries_do_not_increment_hops(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1", lead_addr="local/t0", max_hops=2)
    hub.update_run(run["id"], status="running", hops=1)

    def always_busy(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is working"}}),
            stderr="",
        )

    hc.send_handler = always_busy
    hc.ls_terminals = [{"address": "t2", "state": "live", "status": "working"}]
    for _ in range(3):
        rc = cli.main(
            [
                "send",
                "local/t2",
                "Peer retry",
                "--mode",
                "send",
                "--no-queue",
                "--kind",
                "request",
                "--from",
                "local/t1",
                "--run",
                run["id"],
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc == 1
        err_out = json.loads(capsys.readouterr().out)
        assert err_out["error"] == "busy"
        assert hub.get_run(run["id"])["hops"] == 1

    # Once terminal becomes idle, the 2nd hop succeeds and reaches max_hops=2
    hc.send_handler = None
    rc_ok = cli.main(
        [
            "send",
            "local/t2",
            "Peer succeeded",
            "--mode",
            "send",
            "--kind",
            "request",
            "--from",
            "local/t1",
            "--run",
            run["id"],
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ok == 0
    capsys.readouterr()
    assert hub.get_run(run["id"])["hops"] == 2

    # Next peer request refuses before calling hc send
    send_calls_before = len([c for c in hc.calls if len(c) > 1 and c[1] == "send"])
    rc_over = cli.main(
        [
            "send",
            "local/t2",
            "Peer over",
            "--mode",
            "send",
            "--kind",
            "request",
            "--from",
            "local/t1",
            "--run",
            run["id"],
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_over == 1
    assert json.loads(capsys.readouterr().out)["error"] == "max_hops_exceeded"
    send_calls_after = len([c for c in hc.calls if len(c) > 1 and c[1] == "send"])
    assert send_calls_after == send_calls_before


def test_send_queues_when_busy_delivers_on_done_and_resolves_metadata(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]

    # Active runs on dev-host-1
    lead_run = hub.create_run_intent(
        "",
        "michael",
        "core:dev-host-1-core",
        project="cloaks-in-the-dark",
        terminal="core:dev-host-1-core/t188",
        is_temp=False,
    )
    hub.update_run(lead_run["id"], status="running")

    worker_run = hub.create_run_intent(
        "bd-1",
        "coder",
        "core:dev-host-1-core",
        project="cloaks-in-the-dark",
        terminal="core:dev-host-1-core/t190",
        lead_addr="core:dev-host-1-core/t188",
    )
    hub.update_run(worker_run["id"], status="running")

    monkeypatch.setenv("HC_TERMINAL_ID", "dev-host-1/t190")
    monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
    monkeypatch.setenv("TEAM_RUN_ID", worker_run["id"])
    monkeypatch.setenv("TEAM_PROJECT", "cloaks-in-the-dark")

    # 1. When target is working (status_mismatch), send_message(queue_on_busy=True) queues cleanly
    def working_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--if" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is working"}}),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.send_handler = working_send
    hc.ls_terminals = [{"address": "dev-host-1/t188", "state": "live", "status": "working"}]

    rc_q = cli.main(
        ["send", "dev-host-1/t188", "Status report", "--kind", "report", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_q == 0
    q_out = json.loads(capsys.readouterr().out)
    assert q_out["sent"] is False
    assert q_out["queued"] is True
    assert q_out["target"] == "dev-host-1/t188"
    msg = q_out["message"]
    assert msg["status"] == "queued"
    assert msg["to_addr"] == "core:dev-host-1-core/t188"
    assert msg["from_addr"] == "core:dev-host-1-core/t190"
    assert msg["from_agent"] == "coder"
    assert msg["to_agent"] == "michael"
    assert msg["project"] == "cloaks-in-the-dark"
    assert msg["body"].startswith("[kind=report: terminal, do not reply with ack]")

    # 2. Once older queued work has drained and target is "done" (unread, NOT working),
    # --if idle rejects, then send delivers immediately without --if
    hub.update_message(msg["id"], status="delivered")
    hc.ls_terminals = [{"address": "dev-host-1/t188", "state": "live", "status": "done"}]
    res_done = cli.send_message(
        target="dev-host-1/t188",
        message="Follow-up note",
        hub_client=hub,
        bd_client=bd,
        mode="send",
        kind="note",
        queue_on_busy=True,
        hc_runner=hc,
    )
    assert res_done["sent"] is True
    assert res_done["queued"] is False
    assert res_done["message"]["status"] == "delivered"
    assert res_done["message"]["to_addr"] == "core:dev-host-1-core/t188"
    assert res_done["message"]["to_agent"] == "michael"
    assert res_done["message"]["from_agent"] == "coder"


def test_ask_and_answer_resets_hops_clears_needs_human_and_delivers(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Simulate an operator running `team ask` from their own terminal (HC_TERMINAL_ID set)
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")

    run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1", lead_addr="local/t0", max_hops=5)
    hub.update_run(run["id"], status="running", hops=4)

    rc_ask = cli.main(
        [
            "ask",
            "bd-1",
            "Should we support YAML and JSON?",
            "--option",
            "Both",
            "--option",
            "YAML only",
            "--recommended",
            "0",
            "--run",
            run["id"],
            "--agent",
            "coder",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ask == 0
    q = json.loads(capsys.readouterr().out)
    assert q["terminal"] == "core:local-core-1/t1"
    assert q["lead_addr"] == "core:local-core-1/t0"
    assert "stage:needs-human" in bd.issues["bd-1"]["labels"]
    assert any(q["id"] in c for c in bd.issues["bd-1"]["comments"])

    rc_ans = cli.main(
        ["answer", q["id"], "Both", "--chosen", "1", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ans == 0
    ans_out = json.loads(capsys.readouterr().out)
    assert ans_out["question"]["status"] == "answered"
    assert ans_out["question"]["chosen"] == [0]
    assert ans_out["delivered_to"] == "core:local-core-1/t1"
    assert "stage:needs-human" not in bd.issues["bd-1"]["labels"]
    assert "needs-human" not in bd.issues["bd-1"]["labels"]
    assert hub.get_run(run["id"])["hops"] == 0
    assert any(c[:3] == ["hc", "send", "--json"] and "t1" in c for c in hc.calls)


def test_ask_prefers_env_terminal_over_completed_run_when_run_id_omitted(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")
    old_run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1", lead_addr="local/t0")
    hub.update_run(old_run["id"], status="completed", outcome="done")

    rc = cli.main(
        ["ask", "bd-1", "Follow-up question?", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc == 0
    q = json.loads(capsys.readouterr().out)
    assert q["terminal"] == "core:local-core-1/t99"


def test_ask_rejects_over_700_chars_and_answer_falls_back_to_lead_addr(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1", lead_addr="local/t0", max_hops=5)
    hub.update_run(run["id"], status="running")

    # 1. ask > 700 chars rejected locally before calling hub/bd
    rc_long = cli.main(
        ["ask", "bd-1", "q" * 701, "--run", run["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_long == 1
    long_out = json.loads(capsys.readouterr().out)
    assert long_out["error"] == "question_too_long"
    assert hub.list_questions() == []
    assert "stage:needs-human" not in bd.issues["bd-1"]["labels"]
    assert "needs-human" not in bd.issues["bd-1"]["labels"]

    # 2. Valid ask + answer falls back to lead_addr when asking terminal is exited/missing
    rc_ask = cli.main(
        ["ask", "bd-1", "Deploy to staging?", "--run", run["id"], "--agent", "coder", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ask == 0
    q = json.loads(capsys.readouterr().out)

    def fail_worker_succeed_lead(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "t1" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "not_found", "message": "terminal t1 not found"}}),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.send_handler = fail_worker_succeed_lead
    rc_ans = cli.main(
        ["answer", q["id"], "Yes, deploy", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ans == 0
    ans_out = json.loads(capsys.readouterr().out)
    assert ans_out["delivered_to"] == "core:local-core-1/t0"
    msgs = hub.list_messages(bead_id="bd-1")
    assert len(msgs) == 1
    assert msgs[0]["to_addr"] == "core:local-core-1/t0"


def test_beads_cli_notifies_lead_with_only_hc_terminal_id_and_target_status_precedence(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    app = env_setup["app"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    tmp_path: Path = env_setup["tmp_path"]

    hub_tok_file = tmp_path / "hub-token"
    hub_tok_file.write_text(HUB_TOKEN, encoding="utf-8")
    cfg.hub_token_file = str(hub_tok_file)

    created_timeouts: list[float] = []
    real_transport = SyncASGITransport(app)
    orig_hub_client_cls = cli.HubClient

    def _mock_hub_client(base_url: str, token: str, timeout: float = 15.0) -> HubClient:
        created_timeouts.append(timeout)
        return orig_hub_client_cls(base_url, token, timeout=timeout, transport=real_transport)

    monkeypatch.setattr("herdr_team.commands._common.HubClient", _mock_hub_client)

    with orig_hub_client_cls("http://testserver", HUB_TOKEN, transport=real_transport) as hub:
        lead_run = hub.create_run_intent(
            "",
            "michael",
            "local",
            project="cloaks-in-the-dark",
            terminal="local/t0",
            is_temp=False,
        )
        hub.update_run(lead_run["id"], status="running")

        # Bead-bound worker run
        w_bead = hub.create_run_intent(
            "bd-1",
            "greta",
            "local",
            project="cloaks-in-the-dark",
            terminal="local/t14",
            lead_addr="local/t0",
        )
        hub.update_run(w_bead["id"], status="running")

        # Persistent worker run (no bead_id on run) matched by HC_TERMINAL_ID
        w_term = hub.create_run_intent(
            "",
            "ilsa",
            "local",
            project="cloaks-in-the-dark",
            terminal="local/t15",
            lead_addr="local/t0",
            is_temp=False,
        )
        hub.update_run(w_term["id"], status="running")

    # TEAM_LEAD_ADDR and TEAM_RUN_ID are UNSET; only HC_TERMINAL_ID is set!
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)

    # 1. `team beads update` with hub_client=None resolves active run by bead_id using HubClient(timeout=2.0)
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t14")
    rc_upd = cli.main(
        ["beads", "update", "bd-1", "--status", "blocked", "--add-label", "urgent", "--json"],
        cfg=cfg,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_upd == 0
    capsys.readouterr()

    # 2. `team beads close` on bd-2 (no bead_id run) resolves active run by HC_TERMINAL_ID!
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t15")
    rc_close = cli.main(
        ["beads", "close", "bd-2", "--reason", "Done via terminal match", "--json"],
        cfg=cfg,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_close == 0
    capsys.readouterr()

    assert created_timeouts == [2.0, 2.0]

    with orig_hub_client_cls("http://testserver", HUB_TOKEN, transport=real_transport) as hub:
        m1 = hub.list_messages(bead_id="bd-1")
        assert len(m1) == 1
        assert m1[0]["to_addr"] == "core:local-core-1/t0"
        assert "greta updated bead bd-1 (status=blocked, labels=+urgent)." in m1[0]["body"]

        m2 = hub.list_messages(bead_id="bd-2")
        assert len(m2) == 1
        assert m2[0]["to_addr"] == "core:local-core-1/t0"
        assert "ilsa closed bead bd-2. Done via terminal match" in m2[0]["body"]

    # 3. _target_terminal_status checks exact / local match WITHOUT matching bare id to remote machine
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]
    hc.ls_terminals = [
        {"address": "dev-host-1/t1", "state": "live", "status": "done"},
        {"address": "t1", "state": "live", "status": "working"},
    ]
    assert cli._target_terminal_status("t1", hc_runner=hc) == "working"
    assert cli._target_terminal_status("dev-host-1/t1", hc_runner=hc) == "done"


def test_beads_cli_skips_lead_notify_for_lead_and_blocks_cross_project_lead(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands._complete_notify import (
        _notify_bead_cli_best_effort,
        _notify_lead_of_bead_event,
    )

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Seed herdr-app Lead at local/t0 and an eastofwest run at local/t10
    herdr_lead = hub.create_run_intent(
        "",
        "planner-herdr",
        "local",
        project="herdr-app",
        terminal="local/t0",
        is_temp=False,
    )
    hub.update_run(herdr_lead["id"], status="running")

    east_lead = hub.create_run_intent(
        "",
        "planner-neon",
        "local",
        project="eastofwest",
        terminal="local/t10",
        lead_addr="local/t0",
        is_temp=False,
    )
    hub.update_run(east_lead["id"], status="running")

    east_worker = hub.create_run_intent(
        "bd-1",
        "coder",
        "local",
        project="eastofwest",
        terminal="local/t11",
        lead_addr="local/t0",
    )
    hub.update_run(east_worker["id"], status="running")

    bd.issues["bd-1"] = {
        "id": "bd-1",
        "title": "East bead",
        "status": "in_progress",
        "labels": ["project:eastofwest", "stage:review"],
        "comments": [],
    }
    bd.issues["bd-2"] = {
        "id": "bd-2",
        "title": "Herdr bead",
        "status": "open",
        "labels": ["project:herdr-app"],
        "comments": [],
    }

    # 1. TEAM_IS_LEAD=1 skips _notify_bead_cli_best_effort across close/update/move
    monkeypatch.setenv("TEAM_IS_LEAD", "1")
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t10")
    monkeypatch.setenv("TEAM_LEAD_ADDR", "local/t0")
    monkeypatch.setenv("TEAM_AGENT_NAME", "planner-neon")
    monkeypatch.setenv("TEAM_PROJECT", "eastofwest")

    assert (
        cli.main(
            ["beads", "update", "bd-1", "--status", "blocked", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            ["beads", "move", "bd-1", "review", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            ["beads", "close", "bd-1", "--reason", "Merged", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        == 0
    )
    capsys.readouterr()
    assert hub.list_messages(bead_id="bd-1") == []

    # 2. Without TEAM_IS_LEAD=1, bead_project != active_run['project'] skips notifying
    monkeypatch.delenv("TEAM_IS_LEAD", raising=False)
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t11")
    monkeypatch.setenv("TEAM_RUN_ID", east_worker["id"])
    monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
    monkeypatch.setenv("TEAM_PROJECT", "eastofwest")

    _notify_bead_cli_best_effort(
        cfg,
        hub_client=hub,
        bead_id="bd-2",
        bead_project="herdr-app",
        build_text=lambda agent_name: f"{agent_name} closed bead bd-2.",
        hc_runner=hc,
    )
    err = capsys.readouterr().err
    assert "skipping cross-project lead notification" in err
    assert hub.list_messages(bead_id="bd-2") == []

    # 3. _notify_lead_of_bead_event blocks delivery when lead_addr's active run belongs to another project
    blocked = _notify_lead_of_bead_event(
        hub,
        bead_id="bd-1",
        event_text="coder completed bead bd-1.",
        run=east_worker,
        project="eastofwest",
        hc_runner=hc,
    )
    assert blocked is None
    err2 = capsys.readouterr().err
    assert "team warning:" in err2
    assert "cross-project" in err2
    assert hub.list_messages(bead_id="bd-1") == []

    # 4. Same-project _notify_lead_of_bead_event still delivers normally
    hc.ls_terminals = [{"address": "t0", "state": "live", "status": "idle"}]
    same_proj_worker = hub.create_run_intent(
        "bd-2",
        "coder",
        "local",
        project="herdr-app",
        terminal="local/t12",
        lead_addr="local/t0",
    )
    hub.update_run(same_proj_worker["id"], status="running")
    delivered = _notify_lead_of_bead_event(
        hub,
        bead_id="bd-2",
        event_text="coder completed bead bd-2.",
        run=same_proj_worker,
        project="herdr-app",
        hc_runner=hc,
    )
    assert delivered is not None
    assert delivered["sent"] is True
    assert len(hub.list_messages(bead_id="bd-2")) == 1


def test_send_lead_without_team_run_id_resolves_via_active_run_and_parent_label(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-box-core", "name": "dev-box", "state": "connected"}]

    # Seed two live Leads in different projects/repos; the unrelated remote Lead is newer
    lead_herdr = hub.create_run_intent(
        "",
        "planner-herdr",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t1g",
        is_temp=False,
    )
    hub.update_run(lead_herdr["id"], status="running")

    ux_run = hub.create_run_intent(
        "",
        "ux-reviewer",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t2g",
        lead_addr="local/t1g",
        is_temp=False,
    )
    hub.update_run(ux_run["id"], status="running")

    lead_other = hub.create_run_intent(
        "",
        "planner-other",
        "core:dev-box-core",
        project="other-proj",
        repo="/srv/other-proj",
        terminal="core:dev-box-core/t1ns",
        is_temp=False,
    )
    hub.update_run(lead_other["id"], status="running")

    hc.ls_terminals = [
        {"address": "t1g", "name": "planner-herdr", "state": "live", "status": "idle", "cwd": "/srv/herdr-app"},
        {
            "address": "t2g",
            "name": "ux-reviewer",
            "state": "live",
            "status": "working",
            "cwd": "/srv/herdr-app",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g", "team.project": "herdr-app"},
        },
        {
            "address": "t3g",
            "name": "ux-label-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/unrelated",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g"},
        },
        {
            "address": "t4g",
            "name": "cwd-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/herdr-app/src",
            "labels": {},
        },
        {
            "address": "dev-box/t1ns",
            "name": "planner-other",
            "state": "live",
            "status": "idle",
            "cwd": "/srv/other-proj",
        },
    ]

    for var in ("TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_AGENT_NAME"):
        monkeypatch.delenv(var, raising=False)

    # 1. Persistent teammate with active hub run but unset TEAM_RUN_ID -> resolves to t1g (never t1ns)
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t2g")
    rc_run = cli.main(
        ["send", "lead", "UX review complete", "--kind", "report", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_run == 0
    out_run = json.loads(capsys.readouterr().out)
    assert out_run["sent"] is True
    assert out_run["resolved_target"] == "t1g"
    assert out_run["message"]["to_addr"] == "core:local-core-1/t1g"
    assert out_run["message"]["run_id"] == ux_run["id"]
    assert out_run["message"]["project"] == "herdr-app"
    assert out_run["message"]["from_agent"] == "ux-reviewer"

    # 2. Teammate with NO hub run, only team.parent label (read via hc get) -> resolves to t1g
    monkeypatch.setenv("HC_TERMINAL_ID", "t3g")
    rc_lbl = cli.main(
        ["send", "lead", "Parent label review", "--kind", "report", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_lbl == 0
    out_lbl = json.loads(capsys.readouterr().out)
    assert out_lbl["sent"] is True
    assert out_lbl["resolved_target"] == "t1g"
    assert out_lbl["message"]["to_addr"] == "core:local-core-1/t1g"
    assert out_lbl["message"]["from_agent"] == "ux-reviewer"

    # 3. `team ask` without TEAM_RUN_ID resolves active run / team.parent for lead_addr
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t2g")
    rc_ask1 = cli.main(
        ["ask", "bd-1", "Approve layout?", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ask1 == 0
    q1 = json.loads(capsys.readouterr().out)
    assert q1["lead_addr"] == "core:local-core-1/t1g"
    assert q1["run_id"] == ux_run["id"]
    assert q1["agent"] == "ux-reviewer"

    monkeypatch.setenv("HC_TERMINAL_ID", "t3g")
    rc_ask2 = cli.main(
        ["ask", "bd-2", "Approve via parent label?", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_ask2 == 0
    q2 = json.loads(capsys.readouterr().out)
    assert q2["lead_addr"] == "core:local-core-1/t1g"
    assert q2["agent"] == "ux-reviewer"

    # 4. Terminal with no hub run and no team.parent narrows multiple Leads via caller_cwd
    monkeypatch.setenv("HC_TERMINAL_ID", "t4g")
    rc_cwd = cli.main(
        ["send", "lead", "Repo cwd match", "--kind", "report", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_cwd == 0
    out_cwd = json.loads(capsys.readouterr().out)
    assert out_cwd["resolved_target"] == "t1g"
    assert out_cwd["message"]["to_addr"] == "core:local-core-1/t1g"


def test_send_lead_unscoped_multiple_live_leads_raises_target_ambiguous(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-box-core", "name": "dev-box", "state": "connected"}]

    lead_a = hub.create_run_intent(
        "",
        "planner-a",
        "local",
        project="proj-a",
        repo="/srv/repo-a",
        terminal="local/t1a",
        is_temp=False,
    )
    hub.update_run(lead_a["id"], status="running")

    lead_b = hub.create_run_intent(
        "",
        "planner-b",
        "core:dev-box-core",
        project="proj-b",
        repo="/srv/repo-b",
        terminal="core:dev-box-core/t1b",
        is_temp=False,
    )
    hub.update_run(lead_b["id"], status="running")

    hc.ls_terminals = [
        {"address": "t1a", "name": "planner-a", "state": "live", "status": "idle", "cwd": "/srv/repo-a"},
        {"address": "dev-box/t1b", "name": "planner-b", "state": "live", "status": "idle", "cwd": "/srv/repo-b"},
        {"address": "t9x", "name": "stray", "state": "live", "status": "idle", "cwd": "/srv/repo-c", "labels": {}},
    ]

    for var in ("TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_AGENT_NAME"):
        monkeypatch.delenv(var, raising=False)

    # 1. Unscoped terminal in unrelated repo with no lead_addr/team.parent fails closed
    monkeypatch.setenv("HC_TERMINAL_ID", "t9x")
    rc_term = cli.main(
        ["send", "lead", "Should not misroute", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_term == 1
    err_term = json.loads(capsys.readouterr().out)
    assert err_term["error"] == "ambiguous_target"
    assert not any(len(c) > 1 and c[1] == "send" for c in hc.calls)
    assert hub.list_messages() == []

    # 2. Human/unscoped sender (no HC_TERMINAL_ID) also raises TargetAmbiguousError
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    rc_human = cli.main(
        ["send", "lead", "Also ambiguous", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_human == 1
    err_human = json.loads(capsys.readouterr().out)
    assert err_human["error"] == "ambiguous_target"
    assert not any(len(c) > 1 and c[1] == "send" for c in hc.calls)
    assert hub.list_messages() == []

    # 3. Direct TerminalIndex.resolve_target raises TargetAmbiguousError
    idx = TerminalIndex.from_snapshot(
        {"machines": [{"name": "dev-box", "state": "connected"}], "terminals": hc.ls_terminals},
        local_machine_hint="local",
        active_runs=[lead_a, lead_b],
        identity_ctx=discover_identity_context(hc_runner=hc),
    )
    with pytest.raises(TargetAmbiguousError):
        idx.resolve_target("lead", caller_cwd="/srv/repo-c")


def test_beads_cli_notify_without_team_run_id_resolves_parent_project_cwd(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-box-core", "name": "dev-box", "state": "connected"}]

    lead_herdr = hub.create_run_intent(
        "",
        "planner-herdr",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t1g",
        is_temp=False,
    )
    hub.update_run(lead_herdr["id"], status="running")

    lead_other = hub.create_run_intent(
        "",
        "planner-other",
        "core:dev-box-core",
        project="other-proj",
        repo="/srv/other-proj",
        terminal="core:dev-box-core/t1ns",
        is_temp=False,
    )
    hub.update_run(lead_other["id"], status="running")

    hc.ls_terminals = [
        {"address": "t1g", "name": "planner-herdr", "state": "live", "status": "idle", "cwd": "/srv/herdr-app"},
        {
            "address": "t3g",
            "name": "ux-label-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/unrelated",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g", "team.project": "herdr-app"},
        },
        {
            "address": "t4g",
            "name": "cwd-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/herdr-app/src",
            "labels": {},
        },
        {
            "address": "t9x",
            "name": "stray",
            "state": "live",
            "status": "idle",
            "cwd": "/srv/repo-c",
            "labels": {},
        },
        {
            "address": "dev-box/t1ns",
            "name": "planner-other",
            "state": "live",
            "status": "idle",
            "cwd": "/srv/other-proj",
        },
    ]

    bd.issues["bd-herdr"] = {
        "id": "bd-herdr",
        "title": "Herdr bead",
        "status": "open",
        "labels": ["project:herdr-app"],
        "comments": [],
    }
    bd.issues["bd-cwd"] = {
        "id": "bd-cwd",
        "title": "Cwd bead",
        "status": "open",
        "labels": ["project:herdr-app"],
        "comments": [],
    }
    bd.issues["bd-other"] = {
        "id": "bd-other",
        "title": "Other bead",
        "status": "open",
        "labels": ["project:other-proj"],
        "comments": [],
    }
    bd.issues["bd-other2"] = {
        "id": "bd-other2",
        "title": "Other bead 2",
        "status": "open",
        "labels": ["project:other-proj"],
        "comments": [],
    }
    bd.issues["bd-ambig"] = {
        "id": "bd-ambig",
        "title": "Unscoped bead",
        "status": "open",
        "labels": [],
        "comments": [],
    }

    for var in ("TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_AGENT_NAME"):
        monkeypatch.delenv(var, raising=False)

    # 1. Label-only teammate (team.parent + team.project, no hub run) notifies herdr Lead
    monkeypatch.setenv("HC_TERMINAL_ID", "t3g")
    rc1 = cli.main(
        ["beads", "close", "bd-herdr", "--reason", "Verified", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc1 == 0
    capsys.readouterr()
    m1 = hub.list_messages(bead_id="bd-herdr")
    assert len(m1) == 1
    assert m1[0]["to_addr"] == "core:local-core-1/t1g"
    assert m1[0]["from_agent"] == "ux-reviewer"
    assert m1[0]["project"] == "herdr-app"
    assert "ux-reviewer closed bead bd-herdr" in m1[0]["body"]

    # 2. Cross-project bead closed by t3g (team.project=herdr-app vs bead project:other-proj) is skipped
    rc2 = cli.main(
        ["beads", "close", "bd-other", "--reason", "Wrong proj", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc2 == 0
    err2 = capsys.readouterr().err
    assert "skipping cross-project lead notification" in err2
    assert hub.list_messages(bead_id="bd-other") == []

    # 3. CWD-only teammate narrows multiple live Leads via caller_cwd and blocks cross-project beads
    monkeypatch.setenv("HC_TERMINAL_ID", "t4g")
    rc3 = cli.main(
        ["beads", "close", "bd-cwd", "--reason", "Cwd matched", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc3 == 0
    capsys.readouterr()
    m3 = hub.list_messages(bead_id="bd-cwd")
    assert len(m3) == 1
    assert m3[0]["to_addr"] == "core:local-core-1/t1g"

    rc4 = cli.main(
        ["beads", "close", "bd-other2", "--reason", "Cross proj", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc4 == 0
    err4 = capsys.readouterr().err
    assert "skipping cross-project lead notification" in err4
    assert hub.list_messages(bead_id="bd-other2") == []

    # 4. Unscoped terminal in unrelated repo fails closed on ambiguous Leads without misrouting
    monkeypatch.setenv("HC_TERMINAL_ID", "t9x")
    rc5 = cli.main(
        ["beads", "close", "bd-ambig", "--reason", "Ambiguous", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc5 == 0
    capsys.readouterr()
    assert hub.list_messages(bead_id="bd-ambig") == []


def test_assign_dispatch_without_team_project_uses_caller_context(
    env_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands._assign_dispatch import _execute_persistent_assignment

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-box-core", "name": "dev-box", "state": "connected"}]

    lead_herdr = hub.create_run_intent(
        "",
        "planner-herdr",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t1g",
        is_temp=False,
    )
    hub.update_run(lead_herdr["id"], status="running")

    lead_other = hub.create_run_intent(
        "",
        "planner-other",
        "core:dev-box-core",
        project="other-proj",
        repo="/srv/other-proj",
        terminal="core:dev-box-core/t1ns",
        is_temp=False,
    )
    hub.update_run(lead_other["id"], status="running")

    hc.ls_terminals = [
        {"address": "t1g", "name": "planner-herdr", "state": "live", "status": "idle", "cwd": "/srv/herdr-app"},
        {
            "address": "t3g",
            "name": "ux-label-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/unrelated",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g", "team.project": "herdr-app"},
        },
        {
            "address": "t4g",
            "name": "cwd-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/herdr-app/src",
            "labels": {},
        },
        {
            "address": "dev-box/t1ns",
            "name": "planner-other",
            "state": "live",
            "status": "idle",
            "cwd": "/srv/other-proj",
        },
    ]

    id_ctx = discover_identity_context(hc_runner=hc)
    active_runs = [lead_herdr, lead_other]
    index = TerminalIndex.from_snapshot(
        {"machines": hc.machines, "terminals": hc.ls_terminals},
        local_machine_hint="local",
        active_runs=active_runs,
        identity_ctx=id_ctx,
    )

    for var in ("TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_AGENT_NAME"):
        monkeypatch.delenv(var, raising=False)

    # 1. Caller with team.parent + team.project + team.agent (TEAM_PROJECT unset) resolves target "lead"
    monkeypatch.setenv("HC_TERMINAL_ID", "t3g")
    res_lbl = _execute_persistent_assignment(
        clean_agent="planner-herdr",
        clean_bead_id="",
        bead=None,
        message_body="Check status",
        matched={"terminal": "lead", "run_id": ""},
        eff_project="",
        mode="send",
        force=False,
        cfg=cfg,
        bd_client=None,
        hub_client=hub,
        index=index,
        active_runs=active_runs,
        caller_ctx=id_ctx,
        hc_runner=hc,
    )
    assert res_lbl["sent"] is True
    assert res_lbl["message"]["to_addr"] == "core:local-core-1/t1g"
    assert res_lbl["message"]["from_agent"] == "ux-reviewer"
    assert res_lbl["message"]["project"] == "herdr-app"

    # 2. Caller with cwd only (no TEAM_PROJECT, no team.parent) narrows ambiguous Leads via caller_cwd
    monkeypatch.setenv("HC_TERMINAL_ID", "t4g")
    res_cwd = _execute_persistent_assignment(
        clean_agent="planner-herdr",
        clean_bead_id="",
        bead=None,
        message_body="Check cwd status",
        matched={"terminal": "lead", "run_id": ""},
        eff_project="",
        mode="send",
        force=False,
        cfg=cfg,
        bd_client=None,
        hub_client=hub,
        index=index,
        active_runs=active_runs,
        caller_ctx=id_ctx,
        hc_runner=hc,
    )
    assert res_cwd["sent"] is True
    assert res_cwd["message"]["to_addr"] == "core:local-core-1/t1g"
    assert res_cwd["message"]["project"] == "herdr-app"
