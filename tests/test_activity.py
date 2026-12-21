"""Tests for cross-harness activity detection, hub /activity endpoint, and team activity CLI."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Self

import httpx
import pytest

from herdr_team.activity import (
    _parse_ps_table,
    classify_descendants,
    detect_claude_open_subagents,
    detect_pi_subagents,
    probe_terminals_activity,
)
from herdr_team.cli import main as cli_main
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.prompts import encode_claude_project_dir, pi_dir_candidates
from tests._asgi import SyncASGITransport

HUB_TOKEN = "test-hub-activity-token-1234"


def test_parse_ps_tree_and_classify_descendants() -> None:
    ps_stdout = "\n".join(
        [
            "  100     1 claude           claude --dangerously-skip-permissions",
            "  101   100 zsh              /bin/zsh -l",
            "  102   101 claude           claude -p worker-task",
            "  103   101 codex            /usr/local/bin/codex exec check",
            "  104   100 node             /opt/node/bin/node /tmp/pi-subagents/runner.js",
            "  105   101 pytest           pytest -q tests/test_activity.py",
            "  106   100 cargo            cargo test --workspace",
            "  107   100 bash             /bin/bash",
            "  108   100 ps               ps -eo pid=,ppid=,comm=,args=",
            "  109   100 node             /usr/bin/node /home/dev/mcp-servers/github-mcp/index.js",
            "  110   100 pyright-langserv pyright-langserver --stdio",
            "  111   100 typescript-lang  typescript-language-server --stdio",
            "  112   100 rust-analyzer    rust-analyzer",
            "  113   100 esbuild          esbuild --service=0.20.0",
            "  114   100 tail             tail -f /tmp/dev.log",
        ]
    )
    tree, _ = _parse_ps_table(ps_stdout)
    assert 100 in tree
    assert len(tree[100]) >= 9

    res = classify_descendants(100, tree)
    assert res["subagents"] == 3
    assert res["bg_jobs"] == 2
    assert len(res["processes"]) == 4
    assert set(res["processes"]) <= {"pi-subagents", "cargo", "claude", "codex", "pytest"}
    assert "pi-subagents" in res["processes"]
    assert "cargo" in res["processes"]


def test_classify_descendants_handles_cycles_and_excludes_root() -> None:
    tree = {
        200: [(201, "bash", "bash"), (202, "pi", "pi -p task")],
        201: [(200, "claude", "claude"), (203, "make", "make build")],
        202: [(201, "zsh", "zsh")],
    }
    res = classify_descendants(200, tree)
    # 200 is excluded even though 201 points back to 200; 202 (pi) and 203 (make) counted once.
    assert res["subagents"] == 1
    assert res["bg_jobs"] == 1
    assert res["processes"] == ["pi", "make"]


def test_detect_pi_subagents_filters_state_age_and_cwd(tmp_path: Path) -> None:
    now = 1_750_000_000.0
    runs_root = tmp_path / "pi-subagents-uid-501" / "async-subagent-runs"

    # 1. Active running run matching cwd
    r1 = runs_root / "run-active"
    r1.mkdir(parents=True)
    (r1 / "status.json").write_text(
        json.dumps(
            {
                "runId": "run-active",
                "state": "running",
                "cwd": "/work/proj-a",
                "agent": "worker",
                "lastUpdate": int((now - 30) * 1000),
            }
        ),
        encoding="utf-8",
    )

    # 2. Completed run matching cwd -> ignored
    r2 = runs_root / "run-complete"
    r2.mkdir(parents=True)
    (r2 / "status.json").write_text(
        json.dumps(
            {
                "runId": "run-complete",
                "state": "complete",
                "cwd": "/work/proj-a",
                "lastUpdate": int((now - 10) * 1000),
            }
        ),
        encoding="utf-8",
    )

    # 3. Stale running run (> 20 min old) -> ignored
    r3 = runs_root / "run-stale"
    r3.mkdir(parents=True)
    (r3 / "status.json").write_text(
        json.dumps(
            {
                "runId": "run-stale",
                "state": "running",
                "cwd": "/work/proj-a",
                "updatedAt": int((now - 1500) * 1000),
            }
        ),
        encoding="utf-8",
    )

    # 4. Running run for a different cwd -> ignored
    r4 = runs_root / "run-other-cwd"
    r4.mkdir(parents=True)
    (r4 / "status.json").write_text(
        json.dumps(
            {
                "runId": "run-other-cwd",
                "state": "running",
                "cwd": "/work/proj-b",
                "updatedAt": int((now - 15) * 1000),
            }
        ),
        encoding="utf-8",
    )

    res_a = detect_pi_subagents("/work/proj-a", tmp_roots=[tmp_path], now_ts=now)
    assert res_a["subagents"] == 1
    assert "worker" in res_a["summary"]

    res_b = detect_pi_subagents("/work/proj-b", tmp_roots=[tmp_path], now_ts=now)
    assert res_b["subagents"] == 1


def test_detect_claude_open_subagents_tail_and_resolution(tmp_path: Path) -> None:
    cwd = "/work/demo-repo"
    encoded = encode_claude_project_dir(cwd)
    proj_dir = tmp_path / encoded
    proj_dir.mkdir(parents=True)
    jsonl_path = proj_dir / "session-1.jsonl"

    # Pad > 64 KiB of old unmatched tool_use before the 64 KiB tail to prove only tail is read.
    old_line = json.dumps(
        {
            "message": {
                "content": [
                    {"type": "tool_use", "id": "tu-old", "name": "Agent", "input": {"prompt": "x" * 70000}},
                ]
            }
        }
    )
    tail_open = [
        json.dumps(
            {
                "message": {
                    "content": [
                        {"type": "tool_use", "id": "tu-agent-1", "name": "Task", "input": {"description": "sub"}},
                        {
                            "type": "tool_use",
                            "id": "tu-bash-1",
                            "name": "Bash",
                            "input": {"command": "pytest", "run_in_background": True},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu-bash-fg",
                            "name": "Bash",
                            "input": {"command": "ls", "run_in_background": False},
                        },
                    ]
                }
            }
        )
    ]
    jsonl_path.write_text("\n".join([old_line, *tail_open]) + "\n", encoding="utf-8")

    open_res = detect_claude_open_subagents(cwd, claude_projects_dir=tmp_path, max_age_sec=1200)
    assert open_res["subagents"] == 1
    assert open_res["bg_jobs"] == 1
    assert "claude subagent" in open_res["summary"]
    assert "claude bg job" in open_res["summary"]

    # Append matching tool_results -> counts drop to 0
    done_line = json.dumps(
        {
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu-agent-1", "content": "done"},
                    {"type": "tool_result", "tool_use_id": "tu-bash-1", "content": "ok"},
                ]
            }
        }
    )
    with jsonl_path.open("a", encoding="utf-8") as fh:
        fh.write(done_line + "\n")

    closed_res = detect_claude_open_subagents(cwd, claude_projects_dir=tmp_path, max_age_sec=1200)
    assert closed_res["subagents"] == 0
    assert closed_res["bg_jobs"] == 0
    assert closed_res["summary"] == ""

    # Stale open session beyond max_age_sec -> non-zero while fresh, ignored once aged (C-278)
    stale_cwd = "/work/stale-repo"
    stale_proj_dir = tmp_path / encode_claude_project_dir(stale_cwd)
    stale_proj_dir.mkdir(parents=True)
    stale_jsonl = stale_proj_dir / "session-open.jsonl"
    stale_jsonl.write_text("\n".join(tail_open) + "\n", encoding="utf-8")

    fresh_open = detect_claude_open_subagents(stale_cwd, claude_projects_dir=tmp_path, max_age_sec=1200)
    assert fresh_open["subagents"] == 1
    assert fresh_open["bg_jobs"] == 1

    old_ts = time.time() - 3600
    os.utime(stale_jsonl, (old_ts, old_ts))
    stale_res = detect_claude_open_subagents(stale_cwd, claude_projects_dir=tmp_path, max_age_sec=1200)
    assert stale_res == {"subagents": 0, "bg_jobs": 0, "summary": ""}


def test_probe_terminals_activity_fuses_signals_filters_remote_and_fails_open(tmp_path: Path) -> None:
    now = 1_750_000_000.0
    runs_root = tmp_path / "tmp" / "pi-subagents-uid-1" / "async-subagent-runs" / "r1"
    runs_root.mkdir(parents=True)
    (runs_root / "status.json").write_text(
        json.dumps({"state": "running", "cwd": "/repo/pi-proj", "agent": "reviewer", "lastUpdate": now * 1000}),
        encoding="utf-8",
    )

    ps_calls = 0

    def _ps_runner() -> str:
        nonlocal ps_calls
        ps_calls += 1
        return "\n".join(
            [
                "  500     1 zsh     /bin/zsh -l",
                "  501   500 pi      pi",
                "  502   501 pytest  pytest -q",
                "  600     1 claude  claude",
                "  601   600 claude  claude -p child",
            ]
        )

    terminals: list[dict[str, Any]] = [
        {"address": "t1", "state": "live", "agent": "pi", "cwd": "/repo/pi-proj", "pid": 500},
        {"address": "dev-box-01/t2", "state": "live", "agent": "claude", "cwd": "/repo/c", "pid": 600},
        {"address": "other-host/t3", "state": "live", "agent": "claude", "cwd": "/repo/x", "pid": 600},
        {"address": "t4", "state": "finished", "agent": "pi", "cwd": "/repo/pi-proj", "pid": 500},
    ]

    out = probe_terminals_activity(
        terminals,
        local_machine="dev-box-01",
        ps_runner=_ps_runner,
        tmp_roots=[tmp_path / "tmp"],
        claude_projects_dir=tmp_path / "claude",
        now_ts=now,
    )
    assert ps_calls == 1
    assert "t1" in out and "dev-box-01/t1" in out
    assert out["t1"]["subagents"] == 1
    assert out["t1"]["bg_jobs"] == 1
    assert "pi_subagents" in out["t1"]["sources"]
    assert "os_ps" in out["t1"]["sources"]

    assert "t2" in out and "dev-box-01/t2" in out
    assert out["dev-box-01/t2"]["subagents"] == 1

    # Remote and finished terminals excluded
    assert "other-host/t3" not in out
    assert "t3" not in out
    assert "t4" not in out

    # Fails open cleanly when ps_runner raises
    def _boom() -> str:
        raise RuntimeError("ps broken")

    safe_out = probe_terminals_activity(
        [{"address": "t1", "state": "live", "pid": 1}],
        ps_runner=_boom,
        tmp_roots=[tmp_path / "missing"],
        claude_projects_dir=tmp_path / "missing2",
    )
    assert safe_out["t1"]["subagents"] == 0
    assert safe_out["t1"]["bg_jobs"] == 0


def test_hub_activity_endpoint_auth_and_reconcile_cache(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-box-01",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
            unauth = raw_client.get("/activity")
            assert unauth.status_code == 401

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            initial = hub.get_activity()
            assert initial["items"] == {}
            assert initial["hub_machine"] == "dev-box-01"
            assert initial["updated_at"] is None

            rec = hub.reconcile(
                snapshot={
                    "terminals": [
                        {"address": "t10", "state": "live", "agent": "pi", "cwd": str(tmp_path)},
                        {"address": "remote-box/t99", "state": "live", "agent": "claude"},
                    ]
                }
            )
            assert "reconciled" in rec or isinstance(rec, dict)

            after = hub.get_activity()
            assert after["updated_at"] is not None
            assert "t10" in after["items"]
            assert "dev-box-01/t10" in after["items"]
            assert "remote-box/t99" not in after["items"]
    finally:
        app.state.store.close()


def test_cli_activity_local_json(tmp_path: Path, capsys: Any) -> None:
    def _fake_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["hc", "server", "status"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": [{"id": "rem-core-1", "name": "remote", "state": "connected"}]}),
                stderr="",
            )
        assert argv[:2] == ["hc", "ls"]
        payload = {
            "terminals": [
                {"address": "t7", "state": "live", "agent": "pi", "cwd": str(tmp_path)},
                {"address": "remote/t8", "state": "live", "agent": "claude", "cwd": str(tmp_path)},
            ]
        }
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    rc = cli_main(
        ["activity", "--local", "--json"],
        cfg=TeamConfig(),
        hc_runner=_fake_hc,
    )
    assert rc == 0
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["local_only"] is True
    assert parsed["machine"] == "core:local-core-1"
    assert "core:local-core-1/t7" in parsed["items"]
    assert "core:rem-core-1/t8" not in parsed["items"]
    assert "remote/t8" not in parsed["items"]


def test_activity_dots_and_spaces_cwd_pi_and_claude(tmp_path: Path) -> None:
    now = 1_750_000_000.0
    cwd = str(tmp_path / "org.v2" / "My Repo.work")
    Path(cwd).mkdir(parents=True)
    primary_enc, legacy_enc = pi_dir_candidates(cwd)

    runs_root = tmp_path / "pi-subagents-uid-501" / "async-subagent-runs"
    for run_id, sess_enc, agent_name in (
        ("run-primary", primary_enc, "worker-primary"),
        ("run-legacy", legacy_enc, "worker-legacy"),
    ):
        rdir = runs_root / run_id
        rdir.mkdir(parents=True)
        (rdir / "status.json").write_text(
            json.dumps(
                {
                    "runId": run_id,
                    "state": "running",
                    "sessionId": f"{sess_enc}/2026-12-01.jsonl",
                    "agent": agent_name,
                    "lastUpdate": int((now - 15) * 1000),
                }
            ),
            encoding="utf-8",
        )

    pi_res = detect_pi_subagents(cwd, tmp_roots=[tmp_path], now_ts=now)
    assert pi_res["subagents"] == 2
    assert "worker-primary" in pi_res["summary"]
    assert "worker-legacy" in pi_res["summary"]

    claude_projects = tmp_path / "claude-projects"
    cdir = claude_projects / encode_claude_project_dir(cwd)
    cdir.mkdir(parents=True)
    (cdir / "sess.jsonl").write_text(
        json.dumps(
            {
                "message": {
                    "content": [
                        {"type": "tool_use", "id": "tu-dots-spaces", "name": "Agent", "input": {"description": "sub"}},
                    ]
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    claude_res = detect_claude_open_subagents(cwd, claude_projects_dir=claude_projects, max_age_sec=1200)
    assert claude_res["subagents"] == 1


def test_probe_terminals_activity_scans_tmp_once_per_tick(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    now = 1_750_000_000.0
    runs_root = tmp_path / "pi-subagents-uid-501" / "async-subagent-runs"
    for idx in range(3):
        rdir = runs_root / f"run-{idx}"
        rdir.mkdir(parents=True)
        (rdir / "status.json").write_text(
            json.dumps(
                {
                    "runId": f"run-{idx}",
                    "state": "running",
                    "cwd": f"/repo/proj-{idx}",
                    "agent": f"worker-{idx}",
                    "lastUpdate": int((now - 10) * 1000),
                }
            ),
            encoding="utf-8",
        )

    glob_calls = 0
    read_calls = 0
    orig_glob = Path.glob
    orig_read_text = Path.read_text

    def counting_glob(self: Path, pattern: str) -> Any:
        nonlocal glob_calls
        if "pi-subagents-uid-" in pattern:
            glob_calls += 1
        return orig_glob(self, pattern)

    def counting_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal read_calls
        if self.name == "status.json" and str(tmp_path) in str(self):
            read_calls += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", counting_glob)
    monkeypatch.setattr(Path, "read_text", counting_read_text)

    terminals = [{"address": f"t{i}", "state": "live", "agent": "pi", "cwd": f"/repo/proj-{i}"} for i in range(6)]
    out = probe_terminals_activity(
        terminals,
        ps_runner=lambda: "",
        tmp_roots=[tmp_path],
        claude_projects_dir=tmp_path / "missing-claude",
        now_ts=now,
    )
    assert glob_calls == 1
    assert read_calls == 3
    assert out["t0"]["subagents"] == 1
    assert out["t1"]["subagents"] == 1
    assert out["t2"]["subagents"] == 1
    assert out["t3"]["subagents"] == 0
    assert out["t5"]["subagents"] == 0


def test_pi_subagents_rejects_unattributable_records(tmp_path: Path) -> None:
    now = 1_750_000_000.0
    runs_root = tmp_path / "pi-subagents-uid-501" / "async-subagent-runs"
    for name, payload in (
        ("no-cwd-no-sid", {"runId": "r1", "state": "running", "agent": "ghost", "lastUpdate": now * 1000}),
        (
            "no-cwd-bare-sid",
            {"runId": "r2", "state": "running", "sessionId": "plain-id", "agent": "ghost2", "lastUpdate": now * 1000},
        ),
    ):
        rdir = runs_root / name
        rdir.mkdir(parents=True)
        (rdir / "status.json").write_text(json.dumps(payload), encoding="utf-8")

    res = detect_pi_subagents("/work/proj-a", tmp_roots=[tmp_path], now_ts=now)
    assert res == {"subagents": 0, "summary": ""}


def test_probe_claude_shared_cwd_isolates_sessions_and_indexes_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cwd = str(tmp_path / "shared-claude-repo")
    Path(cwd).mkdir()
    projects_dir = tmp_path / "claude-projects"
    sessions_dir = tmp_path / "claude-sessions"
    sessions_dir.mkdir()

    enc = encode_claude_project_dir(cwd)
    pdir = projects_dir / enc
    pdir.mkdir(parents=True)
    # Newer session has an open subagent; older session is idle
    s_idle = pdir / "sess-idle.jsonl"
    s_busy = pdir / "sess-busy.jsonl"
    s_idle.write_text(json.dumps({"message": {"content": [{"type": "text", "text": "ok"}]}}) + "\n", encoding="utf-8")
    s_busy.write_text(
        json.dumps(
            {
                "message": {
                    "content": [{"type": "tool_use", "id": "tu-1", "name": "Agent", "input": {"description": "sub"}}]
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    now = time.time()
    os.utime(s_idle, (now - 30, now - 30))
    os.utime(s_busy, (now - 5, now - 5))

    # Case 1: unverified terminals in same cwd must NOT share Claude's newest log, and dir glob runs at most once
    glob_calls = 0
    orig_glob = Path.glob

    def counting_glob(self: Path, pattern: str) -> Any:
        nonlocal glob_calls
        if self == pdir and pattern == "*.jsonl":
            glob_calls += 1
        return orig_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", counting_glob)

    out_unverified = probe_terminals_activity(
        [
            {"address": "c1", "state": "live", "agent": "claude", "cwd": cwd, "pid": 401},
            {"address": "c2", "state": "live", "agent": "claude", "cwd": cwd, "pid": 402},
        ],
        ps_runner=lambda: "",
        tmp_roots=[tmp_path / "empty-tmp"],
        claude_projects_dir=projects_dir,
        claude_sessions_dir=sessions_dir,
    )
    assert glob_calls == 0
    assert out_unverified["c1"]["subagents"] == 0
    assert out_unverified["c2"]["subagents"] == 0

    # Case 2: verified via ~/.claude/sessions/<pid>.json -> each terminal gets its own exact session
    (sessions_dir / "401.json").write_text(
        json.dumps({"pid": 401, "sessionId": "sess-busy", "cwd": cwd}), encoding="utf-8"
    )
    (sessions_dir / "402.json").write_text(
        json.dumps({"pid": 402, "sessionId": "sess-idle", "cwd": cwd}), encoding="utf-8"
    )

    out_verified = probe_terminals_activity(
        [
            {"address": "c1", "state": "live", "agent": "claude", "cwd": cwd, "pid": 401},
            {"address": "c2", "state": "live", "agent": "claude", "cwd": cwd, "pid": 402},
        ],
        ps_runner=lambda: "",
        tmp_roots=[tmp_path / "empty-tmp"],
        claude_projects_dir=projects_dir,
        claude_sessions_dir=sessions_dir,
    )
    assert out_verified["c1"]["subagents"] == 1
    assert out_verified["c2"]["subagents"] == 0


def test_cli_activity_hub_merge_qualifies_by_machine_without_overwriting(
    tmp_path: Path,
    capsys: Any,
) -> None:
    class FakeHub:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get_activity(self) -> dict[str, Any]:
            return {
                "hub_machine": "remote-hub",
                "updated_at": "2026-11-30T00:00:00+00:00",
                "items": {
                    # Legacy unqualified key from remote hub + canonical remote key
                    "t1": {"subagents": 2, "bg_jobs": 0, "summary": "remote t1", "sources": ["os_ps"]},
                    "core:rem-core-1/t2": {"subagents": 3, "bg_jobs": 1, "summary": "remote t2", "sources": ["os_ps"]},
                },
            }

    def fake_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["hc", "server", "status"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": [{"id": "rem-core-1", "name": "remote-hub", "state": "connected"}]}),
                stderr="",
            )
        assert argv[:2] == ["hc", "ls"]
        payload = {
            "terminals": [
                {"address": "t1", "state": "live", "agent": "pi", "cwd": str(tmp_path), "pid": 100},
            ]
        }
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    rc = cli_main(
        ["activity", "--json"],
        cfg=TeamConfig(),
        hc_runner=fake_hc,
        hub_client=FakeHub(),  # type: ignore[arg-type]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    items = parsed["items"]
    assert "t1" not in items
    assert "core:rem-core-1/t1" in items
    assert items["core:rem-core-1/t1"]["subagents"] == 2
    assert items["core:rem-core-1/t2"]["subagents"] == 3
    assert "core:local-core-1/t1" in items
    assert items["core:local-core-1/t1"]["subagents"] == 0
