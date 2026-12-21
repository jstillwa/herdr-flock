"""Unit and CLI tests for structured AskUserQuestion inspection & submission."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.herdr import HerdrError
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.prompts import (
    encode_claude_project_dir,
    encode_pi_project_dir,
    find_pending_claude_ask_user_question,
    find_pending_codex_prompt,
    find_pending_pi_ask_user_question,
    inspect_terminal_prompt,
    pi_dir_candidates,
    submit_terminal_prompt_answers,
)
from tests._asgi import SyncASGITransport
from tests._prompt_fixtures import (
    HUB_TOKEN,
    MockPromptRunner,
    _sample_three_questions,
    _wizard_screen_submit,
    _wizard_screen_tab1,
)


def test_screen_filtered_entries_before_and_between_options_submit_displayed_selectors() -> None:
    # 1. Filtered entry BEFORE options ("Preserve file" is displayed as option 2, not 1)
    screen_before = (
        "Conflict on config.toml:\n"
        "  1. Type something.\n"
        "\u276f 2. Preserve file\n"
        "  3. Chat about this\n"
        "  4. Overwrite file\n"
        "Enter to select \u00b7 Esc to cancel"
    )

    class _ScreenRunner:
        def __init__(self, initial: str) -> None:
            self.initial = initial
            self.blocked = True
            self.waiting_custom = False
            self.calls: list[list[str]] = []

        def key_sequence(self) -> list[tuple[str, Any]]:
            seq: list[tuple[str, Any]] = []
            for argv in self.calls:
                if len(argv) >= 3 and argv[0] == "hc" and argv[1] == "keys":
                    seq.append(("keys", argv[3:]))
                elif len(argv) >= 4 and argv[0] == "hc" and argv[1] == "send":
                    seq.append(("send", argv[-1]))
            return seq

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            self.calls.append(list(argv))
            sub = argv[1] if len(argv) > 1 else ""
            if sub == "server" and len(argv) > 2 and argv[2] == "status":
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
                )
            if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
            if sub == "get":
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps(
                        {
                            "address": "local/t55",
                            "state": "live",
                            "cwd": "/tmp/repo",
                            "status": {
                                "app": "opencode",
                                "kind": "question",
                                "msg": "Conflict on config.toml",
                                "state": "blocked" if self.blocked else "working",
                            },
                        }
                    ),
                    stderr="",
                )
            if sub == "read":
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=self.initial if self.blocked else "\u276f ",
                    stderr="",
                )
            if sub == "keys":
                k = argv[3] if len(argv) > 3 else ""
                if k == "1":
                    self.waiting_custom = True
                else:
                    self.blocked = False
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if sub == "send":
                if self.waiting_custom:
                    self.blocked = False
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unexpected")

    r_before = _ScreenRunner(screen_before)
    insp_before = inspect_terminal_prompt("local/t55", hc_runner=r_before)
    assert insp_before["source"] == "screen"
    assert insp_before["questions"][0]["options"] == [
        {"label": "Preserve file", "description": "", "selector": "2"},
        {"label": "Overwrite file", "description": "", "selector": "4"},
    ]
    assert insp_before["questions"][0]["custom_selector"] == "1"

    r_before.calls.clear()
    res_preserve = submit_terminal_prompt_answers(
        "local/t55",
        [{"index": 0, "option_index": 0}],
        prompt_id=insp_before["prompt_id"],
        hc_runner=r_before,
        sleep_fn=lambda _: None,
    )
    assert res_preserve["submitted"] is True
    assert r_before.key_sequence() == [("keys", ["2"])]

    # Second option ("Overwrite file", displayed as 4) and custom text (displayed as 1)
    r_overwrite = _ScreenRunner(screen_before)
    r_overwrite_pid = inspect_terminal_prompt("local/t55", hc_runner=r_overwrite)["prompt_id"]
    r_overwrite.calls.clear()
    submit_terminal_prompt_answers(
        "local/t55",
        [{"index": 0, "option_index": 1}],
        prompt_id=r_overwrite_pid,
        hc_runner=r_overwrite,
        sleep_fn=lambda _: None,
    )
    assert r_overwrite.key_sequence() == [("keys", ["4"])]

    r_custom = _ScreenRunner(screen_before)
    r_custom_pid = inspect_terminal_prompt("local/t55", hc_runner=r_custom)["prompt_id"]
    r_custom.calls.clear()
    submit_terminal_prompt_answers(
        "local/t55",
        [{"index": 0, "custom_text": "Merge manually"}],
        prompt_id=r_custom_pid,
        hc_runner=r_custom,
        sleep_fn=lambda _: None,
    )
    assert r_custom.key_sequence() == [("keys", ["1"]), ("send", "Merge manually")]

    # 2. Filtered entry BETWEEN options (no custom option on screen -> custom_text refused)
    screen_between = (
        "Choose action:\n"
        "\u276f 1. Keep local\n"
        "  2. Chat about this\n"
        "  3. Preserve file\n"
        "Enter to select \u00b7 Esc to cancel"
    )
    r_between = _ScreenRunner(screen_between)
    insp_between = inspect_terminal_prompt("local/t55", hc_runner=r_between)
    assert insp_between["questions"][0]["options"] == [
        {"label": "Keep local", "description": "", "selector": "1"},
        {"label": "Preserve file", "description": "", "selector": "3"},
    ]
    assert "custom_selector" not in insp_between["questions"][0]

    r_between.calls.clear()
    with pytest.raises(ValueError, match="no custom option on screen"):
        submit_terminal_prompt_answers(
            "local/t55",
            [{"index": 0, "custom_text": "Should fail"}],
            prompt_id=insp_between["prompt_id"],
            hc_runner=r_between,
            sleep_fn=lambda _: None,
        )
    assert r_between.key_sequence() == []

    submit_terminal_prompt_answers(
        "local/t55",
        [{"index": 0, "option_index": 1}],
        prompt_id=insp_between["prompt_id"],
        hc_runner=r_between,
        sleep_fn=lambda _: None,
    )
    assert r_between.key_sequence() == [("keys", ["3"])]


def test_answer_refuses_missing_or_changed_prompt_identity_and_untransitioned_dialog(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        target="dev-box-01/t188",
        questions=questions,
        initial_screen=_wizard_screen_tab1(questions),
        after_screen=_wizard_screen_submit(),
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    cfg = TeamConfig(default_machine="local", hub_machine="local")

    try:
        inspected = inspect_terminal_prompt("dev-box-01/t188", hc_runner=runner, cmd_runner=runner)
        runner.read_calls = 0
        runner.calls.clear()

        # 1. Missing --prompt-id in CLI fails cleanly without typing or logging
        rc_missing = cli.main(
            [
                "prompt",
                "answer",
                "dev-box-01/t188",
                "--answers-json",
                json.dumps([{"index": 1, "option_index": 0}]),
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            hc_runner=runner,
            cmd_runner=runner,
        )
        assert rc_missing == 1
        assert json.loads(capsys.readouterr().out)["error"] == "missing_prompt_id"
        assert runner.key_sequence() == []
        assert hub.list_messages(to_addr="dev-box-01/t188") == []

        # 2. Dialog changed between inspect and answer -> refused before typing
        runner.tool_use_id = "toolu_different_dialog"
        rc_changed = cli.main(
            [
                "prompt",
                "answer",
                "dev-box-01/t188",
                "--answers-json",
                json.dumps([{"index": 1, "option_index": 0}]),
                "--prompt-id",
                inspected["prompt_id"],
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            hc_runner=runner,
            cmd_runner=runner,
        )
        assert rc_changed == 1
        assert "prompt_changed" in json.loads(capsys.readouterr().out)["error"]
        assert runner.key_sequence() == []
        assert hub.list_messages(to_addr="dev-box-01/t188") == []

        # 3. Prompt remains stuck after typing -> fails and never logs success
        runner.tool_use_id = "toolu_mock_1"
        runner.stuck = True
        runner.read_calls = 0
        with pytest.raises(HerdrError, match="prompt_not_transitioned"):
            submit_terminal_prompt_answers(
                "dev-box-01/t188",
                [{"index": 1, "option_index": 0}, {"index": 2, "option_index": 1}],
                prompt_id=inspected["prompt_id"],
                hc_runner=runner,
                cmd_runner=runner,
                sleep_fn=lambda _: None,
            )
        assert hub.list_messages(to_addr="dev-box-01/t188") == []
    finally:
        hub.close()
        app.state.store.close()


def test_transcript_lookup_by_pid_and_verified_metadata_rejects_unrelated_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "runtime"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))

    # 1. Claude: basename fallback to another project directory must NOT fire,
    #    and PID session file isolates two sessions in the same cwd.
    unrelated_dir = tmp_path / ".claude" / "projects" / "-Users-other-myrepo"
    unrelated_dir.mkdir(parents=True)
    (unrelated_dir / "other.jsonl").write_text(
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_other_dir",
                            "name": "AskUserQuestion",
                            "input": {
                                "questions": [
                                    {
                                        "header": "Other",
                                        "question": "Unrelated repo question?",
                                        "options": [{"label": "Yes", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert find_pending_claude_ask_user_question("/tmp/work/myrepo", machine="local") is None

    cwd = str(tmp_path / "work" / "shared-repo")
    Path(cwd).mkdir(parents=True)
    enc = encode_claude_project_dir(cwd)
    proj_dir = tmp_path / ".claude" / "projects" / enc
    proj_dir.mkdir(parents=True)

    sess_a = proj_dir / "sid-a.jsonl"
    sess_b = proj_dir / "sid-b.jsonl"
    sess_a.write_text(
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_a",
                            "name": "AskUserQuestion",
                            "input": {
                                "questions": [
                                    {
                                        "header": "A",
                                        "question": "Session A question?",
                                        "options": [{"label": "Opt A", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    sess_b.write_text(
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_b",
                            "name": "AskUserQuestion",
                            "input": {
                                "questions": [
                                    {
                                        "header": "B",
                                        "question": "Session B question?",
                                        "options": [{"label": "Opt B", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(sess_a, (1000, 1000))
    os.utime(sess_b, (2000, 2000))

    # Ambiguous without PID or expected_msg -> None
    assert find_pending_claude_ask_user_question(cwd, machine="local") is None
    # Unmatched expected_msg -> None (does not fall back to newest)
    assert (
        find_pending_claude_ask_user_question(
            cwd,
            machine="local",
            expected_msg="answer: Completely different prompt?",
        )
        is None
    )

    # PID session file pins terminal to Session A even though Session B is newer
    claude_sess_dir = tmp_path / ".claude" / "sessions"
    claude_sess_dir.mkdir(parents=True)
    (claude_sess_dir / "4242.json").write_text(
        json.dumps({"pid": 4242, "sessionId": "sid-a", "cwd": cwd}),
        encoding="utf-8",
    )
    found_a = find_pending_claude_ask_user_question(cwd, machine="local", pids=[4242])
    assert found_a is not None
    assert found_a["tool_use_id"] == "toolu_a"

    # 2. Pi: herdr-pi/<pid> isolates sibling sessions in the same cwd, and stale hc-<id> is skipped
    pi_dir = tmp_path / ".pi" / "agent" / "sessions" / encode_pi_project_dir(cwd)
    pi_dir.mkdir(parents=True)
    pi_a = pi_dir / "pi-a.jsonl"
    pi_b = pi_dir / "pi-b.jsonl"
    pi_a.write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_pi_a",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "PiA",
                                        "question": "Pi A dialog?",
                                        "options": [{"label": "Yes", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    pi_b.write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_pi_b",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "PiB",
                                        "question": "Pi B dialog?",
                                        "options": [{"label": "No", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(pi_a, (1000, 1000))
    os.utime(pi_b, (2000, 2000))

    map_dir = rt_dir / "herdr-pi"
    map_dir.mkdir(parents=True)
    if os.name != "nt":
        os.chmod(map_dir, 0o700)
    # Stale hc-t9 pointing to pi_b with old PID 1111; active PID 5555 points to pi_a
    (map_dir / "hc-t9").write_text(json.dumps({"sessionFile": str(pi_b), "pid": 1111}), encoding="utf-8")
    (map_dir / "5555").write_text(json.dumps({"sessionFile": str(pi_a), "pid": 5555}), encoding="utf-8")
    if os.name != "nt":
        os.chmod(map_dir / "hc-t9", 0o600)
        os.chmod(map_dir / "5555", 0o600)

    found_pi = find_pending_pi_ask_user_question(
        cwd,
        machine="local",
        pids=[5555],
        terminal_id="t9",
    )
    assert found_pi is not None
    assert found_pi["tool_use_id"] == "call_pi_a"

    # 3. Codex: rollout without session_meta cwd is rejected when cwd is specified
    codex_dir = tmp_path / ".codex" / "sessions" / "2026" / "11" / "30"
    codex_dir.mkdir(parents=True)
    (codex_dir / "rollout-no-meta.jsonl").write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "request_user_input",
                    "call_id": "call_nometa",
                    "arguments": json.dumps(
                        {
                            "questions": [
                                {
                                    "header": "NoMeta",
                                    "question": "Unattributed rollout?",
                                    "options": [{"label": "No", "description": ""}],
                                }
                            ]
                        }
                    ),
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert find_pending_codex_prompt(cwd, machine="local") is None


def test_pi_dir_candidates_and_dots_spaces_across_probes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    sample = "/Users/dev/.herdr/My Repo.v2/"
    assert pi_dir_candidates(sample) == [
        "--Users-dev-.herdr-My Repo.v2--",
        "--Users-dev--herdr-My-Repo-v2--",
    ]
    assert encode_pi_project_dir(sample) == "--Users-dev-.herdr-My Repo.v2--"

    # 1. Pi probe resolves a cwd with dots and spaces in dot-preserving dir and prefers it over legacy
    pi_cwd = str(tmp_path / "org.v2" / "My Repo.work")
    Path(pi_cwd).mkdir(parents=True)
    primary_enc, legacy_enc = pi_dir_candidates(pi_cwd)
    assert primary_enc != legacy_enc

    pi_sessions = tmp_path / ".pi" / "agent" / "sessions"
    legacy_dir = pi_sessions / legacy_enc
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "legacy.jsonl").write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_legacy_pi",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "Legacy",
                                        "question": "Legacy pi question?",
                                        "options": [{"label": "Legacy opt", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Without primary dir, legacy fallback resolves
    found_legacy = find_pending_pi_ask_user_question(pi_cwd, machine="local")
    assert found_legacy is not None
    assert found_legacy["tool_use_id"] == "call_legacy_pi"

    # Once primary dot-preserving dir exists with a session, it takes precedence
    primary_dir = pi_sessions / primary_enc
    primary_dir.mkdir(parents=True)
    (primary_dir / "primary.jsonl").write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_primary_pi",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "Modern",
                                        "question": "Modern dot-preserving pi question?",
                                        "options": [{"label": "Modern opt", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    found_primary = find_pending_pi_ask_user_question(pi_cwd, machine="local")
    assert found_primary is not None
    assert found_primary["tool_use_id"] == "call_primary_pi"

    # 2. Claude probe resolves a cwd with dots and spaces
    claude_dir = tmp_path / ".claude" / "projects" / encode_claude_project_dir(pi_cwd)
    claude_dir.mkdir(parents=True)
    (claude_dir / "sess.jsonl").write_text(
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_dots_spaces",
                            "name": "AskUserQuestion",
                            "input": {
                                "questions": [
                                    {
                                        "header": "Scope",
                                        "question": "Proceed in dotted spaced repo?",
                                        "options": [{"label": "Yes", "description": ""}],
                                    }
                                ]
                            },
                        }
                    ],
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    found_claude = find_pending_claude_ask_user_question(pi_cwd, machine="local")
    assert found_claude is not None
    assert found_claude["tool_use_id"] == "toolu_dots_spaces"
