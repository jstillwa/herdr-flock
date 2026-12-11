"""Tests for opt-in agent capability group enforcement, Team CLI carve-out, and v26 schema."""

from __future__ import annotations

from pathlib import Path

import pytest

from herdr_team.agents import (
    AgentProfile,
    agent_to_dict,
    agent_to_markdown,
    parse_agent_markdown,
    resolve_capability_policy,
)
from herdr_team.commands._common import CliError
from herdr_team.commands.spawn import spawn_worker
from herdr_team.config import TeamConfig, config_to_dict, load_config, save_config
from herdr_team.herdr import (
    build_harness_argv,
    compute_effective_permissions,
    compute_effective_permissions_for_run,
)
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import FakeBeadsClient, ScriptedHcRunner, _init_git_repo

HUB_TOKEN = "cap-groups-token-1234"


def test_resolve_capability_policy_variants() -> None:
    unrestricted = resolve_capability_policy([])
    assert unrestricted["restricted"] is False
    assert unrestricted["read_only"] is False
    assert (unrestricted["read"], unrestricted["edit"], unrestricted["command"], unrestricted["mcp"]) == (
        True,
        True,
        True,
        True,
    )

    ro = resolve_capability_policy(["read"])
    assert ro["restricted"] is True
    assert ro["read_only"] is True
    assert ro["read"] is True
    assert ro["edit"] is False
    assert ro["command"] is False
    assert ro["mcp"] is False
    assert ro["group_names"] == ["read"]

    rev = resolve_capability_policy(["read", "command"])
    assert rev["restricted"] is True
    assert rev["read_only"] is True
    assert rev["read"] is True
    assert rev["edit"] is False
    assert rev["command"] is True
    assert rev["mcp"] is False

    scoped = resolve_capability_policy(["read", ["edit", {"fileRegex": r"^docs/.*\.md$"}]])
    assert scoped["restricted"] is True
    assert scoped["read_only"] is False
    assert scoped["edit"] is True
    assert scoped["command"] is False
    assert scoped["edit_file_regex"] == r"^docs/.*\.md$"


def test_grouped_profile_without_opt_in_produces_byte_identical_argv() -> None:
    for harness, model in (
        ("claude", "sonnet"),
        ("codex", "gpt-5.3-codex"),
        ("pi", "sonnet"),
        ("agy", "gemini-4-neon-high"),
    ):
        for bypass in (False, True):
            ungrouped = AgentProfile(
                name="worker",
                harness=harness,
                model=model,
                role="Reviewer",
                groups=[],
                bypass_permissions=bypass,
            )
            grouped_default = AgentProfile(
                name="worker",
                harness=harness,
                model=model,
                role="Reviewer",
                groups=["read"],
                bypass_permissions=bypass,
            )
            assert grouped_default.enforce_groups is False
            assert build_harness_argv(grouped_default, "SYS", "TASK") == build_harness_argv(ungrouped, "SYS", "TASK")
            assert build_harness_argv(grouped_default, "SYS", "TASK", enforce_groups=False) == build_harness_argv(
                ungrouped, "SYS", "TASK"
            )


