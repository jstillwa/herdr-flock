"""Tests for saved team presets, validation, precedence, and roster prompt formatting."""

from __future__ import annotations

from pathlib import Path

import pytest

from herdr_team.agents import list_agents
from herdr_team.teams import (
    TeamMember,
    TeamPreset,
    format_team_roster_prompt,
    list_teams,
    load_team,
    parse_team_yaml,
    save_team,
    team_from_dict,
    team_to_dict,
    validate_team_preset,
    validate_team_title,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
STARTER_TEAMS_DIR = REPO_ROOT / "teams"
STARTER_AGENTS_DIR = REPO_ROOT / "agents"


def test_starter_team_presets_parse_cleanly() -> None:
    presets = list_teams(search_dirs=[STARTER_TEAMS_DIR])
    assert [p.slug for p in presets] == ["coding", "review"]

    coding = load_team("coding", search_dirs=[STARTER_TEAMS_DIR])
    assert coding.slug == "coding"
    assert coding.name == "Coding Team"
    assert coding.launch_mode == "lead"
    assert coding.lead == "planner"
    assert coding.default_machine == "local"
    assert [m.agent for m in coding.members] == ["planner", "coder", "reviewer"]
    assert coding.members[0].auto_spawn is True
    assert coding.members[1].auto_spawn is False
    assert coding.tags == ["engineering", "full-cycle"]

    review = load_team("review", search_dirs=[STARTER_TEAMS_DIR])
    assert review.slug == "review"
    assert review.launch_mode == "lead"
    assert review.lead == "reviewer"
    assert [m.agent for m in review.members] == ["reviewer", "planner"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        # Invalid slug (uppercase)
        {
            "slug": "BadSlug",
            "name": "Bad",
            "launch_mode": "lead",
            "members": [{"agent": "coder"}],
        },
        # Invalid slug (underscore)
        {
            "slug": "bad_slug",
            "name": "Bad",
            "launch_mode": "lead",
            "members": [{"agent": "coder"}],
        },
        # Invalid slug (>32 chars)
        {
            "slug": "a" * 33,
            "name": "Bad",
            "launch_mode": "lead",
            "members": [{"agent": "coder"}],
        },
        # Empty name
        {
            "slug": "valid-slug",
            "name": "   ",
            "launch_mode": "lead",
            "members": [{"agent": "coder"}],
        },
        # Invalid launch_mode
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "parallel",
            "members": [{"agent": "coder"}],
        },
        # Empty members
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "lead",
            "members": [],
        },
        # Missing members
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "fanout",
        },
        # Invalid count (0)
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "fanout",
            "members": [{"agent": "coder", "count": 0}],
        },
        # Invalid count (-2)
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "fanout",
            "members": [{"agent": "coder", "count": -2}],
        },
        # Invalid count (bool)
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "fanout",
            "members": [{"agent": "coder", "count": True}],
        },
        # Invalid count (string)
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "fanout",
            "members": [{"agent": "coder", "count": "2"}],
        },
        # Invalid member agent slug
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "lead",
            "members": [{"agent": "Bad_Agent"}],
        },
        # Invalid lead slug
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "lead",
            "lead": "BadLead",
            "members": [{"agent": "coder"}],
        },
        # Non-bool auto_spawn
        {
            "slug": "valid-slug",
            "name": "Valid",
            "launch_mode": "lead",
            "members": [{"agent": "coder", "auto_spawn": "yes"}],
        },
    ],
)
def test_team_validation_rejects_invalid_inputs(bad_payload: dict) -> None:
    with pytest.raises(ValueError):
        team_from_dict(bad_payload)


def test_validate_team_preset_direct() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        validate_team_preset(TeamPreset(slug="ok-slug", name="OK", members=[]))
    with pytest.raises(ValueError, match="launch_mode"):
        validate_team_preset(
            TeamPreset(
                slug="ok-slug",
                name="OK",
                launch_mode="swarm",
                members=[TeamMember(agent="coder", count=1)],
            )
        )
    with pytest.raises(ValueError, match="count"):
        validate_team_preset(
            TeamPreset(
                slug="ok-slug",
                name="OK",
                launch_mode="fanout",
                members=[TeamMember(agent="coder", count=0)],
            )
        )


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    preset = TeamPreset(
        slug="bug-squash",
        name="Bug Squash Squad",
        description="Fast parallel bug triage and fix team.",
        when_to_use="Use for high-priority bug bursts.",
        default_machine="dev-host-1",
        launch_mode="fanout",
        lead="planner",
        members=[
            TeamMember(
                agent="coder",
                role="Fixer",
                count=2,
                auto_spawn=True,
                machine="dev-host-1",
                prompt="Write a regression test before fixing.",
            ),
            TeamMember(
                agent="reviewer",
                role="Auditor",
                count=1,
                auto_spawn=False,
            ),
        ],
        tags=["bugs", "fast"],
    )

    out_path = save_team(preset, tmp_path)
    assert out_path == tmp_path / "bug-squash.yaml"
    assert out_path.is_file()

    reloaded = load_team("bug-squash", search_dirs=[tmp_path])
    assert team_to_dict(reloaded) == team_to_dict(preset)

    reparsed = parse_team_yaml(out_path.read_text(encoding="utf-8"))
    assert reparsed.slug == "bug-squash"
    assert reparsed.launch_mode == "fanout"
    assert len(reparsed.members) == 2
    assert reparsed.members[0].count == 2
    assert reparsed.members[0].auto_spawn is True
    assert reparsed.members[0].prompt == "Write a regression test before fixing."


