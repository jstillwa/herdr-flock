"""Unit and CLI tests for structured AskUserQuestion inspection & submission."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from herdr_team.prompts import (
    encode_claude_project_dir,
    find_pending_claude_ask_user_question,
    parse_claude_wizard_screen,
    submit_terminal_prompt_answers,
)
from tests._prompt_fixtures import (
    MockPromptRunner,
    _inspect_prompt_id,
    _sample_three_questions,
    _wizard_screen_submit,
    _wizard_screen_tab0,
    _wizard_screen_tab1,
)


def test_encode_claude_project_dir() -> None:
    assert (
        encode_claude_project_dir("/home/user/git/github.com/example/sample-app")
        == "-home-user-git-github-com-example-sample-app"
    )
    assert encode_claude_project_dir("/Users/user/work/My Project.v2/") == "-Users-user-work-My-Project-v2"


def test_find_pending_claude_ask_user_question_ignores_answered_and_returns_latest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd = "/home/user/git/github.com/example/sample-app"
    encoded = encode_claude_project_dir(cwd)
    proj_dir = tmp_path / ".claude" / "projects" / encoded
    proj_dir.mkdir(parents=True)

    old_file = proj_dir / "old-session.jsonl"
    new_file = proj_dir / "new-session.jsonl"

    questions = _sample_three_questions()
    answered_block = {
        "type": "tool_use",
        "id": "toolu_answered_1",
        "name": "AskUserQuestion",
        "input": {"questions": [questions[0]]},
    }
    tool_result_block = {
        "type": "tool_result",
        "tool_use_id": "toolu_answered_1",
        "content": "User answered",
    }
    pending_block = {
        "type": "tool_use",
        "id": "toolu_pending_3q",
        "name": "AskUserQuestion",
        "input": {"questions": questions},
    }

    old_file.write_text(
        json.dumps({"message": {"role": "assistant", "content": [answered_block]}}) + "\n",
        encoding="utf-8",
    )
    new_lines = [
        json.dumps({"message": {"role": "assistant", "content": [answered_block]}}),
        json.dumps({"message": {"role": "user", "content": [tool_result_block]}}),
        json.dumps({"message": {"role": "assistant", "content": [pending_block]}}),
    ]
    new_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    os.utime(old_file, (1000, 1000))
    os.utime(new_file, (2000, 2000))

    found = find_pending_claude_ask_user_question(
        cwd,
        machine="local",
        expected_msg="answer: Merge integration/web-d16 to main and push to GitHub?",
    )
    assert found is not None
    assert found["tool_use_id"] == "toolu_pending_3q"
    assert len(found["questions"]) == 3
    assert [q["header"] for q in found["questions"]] == ["Push", "PDFs", "Railway"]
    assert found["questions"][1]["options"][0] == {
        "label": "Clean up then rebuild (Recommended)",
        "description": "Strip D-ids and rebuild.",
    }


def test_parse_claude_wizard_screen_detects_answered_current_tab_and_submit() -> None:
    questions = _sample_three_questions()

    parsed_tab1 = parse_claude_wizard_screen(_wizard_screen_tab1(questions), questions)
    assert parsed_tab1 == {
        "answered": [True, False, False],
        "current_tab": 1,
        "on_submit_tab": False,
    }

    parsed_tab0 = parse_claude_wizard_screen(_wizard_screen_tab0(questions), questions)
    assert parsed_tab0 == {
        "answered": [False, False, False],
        "current_tab": 0,
        "on_submit_tab": False,
    }

    parsed_submit = parse_claude_wizard_screen(_wizard_screen_submit(), questions)
    assert parsed_submit == {
        "answered": [True, True, True],
        "current_tab": 3,
        "on_submit_tab": True,
    }


def test_submit_all_three_questions_from_tab_zero() -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        questions=questions,
        initial_screen=_wizard_screen_tab0(questions),
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)
    sleeps: list[float] = []
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 0, "option_index": 0},
            {"index": 1, "option_index": 0},
            {"index": 2, "option_index": 1},
        ],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=sleeps.append,
    )
    assert res["submitted"] is True
    assert res["prompt_id"] == prompt_id
    assert res["answered_count"] == 3
    assert "Push: Merge and push (Recommended)" in res["summary"]
    assert "Railway: Skip Railway" in res["summary"]
    assert runner.key_sequence() == [
        ("keys", ["1"]),
        ("keys", ["1"]),
        ("keys", ["2"]),
        ("keys", ["enter"]),
    ]


def test_submit_remaining_two_questions_from_tab_one() -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        questions=questions,
        initial_screen=_wizard_screen_tab1(questions),
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 1, "option_index": 0},
            {"index": 2, "option_index": 1},
        ],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=lambda _: None,
    )
    assert res["submitted"] is True
    assert res["answered_count"] == 2
    assert runner.key_sequence() == [
        ("keys", ["1"]),
        ("keys", ["2"]),
        ("keys", ["enter"]),
    ]


def test_submit_rewinds_left_when_changing_tab_zero_from_tab_one() -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        questions=questions,
        initial_screen=_wizard_screen_tab1(questions),
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 0, "option_index": 1},
            {"index": 1, "option_index": 0},
            {"index": 2, "option_index": 1},
        ],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=lambda _: None,
    )
    assert res["submitted"] is True
    assert runner.key_sequence() == [
        ("keys", ["left"]),
        ("keys", ["2"]),
        ("keys", ["1"]),
        ("keys", ["2"]),
        ("keys", ["enter"]),
    ]


def test_submit_custom_text_sends_type_something_digit_then_force_send() -> None:
    questions = _sample_three_questions()
    runner = MockPromptRunner(
        questions=questions,
        initial_screen=_wizard_screen_tab1(questions),
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 1, "custom_text": "Rebuild handbook only"},
            {"index": 2, "option_index": 1},
        ],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=lambda _: None,
    )
    assert res["submitted"] is True
    assert "PDFs: Rebuild handbook only" in res["summary"]
    assert runner.key_sequence() == [
        ("keys", ["4"]),
        ("send", "Rebuild handbook only"),
        ("keys", ["2"]),
        ("keys", ["enter"]),
    ]
    send_calls = [c for c in runner.calls if len(c) > 1 and c[1] == "send"]
    assert len(send_calls) == 1
    assert "--force" in send_calls[0]


def test_submit_single_question_does_not_send_stray_enter() -> None:
    single_q = [_sample_three_questions()[0]]
    screen = "\n".join(
        [
            f"\u2502 {single_q[0]['question']}",
            "\u276f 1. Merge and push (Recommended)",
            "  2. Merge locally only",
            "  3. Hold",
            "Enter to select \u00b7 Esc to cancel",
        ]
    )
    runner = MockPromptRunner(
        questions=single_q,
        initial_screen=screen,
        after_screen="\u276f ",
    )
    prompt_id = _inspect_prompt_id(runner)
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [{"index": 0, "option_index": 0}],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=lambda _: None,
    )
    assert res["submitted"] is True
    assert res["answered_count"] == 1
    assert runner.key_sequence() == [("keys", ["1"])]
    assert runner.read_calls == 2


def test_submit_multi_select_moves_down_and_toggles_space() -> None:
    multi_qs = [
        {
            "header": "Targets",
            "question": "Which PDFs should we rebuild?",
            "multiSelect": True,
            "options": [
                {"label": "Handbook", "description": "Player handbook"},
                {"label": "Dossier", "description": "GM dossier"},
                {"label": "Pack", "description": "Character pack"},
            ],
        },
        _sample_three_questions()[2],
    ]
    screen = "\n".join(
        [
            "\u2190  \u2610 Targets  \u2610 Railway  \u2714 Submit  \u2192",
            "\u2502 Which PDFs should we rebuild?",
            "\u276f \u2610 1. Handbook",
            "  \u2610 2. Dossier",
            "  \u2610 3. Pack",
            "Enter to select \u00b7 Tab/Arrow keys to navigate",
        ]
    )
    runner = MockPromptRunner(
        questions=multi_qs,
        initial_screen=screen,
        after_screen=_wizard_screen_submit(),
    )
    prompt_id = _inspect_prompt_id(runner)
    res = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 0, "option_indices": [0, 2]},
            {"index": 1, "option_index": 0},
        ],
        prompt_id=prompt_id,
        hc_runner=runner,
        cmd_runner=runner,
        sleep_fn=lambda _: None,
    )
    assert res["submitted"] is True
    assert "Targets: Handbook, Pack" in res["summary"]
    assert runner.key_sequence() == [
        ("keys", ["space"]),
        ("keys", ["down"]),
        ("keys", ["down"]),
        ("keys", ["space"]),
        ("keys", ["right"]),
        ("keys", ["1"]),
        ("keys", ["enter"]),
    ]


def test_submit_multi_select_with_custom_text_alone_and_with_options() -> None:
    multi_qs = [
        {
            "header": "Targets",
            "question": "Which PDFs should we rebuild?",
            "multiSelect": True,
            "options": [
                {"label": "Handbook", "description": "Player handbook"},
                {"label": "Dossier", "description": "GM dossier"},
                {"label": "Pack", "description": "Character pack"},
            ],
        },
        _sample_three_questions()[2],
    ]
    screen = "\n".join(
        [
            "\u2190  \u2610 Targets  \u2610 Railway  \u2714 Submit  \u2192",
            "\u2502 Which PDFs should we rebuild?",
            "\u276f \u2610 1. Handbook",
            "  \u2610 2. Dossier",
            "  \u2610 3. Pack",
            "  \u2610 4. Type something.",
            "Enter to select \u00b7 Tab/Arrow keys to navigate",
        ]
    )

    # 1. custom_text alone on multiSelect
    runner_only = MockPromptRunner(
        questions=multi_qs,
        initial_screen=screen,
        after_screen=_wizard_screen_submit(),
    )
    pid_only = _inspect_prompt_id(runner_only)
    res_only = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [{"index": 0, "custom_text": "Only extras"}],
        prompt_id=pid_only,
        hc_runner=runner_only,
        cmd_runner=runner_only,
        sleep_fn=lambda _: None,
    )
    assert res_only["submitted"] is True
    assert res_only["summary"] == "Targets: Only extras"
    assert runner_only.key_sequence() == [
        ("keys", ["down"]),
        ("keys", ["down"]),
        ("keys", ["down"]),
        ("keys", ["space"]),
        ("send", "Only extras"),
        ("keys", ["right"]),
        ("keys", ["right"]),
        ("keys", ["enter"]),
    ]

    # 2. option_indices + custom_text together on multiSelect
    runner_both = MockPromptRunner(
        questions=multi_qs,
        initial_screen=screen,
        after_screen=_wizard_screen_submit(),
    )
    pid_both = _inspect_prompt_id(runner_both)
    res_both = submit_terminal_prompt_answers(
        "dev-box-01/t188",
        [
            {"index": 0, "option_indices": [0, 2], "custom_text": "Appendix"},
            {"index": 1, "option_index": 1},
        ],
        prompt_id=pid_both,
        hc_runner=runner_both,
        cmd_runner=runner_both,
        sleep_fn=lambda _: None,
    )
    assert res_both["submitted"] is True
    assert "Targets: Handbook, Pack, Appendix" in res_both["summary"]
    assert runner_both.key_sequence() == [
        ("keys", ["space"]),
        ("keys", ["down"]),
        ("keys", ["down"]),
        ("keys", ["space"]),
        ("keys", ["down"]),
        ("keys", ["space"]),
        ("send", "Appendix"),
        ("keys", ["right"]),
        ("keys", ["2"]),
        ("keys", ["enter"]),
    ]


def test_claude_probe_normalizes_title_text_prompt_and_string_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd = str(tmp_path / "repo")
    Path(cwd).mkdir()
    proj_dir = tmp_path / ".claude" / "projects" / encode_claude_project_dir(cwd)
    proj_dir.mkdir(parents=True)
    (proj_dir / "sess.jsonl").write_text(
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_fallbacks",
                            "name": "AskUserQuestion",
                            "input": {
                                "questions": [
                                    {
                                        "title": "Deploy",
                                        "prompt": "Choose target environment?",
                                        "multi_select": True,
                                        "options": [
                                            {"title": "Staging", "description": "Use staging"},
                                            {"text": "Production"},
                                            "Skip",
                                            "   ",
                                        ],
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

    found = find_pending_claude_ask_user_question(cwd, machine="local")
    assert found is not None
    assert found["tool_use_id"] == "toolu_fallbacks"
    assert found["questions"] == [
        {
            "header": "Deploy",
            "question": "Choose target environment?",
            "multiSelect": True,
            "options": [
                {"label": "Staging", "description": "Use staging"},
                {"label": "Production", "description": ""},
                {"label": "Skip", "description": ""},
            ],
        }
    ]
