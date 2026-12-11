"""Unit and CLI tests for structured AskUserQuestion inspection & submission."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.prompts import (
    encode_pi_project_dir,
    find_pending_codex_prompt,
    find_pending_pi_ask_user_question,
    inspect_terminal_prompt,
    parse_claude_wizard_screen,
    parse_generic_numbered_screen,
    submit_terminal_prompt_answers,
)
from tests._asgi import SyncASGITransport
from tests._prompt_fixtures import (
    HUB_TOKEN,
    MockPromptRunner,
    _inspect_prompt_id,
    _sample_three_questions,
    _wizard_screen_submit,
    _wizard_screen_tab0,
    _wizard_screen_tab1,
)


def test_cli_prompt_inspect_and_answer_end_to_end(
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
        run = hub.create_run_intent(
            "bd-42",
            "michael",
            "core:dev-box-01-core",
            project="cloaks-in-the-dark",
            terminal="core:dev-box-01-core/t188",
        )
        hub.update_run(run["id"], status="running")

        rc_inspect = cli.main(
            ["prompt", "inspect", "dev-box-01/t188", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=runner,
            cmd_runner=runner,
        )
        assert rc_inspect == 0
        inspect_out = json.loads(capsys.readouterr().out)
        assert inspect_out["terminal"] == "core:dev-box-01-core/t188"
        assert inspect_out["machine"] == "core:dev-box-01-core"
        assert inspect_out["blocked"] is True
        assert inspect_out["tool_use_id"] == "toolu_mock_1"
        assert inspect_out["prompt_id"].startswith("prompt_")
        assert len(inspect_out["questions"]) == 3
        assert inspect_out["answered"] == [True, False, False]
        assert inspect_out["current_tab"] == 1
        assert inspect_out["on_submit_tab"] is False

        runner.read_calls = 0
        answers_payload = json.dumps(
            [
                {"index": 1, "option_index": 0},
                {"index": 2, "option_index": 1},
            ]
        )
        rc_answer = cli.main(
            [
                "prompt",
                "answer",
                "dev-box-01/t188",
                "--answers-json",
                answers_payload,
                "--prompt-id",
                inspect_out["prompt_id"],
                "--bead",
                "bd-42",
                "--project",
                "cloaks-in-the-dark",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            hc_runner=runner,
            cmd_runner=runner,
        )
        assert rc_answer == 0
        ans_out = json.loads(capsys.readouterr().out)
        assert ans_out["submitted"] is True
        assert ans_out["prompt_id"] == inspect_out["prompt_id"]
        assert ans_out["answered_count"] == 2

        msgs = hub.list_messages(to_addr="core:dev-box-01-core/t188")
        assert len(msgs) == 1
        logged = msgs[0]
        assert logged["from_addr"] == "human"
        assert logged["to_addr"] == "core:dev-box-01-core/t188"
        assert logged["kind"] == "note"
        assert logged["mode"] == "steer"
        assert logged["status"] == "delivered"
        assert logged["bead_id"] == "bd-42"
        assert logged["project"] == "cloaks-in-the-dark"
        assert logged["to_agent"] == "michael"
        assert "PDFs: Clean up then rebuild (Recommended)" in logged["body"]
    finally:
        hub.close()
        app.state.store.close()


def test_p1_strict_int_validation_and_out_of_range_index() -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        questions=questions,
        initial_screen=_wizard_screen_tab0(questions),
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)

    # Missing "index" raises ValueError (not KeyError)
    with pytest.raises(ValueError, match="missing 'index'"):
        submit_terminal_prompt_answers(
            "dev-box-01/t188",
            [{"option_index": 0}],
            prompt_id=prompt_id,
            hc_runner=runner,
            cmd_runner=runner,
            sleep_fn=lambda _: None,
        )

    # None / bool / string "index" raises ValueError
    for bad_idx in (None, True, False, "0", 1.5):
        with pytest.raises(ValueError, match="must be an integer"):
            submit_terminal_prompt_answers(
                "dev-box-01/t188",
                [{"index": bad_idx, "option_index": 0}],
                prompt_id=prompt_id,
                hc_runner=runner,
                cmd_runner=runner,
                sleep_fn=lambda _: None,
            )

    # None / bool / string "option_index" raises ValueError
    for bad_opt in (None, True, False, "0", 0.5):
        with pytest.raises(ValueError, match="must be an integer"):
            submit_terminal_prompt_answers(
                "dev-box-01/t188",
                [{"index": 0, "option_index": bad_opt}],
                prompt_id=prompt_id,
                hc_runner=runner,
                cmd_runner=runner,
                sleep_fn=lambda _: None,
            )

    # Out-of-range index raises ValueError instead of silently skipping
    for bad_range in (-1, 3, 99):
        with pytest.raises(ValueError, match=f"question index {bad_range} out of range"):
            submit_terminal_prompt_answers(
                "dev-box-01/t188",
                [{"index": bad_range, "option_index": 0}],
                prompt_id=prompt_id,
                hc_runner=runner,
                cmd_runner=runner,
                sleep_fn=lambda _: None,
            )

    # Multi-select rejects bool/string/None inside option_indices
    multi_qs = [
        {
            "header": "Targets",
            "question": "Which targets?",
            "multiSelect": True,
            "options": [
                {"label": "A", "description": ""},
                {"label": "B", "description": ""},
            ],
        }
    ]
    multi_runner = MockPromptRunner(
        questions=multi_qs,
        initial_screen="\u2502 Which targets?\n\u276f \u2610 1. A\n  \u2610 2. B",
    )
    multi_prompt_id = _inspect_prompt_id(multi_runner)
    for bad_opt in (True, "0", None):
        with pytest.raises(ValueError, match="must be an integer"):
            submit_terminal_prompt_answers(
                "dev-box-01/t188",
                [{"index": 0, "option_indices": [bad_opt]}],
                prompt_id=multi_prompt_id,
                hc_runner=multi_runner,
                cmd_runner=multi_runner,
                sleep_fn=lambda _: None,
            )

    # Ensure zero keys were sent on any validation failure
    assert runner.key_sequence() == []
    assert multi_runner.key_sequence() == []


def test_p2_submit_option_regex_anchored_does_not_misclassify_submit_pr_now() -> None:
    questions = [
        {
            "header": "Action",
            "question": "Next step for the branch?",
            "multiSelect": False,
            "options": [
                {"label": "Submit PR now", "description": "Open pull request"},
                {"label": "Wait", "description": "Keep local"},
            ],
        },
        _sample_three_questions()[2],
    ]
    screen = "\n".join(
        [
            "\u2500" * 50,
            "\u2190  \u2610 Action  \u2610 Railway  \u2714 Submit  \u2192",
            "",
            "\u2502 Next step for the branch?",
            "",
            "\u276f 1. Submit PR now",
            "  2. Wait",
            "\u2500" * 50,
            "Enter to select \u00b7 Tab/Arrow keys to navigate",
        ]
    )
    parsed = parse_claude_wizard_screen(screen, questions)
    assert parsed["on_submit_tab"] is False
    assert parsed["current_tab"] == 0

    # Real submit tab still detected
    submit_parsed = parse_claude_wizard_screen(_wizard_screen_submit(), questions)
    assert submit_parsed["on_submit_tab"] is True
    assert submit_parsed["current_tab"] == 2


def test_pi_adapter_extracts_unanswered_ask_user_question(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd = "/Users/user/work/herdr-app"
    assert encode_pi_project_dir(cwd) == "--Users-user-work-herdr-app--"

    sess_dir = tmp_path / ".pi" / "agent" / "sessions" / "--Users-user-work-herdr-app--"
    sess_dir.mkdir(parents=True)
    jf = sess_dir / "2026-11-23T05-00-00Z_abc.jsonl"

    answered_call = {
        "type": "message",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "toolCall",
                    "id": "call_answered",
                    "name": "ask_user_question",
                    "arguments": {
                        "questions": [
                            {
                                "header": "Old",
                                "question": "Old question?",
                                "options": [{"label": "Yes", "description": "Do it"}],
                            }
                        ]
                    },
                }
            ],
        },
    }
    tool_result = {
        "type": "message",
        "message": {
            "role": "toolResult",
            "toolCallId": "call_answered",
            "toolName": "ask_user_question",
            "content": [{"type": "text", "text": "Yes"}],
        },
    }
    pending_call = {
        "type": "message",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "toolCall",
                    "id": "call_pending_pi",
                    "name": "ask_user_question",
                    "arguments": {
                        "questions": [
                            {
                                "header": "Mode",
                                "question": "Which deploy target for Pi?",
                                "multiSelect": False,
                                "options": [
                                    {"label": "Staging", "description": "Deploy to staging first"},
                                    {"label": "Prod", "description": "Ship directly"},
                                ],
                            }
                        ]
                    },
                }
            ],
        },
    }
    jf.write_text(
        "\n".join(json.dumps(x) for x in (answered_call, tool_result, pending_call)) + "\n",
        encoding="utf-8",
    )

    found = find_pending_pi_ask_user_question(cwd, machine="local")
    assert found is not None
    assert found["tool_use_id"] == "call_pending_pi"
    assert found["questions"] == [
        {
            "header": "Mode",
            "question": "Which deploy target for Pi?",
            "multiSelect": False,
            "options": [
                {"label": "Staging", "description": "Deploy to staging first"},
                {"label": "Prod", "description": "Ship directly"},
            ],
        }
    ]


def test_codex_adapter_extracts_unanswered_request_user_input_matching_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    codex_dir = tmp_path / ".codex" / "sessions" / "2026" / "11" / "23"
    codex_dir.mkdir(parents=True)

    other_file = codex_dir / "rollout-2026-11-23T01-other.jsonl"
    other_file.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {"cwd": "/Users/user/work/other-repo"}}),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "name": "request_user_input",
                            "call_id": "call_other_repo",
                            "arguments": json.dumps(
                                {
                                    "questions": [
                                        {
                                            "header": "Other",
                                            "question": "Wrong repo?",
                                            "options": [{"label": "No", "description": ""}],
                                        }
                                    ]
                                }
                            ),
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    target_cwd = "/Users/user/work/herdr-app"
    match_file = codex_dir / "rollout-2026-11-23T02-match.jsonl"
    match_file.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {"cwd": target_cwd}}),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "name": "request_user_input",
                            "call_id": "call_answered_codex",
                            "arguments": json.dumps(
                                {
                                    "questions": [
                                        {
                                            "header": "Done",
                                            "question": "Already answered?",
                                            "options": [{"label": "Yes", "description": ""}],
                                        }
                                    ]
                                }
                            ),
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "call_answered_codex",
                            "output": "Yes",
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "name": "request_user_input",
                            "call_id": "call_pending_codex",
                            "arguments": json.dumps(
                                {
                                    "questions": [
                                        {
                                            "header": "Tests",
                                            "question": "Run full integration suite?",
                                            "multiSelect": False,
                                            "options": [
                                                {"label": "Run full", "description": "All tests"},
                                                {"label": "Unit only", "description": "Fast pass"},
                                            ],
                                        }
                                    ]
                                }
                            ),
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(match_file, (1000, 1000))
    os.utime(other_file, (2000, 2000))

    found = find_pending_codex_prompt(target_cwd, machine="local")
    assert found is not None
    assert found["tool_use_id"] == "call_pending_codex"
    assert found["questions"] == [
        {
            "header": "Tests",
            "question": "Run full integration suite?",
            "multiSelect": False,
            "options": [
                {"label": "Run full", "description": "All tests"},
                {"label": "Unit only", "description": "Fast pass"},
            ],
        }
    ]


def test_parse_generic_numbered_screen_and_inspect_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    agy_screen = "\n".join(
        [
            "\u2500" * 50,
            "Select how to handle the database migration before deploy:",
            "",
            "\u276f 1. Run migration now",
            "    Applies pending SQL changes.",
            "  2. Dry run first",
            "  3. Type something.",
            "  4. Chat about this",
            "\u2500" * 50,
            "Enter to select \u00b7 Esc to cancel",
        ]
    )
    parsed = parse_generic_numbered_screen(agy_screen)
    assert parsed is not None
    assert parsed["source"] == "screen"
    assert parsed["questions"] == [
        {
            "header": "Prompt",
            "question": "Select how to handle the database migration before deploy:",
            "multiSelect": False,
            "options": [
                {"label": "Run migration now", "description": "", "selector": "1"},
                {"label": "Dry run first", "description": "", "selector": "2"},
            ],
            "custom_selector": "3",
        }
    ]

    # End-to-end inspect_terminal_prompt dispatch for agy/opencode screen fallback
    def _agy_hc_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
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
                        "address": "local/t77",
                        "state": "live",
                        "cwd": "/tmp/no-sessions",
                        "status": {
                            "app": "opencode",
                            "kind": "question",
                            "msg": "stale question 1 text",
                            "state": "blocked",
                        },
                    }
                ),
                stderr="",
            )
        if sub == "read":
            return subprocess.CompletedProcess(argv, 0, stdout=agy_screen, stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unexpected")

    res = inspect_terminal_prompt("local/t77", hc_runner=_agy_hc_runner)
    assert res["source"] == "screen"
    assert res["blocked"] is True
    assert res["questions"][0]["header"] == "Prompt"
    assert res["questions"][0]["question"] == "Select how to handle the database migration before deploy:"
    assert [o["label"] for o in res["questions"][0]["options"]] == ["Run migration now", "Dry run first"]
    assert res["answered"] == [False]
    assert res["current_tab"] == 0
    assert res["on_submit_tab"] is False

    # Pi JSONL dispatch via inspect_terminal_prompt
    pi_cwd = str(tmp_path / "pi-proj")
    Path(pi_cwd).mkdir()
    pi_enc = encode_pi_project_dir(pi_cwd)
    pi_dir = tmp_path / ".pi" / "agent" / "sessions" / pi_enc
    pi_dir.mkdir(parents=True)
    (pi_dir / "sess.jsonl").write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "toolCall",
                            "id": "call_pi_1",
                            "name": "ask_user_question",
                            "arguments": {
                                "questions": [
                                    {
                                        "header": "Lint",
                                        "question": "Fix lint warnings?",
                                        "options": [{"label": "Auto-fix", "description": "Run ruff --fix"}],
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

    def _pi_hc_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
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
                        "address": "local/t88",
                        "state": "live",
                        "cwd": pi_cwd,
                        "status": {"app": "pi", "kind": "question", "msg": "Fix lint warnings?", "state": "blocked"},
                    }
                ),
                stderr="",
            )
        if sub == "read":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unexpected")

    pi_res = inspect_terminal_prompt("local/t88", hc_runner=_pi_hc_runner)
    assert pi_res["source"] == "pi-jsonl"
    assert pi_res["tool_use_id"] == "call_pi_1"
    assert pi_res["questions"][0]["header"] == "Lint"
