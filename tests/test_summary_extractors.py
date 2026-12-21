"""Tests for SummaryConfig, multi-harness transcript extraction, LLM summarization, and `team summary`."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import (
    ShepherdConfig,
    SummaryConfig,
    TeamConfig,
    config_to_dict,
    effective_summary_model,
    load_config,
    resolve_summary_api_key,
    save_config,
    summary_from_dict,
    validate_summary_config,
)
from herdr_team.prompt_parsers.jsonl import (
    encode_claude_project_dir,
    pi_dir_candidates,
)
from herdr_team.summaries import (
    _token_to_harness,
    detect_harness,
    extract_terminal_batch,
)
from tests._summary_fixtures import _encode_pi_session_dir, _write_pi_jsonl, _write_pi_map


def test_summary_config_validation_roundtrip_and_env_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "config.toml"
    key_file = tmp_path / "llm-key"
    key_file.write_text("secret-file-key-123\n", encoding="utf-8")

    cfg = TeamConfig(
        summary=SummaryConfig(
            enabled=False,
            api_url="https://llm.example.test/v1/chat/completions",
            model="qwen-test-32b",
            api_key_file=str(key_file),
            api_key_env="LLM_TEST_KEY",
            auth_provider="custom-provider",
            max_turns=5,
            timeout_sec=45,
        )
    )
    save_config(cfg, cfg_path)
    raw_toml = cfg_path.read_text(encoding="utf-8")
    assert "secret-file-key-123" not in raw_toml

    loaded = load_config(cfg_path)
    assert loaded.summary == cfg.summary

    as_dict = config_to_dict(loaded)
    assert as_dict["summary"]["api_url"] == "https://llm.example.test/v1/chat/completions"
    assert as_dict["summary"]["api_key_status"] == "loaded"
    assert "secret-file-key-123" not in json.dumps(as_dict)

    assert SummaryConfig().model == ""
    assert validate_summary_config(SummaryConfig(model="   ")).model == ""
    assert effective_summary_model(TeamConfig()) == "inception/mercury-3"
    assert effective_summary_model(TeamConfig(shepherd=ShepherdConfig(model="custom/shepherd"))) == "custom/shepherd"
    assert (
        effective_summary_model(
            TeamConfig(
                shepherd=ShepherdConfig(model="custom/shepherd"),
                summary=SummaryConfig(model="explicit/summary"),
            )
        )
        == "explicit/summary"
    )

    for bad in (
        SummaryConfig(enabled="yes"),  # type: ignore[arg-type]
        SummaryConfig(api_url="ftp://llm.example.test/v1"),
        SummaryConfig(model=True),  # type: ignore[arg-type]
        SummaryConfig(model=123),  # type: ignore[arg-type]
        SummaryConfig(api_key_env="1BAD_ENV"),
        SummaryConfig(auth_provider="bad provider!"),
        SummaryConfig(max_turns=0),
        SummaryConfig(max_turns=11),
        SummaryConfig(max_turns=True),  # type: ignore[arg-type]
        SummaryConfig(timeout_sec=4),
        SummaryConfig(timeout_sec=121),
        SummaryConfig(timeout_sec=False),  # type: ignore[arg-type]
    ):
        with pytest.raises(ValueError):
            validate_summary_config(bad)

    with pytest.raises(ValueError):
        summary_from_dict(["not", "a", "dict"])  # type: ignore[arg-type]

    monkeypatch.setenv("HERDR_TEAM_SUMMARY_API_URL", "https://override.example.test/v1/chat/completions")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_MODEL", "override-model")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_API_KEY_FILE", "/tmp/override-key")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_API_KEY_ENV", "OVERRIDE_ENV")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_AUTH_PROVIDER", "override-auth")
    overridden = load_config(cfg_path)
    assert overridden.summary.api_url == "https://override.example.test/v1/chat/completions"
    assert overridden.summary.model == "override-model"
    assert overridden.summary.api_key_file == "/tmp/override-key"
    assert overridden.summary.api_key_env == "OVERRIDE_ENV"
    assert overridden.summary.auth_provider == "override-auth"


def test_resolve_summary_api_key_precedence_and_cli_config_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key_file = tmp_path / "key.txt"
    key_file.write_text("from-file-secret\n", encoding="utf-8")
    auth_json = tmp_path / "auth.json"
    auth_json.write_text(json.dumps({"myprov": {"key": "from-auth-secret"}}), encoding="utf-8")
    monkeypatch.setenv("MY_SUMMARY_KEY", "from-env-secret")

    # 1. api_key_file wins over env and auth_provider
    s1 = SummaryConfig(api_key_file=str(key_file), api_key_env="MY_SUMMARY_KEY", auth_provider="myprov")
    assert resolve_summary_api_key(s1, auth_json_path=auth_json) == ("from-file-secret", "loaded")

    # 2. missing api_key_file returns ("", "missing") rather than falling through
    s1_miss = SummaryConfig(api_key_file=str(tmp_path / "missing.txt"), api_key_env="MY_SUMMARY_KEY")
    assert resolve_summary_api_key(s1_miss, auth_json_path=auth_json) == ("", "missing")

    # 3. api_key_env wins over auth_provider
    s2 = SummaryConfig(api_key_env="MY_SUMMARY_KEY", auth_provider="myprov")
    assert resolve_summary_api_key(s2, auth_json_path=auth_json) == ("from-env-secret", "loaded")

    s2_miss = SummaryConfig(api_key_env="UNSET_SUMMARY_KEY_XYZ", auth_provider="myprov")
    assert resolve_summary_api_key(s2_miss, auth_json_path=auth_json) == ("", "missing")

    # 4. auth_provider fallback
    s3 = SummaryConfig(auth_provider="myprov")
    assert resolve_summary_api_key(s3, auth_json_path=auth_json) == ("from-auth-secret", "loaded")

    s3_miss = SummaryConfig(auth_provider="unknown-prov")
    assert resolve_summary_api_key(s3_miss, auth_json_path=auth_json) == ("", "missing")

    # 5. nothing configured -> unconfigured
    assert resolve_summary_api_key(SummaryConfig(), auth_json_path=auth_json) == ("", "unconfigured")

    # CLI `team config set --summary-*` and `team config show` redaction
    cfg_path = tmp_path / "team.toml"
    rc_set = cli.main(
        [
            "config",
            "set",
            "--no-summary-enabled",
            "--summary-api-url",
            "https://llm.example.test/v1/chat/completions",
            "--summary-model",
            "qwen-fast",
            "--summary-api-key-file",
            str(key_file),
            "--summary-api-key-env",
            "MY_SUMMARY_KEY",
            "--summary-auth-provider",
            "myprov",
            "--summary-max-turns",
            "6",
            "--summary-timeout-sec",
            "60",
            "--json",
        ],
        cfg=TeamConfig(),
        config_path=cfg_path,
    )
    assert rc_set == 0
    set_out = json.loads(capsys.readouterr().out)
    assert "from-file-secret" not in json.dumps(set_out)
    assert set_out["config"]["summary"] == {
        "enabled": False,
        "background_journal": True,
        "api_url": "https://llm.example.test/v1/chat/completions",
        "model": "qwen-fast",
        "api_key_file": str(key_file),
        "api_key_env": "MY_SUMMARY_KEY",
        "auth_provider": "myprov",
        "max_turns": 6,
        "timeout_sec": 60,
        "api_key_status": "loaded",
    }

    reloaded = load_config(cfg_path)
    assert cli.main(["config", "show"], cfg=reloaded) == 0
    show_txt = capsys.readouterr().out
    assert "summary:" in show_txt
    assert "model = qwen-fast" in show_txt
    assert "api_key_status = loaded" in show_txt
    assert "from-file-secret" not in show_txt

    # Empty summary.model displays inherited shepherd model in `config show`
    assert cli.main(["config", "show"], cfg=TeamConfig(shepherd=ShepherdConfig(model="custom/shepherd"))) == 0
    inherit_txt = capsys.readouterr().out
    assert "model = (inherit shepherd: custom/shepherd)" in inherit_txt


def test_detect_harness_foreground_labels_and_idle_shell_skip() -> None:
    assert detect_harness({"agent": "zsh", "foreground": {"name": "opencode", "argv": ["opencode"]}}) == "opencode"
    assert detect_harness({"agent": "zsh", "foreground": {"name": "node", "argv": ["pi", "--model", "m1"]}}) == "pi"
    assert (
        detect_harness({"agent": "zsh", "foreground": {"name": "node", "argv": ["node", "/usr/local/bin/claude"]}})
        == "claude"
    )
    assert (
        detect_harness({"agent": "zsh", "foreground": {"name": "zsh", "argv": ["-zsh"]}, "title": "api-server"}) == ""
    )
    assert detect_harness({"agent": "bash", "foreground": {"name": "bash", "argv": ["bash"]}}) == ""
    assert detect_harness({"agent": "zsh", "labels": {"team.harness": "codex"}}) == "codex"
    assert detect_harness({"agent": "agy"}) == "agy"
    # Boundary matching must reject substring false positives like "pipeline"
    assert _token_to_harness("/home/dev/work/pipeline/server.js") == ""
    assert (
        detect_harness(
            {"agent": "zsh", "foreground": {"name": "node", "argv": ["node", "/home/dev/work/pipeline/server.js"]}}
        )
        == ""
    )
    assert _token_to_harness("/opt/tools/@mariozechner/pi-coding-agent/bin/cli.js") == "pi"


def test_extract_pi_session_maps_and_parent_id_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "runtime"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    map_dir = rt_dir / "herdr-pi"
    map_dir.mkdir(parents=True)

    # 1. hc-<bare_id> with branching parentId tree (abandoned branch vs active branch)
    s1 = tmp_path / "s1.jsonl"
    _write_pi_jsonl(
        s1,
        [
            {"id": "1", "parentId": None, "message": {"role": "user", "content": "Refactor auth module"}},
            {
                "id": "2a",
                "parentId": "1",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "ABANDONED BRANCH REPLY"}]},
            },
            {
                "id": "2b",
                "parentId": "1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Updated token validator"},
                        {"type": "toolCall", "name": "bash", "arguments": {"command": "pytest -q"}},
                    ],
                },
            },
            {"id": "3", "parentId": "2b", "message": {"role": "user", "content": "Now run lint"}},
        ],
    )
    _write_pi_map(map_dir, "hc-t1", s1, pid=101, hc_terminal_id="t1")

    # 2. <fg_pid> JSON entry with matching PID
    s2 = tmp_path / "s2.jsonl"
    _write_pi_jsonl(
        s2,
        [
            {"id": "10", "parentId": None, "message": {"role": "user", "content": "Fix parser bug"}},
            {
                "id": "11",
                "parentId": "10",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "Patched parser"}]},
            },
        ],
    )
    _write_pi_map(map_dir, "2222", s2, pid=2222)

    # 3. CWD fallback under ~/.pi/agent/sessions/--<encoded-cwd>--/ preserving dots
    cwd3 = str(tmp_path / "github.com" / "org" / "repo-pi")
    Path(cwd3).mkdir(parents=True)
    pi_primary_enc = _encode_pi_session_dir(cwd3)
    s3_dir = tmp_path / ".pi" / "agent" / "sessions" / pi_primary_enc
    s3 = s3_dir / "latest.jsonl"
    _write_pi_jsonl(
        s3,
        [{"message": {"role": "user", "content": "Add unit tests"}}],
    )

    # 4. Fallback to dot-replaced encoding when primary dir does not exist
    cwd4 = str(tmp_path / "github.com" / "org" / "legacy-pi")
    Path(cwd4).mkdir(parents=True)
    s4_dir = tmp_path / ".pi" / "agent" / "sessions" / pi_dir_candidates(cwd4)[1]
    s4 = s4_dir / "legacy.jsonl"
    _write_pi_jsonl(s4, [{"message": {"role": "user", "content": "Legacy dot fallback"}}])

    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "t1",
                    "bare_id": "t1",
                    "harness": "pi",
                    "pid": 100,
                    "fg_pid": 101,
                    "cwd": "",
                    "status": "working",
                },
                {
                    "address": "t2",
                    "bare_id": "t2",
                    "harness": "pi",
                    "pid": 200,
                    "fg_pid": 2222,
                    "cwd": "",
                    "status": "idle",
                },
                {"address": "t3", "bare_id": "t3", "harness": "pi", "pid": 300, "fg_pid": 0, "cwd": cwd3, "status": ""},
                {"address": "t4", "bare_id": "t4", "harness": "pi", "pid": 400, "fg_pid": 0, "cwd": cwd4, "status": ""},
            ],
        }
    )
    assert "ABANDONED BRANCH REPLY" not in out["t1"]["transcript"]
    assert "Refactor auth module" in out["t1"]["transcript"]
    assert "Updated token validator" in out["t1"]["transcript"]
    assert "bash(pytest -q)" in out["t1"]["transcript"]
    assert "Now run lint" in out["t1"]["transcript"]
    assert "Patched parser" in out["t2"]["transcript"]
    assert "Add unit tests" in out["t3"]["transcript"]
    assert "Legacy dot fallback" in out["t4"]["transcript"]


def test_extract_claude_sessions_pid_cwd_and_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd1 = str(tmp_path / "repo-a")
    cwd2 = str(tmp_path / "repo-b")
    Path(cwd1).mkdir()
    Path(cwd2).mkdir()

    sessions_dir = tmp_path / ".claude" / "sessions"
    sessions_dir.mkdir(parents=True)
    projects_dir = tmp_path / ".claude" / "projects"

    sid1 = "sess-claude-1"
    (sessions_dir / "555.json").write_text(json.dumps({"pid": 555, "sessionId": sid1, "cwd": cwd1}), encoding="utf-8")
    p1 = projects_dir / encode_claude_project_dir(cwd1) / f"{sid1}.jsonl"
    _write_pi_jsonl(
        p1,
        [
            {
                "type": "user",
                "message": {"role": "user", "content": "<task-notification>ignore me</task-notification>"},
            },
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta prompt ignore"}},
            {
                "type": "assistant",
                "isSidechain": True,
                "message": {"role": "assistant", "content": [{"type": "text", "text": "sidechain ignore"}]},
            },
            {"type": "user", "message": {"role": "user", "content": "Implement cache layer"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Added LRU cache"},
                        {"type": "tool_use", "name": "Edit", "input": {"file_path": "cache.py"}},
                    ],
                },
            },
        ],
    )

    p2 = projects_dir / encode_claude_project_dir(cwd2) / "fallback.jsonl"
    _write_pi_jsonl(
        p2,
        [
            {"type": "user", "message": {"role": "user", "content": "<bash-stdout>ok</bash-stdout>"}},
            {"type": "user", "message": {"role": "user", "content": "Audit SQL queries"}},
        ],
    )

    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "c1",
                    "bare_id": "c1",
                    "harness": "claude",
                    "pid": 555,
                    "fg_pid": 0,
                    "cwd": cwd1,
                    "status": "idle",
                },
                {
                    "address": "c2",
                    "bare_id": "c2",
                    "harness": "claude",
                    "pid": 666,
                    "fg_pid": 0,
                    "cwd": cwd2,
                    "status": "working",
                },
            ],
        }
    )
    t1 = out["c1"]["transcript"]
    assert "ignore me" not in t1
    assert "meta prompt ignore" not in t1
    assert "sidechain ignore" not in t1
    assert "Implement cache layer" in t1
    assert "Added LRU cache" in t1
    assert "Edit(cache.py)" in t1
    assert "Audit SQL queries" in out["c2"]["transcript"]
    assert "<bash-stdout>" not in out["c2"]["transcript"]


def test_extract_codex_sqlite_and_rollout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd = str(tmp_path / "codex-repo")
    Path(cwd).mkdir()

    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True)
    rollout_vs = codex_dir / "rollout-vs.jsonl"
    rollout_cli = codex_dir / "rollout-cli.jsonl"
    _write_pi_jsonl(
        rollout_vs,
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "UserMessage", "content": [{"type": "text", "text": "Build summary CLI"}]},
                },
            },
            {
                "type": "event_msg",
                "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": "uv run pytest"}},
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "McpToolCall", "server": "beads", "tool": "list_issues"},
                },
            },
            {
                "type": "event_msg",
                "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": "CLI subcommand ready"}},
            },
        ],
    )
    _write_pi_jsonl(rollout_cli, [{"type": "item_completed", "item": {"type": "UserMessage", "text": "Wrong thread"}}])

    db_path = codex_dir / "state_5.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT, archived INTEGER, updated_at INTEGER)"
    )
    conn.execute("INSERT INTO threads VALUES ('t-cli', ?, ?, 'cli', 0, 200)", (str(rollout_cli), cwd))
    conn.execute("INSERT INTO threads VALUES ('t-vs', ?, ?, 'vscode', 0, 300)", (str(rollout_vs), cwd))
    conn.commit()
    conn.close()

    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "cx1",
                    "bare_id": "cx1",
                    "harness": "codex",
                    "pid": 1,
                    "fg_pid": 2,
                    "cwd": cwd,
                    "status": "done",
                }
            ],
        }
    )
    tr = out["cx1"]["transcript"]
    assert "Build summary CLI" in tr
    assert "exec(uv run pytest)" in tr
    assert "mcp:beads/list_issues" in tr
    assert "CLI subcommand ready" in tr
    assert "Wrong thread" not in tr

    # Newer CLI thread beats older vscode thread, and parses response_item + event_msg formats
    cwd_cli = str(tmp_path / "codex-cli-repo")
    Path(cwd_cli).mkdir()
    rollout_old_vs = codex_dir / "rollout-old-vs.jsonl"
    rollout_new_cli = codex_dir / "rollout-new-cli.jsonl"
    _write_pi_jsonl(
        rollout_old_vs, [{"type": "item_completed", "item": {"type": "UserMessage", "text": "Stale vscode thread"}}]
    )
    _write_pi_jsonl(
        rollout_new_cli,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<environment_context>skip</environment_context>"}],
                },
            },
            {"type": "event_msg", "payload": {"type": "user_message", "message": "Optimize worker pool"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "shell_command",
                    "arguments": {"command": "pytest tests/test_hub.py"},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Pool tuned to 8 threads"}],
                },
            },
        ],
    )
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO threads VALUES ('t-old-vs', ?, ?, 'vscode', 0, 100)", (str(rollout_old_vs), cwd_cli))
    conn.execute("INSERT INTO threads VALUES ('t-new-cli', ?, ?, 'cli', 0, 500)", (str(rollout_new_cli), cwd_cli))
    conn.commit()
    conn.close()

    out_cli = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "cx2",
                    "bare_id": "cx2",
                    "harness": "codex",
                    "pid": 1,
                    "fg_pid": 2,
                    "cwd": cwd_cli,
                    "status": "working",
                }
            ],
        }
    )
    tr_cli = out_cli["cx2"]["transcript"]
    assert "Stale vscode thread" not in tr_cli
    assert "<environment_context>" not in tr_cli
    assert "Optimize worker pool" in tr_cli
    assert "shell_command(pytest tests/test_hub.py)" in tr_cli
    assert "Pool tuned to 8 threads" in tr_cli


def test_extract_agy_lsof_lock_and_transcript(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    conv = "conv-1234"
    lock_path = tmp_path / ".gemini" / "antigravity-cli" / "presence" / f"{conv}.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("", encoding="utf-8")

    transcript_path = (
        tmp_path / ".gemini" / "antigravity" / "brain" / conv / ".system_generated" / "logs" / "transcript.jsonl"
    )
    _write_pi_jsonl(
        transcript_path,
        [
            {"type": "USER_INPUT", "text": "<META>ctx</META>\n<USER_REQUEST>\nFix layout grid\n</USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "text": "Adjusted flex columns"},
        ],
    )

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        if argv[:2] == ["lsof", "-Fn"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"p777\nn{lock_path}\n", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "a1",
                    "bare_id": "a1",
                    "harness": "agy",
                    "pid": 777,
                    "fg_pid": 0,
                    "cwd": "",
                    "status": "idle",
                }
            ],
        }
    )
    assert "Fix layout grid" in out["a1"]["transcript"]
    assert "<USER_REQUEST>" not in out["a1"]["transcript"]
    assert "<META>" not in out["a1"]["transcript"]
    assert "Adjusted flex columns" in out["a1"]["transcript"]


def test_extract_opencode_sqlite_and_sig_cache_hit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    cwd = str(tmp_path / "oc-repo")
    Path(cwd).mkdir()

    db_path = tmp_path / "share" / "opencode" / "opencode.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE session (id TEXT, parent_id TEXT, time_archived INTEGER, directory TEXT, time_updated INTEGER)"
    )
    conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    conn.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    conn.execute("INSERT INTO session VALUES ('s-archived', NULL, 999, ?, 500)", (cwd,))
    conn.execute("INSERT INTO session VALUES ('s-child', 's-main', NULL, ?, 600)", (cwd,))
    conn.execute("INSERT INTO session VALUES ('s-main', NULL, NULL, ?, 400)", (cwd,))
    conn.execute("INSERT INTO message VALUES ('m1', 's-main', 1, ?)", (json.dumps({"role": "user"}),))
    conn.execute("INSERT INTO message VALUES ('m2', 's-main', 2, ?)", (json.dumps({"role": "assistant"}),))
    conn.execute(
        "INSERT INTO part VALUES ('p1', 'm1', 's-main', 1, ?)",
        (json.dumps({"type": "text", "text": "Profile query speed"}),),
    )
    conn.execute(
        "INSERT INTO part VALUES ('p2', 'm2', 's-main', 2, ?)",
        (json.dumps({"type": "tool", "tool": "bash", "state": {"input": {"command": "hyperfine"}}}),),
    )
    conn.execute(
        "INSERT INTO part VALUES ('p3', 'm2', 's-main', 3, ?)",
        (json.dumps({"type": "text", "text": "Measured 12ms latency"}),),
    )
    conn.commit()
    conn.close()

    expected_sig = f"{db_path}#s-main:400"
    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "oc1",
                    "bare_id": "oc1",
                    "harness": "opencode",
                    "pid": 1,
                    "fg_pid": 2,
                    "cwd": cwd,
                    "status": "idle",
                    "cached_sig": "",
                }
            ],
        }
    )
    assert out["oc1"]["sig"] == expected_sig
    assert "Profile query speed" in out["oc1"]["transcript"]
    assert "bash(hyperfine)" in out["oc1"]["transcript"]
    assert "Measured 12ms latency" in out["oc1"]["transcript"]

    hit = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "oc1",
                    "bare_id": "oc1",
                    "harness": "opencode",
                    "pid": 1,
                    "fg_pid": 2,
                    "cwd": cwd,
                    "status": "idle",
                    "cached_sig": expected_sig,
                }
            ],
        }
    )
    assert hit["oc1"] == {"unchanged": True, "sig": expected_sig}


def test_extract_dots_and_spaces_cwd_pi_and_claude(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd_primary = str(tmp_path / "org.v2" / "My Repo.work")
    cwd_legacy = str(tmp_path / "org.v2" / "Legacy Repo.work")
    Path(cwd_primary).mkdir(parents=True)
    Path(cwd_legacy).mkdir(parents=True)

    pi_sessions = tmp_path / ".pi" / "agent" / "sessions"
    primary_enc, _ = pi_dir_candidates(cwd_primary)
    _, legacy_enc = pi_dir_candidates(cwd_legacy)
    _write_pi_jsonl(
        pi_sessions / primary_enc / "s1.jsonl", [{"message": {"role": "user", "content": "Primary spaced dot"}}]
    )
    _write_pi_jsonl(
        pi_sessions / legacy_enc / "s2.jsonl", [{"message": {"role": "user", "content": "Legacy spaced dot"}}]
    )

    claude_dir = tmp_path / ".claude" / "projects" / encode_claude_project_dir(cwd_primary)
    _write_pi_jsonl(
        claude_dir / "c1.jsonl", [{"type": "user", "message": {"role": "user", "content": "Claude spaced dot"}}]
    )

    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "p1",
                    "bare_id": "p1",
                    "harness": "pi",
                    "pid": 1,
                    "fg_pid": 0,
                    "cwd": cwd_primary,
                    "status": "idle",
                },
                {
                    "address": "p2",
                    "bare_id": "p2",
                    "harness": "pi",
                    "pid": 2,
                    "fg_pid": 0,
                    "cwd": cwd_legacy,
                    "status": "idle",
                },
                {
                    "address": "c1",
                    "bare_id": "c1",
                    "harness": "claude",
                    "pid": 3,
                    "fg_pid": 0,
                    "cwd": cwd_primary,
                    "status": "idle",
                },
            ],
        }
    )
    assert "Primary spaced dot" in out["p1"]["transcript"]
    assert "Legacy spaced dot" in out["p2"]["transcript"]
    assert "Claude spaced dot" in out["c1"]["transcript"]


def test_c131_pi_map_security_rejects_spoofed_maps_both_readers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import sys

    from herdr_team._summary_extract import _ext_find_pi_verified
    from herdr_team.prompt_parsers._jsonl_probes import _probe_pi
    from herdr_team.prompt_parsers.jsonl import _remote_probe_script
    from herdr_team.session_readers import build_remote_reader_script
    from herdr_team.session_writers import build_remote_writer_script
    from herdr_team.summaries import _remote_extractor_script

    if os.name == "nt":
        pytest.skip("POSIX uid/mode/symlink security checks")

    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    rt_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "empty-tmp"))
    (tmp_path / "empty-tmp").mkdir()

    session_file = tmp_path / "real.jsonl"
    _write_pi_jsonl(
        session_file,
        [
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_ok",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "Ok",
                                        "question": "Verified question?",
                                        "options": [{"label": "Yes", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        ],
    )
    map_dir = rt_dir / "herdr-pi"
    item = {"address": "t1", "bare_id": "t1", "harness": "pi", "pid": 100, "fg_pid": 5555, "cwd": ""}
    probe_argv = ["", "", "", json.dumps([5555]), "t1", ""]

    def _both_rejected() -> None:
        assert _ext_find_pi_verified(item) is None
        assert _probe_pi(probe_argv) is None

    # 1. Valid baseline succeeds in both readers
    _write_pi_map(map_dir, "5555", session_file, pid=5555)
    assert _ext_find_pi_verified(item) == session_file
    assert _probe_pi(probe_argv) is not None

    # 2. All 4 sliced remote scripts execute cleanly standalone (no missing imports like stat/re)
    for label, script, payload in (
        ("extractor", _remote_extractor_script(), json.dumps({"max_turns": 3, "force": False, "items": [item]})),
        (
            "reader",
            build_remote_reader_script(),
            json.dumps({"harness": "pi", "bare_id": "t1", "fg_pid": 5555, "cwd": ""}),
        ),
        (
            "writer",
            build_remote_writer_script(),
            json.dumps({"harness": "invalid", "turns": []}),
        ),
    ):
        proc = subprocess.run(
            [sys.executable, "-c", script], input=payload, capture_output=True, text=True, check=False
        )
        assert proc.returncode == 0, f"{label} failed: {proc.stderr}"
        if label == "extractor":
            assert json.loads(proc.stdout)["t1"]["session_verified"] is True
        elif label == "reader":
            assert json.loads(proc.stdout)["session_verified"] is True
    probe_proc = subprocess.run(
        [sys.executable, "-c", _remote_probe_script("_probe_pi"), *probe_argv],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_proc.returncode == 0, probe_proc.stderr
    assert json.loads(probe_proc.stdout)["tool_use_id"] == "call_ok"

    # 3. Plain-text path rejected
    (map_dir / "5555").write_text(f"{session_file}\n", encoding="utf-8")
    os.chmod(map_dir / "5555", 0o600)
    _both_rejected()

    # 4. Insecure file modes (group/world readable/writable) rejected
    _write_pi_map(map_dir, "5555", session_file, pid=5555)
    for bad_file_mode in (0o620, 0o622, 0o644, 0o666):
        os.chmod(map_dir / "5555", bad_file_mode)
        _both_rejected()
    os.chmod(map_dir / "5555", 0o600)

    # 5. Insecure directory modes rejected
    for bad_dir_mode in (0o720, 0o755, 0o777):
        os.chmod(map_dir, bad_dir_mode)
        _both_rejected()
    os.chmod(map_dir, 0o700)

    # 6. Invalid PID / wrong hcTerminalId / stale PID / oversized JSON rejected
    for name, body in (
        ("5555", json.dumps({"sessionFile": str(session_file)})),
        ("5555", json.dumps({"sessionFile": str(session_file), "pid": True})),
        ("5555", json.dumps({"sessionFile": str(session_file), "pid": 9999})),
        ("5555", json.dumps({"sessionFile": str(session_file), "pid": 5555, "pad": "x" * 70000})),
        ("5555", "{bad json"),
        ("hc-t1", json.dumps({"sessionFile": str(session_file), "pid": 9999, "hcTerminalId": "t1"})),
        ("hc-t1", json.dumps({"sessionFile": str(session_file), "pid": 5555, "hcTerminalId": "other"})),
    ):
        (map_dir / "5555").unlink(missing_ok=True)
        (map_dir / "hc-t1").unlink(missing_ok=True)
        (map_dir / name).write_text(body, encoding="utf-8")
        os.chmod(map_dir / name, 0o600)
        _both_rejected()

    # 7. Dead PID with empty pids rejected on hc-<id>
    (map_dir / "5555").unlink(missing_ok=True)
    _write_pi_map(map_dir, "hc-t1", session_file, pid=999999, hc_terminal_id="t1")
    assert _ext_find_pi_verified({**item, "pid": 0, "fg_pid": 0}) is None
    assert _probe_pi(["", "", "", "[]", "t1", ""]) is None
    (map_dir / "hc-t1").unlink(missing_ok=True)

    # 8. Symlinked target session file rejected
    sym_target = tmp_path / "sym-session.jsonl"
    sym_target.symlink_to(session_file)
    _write_pi_map(map_dir, "5555", sym_target, pid=5555)
    _both_rejected()

    # 9. Symlinked map file rejected
    (map_dir / "5555").unlink()
    real_map = tmp_path / "real-map.json"
    real_map.write_text(json.dumps({"sessionFile": str(session_file), "pid": 5555}), encoding="utf-8")
    os.chmod(real_map, 0o600)
    (map_dir / "5555").symlink_to(real_map)
    _both_rejected()
    (map_dir / "5555").unlink()

    # 10. Symlinked herdr-pi directory rejected
    real_dir = tmp_path / "real-herdr-pi"
    _write_pi_map(real_dir, "5555", session_file, pid=5555)
    map_dir.rmdir()
    map_dir.symlink_to(real_dir)
    _both_rejected()
    map_dir.unlink()

    # 11. Foreign UID rejected (simulated via os.fstat/os.lstat wrapper)
    _write_pi_map(map_dir, "5555", session_file, pid=5555)
    orig_fstat = os.fstat
    foreign_uid = os.getuid() + 1

    class _FakeStat:
        def __init__(self, real: os.stat_result) -> None:
            self.st_mode = real.st_mode
            self.st_size = real.st_size
            self.st_uid = foreign_uid

    monkeypatch.setattr(os, "fstat", lambda fd: _FakeStat(orig_fstat(fd)))
    _both_rejected()


def test_c133_codex_resume_argv_roundtrip_build_harness_argv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team._herdr_harness import build_harness_argv
    from herdr_team._summary_extract import _ext_find_codex_argv_tid
    from herdr_team.agents import AgentProfile

    tid = "01950000-0000-7000-8000-000000001234"
    cases: list[dict[str, Any]] = [
        {
            "thinking": "",
            "bypass_permissions": False,
            "groups": [],
            "enforce_groups": False,
            "extra_args": (),
            "task": None,
        },
        {
            "thinking": "high",
            "bypass_permissions": True,
            "groups": [],
            "enforce_groups": False,
            "extra_args": (),
            "task": "Fix bug",
        },
        {
            "thinking": "max",
            "bypass_permissions": True,
            "groups": ["read", "command"],
            "enforce_groups": True,
            "extra_args": (
                "-c",
                "foo=bar",
                "--profile",
                "work",
                "--add-dir",
                "/tmp/extra",
                "--enable",
                "web_search",
                "--output-last-message",
                "/tmp/last.txt",
                "--full-auto",
            ),
            "task": "Review PR",
        },
    ]
    for opts in cases:
        profile = AgentProfile(
            slug="coder",
            name="Coder",
            role="coder",
            description="desc",
            harness="codex",
            model="gpt-5.3-codex",
            thinking=opts["thinking"],
            bypass_permissions=opts["bypass_permissions"],
            groups=opts["groups"],
            enforce_groups=opts["enforce_groups"],
            extra_args=opts["extra_args"],
        )
        argv = build_harness_argv(profile, 'System "prompt"', opts["task"], resume_session=tid)
        assert argv[:3] == ["codex", "resume", "--no-daemon"]
        assert _ext_find_codex_argv_tid({"fg_argv": argv}) == tid

    # Edge cases: --last, pre-resume options, `--` separator, node launcher, prompt mentioning resume
    assert _ext_find_codex_argv_tid({"fg_argv": ["codex", "resume", "--no-daemon", "--last"]}) == ""
    assert _ext_find_codex_argv_tid({"fg_argv": ["codex", "--model", "gpt-5.3-codex", "resume", tid]}) == tid
    assert _ext_find_codex_argv_tid({"fg_argv": ["codex", "resume", "--model=gpt-5", "--", tid]}) == tid
    assert _ext_find_codex_argv_tid({"fg_argv": ["node", "/usr/local/bin/codex", "resume", "--no-daemon", tid]}) == tid
    assert _ext_find_codex_argv_tid({"fg_argv": ["codex", "--no-daemon", "-m", "gpt-5", "please resume work"]}) == ""

    # End-to-end verified session binding with real build_harness_argv output in shared cwd
    monkeypatch.setenv("HOME", str(tmp_path))
    shared_cwd = str(tmp_path / "shared-codex")
    Path(shared_cwd).mkdir()
    codex_dir = tmp_path / ".codex"
    (codex_dir / "sessions").mkdir(parents=True)
    r1 = codex_dir / "sessions" / "rollout-1.jsonl"
    r2 = codex_dir / "sessions" / "rollout-2.jsonl"
    _write_pi_jsonl(r1, [{"type": "event_msg", "payload": {"type": "user_message", "message": "Bound codex run"}}])
    _write_pi_jsonl(r2, [{"type": "event_msg", "payload": {"type": "user_message", "message": "Other peer run"}}])
    conn = sqlite3.connect(codex_dir / "state_5.sqlite")
    conn.execute(
        "CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT, archived INTEGER, updated_at INTEGER)"
    )
    conn.execute("INSERT INTO threads VALUES (?, ?, ?, 'cli', 0, 200)", (tid, str(r1), shared_cwd))
    conn.execute("INSERT INTO threads VALUES ('tid-peer', ?, ?, 'cli', 0, 100)", (str(r2), shared_cwd))
    conn.commit()
    conn.close()

    argv_bound = build_harness_argv(
        AgentProfile(slug="coder", name="Coder", role="coder", description="d", harness="codex", model="gpt-5.3-codex"),
        "sys",
        "Continue",
        resume_session=tid,
    )
    out = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {"address": "cx1", "harness": "codex", "fg_argv": argv_bound, "cwd": shared_cwd},
                {"address": "cx2", "harness": "codex", "cwd": shared_cwd},
            ],
        }
    )
    assert out["cx1"]["session_verified"] is True
    assert "Bound codex run" in out["cx1"]["transcript"]
    assert out["cx2"]["session_verified"] is False
    assert out["cx2"]["transcript"] == ""
