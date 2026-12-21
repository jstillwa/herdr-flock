"""Tests for SummaryConfig, multi-harness transcript extraction, LLM summarization, and `team summary`."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli, summaries
from herdr_team.config import (
    SummaryConfig,
    TeamConfig,
)
from herdr_team.herdr import _HC_SCRIPT_MARKER, WINDOWS_ARGV_LIMIT
from herdr_team.summaries import (
    _remote_extractor_script,
    extract_terminal_batch,
    load_summary_cache,
    summarize_fleet,
)
from tests._summary_fixtures import (
    MockSummaryHcRunner,
    _encode_pi_session_dir,
    _setup_pi_llm_env,
    _write_pi_jsonl,
    _write_pi_map,
)


def test_batched_remote_extraction_and_cli_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    s_local = tmp_path / "local.jsonl"
    _write_pi_jsonl(s_local, [{"message": {"role": "user", "content": "Local work"}}])
    _write_pi_map(rt_dir / "herdr-pi", "hc-t1", s_local, pid=10, hc_terminal_id="t1")

    hc = MockSummaryHcRunner(
        [
            {
                "address": "t1",
                "name": "local-pi",
                "state": "live",
                "agent": "pi",
                "status": "idle",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 10},
            },
            {
                "address": "dev-host-1/r1",
                "name": "remote-1",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "where": "dev-host-1",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 20},
            },
            {
                "address": "dev-host-1/r2",
                "name": "remote-2",
                "state": "live",
                "agent": "claude",
                "status": "blocked",
                "where": "dev-host-1",
                "status_msg": "Approve?",
                "foreground": {"name": "claude", "argv": ["claude"], "pid": 30},
            },
        ]
    )
    hc.machines = [{"name": "dev-host-1", "state": "connected"}]

    exec_calls: list[tuple[list[str], str | None]] = []

    def fake_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        exec_calls.append((argv, input_text))
        assert input_text is not None
        # The generated extractor no longer rides in argv (it exceeds Windows' 32767-char
        # command-line limit); it is framed on stdin ahead of the JSON payload.
        script, marker, rest = input_text.partition(_HC_SCRIPT_MARKER)
        assert marker, "stdin must carry the framed script ahead of the payload"
        assert len(script) > WINDOWS_ARGV_LIMIT, "extractor script should exceed the argv limit"
        # argv is the full `hc exec ... -- python3 -c <bootstrap>` command; only the
        # bootstrap after `--` reaches the target's command line, and it must stay small.
        prog = argv[argv.index("--") + 1 :] if "--" in argv else argv
        assert prog[0] == "python3" and "-c" in prog, prog[:3]
        assert len(" ".join(prog)) < WINDOWS_ARGV_LIMIT, "target command line must stay under the limit"
        payload = json.loads(rest)
        addrs = sorted(i["address"] for i in payload["items"])
        assert addrs == ["core:dev-host-1-core/r1", "core:dev-host-1-core/r2"]
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps(
                {
                    "core:dev-host-1-core/r1": {
                        "unchanged": False,
                        "sig": "r1:1:1",
                        "transcript": "USER: Remote task 1",
                        "heuristic": {"task": "Remote task 1", "done": "Running tests", "now": "Working on task"},
                    },
                    "core:dev-host-1-core/r2": {
                        "unchanged": False,
                        "sig": "r2:1:1",
                        "transcript": "USER: Remote task 2",
                        "heuristic": {"task": "Remote task 2", "done": "Edited router", "now": "Waiting on human"},
                    },
                }
            ),
            stderr="",
        )

    hc.exec_handler = fake_exec
    cache_path = tmp_path / "cache" / "summaries.json"
    res = summarize_fleet(TeamConfig(), no_llm=True, hc_runner=hc, cache_path=cache_path)
    assert len(exec_calls) == 1
    assert exec_calls[0][0][:6] == ["hc", "exec", "--on", "dev-host-1", "-i", "--"]
    assert res["count"] == 3

    # Remote `hc exec` failure preserves cached remote summaries and surfaces top-level + item error
    def failing_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        del input_text
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ssh connection refused")

    hc.exec_handler = failing_exec
    res_remote_err = summarize_fleet(TeamConfig(), no_llm=True, force=True, hc_runner=hc, cache_path=cache_path)
    assert "core:dev-host-1-core: ssh connection refused" in res_remote_err["error"]
    by_addr = {it["address"]: it for it in res_remote_err["items"]}
    assert by_addr["core:dev-host-1-core/r1"]["task"] == "Remote task 1"
    assert by_addr["core:dev-host-1-core/r1"]["cached"] is True
    assert "ssh connection refused" in by_addr["core:dev-host-1-core/r1"]["error"]
    assert load_summary_cache(cache_path)["core:dev-host-1-core/r1"]["task"] == "Remote task 1"

    # Restore working exec_handler for CLI checks
    hc.exec_handler = fake_exec

    # Verify the serialized remote extractor script executes cleanly standalone via stdin
    remote_payload = json.dumps(
        {
            "max_turns": 3,
            "force": False,
            "items": [
                {
                    "address": "t1",
                    "bare_id": "t1",
                    "harness": "pi",
                    "pid": 10,
                    "fg_pid": 10,
                    "cwd": "",
                    "status": "idle",
                    "status_msg": "",
                    "cached_sig": "",
                }
            ],
        }
    )
    ext_script = tmp_path / "remote_extractor.py"
    ext_script.write_text(_remote_extractor_script(), encoding="utf-8")
    remote_proc = subprocess.run(
        [sys.executable, str(ext_script)],
        input=remote_payload,
        capture_output=True,
        text=True,
        check=False,
    )
    assert remote_proc.returncode == 0
    assert "Local work" in json.loads(remote_proc.stdout)["t1"]["transcript"]

    # CLI `team summary` human, --cached, and JSON modes
    rc_json = cli.main(["summary", "--local", "--no-llm", "--json"], cfg=TeamConfig(), hc_runner=hc)
    assert rc_json == 0
    cli_json = json.loads(capsys.readouterr().out)
    assert cli_json["count"] == 1
    assert cli_json["items"][0]["address"] == "core:local-core-1/t1"

    rc_cached = cli.main(["summary", "--cached", "--json"], cfg=TeamConfig(), hc_runner=hc)
    assert rc_cached == 0
    cli_cached = json.loads(capsys.readouterr().out)
    assert cli_cached["cached_only"] is True
    assert cli_cached["count"] == 1

    rc_txt = cli.main(["summary", "--machine", "dev-host-1", "--no-llm"], cfg=TeamConfig(), hc_runner=hc)
    assert rc_txt == 0
    txt_out = capsys.readouterr().out
    assert "remote-1 (dev-host-1) | pi | core:dev-host-1-core/r1" in txt_out
    assert "Task: Remote task 1" in txt_out
    assert "Done: Edited router" in txt_out
    assert "Now: Waiting on human" in txt_out


def test_dual_cwd_fallback_in_summarize_fleet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "empty-rt"))

    fg_cwd = str(tmp_path / "worktree-sub")
    term_cwd = str(tmp_path / "github.com" / "org" / "main-repo")
    Path(fg_cwd).mkdir(parents=True)
    Path(term_cwd).mkdir(parents=True)

    pi_dir = tmp_path / ".pi" / "agent" / "sessions" / _encode_pi_session_dir(term_cwd)
    _write_pi_jsonl(pi_dir / "sess.jsonl", [{"message": {"role": "user", "content": "Found via terminal cwd"}}])

    hc = MockSummaryHcRunner(
        [
            {
                "address": "t-dual",
                "name": "dual",
                "state": "live",
                "agent": "pi",
                "cwd": term_cwd,
                "status": "idle",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 99, "cwd": fg_cwd},
            },
        ]
    )
    res = summarize_fleet(TeamConfig(), no_llm=True, hc_runner=hc, cache_path=tmp_path / "cache.json")
    assert res["count"] == 1
    assert res["items"][0]["task"] == "Found via terminal cwd"


def test_llm_non_object_json_root_and_bad_choices_isolate_per_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    s1 = tmp_path / "pi1.jsonl"
    s2 = tmp_path / "pi2.jsonl"
    _write_pi_jsonl(s1, [{"id": "1", "parentId": None, "message": {"role": "user", "content": "First terminal task"}}])
    _write_pi_jsonl(s2, [{"id": "1", "parentId": None, "message": {"role": "user", "content": "Second terminal task"}}])
    _write_pi_map(rt_dir / "herdr-pi", "hc-t1", s1, pid=101, hc_terminal_id="t1")
    _write_pi_map(rt_dir / "herdr-pi", "hc-t2", s2, pid=102, hc_terminal_id="t2")

    hc = MockSummaryHcRunner(
        [
            {
                "address": "t1",
                "name": "worker-1",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 101, "cwd": str(tmp_path)},
            },
            {
                "address": "t2",
                "name": "worker-2",
                "state": "live",
                "agent": "pi",
                "status": "idle",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 102, "cwd": str(tmp_path)},
            },
        ]
    )
    monkeypatch.setenv("TEST_SUMMARY_KEY", "llm-secret-token")
    cfg_llm = TeamConfig(
        summary=SummaryConfig(
            enabled=True,
            api_url="https://llm.example.test/v1/chat/completions",
            model="cerebras/qwen-3.8-27b",
            api_key_env="TEST_SUMMARY_KEY",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][0]["content"]
        if "First terminal task" in prompt:
            # HTTP 200 with array JSON root (previously raised AttributeError on .get and crashed fleet)
            return httpx.Response(200, json=[{"unexpected": "array"}])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "Task: Second task LLM\nDone: Checked state\nNow: Waiting for user"}}
                ]
            },
        )

    cache_path = tmp_path / "cache" / "summaries.json"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)

    assert res["count"] == 2
    by_addr = {it["address"]: it for it in res["items"]}
    it1 = by_addr["core:local-core-1/t1"]
    it2 = by_addr["core:local-core-1/t2"]
    assert it1["mode"] == "heuristic"
    assert it1["task"] == "First terminal task"
    assert it1["llm_error"] == "LlmResponseError"
    assert it2["mode"] == "llm"
    assert it2["task"] == "Second task LLM"

    # Also verify non-list choices and unexpected exception isolation in fut.result()
    def handler_bad_choices(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content.decode("utf-8"))["messages"][0]["content"]
        if "First terminal task" in prompt:
            return httpx.Response(200, json={"choices": "not-a-list"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Task: Second OK\nDone: Done\nNow: Idle"}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(handler_bad_choices)) as client:
        res2 = summarize_fleet(cfg_llm, force=True, hc_runner=hc, http_client=client, cache_path=cache_path)
    by_addr2 = {it["address"]: it for it in res2["items"]}
    assert by_addr2["core:local-core-1/t1"]["mode"] == "heuristic"
    assert by_addr2["core:local-core-1/t1"]["llm_error"]
    assert by_addr2["core:local-core-1/t2"]["mode"] == "llm"


def test_status_change_and_no_llm_invalidate_cached_now_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s1, cache_path, hc, cfg_llm = _setup_pi_llm_env(tmp_path, monkeypatch)
    hc.terminals[0]["status"] = "working"

    prompts_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content.decode("utf-8"))["messages"][0]["content"]
        prompts_seen.append(prompt)
        if "blocked" in prompt:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    "Task: Add healthcheck\nDone: Added /healthz\n"
                                    "Now: Waiting on approval\nStep: Added /healthz route"
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                "Task: Add healthcheck\nDone: Added /healthz\n"
                                "Now: Working on tests\nStep: Started healthcheck"
                            )
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res1 = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert res1["items"][0]["mode"] == "llm"
        assert res1["items"][0]["now"] == "Working on tests"
        assert [e["text"] for e in res1["items"][0]["journal"]] == ["Started healthcheck"]
        assert len(prompts_seen) == 1

        # Same transcript & status -> cache hit
        res_hit = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert res_hit["items"][0]["cached"] is True
        assert len(prompts_seen) == 1

        # Status-only change while transcript_sig is unchanged -> 0 LLM calls, deterministic Now update, journal intact
        hc.terminals[0]["status"] = {"state": "blocked", "msg": "Confirm push?"}
        res_status_only = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert len(prompts_seen) == 1, "status-only change must NOT burn an LLM call"
        assert res_status_only["items"][0]["cached"] is True
        assert res_status_only["items"][0]["status"] == "blocked"
        assert res_status_only["items"][0]["now"] == "Waiting on human: Confirm push?"
        assert [e["text"] for e in res_status_only["items"][0]["journal"]] == ["Started healthcheck"]

        # When transcript DOES change later, status is passed inside <untrusted_data label="status">
        _write_pi_jsonl(
            s1,
            [
                {"id": "1", "parentId": None, "message": {"role": "user", "content": "Add healthcheck"}},
                {
                    "id": "2",
                    "parentId": "1",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "Implemented /healthz"}]},
                },
            ],
        )
        res_tr_change = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert len(prompts_seen) == 2
        assert "Current terminal status: blocked (Confirm push?)" in prompts_seen[-1]
        assert res_tr_change["items"][0]["now"] == "Waiting on approval"
        assert [e["text"] for e in res_tr_change["items"][0]["journal"]] == [
            "Started healthcheck",
            "Added /healthz route",
        ]

        # --no-llm must NOT reuse cached LLM "Waiting on approval" summary, and preserves journal
        hc.terminals[0]["status"] = {"state": "blocked", "msg": "Approve Bash?"}
        res_no_llm = summarize_fleet(cfg_llm, no_llm=True, hc_runner=hc, cache_path=cache_path)
        it_no_llm = res_no_llm["items"][0]
        assert it_no_llm["cached"] is False
        assert it_no_llm["mode"] == "heuristic"
        assert it_no_llm["status"] == "blocked"
        assert "Waiting on human: Approve Bash?" in it_no_llm["now"]
        assert [e["text"] for e in it_no_llm["journal"]] == ["Started healthcheck", "Added /healthz route"]

        # --cached recomputes Now line if status changes on live terminal
        hc.terminals[0]["status"] = "idle"
        res_cached = summarize_fleet(cfg_llm, cached_only=True, hc_runner=hc, cache_path=cache_path)
        assert res_cached["items"][0]["status"] == "idle"
        assert res_cached["items"][0]["now"] == "Waiting for next instruction"
        assert [e["text"] for e in res_cached["items"][0]["journal"]] == [
            "Started healthcheck",
            "Added /healthz route",
        ]


def test_codex_and_opencode_shared_cwd_session_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    shared_cwd = str(tmp_path / "shared-repo")
    Path(shared_cwd).mkdir()

    # Codex: 2 threads in state_5.sqlite for the same cwd
    codex_dir = tmp_path / ".codex"
    (codex_dir / "sessions").mkdir(parents=True)
    r1 = codex_dir / "sessions" / "rollout-1.jsonl"
    r2 = codex_dir / "sessions" / "rollout-2.jsonl"
    _write_pi_jsonl(r1, [{"type": "event_msg", "payload": {"type": "user_message", "message": "Codex session one"}}])
    _write_pi_jsonl(r2, [{"type": "event_msg", "payload": {"type": "user_message", "message": "Codex session two"}}])

    codex_db = codex_dir / "state_5.sqlite"
    c_conn = sqlite3.connect(codex_db)
    c_conn.execute(
        "CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT, archived INTEGER, updated_at INTEGER)"
    )
    c_conn.execute("INSERT INTO threads VALUES ('tid-1', ?, ?, 'cli', 0, 100)", (str(r1), shared_cwd))
    c_conn.execute("INSERT INTO threads VALUES ('tid-2', ?, ?, 'cli', 0, 200)", (str(r2), shared_cwd))
    c_conn.commit()
    c_conn.close()

    # Unverified Codex pair in same cwd -> must NOT both show rollout-2
    cx_ambig = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "cx1",
                    "bare_id": "cx1",
                    "harness": "codex",
                    "pid": 1,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
                {
                    "address": "cx2",
                    "bare_id": "cx2",
                    "harness": "codex",
                    "pid": 2,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
            ],
        }
    )
    assert cx_ambig["cx1"]["transcript"] == ""
    assert cx_ambig["cx2"]["transcript"] == ""

    # Verified via open rollout fd (lsof) and resume argv -> each gets its own session
    def fake_lsof(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        if argv[:2] == ["lsof", "-Fn"] and argv[3] == "901":
            return subprocess.CompletedProcess(argv, 0, stdout=f"p901\nn{r1}\n", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_lsof)
    cx_bound = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "cx1",
                    "bare_id": "cx1",
                    "harness": "codex",
                    "pid": 901,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
                {
                    "address": "cx2",
                    "bare_id": "cx2",
                    "harness": "codex",
                    "pid": 902,
                    "fg_pid": 0,
                    "fg_argv": ["codex", "resume", "tid-2"],
                    "cwd": shared_cwd,
                    "status": "idle",
                },
            ],
        }
    )
    assert "Codex session one" in cx_bound["cx1"]["transcript"]
    assert cx_bound["cx1"]["session_verified"] is True
    assert "Codex session two" in cx_bound["cx2"]["transcript"]
    assert cx_bound["cx2"]["session_verified"] is True

    # OpenCode: 2 sessions in opencode.db for the same cwd
    oc_db = tmp_path / "share" / "opencode" / "opencode.db"
    oc_db.parent.mkdir(parents=True)
    o_conn = sqlite3.connect(oc_db)
    o_conn.execute(
        "CREATE TABLE session (id TEXT, parent_id TEXT, time_archived INTEGER, directory TEXT, time_updated INTEGER)"
    )
    o_conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    o_conn.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    o_conn.execute("INSERT INTO session VALUES ('oc-s1', NULL, NULL, ?, 100)", (shared_cwd,))
    o_conn.execute("INSERT INTO session VALUES ('oc-s2', NULL, NULL, ?, 200)", (shared_cwd,))
    o_conn.execute("INSERT INTO message VALUES ('m1', 'oc-s1', 1, ?)", (json.dumps({"role": "user"}),))
    o_conn.execute("INSERT INTO message VALUES ('m2', 'oc-s2', 1, ?)", (json.dumps({"role": "user"}),))
    o_conn.execute(
        "INSERT INTO part VALUES ('p1', 'm1', 'oc-s1', 1, ?)", (json.dumps({"type": "text", "text": "OpenCode alpha"}),)
    )
    o_conn.execute(
        "INSERT INTO part VALUES ('p2', 'm2', 'oc-s2', 1, ?)", (json.dumps({"type": "text", "text": "OpenCode beta"}),)
    )
    o_conn.commit()
    o_conn.close()

    # Unverified pair -> neither clones oc-s2
    oc_ambig = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "oc1",
                    "bare_id": "oc1",
                    "harness": "opencode",
                    "pid": 1,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
                {
                    "address": "oc2",
                    "bare_id": "oc2",
                    "harness": "opencode",
                    "pid": 2,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
            ],
        }
    )
    assert oc_ambig["oc1"]["transcript"] == ""
    assert oc_ambig["oc2"]["transcript"] == ""

    # Verified via -s / --session -> isolated per terminal; unverified peer won't steal claimed latest session
    oc_bound = extract_terminal_batch(
        {
            "max_turns": 3,
            "items": [
                {
                    "address": "oc1",
                    "bare_id": "oc1",
                    "harness": "opencode",
                    "pid": 1,
                    "fg_pid": 0,
                    "fg_argv": ["opencode", "-s", "oc-s1"],
                    "cwd": shared_cwd,
                    "status": "idle",
                },
                {
                    "address": "oc2",
                    "bare_id": "oc2",
                    "harness": "opencode",
                    "pid": 2,
                    "fg_pid": 0,
                    "fg_argv": ["opencode", "--session=oc-s2"],
                    "cwd": shared_cwd,
                    "status": "idle",
                },
                {
                    "address": "oc3",
                    "bare_id": "oc3",
                    "harness": "opencode",
                    "pid": 3,
                    "fg_pid": 0,
                    "cwd": shared_cwd,
                    "status": "idle",
                },
            ],
        }
    )
    assert "OpenCode alpha" in oc_bound["oc1"]["transcript"]
    assert oc_bound["oc1"]["session_verified"] is True
    assert "OpenCode beta" in oc_bound["oc2"]["transcript"]
    assert oc_bound["oc2"]["session_verified"] is True
    assert oc_bound["oc3"]["transcript"] == ""


def test_summary_terminal_flag_scopes_extract_and_preserves_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    s_local1 = tmp_path / "l1.jsonl"
    s_local2 = tmp_path / "l2.jsonl"
    _write_pi_jsonl(s_local1, [{"message": {"role": "user", "content": "Local one initial"}}])
    _write_pi_jsonl(s_local2, [{"message": {"role": "user", "content": "Local two initial"}}])
    _write_pi_map(rt_dir / "herdr-pi", "hc-t1", s_local1, pid=10, hc_terminal_id="t1")
    _write_pi_map(rt_dir / "herdr-pi", "hc-t2", s_local2, pid=11, hc_terminal_id="t2")

    hc = MockSummaryHcRunner(
        [
            {
                "address": "t1",
                "name": "local-1",
                "state": "live",
                "agent": "pi",
                "status": "idle",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 10},
            },
            {
                "address": "t2",
                "name": "local-2",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 11},
            },
            {
                "address": "dev-host-1/r1",
                "name": "remote-1",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "where": "dev-host-1",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 20},
            },
        ]
    )
    hc.machines = [{"name": "dev-host-1", "state": "connected"}]

    remote_calls: list[list[str]] = []

    def fake_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        assert input_text is not None
        _, _, rest = input_text.partition(_HC_SCRIPT_MARKER)
        payload = json.loads(rest)
        remote_calls.append([i["address"] for i in payload["items"]])
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps(
                {
                    "core:dev-host-1-core/r1": {
                        "unchanged": False,
                        "sig": f"r1:{len(remote_calls)}",
                        "transcript": "USER: Remote task",
                        "heuristic": {"task": f"Remote pass {len(remote_calls)}", "done": "Step", "now": "Working"},
                    }
                }
            ),
            stderr="",
        )

    hc.exec_handler = fake_exec
    cache_path = tmp_path / "cache" / "summaries.json"

    # Populate full fleet cache first
    full = summarize_fleet(TeamConfig(), no_llm=True, hc_runner=hc, cache_path=cache_path)
    assert full["count"] == 3
    assert len(remote_calls) == 1
    assert set(load_summary_cache(cache_path).keys()) == {
        "core:local-core-1/t1",
        "core:local-core-1/t2",
        "core:dev-host-1-core/r1",
    }

    # Update local t1 transcript and target ONLY local/t1 -> remote must NOT be called, t2 & r1 stay in cache
    _write_pi_jsonl(
        s_local1,
        [
            {"message": {"role": "user", "content": "Local one initial"}},
            {"message": {"role": "assistant", "content": [{"type": "text", "text": "Finished step two"}]}},
        ],
    )
    hc.calls.clear()
    res_t1 = summarize_fleet(
        TeamConfig(), terminal="local/t1", force=True, no_llm=True, hc_runner=hc, cache_path=cache_path
    )
    assert res_t1["count"] == 1
    assert res_t1["items"][0]["address"] == "core:local-core-1/t1"
    assert res_t1["items"][0]["done"] == "Finished step two"
    assert len(remote_calls) == 1, "targeting local terminal must not run remote extraction"
    get_calls = [c for c in hc.calls if c[:2] == ["hc", "get"]]
    assert len(get_calls) == 1 and get_calls[0][2] == "t1"
    cache_after = load_summary_cache(cache_path)
    assert set(cache_after.keys()) == {
        "core:local-core-1/t1",
        "core:local-core-1/t2",
        "core:dev-host-1-core/r1",
    }
    assert cache_after["core:local-core-1/t1"]["done"] == "Finished step two"
    assert cache_after["core:local-core-1/t2"]["task"] == "Local two initial"
    assert cache_after["core:dev-host-1-core/r1"]["task"] == "Remote pass 1"

    # Bare local ID ("t2") and canonical remote ID ("core:dev-host-1-core/r1") both resolve via TerminalIndex
    res_t2 = summarize_fleet(TeamConfig(), terminal="t2", no_llm=True, hc_runner=hc, cache_path=cache_path)
    assert res_t2["count"] == 1
    assert res_t2["items"][0]["address"] == "core:local-core-1/t2"

    res_r1 = summarize_fleet(
        TeamConfig(),
        terminal="core:dev-host-1-core/r1",
        force=True,
        no_llm=True,
        hc_runner=hc,
        cache_path=cache_path,
    )
    assert res_r1["count"] == 1
    assert res_r1["items"][0]["task"] == "Remote pass 2"
    assert len(remote_calls) == 2

    # --cached combined with --terminal filters cached response across aliases
    res_cached_t1 = summarize_fleet(TeamConfig(), cached_only=True, terminal="t1", hc_runner=hc, cache_path=cache_path)
    assert res_cached_t1["cached_only"] is True
    assert res_cached_t1["count"] == 1
    assert res_cached_t1["items"][0]["address"] == "core:local-core-1/t1"

    res_cached_r1 = summarize_fleet(
        TeamConfig(), cached_only=True, terminal="dev-host-1/r1", hc_runner=hc, cache_path=cache_path
    )
    assert res_cached_r1["count"] == 1
    assert res_cached_r1["items"][0]["address"] == "core:dev-host-1-core/r1"

    # Unknown terminal returns empty without evicting existing cache
    res_missing = summarize_fleet(
        TeamConfig(), terminal="does-not-exist", no_llm=True, hc_runner=hc, cache_path=cache_path
    )
    assert res_missing["count"] == 0
    assert res_missing["items"] == []
    assert len(load_summary_cache(cache_path)) == 3

    # CLI `team summary --terminal <addr> --no-llm --json`
    rc_cli = cli.main(
        ["summary", "--terminal", "dev-host-1/r1", "--no-llm", "--json"],
        cfg=TeamConfig(),
        hc_runner=hc,
    )
    assert rc_cli == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["count"] == 1
    assert cli_out["items"][0]["address"] == "core:dev-host-1-core/r1"


def test_background_mode_cooldown_and_verified_only_journal_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))
    verified_dir = tmp_path / "proj-verified"
    unverified_dir = tmp_path / "proj-unverified"
    verified_dir.mkdir()
    unverified_dir.mkdir()

    # Verified Pi session (via herdr-pi runtime map)
    s_ver = tmp_path / "verified.jsonl"
    _write_pi_jsonl(s_ver, [{"id": "1", "parentId": None, "message": {"role": "user", "content": "Verified task"}}])
    _write_pi_map(rt_dir / "herdr-pi", "hc-tv", s_ver, pid=101, hc_terminal_id="tv")

    # Unverified Pi session (only via cwd fallback, no herdr-pi entry)
    unver_sess_dir = tmp_path / ".pi" / "agent" / "sessions" / _encode_pi_session_dir(unverified_dir)
    _write_pi_jsonl(
        unver_sess_dir / "dead-old.jsonl",
        [{"id": "1", "parentId": None, "message": {"role": "user", "content": "Old dead session"}}],
    )

    hc = MockSummaryHcRunner(
        [
            {
                "address": "tv",
                "name": "verified-pi",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 101, "cwd": str(verified_dir)},
            },
            {
                "address": "tu",
                "name": "unverified-pi",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 102, "cwd": str(unverified_dir)},
            },
        ]
    )
    monkeypatch.setenv("TEST_SUMMARY_KEY", "llm-secret-token")
    cfg_llm = TeamConfig(
        summary=SummaryConfig(
            enabled=True,
            api_url="https://llm.example.test/v1/chat/completions",
            model="cerebras/qwen-3.8-27b",
            api_key_env="TEST_SUMMARY_KEY",
        )
    )

    clock = ["2026-12-09T12:00:00+00:00"]
    monkeypatch.setattr(summaries, "_utc_iso", lambda: clock[0])

    llm_calls = 0

    prompts_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        prompt = json.loads(request.content.decode("utf-8"))["messages"][0]["content"]
        prompts_seen.append(prompt)
        step = f"Worked on verified step {llm_calls}" if "Verified" in prompt else "Should not append unverified"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": f"Task: Work\nDone: Did stuff\nNow: Working\nStep: {step}"}}]},
        )

    cache_path = tmp_path / "cache" / "summaries.json"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        # 1. background=True with background_journal=False skips ALL LLM calls!
        cfg_bg_off = TeamConfig(
            summary=SummaryConfig(
                enabled=True,
                background_journal=False,
                api_url=cfg_llm.summary.api_url,
                model=cfg_llm.summary.model,
                api_key_env="TEST_SUMMARY_KEY",
            )
        )
        r_bg_off = summarize_fleet(cfg_bg_off, background=True, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert llm_calls == 0
        assert r_bg_off["background_journal"] is False
        assert all(it["mode"] == "heuristic" for it in r_bg_off["items"])

        # 2. background=True with background_journal=True skips unverified session BEFORE LLM egress!
        r1 = summarize_fleet(cfg_llm, background=True, hc_runner=hc, http_client=client, cache_path=cache_path)
        by_addr1 = {it["address"]: it for it in r1["items"]}
        assert llm_calls == 1, "unverified session must never trigger background LLM egress"
        assert by_addr1["core:local-core-1/tv"]["session_verified"] is True
        assert [e["text"] for e in by_addr1["core:local-core-1/tv"]["journal"]] == ["Worked on verified step 1"]
        assert by_addr1["core:local-core-1/tu"]["session_verified"] is False
        assert by_addr1["core:local-core-1/tu"]["mode"] == "heuristic"
        assert by_addr1["core:local-core-1/tu"]["journal"] == []

        # 3. 20s later, transcript changes on verified terminal -> 60s cooldown skips LLM in --background!
        clock[0] = "2026-12-09T12:00:20+00:00"
        _write_pi_jsonl(
            s_ver,
            [
                {"id": "1", "parentId": None, "message": {"role": "user", "content": "Verified task"}},
                {
                    "id": "2",
                    "parentId": "1",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "Turn 2"}]},
                },
            ],
        )
        r2 = summarize_fleet(cfg_llm, background=True, hc_runner=hc, http_client=client, cache_path=cache_path)
        by_addr2 = {it["address"]: it for it in r2["items"]}
        assert llm_calls == 1, "background tick <60s must skip LLM even when transcript changed"
        assert len(by_addr2["core:local-core-1/tv"]["journal"]) == 1

        # 4. 65s later (>60s cooldown elapsed), background tick summarizes the changed transcript!
        clock[0] = "2026-12-09T12:01:05+00:00"
        r3 = summarize_fleet(cfg_llm, background=True, hc_runner=hc, http_client=client, cache_path=cache_path)
        by_addr3 = {it["address"]: it for it in r3["items"]}
        assert llm_calls == 2
        assert len(by_addr3["core:local-core-1/tv"]["journal"]) == 2
        assert by_addr3["core:local-core-1/tu"]["journal"] == []

        # 5. PID change with temporarily unresolved session_id resets journal & omits prior_journal from prompt!
        clock[0] = "2026-12-09T12:03:00+00:00"
        (rt_dir / "herdr-pi" / "hc-tv").unlink()
        hc.terminals[0]["foreground"] = {"name": "pi", "argv": ["pi"], "pid": 999, "cwd": str(tmp_path / "empty-dir")}
        Path(tmp_path / "empty-dir").mkdir()
        r_pid_unres = summarize_fleet(cfg_llm, background=True, hc_runner=hc, http_client=client, cache_path=cache_path)
        assert (
            r_pid_unres["items"][1]["journal"] == []
            or {it["address"]: it for it in r_pid_unres["items"]}["core:local-core-1/tv"]["journal"] == []
        )
        # Even manual run with unresolved session_id must NOT leak old journal into prompt or cache!
        s_fresh = tmp_path / "fresh-dir"
        s_fresh.mkdir()
        s_fresh_file = s_fresh / "sess.jsonl"
        fresh_pi_dir = tmp_path / ".pi" / "agent" / "sessions" / _encode_pi_session_dir(s_fresh)
        _write_pi_jsonl(
            fresh_pi_dir / "new-unver.jsonl",
            [{"id": "1", "parentId": None, "message": {"role": "user", "content": "Fresh PID unverified"}}],
        )
        hc.terminals[0]["foreground"] = {"name": "pi", "argv": ["pi"], "pid": 999, "cwd": str(s_fresh)}
        del s_fresh_file
        prompts_seen.clear()
        r_manual_unver = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
        by_addr_unver = {it["address"]: it for it in r_manual_unver["items"]}
        assert "Worked on verified step" not in prompts_seen[-1]
        assert by_addr_unver["core:local-core-1/tv"]["journal_session_id"] == ""


def test_machine_error_fallback_validates_ownership_and_drops_stale_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    hc = MockSummaryHcRunner(
        [
            {
                "address": "dev-host-1/r1",
                "name": "remote-1",
                "state": "live",
                "agent": "pi",
                "status": "working",
                "where": "dev-host-1",
                "pid": 20,
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 20, "cwd": "/repo/a"},
            },
        ]
    )
    hc.machines = [{"name": "dev-host-1", "state": "connected"}]
    monkeypatch.setenv("TEST_SUMMARY_KEY", "llm-secret-token")
    cfg_llm = TeamConfig(
        summary=SummaryConfig(
            enabled=True,
            api_url="https://llm.example.test/v1/chat/completions",
            model="cerebras/qwen-3.8-27b",
            api_key_env="TEST_SUMMARY_KEY",
        )
    )

    def ok_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        del input_text
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps(
                {
                    "core:dev-host-1-core/r1": {
                        "unchanged": False,
                        "sig": "r1:1:1",
                        "session_id": "/remote/s1.jsonl",
                        "session_verified": True,
                        "transcript": "USER: Remote task",
                        "heuristic": {"task": "Remote task", "done": "Step 1", "now": "Working"},
                    }
                }
            ),
            stderr="",
        )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "Task: Remote task\nDone: Step 1\nNow: Working\nStep: Remote step"}}
                ]
            },
        )

    cache_path = tmp_path / "cache" / "summaries.json"
    hc.exec_handler = ok_exec
    with httpx.Client(transport=httpx.MockTransport(llm_handler)) as client:
        r1 = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
    assert [e["text"] for e in r1["items"][0]["journal"]] == ["Remote step"]

    def failing_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        del input_text
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ssh connection refused")

    hc.exec_handler = failing_exec

    # Same PID/harness/cwd on remote error -> cached journal preserved
    r_same_pid = summarize_fleet(cfg_llm, force=True, hc_runner=hc, cache_path=cache_path)
    assert [e["text"] for e in r_same_pid["items"][0]["journal"]] == ["Remote step"]

    # Changed PID on remote error -> ownership mismatch drops old session's journal!
    hc.terminals[0]["pid"] = 220
    hc.terminals[0]["foreground"] = {"name": "pi", "argv": ["pi"], "pid": 220, "cwd": "/repo/a"}
    r_changed_pid = summarize_fleet(cfg_llm, force=True, hc_runner=hc, cache_path=cache_path)
    it = r_changed_pid["items"][0]
    assert it["journal"] == []
    assert it["journal_updated_at"] == ""
    assert "ssh connection refused" in it["error"]


def test_cached_only_reconciles_clear_epoch_during_hc_ls_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _s1, cache_path, hc, cfg_llm = _setup_pi_llm_env(tmp_path, monkeypatch)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Task: T\nDone: D\nNow: N\nStep: Seeded step"}}]},
        )

    with httpx.Client(transport=httpx.MockTransport(llm_handler)) as client:
        r_seed = summarize_fleet(cfg_llm, hc_runner=hc, http_client=client, cache_path=cache_path)
    assert [e["text"] for e in r_seed["items"][0]["journal"]] == ["Seeded step"]

    in_ls = threading.Event()
    proceed_ls = threading.Event()

    def pausing_ls_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None):
        if len(argv) > 1 and argv[1] == "ls":
            in_ls.set()
            assert proceed_ls.wait(timeout=5)
        return hc(argv, input_text=input_text, cwd=cwd)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_cached = pool.submit(
            summarize_fleet, cfg_llm, cached_only=True, hc_runner=pausing_ls_hc, cache_path=cache_path
        )
        assert in_ls.wait(timeout=5)
        cleared = summarize_fleet(cfg_llm, clear_journal=True, terminal="local/t1", hc_runner=hc, cache_path=cache_path)
        assert cleared["cleared"] is True
        proceed_ls.set()
        res_cached = fut_cached.result()

    assert res_cached["cached_only"] is True
    assert res_cached["items"][0]["journal"] == []
    assert res_cached["items"][0]["journal_updated_at"] == ""


def test_c132_single_terminal_summary_preserves_shared_cwd_peer_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir

    monkeypatch.setenv("HOME", str(tmp_path))
    shared_cwd = str(tmp_path / "shared-claude-repo")
    Path(shared_cwd).mkdir()
    sessions_dir = tmp_path / ".claude" / "sessions"
    sessions_dir.mkdir(parents=True)
    proj_dir = tmp_path / ".claude" / "projects" / encode_claude_project_dir(shared_cwd)
    s_peer = proj_dir / "peer-sess.jsonl"
    _write_pi_jsonl(s_peer, [{"type": "user", "message": {"role": "user", "content": "Secret peer transcript"}}])
    (sessions_dir / "501.json").write_text(
        json.dumps({"pid": 501, "sessionId": "peer-sess", "cwd": shared_cwd}),
        encoding="utf-8",
    )

    remote_cwd = "/srv/shared-remote"
    hc = MockSummaryHcRunner(
        [
            {
                "address": "c_ver",
                "name": "claude-peer",
                "state": "live",
                "agent": "claude",
                "cwd": shared_cwd,
                "status": "working",
                "foreground": {"name": "claude", "argv": ["claude"], "pid": 501, "cwd": shared_cwd},
            },
            {
                "address": "c_unver",
                "name": "claude-unver",
                "state": "live",
                "agent": "claude",
                "cwd": shared_cwd,
                "status": "idle",
                "foreground": {"name": "claude", "argv": ["claude"], "pid": 502, "cwd": shared_cwd},
            },
            {
                "address": "dev-host-1/r_ver",
                "name": "remote-peer",
                "state": "live",
                "agent": "claude",
                "cwd": remote_cwd,
                "status": "working",
                "where": "dev-host-1",
                "foreground": {"name": "claude", "argv": ["claude"], "pid": 601, "cwd": remote_cwd},
            },
            {
                "address": "dev-host-1/r_unver",
                "name": "remote-unver",
                "state": "live",
                "agent": "claude",
                "cwd": remote_cwd,
                "status": "idle",
                "where": "dev-host-1",
                "foreground": {"name": "claude", "argv": ["claude"], "pid": 602, "cwd": remote_cwd},
            },
        ]
    )
    hc.machines = [{"name": "dev-host-1", "state": "connected"}]
    remote_payloads: list[dict[str, Any]] = []

    def fake_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        assert input_text is not None
        _, _, rest = input_text.partition(_HC_SCRIPT_MARKER)
        payload = json.loads(rest)
        remote_payloads.append(payload)
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps(
                {
                    "core:dev-host-1-core/r_unver": {
                        "unchanged": False,
                        "sig": "",
                        "transcript": "",
                        "heuristic": {"task": "(no transcript yet)", "done": "Session started", "now": "Idle"},
                        "session_id": "",
                        "session_verified": False,
                    }
                }
            ),
            stderr="",
        )

    hc.exec_handler = fake_exec
    cache_path = tmp_path / "cache" / "summaries.json"

    # 1. Local single-terminal targeting unverified peer must NOT steal verified peer's session or call remote
    monkeypatch.setenv("TEST_SUMMARY_KEY", "llm-secret-token")
    cfg_llm = TeamConfig(
        summary=SummaryConfig(
            enabled=True,
            api_url="https://llm.example.test/v1/chat/completions",
            model="test-model",
            api_key_env="TEST_SUMMARY_KEY",
        )
    )
    llm_called = False

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal llm_called
        llm_called = True
        return httpx.Response(500, request=request)

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as client:
        res_claimed = summarize_fleet(
            cfg_llm,
            terminal="local/c_unver",
            background=True,
            hc_runner=hc,
            http_client=client,
            cache_path=cache_path,
        )
    assert res_claimed["count"] == 1
    it_claimed = res_claimed["items"][0]
    assert it_claimed["address"] == "core:local-core-1/c_unver"
    assert it_claimed["session_verified"] is False
    assert "Secret peer transcript" not in it_claimed["task"]
    assert llm_called is False
    assert remote_payloads == [], "local single-terminal summary must not query remote hosts"
    assert set(load_summary_cache(cache_path).keys()) == {"core:local-core-1/c_unver"}

    # 2. Both local Claude terminals unverified in same cwd -> blocked_cwds prevents transcript binding
    (sessions_dir / "501.json").unlink()
    res_ambig = summarize_fleet(
        TeamConfig(),
        terminal="local/c_unver",
        force=True,
        no_llm=True,
        hc_runner=hc,
        cache_path=cache_path,
    )
    assert res_ambig["count"] == 1
    assert res_ambig["items"][0]["session_verified"] is False
    assert "Secret peer transcript" not in res_ambig["items"][0]["task"]

    # 3. Remote single-terminal summary ships same-host sibling + target_addresses to remote extractor
    res_rem = summarize_fleet(
        TeamConfig(),
        terminal="dev-host-1/r_unver",
        force=True,
        no_llm=True,
        hc_runner=hc,
        cache_path=cache_path,
    )
    assert res_rem["count"] == 1
    assert len(remote_payloads) == 1
    sent_addrs = sorted(i["address"] for i in remote_payloads[0]["items"])
    assert sent_addrs == ["core:dev-host-1-core/r_unver", "core:dev-host-1-core/r_ver"]
    assert remote_payloads[0]["target_addresses"] == ["core:dev-host-1-core/r_unver"]
