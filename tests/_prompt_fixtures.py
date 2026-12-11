"""Shared fixtures for interactive prompt inspection and submission tests."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from herdr_team.prompts import inspect_terminal_prompt

HUB_TOKEN = "prompt-test-token-1234"


def _sample_three_questions() -> list[dict[str, Any]]:
    return [
        {
            "header": "Push",
            "question": "Merge integration/web-d16 to main and push to GitHub?",
            "multiSelect": False,
            "options": [
                {"label": "Merge and push (Recommended)", "description": "Fast-forward main and push."},
                {"label": "Merge locally only", "description": "Update local main only."},
                {"label": "Hold", "description": "Leave on branch."},
            ],
        },
        {
            "header": "PDFs",
            "question": "The Playtest Edition PDFs still carry stale D-ids. Rebuild?",
            "multiSelect": False,
            "options": [
                {"label": "Clean up then rebuild (Recommended)", "description": "Strip D-ids and rebuild."},
                {"label": "Rebuild as-is", "description": "Rebuild now."},
                {"label": "Not now", "description": "Leave PDFs alone."},
            ],
        },
        {
            "header": "Railway",
            "question": "Deploy player web app to Railway now?",
            "multiSelect": False,
            "options": [
                {"label": "Deploy after push", "description": "Wait for GitHub push first."},
                {"label": "Skip Railway", "description": "Do not deploy yet."},
            ],
        },
    ]


def _wizard_screen_tab1(questions: list[dict[str, Any]]) -> str:
    q1 = questions[1]["question"]
    return "\n".join(
        [
            "\u2500" * 60,
            "\u2190  \u2612 Push  \u2610 PDFs  \u2610 Railway  \u2714 Submit  \u2192",
            "",
            f"\u2502 {q1}",
            "",
            "\u276f 1. Clean up then rebuild (Recommended)",
            "  2. Rebuild as-is",
            "  3. Not now",
            "  4. Type something.",
            "\u2500" * 60,
            "Enter to select \u00b7 Tab/Arrow keys to navigate \u00b7 Esc to cancel",
            "[hc] only its screen: it is blocked; history is not scrolled in this state",
        ]
    )


def _wizard_screen_tab0(questions: list[dict[str, Any]]) -> str:
    q0 = questions[0]["question"]
    return "\n".join(
        [
            "\u2500" * 60,
            "\u2190  \u2610 Push  \u2610 PDFs  \u2610 Railway  \u2714 Submit  \u2192",
            "",
            f"\u2502 {q0}",
            "",
            "\u276f 1. Merge and push (Recommended)",
            "  2. Merge locally only",
            "  3. Hold",
            "  4. Type something.",
            "\u2500" * 60,
            "Enter to select \u00b7 Tab/Arrow keys to navigate \u00b7 Esc to cancel",
        ]
    )


def _wizard_screen_submit() -> str:
    return "\n".join(
        [
            "\u2500" * 60,
            "\u2190  \u2612 Push  \u2612 PDFs  \u2612 Railway  \u2714 Submit  \u2192",
            "",
            "Review your answers",
            "  Push: Merge and push (Recommended)",
            "  PDFs: Clean up then rebuild (Recommended)",
            "  Railway: Skip Railway",
            "",
            "Ready to submit your answers?",
            "\u276f 1. Submit",
            "  2. Cancel",
            "\u2500" * 60,
            "Enter to select \u00b7 Tab/Arrow keys to navigate \u00b7 Esc to cancel",
        ]
    )


class MockPromptRunner:
    """Mock runner for hc get, hc read, hc keys, hc send, and hc exec."""

    def __init__(
        self,
        *,
        target: str = "dev-box-01/t188",
        cwd: str = "/home/user/git/github.com/example/sample-app",
        questions: list[dict[str, Any]] | None = None,
        initial_screen: str = "",
        after_screen: str = "",
        tool_use_id: str = "toolu_mock_1",
        app: str = "claude-code",
        use_jsonl: bool = True,
        stuck: bool = False,
    ) -> None:
        self.target = target
        self.cwd = cwd
        self.questions = questions if questions is not None else _sample_three_questions()
        self.initial_screen = initial_screen
        self.after_screen = after_screen
        self.tool_use_id = tool_use_id
        self.app = app
        self.use_jsonl = use_jsonl
        self.stuck = stuck
        self.blocked = True
        self.expecting_custom_send = False
        self.read_calls = 0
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
        del input_text, cwd
        self.calls.append(list(argv))
        sub = argv[1] if len(argv) > 1 else ""

        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )

        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {"machines": [{"id": "dev-box-01-core", "name": "dev-box-01", "state": "connected"}]}
                ),
                stderr="",
            )

        if sub == "get":
            msg = self.questions[0]["question"] if self.questions else "blocked question"
            status_obj: dict[str, Any] = (
                {
                    "app": self.app,
                    "kind": "question",
                    "msg": f"answer: {msg}",
                    "state": "blocked",
                }
                if self.blocked
                else {
                    "app": self.app,
                    "state": "working",
                }
            )
            payload = {
                "address": self.target,
                "state": "live",
                "cwd": self.cwd,
                "status": status_obj,
            }
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

        if sub == "read":
            self.read_calls += 1
            text = self.initial_screen if self.read_calls == 1 else self.after_screen
            return subprocess.CompletedProcess(argv, 0, stdout=text, stderr="")

        if sub == "keys":
            pressed = argv[3:]
            if not self.stuck:
                if pressed == ["enter"]:
                    self.blocked = False
                elif len(self.questions) == 1 and pressed and pressed[0].isdigit():
                    q0 = self.questions[0]
                    custom_sel = str(q0.get("custom_selector") or (len(q0.get("options") or []) + 1))
                    if pressed[0] == custom_sel:
                        self.expecting_custom_send = True
                    else:
                        self.blocked = False
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        if sub == "send":
            if not self.stuck and len(self.questions) == 1 and self.expecting_custom_send:
                self.expecting_custom_send = False
                self.blocked = False
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        if sub == "exec" or argv[0] == "python3":
            if not self.use_jsonl or not self.blocked:
                return subprocess.CompletedProcess(argv, 0, stdout="null", stderr="")
            res = {
                "tool_use_id": self.tool_use_id,
                "questions": self.questions,
                "session_file": "/tmp/mock-session.jsonl",
            }
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(res), stderr="")

        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=f"unexpected cmd: {argv}")


def _inspect_prompt_id(runner: MockPromptRunner) -> str:
    inspected = inspect_terminal_prompt(
        runner.target,
        hc_runner=runner,
        cmd_runner=runner,
    )
    runner.read_calls = 0
    runner.calls.clear()
    return str(inspected["prompt_id"])
