"""Tests for optional `folder` organization metadata on Agent Profiles."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.agents import (
    agent_from_dict,
    agent_to_dict,
    agent_to_markdown,
    list_agents,
    load_agent,
    parse_agent_markdown,
    validate_agent_folder,
)
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.shepherd import build_shepherd_system_prompt
from tests._asgi import SyncASGITransport

REPO_ROOT = Path(__file__).resolve().parents[1]
STARTER_AGENTS_DIR = REPO_ROOT / "agents"
HUB_TOKEN = "agent-folder-test-token-1234"


def test_folder_roundtrip_markdown_and_dict() -> None:
    md = """---
slug: qa-bot
name: QA Bot
harness: claude
model: sonnet
role: QA
folder: "  QA & Review  "
---

Run regression tests.
"""
    parsed = parse_agent_markdown(md)
    assert parsed.folder == "QA & Review"

    as_dict = agent_to_dict(parsed)
    assert as_dict["folder"] == "QA & Review"

    from_dict = agent_from_dict(as_dict)
    assert from_dict.folder == "QA & Review"

    rendered = agent_to_markdown(from_dict)
    assert "folder: QA & Review" in rendered
    reparsed = parse_agent_markdown(rendered)
    assert reparsed.folder == "QA & Review"

    # Nested and max-length (48 chars) folders round-trip cleanly
    max_folder = "Engineering/Backend_v2.1 - Core & API"
    assert len(max_folder) <= 48
    exact_48 = "a" * 48
    for valid_folder in (max_folder, exact_48):
        p = agent_from_dict(
            {
                "slug": "nested-agent",
                "harness": "codex",
                "model": "gpt-5.3-codex",
                "role": "Engineer",
                "folder": valid_folder,
            }
        )
        assert p.folder == valid_folder
        assert parse_agent_markdown(agent_to_markdown(p)).folder == valid_folder


def test_empty_folder_omits_frontmatter_and_preserves_starter_profiles() -> None:
    for empty_val in (None, "", "   "):
        p = agent_from_dict(
            {
                "slug": "plain-agent",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
                "folder": empty_val,
            }
        )
        assert p.folder == ""
        assert agent_to_dict(p)["folder"] == ""
        rendered = agent_to_markdown(p)
        assert "folder:" not in rendered
        assert parse_agent_markdown(rendered).folder == ""

    # Existing starter profiles remain 100% backward compatible
    starters = list_agents(search_dirs=[STARTER_AGENTS_DIR])
    assert starters
    for starter in starters:
        assert starter.folder == ""
        assert agent_to_dict(starter)["folder"] == ""
        assert "folder:" not in agent_to_markdown(starter)


@pytest.mark.parametrize(
    "bad_folder",
    [
        "../escape",
        "team/../escape",
        "..",
        "/leading",
        "trailing/",
        "/both/",
        "a" * 49,
        "qa\nbot",
        "qa\tbot",
        "qa\rbot",
        "qa\x00bot",
        "qa\x07bot",
        "qa@review",
        "qa\\review",
        True,
        False,
        123,
        ["QA"],
        {"name": "QA"},
    ],
)
def test_validate_agent_folder_rejects_invalid_values(bad_folder: Any) -> None:
    with pytest.raises(ValueError):
        validate_agent_folder(bad_folder)

    with pytest.raises(ValueError):
        agent_from_dict(
            {
                "slug": "bad-folder",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
                "folder": bad_folder,
            }
        )

    if isinstance(bad_folder, str):
        bad_md = (
            "---\n"
            "slug: bad-folder\n"
            "harness: claude\n"
            "model: sonnet\n"
            "role: Worker\n"
            f"folder: {json.dumps(bad_folder)}\n"
            "---\n"
        )
        with pytest.raises(ValueError):
            parse_agent_markdown(bad_md)


def test_cli_agents_save_folder_persists_in_hub_local_and_survives_reopen(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "hub.db"
    hub_agents_dir = tmp_path / "hub-agents"
    local_agents_dir = tmp_path / "local-agents"
    hub_agents_dir.mkdir(parents=True, exist_ok=True)
    local_agents_dir.mkdir(parents=True, exist_ok=True)

    hub_tok = tmp_path / "hub-token"
    hub_tok.write_text(HUB_TOKEN, encoding="utf-8")

    cfg = TeamConfig(
        hub_url="http://testserver",
        hub_token_file=str(hub_tok),
        agents_dir=str(local_agents_dir),
        teams_dir=str(tmp_path / "teams"),
        db_path=str(db_path),
    )

    app1 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        agents_dir=hub_agents_dir,
        start_scheduler=False,
    )
    transport1 = SyncASGITransport(app1)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport1) as hub1:
            rc = cli.main(
                [
                    "agents",
                    "save",
                    "--slug",
                    "qa-bot",
                    "--harness",
                    "claude",
                    "--model",
                    "sonnet",
                    "--role",
                    "QA",
                    "--folder",
                    "QA & Review",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub1,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["hub_synced"] is True
            assert out["agent"]["slug"] == "qa-bot"
            assert out["agent"]["folder"] == "QA & Review"

            local_file = local_agents_dir / "qa-bot.md"
            assert local_file.is_file()
            assert "folder: QA & Review" in local_file.read_text(encoding="utf-8")
            assert load_agent("qa-bot", search_dirs=[local_agents_dir]).folder == "QA & Review"

            hub_items1 = hub1.list_agents()
            assert len(hub_items1) == 1
            assert hub_items1[0]["slug"] == "qa-bot"
            assert hub_items1[0]["folder"] == "QA & Review"
            assert hub1.get_agent("qa-bot")["folder"] == "QA & Review"
    finally:
        app1.state.store.close()

    # Reopen SQLite hub store / FastAPI app and verify folder persists across GET routes
    app2 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        agents_dir=hub_agents_dir,
        start_scheduler=False,
    )
    transport2 = SyncASGITransport(app2)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport2) as hub2:
            listed = hub2.list_agents()
            assert len(listed) == 1
            assert listed[0]["slug"] == "qa-bot"
            assert listed[0]["folder"] == "QA & Review"

            fetched = hub2.get_agent("qa-bot")
            assert fetched["folder"] == "QA & Review"
            assert "folder: QA & Review" in fetched["markdown"]
    finally:
        app2.state.store.close()


def test_cli_agents_save_folder_override_clear_list_show_and_hub_400(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    local_agents_dir = tmp_path / "local-agents"
    hub_agents_dir = tmp_path / "hub-agents"
    local_agents_dir.mkdir(parents=True, exist_ok=True)
    hub_agents_dir.mkdir(parents=True, exist_ok=True)

    cfg = TeamConfig(
        hub_url="http://testserver",
        agents_dir=str(local_agents_dir),
        teams_dir=str(tmp_path / "teams"),
        db_path=str(tmp_path / "hub.db"),
    )

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        agents_dir=hub_agents_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # 1. --markdown with folder overridden via --folder
            md_with_folder = (
                "---\n"
                "slug: api-dev\n"
                "name: API Dev\n"
                "harness: claude\n"
                "model: sonnet\n"
                "role: Backend\n"
                "folder: Old Folder\n"
                "---\n\n"
                "Build APIs.\n"
            )
            rc1 = cli.main(
                [
                    "agents",
                    "save",
                    "--markdown",
                    md_with_folder,
                    "--folder",
                    "Engineering",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc1 == 0
            out1 = json.loads(capsys.readouterr().out)
            assert out1["agent"]["folder"] == "Engineering"
            assert hub.get_agent("api-dev")["folder"] == "Engineering"

            # 2. --file with --folder "" clears folder and removes folder: line
            src_file = tmp_path / "api-dev.md"
            src_file.write_text(
                (local_agents_dir / "api-dev.md").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            rc2 = cli.main(
                [
                    "agents",
                    "save",
                    "--file",
                    str(src_file),
                    "--folder",
                    "",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc2 == 0
            out2 = json.loads(capsys.readouterr().out)
            assert out2["agent"]["folder"] == ""
            assert "folder:" not in (local_agents_dir / "api-dev.md").read_text(encoding="utf-8")
            assert hub.get_agent("api-dev")["folder"] == ""

            # 3. Save a second agent with folder for list/show verification
            rc3 = cli.main(
                [
                    "agents",
                    "save",
                    "--slug",
                    "sec-bot",
                    "--harness",
                    "codex",
                    "--model",
                    "gpt-5.3-codex",
                    "--role",
                    "Auditor",
                    "--folder",
                    "Security",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc3 == 0
            capsys.readouterr()

            # list text mode shows folder only when non-empty
            assert cli.main(["agents", "list"], cfg=cfg, agent_dirs=[local_agents_dir]) == 0
            list_txt = capsys.readouterr().out
            lines = {line.split("\t")[0]: line for line in list_txt.strip().splitlines()}
            assert "[Security]" in lines["sec-bot"]
            assert "[" not in lines["api-dev"]

            # list --json and show include folder
            assert cli.main(["agents", "list", "--json"], cfg=cfg, agent_dirs=[local_agents_dir]) == 0
            list_json = {item["slug"]: item for item in json.loads(capsys.readouterr().out)}
            assert list_json["sec-bot"]["folder"] == "Security"
            assert list_json["api-dev"]["folder"] == ""

            assert cli.main(["agents", "show", "sec-bot", "--json"], cfg=cfg, agent_dirs=[local_agents_dir]) == 0
            shown = json.loads(capsys.readouterr().out)
            assert shown["folder"] == "Security"

            # 4. PUT /agents/{slug} structured JSON includes folder and rejects invalid folder with 400
            put_ok = hub.save_agent(
                "struct-qa",
                data={
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "QA",
                    "folder": "QA",
                },
            )
            assert put_ok["agent"]["folder"] == "QA"
            assert hub.get_agent("struct-qa")["folder"] == "QA"

        with httpx.Client(
            base_url="http://testserver",
            transport=transport,
            headers={"Authorization": f"Bearer {HUB_TOKEN}"},
        ) as raw:
            bad_put = raw.put(
                "/agents/struct-qa",
                json={
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "QA",
                    "folder": "../escape",
                },
            )
            assert bad_put.status_code == 400
    finally:
        app.state.store.close()


def test_shepherd_playbook_mentions_folder_schema_and_save_recipe() -> None:
    prompt = build_shepherd_system_prompt(TeamConfig())
    assert "folder" in prompt
    assert 'folder: "Engineering"' in prompt
    assert 'folder: "QA"' in prompt
    assert 'team agents save --folder "..."' in prompt
