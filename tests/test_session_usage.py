"""Unit and probe tests for `herdr_team.session_usage`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_parse_pi_usage_and_compaction(tmp_path: Path) -> None:
    from herdr_team.session_usage import infer_context_window, parse_session_usage

    path = tmp_path / "pi-session.jsonl"
    _write_jsonl(
        path,
        [
            {"type": "session", "id": "pi-1", "cwd": "/repo"},
            {
                "type": "message",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "Start task"}],
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input": 1000,
                        "output": 200,
                        "cacheRead": 5000,
                        "cacheWrite": 300,
                        "totalTokens": 6500,
                    },
                },
            },
            {"type": "compaction", "summary": "Compacted early turns"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input": 2000,
                        "output": 400,
                        "cacheRead": 10000,
                        "cacheWrite": 500,
                        "totalTokens": 12900,
                        "reasoning": 0,
                    },
                },
            },
        ],
    )

    usage = parse_session_usage("pi", path, model="claude-sonnet-4-5")
    stat = path.stat()

    assert usage["harness"] == "pi"
    assert usage["session_path"] == str(path)
    # Excludes cacheRead: (1000 + 300 + 200) + (2000 + 500 + 400)
    assert usage["new_tokens"] == 4400
    # Includes cacheRead: 6500 + 12900
    assert usage["total_tokens"] == 19400
    # Latest assistant turn: input + cacheRead + cacheWrite
    assert usage["context_tokens"] == 12500
    assert usage["compactions"] == 1
    assert usage["file_mtime_ns"] == stat.st_mtime_ns
    assert usage["file_size"] == stat.st_size
    assert infer_context_window("codex", "gpt-5", reported=200_000) == 200_000
    assert infer_context_window("pi", "unknown-unmapped-model") == 0


def test_parse_claude_dedups_streaming_message_ids_and_counts_compact_boundary(tmp_path: Path) -> None:
    from herdr_team.session_usage import parse_session_usage

    primary = tmp_path / "claude-primary.jsonl"
    _write_jsonl(
        primary,
        [
            {
                "type": "assistant",
                "message": {
                    "id": "msg-1",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 500,
                        "cache_read_input_tokens": 8000,
                        "output_tokens": 10,
                    },
                },
            },
            {
                "type": "assistant",
                "message": {
                    "id": "msg-1",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 500,
                        "cache_read_input_tokens": 8000,
                        "output_tokens": 250,
                    },
                },
            },
            {"type": "system", "subtype": "compact_boundary"},
            {
                "type": "user",
                "isCompactSummary": True,
                "message": {"role": "user", "content": "Summary after compact"},
            },
            {
                "type": "assistant",
                "message": {
                    "id": "msg-2",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 1200,
                        "cache_creation_input_tokens": 300,
                        "cache_read_input_tokens": 12000,
                        "output_tokens": 150,
                    },
                },
            },
        ],
    )

    usage = parse_session_usage("claude", primary, model="claude-sonnet-4-5")
    assert usage["harness"] == "claude"
    # Deduped msg-1 (1000+500+250=1750) + msg-2 (1200+300+150=1650)
    assert usage["new_tokens"] == 3400
    assert usage["total_tokens"] == 3400 + 8000 + 12000
    assert usage["context_tokens"] == 1200 + 300 + 12000
    # compact_boundary present -> isCompactSummary does NOT double-count
    assert usage["compactions"] == 1

    legacy = tmp_path / "claude-legacy.jsonl"
    _write_jsonl(
        legacy,
        [
            {
                "type": "user",
                "isCompactSummary": True,
                "message": {"role": "user", "content": "First legacy compact"},
            },
            {
                "type": "user",
                "isCompactSummary": True,
                "message": {"role": "user", "content": "Second legacy compact"},
            },
            {
                "type": "assistant",
                "message": {
                    "id": "msg-l1",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 500,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 1000,
                        "output_tokens": 100,
                    },
                },
            },
        ],
    )
    legacy_usage = parse_session_usage("claude", legacy)
    assert legacy_usage["compactions"] == 2


def test_parse_codex_token_count_and_drop_fallback(tmp_path: Path) -> None:
    from herdr_team.session_usage import parse_session_usage

    explicit_path = tmp_path / "codex-explicit.jsonl"
    _write_jsonl(
        explicit_path,
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 120000, "cached_input_tokens": 90000},
                        "last_token_usage": {"input_tokens": 50000},
                        "model_context_window": 200000,
                    },
                },
            },
            {"type": "event_msg", "payload": {"type": "context_compacted"}},
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 150000, "cached_input_tokens": 110000},
                        "last_token_usage": {"input_tokens": 20000},
                        "model_context_window": 200000,
                    },
                },
            },
        ],
    )

    usage = parse_session_usage("codex", explicit_path, model="gpt-5")
    assert usage["harness"] == "codex"
    assert usage["total_tokens"] == 150000
    assert usage["new_tokens"] == 40000
    assert usage["context_tokens"] == 20000
    assert usage["context_window"] == 200000
    assert usage["context_pct"] == 10.0
    assert usage["compactions"] == 1

    fallback_path = tmp_path / "codex-fallback.jsonl"
    _write_jsonl(
        fallback_path,
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 10000, "cached_input_tokens": 15000},
                        "last_token_usage": {"input_tokens": 40000},
                        "model_context_window": 200000,
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 140000, "cached_input_tokens": 20000},
                        "last_token_usage": {"input_tokens": 15000},
                        "model_context_window": 200000,
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 260000, "cached_input_tokens": 25000},
                        "last_token_usage": {"input_tokens": 120000},
                        "model_context_window": 200000,
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 300000, "cached_input_tokens": 30000},
                        "last_token_usage": {"input_tokens": 40000},
                        "model_context_window": 200000,
                    },
                },
            },
        ],
    )

    fb_usage = parse_session_usage("codex", fallback_path)
    # Only the 120000 -> 40000 drop counts (40000 -> 15000 is below 50000 threshold).
    assert fb_usage["compactions"] == 1
    assert fb_usage["new_tokens"] == 270000

    clamped_path = tmp_path / "codex-clamped.jsonl"
    _write_jsonl(
        clamped_path,
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 1000, "cached_input_tokens": 5000},
                        "last_token_usage": {"input_tokens": 500},
                        "model_context_window": 200000,
                    },
                },
            }
        ],
    )
    clamped = parse_session_usage("codex", clamped_path)
    assert clamped["new_tokens"] == 0


def test_parse_agy_transcript_clamps_cache_read_and_detects_compaction(tmp_path: Path) -> None:
    from herdr_team.session_usage import parse_session_usage

    explicit_path = tmp_path / "agy-explicit.jsonl"
    _write_jsonl(
        explicit_path,
        [
            {
                "type": "PLANNER_RESPONSE",
                "input_tokens": "1000",
                "cache_read_tokens": "1500",
                "output_tokens": "200",
            },
            {"type": "COMPACTION", "summary": "checkpointed"},
            {
                "type": "PLANNER_RESPONSE",
                "input_tokens": 60000,
                "cache_read_tokens": 10000,
                "output_tokens": 300,
            },
        ],
    )

    usage = parse_session_usage("agy", explicit_path)
    assert usage["harness"] == "agy"
    # Row 1: max(0, 1000 - 1500) + 200 = 200; Row 2: max(0, 60000 - 10000) + 300 = 50300
    assert usage["new_tokens"] == 50500
    assert usage["total_tokens"] == (1000 + 200) + (60000 + 300)
    assert usage["context_tokens"] == 60000
    assert usage["compactions"] == 1

    drop_path = tmp_path / "agy-drop.jsonl"
    _write_jsonl(
        drop_path,
        [
            {
                "type": "PLANNER_RESPONSE",
                "input_tokens": 80000,
                "cache_read_tokens": 20000,
                "output_tokens": 100,
            },
            {
                "type": "PLANNER_RESPONSE",
                "input_tokens": 30000,
                "cache_read_tokens": 5000,
                "output_tokens": 50,
            },
        ],
    )
    drop_usage = parse_session_usage("agy", drop_path)
    assert drop_usage["compactions"] == 1
    assert drop_usage["new_tokens"] == (60000 + 100) + (25000 + 50)
    assert drop_usage["total_tokens"] == 80100 + 30050
    assert drop_usage["context_tokens"] == 30000


def test_incremental_cache_hit_append_and_truncation_reset(tmp_path: Path) -> None:
    from herdr_team.session_usage import parse_session_usage

    path = tmp_path / "pi-inc.jsonl"
    cache: dict[str, Any] = {}
    turn1 = {
        "type": "message",
        "message": {
            "role": "assistant",
            "usage": {"input": 100, "output": 50, "cacheRead": 200, "cacheWrite": 25, "totalTokens": 375},
        },
    }
    turn2 = {
        "type": "message",
        "message": {
            "role": "assistant",
            "usage": {"input": 300, "output": 100, "cacheRead": 400, "cacheWrite": 50, "totalTokens": 850},
        },
    }
    _write_jsonl(path, [turn1])

    first = parse_session_usage("pi", path, cache=cache)
    assert first["new_tokens"] == 175
    assert first["total_tokens"] == 375
    assert first["context_tokens"] == 325

    hit = parse_session_usage("pi", path, cache=cache)
    assert hit == first
    assert (hit["file_mtime_ns"], hit["file_size"]) == (first["file_mtime_ns"], first["file_size"])

    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(turn2) + "\n")

    appended = parse_session_usage("pi", path, cache=cache)
    assert appended["new_tokens"] == 175 + 450
    assert appended["total_tokens"] == 375 + 850
    assert appended["context_tokens"] == 750
    assert appended["file_size"] > first["file_size"]

    # Truncate and rewrite with smaller content -> prior totals must be discarded.
    small_turn = {
        "type": "message",
        "message": {
            "role": "assistant",
            "usage": {"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 15},
        },
    }
    _write_jsonl(path, [small_turn])

    reset = parse_session_usage("pi", path, cache=cache)
    assert reset["new_tokens"] == 15
    assert reset["total_tokens"] == 15
    assert reset["context_tokens"] == 10
    assert reset["compactions"] == 0
    assert reset["file_size"] < appended["file_size"]


def _seed_claude_session_and_proc(
    home: Path,
    repo: Path,
    *,
    fg_pid: int,
    session_id: str,
    proc_text: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
) -> Path:
    proc_path = repo / ".agent" / "project" / "PROC-Bead-Workflow.md"
    proc_path.parent.mkdir(parents=True, exist_ok=True)
    proc_path.write_text(proc_text, encoding="utf-8")

    sess_dir = home / ".claude" / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (sess_dir / f"{fg_pid}.json").write_text(
        json.dumps({"pid": fg_pid, "sessionId": session_id, "cwd": str(repo)}),
        encoding="utf-8",
    )

    proj_dir = home / ".claude" / "projects" / encode_claude_project_dir(str(repo))
    jsonl_path = proj_dir / f"{session_id}.jsonl"
    _write_jsonl(
        jsonl_path,
        [
            {
                "type": "assistant",
                "message": {
                    "id": "msg-probe-1",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": input_tokens,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": cache_read_tokens,
                        "output_tokens": output_tokens,
                    },
                },
            }
        ],
    )
    return jsonl_path


def test_probe_local_and_remote_collect_repo_proc_md(tmp_path: Path) -> None:
    from herdr_team.session_usage import probe_local_runs_usage, probe_remote_runs_usage

    local_home = tmp_path / "local-home"
    local_repo = tmp_path / "local-repo"
    local_marker = "LOCAL_PROC_MARKER_981"
    _seed_claude_session_and_proc(
        local_home,
        local_repo,
        fg_pid=4242,
        session_id="sess-local-1",
        proc_text=f"# Bead Workflow\n{local_marker}\n",
        input_tokens=1500,
        output_tokens=250,
        cache_read_tokens=4000,
    )
    local_runs = [
        {
            "id": "run-local-1",
            "agent": "coder",
            "machine": "local",
            "terminal": "local/t1",
            "harness": "claude",
            "model": "claude-sonnet-4-5",
            "repo": str(local_repo),
            "worktree": str(local_repo),
            "status": "running",
        }
    ]
    local_terms = {
        "local/t1": {
            "address": "local/t1",
            "cwd": str(local_repo),
            "pid": 4242,
            "foreground": {"pid": 4242, "argv": ["claude"]},
        }
    }

    local_usage, local_proc = probe_local_runs_usage(
        local_runs,
        terminals_by_addr=local_terms,
        cache={},
        home=local_home,
    )
    assert "run-local-1" in local_usage
    assert local_usage["run-local-1"]["new_tokens"] == 1750
    assert local_usage["run-local-1"]["total_tokens"] == 5750
    assert local_marker in local_proc[str(local_repo)]

    remote_home = tmp_path / "remote-home"
    remote_repo = tmp_path / "remote-repo"
    remote_marker = "REMOTE_PROC_MARKER_734"
    _seed_claude_session_and_proc(
        remote_home,
        remote_repo,
        fg_pid=7373,
        session_id="sess-remote-1",
        proc_text=f"# Remote Bead Workflow\n{remote_marker}\n",
        input_tokens=2200,
        output_tokens=300,
        cache_read_tokens=6000,
    )
    remote_runs = [
        {
            "id": "run-rem-1",
            "agent": "coder",
            "machine": "dev-box",
            "terminal": "dev-box/t9",
            "harness": "claude",
            "model": "claude-sonnet-4-5",
            "repo": str(remote_repo),
            "worktree": str(remote_repo),
            "status": "running",
            "pid": 7373,
        }
    ]
    recorded_cmds: list[list[str]] = []

    def _exec_remote_locally(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd, timeout
        recorded_cmds.append(list(argv))
        py_idx = next(i for i, tok in enumerate(argv) if tok in ("python3", "python"))
        env = dict(os.environ)
        env["HOME"] = str(remote_home)
        proc = subprocess.run(
            [sys.executable, *argv[py_idx + 1 :]],
            input=input_text,
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        return subprocess.CompletedProcess(argv, proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    rem_usage, rem_proc = probe_remote_runs_usage(
        "dev-box",
        remote_runs,
        runner=_exec_remote_locally,
        timeout=10.0,
    )
    assert any("--on" in cmd and "dev-box" in cmd for cmd in recorded_cmds)
    assert "run-rem-1" in rem_usage
    assert rem_usage["run-rem-1"]["new_tokens"] == 2500
    assert rem_usage["run-rem-1"]["total_tokens"] == 8500
    assert remote_marker in rem_proc[str(remote_repo)]

    def _failing_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="remote unreachable")

    def _timeout_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, timeout=10.0)

    assert probe_remote_runs_usage("dev-box", remote_runs, runner=_failing_runner) == ({}, {})
    assert probe_remote_runs_usage("dev-box", remote_runs, runner=_timeout_runner) == ({}, {})
