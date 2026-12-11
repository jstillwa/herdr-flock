"""Tests for Automations Phase 1 Backend: schedules, targets, context rules, injection, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.agents import agent_from_dict, save_agent
from herdr_team.config import ShepherdConfig, TeamConfig
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app, run_due_automations
from herdr_team.shepherd import ensure_shepherd
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner
from tests._hub_fixtures import (
    HUB_TOKEN,
    RecordingHcRunner,
    _auth_headers,
)
from tests._spawn_fixtures import _init_git_repo


def test_context_rules_crud_and_scope_matching(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            r_glob = hub.create_context_rule(
                "ASCII Only",
                "Always use 7-bit ASCII.",
                scope_type="global",
                scope_value="ignored-for-global",
                priority=10,
            )
            assert r_glob["scope_value"] == ""
            assert r_glob["enabled"] is True

            r_proj = hub.create_context_rule(
                "Herdr Tests",
                "Run uv run pytest.",
                scope_type="project",
                scope_value="herdr",
                priority=20,
            )
            r_other_proj = hub.create_context_rule(
                "Other Project",
                "Do not inject into herdr.",
                scope_type="project",
                scope_value="other-proj",
                priority=5,
            )
            r_folder = hub.create_context_rule(
                "Engineering Standards",
                "Keep edits minimal.",
                scope_type="folder",
                scope_value="Engineering",
                priority=30,
            )
            r_agent = hub.create_context_rule(
                "Coder Rule",
                "Never leave TODOs.",
                scope_type="agent",
                scope_value="coder",
                priority=40,
            )
            r_disabled = hub.create_context_rule(
                "Disabled Rule",
                "Should be excluded when enabled=True.",
                scope_type="global",
                priority=1,
                enabled=False,
            )

            all_rules = hub.list_context_rules()
            assert [r["id"] for r in all_rules] == [
                r_disabled["id"],
                r_other_proj["id"],
                r_glob["id"],
                r_proj["id"],
                r_folder["id"],
                r_agent["id"],
            ]

            matched = hub.list_context_rules(
                enabled=True,
                match=True,
                project="herdr",
                folder="Engineering",
                agent="coder",
            )
            assert [r["id"] for r in matched] == [
                r_glob["id"],
                r_proj["id"],
                r_folder["id"],
                r_agent["id"],
            ]

            # Global-only match when no project/folder/agent passed
            global_only = hub.list_context_rules(enabled=True, match=True)
            assert [r["id"] for r in global_only] == [r_glob["id"]]

            # PATCH update + normalization to global
            patched = hub.update_context_rule(
                r_other_proj["id"],
                scope_type="global",
                priority=15,
                body="Now global.",
            )
            assert patched["scope_type"] == "global"
            assert patched["scope_value"] == ""
            assert patched["priority"] == 15
            assert patched["body"] == "Now global."

            # DELETE
            assert hub.delete_context_rule(r_disabled["id"]) == {"deleted": True, "id": r_disabled["id"]}
            with pytest.raises(HubError) as exc_404:
                hub.delete_context_rule(r_disabled["id"])
            assert exc_404.value.status_code == 404

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            assert (
                raw.post("/context-rules", json={"name": "", "body": "x"}, headers=_auth_headers()).status_code == 400
            )
            assert (
                raw.post("/context-rules", json={"name": "a", "body": ""}, headers=_auth_headers()).status_code == 400
            )
            assert (
                raw.post(
                    "/context-rules",
                    json={"name": "a", "body": "b", "scope_type": "bogus"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.post(
                    "/context-rules",
                    json={"name": "a", "body": "b", "scope_type": "project", "scope_value": ""},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.patch(
                    f"/context-rules/{r_proj['id']}",
                    json={"scope_type": "folder", "scope_value": ""},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.patch(
                    "/context-rules/nonexistent",
                    json={"name": "x"},
                    headers=_auth_headers(),
                ).status_code
                == 404
            )
    finally:
        app.state.store.close()


def test_spawn_worker_and_shepherd_inject_matching_context_rules(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    agents_dir = tmp_path / "agents"
    save_agent(
        agent_from_dict(
            {
                "slug": "coder",
                "display_name": "Coder",
                "harness": "claude",
                "model": "sonnet",
                "role": "Coder",
                "folder": "Engineering",
                "body": "Write clean code.",
            }
        ),
        agents_dir,
    )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        default_repo=str(repo_dir),
        worktree_root=str(tmp_path / "worktrees"),
        agents_dir=str(agents_dir),
        teams_dir=str(tmp_path / "teams"),
        shepherd=ShepherdConfig(enabled=True, harness="claude", model="sonnet"),
    )

    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    hc = RecordingHcRunner()

    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            hub.create_context_rule("Global ASCII", "7-bit ASCII only.", scope_type="global", priority=10)
            hub.create_context_rule(
                "Proj Herdr",
                "Use pytest for herdr.",
                scope_type="project",
                scope_value="herdr",
                priority=20,
            )
            hub.create_context_rule(
                "Folder Eng",
                "Keep functions focused.",
                scope_type="folder",
                scope_value="Engineering",
                priority=30,
            )
            hub.create_context_rule(
                "Agent Coder",
                "No trailing whitespace.",
                scope_type="agent",
                scope_value="coder",
                priority=40,
            )
            hub.create_context_rule(
                "Agent Shepherd",
                "Always grill before creating.",
                scope_type="agent",
                scope_value="shepherd",
                priority=45,
            )
            hub.create_context_rule(
                "Other Project",
                "SECRET_OTHER_PROJ_RULE",
                scope_type="project",
                scope_value="other-proj",
                priority=1,
            )
            hub.create_context_rule(
                "Other Folder",
                "SECRET_OTHER_FOLDER_RULE",
                scope_type="folder",
                scope_value="QA",
                priority=1,
            )
            hub.create_context_rule(
                "Disabled Global",
                "SECRET_DISABLED_RULE",
                scope_type="global",
                priority=1,
                enabled=False,
            )

            res = cli.spawn_worker(
                agent="coder",
                cfg=cfg,
                hub_client=hub,
                on="local",
                repo=str(repo_dir),
                project="herdr",
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            assert res["terminal"] == "core:local-core-1/t1"
            spawn_call = [c for c in hc.calls if "run" in c][-1]
            sys_prompt = spawn_call[spawn_call.index("--append-system-prompt") + 1]
            assert "=== STANDING CONTEXT RULES ===" in sys_prompt
            assert "- [Global ASCII] (global): 7-bit ASCII only." in sys_prompt
            assert "- [Proj Herdr] (project:herdr): Use pytest for herdr." in sys_prompt
            assert "- [Folder Eng] (folder:Engineering): Keep functions focused." in sys_prompt
            assert "- [Agent Coder] (agent:coder): No trailing whitespace." in sys_prompt
            assert "SECRET_OTHER_PROJ_RULE" not in sys_prompt
            assert "SECRET_OTHER_FOLDER_RULE" not in sys_prompt
            assert "SECRET_DISABLED_RULE" not in sys_prompt
            assert "Always grill before creating." not in sys_prompt

            # Verify Shepherd injection as well
            shep_res = ensure_shepherd(cfg, hub_client=hub, hc_runner=hc)
            assert shep_res["action"] == "spawned"
            shep_call = [c for c in hc.calls if "run" in c][-1]
            shep_prompt = shep_call[shep_call.index("--append-system-prompt") + 1]
            assert "=== STANDING CONTEXT RULES ===" in shep_prompt
            assert "- [Global ASCII] (global): 7-bit ASCII only." in shep_prompt
            assert "- [Agent Shepherd] (agent:shepherd): Always grill before creating." in shep_prompt
            assert "SECRET_DISABLED_RULE" not in shep_prompt

            # Best-effort tolerance when hub_client raises HubError on list_context_rules
            class FailingRulesHub:
                def __getattr__(self, name: str) -> Any:
                    return getattr(hub, name)

                def list_context_rules(self, **_: Any) -> list[dict[str, Any]]:
                    raise HubError(404, "not_found")

            res_fallback = cli.spawn_worker(
                agent="coder",
                cfg=cfg,
                hub_client=FailingRulesHub(),  # type: ignore[arg-type]
                on="local",
                repo=str(repo_dir),
                project="herdr",
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            assert res_fallback["terminal"] == "core:local-core-1/t3"
            capsys.readouterr()
    finally:
        app.state.store.close()


def test_cli_team_rules_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = TeamConfig(default_machine="local", hub_machine="local")
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # 1. Create global + project rules
            assert (
                cli.main(
                    [
                        "rules",
                        "create",
                        "ASCII Guard",
                        "--body",
                        "Use 7-bit ASCII.",
                        "--scope",
                        "global",
                        "--priority",
                        "10",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            r1 = json.loads(capsys.readouterr().out)
            assert r1["name"] == "ASCII Guard"
            assert r1["enabled"] is True

            assert (
                cli.main(
                    [
                        "rules",
                        "create",
                        "Project Test",
                        "--body",
                        "Run tests first.",
                        "--scope",
                        "project",
                        "--target",
                        "herdr",
                        "--disabled",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            r2 = json.loads(capsys.readouterr().out)
            assert r2["enabled"] is False
            assert r2["scope_value"] == "herdr"

            # 2. List all and --enabled
            assert cli.main(["rules", "list", "--json"], cfg=cfg, hub_client=hub) == 0
            all_list = json.loads(capsys.readouterr().out)
            assert len(all_list) == 2

            assert cli.main(["rules", "list", "--enabled", "--json"], cfg=cfg, hub_client=hub) == 0
            enabled_list = json.loads(capsys.readouterr().out)
            assert [r["id"] for r in enabled_list] == [r1["id"]]

            # Human-readable list output
            assert cli.main(["rules", "list"], cfg=cfg, hub_client=hub) == 0
            text_out = capsys.readouterr().out
            assert "ASCII Guard" in text_out
            assert "Project Test" in text_out

            # 3. Update (--enable, --priority, --body)
            assert (
                cli.main(
                    [
                        "rules",
                        "update",
                        r2["id"],
                        "--enable",
                        "--priority",
                        "5",
                        "--body",
                        "Run pytest first.",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            updated = json.loads(capsys.readouterr().out)
            assert updated["enabled"] is True
            assert updated["priority"] == 5
            assert updated["body"] == "Run pytest first."

            # 4. Update (--disable)
            assert (
                cli.main(
                    ["rules", "update", r2["id"], "--disable", "--json"],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            disabled = json.loads(capsys.readouterr().out)
            assert disabled["enabled"] is False

            # 5. Delete
            assert cli.main(["rules", "delete", r1["id"], "--json"], cfg=cfg, hub_client=hub) == 0
            del_out = json.loads(capsys.readouterr().out)
            assert del_out == {"deleted": True, "id": r1["id"]}

            assert cli.main(["rules", "list", "--json"], cfg=cfg, hub_client=hub) == 0
            remaining = json.loads(capsys.readouterr().out)
            assert [r["id"] for r in remaining] == [r2["id"]]
    finally:
        app.state.store.close()


def test_persistent_schedule_enforces_project_machine_repo_and_unscoped_opt_in(
    tmp_path: Path,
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
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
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
                "host-b",
                project="beta",
                repo="/private/beta",
                terminal="host-b/t-beta-busy",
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
                    "address": "host-b/t-beta-busy",
                    "state": "live",
                    "status": "working",
                    "labels": {"team.run": r_beta_busy["id"]},
                },
            ]

            sched = hub.create_automation(
                "alpha-schedule",
                "coder",
                "Run alpha check",
                target_mode="persistent",
                project="alpha",
                machine="host-a",
                repo="/allowed/alpha",
                next_run_at="2020-01-01T00:00:00+00:00",
            )
            assert sched["allow_unscoped"] is False

            # 1. alpha/host-a schedule with only beta/host-b runs -> failed, zero sends, zero queued msgs
            due_fail = run_due_automations(
                app.state.store,
                hc_runner=hc.hub_runner,
                hc_sender=fake_hc_sender,
                hub_machine="host-b",
            )
            assert len(due_fail) == 1
            assert due_fail[0]["status"] == "failed"
            assert "project=alpha" in due_fail[0]["error"]
            assert "machine=host-a" in due_fail[0]["error"]
            assert sent_calls == []
            assert hub.list_messages() == []

            # 2. Unscoped run on host-a requires explicit allow_unscoped=True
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

            ar_blocked = hub.run_automation(sched["id"])
            assert ar_blocked["status"] == "failed"
            assert sent_calls == []

            hub.update_automation(sched["id"], allow_unscoped=True)
            ar_unscoped = hub.run_automation(sched["id"])
            assert ar_unscoped["status"] == "succeeded"
            assert ar_unscoped["run_id"] == r_unscoped["id"]
            assert ar_unscoped["terminal"] == "host-a/t-unscoped"
            assert sent_calls == [("host-a/t-unscoped", "Run alpha check")]

            # 3. In-scope alpha/host-a run takes precedence and works with allow_unscoped=False
            hub.update_automation(sched["id"], allow_unscoped=False)
            r_alpha_busy = hub.create_run_intent(
                "",
                "coder",
                "host-a",
                project="alpha",
                repo="/allowed/alpha",
                terminal="host-a/t-alpha-busy",
                is_temp=False,
            )
            hub.update_run(r_alpha_busy["id"], status="running")
            hc.terminals.append(
                {
                    "address": "host-a/t-alpha-busy",
                    "state": "live",
                    "status": "working",
                    "labels": {"team.run": r_alpha_busy["id"]},
                }
            )

            ar_queued = hub.run_automation(sched["id"])
            assert ar_queued["status"] == "succeeded"
            assert ar_queued["run_id"] == r_alpha_busy["id"]
            assert ar_queued["terminal"] == "host-a/t-alpha-busy"
            assert "Queued prompt" in ar_queued["summary"]
            assert len(sent_calls) == 1
    finally:
        app.state.store.close()


def test_durable_automation_canonical_targets_alias_rename_unreachable_and_legacy_repair(
    tmp_path: Path,
) -> None:
    hub_hc = RealisticHcRunner(
        terminals=[
            {"address": "t-hub-local", "state": "live", "status": "idle"},
            {"address": "client-a-alias/t1", "state": "live", "status": "idle"},
        ],
        machines=[
            {"id": "client-a-core", "name": "client-a-alias", "state": "connected"},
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
                "run": {"id": f"run-spawn-{len(cli_calls)}", "terminal": f"{target_core}/t9"},
                "terminal": f"{target_core}/t9",
            }
        if args[:2] == ["teams", "launch"]:
            return {
                "team": "core-dev",
                "mode": "team",
                "lead_terminal": f"{target_core}/t10",
                "runs": [{"run": {"id": f"run-team-{len(cli_calls)}"}, "terminal": f"{target_core}/t10"}],
            }
        raise AssertionError(f"Unexpected cli args: {args}")

    app = create_app(
        db_path=tmp_path / "durable_auto.db",
        hub_token=HUB_TOKEN,
        hc_runner=hub_hc.hub_runner,
        hc_sender=fake_hc_sender,
        team_cli_runner=fake_team_cli_runner,
        discover_identity=True,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 1. Create and update reject nonempty relative machine selectors
            for bad_mach in ("local", "client-a-alias", "core:", "core:bad/id"):
                r_bad = raw.post(
                    "/automations",
                    json={
                        "name": "bad",
                        "agent": "coder",
                        "prompt": "p",
                        "machine": bad_mach,
                    },
                    headers=_auth_headers(),
                )
                assert r_bad.status_code == 400
                assert r_bad.json()["error"] == "invalid_identity"

            # Empty machine (unrestricted persistent scope) is accepted
            r_empty = raw.post(
                "/automations",
                json={
                    "name": "any-scope",
                    "agent": "coder",
                    "prompt": "Ping any",
                    "target_mode": "persistent",
                    "machine": "",
                },
                headers=_auth_headers(),
            )
            assert r_empty.status_code == 201
            assert r_empty.json()["machine"] == ""

            for bad_mach in ("local", "client-a-alias"):
                r_patch_bad = raw.patch(
                    f"/automations/{r_empty.json()['id']}",
                    json={"machine": bad_mach},
                    headers=_auth_headers(),
                )
                assert r_patch_bad.status_code == 400
                assert r_patch_bad.json()["error"] == "invalid_identity"

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Register live persistent coder on BOTH hub (core:hub-core-h) and client A (core:client-a-core)
            r_hub = hub.create_run_intent(
                "",
                "coder",
                "core:hub-core-h",
                project="proj-a",
                terminal="core:hub-core-h/t-hub-local",
                is_temp=False,
            )
            hub.update_run(r_hub["id"], status="running")
            hub_hc.terminals[0]["labels"] = {"team.run": r_hub["id"], "team.project": "proj-a"}

            r_client_a = hub.create_run_intent(
                "",
                "coder",
                "core:client-a-core",
                project="proj-a",
                terminal="core:client-a-core/t1",
                is_temp=False,
            )
            hub.update_run(r_client_a["id"], status="running")
            hub_hc.terminals[1]["labels"] = {"team.run": r_client_a["id"], "team.project": "proj-a"}

            # 2. Persistent/temp/team automations saved by non-hub Client A pin machine="core:client-a-core"
            a_pers = hub.create_automation(
                "client-a-pers",
                "coder",
                "Check client A",
                target_mode="persistent",
                machine="core:client-a-core",
                project="proj-a",
                next_run_at="2020-01-01T00:00:00+00:00",
            )
            a_temp = hub.create_automation(
                "client-a-temp",
                "coder",
                "Temp on A",
                target_mode="temp",
                machine="core:client-a-core",
                project="proj-a",
                next_run_at="2020-01-01T00:00:00+00:00",
            )
            a_team = hub.create_automation(
                "client-a-team",
                "",
                "Team on A",
                target_mode="team",
                team_slug="core-dev",
                machine="core:client-a-core",
                project="proj-a",
                next_run_at="2020-01-01T00:00:00+00:00",
            )
            # Empty temp plan omits --on so launch policy evaluates profile/config defaults
            a_temp_policy = hub.create_automation(
                "policy-temp",
                "coder",
                "Policy temp",
                target_mode="temp",
                machine="",
            )

            # Scheduled execution translates core:client-a-core via hub's alias map ("client-a-alias")
            due_1 = run_due_automations(
                app.state.store,
                hc_runner=hub_hc.hub_runner,
                hc_sender=fake_hc_sender,
                team_cli_runner=fake_team_cli_runner,
                hub_machine="core:hub-core-h",
                identity_ctx=app.state.ctx.refresh_identity_bindings(),
            )
            by_id_1 = {r["automation_id"]: r for r in due_1}
            assert by_id_1[a_pers["id"]]["status"] == "succeeded"
            assert by_id_1[a_pers["id"]]["terminal"] == "core:client-a-core/t1"
            assert sent_calls[-1] == ("client-a-alias/t1", "Check client A")

            assert by_id_1[a_temp["id"]]["status"] == "succeeded"
            assert by_id_1[a_temp["id"]]["terminal"] == "core:client-a-core/t9"
            assert by_id_1[a_team["id"]]["status"] == "succeeded"
            assert by_id_1[a_team["id"]]["terminal"] == "core:client-a-core/t10"
            assert ["--on", "client-a-alias"] == [
                cli_calls[0][cli_calls[0].index("--on")],
                cli_calls[0][cli_calls[0].index("--on") + 1],
            ]
            assert ["--on", "client-a-alias"] == [
                cli_calls[1][cli_calls[1].index("--on")],
                cli_calls[1][cli_calls[1].index("--on") + 1],
            ]

            ar_policy = hub.run_automation(a_temp_policy["id"])
            assert ar_policy["status"] == "succeeded"
            assert "--on" not in cli_calls[-1]

            # 3. Alias rename on hub (client-a-alias -> renamed-a) still targets core:client-a-core
            hub_hc.machines = [
                {"id": "client-a-core", "name": "renamed-a", "state": "connected"},
            ]
            hub_hc.terminals[1]["address"] = "renamed-a/t1"
            app.state.ctx._last_identity_refresh_at = 0.0
            ar_pers_ren = hub.run_automation(a_pers["id"])
            ar_temp_ren = hub.run_automation(a_temp["id"])
            ar_team_ren = hub.run_automation(a_team["id"])
            assert ar_pers_ren["status"] == "succeeded"
            assert ar_pers_ren["terminal"] == "core:client-a-core/t1"
            assert sent_calls[-1] == ("renamed-a/t1", "Check client A")
            assert ar_temp_ren["status"] == "succeeded"
            assert cli_calls[-2][cli_calls[-2].index("--on") + 1] == "renamed-a"
            assert ar_team_ren["status"] == "succeeded"
            assert cli_calls[-1][cli_calls[-1].index("--on") + 1] == "renamed-a"

            # 4. Unreachable / disconnected machine fails explicitly and NEVER retargets to hub
            sent_before = len(sent_calls)
            cli_before = len(cli_calls)
            hub_hc.machines = [
                {"id": "client-a-core", "name": "renamed-a", "state": "disconnected"},
            ]
            hub_hc.terminals = [hub_hc.terminals[0]]
            app.state.ctx._last_identity_refresh_at = 0.0

            ar_pers_down = hub.run_automation(a_pers["id"])
            ar_temp_down = hub.run_automation(a_temp["id"])
            ar_team_down = hub.run_automation(a_team["id"])
            assert ar_pers_down["status"] == "failed"
            assert "disconnected" in ar_pers_down["error"].lower()
            assert ar_temp_down["status"] == "failed"
            assert "disconnected" in ar_temp_down["error"].lower()
            assert ar_team_down["status"] == "failed"
            assert "disconnected" in ar_team_down["error"].lower()
            assert len(sent_calls) == sent_before
            assert len(cli_calls) == cli_before

            # 5. Empty persistent scope still matches hub's live coder terminal, while project filtering holds
            ar_any = hub.run_automation(r_empty.json()["id"])
            assert ar_any["status"] == "succeeded"
            assert ar_any["terminal"] == "core:hub-core-h/t-hub-local"

            a_wrong_proj = hub.create_automation(
                "wrong-proj-empty-mach",
                "coder",
                "Should not cross project",
                target_mode="persistent",
                machine="",
                project="proj-other",
            )
            ar_wrong_proj = hub.run_automation(a_wrong_proj["id"])
            assert ar_wrong_proj["status"] == "failed"
            assert "project=proj-other" in ar_wrong_proj["error"]

            # 6. Legacy unresolved automation cannot run or patch machine until repaired
            app.state.store._conn.execute(
                """
                INSERT INTO automations (
                    id, name, agent, machine, repo, prompt, interval_sec,
                    enabled, next_run_at, last_run_at, created_at, updated_at,
                    schedule_kind, schedule_spec, timezone, target_mode,
                    team_slug, project, bypass_permissions, allow_unscoped, identity_state
                ) VALUES (
                    'leg-auto-1', 'legacy-local', 'coder', '', '', 'Legacy check', 3600,
                    1, '2020-01-01T00:00:00+00:00', NULL, '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00', 'interval', '', 'UTC', 'persistent',
                    '', '', 0, 0, 'unresolved'
                )
                """
            )
            app.state.store._conn.execute(
                """
                INSERT INTO identity_repairs (
                    id, entity_type, row_id, field, old_value, reason,
                    proposed_value, replacement_value, evidence, status,
                    repaired_at, created_at
                ) VALUES (
                    'rep-a1', 'automations', 'leg-auto-1', 'machine', 'local',
                    'noncanonical_machine', '', '', '', 'unresolved', NULL,
                    '2026-01-01T00:00:00+00:00'
                )
                """
            )
            assert "leg-auto-1" not in [
                a["id"] for a in app.state.store.list_due_automations("2026-12-01T00:00:00+00:00")
            ]
            with pytest.raises(HubError) as exc_unres_run:
                hub.run_automation("leg-auto-1")
            assert exc_unres_run.value.status_code == 409
            assert "identity_unresolved" in str(exc_unres_run.value)

            with pytest.raises(HubError) as exc_unres_patch:
                hub.update_automation("leg-auto-1", machine="core:hub-core-h")
            assert exc_unres_patch.value.status_code == 409

            # Non-machine updates (like pausing) remain allowed on unresolved rows
            paused_leg = hub.update_automation("leg-auto-1", enabled=False)
            assert paused_leg["enabled"] is False
            assert paused_leg["identity_state"] == "unresolved"

            # Repair unlocks dispatch
            app.state.store.apply_identity_repairs(
                [
                    {
                        "entity_type": "automations",
                        "row_id": "leg-auto-1",
                        "field": "machine",
                        "expected_old_value": "local",
                        "replacement": "core:hub-core-h",
                        "evidence": "operator confirmed hub local",
                    }
                ]
            )
            repaired_leg = hub.update_automation("leg-auto-1", enabled=True)
            assert repaired_leg["identity_state"] == "canonical"
            assert repaired_leg["machine"] == "core:hub-core-h"
            ar_rep = hub.run_automation("leg-auto-1")
            assert ar_rep["status"] == "succeeded"
            assert ar_rep["terminal"] == "core:hub-core-h/t-hub-local"
    finally:
        app.state.store.close()