def test_project_over_global_precedence(tmp_path: Path) -> None:
    project_dir = tmp_path / "project_teams"
    global_dir = tmp_path / "global_teams"
    project_dir.mkdir()
    global_dir.mkdir()

    save_team(
        TeamPreset(
            slug="coding",
            name="Project Coding Team",
            launch_mode="fanout",
            members=[TeamMember(agent="coder", role="Project Coder", count=2, auto_spawn=True)],
        ),
        project_dir,
    )
    save_team(
        TeamPreset(
            slug="coding",
            name="Global Coding Team",
            launch_mode="lead",
            lead="planner",
            members=[TeamMember(agent="planner", role="Lead", count=1)],
        ),
        global_dir,
    )
    save_team(
        TeamPreset(
            slug="ops",
            name="Global Ops Team",
            launch_mode="lead",
            members=[TeamMember(agent="planner", role="Lead", count=1)],
        ),
        global_dir,
    )

    loaded = load_team("coding", search_dirs=[project_dir, global_dir])
    assert loaded.name == "Project Coding Team"
    assert loaded.launch_mode == "fanout"

    listed = list_teams(search_dirs=[project_dir, global_dir])
    assert [t.slug for t in listed] == ["coding", "ops"]
    by_slug = {t.slug: t for t in listed}
    assert by_slug["coding"].name == "Project Coding Team"
    assert by_slug["ops"].name == "Global Ops Team"


def test_format_team_roster_prompt_includes_when_to_use_and_groups() -> None:
    preset = load_team("coding", search_dirs=[STARTER_TEAMS_DIR])
    agents = {p.slug: p for p in list_agents(search_dirs=[STARTER_AGENTS_DIR])}

    roster = format_team_roster_prompt(preset, agents)
    assert "Team Preset: Coding Team (coding)" in roster
    assert "Launch Mode: lead" in roster
    assert "Lead agent: planner" in roster
    assert "- planner (role: Lead, count: 1" in roster
    assert "- coder (role: Implementer, count: 1" in roster
    assert "- reviewer (role: Reviewer, count: 1" in roster

    # Member when_to_use and groups (including fileRegex restrictions) must appear
    assert agents["planner"].when_to_use in roster
    assert agents["coder"].when_to_use in roster
    assert agents["reviewer"].when_to_use in roster
    assert "Tool and file restrictions" in roster
    assert "fileRegex=\\.(md|yaml|yml|json)$" in roster
    assert "fileRegex=(\\.md$|tests/.*)" in roster
    assert "member_prompt: Implement the assigned task cleanly" in roster


def test_team_project_and_repo_roundtrip_validation_and_prompt(tmp_path: Path) -> None:
    preset = TeamPreset(
        slug="alpha-squad",
        name="Alpha Squad",
        description="Project-scoped squad.",
        project="alpha-project",
        repo="/srv/repos/alpha",
        default_machine="local",
        launch_mode="lead",
        lead="planner",
        members=[TeamMember(agent="planner", role="Lead", count=1, auto_spawn=True)],
        tags=["alpha"],
    )
    out = save_team(preset, tmp_path)
    reloaded = load_team("alpha-squad", search_dirs=[tmp_path])
    assert reloaded.project == "alpha-project"
    assert reloaded.repo == "/srv/repos/alpha"
    assert team_to_dict(reloaded) == team_to_dict(preset)

    agents = {p.slug: p for p in list_agents(search_dirs=[STARTER_AGENTS_DIR])}
    roster = format_team_roster_prompt(reloaded, agents)
    assert "Project: alpha-project" in roster
    assert "Repo: /srv/repos/alpha" in roster

    # Invalid project slugs rejected
    for bad_proj in ("Bad_Project", "bad/proj", "a" * 65):
        with pytest.raises(ValueError, match="project"):
            team_from_dict(
                {
                    "slug": "ok-team",
                    "name": "OK",
                    "project": bad_proj,
                    "members": [{"agent": "coder"}],
                }
            )
        with pytest.raises(ValueError, match="project"):
            validate_team_preset(
                TeamPreset(
                    slug="ok-team",
                    name="OK",
                    project=bad_proj,
                    members=[TeamMember(agent="coder")],
                )
            )
    assert out.is_file()


def test_team_launch_mode_roundtrip_and_roster_prompt(tmp_path: Path) -> None:
    preset = TeamPreset(
        slug="floor-team",
        name="Floor Team",
        project="cloaks-in-the-dark",
        default_machine="local",
        launch_mode="team",
        lead="planner",
        members=[
            TeamMember(agent="planner", role="Lead", count=1, auto_spawn=True),
            TeamMember(agent="coder", role="Builder", count=1, auto_spawn=True),
        ],
    )
    save_team(preset, tmp_path)
    reloaded = load_team("floor-team", search_dirs=[tmp_path])
    assert reloaded.launch_mode == "team"

    agents = {p.slug: p for p in list_agents(search_dirs=[STARTER_AGENTS_DIR])}
    roster = format_team_roster_prompt(reloaded, agents)
    assert "Launch Mode: team" in roster
    assert "Floor Mode:" in roster


def test_validate_team_title_bounds_and_ascii() -> None:
    assert validate_team_title("  Auth Refactor  ") == "Auth Refactor"
    assert validate_team_title("A") == "A"
    assert validate_team_title("x" * 60) == "x" * 60
    assert validate_team_title("Team #1 - QA/Ops!") == "Team #1 - QA/Ops!"

    for bad in ("", "   ", "x" * 61, "Team\nLine", "Team\tTab", "Cafe \u00e9", "Team \U0001f680"):
        with pytest.raises(ValueError, match="1-60 printable ASCII"):
            validate_team_title(bad)
