"""Tests for inbound webhooks, sealed secrets, HMAC auth, approval queue, and CLI."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from tests._hc_fixtures import RealisticHcRunner
from tests._hub_fixtures import (
    HUB_TOKEN,
    _auth_headers,
    _sign_body,
    _wait_webhook_settled,
)


def test_persistent_webhook_enforces_project_machine_repo_and_unscoped_opt_in(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent_calls: list[tuple[str, str]] = []
    hc = RealisticHcRunner(
        machines=[
            {"name": "host-a", "state": "connected"},
            {"name": "host-b", "state": "connected"},
        ],
        core_name="host-b",
    )

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_sender=fake_hc_sender,
        hub_machine="host-b",
        start_scheduler=False,
    )
    with TestClient(app) as client:
        transport = client._transport
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Only beta/host-b runs exist (one idle, one busy)
            r_beta_idle = hub.create_run_intent(
                "",
                "coder",
                "host-b",
                project="beta",
                repo="/private/beta",
                terminal="host-b/t-beta-idle",
                is_temp=False,
            )
            hub.update_run(r_beta_idle["id"], status="running")

            r_beta_busy = hub.create_run_intent(
                "",
                "coder",
                "local",
                project="beta",
                repo="/private/beta",
                terminal="t-beta-busy",
                is_temp=False,
            )
            hub.update_run(r_beta_busy["id"], status="running")

            hc.terminals = [
                {
                    "address": "host-b/t-beta-idle",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": r_beta_idle["id"]},
                },
                {
                    "address": "t-beta-busy",
                    "state": "live",
                    "status": "working",
                    "labels": {"team.run": r_beta_busy["id"]},
                },
            ]

            auto_hook = hub.create_webhook(
                "alpha-auto",
                "Alpha Auto",
                target_mode="persistent",
                agent="coder",
                project="alpha",
                machine="host-a",
                repo="/allowed/alpha",
                require_approval=False,
            )
            assert auto_hook["webhook"]["allow_unscoped"] is False

            held_hook = hub.create_webhook(
                "alpha-held",
                "Alpha Held",
                target_mode="persistent",
                agent="coder",
                project="alpha",
                machine="host-a",
                require_approval=True,
            )

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 1. alpha/host-a hook with only beta/host-b live runs (idle & busy) -> zero sends
            res_auto = raw.post(
                "/hooks/alpha-auto",
                json={"event": "push", "msg": "ALPHA_ONLY"},
                headers={"X-Herdr-Webhook-Secret": auto_hook["secret"]},
            )
            assert res_auto.status_code == 202
            ev_auto = _wait_webhook_settled(app.state.store, res_auto.json()["event"]["id"])
            assert ev_auto["status"] == "failed"
            assert "project=alpha" in ev_auto["error"]
            assert "machine=host-a" in ev_auto["error"]
            assert "repo=/allowed/alpha" in ev_auto["error"]
            assert sent_calls == []

            # Held hook stays held on arrival, and fails with zero sends if approved out-of-scope
            res_held = raw.post(
                "/hooks/alpha-held",
                json={"event": "push", "msg": "HELD_ALPHA"},
                headers={"X-Herdr-Webhook-Secret": held_hook["secret"]},
            )
            assert res_held.status_code == 202
            assert res_held.json()["status"] == "held"
            assert sent_calls == []

            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                assert hub.list_messages() == []
                approved_fail = hub.approve_webhook_event(res_held.json()["event"]["id"])
                assert approved_fail["status"] == "failed"
                assert "project=alpha" in approved_fail["error"]
                assert sent_calls == []

                # 2. Add an unscoped run on host-a with matching repo: rejected unless allow_unscoped=True
                r_unscoped = hub.create_run_intent(
                    "",
                    "coder",
                    "host-a",
                    project="",
                    repo="/allowed/alpha",
                    terminal="host-a/t-unscoped",
                    is_temp=False,
                )
                hub.update_run(r_unscoped["id"], status="running")
                hc.terminals.append(
                    {
                        "address": "host-a/t-unscoped",
                        "state": "live",
                        "status": "idle",
                        "labels": {"team.run": r_unscoped["id"]},
                    }
                )

            res_no_optin = raw.post(
                "/hooks/alpha-auto",
                json={"event": "push", "msg": "UNSCOPED_REJECTED"},
                headers={"X-Herdr-Webhook-Secret": auto_hook["secret"]},
            )
            assert res_no_optin.status_code == 202
            ev_no_optin = _wait_webhook_settled(app.state.store, res_no_optin.json()["event"]["id"])
            assert ev_no_optin["status"] == "failed"
            assert sent_calls == []

            # Opt-in via CLI update --allow-unscoped
            cfg = TeamConfig(default_machine="host-b", hub_machine="host-b")
            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                assert (
                    cli.main(
                        [
                            "webhooks",
                            "update",
                            auto_hook["webhook"]["id"],
                            "--allow-unscoped",
                            "--json",
                        ],
                        cfg=cfg,
                        hub_client=hub,
                    )
                    == 0
                )
                upd_wh = json.loads(capsys.readouterr().out)
                assert upd_wh["allow_unscoped"] is True

            res_opted_in = raw.post(
                "/hooks/alpha-auto",
                json={"event": "push", "msg": "UNSCOPED_ALLOWED"},
                headers={"X-Herdr-Webhook-Secret": auto_hook["secret"]},
            )
            assert res_opted_in.status_code == 202
            ev_optin = _wait_webhook_settled(app.state.store, res_opted_in.json()["event"]["id"])
            assert ev_optin["status"] == "dispatched"
            assert ev_optin["run_id"] == r_unscoped["id"]
            assert ev_optin["terminal"] == "host-a/t-unscoped"
            assert len(sent_calls) == 1
            assert sent_calls[0][0] == "host-a/t-unscoped"

            # Turn off opt-in and test repo mismatch vs exact in-scope match
            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                hub.update_webhook(auto_hook["webhook"]["id"], allow_unscoped=False)

                r_wrong_repo = hub.create_run_intent(
                    "",
                    "coder",
                    "host-a",
                    project="alpha",
                    repo="/wrong/repo",
                    terminal="host-a/t-wrong-repo",
                    is_temp=False,
                )
                hub.update_run(r_wrong_repo["id"], status="running")
                hc.terminals.append(
                    {
                        "address": "host-a/t-wrong-repo",
                        "state": "live",
                        "status": "idle",
                        "labels": {"team.run": r_wrong_repo["id"]},
                    }
                )

            res_wrong_repo = raw.post(
                "/hooks/alpha-auto",
                json={"event": "push", "msg": "WRONG_REPO"},
                headers={"X-Herdr-Webhook-Secret": auto_hook["secret"]},
            )
            assert res_wrong_repo.status_code == 202
            ev_wrong = _wait_webhook_settled(app.state.store, res_wrong_repo.json()["event"]["id"])
            assert ev_wrong["status"] == "failed"
            assert len(sent_calls) == 1

            # 3. Add exact in-scope alpha/host-a run with matching repo (trailing slash normalized) -> dispatched
            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                r_alpha = hub.create_run_intent(
                    "",
                    "coder",
                    "host-a",
                    project="alpha",
                    repo="/allowed/alpha/",
                    terminal="host-a/t-alpha",
                    is_temp=False,
                )
                hub.update_run(r_alpha["id"], status="running")
                hc.terminals.append(
                    {
                        "address": "host-a/t-alpha",
                        "state": "live",
                        "status": "idle",
                        "labels": {"team.run": r_alpha["id"]},
                    }
                )

            res_ok = raw.post(
                "/hooks/alpha-auto",
                json={"event": "push", "msg": "IN_SCOPE_OK"},
                headers={"X-Herdr-Webhook-Secret": auto_hook["secret"]},
            )
            assert res_ok.status_code == 202
            ev_ok = _wait_webhook_settled(app.state.store, res_ok.json()["event"]["id"])
            assert ev_ok["status"] == "dispatched"
            assert ev_ok["run_id"] == r_alpha["id"]
            assert ev_ok["terminal"] == "host-a/t-alpha"
            assert len(sent_calls) == 2
            assert sent_calls[1][0] == "host-a/t-alpha"

            # 4. Canonical machine alias: hook machine="local" matches hub_machine="host-b" run
            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                local_hook = hub.create_webhook(
                    "beta-local",
                    "Beta Local",
                    target_mode="persistent",
                    agent="coder",
                    project="beta",
                    machine="local",
                    repo="/private/beta",
                    require_approval=False,
                )

            res_local = raw.post(
                "/hooks/beta-local",
                json={"event": "ping"},
                headers={"X-Herdr-Webhook-Secret": local_hook["secret"]},
            )
            assert res_local.status_code == 202
            ev_local = _wait_webhook_settled(app.state.store, res_local.json()["event"]["id"])
            assert ev_local["status"] == "dispatched"
            assert ev_local["run_id"] == r_beta_idle["id"]
            assert sent_calls[2][0] == "t-beta-idle"


def test_cli_and_hub_durable_webhook_canonical_targets_two_clients_rename_unreachable_and_legacy(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub_hc = RealisticHcRunner(
        terminals=[
            {"address": "t-hub", "state": "live", "status": "idle"},
            {"address": "hub-alias-a/t1", "state": "live", "status": "idle"},
        ],
        machines=[
            {"id": "client-a-core", "name": "hub-alias-a", "state": "connected"},
            {"id": "client-b-core", "name": "hub-alias-b", "state": "connected"},
        ],
        core_id="hub-core-h",
        core_name="hub",
    )
    sent_calls: list[tuple[str, str]] = []
    cli_calls: list[list[str]] = []

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    def fake_team_cli_runner(args: list[str]) -> dict[str, Any]:
        cli_calls.append(list(args))
        on_val = args[args.index("--on") + 1] if "--on" in args else "local"
        target_core = "core:hub-core-h" if on_val in ("local", "core:hub-core-h") else "core:client-a-core"
        if args[0] == "spawn":
            return {
                "run": {"id": f"run-wh-sp-{len(cli_calls)}", "terminal": f"{target_core}/t8"},
                "terminal": f"{target_core}/t8",
            }
        if args[:2] == ["teams", "launch"]:
            return {
                "team": "core-dev",
                "mode": "team",
                "lead_terminal": f"{target_core}/t9",
                "runs": [{"run": {"id": f"run-wh-tm-{len(cli_calls)}"}, "terminal": f"{target_core}/t9"}],
            }
        raise AssertionError(f"Unexpected cli args: {args}")

    app = create_app(
        db_path=tmp_path / "durable_webhooks.db",
        hub_token=HUB_TOKEN,
        hc_runner=hub_hc.hub_runner,
        hc_sender=fake_hc_sender,
        team_cli_runner=fake_team_cli_runner,
        discover_identity=True,
        start_scheduler=False,
    )
    cfg = TeamConfig(default_machine="local", hub_machine="local")
    hc_client_a = RealisticHcRunner(
        machines=[{"id": "client-b-core", "name": "box-b-from-a", "state": "connected"}],
        core_id="client-a-core",
        core_name="client-a",
    )
    hc_client_b = RealisticHcRunner(
        machines=[{"id": "client-a-core", "name": "box-a-from-b", "state": "connected"}],
        core_id="client-b-core",
        core_name="client-b",
    )

    with TestClient(app) as client:
        transport = client._transport
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 1. Strict routes reject nonempty relative machine selectors
            for bad_mach in ("local", "hub-alias-a", "core:"):
                bad_create = raw.post(
                    "/webhooks",
                    json={
                        "slug": "bad-rel",
                        "name": "Bad",
                        "agent": "coder",
                        "machine": bad_mach,
                    },
                    headers=_auth_headers(),
                )
                assert bad_create.status_code == 400
                assert bad_create.json()["error"] == "invalid_identity"

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # 2. Two CLI clients each saving --on local store distinct canonical core IDs
            assert (
                cli.main(
                    [
                        "webhooks",
                        "create",
                        "wh-from-a",
                        "--mode",
                        "persistent",
                        "--agent",
                        "coder",
                        "--project",
                        "proj-a",
                        "--on",
                        "local",
                        "--no-require-approval",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                    hc_runner=hc_client_a,
                )
                == 0
            )
            res_a = json.loads(capsys.readouterr().out)
            assert res_a["webhook"]["machine"] == "core:client-a-core"

            assert (
                cli.main(
                    [
                        "webhooks",
                        "create",
                        "wh-from-b",
                        "--mode",
                        "persistent",
                        "--agent",
                        "coder",
                        "--on",
                        "local",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                    hc_runner=hc_client_b,
                )
                == 0
            )
            res_b = json.loads(capsys.readouterr().out)
            assert res_b["webhook"]["machine"] == "core:client-b-core"
            assert res_a["webhook"]["machine"] != res_b["webhook"]["machine"]

            # Client A saving --on box-b-from-a resolves remote alias to core:client-b-core,
            # then updating --on local resolves to core:client-a-core
            assert (
                cli.main(
                    [
                        "webhooks",
                        "create",
                        "wh-temp-a",
                        "--mode",
                        "temp",
                        "--agent",
                        "coder",
                        "--on",
                        "box-b-from-a",
                        "--no-require-approval",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                    hc_runner=hc_client_a,
                )
                == 0
            )
            res_temp_a = json.loads(capsys.readouterr().out)
            assert res_temp_a["webhook"]["machine"] == "core:client-b-core"

            assert (
                cli.main(
                    [
                        "webhooks",
                        "update",
                        res_temp_a["webhook"]["id"],
                        "--on",
                        "local",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                    hc_runner=hc_client_a,
                )
                == 0
            )
            upd_temp_a = json.loads(capsys.readouterr().out)
            assert upd_temp_a["machine"] == "core:client-a-core"

            # Team webhook from Client A targeting core:client-a-core, plus empty persistent scope webhook
            assert (
                cli.main(
                    [
                        "webhooks",
                        "create",
                        "wh-team-a",
                        "--mode",
                        "team",
                        "--team",
                        "core-dev",
                        "--on",
                        "local",
                        "--no-require-approval",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                    hc_runner=hc_client_a,
                )
                == 0
            )
            res_team_a = json.loads(capsys.readouterr().out)
            assert res_team_a["webhook"]["machine"] == "core:client-a-core"

            wh_empty = hub.create_webhook(
                "wh-empty-pers",
                "Empty Scope",
                target_mode="persistent",
                agent="coder",
                project="proj-a",
                machine="",
                require_approval=False,
            )
            assert wh_empty["webhook"]["machine"] == ""

            # Reject relative selector on PATCH
            with pytest.raises(HubError) as exc_bad_patch:
                hub.update_webhook(wh_empty["webhook"]["id"], machine="local")
            assert exc_bad_patch.value.status_code == 400

            # Register live persistent runs on hub and Client A
            r_hub = hub.create_run_intent(
                "",
                "coder",
                "core:hub-core-h",
                project="proj-a",
                terminal="core:hub-core-h/t-hub",
                is_temp=False,
            )
            hub.update_run(r_hub["id"], status="running")
            hub_hc.terminals[0]["labels"] = {"team.run": r_hub["id"], "team.project": "proj-a"}

            r_a = hub.create_run_intent(
                "",
                "coder",
                "core:client-a-core",
                project="proj-a",
                terminal="core:client-a-core/t1",
                is_temp=False,
            )
            hub.update_run(r_a["id"], status="running")
            hub_hc.terminals[1]["labels"] = {"team.run": r_a["id"], "team.project": "proj-a"}

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 3. Persistent, temp, team execution via hub alias map
            r_p = raw.post(
                "/hooks/wh-from-a",
                json={"event": "push"},
                headers={"X-Herdr-Webhook-Secret": res_a["secret"]},
            )
            assert r_p.status_code == 202
            ev_p = _wait_webhook_settled(app.state.store, r_p.json()["event"]["id"])
            assert ev_p["status"] == "dispatched"
            assert ev_p["terminal"] == "core:client-a-core/t1"
            assert sent_calls[-1][0] == "hub-alias-a/t1"

            r_t = raw.post(
                "/hooks/wh-temp-a",
                json={"event": "build"},
                headers={"X-Herdr-Webhook-Secret": res_temp_a["secret"]},
            )
            assert r_t.status_code == 202
            ev_t = _wait_webhook_settled(app.state.store, r_t.json()["event"]["id"])
            assert ev_t["status"] == "dispatched"
            assert cli_calls[-1][cli_calls[-1].index("--on") + 1] == "hub-alias-a"

            r_tm = raw.post(
                "/hooks/wh-team-a",
                json={"event": "release"},
                headers={"X-Herdr-Webhook-Secret": res_team_a["secret"]},
            )
            assert r_tm.status_code == 202
            ev_tm = _wait_webhook_settled(app.state.store, r_tm.json()["event"]["id"])
            assert ev_tm["status"] == "dispatched"
            assert cli_calls[-1][cli_calls[-1].index("--on") + 1] == "hub-alias-a"

            # 4. Alias rename on hub -> continues routing to core:client-a-core
            hub_hc.machines = [
                {"id": "client-a-core", "name": "renamed-a", "state": "connected"},
                {"id": "client-b-core", "name": "hub-alias-b", "state": "connected"},
            ]
            hub_hc.terminals[1]["address"] = "renamed-a/t1"
            r_p_ren = raw.post(
                "/hooks/wh-from-a",
                json={"event": "push2"},
                headers={"X-Herdr-Webhook-Secret": res_a["secret"]},
            )
            assert r_p_ren.status_code == 202
            ev_p_ren = _wait_webhook_settled(app.state.store, r_p_ren.json()["event"]["id"])
            assert ev_p_ren["status"] == "dispatched"
            assert sent_calls[-1][0] == "renamed-a/t1"

            r_t_ren = raw.post(
                "/hooks/wh-temp-a",
                json={"event": "build2"},
                headers={"X-Herdr-Webhook-Secret": res_temp_a["secret"]},
            )
            assert r_t_ren.status_code == 202
            _wait_webhook_settled(app.state.store, r_t_ren.json()["event"]["id"])
            assert cli_calls[-1][cli_calls[-1].index("--on") + 1] == "renamed-a"

            # 5. Unreachable / disconnected machine fails explicitly without retargeting to hub
            sent_before = len(sent_calls)
            cli_before = len(cli_calls)
            hub_hc.machines = [
                {"id": "client-a-core", "name": "renamed-a", "state": "disconnected"},
                {"id": "client-b-core", "name": "hub-alias-b", "state": "connected"},
            ]
            hub_hc.terminals = [hub_hc.terminals[0]]

            r_p_down = raw.post(
                "/hooks/wh-from-a",
                json={"event": "push3"},
                headers={"X-Herdr-Webhook-Secret": res_a["secret"]},
            )
            assert r_p_down.status_code == 202
            ev_p_down = _wait_webhook_settled(app.state.store, r_p_down.json()["event"]["id"])
            assert ev_p_down["status"] == "failed"
            assert "disconnected" in ev_p_down["error"].lower()

            r_t_down = raw.post(
                "/hooks/wh-temp-a",
                json={"event": "build3"},
                headers={"X-Herdr-Webhook-Secret": res_temp_a["secret"]},
            )
            assert r_t_down.status_code == 202
            ev_t_down = _wait_webhook_settled(app.state.store, r_t_down.json()["event"]["id"])
            assert ev_t_down["status"] == "failed"
            assert "disconnected" in ev_t_down["error"].lower()

            r_tm_down = raw.post(
                "/hooks/wh-team-a",
                json={"event": "release3"},
                headers={"X-Herdr-Webhook-Secret": res_team_a["secret"]},
            )
            assert r_tm_down.status_code == 202
            ev_tm_down = _wait_webhook_settled(app.state.store, r_tm_down.json()["event"]["id"])
            assert ev_tm_down["status"] == "failed"
            assert len(sent_calls) == sent_before
            assert len(cli_calls) == cli_before

            # 6. Empty persistent scope still hits hub terminal
            r_empty_ok = raw.post(
                "/hooks/wh-empty-pers",
                json={"event": "empty_scope"},
                headers={"X-Herdr-Webhook-Secret": wh_empty["secret"]},
            )
            assert r_empty_ok.status_code == 202
            ev_empty_ok = _wait_webhook_settled(app.state.store, r_empty_ok.json()["event"]["id"])
            assert ev_empty_ok["status"] == "dispatched"
            assert ev_empty_ok["terminal"] == "core:hub-core-h/t-hub"

            # 7. Unresolved legacy webhook must NEVER dispatch even with require_approval=False
            leg_wh = app.state.store.create_webhook(
                slug="leg-wh-auto",
                name="Legacy Webhook",
                target_mode="persistent",
                agent="coder",
                machine="",
                require_approval=False,
            )
            app.state.store._conn.execute(
                "UPDATE webhooks SET identity_state = 'unresolved' WHERE id = ?",
                (leg_wh[0]["id"],),
            )
            app.state.store._conn.execute(
                """
                INSERT INTO identity_repairs (
                    id, entity_type, row_id, field, old_value, reason,
                    proposed_value, replacement_value, evidence, status,
                    repaired_at, created_at
                ) VALUES (
                    'rep-wh-1', 'webhooks', ?, 'machine', 'local',
                    'noncanonical_machine', '', '', '', 'unresolved', NULL,
                    '2026-01-01T00:00:00+00:00'
                )
                """,
                (leg_wh[0]["id"],),
            )

            sent_before_leg = len(sent_calls)
            r_leg_ev = raw.post(
                "/hooks/leg-wh-auto",
                json={"event": "should_not_wildcard"},
                headers={"X-Herdr-Webhook-Secret": leg_wh[1]},
            )
            assert r_leg_ev.status_code == 202
            ev_leg = _wait_webhook_settled(app.state.store, r_leg_ev.json()["event"]["id"])
            assert ev_leg["status"] == "failed"
            assert "identity_unresolved" in ev_leg["error"]
            assert len(sent_calls) == sent_before_leg

            # Repair unlocks webhook dispatch
            app.state.store.apply_identity_repairs(
                [
                    {
                        "entity_type": "webhooks",
                        "row_id": leg_wh[0]["id"],
                        "field": "machine",
                        "expected_old_value": "local",
                        "replacement": "core:hub-core-h",
                        "evidence": "operator confirmed hub target",
                    }
                ]
            )
            r_leg_ok = raw.post(
                "/hooks/leg-wh-auto",
                json={"event": "repaired"},
                headers={"X-Herdr-Webhook-Secret": leg_wh[1]},
            )
            assert r_leg_ok.status_code == 202
            ev_leg_ok = _wait_webhook_settled(app.state.store, r_leg_ok.json()["event"]["id"])
            assert ev_leg_ok["status"] == "dispatched"
            assert ev_leg_ok["terminal"] == "core:hub-core-h/t-hub"


def test_signed_webhook_replay_deduplicated_and_unsigned_header_change_cannot_bypass(
    tmp_path: Path,
) -> None:
    sent_calls: list[tuple[str, str]] = []
    hc = RealisticHcRunner(
        terminals=[{"address": "dev-host-1/t-idle", "state": "live", "status": "idle"}],
        machines=[{"name": "dev-host-1", "state": "connected"}],
        core_name="dev-host-1",
    )

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_sender=fake_hc_sender,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with TestClient(app) as client:
        transport = client._transport
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            run = hub.create_run_intent(
                "",
                "coder",
                "dev-host-1",
                project="proj-a",
                terminal="dev-host-1/t-idle",
                is_temp=False,
            )
            hub.update_run(run["id"], status="running")
            hc.terminals[0]["labels"] = {"team.run": run["id"]}

            auto_wh = hub.create_webhook(
                "auto-replay",
                "Auto Replay",
                target_mode="persistent",
                agent="coder",
                project="proj-a",
                require_approval=False,
            )
            held_wh = hub.create_webhook(
                "held-replay",
                "Held Replay",
                target_mode="persistent",
                agent="coder",
                project="proj-a",
                require_approval=True,
            )

        body_auto = json.dumps({"event": "push", "sha": "abc123"}).encode("utf-8")
        sig_auto = _sign_body(auto_wh["secret"], body_auto)

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 1. First signed delivery -> 202 accepted, then dispatched in background
            r1 = raw.post(
                "/hooks/auto-replay",
                content=body_auto,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": sig_auto,
                    "X-GitHub-Delivery": "deliv-1",
                    "User-Agent": "GitHub-Hookshot/1",
                },
            )
            assert r1.status_code == 202
            ev1 = _wait_webhook_settled(app.state.store, r1.json()["event"]["id"])
            assert ev1["status"] == "dispatched"
            assert len(sent_calls) == 1

            # 2. Exact replay -> returns original event, no new dispatch or row
            r2 = raw.post(
                "/hooks/auto-replay",
                content=body_auto,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": sig_auto,
                    "X-GitHub-Delivery": "deliv-1",
                    "User-Agent": "GitHub-Hookshot/1",
                },
            )
            assert r2.status_code == 200
            assert r2.json()["status"] == "dispatched"
            assert r2.json()["event"]["id"] == ev1["id"]
            assert len(sent_calls) == 1

            # 3. Changing unsigned headers and signature prefix casing cannot bypass key
            r3 = raw.post(
                "/hooks/auto-replay",
                content=body_auto,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": sig_auto.upper(),
                    "X-GitHub-Delivery": "deliv-999",
                    "User-Agent": "Attacker-Relay/2",
                },
            )
            assert r3.status_code == 200
            assert r3.json()["event"]["id"] == ev1["id"]
            assert len(sent_calls) == 1

            # 4. Held webhook replay returns 202 with original held event, then 200 after approval
            body_held = json.dumps({"event": "pull_request", "num": 7}).encode("utf-8")
            sig_held = _sign_body(held_wh["secret"], body_held)
            rh1 = raw.post(
                "/hooks/held-replay",
                content=body_held,
                headers={"X-Hub-Signature-256": sig_held, "X-GitHub-Delivery": "h-1"},
            )
            assert rh1.status_code == 202
            held_ev = rh1.json()["event"]

            rh2 = raw.post(
                "/hooks/held-replay",
                content=body_held,
                headers={"X-Hub-Signature-256": sig_held, "X-GitHub-Delivery": "h-2"},
            )
            assert rh2.status_code == 202
            assert rh2.json()["event"]["id"] == held_ev["id"]
            assert len(sent_calls) == 1

            # 5. Static secret replay (X-Herdr-Webhook-Secret followed by Bearer) deduplicated;
            #    valid secret + invalid HMAC signature rejected with 401
            body_sec = json.dumps({"event": "ping", "n": 1}).encode("utf-8")
            rs1 = raw.post(
                "/hooks/auto-replay",
                content=body_sec,
                headers={"X-Herdr-Webhook-Secret": auto_wh["secret"]},
            )
            assert rs1.status_code == 202
            ev_sec = _wait_webhook_settled(app.state.store, rs1.json()["event"]["id"])
            assert ev_sec["status"] == "dispatched"
            rs2 = raw.post(
                "/hooks/auto-replay",
                content=body_sec,
                headers={"Authorization": f"Bearer {auto_wh['secret']}"},
            )
            assert rs2.status_code == 200
            assert rs2.json()["event"]["id"] == ev_sec["id"]
            assert len(sent_calls) == 2

            rs_bad_sig = raw.post(
                "/hooks/auto-replay",
                content=body_sec,
                headers={
                    "X-Herdr-Webhook-Secret": auto_wh["secret"],
                    "X-Hub-Signature-256": "sha256=" + ("0" * 64),
                },
            )
            assert rs_bad_sig.status_code == 401
            assert len(sent_calls) == 2

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            all_events = hub.list_webhook_events()
            assert len(all_events) == 3

            # Approve held event, then replay returns 200 dispatched without re-dispatching
            approved = hub.approve_webhook_event(held_ev["id"])
            assert approved["status"] == "dispatched"
            assert len(sent_calls) == 3

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            rh3 = raw.post(
                "/hooks/held-replay",
                content=body_held,
                headers={"X-Hub-Signature-256": sig_held, "X-GitHub-Delivery": "h-3"},
            )
            assert rh3.status_code == 200
            assert rh3.json()["status"] == "dispatched"
            assert rh3.json()["event"]["id"] == held_ev["id"]
            assert len(sent_calls) == 3

        # SQLite unique constraint enforces (webhook_id, replay_key) uniqueness directly
        existing_key_row = app.state.store._conn.execute(
            "SELECT webhook_id, replay_key, event_id, created_at, expires_at FROM webhook_replay_keys LIMIT 1"
        ).fetchone()
        assert existing_key_row is not None
        with pytest.raises(sqlite3.IntegrityError):
            app.state.store._conn.execute(
                "INSERT INTO webhook_replay_keys (webhook_id, replay_key, event_id, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    existing_key_row["webhook_id"],
                    existing_key_row["replay_key"],
                    existing_key_row["event_id"],
                    existing_key_row["created_at"],
                    existing_key_row["expires_at"],
                ),
            )
