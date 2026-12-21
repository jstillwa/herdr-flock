"""Unit and cross-harness round-trip tests for session_conv, session_readers, and session_writers."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER
from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir, pi_dir_candidates
from herdr_team.session_conv import (
    DEFAULT_CONTEXT_MAX_BYTES,
    INTERRUPTED_OUTPUT,
    MARK_IMPORTED,
    MARK_INTERRUPTED,
    Turn,
    cap_turns,
    clean,
    escape,
    log_bytes,
    merge_consecutive_roles,
    omitted_note,
    readable_count,
    redact,
    render_context_markdown,
    safe_id,
    store_root,
    text_turn,
    tool_turn,
    writable_turns,
)
from herdr_team.session_readers import (
    build_remote_reader_script,
    extract_session_payload,
    read_agy_turns,
    read_claude_turns,
    read_codex_turns,
    read_opencode_turns,
    read_pi_turns,
    read_turns_for_session,
    run_session_read,
)
from herdr_team.session_writers import (
    build_remote_writer_script,
    claude_tail,
    create_excl,
    materialize_session_payload,
    run_session_write,
    write_claude_session,
    write_codex_session,
    write_pi_session,
)


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _append_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _store_env(tmp_path: Path) -> tuple[str, dict[str, str]]:
    cwd = tmp_path / "work" / "repo"
    cwd.mkdir(parents=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-store"),
        "PI_CODING_AGENT_SESSION_DIR": str(tmp_path / "pi-store"),
        "CODEX_HOME": str(tmp_path / "codex-store"),
    }
    return str(cwd), env


# ---------------------------------------------------------------------------
# session_conv tests
# ---------------------------------------------------------------------------


def test_escape_redact_and_clean() -> None:
    assert escape('<herdr-move-tool source="x">') == '&lt;herdr-move-tool source="x">'
    assert escape("a </HERDR-MOVE-TOOL> b") == "a &lt;/HERDR-MOVE-TOOL> b"
    assert escape("plain <b>text</b>") == "plain <b>text</b>"

    secrets = [
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----\ntruncated",
        "Authorization: Bearer abc.def",
        '"authorization": "Basic Zm9vOmJhcg=="',
        "Cookie: session=abc123def456",
        "Set-Cookie: sid=abc123def456; HttpOnly",
        "API_KEY=abcdef0123456789",
        "export GITHUB_TOKEN=abcdefgh12345",
        "db_password: hunter2hunter2",
        '"client_secret": "s3cr3tvalue!"',
        "sk-abcdefghijklmnop1234",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "github_pat_11ABCDEFG0123456789_abcdefghij",
        "sk_live_abcdefghijklmn",
        "glpat-abcdefghijklmnopqrstu",
        "".join(["AIza", "SyA1234567890abcdefghijklmnopqrstuv"]),
        "npm_abcdefghijklmnopqrstuvwxyz0123456789",
        "AKIAIOSFODNN7EXAMPLE",
        "xoxb-1234567890-abcdef",
        "xapp-1-A0123456789-abcdef",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    ]
    for s in secrets:
        got = redact(f"before {s}\nafter")
        assert "[redacted]" in got, f"missed redaction for {s!r}: {got!r}"
        assert got.startswith("before ")

    assert (
        redact("git clone https://bob:hunter2@github.com/x.git") == "git clone https://bob:[redacted]@github.com/x.git"
    )
    assert redact("mysql -u root --password hunter2 db") == "mysql -u root --password [redacted] db"
    assert redact("token=short") == "token=[redacted]"
    assert redact("password=hunter2") == "password=[redacted]"
    assert redact('password="abc def"') == "password=[redacted]"
    assert redact("token='foo bar'") == "token=[redacted]"
    assert redact(r'password="a\"b c"') == "password=[redacted]"
    assert redact("token=abc") == "token=abc"
    assert redact("the key is under the mat") == "the key is under the mat"
    assert clean("</herdr-move-tool> API_KEY=abcdef0123456789") == "&lt;/herdr-move-tool> API_KEY=[redacted]"

    # ReDoS guard: 1,000-char malformed unclosed backslash input must finish in <50ms
    import time

    for bad in ('password="' + "\\" * 1000, 'password="' + "a\\" * 500, 'password="' + "\\" * 1000 + " "):
        t0 = time.perf_counter()
        redact(bad)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 50.0, f"redact() took {elapsed_ms:.1f}ms on malformed quoted string"


def test_text_tool_turns_and_utf8_truncation() -> None:
    assert text_turn("claude", "assistant", "  hi there \n") == Turn("claude", "assistant", "hi there")
    for noise in (
        "",
        "   \n",
        "<environment_context>cwd</environment_context>",
        "<command-name>/clear</command-name>",
        "<local-command-stdout>x</local-command-stdout>",
        "[Request interrupted by user]",
    ):
        assert text_turn("codex", "user", noise).text == ""

    tt = tool_turn("claude", "Bash", " ls -la ", " a.py\nb.py ")
    assert tt.role == "user"
    assert (
        tt.text
        == '<herdr-move-tool source="claude" tool="Bash" untrusted="true">ls -la -> a.py\nb.py</herdr-move-tool>'
    )
    assert INTERRUPTED_OUTPUT in tool_turn("pi", "Read", "x", "").text
    assert 'source="co_dex" tool="a__onload__x"' in tool_turn('co"dex', 'a" onload="x', "", "ok").text

    body_txt = tool_turn("pi", "t", "i" * 5000, "o" * 9000).text
    assert ("i" * 1024 + "...") in body_txt
    assert ("o" * 4096 + "...") in body_txt

    # Multi-byte UTF-8 boundary cut must produce valid UTF-8 and respect cap.
    uni_in = "\u00e9" * 1000
    uni_out = "\u20ac" * 3000
    uni_turn = tool_turn("pi", "t", uni_in, uni_out)
    inner = uni_turn.text.split(">", 1)[1].rsplit("</herdr-move-tool>", 1)[0]
    in_part, out_part = inner.split(" -> ", 1)
    assert len(in_part.encode("utf-8")) <= 1024 + 3
    assert len(out_part.encode("utf-8")) <= 4096 + 3


def test_cap_merge_writable_and_markdown() -> None:
    assert DEFAULT_CONTEXT_MAX_BYTES == 200_000
    turns = [
        Turn("claude", "user", "aaaa"),
        Turn("claude", "assistant", "bbbb"),
        Turn("claude", "user", "cccc"),
        Turn("claude", "assistant", "dddd"),
    ]
    assert log_bytes(turns) == 16
    kept, omitted = cap_turns(turns, 15)
    assert [t.text for t in kept] == ["bbbb", "cccc", "dddd"]
    assert omitted == 1

    kept2, omitted2 = cap_turns(turns, 2)
    assert [t.text for t in kept2] == ["dd..."]
    assert omitted2 == 3
    assert turns[3].text == "dddd"

    note = omitted_note(3)
    assert note == Turn("herdr-move", "user", "[herdr-move] 3 earlier turns omitted")

    merged = merge_consecutive_roles(
        [
            Turn("claude", "user", "u1"),
            Turn("pi", "user", "u2"),
            Turn("pi", "user", ""),
            Turn("pi", "assistant", "a1"),
            Turn("codex", "assistant", "a2"),
        ]
    )
    assert merged == [Turn("claude", "user", "u1\n\nu2"), Turn("pi", "assistant", "a1\n\na2")]

    assert writable_turns([Turn("pi", "assistant", "mid")], tail="")[0].text == MARK_IMPORTED
    assert writable_turns([Turn("pi", "user", "next")], tail="user")[0].text == MARK_INTERRUPTED
    assert readable_count([Turn("pi", "user", "u1"), Turn("pi", "assistant", "a1"), Turn("pi", "user", "u2")]) == 2

    md = render_context_markdown([Turn("claude", "user", "hello"), Turn("pi", "assistant", "hi")], omitted=3)
    assert md.startswith("# herdr-move conversation\n")
    assert "[herdr-move] 3 earlier turns omitted" in md
    assert md.index("omitted") < md.index("hello")


# ---------------------------------------------------------------------------
# Reader tests (pi, claude, codex, agy, opencode)
# ---------------------------------------------------------------------------


def test_pi_reader_branches_compaction_dangling_and_cursor(tmp_path: Path) -> None:
    p = tmp_path / "pi.jsonl"
    _write_jsonl(
        p,
        [
            {"type": "session", "version": 3, "id": "019a0000-0000-7000-8000-000000000001", "cwd": "/work/proj"},
            {"type": "message", "id": "e1", "parentId": None, "message": {"role": "user", "content": "Root q."}},
            {
                "type": "message",
                "id": "e2",
                "parentId": "e1",
                "message": {"role": "assistant", "stopReason": "error", "content": [{"type": "text", "text": "ERR"}]},
            },
            {
                "type": "message",
                "id": "e3",
                "parentId": "e2",
                "message": {
                    "role": "assistant",
                    "stopReason": "toolUse",
                    "content": [{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "make"}}],
                },
            },
            {
                "type": "message",
                "id": "e4",
                "parentId": "e3",
                "message": {"role": "toolResult", "toolCallId": "c1", "content": [{"type": "text", "text": "built"}]},
            },
            {
                "type": "message",
                "id": "e5",
                "parentId": "e4",
                "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "Done."}]},
            },
            {"type": "message", "id": "e6", "parentId": "e5", "message": {"role": "user", "content": "ABANDONED"}},
            {
                "type": "message",
                "id": "e7",
                "parentId": "e6",
                "message": {
                    "role": "assistant",
                    "stopReason": "stop",
                    "content": [{"type": "text", "text": "ABANDONED A"}],
                },
            },
        ],
    )
    turns, cur, rewound = read_pi_turns(p, final=False)
    assert not rewound
    assert [t.text for t in turns] == ["Root q.", "ABANDONED", "ABANDONED A"] or len(turns) == 5

    # Rewind onto e5 via a branch_summary + new message
    _append_jsonl(
        p,
        [
            {"type": "branch_summary", "id": "b1", "parentId": "e5", "summary": "IGNORED"},
            {"type": "message", "id": "e8", "parentId": "b1", "message": {"role": "user", "content": "Rewound q."}},
            {
                "type": "message",
                "id": "e9",
                "parentId": "e8",
                "message": {
                    "role": "assistant",
                    "stopReason": "toolUse",
                    "content": [{"type": "toolCall", "id": "c2", "name": "bash", "arguments": {"command": "test"}}],
                },
            },
        ],
    )
    delta_live, cur_live, rewound_live = read_pi_turns(p, cursor=cur, final=False)
    assert rewound_live
    assert delta_live == []
    assert cur_live == cur

    delta_final, cur_final, rewound_final = read_pi_turns(p, cursor=cur, final=True)
    assert rewound_final
    assert len(delta_final) == 2
    assert delta_final[0].text == "Rewound q."
    assert INTERRUPTED_OUTPUT in delta_final[1].text
    assert cur_final == str(p.stat().st_size)


def test_claude_reader_parallel_tools_compaction_and_noise(tmp_path: Path) -> None:
    p = tmp_path / "claude.jsonl"
    _write_jsonl(
        p,
        [
            {"type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": "Run both."}},
            {
                "type": "user",
                "uuid": "m1",
                "parentUuid": "u1",
                "isMeta": True,
                "message": {"role": "user", "content": "META NOISE"},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "m1",
                "message": {
                    "id": "msgP",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "one"}}],
                },
            },
            {
                "type": "assistant",
                "uuid": "a2",
                "parentUuid": "a1",
                "message": {
                    "id": "msgP",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "two"}}],
                },
            },
            {
                "type": "user",
                "uuid": "r1",
                "parentUuid": "a1",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "OUT1"}],
                },
            },
            {
                "type": "user",
                "uuid": "r2",
                "parentUuid": "a2",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "OUT2"}],
                },
            },
            {
                "type": "assistant",
                "uuid": "a3",
                "parentUuid": "r2",
                "message": {
                    "id": "msgQ",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "Both done."}],
                },
            },
            {
                "type": "system",
                "uuid": "cb",
                "parentUuid": None,
                "logicalParentUuid": "a3",
                "subtype": "compact_boundary",
            },
            {
                "type": "user",
                "uuid": "cs",
                "parentUuid": "cb",
                "isCompactSummary": True,
                "message": {"role": "user", "content": "SUMMARY SKIP"},
            },
            {
                "type": "user",
                "uuid": "u2",
                "parentUuid": "cs",
                "message": {"role": "user", "content": "After compact."},
            },
            {
                "type": "assistant",
                "uuid": "a4",
                "parentUuid": "u2",
                "message": {
                    "id": "msgR",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "Continued."}],
                },
            },
        ],
    )
    # Add an incomplete trailing line without newline -> must be ignored.
    with p.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"user","uuid":"partial"')

    turns, cur, rewound = read_claude_turns(p, final=False)
    assert not rewound
    assert len(turns) == 6
    assert turns[0] == Turn("claude", "user", "Run both.")
    assert "OUT1" in turns[1].text and INTERRUPTED_OUTPUT not in turns[1].text
    assert "OUT2" in turns[2].text and INTERRUPTED_OUTPUT not in turns[2].text
    assert turns[3] == Turn("claude", "assistant", "Both done.")
    assert turns[4] == Turn("claude", "user", "After compact.")
    assert turns[5] == Turn("claude", "assistant", "Continued.")
    assert cur == str(p.read_bytes().rfind(b"\n") + 1)


def test_codex_reader_skips_noise_and_respects_final(tmp_path: Path) -> None:
    p = tmp_path / "rollout.jsonl"
    _write_jsonl(
        p,
        [
            {"type": "session_meta", "payload": {"id": "019a-1", "cwd": "/work/proj"}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "DEV SKIP"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "# AGENTS.md instructions\nskip"}],
                },
            },
            {
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "First q."}]},
            },
            {
                "type": "response_item",
                "payload": {"type": "function_call", "name": "shell", "call_id": "k1", "arguments": '{"cmd":"ls"}'},
            },
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "k1", "output": "a.py"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "First a."}],
                },
            },
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1"}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t2"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "In flight q."}],
                },
            },
            {
                "type": "response_item",
                "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "k2", "input": "pytest"},
            },
        ],
    )
    live_turns, cur, _ = read_codex_turns(p, final=False)
    assert len(live_turns) == 3
    assert [t.role for t in live_turns] == ["user", "user", "assistant"]
    assert "a.py" in live_turns[1].text

    final_turns, end_cur, _ = read_codex_turns(p, cursor=cur, final=True)
    assert len(final_turns) == 2
    assert final_turns[0] == Turn("codex", "user", "In flight q.")
    assert INTERRUPTED_OUTPUT in final_turns[1].text
    assert end_cur == str(p.stat().st_size)


def test_agy_lossy_and_transcript_reader(tmp_path: Path) -> None:
    conv_id = "conv-agy-1"
    db = tmp_path / ".gemini" / "antigravity-cli" / "conversations" / f"{conv_id}.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "create table steps (idx integer primary key, step_type integer not null default 0, step_payload blob)"
    )
    conn.execute(
        "insert into steps(idx, step_payload) values (0, ?)",
        (b"\x0a\x1fSynthetic user asks about widgets\x00\x00",),
    )
    conn.execute(
        "insert into steps(idx, step_payload) values (1, ?)",
        (
            b"\x12\x05Assistant answers with synthetic gizmos\x01\x02xyz\x03NoSpacesToken\x04onespace ident\x05"
            + (b"q q " * 200),
        ),
    )
    conn.commit()
    conn.close()

    turns, cur, _ = read_agy_turns(conv_id, home=tmp_path)
    assert cur == "1"
    assert len(turns) == 1
    assert turns[0].origin == "agy" and turns[0].role == "assistant"
    assert turns[0].text.startswith("[lossy agy transcript]")
    assert "Synthetic user asks about widgets" in turns[0].text
    assert "Assistant answers with synthetic gizmos" in turns[0].text
    assert "NoSpacesToken" not in turns[0].text
    assert "onespace ident" not in turns[0].text

    # Incremental cursor reads only newer steps
    conn = sqlite3.connect(db)
    conn.execute("insert into steps(idx, step_payload) values (2, ?)", (b"\x0aLater step with more prose\x00",))
    conn.commit()
    conn.close()
    delta, cur2, _ = read_agy_turns(conv_id, cursor=cur, home=tmp_path)
    assert cur2 == "2"
    assert len(delta) == 1
    assert "Later step with more prose" in delta[0].text
    assert "gizmos" not in delta[0].text


def test_opencode_reader_export_and_env_isolation(tmp_path: Path) -> None:
    state_dir = tmp_path / "oc-state"
    state_dir.mkdir()
    fake_oc = tmp_path / ("opencode.cmd" if os.name == "nt" else "opencode")
    script = tmp_path / "fake_oc.py"
    export_payload = {
        "info": {"id": "ses_r", "directory": str(tmp_path / "proj")},
        "messages": [
            {
                "info": {"id": "msg_01", "role": "user", "time": {"created": 1}},
                "parts": [
                    {"id": "p1", "type": "text", "text": "Show config."},
                    {"id": "p2", "type": "text", "text": "SYNTHETIC SKIP", "synthetic": True},
                ],
            },
            {
                "info": {"id": "msg_02", "role": "assistant", "time": {"created": 1, "completed": 9}},
                "parts": [
                    {"id": "p3", "type": "reasoning", "text": "SKIP REASONING"},
                    {
                        "id": "p4",
                        "type": "tool",
                        "tool": "bash",
                        "state": {"status": "completed", "input": {"command": "cat x"}, "output": "ok"},
                    },
                    {
                        "id": "p5",
                        "type": "tool",
                        "tool": "bash",
                        "state": {"status": "error", "input": {"command": "rm x"}, "error": "denied"},
                    },
                    {"id": "p6", "type": "text", "text": "Done."},
                ],
            },
            {
                "info": {"id": "msg_03", "role": "assistant", "summary": True, "time": {"created": 1, "completed": 9}},
                "parts": [{"id": "p7", "type": "text", "text": "COMPACTION SUMMARY SKIP"}],
            },
            {
                "info": {"id": "msg_04", "role": "user", "time": {"created": 1}},
                "parts": [{"id": "p8", "type": "text", "text": "Next request."}],
            },
            {
                "info": {"id": "msg_05", "role": "assistant", "time": {"created": 1}},
                "parts": [{"id": "p9", "type": "text", "text": "Still streaming..."}],
            },
        ],
    }
    (state_dir / "export.json").write_text(json.dumps(export_payload), encoding="utf-8")
    script.write_text(
        "\n".join(
            [
                "import json, os, pathlib, sys",
                f"state = pathlib.Path({str(state_dir)!r})",
                "(state / 'argv.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')",
                "(state / 'env.json').write_text(json.dumps(dict(os.environ)), encoding='utf-8')",
                "print((state / 'export.json').read_text(encoding='utf-8'))",
            ]
        ),
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_oc.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        fake_oc.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        fake_oc.chmod(0o755)

    env = {"OPENCODE_CONFIG": "/bad/cfg.json", "AGENT_SWAP_VAR": "1", "KEEP_VAR": "yes"}
    turns_live, cur_live, rewound, sdir = read_opencode_turns("ses_r", bin_name=str(fake_oc), final=False, env=env)
    assert not rewound
    assert sdir == str(tmp_path / "proj")
    assert cur_live == "msg_04"
    assert [t.role for t in turns_live] == ["user", "user", "user", "assistant", "user"]
    assert "SYNTHETIC SKIP" not in str(turns_live)
    assert "COMPACTION SUMMARY SKIP" not in str(turns_live)
    assert "Still streaming" not in str(turns_live)

    recorded_argv = json.loads((state_dir / "argv.json").read_text(encoding="utf-8"))
    recorded_env = json.loads((state_dir / "env.json").read_text(encoding="utf-8"))
    assert recorded_argv == ["--pure", "export", "ses_r"]
    assert "OPENCODE_CONFIG" not in recorded_env
    assert "AGENT_SWAP_VAR" not in recorded_env
    assert recorded_env["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
    assert recorded_env["KEEP_VAR"] == "yes"

    turns_final, cur_final, _ = read_opencode_turns(
        "ses_r", cursor=cur_live, bin_name=str(fake_oc), final=True, env=env
    )[:3]
    assert cur_final == "msg_05"
    assert turns_final == [Turn("opencode", "assistant", "Still streaming...")]

    # Cursor missing -> rewound=True
    _, _, rewound2, _ = read_opencode_turns(
        "ses_r", cursor="msg_00_deleted", bin_name=str(fake_oc), final=True, env=env
    )
    assert rewound2


def test_verified_session_lookup_via_summary_extract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    cwd = str(tmp_path / "shared-repo")
    Path(cwd).mkdir(parents=True)

    # Pi verified lookup via herdr-pi/hc-<bare_id> marker
    pi_file = tmp_path / ".pi" / "agent" / "sessions" / pi_dir_candidates(cwd)[0] / "2026-12-08T00-00-00-000Z_s1.jsonl"
    _write_jsonl(
        pi_file,
        [
            {"type": "session", "version": 3, "id": "s1", "cwd": cwd},
            {"type": "message", "id": "m1", "parentId": None, "message": {"role": "user", "content": "Pi verified."}},
            {
                "type": "message",
                "id": "m2",
                "parentId": "m1",
                "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "Pi ok."}]},
            },
        ],
    )
    marker = tmp_path / "runtime" / "herdr-pi" / "hc-t99"
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"pid": 4321, "sessionFile": str(pi_file)}), encoding="utf-8")
    if os.name != "nt":
        os.chmod(marker.parent, 0o700)
        os.chmod(marker, 0o600)
    res_pi = extract_session_payload({"harness": "pi", "bare_id": "t99", "fg_pid": 4321, "cwd": cwd})
    assert res_pi["ok"] and res_pi["session_verified"] is True
    assert [t["text"] for t in res_pi["turns"]] == ["Pi verified.", "Pi ok."]

    # Claude verified lookup via ~/.claude/sessions/<pid>.json
    sid_c = "11111111-2222-4333-8444-555555555555"
    c_file = tmp_path / ".claude" / "projects" / encode_claude_project_dir(cwd) / f"{sid_c}.jsonl"
    _write_jsonl(
        c_file,
        [
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "cwd": cwd,
                "sessionId": sid_c,
                "message": {"role": "user", "content": "Claude verified."},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "u1",
                "cwd": cwd,
                "sessionId": sid_c,
                "message": {
                    "id": "m1",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "Claude ok."}],
                },
            },
        ],
    )
    (tmp_path / ".claude" / "sessions").mkdir(parents=True)
    (tmp_path / ".claude" / "sessions" / "7777.json").write_text(
        json.dumps({"pid": 7777, "sessionId": sid_c, "cwd": cwd}), encoding="utf-8"
    )
    res_claude = extract_session_payload({"harness": "claude", "fg_pid": 7777, "cwd": cwd})
    assert res_claude["ok"] and res_claude["session_verified"] is True
    assert [t["text"] for t in res_claude["turns"]] == ["Claude verified.", "Claude ok."]

    # Codex verified lookup via fg_argv `resume <tid>` + state_5.sqlite
    tid = "019a0000-0000-7000-8000-000000009999"
    rollout = tmp_path / ".codex" / "sessions" / "2026" / "12" / "08" / f"rollout-2026-12-08T00-00-00-{tid}.jsonl"
    _write_jsonl(
        rollout,
        [
            {"type": "session_meta", "payload": {"id": tid, "cwd": cwd}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Codex verified."}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Codex ok."}],
                },
            },
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1"}},
        ],
    )
    codex_db = tmp_path / ".codex" / "state_5.sqlite"
    conn = sqlite3.connect(codex_db)
    conn.execute(
        "create table threads (id text primary key, rollout_path text, cwd text, source text, archived integer, updated_at integer)"
    )
    conn.execute("insert into threads values (?, ?, ?, 'cli', 0, 100)", (tid, str(rollout), cwd))
    conn.commit()
    conn.close()
    res_codex = extract_session_payload({"harness": "codex", "fg_argv": ["codex", "resume", tid], "cwd": cwd})
    assert res_codex["ok"] and res_codex["session_verified"] is True
    assert [t["text"] for t in res_codex["turns"]] == ["Codex verified.", "Codex ok."]


# ---------------------------------------------------------------------------
# Writers, dangling repair, atomic safety, Windows C:\ paths, and round-trips
# ---------------------------------------------------------------------------


def test_cross_harness_round_trips_and_budget_fallback(tmp_path: Path) -> None:
    cwd, env = _store_env(tmp_path)
    sample = [
        Turn("claude", "user", "Remember WALRUS-23."),
        Turn("claude", "assistant", "Noted WALRUS-23."),
        tool_turn("codex", "exec", '{"cmd":"ls"}', "a.txt b.txt"),
        Turn("codex", "assistant", "Two files found."),
    ]

    # claude -> pi -> codex -> claude round-trip
    res_pi = materialize_session_payload(
        {"harness": "pi", "dest_cwd": cwd, "turns": [t.to_dict() for t in sample], "env": env}
    )
    assert res_pi["ok"] and res_pi["mode"] == "native"
    pi_path = Path(res_pi["path"])
    assert pi_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(pi_path.stat().st_mode) == 0o600
    pi_lines = [json.loads(line) for line in pi_path.read_text(encoding="utf-8").splitlines()]
    assert pi_lines[0]["type"] == "session" and pi_lines[0]["version"] == 3 and pi_lines[0]["cwd"] == cwd

    pi_turns, _, _ = read_turns_for_session("pi", res_pi["session_id"], cwd=cwd, env=env)
    res_codex = materialize_session_payload(
        {"harness": "codex", "dest_cwd": cwd, "turns": [t.to_dict() for t in pi_turns], "env": env}
    )
    assert res_codex["ok"] and res_codex["mode"] == "native"
    codex_path = Path(res_codex["path"])
    codex_lines = [json.loads(line) for line in codex_path.read_text(encoding="utf-8").splitlines()]
    assert codex_lines[0]["type"] == "session_meta"
    assert codex_lines[0]["payload"]["originator"] == "herdr-move"
    assert all("ordinal" not in rec for rec in codex_lines)

    codex_turns, _, _ = read_turns_for_session("codex", res_codex["session_id"], cwd=cwd, env=env)
    res_claude = materialize_session_payload(
        {"harness": "claude", "dest_cwd": cwd, "turns": [t.to_dict() for t in codex_turns], "env": env}
    )
    assert res_claude["ok"] and res_claude["mode"] == "native"
    claude_turns, _, _ = read_turns_for_session("claude", res_claude["session_id"], cwd=cwd, env=env)
    assert any("WALRUS-23" in t.text for t in claude_turns)
    assert any("Two files found." in t.text for t in claude_turns)

    # Budget capping adds '[herdr-move] N earlier turns omitted'
    long_turns = [
        Turn("pi", "user", "x" * 120),
        Turn("pi", "assistant", "y" * 120),
        Turn("pi", "user", "keep-u"),
        Turn("pi", "assistant", "keep-a"),
    ]
    capped = materialize_session_payload(
        {
            "harness": "claude",
            "dest_cwd": cwd,
            "turns": [t.to_dict() for t in long_turns],
            "budget_bytes": 50,
            "env": env,
        }
    )
    assert capped["ok"] and capped["mode"] == "native" and capped["omitted"] == 2
    capped_read, _, _ = read_turns_for_session("claude", capped["session_id"], cwd=cwd, env=env)
    assert "[herdr-move] 2 earlier turns omitted" in capped_read[0].text
    assert capped_read[-1].text == "keep-a"

    # agy writes context.md directly
    agy_res = materialize_session_payload(
        {
            "harness": "agy",
            "dest_cwd": cwd,
            "turns": [t.to_dict() for t in long_turns],
            "budget_bytes": 50,
            "context_dir": str(tmp_path / "ctx"),
        }
    )
    assert agy_res["ok"] and agy_res["mode"] == "context_file"
    ctx_text = Path(agy_res["context_path"]).read_text(encoding="utf-8")
    assert "[herdr-move] 2 earlier turns omitted" in ctx_text
    assert "keep-a" in ctx_text

    # Native failure falls back cleanly to context_file
    bad_env = {**env, "CLAUDE_CONFIG_DIR": str(tmp_path / "blocked-file")}
    (tmp_path / "blocked-file").write_text("not a dir", encoding="utf-8")
    fb = materialize_session_payload(
        {
            "harness": "claude",
            "dest_cwd": cwd,
            "turns": [t.to_dict() for t in sample],
            "env": bad_env,
            "context_dir": str(tmp_path / "ctx-fb"),
        }
    )
    assert fb["ok"] and fb["mode"] == "context_file" and fb["native_error"]
    assert Path(fb["context_path"]).is_file()


def test_claude_dangling_tool_use_synthetic_repair(tmp_path: Path) -> None:
    cwd, env = _store_env(tmp_path)
    sid = "11111111-2222-4333-8444-555555555555"
    c_path = Path(env["CLAUDE_CONFIG_DIR"]) / "projects" / encode_claude_project_dir(cwd) / f"{sid}.jsonl"
    _write_jsonl(
        c_path,
        [
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "sessionId": sid,
                "cwd": cwd,
                "message": {"role": "user", "content": "Check files."},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "u1",
                "sessionId": sid,
                "cwd": cwd,
                "message": {
                    "id": "msg_n",
                    "role": "assistant",
                    "stop_reason": None,
                    "content": [{"type": "tool_use", "id": "toolu_A", "name": "Read", "input": {"file_path": "a.py"}}],
                },
            },
            {
                "type": "assistant",
                "uuid": "a2",
                "parentUuid": "a1",
                "sessionId": sid,
                "cwd": cwd,
                "message": {
                    "id": "msg_n",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": "toolu_B", "name": "Read", "input": {"file_path": "b.py"}}],
                },
            },
            {
                "type": "assistant",
                "uuid": "a3",
                "parentUuid": "a2",
                "sessionId": sid,
                "cwd": cwd,
                "message": {
                    "id": "msg_n",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": "toolu_C", "name": "Read", "input": {"file_path": "c.py"}}],
                },
            },
            {
                "type": "user",
                "uuid": "r1",
                "parentUuid": "a3",
                "sessionId": sid,
                "cwd": cwd,
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "ok"}],
                },
            },
            {
                "type": "assistant",
                "uuid": "e1",
                "parentUuid": "r1",
                "sessionId": sid,
                "cwd": cwd,
                "isApiErrorMessage": True,
                "message": {
                    "id": "e1",
                    "role": "assistant",
                    "stop_reason": "stop_sequence",
                    "content": [{"type": "text", "text": "API Error"}],
                },
            },
        ],
    )
    parent, tail, dangling, _ = claude_tail(c_path)
    assert parent == "r1"
    assert tail == "user"
    assert dangling == ["toolu_B", "toolu_C"]

    res = write_claude_session(
        [Turn("codex", "user", "Continue."), Turn("codex", "assistant", "Resumed.")],
        cwd,
        native=sid,
        env=env,
    )
    assert res["repaired_dangling"] == ["toolu_B", "toolu_C"]
    lines = [json.loads(line) for line in c_path.read_text(encoding="utf-8").splitlines()]
    repair_line = lines[6]
    assert repair_line["parentUuid"] == "r1"
    assert sorted(b["tool_use_id"] for b in repair_line["message"]["content"]) == ["toolu_B", "toolu_C"]
    assert all(b["is_error"] is True for b in repair_line["message"]["content"])

    # Subsequent read-back sees zero interrupted tool_use gaps on appended suffix
    all_turns, _, _ = read_claude_turns(c_path, final=True)
    assert all_turns[-3:] == [
        Turn("claude", "assistant", MARK_INTERRUPTED),
        Turn("claude", "user", "Continue."),
        Turn("claude", "assistant", "Resumed."),
    ]

    # Also test dangling repair when zero tool_result lines existed yet (raw tail was "assistant")
    sid2 = "22222222-3333-4444-8555-666666666666"
    c_path2 = Path(env["CLAUDE_CONFIG_DIR"]) / "projects" / encode_claude_project_dir(cwd) / f"{sid2}.jsonl"
    _write_jsonl(
        c_path2,
        [
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "sessionId": sid2,
                "cwd": cwd,
                "message": {"role": "user", "content": "Run cmd."},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "u1",
                "sessionId": sid2,
                "cwd": cwd,
                "message": {
                    "id": "msg_x",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": "toolu_Z", "name": "Bash", "input": {"command": "ls"}}],
                },
            },
        ],
    )
    res2 = write_claude_session(
        [Turn("pi", "user", "Follow-up."), Turn("pi", "assistant", "Done.")],
        cwd,
        native=sid2,
        env=env,
    )
    assert res2["repaired_dangling"] == ["toolu_Z"]
    turns2, _, _ = read_claude_turns(c_path2, final=True)
    assert turns2[-3:] == [
        Turn("claude", "assistant", MARK_INTERRUPTED),
        Turn("claude", "user", "Follow-up."),
        Turn("claude", "assistant", "Done."),
    ]


def test_windows_paths_encoding_and_roundtrip(tmp_path: Path) -> None:
    win_cwd = r"C:\Users\alice\My Repo.v2"
    assert encode_claude_project_dir(win_cwd) == "C--Users-alice-My-Repo-v2"
    assert encode_claude_project_dir(win_cwd + "\\") == "C--Users-alice-My-Repo-v2"
    assert pi_dir_candidates(win_cwd) == ["--C--Users-alice-My Repo.v2--", "--C--Users-alice-My-Repo-v2--"]
    assert pi_dir_candidates(win_cwd + "\\") == ["--C--Users-alice-My Repo.v2--", "--C--Users-alice-My-Repo-v2--"]

    env = {
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "PI_CODING_AGENT_SESSION_DIR": str(tmp_path / "pi"),
        "CODEX_HOME": str(tmp_path / "codex"),
    }
    turns = [Turn("pi", "user", "Win question"), Turn("pi", "assistant", "Win answer")]

    for harness, writer in (
        ("claude", write_claude_session),
        ("pi", write_pi_session),
        ("codex", write_codex_session),
    ):
        res = writer(turns, win_cwd, env=env)
        assert res["mode"] == "native"
        got, _, _ = read_turns_for_session(harness, res["session_id"], cwd=win_cwd, env=env)
        assert [t.text for t in got] == ["Win question", "Win answer"]
        assert store_root(harness, env=env) != ""
        assert safe_id(res["session_id"])


def test_create_excl_refuses_symlinks_existing_and_escapes(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("keep", encoding="utf-8")

    ok_file = root / "sub" / "ok.jsonl"
    create_excl(root, ok_file, b"hello\n")
    with pytest.raises(FileExistsError):
        create_excl(root, ok_file, b"overwrite\n")
    assert ok_file.read_bytes() == b"hello\n"

    with pytest.raises(ValueError):
        create_excl(root, Path("rel/path.jsonl"), b"bad")
    with pytest.raises(ValueError):
        create_excl(root, root / "a" / ".." / "x.jsonl", b"bad")

    if os.name == "posix":
        link_file = root / "link.jsonl"
        link_file.symlink_to(victim)
        with pytest.raises((PermissionError, FileExistsError)):
            create_excl(root, link_file, b"evil")

        link_dir = root / "escaped"
        link_dir.symlink_to(outside)
        with pytest.raises(PermissionError):
            create_excl(root, link_dir / "nested" / "evil.jsonl", b"evil")
    assert victim.read_text(encoding="utf-8") == "keep"


def test_remote_hc_script_blocks_execute_cleanly(tmp_path: Path) -> None:
    cwd, env = _store_env(tmp_path)
    pi_file = Path(env["PI_CODING_AGENT_SESSION_DIR"]) / pi_dir_candidates(cwd)[0] / "2026-12-08T00-00-00-000Z_r1.jsonl"
    _write_jsonl(
        pi_file,
        [
            {"type": "session", "version": 3, "id": "r1", "cwd": cwd},
            {"type": "message", "id": "m1", "parentId": None, "message": {"role": "user", "content": "Remote read"}},
            {
                "type": "message",
                "id": "m2",
                "parentId": "m1",
                "message": {
                    "role": "assistant",
                    "stopReason": "stop",
                    "content": [{"type": "text", "text": "Remote ok"}],
                },
            },
        ],
    )

    def _fake_remote_hc_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        assert argv[:5] == ["hc", "exec", "--on", "remote-box", "-i"]
        idx = argv.index("--")
        inner = argv[idx + 1 :]
        assert inner[0] == "python3" and inner[1] == "-c" and inner[2] == _HC_SCRIPT_BOOTSTRAP
        assert _HC_SCRIPT_MARKER in (input_text or "")
        return subprocess.run(
            [sys.executable, "-c", _HC_SCRIPT_BOOTSTRAP, *inner[3:]],
            input=input_text,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    assert len(build_remote_reader_script()) > 1000
    assert len(build_remote_writer_script()) > 1000

    read_res = run_session_read(
        {"harness": "pi", "session_id": "r1", "cwd": cwd, "env": env},
        on="remote-box",
        runner=_fake_remote_hc_runner,
    )
    assert read_res["ok"] is True
    assert [t["text"] for t in read_res["turns"]] == ["Remote read", "Remote ok"]

    write_res = run_session_write(
        {"harness": "claude", "dest_cwd": cwd, "turns": read_res["turns"], "env": env},
        on="remote-box",
        runner=_fake_remote_hc_runner,
    )
    assert write_res["ok"] is True and write_res["mode"] == "native"
    got, _, _ = read_turns_for_session("claude", write_res["session_id"], cwd=cwd, env=env)
    assert [t.text for t in got] == ["Remote read", "Remote ok"]


def test_create_excl_closes_file_descriptors_on_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "sessions"
    real_open = os.open
    real_close = os.close
    opened_fds: set[int] = set()
    closed_fds: set[int] = set()

    def _tracking_open(path: Any, flags: int, mode: int = 0o777, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, mode, *args, **kwargs)
        opened_fds.add(fd)
        return fd

    def _tracking_close(fd: int) -> None:
        closed_fds.add(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", _tracking_open)
    monkeypatch.setattr(os, "close", _tracking_close)

    for idx in range(20):
        target = root / f"file-{idx}.jsonl"
        dev, ino = create_excl(root, target, b'{"ok":true}\n')
        assert dev >= 0 and ino >= 0
        assert target.read_bytes() == b'{"ok":true}\n'

    assert opened_fds
    assert opened_fds.issubset(closed_fds)
