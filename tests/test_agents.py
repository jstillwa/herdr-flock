"""Tests for agent markdown parsing, Roo Code fields, .roomodes roundtrip, and precedence."""

from __future__ import annotations

from pathlib import Path

import pytest

from herdr_team.agents import (
    AgentProfile,
    agent_from_dict,
    agent_to_dict,
    agent_to_markdown,
    build_system_prompt,
    delete_agent,
    export_roomodes_yaml,
    format_groups_summary,
    list_agents,
    load_agent,
    parse_agent_markdown,
    parse_roomodes_yaml,
    save_agent,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
STARTER_AGENTS_DIR = REPO_ROOT / "agents"


def test_starter_profiles_parse_cleanly() -> None:
    profiles = list_agents(search_dirs=[STARTER_AGENTS_DIR])
    slugs = [p.slug for p in profiles]
    assert slugs == ["coder", "orchestrator", "planner", "reviewer"]

    coder = load_agent("coder", search_dirs=[STARTER_AGENTS_DIR])
    assert coder.slug == "coder"
    assert coder.name == "coder"
    assert coder.display_name == "Implementer Coder"
    assert coder.harness == "claude"
    assert coder.model == "sonnet"
    assert coder.role == "Implementer"
    assert coder.groups == ["read", "edit", "command"]
    assert coder.when_to_use
    assert coder.role_definition
    assert coder.custom_instructions
    assert "team beads show $TEAM_BEAD_ID" in coder.body
    assert "team beads comment $TEAM_BEAD_ID" in coder.body

    orchestrator = load_agent("orchestrator", search_dirs=[STARTER_AGENTS_DIR])
    assert orchestrator.slug == "orchestrator"
    assert orchestrator.display_name == "Floor Orchestrator"
    assert orchestrator.harness == "claude"
    assert orchestrator.model == "sonnet"
    assert orchestrator.role == "Orchestrator"
    assert orchestrator.default_machine == "local"
    assert orchestrator.groups == ["read", "command"]
    assert orchestrator.when_to_use
    assert orchestrator.role_definition
    assert orchestrator.custom_instructions
    assert "team beads list" in orchestrator.body
    assert "team beads create" in orchestrator.body
    assert "team spawn" in orchestrator.body
    assert "team ask" in orchestrator.body
    assert "team state" in orchestrator.body

    planner = load_agent("planner", search_dirs=[STARTER_AGENTS_DIR])
    assert planner.harness == "claude"
    assert planner.role == "Lead"
    assert "team beads show $TEAM_BEAD_ID" in planner.body
    assert any(isinstance(g, list) and g[0] == "edit" and "fileRegex" in g[1] for g in planner.groups)

    reviewer = load_agent("reviewer", search_dirs=[STARTER_AGENTS_DIR])
    assert reviewer.harness == "codex"
    assert reviewer.role == "Reviewer"
    assert reviewer.max_hops == 12
    assert "team beads comment $TEAM_BEAD_ID" in reviewer.body
    assert any(isinstance(g, list) and g[0] == "edit" and "fileRegex" in g[1] for g in reviewer.groups)


def test_legacy_minimal_spec_section_5_format_parses() -> None:
    legacy_md = """---
name: legacy-coder
harness: pi
model: claude-sonnet-4-5
role: Implementer
default_machine: dev-host-1
keep_worktree: always
max_hops: 10
policy: none
extra_args:
  - --no-tools
---

Work cleanly inside a single worktree.
"""
    profile = parse_agent_markdown(legacy_md, source_path="legacy-coder.md")
    assert profile.slug == "legacy-coder"
    assert profile.name == "legacy-coder"
    assert profile.display_name == "legacy-coder"
    assert profile.harness == "pi"
    assert profile.model == "claude-sonnet-4-5"
    assert profile.role == "Implementer"
    assert profile.default_machine == "dev-host-1"
    assert profile.keep_worktree == "always"
    assert profile.max_hops == 10
    assert profile.extra_args == ["--no-tools"]
    assert profile.groups == []
    assert profile.body == "Work cleanly inside a single worktree."


def test_roo_code_camel_and_snake_fields_and_prompt_builder() -> None:
    camel_md = """---
slug: docs-editor
name: Documentation Editor
harness: claude
model: sonnet
role: Docs
description: Maintains markdown docs safely.
roleDefinition: You are a careful technical writer.
whenToUse: Delegate README and spec updates to this mode.
groups:
  - read
  - - edit
    - fileRegex: "\\\\.md$"
      description: Markdown files only
  - mcp
customInstructions: Keep all prose strictly ASCII.
---

Inspect existing docs before making changes.
"""
    profile = parse_agent_markdown(camel_md)
    assert profile.slug == "docs-editor"
    assert profile.name == "docs-editor"
    assert profile.display_name == "Documentation Editor"
    assert profile.description == "Maintains markdown docs safely."
    assert profile.role_definition == "You are a careful technical writer."
    assert profile.when_to_use == "Delegate README and spec updates to this mode."
    assert profile.groups == [
        "read",
        ["edit", {"fileRegex": "\\.md$", "description": "Markdown files only"}],
        "mcp",
    ]
    assert profile.custom_instructions == "Keep all prose strictly ASCII."

    prompt = build_system_prompt(
        profile,
        env_header="Runtime Context:\nTEAM_BEAD_ID=bd-42",
        extra_sections=["Extra Section: Check links."],
    )
    assert "You are a careful technical writer." in prompt
    assert "Inspect existing docs before making changes." in prompt
    assert "Keep all prose strictly ASCII." in prompt
    assert "fileRegex=\\.md$" in prompt
    assert "Markdown files only" in prompt
    assert "Extra Section: Check links." in prompt
    assert "TEAM_BEAD_ID=bd-42" in prompt

    # Verify ordering of sections in build_system_prompt
    idx_role = prompt.index("You are a careful technical writer.")
    idx_body = prompt.index("Inspect existing docs before making changes.")
    idx_inst = prompt.index("Keep all prose strictly ASCII.")
    idx_groups = prompt.index("Tool and file restrictions")
    idx_extra = prompt.index("Extra Section: Check links.")
    idx_env = prompt.index("TEAM_BEAD_ID=bd-42")
    assert idx_role < idx_body < idx_inst < idx_groups < idx_extra < idx_env

    # Empty groups summary returns empty string
    assert format_groups_summary([]) == ""


@pytest.mark.parametrize(
    "bad_frontmatter",
    [
        # Invalid regex
        """---
slug: bad-regex
name: Bad Regex
harness: claude
model: sonnet
role: Coder
groups:
  - - edit
    - fileRegex: "[unclosed"
      description: broken
---
""",
        # Empty fileRegex
        """---
slug: empty-regex
name: Empty Regex
harness: claude
model: sonnet
role: Coder
groups:
  - - edit
    - fileRegex: ""
---
""",
        # Invalid group name
        """---
slug: bad-group
name: Bad Group
harness: claude
model: sonnet
role: Coder
groups:
  - browser
---
""",
        # Invalid group entry shape
        """---
slug: bad-group-shape
name: Bad Shape
harness: claude
model: sonnet
role: Coder
groups:
  - edit: true
---
""",
        # Invalid nested group options type
        """---
slug: bad-group-opts
name: Bad Opts
harness: claude
model: sonnet
role: Coder
groups:
  - - edit
    - not-a-mapping
---
""",
        # Non-string description inside group tuple
        r"""---
slug: bad-group-desc
name: Bad Desc
harness: claude
model: sonnet
role: Coder
groups:
  - - edit
    - fileRegex: ".*\\.py$"
      description: 123
---
""",
        # Invalid slug characters (uppercase)
        """---
slug: BadSlug
name: Bad Slug
harness: claude
model: sonnet
role: Coder
---
""",
        # Invalid slug characters (underscore)
        """---
name: bad_slug
harness: claude
model: sonnet
role: Coder
---
""",
        # Slug too long (>32 chars)
        f"""---
slug: {"a" * 33}
name: Too Long
harness: claude
model: sonnet
role: Coder
---
""",
        # Invalid harness
        """---
name: bad-harness
harness: windsurf
model: sonnet
role: Coder
---
""",
        # Invalid keep_worktree
        """---
name: bad-keep
harness: claude
model: sonnet
role: Coder
keep_worktree: never
---
""",
        # Boolean max_hops rejected
        """---
name: bad-hops
harness: claude
model: sonnet
role: Coder
max_hops: true
---
""",
    ],
)
def test_invalid_agent_definitions_rejected(bad_frontmatter: str) -> None:
    with pytest.raises(ValueError):
        parse_agent_markdown(bad_frontmatter)


def test_missing_frontmatter_delimiters_rejected() -> None:
    with pytest.raises(ValueError, match="opening"):
        parse_agent_markdown("name: nope\n")
    with pytest.raises(ValueError, match="closing"):
        parse_agent_markdown("---\nname: nope\n")


def test_project_over_global_precedence(tmp_path: Path) -> None:
    project_dir = tmp_path / "project_agents"
    global_dir = tmp_path / "global_agents"
    project_dir.mkdir()
    global_dir.mkdir()

    (project_dir / "coder.md").write_text(
        """---
slug: coder
name: Project Coder
harness: pi
model: opus
role: Project Implementer
---

Project specific instructions.
""",
        encoding="utf-8",
    )
    (global_dir / "coder.md").write_text(
        """---
slug: coder
name: Global Coder
harness: claude
model: sonnet
role: Global Implementer
---

Global instructions.
""",
        encoding="utf-8",
    )
    (global_dir / "helper.md").write_text(
        """---
slug: helper
name: Global Helper
harness: codex
model: gpt-5.3-codex
role: Helper
---

Helper instructions.
""",
        encoding="utf-8",
    )

    loaded = load_agent("coder", search_dirs=[project_dir, global_dir])
    assert loaded.display_name == "Project Coder"
    assert loaded.harness == "pi"
    assert loaded.source_path == project_dir / "coder.md"

    listed = list_agents(search_dirs=[project_dir, global_dir])
    assert [p.slug for p in listed] == ["coder", "helper"]
    by_slug = {p.slug: p for p in listed}
    assert by_slug["coder"].display_name == "Project Coder"
    assert by_slug["helper"].display_name == "Global Helper"


def test_load_agent_slug_filename_mismatch_raises(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "coder.md").write_text(
        """---
slug: other-slug
name: Mismatched
harness: claude
model: sonnet
role: Coder
---
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not match filename"):
        load_agent("coder", search_dirs=[agents_dir])


def test_list_agents_rejects_slug_mismatch_and_avoids_shadowing(tmp_path: Path) -> None:
    high_dir = tmp_path / "high"
    low_dir = tmp_path / "low"
    high_dir.mkdir()
    low_dir.mkdir()

    (high_dir / "coder.md").write_text(
        """---
slug: reviewer
name: Mismatched Reviewer
harness: claude
model: sonnet
role: Reviewer
---
""",
        encoding="utf-8",
    )
    (low_dir / "reviewer.md").write_text(
        """---
slug: reviewer
name: Valid Reviewer
harness: codex
model: gpt-5.3-codex
role: Reviewer
---
""",
        encoding="utf-8",
    )

    diagnostics: list[dict[str, str]] = []
    listed = list_agents(search_dirs=[high_dir, low_dir], diagnostics=diagnostics)
    assert [p.slug for p in listed] == ["reviewer"]
    assert listed[0].display_name == "Valid Reviewer"
    assert listed[0].source_path == low_dir / "reviewer.md"
    assert len(diagnostics) == 1
    assert diagnostics[0]["kind"] == "malformed"
    assert "does not match filename" in diagnostics[0]["error"]
    for prof in listed:
        assert load_agent(prof.slug, search_dirs=[high_dir, low_dir]).display_name == prof.display_name


def test_roomodes_export_and_import_roundtrip() -> None:
    originals = list_agents(search_dirs=[STARTER_AGENTS_DIR])
    roomodes_yaml = export_roomodes_yaml(originals)
    assert "customModes:" in roomodes_yaml

    reimported = parse_roomodes_yaml(
        roomodes_yaml,
        default_harness="claude",
        default_model="sonnet",
    )
    assert [p.slug for p in reimported] == [p.slug for p in originals]

    orig_map = {p.slug: p for p in originals}
    for item in reimported:
        orig = orig_map[item.slug]
        assert item.display_name == orig.display_name
        assert item.description == orig.description
        assert item.role_definition == orig.role_definition
        assert item.when_to_use == orig.when_to_use
        assert item.groups == orig.groups
        assert item.custom_instructions == orig.custom_instructions

        # Also check markdown serialization roundtrip
        md_text = agent_to_markdown(orig)
        reparsed = parse_agent_markdown(md_text)
        d_orig = agent_to_dict(orig)
        d_re = agent_to_dict(reparsed)
        for key in (
            "slug",
            "display_name",
            "harness",
            "model",
            "role",
            "description",
            "role_definition",
            "when_to_use",
            "groups",
            "custom_instructions",
            "body",
        ):
            assert d_re[key] == d_orig[key]


def test_agent_from_dict_and_markdown_lossless_roundtrip() -> None:
    payload = {
        "slug": "full-agent",
        "display_name": "Full Agent Display",
        "harness": "codex",
        "model": "gpt-5.3-codex",
        "role": "Auditor",
        "description": "Checks every detail.",
        "role_definition": "You are an uncompromising auditor.",
        "when_to_use": "Use for final audits.",
        "groups": [
            "read",
            ["edit", {"fileRegex": "\\.py$", "description": "Python files only"}],
            "command",
        ],
        "custom_instructions": "Keep diffs minimal.",
        "default_machine": "dev-host-1",
        "keep_worktree": "always",
        "max_hops": 0,
        "policy": "strict",
        "extra_args": ["--verbose", "--no-color"],
        "body": "Line one.\n\nLine two.",
    }
    profile = agent_from_dict(payload, source_path="full-agent.md")
    md_text = agent_to_markdown(profile)
    reparsed = parse_agent_markdown(md_text)

    d_orig = agent_to_dict(profile)
    d_re = agent_to_dict(reparsed)
    for key in (
        "slug",
        "name",
        "display_name",
        "description",
        "role_definition",
        "when_to_use",
        "groups",
        "custom_instructions",
        "harness",
        "model",
        "role",
        "default_machine",
        "keep_worktree",
        "max_hops",
        "policy",
        "extra_args",
        "body",
    ):
        assert d_re[key] == d_orig[key]

    # Roo Code camelCase aliases also work in agent_from_dict
    camel = agent_from_dict(
        {
            "slug": "camel-agent",
            "name": "Camel Display",
            "harness": "claude",
            "model": "sonnet",
            "role": "Writer",
            "roleDefinition": "Write clearly.",
            "whenToUse": "When writing docs.",
            "customInstructions": "Use ASCII.",
            "defaultMachine": "local-dev",
        }
    )
    assert camel.display_name == "Camel Display"
    assert camel.role_definition == "Write clearly."
    assert camel.when_to_use == "When writing docs."
    assert camel.custom_instructions == "Use ASCII."
    assert camel.default_machine == "local-dev"


@pytest.mark.parametrize(
    "bad_dict",
    [
        "not-a-dict",
        {"slug": "BadSlug", "harness": "claude", "model": "sonnet", "role": "Coder"},
        {"slug": "bad/slug", "harness": "claude", "model": "sonnet", "role": "Coder"},
        {"slug": "bad.slug", "harness": "claude", "model": "sonnet", "role": "Coder"},
        {"slug": "ok-slug", "harness": "invalid", "model": "sonnet", "role": "Coder"},
        {"slug": "ok-slug", "harness": "claude", "model": "", "role": "Coder"},
        {"slug": "ok-slug", "harness": "claude", "model": "sonnet", "role": ""},
        {"slug": "ok-slug", "harness": "claude", "model": "sonnet", "role": "Coder", "keep_worktree": "never"},
        {"slug": "ok-slug", "harness": "claude", "model": "sonnet", "role": "Coder", "max_hops": -1},
        {"slug": "ok-slug", "harness": "claude", "model": "sonnet", "role": "Coder", "max_hops": True},
        {
            "slug": "ok-slug",
            "harness": "claude",
            "model": "sonnet",
            "role": "Coder",
            "groups": [["edit", {"fileRegex": "[unclosed"}]],
        },
        {"slug": "ok-slug", "harness": "claude", "model": "sonnet", "role": "Coder", "extra_args": [123]},
    ],
)
def test_agent_from_dict_rejects_invalid_inputs(bad_dict: object) -> None:
    with pytest.raises(ValueError):
        agent_from_dict(bad_dict)  # type: ignore[arg-type]


def test_save_agent_and_delete_agent_atomic_and_validated(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    profile = agent_from_dict(
        {
            "slug": "sec-auditor",
            "display_name": "Security Auditor",
            "harness": "claude",
            "model": "sonnet",
            "role": "Auditor",
            "body": "Check for secrets.",
        }
    )

    # Structured save
    dest = save_agent(profile, agents_dir)
    assert dest == agents_dir / "sec-auditor.md"
    assert dest.is_file()
    assert list(agents_dir.glob("*.tmp")) == []
    loaded = load_agent("sec-auditor", search_dirs=[agents_dir])
    assert loaded.display_name == "Security Auditor"
    assert loaded.body == "Check for secrets."

    # Raw markdown save preserves exact text and checks slug match
    raw_md = """---
slug: sec-auditor
name: Custom Raw Name
harness: pi
model: opus
role: Auditor
---

Custom raw markdown body.
"""
    save_agent(profile, agents_dir, raw_markdown=raw_md)
    assert dest.read_text(encoding="utf-8") == raw_md
    assert load_agent("sec-auditor", search_dirs=[agents_dir]).harness == "pi"

    # Mismatched slug in raw_markdown rejected without overwriting
    bad_raw = """---
slug: other-slug
name: Wrong
harness: claude
model: sonnet
role: Auditor
---
"""
    with pytest.raises(ValueError, match="does not match"):
        save_agent(profile, agents_dir, raw_markdown=bad_raw)
    assert dest.read_text(encoding="utf-8") == raw_md
    assert list(agents_dir.glob("*.tmp")) == []

    # Path traversal / invalid slug rejected by save_agent and delete_agent
    for bad_slug in ("../escape", "a/b", "BadSlug", "sec-auditor\n", ""):
        bad_profile = AgentProfile(name=bad_slug, slug=bad_slug, harness="claude", model="sonnet", role="X")
        with pytest.raises(ValueError):
            save_agent(bad_profile, agents_dir)
        with pytest.raises(ValueError):
            delete_agent(bad_slug, agents_dir)

    # Delete existing returns True, deleting again returns False
    assert delete_agent("sec-auditor", agents_dir) is True
    assert not dest.exists()
    assert delete_agent("sec-auditor", agents_dir) is False


def test_agy_harness_validation_and_argv_builder() -> None:
    from herdr_team.herdr import build_harness_argv

    agy_md = """---
slug: agy-writer
name: Agy Writer
harness: agy
model: gemini-4-neon-high
role: Writer
extra_args:
  - --dangerously-skip-permissions
---

Write crisp prose.
"""
    profile = parse_agent_markdown(agy_md)
    assert profile.harness == "agy"
    assert profile.model == "gemini-4-neon-high"
    assert profile.extra_args == ["--dangerously-skip-permissions"]

    # With task -> includes --prompt-interactive with combined system_prompt + task
    argv_task = build_harness_argv(profile, "SYSTEM PROMPT", "Draft chapter 1")
    assert argv_task == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
        "--prompt-interactive",
        "SYSTEM PROMPT\n\nDraft chapter 1",
    ]

    # With task and empty system_prompt -> task alone
    argv_task_only = build_harness_argv(profile, "", "Draft chapter 1")
    assert argv_task_only == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
        "--prompt-interactive",
        "Draft chapter 1",
    ]

    # Standby (task=None or "") -> omits --prompt-interactive cleanly
    assert build_harness_argv(profile, "SYSTEM PROMPT", None) == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
    ]
    assert build_harness_argv(profile, "SYSTEM PROMPT", "   ") == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
    ]


def test_thinking_parsing_validation_aliases_and_roundtrip() -> None:
    # 1. Explicit thinking levels (case-insensitive / trimmed) and quoted "off"
    for level in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
        md = f"""---
slug: think-agent
name: Think Agent
harness: pi
model: claude-opus-5-5
role: Lead
thinking: " {level.upper()} "
---

Reason carefully.
"""
        parsed = parse_agent_markdown(md)
        assert parsed.thinking == level
        as_dict = agent_to_dict(parsed)
        assert as_dict["thinking"] == level
        rendered = agent_to_markdown(parsed)
        assert "thinking:" in rendered
        reparsed = parse_agent_markdown(rendered)
        assert reparsed.thinking == level

    # 2. Empty / None thinking omitted from markdown and normalized to ""
    empty_profile = agent_from_dict(
        {
            "slug": "default-think",
            "harness": "claude",
            "model": "sonnet",
            "role": "Worker",
            "thinking": None,
        }
    )
    assert empty_profile.thinking == ""
    assert agent_to_dict(empty_profile)["thinking"] == ""
    assert "thinking:" not in agent_to_markdown(empty_profile)

    # 3. YAML aliases effort and reasoning_effort
    effort_profile = parse_agent_markdown(
        "---\nslug: alias-effort\nharness: claude\nmodel: sonnet\nrole: Worker\neffort: XHIGH\n---\n"
    )
    assert effort_profile.thinking == "xhigh"

    reasoning_profile = parse_agent_markdown(
        "---\nslug: alias-reasoning\nharness: codex\nmodel: gpt-5.3-codex\nrole: Reviewer\nreasoning_effort: medium\n---\n"
    )
    assert reasoning_profile.thinking == "medium"

    # 4. Invalid levels and booleans rejected
    for bad in ("ultra", "none", "fast", 2, True, False):
        with pytest.raises(ValueError):
            agent_from_dict(
                {
                    "slug": "bad-think",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Worker",
                    "thinking": bad,
                }
            )
    for bad_md in (
        "---\nslug: bad-bool\nharness: claude\nmodel: sonnet\nrole: Worker\nthinking: true\n---\n",
        "---\nslug: bad-off-unquoted\nharness: pi\nmodel: sonnet\nrole: Worker\nthinking: off\n---\n",
        "---\nslug: bad-val\nharness: pi\nmodel: sonnet\nrole: Worker\nthinking: turbo\n---\n",
    ):
        with pytest.raises(ValueError):
            parse_agent_markdown(bad_md)


def test_bypass_permissions_parsing_validation_and_roundtrip() -> None:
    # 1. Default False omitted from markdown and present in dict
    default_prof = agent_from_dict(
        {
            "slug": "default-perms",
            "harness": "claude",
            "model": "sonnet",
            "role": "Worker",
        }
    )
    assert default_prof.bypass_permissions is False
    assert agent_to_dict(default_prof)["bypass_permissions"] is False
    assert "bypass_permissions:" not in agent_to_markdown(default_prof)

    # 2. Explicit None defaults to False
    none_prof = agent_from_dict(
        {
            "slug": "none-perms",
            "harness": "claude",
            "model": "sonnet",
            "role": "Worker",
            "bypass_permissions": None,
        }
    )
    assert none_prof.bypass_permissions is False
    assert "bypass_permissions:" not in agent_to_markdown(none_prof)

    # 3. Snake_case True round-trips through markdown & dict
    true_md = """---
slug: bypass-true
name: Bypass True
harness: claude
model: sonnet
role: Worker
bypass_permissions: true
---

Skip prompts.
"""
    parsed_true = parse_agent_markdown(true_md)
    assert parsed_true.bypass_permissions is True
    assert agent_to_dict(parsed_true)["bypass_permissions"] is True
    rendered = agent_to_markdown(parsed_true)
    assert "bypass_permissions: true" in rendered
    assert parse_agent_markdown(rendered).bypass_permissions is True

    # 4. Explicit False in markdown parses as False and omits on re-render
    false_md = """---
slug: bypass-false
name: Bypass False
harness: codex
model: gpt-5.3-codex
role: Reviewer
bypass_permissions: false
---
"""
    parsed_false = parse_agent_markdown(false_md)
    assert parsed_false.bypass_permissions is False
    assert "bypass_permissions:" not in agent_to_markdown(parsed_false)

    # 5. camelCase alias bypassPermissions works in dict and markdown
    camel_prof = agent_from_dict(
        {
            "slug": "camel-bypass",
            "harness": "agy",
            "model": "gemini-4-neon-high",
            "role": "Worker",
            "bypassPermissions": True,
        }
    )
    assert camel_prof.bypass_permissions is True
    camel_md_prof = parse_agent_markdown(
        "---\nslug: camel-md\nharness: agy\nmodel: gemini-4-neon-high\nrole: Worker\nbypassPermissions: true\n---\n"
    )
    assert camel_md_prof.bypass_permissions is True

    # 6. Non-bool values rejected strictly
    for bad in ("true", "false", 1, 0, "yes", ["true"]):
        with pytest.raises(ValueError, match="bypass_permissions must be a boolean"):
            agent_from_dict(
                {
                    "slug": "bad-bypass",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Worker",
                    "bypass_permissions": bad,
                }
            )
    for bad_md in (
        '---\nslug: bad-str\nharness: claude\nmodel: sonnet\nrole: Worker\nbypass_permissions: "true"\n---\n',
        "---\nslug: bad-int\nharness: claude\nmodel: sonnet\nrole: Worker\nbypass_permissions: 1\n---\n",
    ):
        with pytest.raises(ValueError, match="bypass_permissions must be a boolean"):
            parse_agent_markdown(bad_md)
