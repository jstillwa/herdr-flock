"""Shared fixtures for fleet summary extraction, caching, and LLM summarization tests."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team.config import SummaryConfig, TeamConfig


class MockSummaryHcRunner:
    """Mock `hc` CLI runner mirroring real `hc ls` vs `hc get` shapes and tracking `hc exec` calls."""

    def __init__(self, terminals: list[dict[str, Any]] | None = None) -> None:
        self.terminals: list[dict[str, Any]] = list(terminals or [])
        self.machines: list[dict[str, Any]] = []
        self.calls: list[list[str]] = []
        self.exec_handler: Any = None

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        self.calls.append(list(argv))
        sub = argv[1] if len(argv) > 1 else ""

        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )

        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            machines_out = [
                {
                    "id": m.get("id") or f"{m['name']}-core",
                    "name": m["name"],
                    "state": m.get("state", "connected"),
                }
                for m in self.machines
            ]
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": machines_out}), stderr="")

        if sub == "ls":
            stripped = []
            for term in self.terminals:
                entry = {k: v for k, v in term.items() if k not in ("labels", "foreground", "pid")}
                stripped.append(entry)
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": self.machines, "terminals": stripped}),
                stderr="",
            )

        if sub == "get":
            target = argv[2] if len(argv) > 2 else ""
            for term in self.terminals:
                if term.get("address") == target:
                    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(term), stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr='{"error":{"kind":"not_found"}}')

        if sub == "exec":
            if self.exec_handler is not None:
                return self.exec_handler(argv, input_text=input_text)
            return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unsupported")


def _encode_pi_session_dir(cwd: str | Path) -> str:
    cleaned = str(cwd).lstrip("/\\").replace(":", "-").replace("\\", "-").replace("/", "-")
    return f"--{cleaned}--"


def _write_pi_jsonl(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


def _write_pi_map(
    map_dir: Path,
    name: str,
    session_file: Path | str,
    *,
    pid: int,
    hc_terminal_id: str | None = None,
) -> Path:
    map_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(map_dir, 0o700)
    payload: dict[str, Any] = {"sessionFile": str(session_file), "pid": pid}
    if hc_terminal_id is not None:
        payload["hcTerminalId"] = hc_terminal_id
    target = map_dir / name
    target.write_text(json.dumps(payload), encoding="utf-8")
    if os.name != "nt":
        os.chmod(target, 0o600)
    return target


def _setup_pi_llm_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, MockSummaryHcRunner, TeamConfig]:
    monkeypatch.setenv("HOME", str(tmp_path))
    rt_dir = tmp_path / "rt"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt_dir))

    s1 = tmp_path / "pi1.jsonl"
    _write_pi_jsonl(
        s1,
        [
            {"id": "1", "parentId": None, "message": {"role": "user", "content": "Add healthcheck"}},
            {
                "id": "2",
                "parentId": "1",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "Added /healthz"}]},
            },
        ],
    )
    _write_pi_map(rt_dir / "herdr-pi", "hc-t1", s1, pid=101, hc_terminal_id="t1")

    hc = MockSummaryHcRunner(
        [
            {
                "address": "t1",
                "name": "worker-1",
                "state": "live",
                "agent": "zsh",
                "status": "idle",
                "foreground": {"name": "pi", "argv": ["pi"], "pid": 101, "cwd": str(tmp_path)},
            },
            {
                "address": "t2",
                "name": "shell",
                "state": "live",
                "agent": "zsh",
                "status": "",
                "foreground": {"name": "zsh", "argv": ["-zsh"], "pid": 102, "cwd": str(tmp_path)},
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
    return s1, tmp_path / "cache" / "summaries.json", hc, cfg_llm
