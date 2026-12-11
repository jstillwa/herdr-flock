"""Integration tests for spawn, rollback, preflight, trust, harness argv, and reconciler adoption."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.agents import AgentProfile
from herdr_team.herdr import build_harness_argv
from herdr_team.worktrees import ensure_claude_trust, ensure_codex_trust
from tests._hc_fixtures import RealisticHcRunner, realistic_snapshot
from tests._spawn_fixtures import (
    AGENTS_DIR,
)


def test_direct_harness_argv_builders_never_wrap_in_sh() -> None:
    for harness, expected_flag in (
        ("claude", "--append-system-prompt"),
        ("pi", "--append-system-prompt"),
        ("codex", "--no-daemon"),
    ):
        profile = AgentProfile(
            name=f"test-{harness}",
            harness=harness,
            model="model-x",
            role="Worker",
            extra_args=["--verbose"],
        )
        argv = build_harness_argv(profile, "SYS PROMPT", "DO TASK")
        assert argv[0] == harness
        assert expected_flag in argv
        assert "--verbose" in argv
        assert not any(part.endswith(".sh") or part in ("sh", "bash", "/bin/sh") for part in argv)

    codex_profile = AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="Reviewer")
    codex_argv = build_harness_argv(codex_profile, "SYS", "TASK")
    assert codex_argv == ["codex", "--no-daemon", "-m", "gpt-5.3-codex", "SYS\n\nTASK"]


def test_build_harness_argv_standby_omits_positional_prompt() -> None:
    claude_p = AgentProfile(name="cl", harness="claude", model="sonnet", role="Coder", extra_args=["--verbose"])
    pi_p = AgentProfile(name="pi", harness="pi", model="sonnet", role="Coder")
    codex_p = AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="Reviewer")

    assert build_harness_argv(claude_p, "SYS", None) == [
        "claude",
        "--model",
        "sonnet",
        "--verbose",
        "--append-system-prompt",
        "SYS",
    ]
    assert build_harness_argv(claude_p, "SYS", "") == [
        "claude",
        "--model",
        "sonnet",
        "--verbose",
        "--append-system-prompt",
        "SYS",
    ]
    assert build_harness_argv(pi_p, "SYS", None) == [
        "pi",
        "--model",
        "sonnet",
        "--append-system-prompt",
        "SYS",
    ]
    assert build_harness_argv(codex_p, "SYS", None) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'developer_instructions="SYS"',
    ]
    assert build_harness_argv(codex_p, "", None) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
    ]


def test_build_harness_argv_codex_toml_basic_str_round_trip() -> None:
    import tomllib

    codex_p = AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="Reviewer")
    prompt = 'Check "quotes", \\slashes\\, tabs\tnewlines\nDEL:\x7f and rocket:\U0001f680'
    argv = build_harness_argv(codex_p, prompt, None)
    assert argv[:5] == ["codex", "--no-daemon", "-m", "gpt-5.3-codex", "-c"]
    kv = argv[5]
    assert kv.startswith("developer_instructions=")
    parsed = tomllib.loads(kv)
    assert parsed["developer_instructions"] == prompt

    surrogate_argv = build_harness_argv(codex_p, "bad:\ud800end", None)
    parsed_surrogate = tomllib.loads(surrogate_argv[5])
    assert parsed_surrogate["developer_instructions"] == "bad:\ufffdend"


def test_build_harness_argv_thinking_effort_mapping_and_overrides() -> None:
    # 1. claude: --effort <level>, minimal -> low, off / "" omitted
    assert build_harness_argv(
        AgentProfile(name="cl", harness="claude", model="sonnet", role="W", thinking="high"),
        "SYS",
        "TASK",
    ) == ["claude", "--model", "sonnet", "--effort", "high", "--append-system-prompt", "SYS", "TASK"]
    assert build_harness_argv(
        AgentProfile(name="cl", harness="claude", model="sonnet", role="W", thinking="minimal"),
        "SYS",
        None,
    ) == ["claude", "--model", "sonnet", "--effort", "low", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(name="cl", harness="claude", model="sonnet", role="W", thinking="off"),
        "SYS",
        None,
    ) == ["claude", "--model", "sonnet", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(name="cl", harness="claude", model="sonnet", role="W", thinking="max"),
        "SYS",
        None,
    ) == ["claude", "--model", "sonnet", "--effort", "max", "--append-system-prompt", "SYS"]

    # 2. pi: --thinking <level> for all levels including off & minimal, "" omitted
    for lvl in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
        assert build_harness_argv(
            AgentProfile(name="pi", harness="pi", model="sonnet", role="W", thinking=lvl),
            "SYS",
            "DO",
        ) == ["pi", "--model", "sonnet", "--thinking", lvl, "--append-system-prompt", "SYS", "DO"]
    assert build_harness_argv(
        AgentProfile(name="pi", harness="pi", model="sonnet", role="W", thinking=""),
        "SYS",
        None,
    ) == ["pi", "--model", "sonnet", "--append-system-prompt", "SYS"]

    # 3. agy: --effort <level>, minimal -> low, off / "" omitted
    assert build_harness_argv(
        AgentProfile(name="ag", harness="agy", model="gemini-4", role="W", thinking="xhigh"),
        "SYS",
        "RUN",
    ) == ["agy", "--model", "gemini-4", "--effort", "xhigh", "--prompt-interactive", "SYS\n\nRUN"]
    assert build_harness_argv(
        AgentProfile(name="ag", harness="agy", model="gemini-4", role="W", thinking="minimal"),
        "SYS",
        None,
    ) == ["agy", "--model", "gemini-4", "--effort", "low"]
    assert build_harness_argv(
        AgentProfile(name="ag", harness="agy", model="gemini-4", role="W", thinking="off"),
        "SYS",
        None,
    ) == ["agy", "--model", "gemini-4"]

    # 4. codex: -c model_reasoning_effort="<level>", minimal -> low, max -> xhigh, off / "" omitted
    assert build_harness_argv(
        AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="R", thinking="high"),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'model_reasoning_effort="high"',
        "-c",
        'developer_instructions="SYS"',
    ]
    assert build_harness_argv(
        AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="R", thinking="minimal"),
        "SYS",
        "TASK",
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'model_reasoning_effort="low"',
        "SYS\n\nTASK",
    ]
    assert build_harness_argv(
        AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="R", thinking="max"),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'model_reasoning_effort="xhigh"',
        "-c",
        'developer_instructions="SYS"',
    ]
    assert build_harness_argv(
        AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="R", thinking="off"),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'developer_instructions="SYS"',
    ]

    # 5. extra_args explicit effort/thinking overrides prevent duplicate conflicting flags
    assert build_harness_argv(
        AgentProfile(
            name="cl",
            harness="claude",
            model="sonnet",
            role="W",
            thinking="high",
            extra_args=["--effort", "low"],
        ),
        "SYS",
        None,
    ) == ["claude", "--model", "sonnet", "--effort", "low", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(
            name="pi",
            harness="pi",
            model="sonnet",
            role="W",
            thinking="high",
            extra_args=["--thinking=minimal"],
        ),
        "SYS",
        None,
    ) == ["pi", "--model", "sonnet", "--thinking=minimal", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(
            name="ag",
            harness="agy",
            model="gemini-4",
            role="W",
            thinking="high",
            extra_args=["--effort=medium"],
        ),
        "SYS",
        None,
    ) == ["agy", "--model", "gemini-4", "--effort=medium"]
    assert build_harness_argv(
        AgentProfile(
            name="cx",
            harness="codex",
            model="gpt-5.3-codex",
            role="R",
            thinking="high",
            extra_args=["-c", 'model_reasoning_effort="low"'],
        ),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'model_reasoning_effort="low"',
        "-c",
        'developer_instructions="SYS"',
    ]
    # Pi model:<thinking> shorthand & Codex whitespace around '=' are respected without duplication
    assert build_harness_argv(
        AgentProfile(
            name="pi-short",
            harness="pi",
            model="sonnet:high",
            role="W",
            thinking="medium",
        ),
        "SYS",
        None,
    ) == ["pi", "--model", "sonnet:high", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(
            name="pi-extra-model",
            harness="pi",
            model="sonnet",
            role="W",
            thinking="low",
            extra_args=["--model", "opus:max"],
        ),
        "SYS",
        None,
    ) == ["pi", "--model", "sonnet", "--model", "opus:max", "--append-system-prompt", "SYS"]
    assert build_harness_argv(
        AgentProfile(
            name="cx-spaces",
            harness="codex",
            model="gpt-5.3-codex",
            role="R",
            thinking="high",
            extra_args=["--config", 'model_reasoning_effort = "low"'],
        ),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "--config",
        'model_reasoning_effort = "low"',
        "-c",
        'developer_instructions="SYS"',
    ]


def test_build_harness_argv_bypass_permissions_flags_and_extra_args_conflicts() -> None:
    # 1. claude: appends --dangerously-skip-permissions unless conflict present
    assert build_harness_argv(
        AgentProfile(name="cl", harness="claude", model="sonnet", role="W", bypass_permissions=True),
        "SYS",
        "TASK",
    ) == [
        "claude",
        "--model",
        "sonnet",
        "--dangerously-skip-permissions",
        "--append-system-prompt",
        "SYS",
        "TASK",
    ]
    for conflict_args in (
        ["--dangerously-skip-permissions"],
        ["--permission-mode", "acceptEdits"],
        ["--permission-mode=bypassPermissions"],
    ):
        argv = build_harness_argv(
            AgentProfile(
                name="cl",
                harness="claude",
                model="sonnet",
                role="W",
                bypass_permissions=True,
                extra_args=conflict_args,
            ),
            "SYS",
            None,
        )
        assert argv.count("--dangerously-skip-permissions") <= 1
        if "--dangerously-skip-permissions" not in conflict_args:
            assert "--dangerously-skip-permissions" not in argv

    # 2. codex: appends --dangerously-bypass-approvals-and-sandbox unless sandbox/approval conflict present
    assert build_harness_argv(
        AgentProfile(name="cx", harness="codex", model="gpt-5.3-codex", role="R", bypass_permissions=True),
        "SYS",
        None,
    ) == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "--dangerously-bypass-approvals-and-sandbox",
        "-c",
        'developer_instructions="SYS"',
    ]
    for conflict_args in (
        ["--dangerously-bypass-approvals-and-sandbox"],
        ["-s", "workspace-write"],
        ["--sandbox", "read-only"],
        ["--sandbox=danger-full-access"],
        ["-a", "on-request"],
        ["--ask-for-approval", "never"],
        ["--ask-for-approval=untrusted"],
        ["--approve-for-me"],
    ):
        argv = build_harness_argv(
            AgentProfile(
                name="cx",
                harness="codex",
                model="gpt-5.3-codex",
                role="R",
                bypass_permissions=True,
                extra_args=conflict_args,
            ),
            "SYS",
            "DO",
        )
        assert argv.count("--dangerously-bypass-approvals-and-sandbox") <= 1
        if "--dangerously-bypass-approvals-and-sandbox" not in conflict_args:
            assert "--dangerously-bypass-approvals-and-sandbox" not in argv

    # 3. agy: appends --dangerously-skip-permissions unless already present
    assert build_harness_argv(
        AgentProfile(name="ag", harness="agy", model="gemini-4-neon-high", role="W", bypass_permissions=True),
        "SYS",
        "RUN",
    ) == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
        "--prompt-interactive",
        "SYS\n\nRUN",
    ]
    assert build_harness_argv(
        AgentProfile(
            name="ag",
            harness="agy",
            model="gemini-4-neon-high",
            role="W",
            bypass_permissions=True,
            extra_args=["--dangerously-skip-permissions"],
        ),
        "SYS",
        None,
    ) == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
    ]

    # 4. pi: no-op regardless of bypass_permissions=True
    assert build_harness_argv(
        AgentProfile(name="pi", harness="pi", model="sonnet", role="W", bypass_permissions=True),
        "SYS",
        "TASK",
    ) == ["pi", "--model", "sonnet", "--append-system-prompt", "SYS", "TASK"]


def test_worktrees_ensure_claude_trust_preserves_unrelated_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    claude_path = tmp_path / ".claude.json"
    claude_path.write_text(
        json.dumps(
            {
                "theme": "dark",
                "numStartups": 7,
                "projects": {
                    "/existing/repo": {"hasTrustDialogAccepted": True, "customFlag": "keep"},
                    "/tmp/wt-1": {"otherSetting": 42},
                },
            }
        ),
        encoding="utf-8",
    )

    ensure_claude_trust(["/tmp/wt-1", "/tmp/wt-2"])

    updated = json.loads(claude_path.read_text(encoding="utf-8"))
    assert updated["theme"] == "dark"
    assert updated["numStartups"] == 7
    assert updated["projects"]["/existing/repo"] == {
        "hasTrustDialogAccepted": True,
        "customFlag": "keep",
    }
    assert updated["projects"]["/tmp/wt-1"] == {
        "otherSetting": 42,
        "hasTrustDialogAccepted": True,
    }
    assert updated["projects"]["/tmp/wt-2"] == {"hasTrustDialogAccepted": True}


def test_worktrees_ensure_codex_trust_preserves_unrelated_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tomllib

    monkeypatch.setenv("HOME", str(tmp_path))
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    codex_path = codex_dir / "config.toml"
    codex_path.write_text(
        (
            'model = "gpt-5.3-codex"\n'
            "\n"
            '[projects."/existing/repo"]\n'
            'trust_level = "trusted"\n'
            "\n"
            '[projects."/untrusted/double"]\n'
            'trust_level = "untrusted"\n'
            "\n"
            '[projects."/complex/section"]\n'
            'sandbox_writable_roots = ["/a"]\n'
            "# [note]\n"
            '# trust_level = "untrusted"\n'
            'other_trust_level = "untrusted"\n'
            "trust_level = 'untrusted'\n"
            "\n"
            "[projects.'/single/quoted']\n"
            'other_setting = "keep"\n'
        ),
        encoding="utf-8",
    )

    ensure_codex_trust(
        [
            "/existing/repo",
            "/untrusted/double",
            "/complex/section",
            "/single/quoted",
            "/tmp/wt-new",
        ]
    )

    updated_raw = codex_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(updated_raw)
    assert parsed["model"] == "gpt-5.3-codex"
    assert parsed["projects"]["/existing/repo"]["trust_level"] == "trusted"
    assert parsed["projects"]["/untrusted/double"]["trust_level"] == "trusted"
    assert parsed["projects"]["/complex/section"]["sandbox_writable_roots"] == ["/a"]
    assert parsed["projects"]["/complex/section"]["other_trust_level"] == "untrusted"
    assert parsed["projects"]["/complex/section"]["trust_level"] == "trusted"
    assert parsed["projects"]["/single/quoted"]["other_setting"] == "keep"
    assert parsed["projects"]["/single/quoted"]["trust_level"] == "trusted"
    assert parsed["projects"]["/tmp/wt-new"]["trust_level"] == "trusted"
    assert "# [note]" in updated_raw
    assert '# trust_level = "untrusted"' in updated_raw


def test_worktrees_ensure_codex_trust_refuses_corrupting_inline_projects_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.worktrees import WorktreeError

    monkeypatch.setenv("HOME", str(tmp_path))
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    codex_path = codex_dir / "config.toml"
    original = '[projects]\n"/inline/repo" = { trust_level = "untrusted" }\n'
    codex_path.write_text(original, encoding="utf-8")

    with pytest.raises(WorktreeError):
        ensure_codex_trust(["/inline/repo"])

    assert codex_path.read_text(encoding="utf-8") == original


def test_spawn_worker_with_codex_harness_calls_ensure_codex_trust(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tomllib

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    rc = cli.main(
        ["spawn", "reviewer", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    wt_path = out["run"]["worktree"]

    hc_run_call = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
    sep = hc_run_call.index("--")
    assert hc_run_call[sep + 1] == "codex"

    codex_toml = tomllib.loads((env_setup["tmp_path"] / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert codex_toml["projects"][str(repo_dir)]["trust_level"] == "trusted"
    assert codex_toml["projects"][str(env_setup["wt_root"])]["trust_level"] == "trusted"
    assert codex_toml["projects"][wt_path]["trust_level"] == "trusted"


def test_realistic_hc_runner_contract() -> None:
    hc = RealisticHcRunner(
        machines=[{"id": "box-a-core", "name": "box-a", "state": "connected"}],
    )

    # hc run records terminal + labels internally and rejects duplicate live --name per machine
    r1 = hc(["hc", "run", "--bg", "--json", "--name", "coder-1", "--label", "team.run=r1", "--", "pi"])
    assert r1.returncode == 0
    assert json.loads(r1.stdout)["address"] == "t1"

    r_dup = hc(["hc", "run", "--bg", "--json", "--name", "coder-1", "--", "pi"])
    assert r_dup.returncode != 0
    assert json.loads(r_dup.stderr)["error"]["kind"] == "conflict"

    # Same --name on a different machine succeeds
    r_rem = hc(
        ["hc", "run", "--bg", "--json", "--on", "box-a", "--name", "coder-1", "--label", "team.run=r2", "--", "pi"]
    )
    assert r_rem.returncode == 0
    assert json.loads(r_rem.stdout)["address"] == "t2"

    # hc ls omits local_machine and terminal labels/foreground/pid, even with --label filter
    hc.terminals[0]["foreground"] = {"cmd": "pi"}
    hc.terminals[0]["pid"] = 12345
    ls_all = hc.hub_runner(["ls", "--all", "--json"])
    assert "local_machine" not in ls_all
    assert len(ls_all["terminals"]) == 2
    assert all("labels" not in t and "foreground" not in t and "pid" not in t for t in ls_all["terminals"])

    ls_lbl = hc.hub_runner(["ls", "--all", "--label", "team.run=r2", "--json"])
    assert [t["address"] for t in ls_lbl["terminals"]] == ["box-a/t2"]
    assert "labels" not in ls_lbl["terminals"][0]

    # hc get returns full terminal metadata including labels
    got = hc.hub_runner(["get", "t1", "--json"])
    assert got["labels"] == {"team.run": "r1"}

    # Killing local t1 allows reusing --name coder-1 locally
    assert hc(["hc", "kill", "--json", "t1"]).returncode == 0
    r_reuse = hc(["hc", "run", "--bg", "--json", "--name", "coder-1", "--", "pi"])
    assert r_reuse.returncode == 0

    # realistic_snapshot strips local_machine and labels/foreground/pid
    snap = realistic_snapshot(
        [{"address": "t1", "state": "live", "labels": {"a": "b"}, "pid": 99, "foreground": {}}],
        machines=[{"name": "box-a", "state": "connected"}, {"name": "local", "state": "connected"}],
    )
    assert "local_machine" not in snap
    assert snap["machines"] == [{"name": "box-a", "state": "connected"}]
    assert snap["terminals"] == [{"address": "t1", "state": "live"}]


def test_fixture_driven_spawn_finishes_under_one_second(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    hc = env_setup["hc"]
    start = time.monotonic()
    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    elapsed = time.monotonic() - start
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run"]["status"] == "running"
    assert any(len(c) > 2 and c[1] == "get" and c[2] == "t1" for c in hc.calls)
    budget = 4.5 if os.name == "nt" else 1.0
    assert elapsed < budget, f"fixture-driven spawn took {elapsed:.3f}s (expected < {budget}s)"


def test_spawn_override_harness_model_thinking_preserves_profile_prompt_and_role(
    env_setup: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agents_dir = tmp_path / "override_agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "planner-neon.md").write_text(
        "---\n"
        "slug: planner-neon\n"
        "name: Planner Neon\n"
        "harness: claude\n"
        "model: opus\n"
        "thinking: medium\n"
        "role: Planner (Neon)\n"
        "extra_args:\n"
        "  - --claude-only-flag\n"
        "---\n"
        "Coordinate the eastofwest team carefully.\n",
        encoding="utf-8",
    )
    hc = env_setup["hc"]
    rc = cli.main(
        [
            "spawn",
            "planner-neon",
            "--persistent",
            "--as-lead",
            "--on",
            "local",
            "--project",
            "eastofwest",
            "--override-harness",
            "pi",
            "--override-model",
            "anthropic/claude-sonnet-4-5",
            "--override-thinking",
            "high",
            "--json",
        ],
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        hc_runner=hc,
        agent_dirs=[agents_dir],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    run = out["run"]
    assert run["agent"] == "planner-neon"
    assert run["bead_id"] == ""
    assert run["worktree"] == ""
    assert run["project"] == "eastofwest"
    assert run["harness"] == "pi"
    assert run["model"] == "anthropic/claude-sonnet-4-5"
    assert run["thinking"] == "high"

    hc_run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(hc_run_calls) == 1
    cmd = hc_run_calls[0]
    assert "team.lead=1" in cmd
    assert "team.harness=pi" in cmd
    assert "team.model=anthropic/claude-sonnet-4-5" in cmd
    assert "team.thinking=high" in cmd
    assert "team.role=Planner (Neon)" in cmd
    assert not any(arg.startswith("team.bead=") for arg in cmd)
    sep = cmd.index("--")
    harness_argv = cmd[sep + 1 :]
    assert harness_argv[0] == "pi"
    assert "--claude-only-flag" not in harness_argv
    assert any("Coordinate the eastofwest team carefully." in a for a in harness_argv)


def test_spawn_as_lead_does_not_inherit_hc_terminal_id_and_omits_team_lead_addr(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Simulate invoking spawn from an unrelated Lead terminal in another project
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")

    # 1. Standby --as-lead does not inherit HC_TERMINAL_ID and omits TEAM_LEAD_ADDR
    rc_standby = cli.main(
        [
            "spawn",
            "orchestrator",
            "--as-lead",
            "--persistent",
            "--on",
            "local",
            "--project",
            "eastofwest",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_standby == 0
    standby_out = json.loads(capsys.readouterr().out)
    assert standby_out["run"]["lead_addr"] == ""
    call_standby = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert not any(arg.startswith("team.parent=") for arg in call_standby)
    standby_prompt = call_standby[call_standby.index("--append-system-prompt") + 1]
    assert "TEAM_IS_LEAD=1" in standby_prompt
    assert "TEAM_LEAD_ADDR=" not in standby_prompt

    # 2. Bead-bound --as-lead also leaves lead_addr empty and omits TEAM_LEAD_ADDR despite non-empty bead_id
    rc_bead_lead = cli.main(
        [
            "spawn",
            "orchestrator",
            "bd-1",
            "--as-lead",
            "--on",
            "local",
            "--project",
            "eastofwest",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_bead_lead == 0
    bead_lead_out = json.loads(capsys.readouterr().out)
    assert bead_lead_out["run"]["lead_addr"] == ""
    call_bead_lead = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert not any(arg.startswith("team.parent=") for arg in call_bead_lead)
    bead_lead_prompt = call_bead_lead[call_bead_lead.index("--append-system-prompt") + 1]
    assert "TEAM_BEAD_ID=bd-1" in bead_lead_prompt
    assert "TEAM_IS_LEAD=1" in bead_lead_prompt
    assert "TEAM_LEAD_ADDR=" not in bead_lead_prompt

    # 3. Non-lead worker spawn still inherits HC_TERMINAL_ID and emits TEAM_LEAD_ADDR
    rc_worker = cli.main(
        [
            "spawn",
            "coder",
            "bd-2",
            "--on",
            "local",
            "--project",
            "eastofwest",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_worker == 0
    worker_out = json.loads(capsys.readouterr().out)
    assert worker_out["run"]["lead_addr"] == "core:local-core-1/t99"
    call_worker = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    worker_prompt = call_worker[call_worker.index("--append-system-prompt") + 1]
    assert "TEAM_LEAD_ADDR=core:local-core-1/t99" in worker_prompt
