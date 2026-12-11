"""Tests for general-purpose hive roster importer and CLI sync."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.importer import import_roster
from tests._asgi import SyncASGITransport

HUB_TOKEN = "importer-test-token-9999"


def _build_synthetic_roster(root: Path) -> None:
    agents_dir = root / "hive" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    roster = {
        "version": 1,
        "agents": [
            {
                "id": "god",
                "name": "Michael",
                "description": "Runs the office, sorts requests, and asks you only about critical calls.",
                "project": "hive",
                "cwd": str(root),
                "provider": "claude",
                "model": "claude-opus-5-5",
                "isGod": True,
            },
            {
                "id": "ilsa-mwst6gs9",
                "name": "Ilsa",
                "description": "Game designer for Cloaks. Owns rules/.",
                "project": "cloaks-in-the-dark",
                "cwd": str(root / "projects" / "cloaks-in-the-dark"),
                "goal": "Deliver rules v1.",
                "provider": "claude",
                "model": "claude-opus-5-5",
            },
            {
                "id": "liesel-mwstzu54",
                "name": "Liesel",
                "description": "Writer for Cloaks. Owns writing/.",
                "project": "cloaks-in-the-dark",
                "cwd": str(root / "projects" / "cloaks-in-the-dark"),
                "provider": "antigravity",
                "model": "Gemini 4 Neon (High)",
                "archived": False,
            },
            {
                "id": "art-director-mvls8his",
                "name": "Art Director",
                "description": "Art director for Flatland. Owns art/.",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "art-director-mvls8his"),
                "provider": "antigravity",
                "model": "Gemini 4 Argon (High)",
                "archived": False,
            },
            {
                "id": "warden-mvls8ype",
                "name": "Warden",
                "description": "",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "warden-mvls8ype"),
                "provider": "claude",
                "model": "claude-opus-5-5",
                "archived": False,
            },
            {
                "id": "vera-mwswbbyu",
                "name": "Vera",
                "description": "Visual lead.",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "vera-mwswbbyu"),
                "provider": "antigravity",
                "model": "Gemini 4 Hydrogen (High)",
                "archived": False,
            },
            {
                "id": "null-model-agent-abcd1234",
                "name": "Null Model Agy",
                "description": "Fallback model test.",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "null-model-agent-abcd1234"),
                "provider": "antigravity",
                "model": None,
                "archived": False,
            },
            {
                "id": "pi-scout-efgh5678",
                "name": "Pi Scout",
                "description": "Researcher.",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "pi-scout-efgh5678"),
                "provider": "pi",
                "model": "moonshotai/Kimi-K3",
                "archived": False,
            },
            {
                "id": "very-long-agent-name-exceeding-limit-1234abcd",
                "name": "Long Name",
                "description": "Truncated slug test.",
                "project": "other-proj",
                "cwd": str(root / "projects" / "other-proj"),
                "provider": "codex",
                "model": "gpt-5.3-codex",
                "archived": False,
            },
            {
                "id": "worker-temp-1",
                "name": "Temp Worker",
                "description": "temp",
                "project": "cloaks-in-the-dark",
                "cwd": str(root / "projects" / "cloaks-in-the-dark"),
                "provider": "claude",
                "model": "sonnet",
                "archived": False,
            },
            {
                "id": "retired-editor-zzzz9999",
                "name": "Retired",
                "description": "Old agent.",
                "project": "flatland",
                "cwd": str(root / "worktrees" / "retired"),
                "provider": "claude",
                "model": "sonnet",
                "archived": True,
            },
        ],
    }
    (root / "roster.json").write_text(json.dumps(roster, indent=2), encoding="utf-8")

    # Seed identity.md, handoff.md, memory.md for god (Michael), Warden, and Liesel
    god_dir = agents_dir / "god"
    god_dir.mkdir(parents=True)
    (god_dir / "identity.md").write_text(
        "# Michael (god)\n"
        "- Role: orchestrator (god)\n"
        "- Capabilities: -\n"
        f"- Working directory: {root}\n"
        "- You run the floor and own decomposition, sign-offs, conflicts, and integration.\n"
        "- Monitor the team with fleet.json and registry.json; full command reference in COMMANDS.md.\n",
        encoding="utf-8",
    )
    (god_dir / "handoff.md").write_text(
        "# Handoff: Michael\n\n## FLOOR-1 | Active projects\nState: Cloaks and Flatland active.\n",
        encoding="utf-8",
    )
    (god_dir / "memory.md").write_text(
        "# Memory: Michael\n\n- Escalate only critical calls to the operator.\n",
        encoding="utf-8",
    )

    warden_dir = agents_dir / "warden-mvls8ype"
    warden_dir.mkdir(parents=True)
    (warden_dir / "identity.md").write_text(
        "# Warden (warden-mvls8ype)\n"
        "- Role: Scenario lead for Flatland. Owns canon/rules.md.\n"
        "- Capabilities: rules\n"
        f"- Working directory: {root / 'worktrees' / 'warden-mvls8ype'}\n",
        encoding="utf-8",
    )
    (warden_dir / "handoff.md").write_text(
        "# Handoff: Warden\n\n## FL-1 | Rules outline\nState: Complete.\n",
        encoding="utf-8",
    )
    (warden_dir / "memory.md").write_text(
        "# Memory: Warden\n\n- Keep stress rules lethal.\n",
        encoding="utf-8",
    )

    liesel_dir = agents_dir / "liesel-mwstzu54"
    liesel_dir.mkdir(parents=True)
    (liesel_dir / "handoff.md").write_text(
        "# Handoff: Liesel\n\n## NCL-9 | Backstories\nState: Done.\n",
        encoding="utf-8",
    )
    (liesel_dir / "memory.md").write_text(
        "# Memory: Liesel\n\n- Keep sentences crisp.\n",
        encoding="utf-8",
    )


def test_import_roster_filters_maps_and_groups(tmp_path: Path) -> None:
    _build_synthetic_roster(tmp_path)

    res = import_roster(
        tmp_path,
        projects=["cloaks-in-the-dark", "flatland"],
        default_machine="local",
    )

    agents_by_slug = {a.slug: a for a in res["agents"]}
    assert set(agents_by_slug) == {
        "michael",
        "ilsa",
        "liesel",
        "art-director",
        "warden",
        "vera",
        "null-model-agent",
        "pi-scout",
    }

    michael = agents_by_slug["michael"]
    assert michael.display_name == "Michael"
    assert michael.harness == "claude"
    assert michael.model == "claude-opus-5-5"
    assert michael.role == "Orchestrator"
    assert michael.groups == ["read", "command"]
    assert "Runs the office" in michael.role_definition
    assert "fleet.json" not in michael.role_definition
    assert "COMMANDS.md" not in michael.role_definition
    assert "registry.json" not in michael.role_definition
    assert "hc ls --all --json" in michael.body
    assert "team beads list" in michael.body
    assert "team beads create" in michael.body
    assert "team assign" in michael.body
    assert "team spawn" in michael.body
    assert michael.body.index("team assign") < michael.body.index("team spawn")
    assert "team assign" in michael.custom_instructions
    assert michael.custom_instructions.index("team assign") < michael.custom_instructions.index("team spawn")
    assert "team send" in michael.body
    assert "team ask" in michael.body
    assert "team complete" in michael.body
    assert "team state" in michael.body

    # Provider & model normalization
    assert agents_by_slug["ilsa"].harness == "claude"
    assert agents_by_slug["ilsa"].model == "claude-opus-5-5"
    assert agents_by_slug["ilsa"].body == "Default Goal: Deliver rules v1."

    assert agents_by_slug["liesel"].harness == "agy"
    assert agents_by_slug["liesel"].model == "gemini-4-neon-high"

    assert agents_by_slug["art-director"].harness == "agy"
    assert agents_by_slug["art-director"].model == "gemini-4-argon-high"

    assert agents_by_slug["vera"].harness == "agy"
    assert agents_by_slug["vera"].model == "gemini-4-hydrogen-high"

    assert agents_by_slug["null-model-agent"].harness == "agy"
    assert agents_by_slug["null-model-agent"].model == "gemini-4-neon-high"

    assert agents_by_slug["pi-scout"].harness == "pi"
    assert agents_by_slug["pi-scout"].model == "moonshotai/Kimi-K3"

    # identity.md role fallback when roster.json description is empty
    assert "Scenario lead for Flatland" in agents_by_slug["warden"].role_definition

    # Team presets per project
    teams_by_slug = {t.slug: t for t in res["teams"]}
    assert set(teams_by_slug) == {"cloaks-in-the-dark", "flatland"}

    cloaks = teams_by_slug["cloaks-in-the-dark"]
    assert cloaks.name == "Cloaks In The Dark"
    assert cloaks.project == "cloaks-in-the-dark"
    assert cloaks.repo == str(tmp_path / "projects" / "cloaks-in-the-dark")
    assert cloaks.default_machine == "local"
    assert cloaks.launch_mode == "team"
    assert cloaks.lead == "michael"
    assert [m.agent for m in cloaks.members] == ["michael", "ilsa", "liesel"]
    assert cloaks.members[0].role == "Orchestrator"
    assert all(m.auto_spawn is True for m in cloaks.members)

    flatland = teams_by_slug["flatland"]
    assert flatland.project == "flatland"
    assert flatland.repo == ""  # worktree paths ignored
    assert flatland.launch_mode == "team"
    assert flatland.lead == "michael"
    assert flatland.members[0].agent == "michael"
    assert all(m.auto_spawn is True for m in flatland.members)

    # Agent states are global-scoped role memory only (no handoff_md)
    states_by_key = {(s["scope"], s["agent"]): s for s in res["agent_states"]}
    assert all("handoff_md" not in s for s in res["agent_states"])
    assert "Escalate only critical calls" in states_by_key[("global", "michael")]["memory_md"]
    assert "Keep stress rules lethal" in states_by_key[("global", "warden")]["memory_md"]

    # Truncated slug + codex provider check when importing all non-hive projects
    res_all = import_roster(tmp_path, projects=None, default_machine="local")
    all_slugs = {a.slug for a in res_all["agents"]}
    assert any(len(s) <= 32 and s.startswith("very-long-agent-name") for s in all_slugs)
    codex_agent = next(a for a in res_all["agents"] if a.harness == "codex")
    assert codex_agent.model == "gpt-5.3-codex"


def test_cli_import_roster_sync_hub(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src_dir = tmp_path / "roster_src"
    _build_synthetic_roster(src_dir)

    hub_agents_dir = tmp_path / "hub_agents"
    hub_teams_dir = tmp_path / "hub_teams"
    local_agents_dir = tmp_path / "local_agents"
    local_teams_dir = tmp_path / "local_teams"

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        agents_dir=str(local_agents_dir),
        teams_dir=str(local_teams_dir),
    )

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=hub_agents_dir,
        teams_dir=hub_teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            rc = cli.main(
                [
                    "import-roster",
                    str(src_dir),
                    "--projects",
                    "cloaks-in-the-dark,flatland",
                    "--machine",
                    "local",
                    "--sync-hub",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["synced_hub"] is True
            assert set(out["pushed_teams"]) == {"cloaks-in-the-dark", "flatland"}
            assert "michael" in out["pushed_agents"]
            assert "ilsa" in out["pushed_agents"]
            assert "warden" in out["pushed_agents"]

            # Hub + local directories synced
            assert (local_agents_dir / "michael.md").is_file()
            assert (local_agents_dir / "liesel.md").is_file()
            assert (local_teams_dir / "cloaks-in-the-dark.yaml").is_file()
            assert (local_teams_dir / "flatland.yaml").is_file()

            # Hub agent_state populated (global role memory only, no handoff_md)
            michael_state = hub.get_agent_state("michael", project="global")
            assert "handoff_md" not in michael_state
            assert "Escalate only critical calls" in michael_state["memory_md"]
            warden_state = hub.get_agent_state("warden", project="global")
            assert "Keep stress rules lethal" in warden_state["memory_md"]

            # Hub teams queryable by ?project=
            cloaks_teams = hub.list_teams(project="cloaks-in-the-dark")
            assert [t["slug"] for t in cloaks_teams] == ["cloaks-in-the-dark"]

            # Re-running import-roster does not clobber existing hub state (even when disk files are non-empty)
            hub.update_agent_state(
                "ilsa",
                project="global",
                memory_md="# Memory: ilsa\n\n- Keep existing memory.\n",
            )
            hub.update_agent_state(
                "liesel",
                project="global",
                memory_md="# Memory: liesel\n\n- Edited memory in hub.\n",
            )
            rc_reimport = cli.main(
                [
                    "import-roster",
                    str(src_dir),
                    "--projects",
                    "cloaks-in-the-dark",
                    "--machine",
                    "local",
                    "--sync-hub",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_reimport == 0
            reimport_out = json.loads(capsys.readouterr().out)
            assert {"scope": "global", "agent": "ilsa"} not in reimport_out["pushed_states"]
            assert {"scope": "global", "agent": "liesel"} not in reimport_out["pushed_states"]
            ilsa_state = hub.get_agent_state("ilsa", project="global")
            assert "Keep existing memory." in ilsa_state["memory_md"]
            liesel_state = hub.get_agent_state("liesel", project="global")
            assert "Edited memory in hub." in liesel_state["memory_md"]
    finally:
        app.state.store.close()


@pytest.mark.parametrize("bad_id", ["../../etc", "/tmp/evil", "..", ".", "", "foo/bar", "foo\\bar", "a..b"])
def test_import_roster_rejects_path_traversal_ids(tmp_path: Path, bad_id: str) -> None:
    roster = {
        "version": 1,
        "agents": [
            {
                "id": bad_id,
                "name": "Evil",
                "description": "Path traversal attempt",
                "project": "flatland",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
    }
    (tmp_path / "roster.json").write_text(json.dumps(roster), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid_agent_id"):
        import_roster(tmp_path)


def test_import_roster_without_orchestrator_and_slug_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _build_synthetic_roster(tmp_path)

    # include_orchestrator=False preserves non-orchestrator behavior
    res_no_orch = import_roster(
        tmp_path,
        projects=["cloaks-in-the-dark", "flatland"],
        default_machine="local",
        include_orchestrator=False,
    )
    assert "michael" not in {a.slug for a in res_no_orch["agents"]}
    assert {"id": "god", "reason": "god"} in res_no_orch["skipped"]
    teams_no_orch = {t.slug: t for t in res_no_orch["teams"]}
    assert teams_no_orch["cloaks-in-the-dark"].lead == "ilsa"
    assert [m.agent for m in teams_no_orch["cloaks-in-the-dark"].members] == ["ilsa", "liesel"]
    assert teams_no_orch["flatland"].lead == "warden"
    assert ("global", "michael") not in {(s["scope"], s["agent"]) for s in res_no_orch["agent_states"]}

    # CLI --no-orchestrator flag passes include_orchestrator=False
    cfg = TeamConfig(
        agents_dir=str(tmp_path / "out_agents"),
        teams_dir=str(tmp_path / "out_teams"),
    )
    rc = cli.main(
        [
            "import-roster",
            str(tmp_path),
            "--projects",
            "cloaks-in-the-dark",
            "--no-orchestrator",
            "--json",
        ],
        cfg=cfg,
    )
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["agents"] == ["ilsa", "liesel"]

    # Colliding orchestrator name falls back to 'orchestrator'
    collision_dir = tmp_path / "collision"
    collision_dir.mkdir()
    collision_roster = {
        "version": 1,
        "agents": [
            {
                "id": "michael-abcd1234",
                "name": "Michael Worker",
                "description": "Project specialist.",
                "project": "cloaks-in-the-dark",
                "provider": "claude",
                "model": "sonnet",
            },
            {
                "id": "god",
                "name": "Michael",
                "description": "Floor lead.",
                "project": "hive",
                "provider": "claude",
                "model": "sonnet",
                "isGod": True,
            },
        ],
    }
    (collision_dir / "roster.json").write_text(json.dumps(collision_roster), encoding="utf-8")
    res_col = import_roster(collision_dir, projects=["cloaks-in-the-dark"])
    col_slugs = {a.slug for a in res_col["agents"]}
    assert col_slugs == {"michael", "orchestrator"}
    assert res_col["teams"][0].lead == "orchestrator"
    assert [m.agent for m in res_col["teams"][0].members] == ["orchestrator", "michael"]


def test_import_roster_scrubs_legacy_ipc_and_preserves_domain_lessons(tmp_path: Path) -> None:
    _build_synthetic_roster(tmp_path)
    god_dir = tmp_path / "hive" / "agents" / "god"
    (god_dir / "memory.md").write_text(
        "# Memory - Michael\n\n"
        "- Project at hive/projects/cloaks-in-the-dark; ROLES.md rule 22 caps player text at FK 12.\n"
        '- Hive message files: write JSON to agents/god/outbox/<name>.json with keys to, from "god".\n'
        "- Hire results: hire-requests/.done/<file>.json gains agentId within ~10s.\n"
        "- Spawn queue: write to spawn-requests/<name>.json to launch agents.\n"
        '- Hire request file: hire-requests/<name>.json with {spec "munder-difflin/hire@1"}.\n'
        "- tasks.json cards: done cards carry status, completedAt, doneAt, result.\n"
        "- Check agents/<id>/inbox for unread files before assuming a reply was ignored.\n"
        "- Monitor fleet.json and registry.json; see COMMANDS.md.\n"
        "- Cloaks Playtest Edition PDFs live in layout/build/ and build.sh needs the sandbox off.\n",
        encoding="utf-8",
    )
    (god_dir / "handoff.md").write_text(
        "# Handoff: Michael\n\n"
        "## NCL-53 | Cloaks prose review\n"
        "State: PAUSED for shutdown. Lotte drafts in production/prose-review/drafts/.\n"
        "Next: Resume batch 1 and rebuild PDFs with layout/build.sh.\n"
        "Files: projects/cloaks-in-the-dark/production/prose-review/\n"
        "Open: agents/jim-mvo5ed5p is a leftover folder, not in registry.json.\n",
        encoding="utf-8",
    )
    liesel_dir = tmp_path / "hive" / "agents" / "liesel-mwstzu54"
    (liesel_dir / "memory.md").write_text(
        "# Memory: Liesel\n\n"
        "- Never write into another agent's folder; coordinate via `outbox/` JSON messages.\n"
        "- Move handled messages to `inbox/.done/`.\n"
        "- Keep Cold War dossiers concrete and concise.\n",
        encoding="utf-8",
    )

    res = import_roster(tmp_path, projects=["cloaks-in-the-dark"], default_machine="local")
    states = {(s["scope"], s["agent"]): s for s in res["agent_states"]}

    michael_mem = states[("global", "michael")]["memory_md"]
    for forbidden in (
        "agents/god/outbox",
        "agents/<id>/inbox",
        "hire-requests/",
        "spawn-requests/",
        "tasks.json cards:",
        "munder-difflin/hire",
        "fleet.json",
        "registry.json",
        "COMMANDS.md",
    ):
        assert forbidden not in michael_mem
    assert "ROLES.md rule 22 caps player text at FK 12" in michael_mem
    assert "build.sh needs the sandbox off" in michael_mem

    liesel_mem = states[("global", "liesel")]["memory_md"]
    assert "outbox/" not in liesel_mem
    assert "inbox/.done/" not in liesel_mem
    assert "Keep Cold War dossiers concrete and concise." in liesel_mem
    assert all("handoff_md" not in st for st in res["agent_states"])


def test_import_roster_relativizes_project_and_claude_paths(tmp_path: Path) -> None:
    proj_root = "/Users/alice/workspace/hive/projects/cloaks-in-the-dark"
    roster = {
        "version": 1,
        "agents": [
            {
                "id": "lotte-abc12345",
                "name": "Lotte",
                "description": f"Prose editor for {proj_root}/editorial/LOG.md",
                "goal": (
                    f"Read {proj_root}/ROLES.md and {proj_root}/DESIGN.md. "
                    "Load skills from /Users/alice/.claude/plugins/cache/skills/."
                ),
                "project": "cloaks-in-the-dark",
                "provider": "antigravity",
                "model": "gemini-4-neon-high",
                "cwd": proj_root,
            }
        ],
    }
    (tmp_path / "roster.json").write_text(json.dumps(roster), encoding="utf-8")
    result = import_roster(tmp_path, include_orchestrator=False)
    lotte = result["agents"][0]
    assert "/Users/alice/" not in lotte.body
    assert "/Users/alice/" not in lotte.role_definition
    assert "./ROLES.md" in lotte.body
    assert "./DESIGN.md" in lotte.body
    assert "~/.claude/plugins/cache/skills/" in lotte.body
    assert "./editorial/LOG.md" in lotte.role_definition


def test_import_roster_colliding_project_prefixes_and_local_only_reporting(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj_exact = "super-long-project-name-prefix-0"  # 32 chars
    proj_alpha = "super-long-project-name-prefix-0-alpha"
    proj_beta = "super-long-project-name-prefix-0-beta"

    agents_dir = tmp_path / "src" / "hive" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    roster = {
        "version": 1,
        "agents": [
            {
                "id": "alpha-lead-1111aaaa",
                "name": "Alpha Lead",
                "description": "Lead for alpha.",
                "project": proj_alpha,
                "provider": "claude",
                "model": "sonnet",
            },
            {
                "id": "beta-lead-2222bbbb",
                "name": "Beta Lead",
                "description": "Lead for beta.",
                "project": proj_beta,
                "provider": "claude",
                "model": "sonnet",
            },
            {
                "id": "exact-lead-3333cccc",
                "name": "Exact Lead",
                "description": "Lead for exact.",
                "project": proj_exact,
                "provider": "claude",
                "model": "sonnet",
            },
        ],
    }
    (tmp_path / "src" / "roster.json").write_text(json.dumps(roster), encoding="utf-8")
    # Give only alpha-lead a non-empty memory so state counts are distinguishable (handoff.md is ignored)
    (agents_dir / "alpha-lead-1111aaaa").mkdir(parents=True)
    (agents_dir / "alpha-lead-1111aaaa" / "handoff.md").write_text(
        "# Handoff: Alpha\n\n## A-1 | Init\nState: Pending.\n",
        encoding="utf-8",
    )
    (agents_dir / "alpha-lead-1111aaaa" / "memory.md").write_text(
        "# Memory: Alpha\n\n- Keep builds reproducible.\n",
        encoding="utf-8",
    )

    # 1. Batch import produces deterministic distinct team slugs <= 32 chars
    batch = import_roster(tmp_path / "src", include_orchestrator=False)
    teams_by_proj = {t.project: t for t in batch["teams"]}
    assert set(teams_by_proj) == {proj_exact, proj_alpha, proj_beta}
    slugs = [t.slug for t in batch["teams"]]
    assert len(set(slugs)) == 3
    assert all(len(s) <= 32 for s in slugs)

    # 2. Local-only CLI import reports agent_states=0 and explicit pending state counts
    local_agents = tmp_path / "local_agents"
    local_teams = tmp_path / "local_teams"
    cfg_batch = TeamConfig(agents_dir=str(local_agents), teams_dir=str(local_teams))
    rc_local = cli.main(
        [
            "import-roster",
            str(tmp_path / "src"),
            "--projects",
            f"{proj_alpha},{proj_beta}",
            "--no-orchestrator",
            "--json",
        ],
        cfg=cfg_batch,
    )
    assert rc_local == 0
    local_out = json.loads(capsys.readouterr().out)
    assert local_out["synced_hub"] is False
    assert local_out["states_persisted"] is False
    assert local_out["agent_states"] == 0
    assert local_out["pending_agent_states"] == 1
    assert local_out["pending_states"] == [{"scope": "global", "agent": "alpha-lead"}]
    assert len(local_out["teams"]) == 2
    assert len(set(local_out["teams"])) == 2

    # 3. Cross-run collision against existing team (different project) fails BEFORE any writes
    iso_agents = tmp_path / "iso_agents"
    iso_teams = tmp_path / "iso_teams"
    hub_agents = tmp_path / "hub_agents"
    hub_teams = tmp_path / "hub_teams"
    cfg_iso = TeamConfig(agents_dir=str(iso_agents), teams_dir=str(iso_teams))

    # First import alpha locally -> writes super-long-project-name-prefix-0.yaml
    assert (
        cli.main(
            [
                "import-roster",
                str(tmp_path / "src"),
                "--projects",
                proj_alpha,
                "--no-orchestrator",
                "--json",
            ],
            cfg=cfg_iso,
        )
        == 0
    )
    capsys.readouterr()

    # Now try importing ONLY beta locally -> collides on super-long-project-name-prefix-0 before any write
    rc_col_local = cli.main(
        [
            "import-roster",
            str(tmp_path / "src"),
            "--projects",
            proj_beta,
            "--no-orchestrator",
            "--json",
        ],
        cfg=cfg_iso,
    )
    assert rc_col_local == 1
    col_local_out = json.loads(capsys.readouterr().out)
    assert col_local_out["error"] == "slug_collision"
    assert not (iso_agents / "beta-lead.md").exists()

    # Same cross-run collision check with --sync-hub fails BEFORE any hub or local write
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=hub_agents,
        teams_dir=hub_teams,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            assert (
                cli.main(
                    [
                        "import-roster",
                        str(tmp_path / "src"),
                        "--projects",
                        proj_alpha,
                        "--no-orchestrator",
                        "--sync-hub",
                        "--json",
                    ],
                    cfg=TeamConfig(
                        agents_dir=str(tmp_path / "sync_agents"),
                        teams_dir=str(tmp_path / "sync_teams"),
                    ),
                    hub_client=hub,
                )
                == 0
            )
            capsys.readouterr()

            rc_col_hub = cli.main(
                [
                    "import-roster",
                    str(tmp_path / "src"),
                    "--projects",
                    proj_beta,
                    "--no-orchestrator",
                    "--sync-hub",
                    "--json",
                ],
                cfg=TeamConfig(
                    agents_dir=str(tmp_path / "sync_agents"),
                    teams_dir=str(tmp_path / "sync_teams"),
                ),
                hub_client=hub,
            )
            assert rc_col_hub == 1
            col_hub_out = json.loads(capsys.readouterr().out)
            assert col_hub_out["error"] == "slug_collision"
            assert [a["slug"] for a in hub.list_agents()] == ["alpha-lead"]
            assert [t["project"] for t in hub.list_teams()] == [proj_alpha]
            assert not (tmp_path / "sync_agents" / "beta-lead.md").exists()
    finally:
        app.state.store.close()
