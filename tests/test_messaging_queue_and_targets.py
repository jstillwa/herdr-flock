"""Tests for messaging reliability (queueing, name resolution, friendly targets, delivery engine)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.herdr import hc_send
from herdr_team.hub_server import deliver_queued_messages_once
from herdr_team.identity import TargetUnresolvedError, discover_identity_context
from tests._hub_fixtures import make_messaging_env as _make_env


def test_hc_send_classifies_raw_blocked_and_unfinished_draft_stderr() -> None:
    def blocked_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Error: terminal t1 is blocked on prompt")

    ok_b, res_b = hc_send("t1", "hello", if_status="idle", runner=blocked_runner)
    assert ok_b is False
    assert res_b["kind"] == "blocked"

    def draft_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="cannot send: terminal has an unfinished draft")

    ok_d, res_d = hc_send("t1", "hello", if_status="idle", runner=draft_runner)
    assert ok_d is False
    assert res_d["kind"] == "status_mismatch"

    # Preserves parsed JSON error kind
    def json_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout=json.dumps({"error": {"kind": "draft_in_progress", "message": "draft"}}),
            stderr="",
        )

    ok_j, res_j = hc_send("t1", "hello", if_status="idle", runner=json_runner)
    assert ok_j is False
    assert res_j["kind"] == "draft_in_progress"


def test_is_queueable_send_error_inclusions_and_exclusions() -> None:
    assert cli._is_queueable_send_error({"kind": "blocked", "message": ""}) is True
    assert cli._is_queueable_send_error({"kind": "busy", "message": ""}) is True
    assert cli._is_queueable_send_error({"kind": "draft_in_progress", "message": ""}) is True
    assert cli._is_queueable_send_error({"kind": "unfinished_draft", "message": ""}) is True
    assert cli._is_queueable_send_error({"kind": "status_mismatch", "message": "not idle"}) is True
    assert cli._is_queueable_send_error({"kind": "hc_error", "message": "terminal has unfinished draft"}) is True

    # Exclusions must never queue
    assert cli._is_queueable_send_error({"kind": "not_found", "message": "terminal blocked-1 not found"}) is False
    assert cli._is_queueable_send_error({"kind": "hc_error", "message": "no terminal matches"}) is False
    assert cli._is_queueable_send_error({"kind": "hc_error", "message": "terminal exited"}) is False
    assert (
        cli._is_queueable_send_error({"kind": "status_mismatch", "message": "terminal is finished, not idle"}) is False
    )
    assert cli._is_queueable_send_error({"kind": "hc_error", "message": "connection refused"}) is False


def test_send_queues_on_blocked_and_unfinished_draft_and_hub_delivers_on_idle(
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

        hc.ls_payload = {
            "machines": [],
            "terminals": [{"address": "t10", "name": "planner-lead", "state": "live", "status": "blocked"}],
        }

        # 1. hc send returns kind="blocked" -> must NOT retry if_status=None, must queue
        def blocked_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if "--if" not in argv:
                raise AssertionError("Must not bypass --if when target is blocked")
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "blocked", "message": "terminal is blocked"}}),
                stderr="",
            )

        hc.send_handler = blocked_send
        res_q = cli.send_message(
            target="local/t10",
            message="Please review bd-1",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            kind="report",
            bead_id="bd-1",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_q["sent"] is False
        assert res_q["queued"] is True
        msg_id = res_q["message"]["id"]
        assert res_q["message"]["status"] == "queued"
        assert res_q["message"]["to_addr"] == "core:dev-box-core/t10"

        # 2. If target initially looks "done" but retry hits unfinished draft, fall through into queueing
        hc.ls_payload["terminals"][0]["status"] = "done"

        def done_then_draft(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if "--if" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is done, not idle"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr="cannot send: terminal has unfinished draft",
            )

        hc.send_handler = done_then_draft
        res_draft = cli.send_message(
            target="t10",
            message="Follow up",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_draft["sent"] is False
        assert res_draft["queued"] is True
        draft_msg_id = res_draft["message"]["id"]

        # 3. Hub delivery defers while status="blocked", then delivers FIFO once "done"/"idle"
        blocked_snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t10", "name": "planner-lead", "state": "live", "status": "blocked"}],
            }
        )
        sent_calls: list[tuple[str, str]] = []

        def fake_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
            sent_calls.append((addr, body))
            return True, {}

        r1 = deliver_queued_messages_once(
            store,
            blocked_snap,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert r1["delivered"] == []
        assert r1["deferred"] == 2
        assert sent_calls == []

        done_snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t10", "name": "planner-lead", "state": "live", "status": "done"}],
            }
        )
        r2 = deliver_queued_messages_once(
            store,
            done_snap,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in r2["delivered"]] == [msg_id]
        assert sent_calls == [("t10", res_q["message"]["body"])]

        idle_snap = id_ctx.enrich_snapshot(
            {
                "machines": [],
                "terminals": [{"address": "t10", "name": "planner-lead", "state": "live", "status": "idle"}],
            }
        )
        r3 = deliver_queued_messages_once(
            store,
            idle_snap,
            hc_sender=fake_sender,
            hub_machine="core:dev-box-core",
            identity_ctx=id_ctx,
            strict_identity=True,
        )
        assert [m["id"] for m in r3["delivered"]] == [draft_msg_id]
    finally:
        hub.close()
        store.close()


def test_complete_bead_queues_when_lead_blocked_and_falls_back_on_send_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    try:
        lead_run = hub.create_run_intent(
            "", "planner", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t10", is_temp=False
        )
        hub.update_run(lead_run["id"], status="running")

        w1 = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:dev-box-core",
            project="alpha",
            branch="bead/bd-1",
            terminal="core:dev-box-core/t20",
            lead_addr="core:dev-box-core/t10",
        )
        hub.update_run(w1["id"], status="running")

        # 1. Lead is blocked -> complete_bead queues report cleanly
        hc.ls_payload = {
            "machines": [],
            "terminals": [{"address": "t10", "name": "planner-lead", "state": "live", "status": "blocked"}],
        }
        hc.send_handler = lambda argv: subprocess.CompletedProcess(
            argv,
            1,
            stdout=json.dumps({"error": {"kind": "blocked", "message": "terminal is blocked"}}),
            stderr="",
        )
        res1 = cli.complete_bead(
            bead_id="bd-1",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            note="Implemented feature",
            run_id=w1["id"],
            hc_runner=hc,
        )
        assert res1["outcome"] == "review"
        msgs1 = hub.list_messages(bead_id="bd-1")
        assert len(msgs1) == 1
        assert msgs1[0]["status"] == "queued"
        assert msgs1[0]["kind"] == "report"
        assert msgs1[0]["to_addr"] == "core:dev-box-core/t10"
        assert "coder completed bead bd-1" in msgs1[0]["body"]

        # 2. send_message raises unexpected exception -> _notify_lead_of_bead_event falls back to hub queueing!
        w2 = hub.create_run_intent(
            "bd-2",
            "reviewer",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t21",
            lead_addr="core:dev-box-core/t10",
        )
        hub.update_run(w2["id"], status="running")

        def broken_send_message(**kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("transient hc socket error")

        monkeypatch.setattr("herdr_team.commands.messaging.send_message", broken_send_message)
        res2 = cli.complete_bead(
            bead_id="bd-2",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            note="Verified",
            run_id=w2["id"],
            verification={"cmd": "pytest -q", "exit_code": 0},
            hc_runner=hc,
        )
        assert res2["outcome"] == "done"
        msgs2 = hub.list_messages(bead_id="bd-2")
        assert len(msgs2) == 1
        assert msgs2[0]["status"] == "queued"
        assert msgs2[0]["kind"] == "report"
        assert msgs2[0]["to_addr"] == "core:dev-box-core/t10"
        assert msgs2[0]["from_agent"] == "reviewer"
        assert msgs2[0]["to_agent"] == "planner"
        assert "reviewer completed bead bd-2" in msgs2[0]["body"]
    finally:
        hub.close()
        app.state.store.close()


def test_lead_notification_logs_expected_errors_and_propagates_bugs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from herdr_team.commands.complete import _notify_lead_of_bead_event

    _, app, hub, _, hc = _make_env(tmp_path, monkeypatch)
    try:
        run = hub.create_run_intent(
            "bd-9",
            "coder",
            "local",
            project="alpha",
            terminal="core:dev-box-core/t20",
            lead_addr="core:dev-box-core/t10",
        )
        hub.update_run(run["id"], status="running")

        def raise_hub_error(**kwargs: Any) -> dict[str, Any]:
            raise cli.HubError(503, "hub down")

        monkeypatch.setattr("herdr_team.commands.messaging.send_message", raise_hub_error)
        res = _notify_lead_of_bead_event(
            hub,
            bead_id="bd-9",
            event_text="coder completed bead bd-9",
            run=run,
            hc_runner=hc,
        )
        assert res is not None and res["queued"] is True
        err_text = capsys.readouterr().err
        assert "team warning:" in err_text
        assert "bd-9" in err_text

        def raise_key_error(**kwargs: Any) -> dict[str, Any]:
            raise KeyError("unexpected_bug")

        monkeypatch.setattr("herdr_team.commands.messaging.send_message", raise_key_error)
        with pytest.raises(KeyError, match="unexpected_bug"):
            _notify_lead_of_bead_event(
                hub,
                bead_id="bd-9",
                event_text="coder completed bead bd-9",
                run=run,
                hc_runner=hc,
            )
    finally:
        hub.close()
        app.state.store.close()


def test_send_resolves_friendly_targets_slugs_lead_and_terminal_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    try:
        # Persistent Lead in project alpha
        lead_alpha = hub.create_run_intent(
            "", "planner", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t1", is_temp=False
        )
        hub.update_run(lead_alpha["id"], status="running")

        # Persistent coder in project beta (must lose to alpha!)
        coder_beta = hub.create_run_intent(
            "",
            "coder",
            "core:dev-box-core",
            project="beta",
            terminal="core:dev-box-core/t2",
            lead_addr="core:dev-box-core/t9",
            is_temp=False,
        )
        hub.update_run(coder_beta["id"], status="running")

        # Temp coder in project alpha (must lose to persistent coder in alpha!)
        coder_alpha_temp = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t3",
            lead_addr="core:dev-box-core/t1",
            is_temp=True,
        )
        hub.update_run(coder_alpha_temp["id"], status="running")

        # Persistent coder in project alpha (must WIN for project=alpha!)
        coder_alpha_persist = hub.create_run_intent(
            "",
            "coder",
            "core:dev-box-core",
            project="alpha",
            terminal="core:dev-box-core/t4",
            lead_addr="core:dev-box-core/t1",
            is_temp=False,
        )
        hub.update_run(coder_alpha_persist["id"], status="running")

        # Reviewer with no hub run, only terminal name prefix "reviewer-77a1"
        hc.ls_payload = {
            "machines": [],
            "terminals": [
                {"address": "t1", "name": "planner-abc123", "state": "live", "status": "idle"},
                {"address": "t2", "name": "coder-beta01", "state": "live", "status": "idle"},
                {"address": "t3", "name": "coder-bd-1", "state": "live", "status": "idle"},
                {"address": "t4", "name": "coder-alpha1", "state": "live", "status": "idle"},
                {"address": "t5", "name": "reviewer-77a1", "state": "live", "status": "idle"},
            ],
        }

        monkeypatch.setenv("HC_TERMINAL_ID", "t3")
        monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
        monkeypatch.setenv("TEAM_RUN_ID", coder_alpha_temp["id"])
        monkeypatch.setenv("TEAM_PROJECT", "alpha")

        # 1. Resolve "lead" / "orchestrator" -> Lead terminal t1, canonical core:dev-box-core/t1
        res_lead = cli.send_message(
            target="lead",
            message="Need approval",
            hub_client=hub,
            bd_client=bd,
            kind="report",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_lead["sent"] is True
        assert res_lead["resolved_target"] == "t1"
        assert res_lead["message"]["to_addr"] == "core:dev-box-core/t1"
        assert res_lead["message"]["to_agent"] == "planner"

        res_orch = cli.send_message(
            target="orchestrator",
            message="Follow up",
            hub_client=hub,
            bd_client=bd,
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_orch["resolved_target"] == "t1"
        assert res_orch["message"]["to_addr"] == "core:dev-box-core/t1"

        # 2. Resolve agent slug "coder" -> prefers project=alpha persistent t4 over beta/temp!
        res_coder = cli.send_message(
            target="coder",
            message="Sync on API",
            hub_client=hub,
            bd_client=bd,
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_coder["resolved_target"] == "t4"
        assert res_coder["message"]["to_addr"] == "core:dev-box-core/t4"
        assert res_coder["message"]["to_agent"] == "coder"

        # 3. Resolve exact terminal name "planner-abc123" -> t1 / core:dev-box-core/t1
        res_name = cli.send_message(
            target="planner-abc123",
            message="Direct by name",
            hub_client=hub,
            bd_client=bd,
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_name["resolved_target"] == "t1"
        assert res_name["message"]["to_addr"] == "core:dev-box-core/t1"
        assert res_name["message"]["to_agent"] == "planner"

        # 4. Unlabeled terminal with no hub run MUST fail closed for explicit project=alpha (F-039),
        #    and resolve once project metadata is present.
        with pytest.raises(TargetUnresolvedError):
            cli.send_message(
                target="reviewer",
                message="Should not match unlabeled",
                hub_client=hub,
                bd_client=bd,
                kind="note",
                hc_runner=hc,
                hub_machine=cfg.hub_machine,
            )
        hc.ls_payload["terminals"][-1]["labels"] = {"team.project": "alpha"}
        res_rev = cli.send_message(
            target="reviewer",
            message="Check PR",
            hub_client=hub,
            bd_client=bd,
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res_rev["resolved_target"] == "t5"
        assert res_rev["message"]["to_addr"] == "core:dev-box-core/t5"

        # 5. Cross-project guard: project=gamma must FAIL CLOSED instead of falling back to raw token!
        monkeypatch.setenv("TEAM_PROJECT", "gamma")
        with pytest.raises(TargetUnresolvedError):
            cli._resolve_send_target(
                "coder",
                hub_client=hub,
                resolved_run=None,
                project="gamma",
                hc_runner=hc,
                hub_machine=cfg.hub_machine,
            )

        # Prefix match belonging exclusively to project=beta must NOT leak to project=gamma
        r_beta_only = hub.create_run_intent("bd-b2", "security", "core:dev-box-core", is_temp=False, project="beta")
        hub.update_run(r_beta_only["id"], status="running", terminal="core:dev-box-core/t6")
        hc.ls_payload["terminals"].append(
            {
                "address": "t6",
                "name": "security-beta99",
                "state": "live",
                "status": "idle",
                "labels": {"team.project": "beta", "team.agent": "security"},
            }
        )
        with pytest.raises(TargetUnresolvedError):
            cli._resolve_send_target(
                "security",
                hub_client=hub,
                resolved_run=None,
                project="gamma",
                hc_runner=hc,
                hub_machine=cfg.hub_machine,
            )
    finally:
        hub.close()
        app.state.store.close()


def test_snapshot_terminal_status_and_send_when_local_machine_omitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    hc.machines_ls = [{"id": "remote-box-core", "name": "remote-box", "state": "connected"}]
    id_ctx = discover_identity_context(hc_runner=hc)
    try:
        # Real `hc ls --all --json` omits `local_machine` and lists local terminals bare
        snapshot = {
            "machines": [{"name": "remote-box", "state": "connected"}],
            "terminals": [
                {"address": "t18z", "name": "planner-lead", "state": "live", "status": "done"},
                {"address": "remote-box/t9", "name": "coder-rem", "state": "live", "status": "working"},
            ],
        }
        assert cli._snapshot_terminal_status(snapshot, "local/t18z", identity_ctx=id_ctx) == "done"
        assert cli._snapshot_terminal_status(snapshot, "local/planner-lead", identity_ctx=id_ctx) == "done"
        assert cli._snapshot_terminal_status(snapshot, "planner-lead", identity_ctx=id_ctx) == "done"
        assert cli._snapshot_terminal_status(snapshot, "remote-box/coder-rem", identity_ctx=id_ctx) == "working"
        # remote-box/t18z must NOT match local t18z!
        assert cli._snapshot_terminal_status(snapshot, "remote-box/t18z", identity_ctx=id_ctx) is None

        hc.ls_payload = snapshot

        def done_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if "--if" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is not idle"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        hc.send_handler = done_send
        res = cli.send_message(
            target="local/t18z",
            message="Proceed with next phase",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            kind="note",
            hc_runner=hc,
            hub_machine=cfg.hub_machine,
        )
        assert res["sent"] is True
        assert res["resolved_target"] == "t18z"
        assert res["message"]["status"] == "delivered"
        assert res["message"]["to_addr"] == "core:dev-box-core/t18z"

        override = cli._format_herdr_runtime_override()
        assert "<agent_slug|lead|terminal_addr>" in override
        assert "automatically notifies the Lead" in override
    finally:
        hub.close()
        app.state.store.close()


def test_hc_send_passes_double_dash_before_target_and_message() -> None:
    seen_argvs: list[list[str]] = []

    def capture_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen_argvs.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    ok, res = hc_send(
        "local/t1",
        "- item one",
        if_status="idle",
        force=True,
        runner=capture_runner,
    )
    assert ok is True
    assert res == {"ok": True}
    assert seen_argvs == [["hc", "send", "--json", "--if", "idle", "--force", "--", "local/t1", "- item one"]]

    ok2, _ = hc_send("-weird-target", "--flag-like-body", runner=capture_runner)
    assert ok2 is True
    assert seen_argvs[1] == ["hc", "send", "--json", "--", "-weird-target", "--flag-like-body"]


def test_send_fails_closed_on_snapshot_failure_missing_identity_and_wrong_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.identity import IdentityUnavailableError, TargetUnresolvedError

    _cfg, app, hub, bd, hc = _make_env(tmp_path, monkeypatch, strict=True)
    try:
        r_alpha = hub.create_run_intent(
            "", "coder", "core:dev-box-core", project="alpha", terminal="core:dev-box-core/t1", is_temp=False
        )
        hub.update_run(r_alpha["id"], status="running")
        hc.ls_payload = {
            "machines": [],
            "terminals": [{"address": "t1", "name": "coder-alpha", "state": "live", "status": "idle"}],
        }
        send_calls: list[list[str]] = []
        hc.send_handler = lambda argv: (
            send_calls.append(list(argv))
            or subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        )

        with pytest.raises(TargetUnresolvedError):
            cli.send_message(
                target="coder",
                message="Should not leak",
                hub_client=hub,
                bd_client=bd,
                project="wrong-proj",
                hc_runner=hc,
            )
        assert send_calls == []

        def ls_fail_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            sub = argv[1] if len(argv) > 1 else ""
            if sub == "server":
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"core": {"id": "dev-box-core", "name": "dev-box"}}), stderr=""
                )
            if sub == "machine":
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
            if sub == "send":
                send_calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="hc daemon connection refused")

        with pytest.raises(cli.CliError, match="hc snapshot failed"):
            cli.send_message(
                target="coder",
                message="Should not fallback",
                hub_client=hub,
                bd_client=bd,
                project="alpha",
                hc_runner=ls_fail_hc,
            )
        assert send_calls == []

        def no_id_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            if argv[1] == "send":
                send_calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="hc offline")

        with pytest.raises(IdentityUnavailableError):
            cli.send_message(
                target="t1",
                message="No identity",
                hub_client=hub,
                bd_client=bd,
                hc_runner=no_id_hc,
            )
        assert send_calls == []
    finally:
        hub.close()
        app.state.store.close()