def test_build_harness_argv_claude_enforces_groups_and_team_cli_carve_out() -> None:
    ro = build_harness_argv(
        AgentProfile(
            name="rev",
            harness="claude",
            model="sonnet",
            role="Reviewer",
            groups=["read"],
            enforce_groups=True,
            bypass_permissions=True,
        ),
        "SYS",
        "Check code",
    )
    assert "--dangerously-skip-permissions" not in ro
    assert ro[ro.index("--permission-mode") + 1] == "dontAsk"
    assert ro[ro.index("--allowedTools") + 1] == "Read,Grep,Glob,Bash(team:*),Bash(hc:*)"
    assert ro[ro.index("--disallowedTools") + 1] == "Edit,Write,NotebookEdit,mcp__*"

    edit_mcp_no_cmd = build_harness_argv(
        AgentProfile(
            name="planner",
            harness="claude",
            model="sonnet",
            role="Planner",
            groups=["read", "edit", "mcp"],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert edit_mcp_no_cmd[edit_mcp_no_cmd.index("--permission-mode") + 1] == "dontAsk"
    assert (
        edit_mcp_no_cmd[edit_mcp_no_cmd.index("--allowedTools") + 1]
        == "Read,Grep,Glob,Edit,Write,NotebookEdit,Bash(team:*),Bash(hc:*),mcp__*"
    )
    assert "--disallowedTools" not in edit_mcp_no_cmd

    read_cmd = build_harness_argv(
        AgentProfile(
            name="qa",
            harness="claude",
            model="sonnet",
            role="QA",
            groups=["read", "command"],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert "--allowedTools" not in read_cmd
    assert "--permission-mode" not in read_cmd
    assert read_cmd[read_cmd.index("--disallowedTools") + 1] == "Edit,Write,NotebookEdit,mcp__*"

    all_four = build_harness_argv(
        AgentProfile(
            name="full",
            harness="claude",
            model="sonnet",
            role="Dev",
            groups=["read", "edit", "command", "mcp"],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert "--disallowedTools" not in all_four
    assert "--allowedTools" not in all_four


def test_build_harness_argv_rejects_no_command_enforcement_on_non_claude_harnesses() -> None:
    for harness, model in (
        ("pi", "sonnet"),
        ("codex", "gpt-5.3-codex"),
        ("agy", "gemini-4-neon-high"),
    ):
        with pytest.raises(ValueError, match="Cannot enforce no-command capability groups"):
            build_harness_argv(
                AgentProfile(
                    name="ro",
                    harness=harness,
                    model=model,
                    role="Reviewer",
                    groups=["read"],
                    enforce_groups=True,
                ),
                "SYS",
                None,
            )


def test_build_harness_argv_codex_pi_agy_enforce_with_command_and_mcp_rules() -> None:
    codex_ro = build_harness_argv(
        AgentProfile(
            name="rev",
            harness="codex",
            model="gpt-5.3-codex",
            role="Reviewer",
            groups=["read", "command"],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert codex_ro[codex_ro.index("--sandbox") + 1] == "read-only"
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex_ro

    codex_ro_bypass = build_harness_argv(
        AgentProfile(
            name="rev-bp",
            harness="codex",
            model="gpt-5.3-codex",
            role="Reviewer",
            groups=["read", "command"],
            enforce_groups=True,
            bypass_permissions=True,
        ),
        "SYS",
        "Audit",
    )
    assert codex_ro_bypass[codex_ro_bypass.index("--sandbox") + 1] == "read-only"
    assert codex_ro_bypass[codex_ro_bypass.index("-a") + 1] == "never"
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex_ro_bypass

    codex_writer = build_harness_argv(
        AgentProfile(
            name="coder",
            harness="codex",
            model="gpt-5.3-codex",
            role="Implementer",
            groups=["read", "edit", "command"],
            enforce_groups=True,
            bypass_permissions=False,
        ),
        "SYS",
        None,
    )
    assert codex_writer[codex_writer.index("--sandbox") + 1] == "workspace-write"

    # Empty groups with enforce_groups=True stays unrestricted (does NOT disable MCP).
    pi_empty = build_harness_argv(
        AgentProfile(
            name="pi-empty",
            harness="pi",
            model="sonnet",
            role="Dev",
            groups=[],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert "--tools" not in pi_empty
    assert "--no-mcp" not in pi_empty

    # Non-empty groups excluding mcp disables MCP when enforce_groups=True.
    pi_no_mcp = build_harness_argv(
        AgentProfile(
            name="pi-rev",
            harness="pi",
            model="sonnet",
            role="Reviewer",
            groups=["read", "command"],
            enforce_groups=True,
        ),
        "SYS",
        "Review",
    )
    assert pi_no_mcp[pi_no_mcp.index("--tools") + 1] == "read,grep,find,ls,bash"
    assert "--no-mcp" in pi_no_mcp

    pi_with_mcp = build_harness_argv(
        AgentProfile(
            name="pi-dev",
            harness="pi",
            model="sonnet",
            role="Dev",
            groups=["read", "edit", "command", "mcp"],
            enforce_groups=True,
        ),
        "SYS",
        None,
    )
    assert pi_with_mcp[pi_with_mcp.index("--tools") + 1] == "read,grep,find,ls,edit,write,bash"
    assert "--no-mcp" not in pi_with_mcp

    agy_ro = build_harness_argv(
        AgentProfile(
            name="agy-rev",
            harness="agy",
            model="gemini-4-neon-high",
            role="Reviewer",
            groups=["read", "command"],
            enforce_groups=True,
            bypass_permissions=True,
        ),
        "SYS",
        None,
    )
    assert agy_ro[agy_ro.index("--mode") + 1] == "plan"
    assert "--sandbox" in agy_ro
    assert "--dangerously-skip-permissions" not in agy_ro


def test_profile_and_config_opt_in_round_trip(tmp_path: Path) -> None:
    md = (
        "---\n"
        "slug: rev\n"
        "harness: claude\n"
        "model: sonnet\n"
        "role: Reviewer\n"
        "enforce_groups: true\n"
        "groups:\n"
        "  - read\n"
        "---\n\nBody.\n"
    )
    prof = parse_agent_markdown(md)
    assert prof.enforce_groups is True
    assert agent_to_dict(prof)["enforce_groups"] is True
    assert "enforce_groups: true" in agent_to_markdown(prof)

    default_prof = parse_agent_markdown(
        "---\nslug: plain\nharness: claude\nmodel: sonnet\nrole: Worker\ngroups:\n  - read\n---\n"
    )
    assert default_prof.enforce_groups is False
    assert "enforce_groups" not in agent_to_markdown(default_prof)

    cfg_path = tmp_path / "config.toml"
    cfg = TeamConfig(enforce_capability_groups=True)
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path, apply_env=False)
    assert loaded.enforce_capability_groups is True
    assert config_to_dict(TeamConfig(), include_token_status=False)["enforce_capability_groups"] is False


def test_spawn_worker_opt_in_behavior_and_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir(parents=True, exist_ok=True)

    (agents_dir / "advisory-rev.md").write_text(
        "---\n"
        "slug: advisory-rev\n"
        "name: Advisory Reviewer\n"
        "harness: pi\n"
        "model: sonnet\n"
        "role: Reviewer\n"
        "groups:\n"
        "  - read\n"
        "---\n\nAdvisory groups only.\n",
        encoding="utf-8",
    )
    (agents_dir / "enforced-ro-claude.md").write_text(
        "---\n"
        "slug: enforced-ro-claude\n"
        "name: Enforced Claude Reviewer\n"
        "harness: claude\n"
        "model: sonnet\n"
        "role: Reviewer\n"
        "enforce_groups: true\n"
        "bypass_permissions: true\n"
        "groups:\n"
        "  - read\n"
        "---\n\nRead-only review.\n",
        encoding="utf-8",
    )
    (agents_dir / "enforced-ro-pi.md").write_text(
        "---\n"
        "slug: enforced-ro-pi\n"
        "name: Enforced Pi Reviewer\n"
        "harness: pi\n"
        "model: sonnet\n"
        "role: Reviewer\n"
        "enforce_groups: true\n"
        "groups:\n"
        "  - read\n"
        "---\n\nCannot report without command.\n",
        encoding="utf-8",
    )

    cfg_off = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(agents_dir),
        teams_dir=str(teams_dir),
        max_concurrent_runs=4,
        enforce_capability_groups=False,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FakeBeadsClient(
        {
            "bd-adv-1": {"title": "Advisory check", "description": "Check"},
            "bd-enf-1": {"title": "Enforced review", "description": "Audit"},
            "bd-bad-1": {"title": "Should refuse", "description": "Refuse"},
        }
    )
    hc = ScriptedHcRunner()

    try:
        # 1. Advisory profile with enforce_groups=False behaves identically to legacy (creates worktree, no flags).
        res_adv = spawn_worker(
            agent="advisory-rev",
            bead_id="bd-adv-1",
            cfg=cfg_off,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[agents_dir],
            launch_probe_delay_sec=0.0,
        )
        run_adv = res_adv["run"]
        assert run_adv["worktree"] != ""
        assert run_adv["worktree_kept"] is True
        assert run_adv["groups"] == ["read"]
        assert run_adv["enforce_groups"] is False
        adv_hc = next(c for c in hc.calls if c[:2] == ["hc", "run"] and "advisory-rev-bd-adv-1" in c)
        assert "team.enforce_groups=0" in adv_hc
        assert "team.readonly=1" not in adv_hc
        adv_argv = adv_hc[adv_hc.index("--") + 1 :]
        assert "--tools" not in adv_argv
        assert "--no-mcp" not in adv_argv
        assert "TEAM_READ_ONLY=1" not in adv_argv[-1]

        # 2. Enforced no-edit Claude skips worktree, uses Bash(team:*)/Bash(hc:*) carve-out + dontAsk.
        res_enf = spawn_worker(
            agent="enforced-ro-claude",
            bead_id="bd-enf-1",
            cfg=cfg_off,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[agents_dir],
            launch_probe_delay_sec=0.0,
        )
        run_enf = res_enf["run"]
        assert run_enf["worktree"] == ""
        assert run_enf["worktree_kept"] is False
        assert run_enf["groups"] == ["read"]
        assert run_enf["enforce_groups"] is True
        enf_hc = next(c for c in hc.calls if c[:2] == ["hc", "run"] and "enforced-ro-claude-bd-enf-1" in c)
        assert "team.enforce_groups=1" in enf_hc
        assert "team.readonly=1" in enf_hc
        enf_argv = enf_hc[enf_hc.index("--") + 1 :]
        assert enf_argv[enf_argv.index("--permission-mode") + 1] == "dontAsk"
        assert enf_argv[enf_argv.index("--allowedTools") + 1] == "Read,Grep,Glob,Bash(team:*),Bash(hc:*)"
        assert enf_argv[enf_argv.index("--disallowedTools") + 1] == "Edit,Write,NotebookEdit,mcp__*"
        assert "--dangerously-skip-permissions" not in enf_argv
        sys_prompt_enf = enf_argv[enf_argv.index("--append-system-prompt") + 1]
        assert "TEAM_READ_ONLY=1" in sys_prompt_enf

        # 3. Enforced no-command Pi refuses before creating run or claiming bead.
        runs_before = len(hub.list_runs())
        with pytest.raises(CliError) as exc_info:
            spawn_worker(
                agent="enforced-ro-pi",
                bead_id="bd-bad-1",
                cfg=cfg_off,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
                launch_probe_delay_sec=0.0,
            )
        assert exc_info.value.payload["error"] == "unsupported_capability_enforcement"
        assert len(hub.list_runs()) == runs_before
        assert bd.get_issue("bd-bad-1")["status"] == "open"

        # 4. Global config enforce_capability_groups=True opts in even when profile.enforce_groups is False.
        cfg_on = TeamConfig(
            default_machine="local",
            hub_machine="local",
            worktree_root=str(wt_root),
            default_repo=str(repo_dir),
            agents_dir=str(agents_dir),
            teams_dir=str(teams_dir),
            max_concurrent_runs=4,
            enforce_capability_groups=True,
        )
        with pytest.raises(CliError) as exc_info_cfg:
            spawn_worker(
                agent="advisory-rev",
                bead_id="bd-bad-1",
                cfg=cfg_on,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
                launch_probe_delay_sec=0.0,
            )
        assert exc_info_cfg.value.payload["error"] == "unsupported_capability_enforcement"

        with pytest.raises(HubError) as bad_grp:
            hub.create_run_intent(
                bead_id="",
                agent="bad",
                machine=run_enf["machine"],
                groups=["bogus_group"],
            )
        assert bad_grp.value.status_code == 400
    finally:
        hub.close()
        app.state.store.close()


def test_run_groups_default_none_for_unprovided_and_validates_empty_list(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    try:
        legacy_like = hub.create_run_intent(bead_id="", agent="worker", machine="core:m1")
        assert legacy_like["groups"] is None
        assert legacy_like["enforce_groups"] is None

        unrestricted = hub.create_run_intent(
            bead_id="",
            agent="worker",
            machine="core:m1",
            groups=[],
            enforce_groups=True,
        )
        assert unrestricted["groups"] == []
        assert unrestricted["enforce_groups"] is True
    finally:
        hub.close()
        app.state.store.close()


def test_compute_effective_permissions_and_snapshot_run_payloads(tmp_path: Path) -> None:
    # 1. Advisory by default (enforce_groups=False)
    adv = compute_effective_permissions(
        harness="pi",
        groups=["read"],
        enforce_groups=False,
        worktree="/tmp/wt",
        branch="bead/bd-1",
        has_run=True,
        source="run",
    )
    assert adv["restricted"] is True
    assert adv["enforced"] is False
    assert adv["read_only"] is False
    assert adv["mode_label"] == "Advisory (prompt only)"
    assert adv["bypass_label"] == "bypass: off"
    assert adv["flags"] == []
    assert adv["worktree_mode"] == "worktree (bead/bd-1)"

    # 2. Claude read-only with enforce_groups=True uses Bash(team:*), Bash(hc:*) carve-out + dontAsk
    claude_ro = compute_effective_permissions(
        harness="claude",
        groups=["read"],
        enforce_groups=True,
        bypass_permissions=True,
        has_run=True,
        source="run",
    )
    assert claude_ro["restricted"] is True
    assert claude_ro["enforced"] is True
    assert claude_ro["read_only"] is True
    assert claude_ro["mode_label"] == "Read-only (team CLI)"
    assert claude_ro["bypass_label"] == "bypass: overridden (dontAsk)"
    assert claude_ro["worktree_mode"] == "no worktree (no edit)"
    assert claude_ro["flags"] == [
        "--permission-mode dontAsk",
        "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
        "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
    ]

    # 3. Claude Team CLI only (no read, no edit, no command) and Edit (team CLI)
    claude_cli_only = compute_effective_permissions(
        harness="claude",
        groups=["mcp"],
        enforce_groups=True,
        source="profile",
    )
    assert claude_cli_only["mode_label"] == "Team CLI only"
    assert claude_cli_only["read_only"] is True
    assert claude_cli_only["flags"] == [
        "--permission-mode dontAsk",
        "--allowedTools Bash(team:*),Bash(hc:*),mcp__*",
        "--disallowedTools Read,Grep,Glob,Edit,Write,NotebookEdit",
    ]

    claude_edit_cli = compute_effective_permissions(
        harness="claude",
        groups=["read", "edit"],
        enforce_groups=True,
        source="profile",
    )
    assert claude_edit_cli["mode_label"] == "Edit (team CLI)"
    assert claude_edit_cli["read_only"] is False
    assert claude_edit_cli["flags"] == [
        "--permission-mode dontAsk",
        "--allowedTools Read,Grep,Glob,Edit,Write,NotebookEdit,Bash(team:*),Bash(hc:*)",
        "--disallowedTools mcp__*",
    ]

    claude_workspace = compute_effective_permissions(
        harness="claude",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        bypass_permissions=True,
        source="profile",
    )
    assert claude_workspace["mode_label"] == "Workspace write"
    assert claude_workspace["bypass_label"] == "bypass: on"
    assert claude_workspace["flags"] == [
        "--dangerously-skip-permissions",
        "--disallowedTools mcp__*",
    ]

    # 4. Codex no-edit with command + bypass -> stays read-only sandbox + -a never
    codex_ro = compute_effective_permissions(
        harness="codex",
        groups=["read", "command"],
        enforce_groups=True,
        bypass_permissions=True,
        has_run=True,
        source="run",
    )
    assert codex_ro["enforced"] is True
    assert codex_ro["read_only"] is True
    assert codex_ro["mode_label"] == "Read + Command (no edit)"
    assert codex_ro["bypass_label"] == "bypass: approvals only"
    assert codex_ro["flags"] == ["--sandbox read-only", "-a never"]

    # 5. Pi scoped edit with command
    pi_scoped = compute_effective_permissions(
        harness="pi",
        groups=["read", ["edit", {"fileRegex": r"^docs/.*\.md$"}], "command"],
        enforce_groups=True,
        worktree="/tmp/wt",
        branch="bead/bd-1",
        has_run=True,
        source="run",
    )
    assert pi_scoped["enforced"] is True
    assert pi_scoped["read_only"] is False
    assert pi_scoped["mode_label"] == "Scoped edit"
    assert pi_scoped["flags"] == ["--tools read,grep,find,ls,edit,write,bash", "--no-mcp"]
    assert pi_scoped["group_labels"] == ["read", r"edit (^docs/.*\.md$)", "command"]
    assert pi_scoped["worktree_mode"] == "worktree (bead/bd-1)"

    # 6. Agy no-edit uses --mode plan --sandbox
    agy_ro = compute_effective_permissions(
        harness="agy",
        groups=["read", "command"],
        enforce_groups=True,
        bypass_permissions=True,
        source="profile",
    )
    assert agy_ro["mode_label"] == "Read + Command (no edit)"
    assert agy_ro["flags"] == ["--mode plan", "--sandbox"]

    # 7. Unrestricted legacy default and unsupported no-command
    unrestricted = compute_effective_permissions(
        harness="claude",
        groups=[],
        enforce_groups=True,
        has_run=True,
        source="run",
    )
    assert unrestricted["restricted"] is False
    assert unrestricted["enforced"] is False
    assert unrestricted["mode_label"] == "Unrestricted"
    assert unrestricted["group_labels"] == ["all defaults"]

    unsupported = compute_effective_permissions(
        harness="pi",
        groups=["read"],
        enforce_groups=True,
        source="profile",
    )
    assert unsupported["unsupported_no_command"] is True
    assert unsupported["mode_label"] == "Unsupported (no command)"

    # Verify hub /snapshot, /runs, and /agents expose canonical effective_permissions
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "reviewer.md").write_text(
        "---\n"
        "slug: reviewer\n"
        "harness: codex\n"
        "model: gpt-5.3-codex\n"
        "role: Reviewer\n"
        "bypass_permissions: true\n"
        "enforce_groups: true\n"
        "groups:\n"
        "  - read\n"
        "  - command\n"
        "---\n",
        encoding="utf-8",
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    try:
        created = hub.create_run_intent(
            bead_id="bd-snap-1",
            agent="reviewer",
            machine="core:m1",
            harness="codex",
            bypass_permissions=True,
            enforce_groups=True,
            groups=["read", "command"],
        )
        assert created["effective_permissions"]["mode_label"] == "Read + Command (no edit)"
        assert created["effective_permissions"]["flags"] == ["--sandbox read-only", "-a never"]

        snap = hub.get_snapshot()
        assert len(snap["runs"]) == 1
        assert snap["runs"][0]["effective_permissions"] == created["effective_permissions"]
        assert len(snap["agents"]) == 1
        assert snap["agents"][0]["effective_permissions"]["mode_label"] == "Read + Command (no edit)"
        assert snap["agents"][0]["effective_permissions"]["flags"] == ["--sandbox read-only", "-a never"]
        assert snap["agents"][0]["effective_permissions"]["bypass_label"] == "bypass: approvals only"

        fetched = hub.get_run(created["id"])
        assert fetched["effective_permissions"] == created["effective_permissions"]
    finally:
        hub.close()
        app.state.store.close()


def test_effective_permissions_unknown_and_derived_from_labels_or_profile(tmp_path: Path) -> None:
    # 1. Run with no harness and bypass_permissions=None -> unknown (never false 'bypass: off')
    unknown = compute_effective_permissions_for_run(
        {
            "id": "run-legacy-1",
            "agent": "worker",
            "harness": "",
            "bypass_permissions": None,
            "groups": None,
            "enforce_groups": None,
            "worktree": "",
            "branch": "",
        }
    )
    assert unknown["source"] == "unknown"
    assert unknown["bypass"] is None
    assert unknown["bypass_label"] == "bypass: ?"
    assert unknown["mode_label"] == "Unknown (no launch data)"
    assert unknown["flags"] == []
    assert unknown["group_labels"] == []
    assert unknown["restricted"] is False
    assert unknown["enforced"] is False
    assert "Mode: Unknown (no launch data)" in unknown["tooltip"]
    assert "Bypass: unknown" in unknown["tooltip"]

    # 2. Known harness with bypass_permissions=None keeps mode but reports bypass: ?
    claude_no_bp = compute_effective_permissions_for_run(
        {
            "id": "run-legacy-2",
            "agent": "worker",
            "harness": "claude",
            "bypass_permissions": None,
            "groups": None,
            "enforce_groups": None,
        }
    )
    assert claude_no_bp["harness"] == "claude"
    assert claude_no_bp["bypass"] is None
    assert claude_no_bp["bypass_label"] == "bypass: ?"
    assert claude_no_bp["mode_label"] == "Unrestricted"

    # 3. Derive from terminal labels (team.bypass / team.harness / team.groups / team.enforce_groups)
    from_bypass_only = compute_effective_permissions_for_run(
        {"id": "run-lbl-1", "harness": "", "bypass_permissions": None, "groups": None},
        terminal={"address": "local/t1", "labels": {"team.bypass": "1"}},
    )
    assert from_bypass_only["source"] == "labels"
    assert from_bypass_only["bypass"] is True
    assert from_bypass_only["bypass_label"] == "bypass: on"
    assert from_bypass_only["mode_label"] == "Unrestricted"

    from_labels_full = compute_effective_permissions_for_run(
        {"id": "run-lbl-2", "harness": "", "bypass_permissions": None, "groups": None},
        terminal={
            "address": "local/t2",
            "labels": {
                "team.harness": "codex",
                "team.bypass": "1",
                "team.groups": "read,command",
                "team.enforce_groups": "1",
            },
        },
    )
    assert from_labels_full["source"] == "labels"
    assert from_labels_full["harness"] == "codex"
    assert from_labels_full["bypass"] is True
    assert from_labels_full["bypass_label"] == "bypass: approvals only"
    assert from_labels_full["mode_label"] == "Read + Command (no edit)"
    assert from_labels_full["flags"] == ["--sandbox read-only", "-a never"]

    # 4. Hub /snapshot, /runs, and /runs/{id} return unknown when no data exists, and derive from terminal labels or profile
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "auditor.md").write_text(
        "---\n"
        "slug: auditor\n"
        "harness: codex\n"
        "model: gpt-5.3-codex\n"
        "role: Auditor\n"
        "bypass_permissions: true\n"
        "enforce_groups: true\n"
        "groups:\n"
        "  - read\n"
        "  - command\n"
        "---\n",
        encoding="utf-8",
    )
    app = create_app(
        db_path=tmp_path / "hub_unknown.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    try:
        r_unknown = hub.create_run_intent(
            bead_id="bd-unk-1",
            agent="ad-hoc-worker",
            machine="local",
            terminal="local/t10",
        )
        assert r_unknown["harness"] == ""
        assert r_unknown["bypass_permissions"] is None
        assert r_unknown["effective_permissions"]["source"] == "unknown"
        assert r_unknown["effective_permissions"]["bypass"] is None
        assert r_unknown["effective_permissions"]["bypass_label"] == "bypass: ?"
        assert r_unknown["effective_permissions"]["mode_label"] == "Unknown (no launch data)"

        r_addr_match = hub.create_run_intent(
            bead_id="bd-unk-2",
            agent="inline-worker",
            machine="local",
            terminal="local/t11",
        )
        hub.update_run(r_addr_match["id"], status="running")

        r_completed_reused = hub.create_run_intent(
            bead_id="bd-unk-old",
            agent="old-worker",
            machine="local",
            terminal="local/t12",
        )
        hub.update_run(r_completed_reused["id"], status="completed", outcome="done")

        r_newer_on_t12 = hub.create_run_intent(
            bead_id="bd-new-12",
            agent="other-worker",
            machine="local",
            terminal="local/t12",
        )
        hub.update_run(r_newer_on_t12["id"], status="running")

        r_profile_fallback = hub.create_run_intent(
            bead_id="bd-prof-1",
            agent="auditor",
            machine="local",
            terminal="local/t13",
        )

        # Before reconcile: r_unknown is unknown; r_profile_fallback derives from auditor.md in /snapshot
        snap_before = hub.get_snapshot()
        by_id_before = {r["id"]: r for r in snap_before["runs"]}
        assert by_id_before[r_unknown["id"]]["effective_permissions"]["source"] == "unknown"
        assert by_id_before[r_unknown["id"]]["effective_permissions"]["bypass"] is None
        assert by_id_before[r_unknown["id"]]["effective_permissions"]["bypass_label"] == "bypass: ?"
        assert by_id_before[r_unknown["id"]]["effective_permissions"]["mode_label"] == "Unknown (no launch data)"

        prof_perms = by_id_before[r_profile_fallback["id"]]["effective_permissions"]
        assert prof_perms["source"] == "profile"
        assert prof_perms["harness"] == "codex"
        assert prof_perms["bypass"] is True
        assert prof_perms["bypass_label"] == "bypass: approvals only"
        assert prof_perms["mode_label"] == "Read + Command (no edit)"

        # Reconcile with terminal labels: t10 has team.run + team.bypass=1, t11 has team.bypass=0 (no team.run),
        # t12 belongs to r_newer_on_t12 (must NOT leak onto completed r_completed_reused).
        hub.reconcile(
            {
                "local_machine": "local",
                "machines": [],
                "terminals": [
                    {
                        "address": "local/t10",
                        "state": "live",
                        "status": "idle",
                        "agent": "claude",
                        "labels": {
                            "team.run": r_unknown["id"],
                            "team.harness": "claude",
                            "team.bypass": "1",
                        },
                    },
                    {
                        "address": "local/t11",
                        "state": "live",
                        "status": "idle",
                        "agent": "pi",
                        "labels": {
                            "team.bypass": "0",
                        },
                    },
                    {
                        "address": "local/t12",
                        "state": "live",
                        "status": "idle",
                        "agent": "codex",
                        "labels": {
                            "team.run": r_newer_on_t12["id"],
                            "team.harness": "codex",
                            "team.bypass": "1",
                        },
                    },
                ],
            }
        )

        snap_after = hub.get_snapshot()
        by_id_after = {r["id"]: r for r in snap_after["runs"]}

        # r_unknown now derives from terminal labels
        ep_10 = by_id_after[r_unknown["id"]]["effective_permissions"]
        assert ep_10["source"] == "labels"
        assert ep_10["harness"] == "claude"
        assert ep_10["bypass"] is True
        assert ep_10["bypass_label"] == "bypass: on"
        assert ep_10["mode_label"] == "Unrestricted"

        # r_addr_match derives team.bypass=0 by live terminal address
        ep_11 = by_id_after[r_addr_match["id"]]["effective_permissions"]
        assert ep_11["source"] == "labels"
        assert ep_11["bypass"] is False
        assert ep_11["bypass_label"] == "bypass: off"
        assert ep_11["mode_label"] == "Unrestricted"

        # Completed run at reused terminal t12 stays unknown (does NOT steal r_newer_on_t12 labels)
        ep_old = by_id_after[r_completed_reused["id"]]["effective_permissions"]
        assert ep_old["source"] == "unknown"
        assert ep_old["bypass"] is None
        assert ep_old["bypass_label"] == "bypass: ?"
        assert ep_old["mode_label"] == "Unknown (no launch data)"

        # /runs and /runs/{id} agree with /snapshot
        fetched_10 = hub.get_run(r_unknown["id"])
        assert fetched_10["effective_permissions"] == ep_10
        listed = {r["id"]: r for r in hub.list_runs()}
        assert listed[r_unknown["id"]]["effective_permissions"] == ep_10
        assert listed[r_completed_reused["id"]]["effective_permissions"] == ep_old
    finally:
        hub.close()
        app.state.store.close()
