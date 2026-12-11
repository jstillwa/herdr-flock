"""Tests for Shepherd config, hub settings, agents/teams save sync, playbook, and lifecycle."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.agents import load_agent
from herdr_team.config import (
    ShepherdConfig,
    TeamConfig,
    config_to_dict,
    load_config,
    save_config,
    shepherd_to_dict,
)
from herdr_team.hub_client import HubClient
from herdr_team.shepherd import (
    build_shepherd_starter_prompt,
    build_shepherd_system_prompt,
)
from tests._hc_fixtures import RealisticHcRunner


def test_shepherd_config_toml_roundtrip_multiline_and_validation(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    custom_prompt = 'Line 1 "quoted"\nLine 2 \\ backslash\nLine 3: keep concise.'
    cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://127.0.0.1:8421",
        default_machine="local",
        hub_machine="local",
        shepherd=ShepherdConfig(
            enabled=False,
            harness="codex",
            model="gpt-5.3-codex",
            thinking="high",
            machine="worker-box",
            bypass_permissions=True,
            custom_prompt=custom_prompt,
        ),
    )

    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.shepherd == ShepherdConfig(
        enabled=False,
        harness="codex",
        model="gpt-5.3-codex",
        thinking="high",
        machine="worker-box",
        bypass_permissions=True,
        custom_prompt=custom_prompt,
    )

    as_dict = config_to_dict(loaded)
    assert as_dict["shepherd"] == {
        "enabled": False,
        "harness": "codex",
        "model": "gpt-5.3-codex",
        "thinking": "high",
        "machine": "worker-box",
        "bypass_permissions": True,
        "custom_prompt": custom_prompt,
    }

    for bad_shepherd in (
        ShepherdConfig(harness="invalid"),
        ShepherdConfig(model="   "),
        ShepherdConfig(thinking="extreme"),
        ShepherdConfig(enabled="yes"),  # type: ignore[arg-type]
        ShepherdConfig(bypass_permissions=1),  # type: ignore[arg-type]
    ):
        with pytest.raises(ValueError):
            save_config(TeamConfig(shepherd=bad_shepherd), cfg_path)

    bad_toml = tmp_path / "bad_shepherd.toml"
    bad_toml.write_text('[shepherd]\nharness = "windsurf"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="harness"):
        load_config(bad_toml)


def test_hub_settings_shepherd_persistence_and_cli_config_set(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    cfg_path: Path = shepherd_env["cfg_path"]
    hub: HubClient = shepherd_env["hub"]
    raw_client: httpx.Client = shepherd_env["raw_client"]

    initial = hub.get_settings()
    assert initial["shepherd"] == shepherd_to_dict(ShepherdConfig())

    # POST /settings validates shepherd and persists across requests
    bad_resp = raw_client.post("/settings", json={"shepherd": {"harness": "nope"}})
    assert bad_resp.status_code == 400

    bad_think = raw_client.post("/settings", json={"shepherd": {"thinking": "ultra"}})
    assert bad_think.status_code == 400

    bad_model = raw_client.post("/settings", json={"shepherd": {"model": ""}})
    assert bad_model.status_code == 400

    bad_bypass = raw_client.post("/settings", json={"shepherd": {"bypass_permissions": "true"}})
    assert bad_bypass.status_code == 400

    bad_enabled = raw_client.post("/settings", json={"shepherd": {"enabled": 1}})
    assert bad_enabled.status_code == 400

    bad_unknown = raw_client.post("/settings", json={"shepherd": {"unknown_key": 123}})
    assert bad_unknown.status_code == 400

    post_ok = raw_client.post(
        "/settings",
        json={
            "shepherd": {
                "harness": "pi",
                "model": "sonnet-4",
                "thinking": "medium",
                "machine": "build-1",
                "bypass_permissions": True,
                "custom_prompt": "Always prefer small diffs.",
                "enabled": True,
            }
        },
    )
    assert post_ok.status_code == 200
    assert post_ok.json()["shepherd"]["harness"] == "pi"
    assert hub.get_settings()["shepherd"]["custom_prompt"] == "Always prefer small diffs."

    # `team config set --shepherd-*` updates TOML and syncs to hub
    rc = cli.main(
        [
            "config",
            "set",
            "--shepherd-harness",
            "codex",
            "--shepherd-model",
            "gpt-5.3-codex",
            "--shepherd-thinking",
            "high",
            "--shepherd-machine",
            "local",
            "--shepherd-bypass",
            "--shepherd-prompt",
            "Line A\nLine B",
            "--no-shepherd-enabled",
            "--sync-hub",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        config_path=cfg_path,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hub_synced"] is True
    assert out["config"]["shepherd"] == {
        "enabled": False,
        "harness": "codex",
        "model": "gpt-5.3-codex",
        "thinking": "high",
        "machine": "local",
        "bypass_permissions": True,
        "custom_prompt": "Line A\nLine B",
    }
    assert hub.get_settings()["shepherd"] == out["config"]["shepherd"]

    persisted = load_config(cfg_path)
    assert persisted.shepherd.harness == "codex"
    assert persisted.shepherd.enabled is False

    # Clearing thinking and machine with "default", and disabling bypass without --sync-hub (best-effort)
    rc2 = cli.main(
        [
            "config",
            "set",
            "--shepherd-thinking",
            "default",
            "--shepherd-machine",
            "default",
            "--no-shepherd-bypass",
            "--shepherd-enabled",
            "--json",
        ],
        cfg=persisted,
        hub_client=hub,
        config_path=cfg_path,
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["hub_synced"] is True
    assert out2["config"]["shepherd"]["thinking"] == ""
    assert out2["config"]["shepherd"]["machine"] == ""
    assert out2["config"]["shepherd"]["bypass_permissions"] is False
    assert out2["config"]["shepherd"]["enabled"] is True
    assert hub.get_settings()["shepherd"]["thinking"] == ""


def test_cli_agents_save_markdown_file_inline_and_local_only(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    agents_dir: Path = shepherd_env["agents_dir"]
    tmp_path: Path = shepherd_env["tmp_path"]
    hub: HubClient = shepherd_env["hub"]

    # 1. --markdown saves locally and syncs to hub
    md = (
        "---\n"
        "slug: sec-audit\n"
        'name: "Security Auditor"\n'
        "harness: codex\n"
        "model: gpt-5.3-codex\n"
        "role: Auditor\n"
        "thinking: high\n"
        "bypass_permissions: true\n"
        "---\n\n"
        "Review auth boundaries carefully.\n"
    )
    rc1 = cli.main(
        ["agents", "save", "--markdown", md, "--json"],
        cfg=cfg,
        hub_client=hub,
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["hub_synced"] is True
    assert out1["agent"]["slug"] == "sec-audit"
    assert (agents_dir / "sec-audit.md").is_file()
    assert hub.get_agent("sec-audit")["harness"] == "codex"

    # 2. --file saves locally and syncs to hub
    src_file = tmp_path / "qa.md"
    src_file.write_text(
        "---\nslug: qa-bot\nname: QA Bot\nharness: pi\nmodel: sonnet\nrole: QA\n---\n\nRun regression checks.\n",
        encoding="utf-8",
    )
    rc2 = cli.main(
        ["agents", "save", "--file", str(src_file), "--json"],
        cfg=cfg,
        hub_client=hub,
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["agent"]["slug"] == "qa-bot"
    assert hub.get_agent("qa-bot")["model"] == "sonnet"

    # 3. Inline flags with groups + edit-regex + extra-arg + --local-only
    rc3 = cli.main(
        [
            "agents",
            "save",
            "--slug",
            "py-fixer",
            "--name",
            "Python Fixer",
            "--harness",
            "claude",
            "--model",
            "sonnet",
            "--role",
            "Implementer",
            "--thinking",
            "medium",
            "--bypass-permissions",
            "--description",
            "Edits Python source files",
            "--when-to-use",
            "Use for Python fixes",
            "--role-definition",
            "You are a focused Python engineer.",
            "--body",
            "Write tests first.",
            "--custom-instructions",
            "Stay inside src/ and tests/.",
            "--group",
            "read",
            "--group",
            "edit",
            "--edit-regex",
            "^src/.*\\.py$",
            "--edit-desc",
            "Python source only",
            "--extra-arg=--verbose",
            "--local-only",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
    )
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["hub_synced"] is False
    loaded_local = load_agent("py-fixer", search_dirs=[agents_dir])
    assert loaded_local.groups == [
        "read",
        ["edit", {"fileRegex": "^src/.*\\.py$", "description": "Python source only"}],
    ]
    assert loaded_local.extra_args == ["--verbose"]
    assert loaded_local.bypass_permissions is True
    assert [a["slug"] for a in hub.list_agents()] == ["qa-bot", "sec-audit"]

    # 4. Rejects invalid slug and invalid harness
    rc_bad_slug = cli.main(
        [
            "agents",
            "save",
            "--slug",
            "Bad_Slug",
            "--harness",
            "claude",
            "--model",
            "sonnet",
            "--role",
            "Coder",
            "--local-only",
            "--json",
        ],
        cfg=cfg,
    )
    assert rc_bad_slug == 1
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        cli.main(
            [
                "agents",
                "save",
                "--slug",
                "good-slug",
                "--harness",
                "badharness",
                "--model",
                "sonnet",
                "--role",
                "Coder",
                "--local-only",
            ],
            cfg=cfg,
        )
    assert exc_info.value.code == 2


def test_cli_teams_save_pushes_to_hub_by_default_and_skips_on_local_only(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    teams_dir: Path = shepherd_env["teams_dir"]
    hub: HubClient = shepherd_env["hub"]

    # Default pushes to team-hub and writes teams/<slug>.yaml
    rc1 = cli.main(
        [
            "teams",
            "save",
            "core-squad",
            "--name",
            "Core Squad",
            "--members",
            "planner:Lead:1:true,coder:Impl:1:false",
            "--mode",
            "team",
            "--lead",
            "planner",
            "--project",
            "demo-proj",
            "--repo",
            str(shepherd_env["repo_dir"]),
            "--machine",
            "local",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["hub_synced"] is True
    assert (teams_dir / "core-squad.yaml").is_file()
    hub_team = hub.get_team("core-squad")
    assert hub_team["name"] == "Core Squad"
    assert hub_team["project"] == "demo-proj"
    assert hub_team["launch_mode"] == "team"

    # --local-only writes file without pushing to hub
    rc2 = cli.main(
        [
            "teams",
            "save",
            "local-squad",
            "--name",
            "Local Squad",
            "--members",
            "coder:Impl:1:false",
            "--mode",
            "lead",
            "--local-only",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["hub_synced"] is False
    assert (teams_dir / "local-squad.yaml").is_file()
    assert [t["slug"] for t in hub.list_teams() if t["source"] == "db"] == ["core-squad"]


def test_shepherd_prompt_all_four_workflows_and_no_private_identifiers(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    sys_prompt = build_shepherd_system_prompt(cfg, custom_prompt="Custom rule here.")
    assert "Strict /grill-me Confirmation Rule" in sys_prompt
    assert "team agents save" in sys_prompt
    assert "team teams save" in sys_prompt
    assert "team beads create" in sys_prompt
    assert "team spawn" in sys_prompt
    assert "## Operator Custom Instructions" in sys_prompt
    assert "Custom rule here." in sys_prompt
    assert re.search(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b", sys_prompt) is None
    assert "/home/" not in sys_prompt
    assert "/Users/" not in sys_prompt

    for wf in ("team", "agent", "beads"):
        rc = cli.main(
            [
                "shepherd",
                "prompt",
                wf,
                "--project",
                "alpha-app",
                "--repo",
                str(shepherd_env["repo_dir"]),
                "--note",
                "Focus on tests",
                "--mode",
                "steer",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["workflow"] == wf
        assert out["sent"] is True
        assert "alpha-app" in out["prompt"]
        assert "Focus on tests" in out["prompt"]

    # temp_under_lead carries Lead context
    rc_lead = cli.main(
        [
            "shepherd",
            "prompt",
            "temp_under_lead",
            "--project",
            "alpha-app",
            "--lead",
            "worker-1/t9",
            "--lead-name",
            "planner",
            "--machine",
            "worker-1",
            "--repo",
            "/srv/alpha",
            "--note",
            "Need DB migration specialist",
            "--mode",
            "steer",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc_lead == 0
    out_lead = json.loads(capsys.readouterr().out)
    assert out_lead["workflow"] == "temp_under_lead"
    assert "worker-1/t9" in out_lead["prompt"]
    assert "planner" in out_lead["prompt"]
    assert "--lead worker-1/t9 --parent worker-1/t9" in out_lead["prompt"]
    assert "Need DB migration specialist" in out_lead["prompt"]

    with pytest.raises(ValueError, match="workflow"):
        build_shepherd_starter_prompt("invalid_workflow")
