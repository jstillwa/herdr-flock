"""Unit and spawn integration tests for resume_session and resume_prompt support."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from herdr_team.agents import AgentProfile
from herdr_team.commands import spawn as spawn_cmd
from herdr_team.commands.spawn import SpawnRequest, spawn_agent, spawn_worker
from herdr_team.herdr import build_harness_argv
from tests._spawn_fixtures import AGENTS_DIR


def test_build_harness_argv_claude_resume_with_capabilities() -> None:
    profile = AgentProfile(
        name="rev",
        harness="claude",
        model="sonnet",
        role="Reviewer",
        thinking="high",
        groups=["read"],
        enforce_groups=True,
        bypass_permissions=True,
        extra_args=["--verbose"],
    )
    argv = build_harness_argv(
        profile,
        "SYS PROMPT",
        "Continue review",
        resume_session="sess-claude-123",
    )
    assert argv == [
        "claude",
        "--model",
        "sonnet",
        "--effort",
        "high",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
        "--disallowedTools",
        "Edit,Write,NotebookEdit,mcp__*",
        "--resume",
        "sess-claude-123",
        "--verbose",
        "--append-system-prompt",
        "SYS PROMPT",
        "Continue review",
    ]

    standby_argv = build_harness_argv(
        AgentProfile(
            name="dev",
            harness="claude",
            model="opus",
            role="Coder",
            bypass_permissions=True,
        ),
        "SYS",
        None,
        resume_session="sess-claude-456",
    )
    assert standby_argv == [
        "claude",
        "--model",
        "opus",
        "--dangerously-skip-permissions",
        "--resume",
        "sess-claude-456",
        "--append-system-prompt",
        "SYS",
    ]


def test_build_harness_argv_pi_resume_with_provider_and_capabilities() -> None:
    profile = AgentProfile(
        name="coder",
        harness="pi",
        model="claude-sonnet-4-5",
        role="Coder",
        thinking="medium",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        extra_args=["--no-skills"],
    )
    session_path = "/tmp/pi-sessions/--repo--/2026-12-07T01-00-00_abc.jsonl"
    argv = build_harness_argv(
        profile,
        "SYS PROMPT",
        "Pick up where you left off",
        pi_provider="anthropic",
        resume_session=session_path,
    )
    assert argv == [
        "pi",
        "--provider",
        "anthropic",
        "--model",
        "claude-sonnet-4-5",
        "--thinking",
        "medium",
        "--tools",
        "read,grep,find,ls,edit,write,bash",
        "--no-mcp",
        "--session",
        session_path,
        "--no-skills",
        "--append-system-prompt",
        "SYS PROMPT",
        "Pick up where you left off",
    ]

    no_task_argv = build_harness_argv(
        AgentProfile(
            name="pi-plain",
            harness="pi",
            model="sonnet",
            role="Coder",
            extra_args=["--provider", "anthropic"],
        ),
        "SYS",
        None,
        pi_provider="ignored-when-explicit",
        resume_session="abc-123",
    )
    assert no_task_argv == [
        "pi",
        "--model",
        "sonnet",
        "--session",
        "abc-123",
        "--provider",
        "anthropic",
        "--append-system-prompt",
        "SYS",
    ]


def test_build_harness_argv_codex_resume_flag_ordering() -> None:
    profile = AgentProfile(
        name="cx",
        harness="codex",
        model="gpt-5.3-codex",
        role="Reviewer",
        thinking="high",
        groups=["read", "command"],
        enforce_groups=True,
        bypass_permissions=True,
        extra_args=["--search"],
    )
    argv_with_prompt = build_harness_argv(
        profile,
        "SYS PROMPT",
        "Continue check",
        resume_session="01950000-0000-7000-8000-000000000001",
    )
    assert argv_with_prompt == [
        "codex",
        "resume",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "-c",
        'model_reasoning_effort="high"',
        "--sandbox",
        "read-only",
        "-a",
        "never",
        "--search",
        "-c",
        'developer_instructions="SYS PROMPT"',
        "01950000-0000-7000-8000-000000000001",
        "Continue check",
    ]

    argv_no_prompt = build_harness_argv(
        AgentProfile(
            name="cx-rw",
            harness="codex",
            model="gpt-5.3-codex",
            role="Coder",
            bypass_permissions=True,
        ),
        "SYS",
        None,
        resume_session="01950000-0000-7000-8000-000000000002",
    )
    assert argv_no_prompt == [
        "codex",
        "resume",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "--dangerously-bypass-approvals-and-sandbox",
        "-c",
        'developer_instructions="SYS"',
        "01950000-0000-7000-8000-000000000002",
    ]

    argv_no_sys = build_harness_argv(
        AgentProfile(name="cx-min", harness="codex", model="gpt-5.3-codex", role="Coder"),
        "",
        "Next step",
        resume_session="sess-codex-3",
    )
    assert argv_no_sys == [
        "codex",
        "resume",
        "--no-daemon",
        "-m",
        "gpt-5.3-codex",
        "sess-codex-3",
        "Next step",
    ]


def test_build_harness_argv_agy_context_file_and_resume() -> None:
    profile = AgentProfile(
        name="ag",
        harness="agy",
        model="gemini-2.5-pro",
        role="Reviewer",
        thinking="high",
        groups=["read", "command"],
        enforce_groups=True,
    )
    # 1. Context file prompt passed as task with resume_session absent (host move fallback)
    argv_prompt = build_harness_argv(
        profile,
        "SYS",
        "Read migrated context at /tmp/context-123.md and continue.",
    )
    assert argv_prompt == [
        "agy",
        "--model",
        "gemini-2.5-pro",
        "--effort",
        "high",
        "--mode",
        "plan",
        "--sandbox",
        "--prompt-interactive",
        "SYS\n\nRead migrated context at /tmp/context-123.md and continue.",
    ]

    # 2. Context file path passed directly via resume_session (POSIX or Windows path or .md)
    for ctx_path in (
        "/tmp/context-456.md",
        r"C:\Temp\context-456.md",
        "context.md",
    ):
        argv_ctx = build_harness_argv(profile, "SYS", None, resume_session=ctx_path)
        assert argv_ctx[:8] == [
            "agy",
            "--model",
            "gemini-2.5-pro",
            "--effort",
            "high",
            "--mode",
            "plan",
            "--sandbox",
        ]
        assert argv_ctx[8] == "--prompt-interactive"
        assert ctx_path in argv_ctx[9]
        assert argv_ctx[9].startswith("SYS\n\n")

    # 3. Conversation ID passed via resume_session uses --conversation
    argv_id = build_harness_argv(
        AgentProfile(name="ag2", harness="agy", model="gemini-2.5-pro", role="Coder", bypass_permissions=True),
        "SYS",
        "Continue",
        resume_session="conv-abc-789",
    )
    assert argv_id == [
        "agy",
        "--model",
        "gemini-2.5-pro",
        "--dangerously-skip-permissions",
        "--conversation",
        "conv-abc-789",
        "--prompt-interactive",
        "SYS\n\nContinue",
    ]


def test_build_harness_argv_empty_resume_preserves_non_resume_behavior_and_rejects_no_cmd() -> None:
    for harness, model in (
        ("claude", "sonnet"),
        ("pi", "sonnet"),
        ("codex", "gpt-5.3-codex"),
        ("agy", "gemini-2.5-pro"),
    ):
        profile = AgentProfile(name=f"p-{harness}", harness=harness, model=model, role="Coder")
        for task in (None, "Do task"):
            baseline = build_harness_argv(profile, "SYS", task)
            assert build_harness_argv(profile, "SYS", task, resume_session=None) == baseline
            assert build_harness_argv(profile, "SYS", task, resume_session="") == baseline
            assert build_harness_argv(profile, "SYS", task, resume_session="   ") == baseline

    for harness, model in (("pi", "sonnet"), ("codex", "gpt-5.3-codex"), ("agy", "gemini-2.5-pro")):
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
                resume_session="sess-1",
            )


def test_spawn_request_and_spawn_agent_resume_ad_hoc_across_harnesses(
    env_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert dataclasses.is_dataclass(SpawnRequest)
    field_names = {f.name for f in dataclasses.fields(SpawnRequest)}
    assert {"resume_session", "resume_prompt"} <= field_names
    assert spawn_agent is spawn_worker

    trust_calls: list[tuple[str, list[str | None]]] = []
    monkeypatch.setattr(
        spawn_cmd,
        "ensure_harness_trust",
        lambda harness, paths, **_kwargs: trust_calls.append((harness, list(paths))),
    )
    monkeypatch.setattr(spawn_cmd, "resolve_pi_model", lambda *_a, **_kw: {"status": "ok", "provider": "anthropic"})

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # 1. Claude ad-hoc resume with resume_prompt
    res_cl = spawn_agent(
        SpawnRequest(
            agent="coder",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            harness_override="claude",
            model_override="sonnet",
            resume_session="sess-cl-1",
            resume_prompt="Migrated from other host; continue.",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    assert res_cl["run"]["status"] == "running"
    cl_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    cl_argv = cl_run_call[cl_run_call.index("--") + 1 :]
    assert "--resume" in cl_argv
    assert cl_argv[cl_argv.index("--resume") + 1] == "sess-cl-1"
    assert cl_argv[-1] == "Migrated from other host; continue."
    assert trust_calls[-1][0] == "claude"

    # 2. Pi ad-hoc resume without resume_prompt
    hc.calls.clear()
    res_pi = spawn_worker(
        agent="coder",
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        on="local",
        harness_override="pi",
        model_override="claude-sonnet-4-5",
        resume_session="/tmp/pi/sess.jsonl",
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert res_pi["run"]["status"] == "running"
    pi_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    pi_argv = pi_run_call[pi_run_call.index("--") + 1 :]
    assert pi_argv[:5] == ["pi", "--provider", "anthropic", "--model", "claude-sonnet-4-5"]
    assert pi_argv[pi_argv.index("--session") + 1] == "/tmp/pi/sess.jsonl"
    assert pi_argv[-2] == "--append-system-prompt"
    assert trust_calls[-1][0] == "pi"

    # 3. Codex ad-hoc resume
    hc.calls.clear()
    spawn_agent(
        SpawnRequest(
            agent="coder",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            harness_override="codex",
            model_override="gpt-5.3-codex",
            resume_session="01950000-0000-7000-8000-000000000009",
            resume_prompt="Continue codex session.",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    cx_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    cx_argv = cx_run_call[cx_run_call.index("--") + 1 :]
    assert cx_argv[:2] == ["codex", "resume"]
    assert cx_argv[-2:] == ["01950000-0000-7000-8000-000000000009", "Continue codex session."]
    assert trust_calls[-1][0] == "codex"

    # 4. Agy ad-hoc resume via context_file prompt (resume_session absent)
    hc.calls.clear()
    spawn_agent(
        SpawnRequest(
            agent="coder",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            harness_override="agy",
            model_override="gemini-2.5-pro",
            resume_prompt="Read /tmp/context-99.md and continue.",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    ag_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    ag_argv = ag_run_call[ag_run_call.index("--") + 1 :]
    assert ag_argv[0] == "agy"
    assert "--prompt-interactive" in ag_argv
    assert "Read /tmp/context-99.md and continue." in ag_argv[ag_argv.index("--prompt-interactive") + 1]
    assert trust_calls[-1][0] == "agy"


def test_spawn_worker_bead_bound_resume_session_and_fallback_prompt(
    env_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    bd.issues["bd-res-1"] = {
        "id": "bd-res-1",
        "title": "Resume bead test",
        "description": "Original bead specification.",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
    }
    bd.issues["bd-res-2"] = {
        "id": "bd-res-2",
        "title": "Fallback bead test",
        "description": "Fallback bead specification.",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
    }
    monkeypatch.setattr(spawn_cmd, "ensure_harness_trust", lambda *_a, **_kw: None)

    # 1. Native resume_session with no resume_prompt does not duplicate bead brief as positional prompt
    res1 = spawn_agent(
        SpawnRequest(
            agent="coder",
            bead_id="bd-res-1",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            harness_override="claude",
            model_override="sonnet",
            resume_session="sess-bead-1",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    assert res1["run"]["bead_id"] == "bd-res-1"
    assert res1["worktree"] is not None
    assert Path(res1["worktree"]["worktree"]).is_dir()
    run_call_1 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    argv_1 = run_call_1[run_call_1.index("--") + 1 :]
    assert argv_1[argv_1.index("--resume") + 1] == "sess-bead-1"
    assert argv_1[-2] == "--append-system-prompt"
    assert "bd-res-1" in argv_1[-1]

    # 2. Context-file fallback (resume_session empty, resume_prompt set) keeps bead brief + prompt
    hc.calls.clear()
    res2 = spawn_agent(
        SpawnRequest(
            agent="coder",
            bead_id="bd-res-2",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            harness_override="agy",
            model_override="gemini-2.5-pro",
            resume_prompt="Read /tmp/ctx-bd2.md for prior history.",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    assert res2["run"]["bead_id"] == "bd-res-2"
    run_call_2 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    argv_2 = run_call_2[run_call_2.index("--") + 1 :]
    interactive_prompt = argv_2[argv_2.index("--prompt-interactive") + 1]
    assert "Work on bead bd-res-2: Fallback bead test." in interactive_prompt
    assert "Read /tmp/ctx-bd2.md for prior history." in interactive_prompt
