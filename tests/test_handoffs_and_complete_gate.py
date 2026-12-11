"""Tests for structured handoff contract and verification gate on `team complete`."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.beads import BeadsError
from herdr_team.commands._common import STAGE_REVIEW
from herdr_team.commands.complete import complete_bead
from herdr_team.config import TeamConfig
from herdr_team.handoffs import (
    build_handoff_contract,
    enforce_verification_gate,
    is_passing_verification,
    normalize_str_list,
    normalize_verification,
)
from herdr_team.hub.app import create_app
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, run_migrations
from herdr_team.hub_client import HubClient

HUB_TOKEN = "test-hub-token-handoffs"


class _FakeBd:
    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = issues or {}

    def get_issue(
        self, bead_id: str, include_comments: bool = True, include_dependents: bool = False
    ) -> dict[str, Any]:
        del include_comments, include_dependents
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        return dict(self.issues[bead_id])

    def update_issue(self, bead_id: str, **fields: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        labels = list(issue.get("labels") or [])
        for lbl in fields.get("add_labels") or ():
            if lbl not in labels:
                labels.append(lbl)
        for lbl in fields.get("remove_labels") or ():
            labels = [x for x in labels if x != lbl]
        issue["labels"] = labels
        return dict(issue)

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        return self.update_issue(bead_id, add_labels=[label])

    def remove_label(self, bead_id: str, label: str) -> dict[str, Any]:
        return self.update_issue(bead_id, remove_labels=[label])

    def close_issue(self, bead_id: str, reason: str | None = None) -> dict[str, Any]:
        del reason
        issue = self.issues[bead_id]
        issue["status"] = "closed"
        return dict(issue)

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        self.issues[bead_id].setdefault("comments", []).append({"author": author, "text": text})
        return {"bead_id": bead_id, "text": text}

    def close(self) -> None:
        return None


class _FakeHc:
    def __init__(self, own_core: str = "core:local-core-1") -> None:
        self.own_core = own_core
        self.terminals: list[dict[str, Any]] = []
        self.exec_calls: list[list[str]] = []
        self.exec_handler: Any = None

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> Any:
        del input_text, cwd
        args = argv[1:] if argv and argv[0] == "hc" else list(argv)
        if args[:2] == ["server", "status"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"core": {"id": self.own_core.split(":", 1)[1], "name": "local-box"}}),
                stderr="",
            )
        if args[:2] == ["machine", "ls"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": [{"name": "remote-box", "id": "remote-core-2", "state": "connected"}]}),
                stderr="",
            )
        if args[:1] == ["ls"]:
            payload = {"machines": [], "terminals": list(self.terminals)}
            if argv and argv[0] == "hc":
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")
            return payload
        if args[:1] == ["send"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        if args[:1] == ["exec"]:
            self.exec_calls.append(list(args))
            if self.exec_handler is not None:
                return self.exec_handler(args)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")


class _AsgiHubTransport(HubClient):
    """HubClient wired directly to a FastAPI TestClient."""

    def __init__(self, tc: TestClient, token: str) -> None:
        super().__init__("http://testserver", token)
        self._tc = tc

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        hdrs = {"Authorization": f"Bearer {HUB_TOKEN}", **(headers or {})}
        return self._tc.request(method, path, params=params, json=json_body, headers=hdrs)


def _make_env(tmp_path: Path) -> tuple[TeamConfig, Any, TestClient, _AsgiHubTransport, _FakeBd, _FakeHc]:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    hc = _FakeHc()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:local-core-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        hc_runner=hc,
        start_scheduler=False,
    )
    tc = TestClient(app)
    tc.__enter__()
    hub = _AsgiHubTransport(tc, HUB_TOKEN)
    bd = _FakeBd(
        {
            "bd-1": {
                "id": "bd-1",
                "title": "First",
                "status": "in_progress",
                "labels": ["project:alpha"],
                "comments": [],
            },
            "bd-2": {
                "id": "bd-2",
                "title": "Second",
                "status": "in_progress",
                "labels": ["project:alpha"],
                "comments": [],
            },
        }
    )
    cfg = TeamConfig(
        hub_url="http://testserver",
        hub_token_file=str(tmp_path / "hub.token"),
        bd_url="http://127.0.0.1:8420",
        bd_token_file=str(tmp_path / "bd.token"),
    )
    return cfg, app, tc, hub, bd, hc


def test_handoff_contract_validation_and_verification_gate_helpers() -> None:
    assert normalize_str_list([" a.py ", "b.py", "a.py", ""], "files") == ["a.py", "b.py"]
    with pytest.raises(TypeError, match="must be a list"):
        normalize_str_list("a.py", "files")
    with pytest.raises(TypeError, match="must be a string"):
        normalize_str_list([123], "files")

    assert normalize_verification(None) == {"cmd": "", "exit_code": None}
    assert normalize_verification({"cmd": " pytest -q ", "exit_code": 0}) == {"cmd": "pytest -q", "exit_code": 0}
    with pytest.raises(TypeError, match="integer or null"):
        normalize_verification({"cmd": "pytest", "exit_code": True})
    with pytest.raises(ValueError, match="requires a non-empty"):
        normalize_verification({"cmd": "", "exit_code": 0})
    with pytest.raises(ValueError, match="must be an integer"):
        normalize_verification({"cmd": "pytest", "exit_code": None})

    assert is_passing_verification({"cmd": "pytest -q", "exit_code": 0}) is True
    assert is_passing_verification({"cmd": "pytest -q", "exit_code": 1}) is False
    assert is_passing_verification({"cmd": "", "exit_code": 0}) is False
    assert is_passing_verification({"cmd": "pytest", "exit_code": False}) is False

    out_ok, gate_ok = enforce_verification_gate(
        requested_outcome="done",
        verification={"cmd": "pytest -q", "exit_code": 0},
    )
    assert out_ok == "done"
    assert gate_ok == {"required": True, "passed": True, "downgraded": False, "reason": ""}

    out_missing, gate_missing = enforce_verification_gate(
        requested_outcome="done",
        verification={"cmd": "", "exit_code": None},
    )
    assert out_missing == "review"
    assert gate_missing["downgraded"] is True
    assert gate_missing["passed"] is False

    out_fail, gate_fail = enforce_verification_gate(
        requested_outcome="done",
        verification={"cmd": "pytest -q", "exit_code": 2},
    )
    assert out_fail == "review"
    assert gate_fail["downgraded"] is True
    assert "exit_code=2" in gate_fail["reason"]

    contract = build_handoff_contract(
        outcome="review",
        artifacts=["report.md"],
        files=["src/a.py", "src/a.py"],
        verification={"cmd": "pytest", "exit_code": 1},
        next_step="Fix test_foo",
    )
    assert contract == {
        "outcome": "review",
        "artifacts": ["report.md"],
        "files": ["src/a.py"],
        "verification": {"cmd": "pytest", "exit_code": 1},
        "next": "Fix test_foo",
    }


def test_hub_handoffs_migration_routes_snapshot_and_gate(tmp_path: Path) -> None:
    db_file = tmp_path / "mig.db"
    conn = sqlite3.connect(db_file)
    try:
        ver = run_migrations(conn)
        assert ver == LATEST_SCHEMA_VERSION
        assert run_migrations(conn) == LATEST_SCHEMA_VERSION
        cols = {row[1] for row in conn.execute("PRAGMA table_info(handoffs)").fetchall()}
        assert {
            "id",
            "bead_id",
            "run_id",
            "agent",
            "project",
            "outcome",
            "requested_outcome",
            "artifacts_json",
            "files_json",
            "verification_cmd",
            "verification_exit_code",
            "next_step",
            "created_at",
        }.issubset(cols)
    finally:
        conn.close()

    _, app, tc, hub, _, _ = _make_env(tmp_path)
    try:
        health = hub.healthz()
        assert "handoffs" in health["features"]

        snap0 = tc.get("/snapshot", headers={"Authorization": f"Bearer {HUB_TOKEN}"}).json()
        assert snap0["handoffs"] == []
        rev0 = snap0["revision"]

        # Hub enforces verification gate on POST /handoffs too
        h_downgraded = hub.create_handoff(
            bead_id="bd-1",
            run_id="r-1",
            agent="coder",
            project="alpha",
            outcome="done",
            artifacts=["sha:abc"],
            files=["a.py"],
            verification={"cmd": "pytest", "exit_code": 1},
            next_step="Fix assertion",
        )
        assert h_downgraded["outcome"] == "review"
        assert h_downgraded["requested_outcome"] == "done"
        assert h_downgraded["verification_gate"]["downgraded"] is True
        assert h_downgraded["verification"] == {"cmd": "pytest", "exit_code": 1}

        snap1 = tc.get("/snapshot", headers={"Authorization": f"Bearer {HUB_TOKEN}"}).json()
        assert snap1["revision"] > rev0
        assert len(snap1["handoffs"]) == 1
        assert snap1["handoffs"][0]["id"] == h_downgraded["id"]

        h_pass = hub.create_handoff(
            bead_id="bd-1",
            run_id="r-1",
            agent="verifier",
            project="alpha",
            outcome="done",
            files=["a.py"],
            verification={"cmd": "pytest", "exit_code": 0},
            next_step="Ready to merge",
        )
        assert h_pass["outcome"] == "done"
        assert h_pass["verification_gate"]["passed"] is True

        listed = hub.list_handoffs(bead_id="bd-1")
        assert [x["id"] for x in listed] == [h_pass["id"], h_downgraded["id"]]
    finally:
        hub.close()
        tc.__exit__(None, None, None)
        app.state.store.close()


def test_complete_cli_records_contract_and_enforces_verification_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    cfg, app, tc, hub, bd, hc = _make_env(tmp_path)
    try:
        hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})
        lead = hub.create_run_intent(
            "", "lead", "core:local-core-1", project="alpha", terminal="core:local-core-1/t0", is_temp=False
        )
        hub.update_run(lead["id"], status="running")

        wt_dir = tmp_path / "wt1"
        wt_dir.mkdir()
        run1 = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:local-core-1",
            project="alpha",
            worktree=str(wt_dir),
            terminal="core:local-core-1/t1",
            lead_addr="core:local-core-1/t0",
        )
        hub.update_run(run1["id"], status="running")

        # 1. --outcome done without verification lands in review
        rc1 = cli.main(
            [
                "complete",
                "bd-1",
                "--outcome",
                "done",
                "--run",
                run1["id"],
                "--files",
                "src/a.py,src/b.py",
                "--artifact",
                "diff.patch",
                "--next",
                "Run pytest before closing",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["outcome"] == "review"
        assert out1["requested_outcome"] == "done"
        assert out1["verification_gate"]["downgraded"] is True
        assert out1["handoff"]["outcome"] == "review"
        assert out1["handoff"]["files"] == ["src/a.py", "src/b.py"]
        assert out1["handoff"]["artifacts"] == ["diff.patch"]
        assert out1["handoff"]["verification"] == {"cmd": "", "exit_code": None}
        assert out1["handoff"]["next"] == "Run pytest before closing"
        assert bd.issues["bd-1"]["status"] == "in_progress"
        assert STAGE_REVIEW in bd.issues["bd-1"]["labels"]
        assert hub.get_run(run1["id"])["outcome"] == "review"

        # 2. Executing failing --verify-cmd on bd-2 downgrades done -> review and records exit_code
        wt_dir2 = tmp_path / "wt2"
        wt_dir2.mkdir()
        run2 = hub.create_run_intent(
            "bd-2",
            "coder",
            "core:local-core-1",
            project="alpha",
            worktree=str(wt_dir2),
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t0",
        )
        hub.update_run(run2["id"], status="running")

        executed_verify: list[tuple[list[str], str | None]] = []

        expected_shell_prefix = (
            ["powershell", "-NoProfile", "-NonInteractive", "-Command"] if os.name == "nt" else ["/bin/sh", "-c"]
        )

        def fake_cmd_runner(
            argv: list[str], *, input_text: str | None = None, cwd: str | None = None
        ) -> subprocess.CompletedProcess[str]:
            del input_text
            if argv[: len(expected_shell_prefix)] == expected_shell_prefix:
                executed_verify.append((list(argv), cwd))
                if "fail-cmd" in argv[-1]:
                    return subprocess.CompletedProcess(argv, 2, stdout="", stderr="2 failed")
                return subprocess.CompletedProcess(argv, 0, stdout="all passed", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        rc2 = cli.main(
            [
                "complete",
                "bd-2",
                "--outcome",
                "done",
                "--run",
                run2["id"],
                "--verify-cmd",
                "fail-cmd",
                "--file",
                "src/x.py",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            cmd_runner=fake_cmd_runner,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert executed_verify == [([*expected_shell_prefix, "fail-cmd"], str(wt_dir2))]
        assert out2["outcome"] == "review"
        assert out2["verification_gate"]["downgraded"] is True
        assert out2["handoff"]["verification"] == {"cmd": "fail-cmd", "exit_code": 2}
        assert bd.issues["bd-2"]["status"] == "in_progress"
        assert STAGE_REVIEW in bd.issues["bd-2"]["labels"]

        # 3. Executing passing --verify-cmd closes bd-2 as done
        rc2_pass = cli.main(
            [
                "complete",
                "bd-2",
                "--outcome",
                "done",
                "--run",
                run2["id"],
                "--verify-cmd",
                "pass-cmd",
                "--file",
                "src/x.py",
                "--next",
                "Merge branch",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            cmd_runner=fake_cmd_runner,
        )
        assert rc2_pass == 0
        out2_pass = json.loads(capsys.readouterr().out)
        assert out2_pass["outcome"] == "done"
        assert out2_pass["verification_gate"]["passed"] is True
        assert out2_pass["verification_gate"]["downgraded"] is False
        assert out2_pass["handoff"]["verification"] == {"cmd": "pass-cmd", "exit_code": 0}
        assert bd.issues["bd-2"]["status"] == "closed"
        assert STAGE_REVIEW not in bd.issues["bd-2"]["labels"]

        # 4. --handoff JSON file + two-step review -> done inheritance
        handoff_file = tmp_path / "handoff.json"
        handoff_file.write_text(
            json.dumps(
                {
                    "artifacts": ["sha:deadbeef"],
                    "files": ["src/a.py"],
                    "verification": {"cmd": "pytest tests/test_a.py", "exit_code": 0},
                    "next": "Approve and merge",
                }
            ),
            encoding="utf-8",
        )
        rc1_rev = cli.main(
            [
                "complete",
                "bd-1",
                "--outcome",
                "review",
                "--run",
                run1["id"],
                "--handoff",
                f"@{handoff_file}",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc1_rev == 0
        out1_rev = json.loads(capsys.readouterr().out)
        assert out1_rev["outcome"] == "review"
        assert out1_rev["handoff"]["verification"] == {"cmd": "pytest tests/test_a.py", "exit_code": 0}

        # Now `team complete bd-1 --outcome done` inherits passing verification from run1
        rc1_done = cli.main(
            ["complete", "bd-1", "--outcome", "done", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc1_done == 0
        out1_done = json.loads(capsys.readouterr().out)
        assert out1_done["outcome"] == "done"
        assert out1_done["handoff"]["verification"] == {"cmd": "pytest tests/test_a.py", "exit_code": 0}
        assert bd.issues["bd-1"]["status"] == "closed"
    finally:
        hub.close()
        tc.__exit__(None, None, None)
        app.state.store.close()


def test_complete_does_not_inherit_stale_verification_across_new_run_and_supports_remote_verify(
    tmp_path: Path,
) -> None:
    cfg, app, tc, hub, bd, hc = _make_env(tmp_path)
    del cfg
    try:
        bd.issues["bd-3"] = {"id": "bd-3", "title": "Remote", "status": "in_progress", "labels": [], "comments": []}
        # Run 1 records passing verification in review
        r1 = hub.create_run_intent(
            "bd-3",
            "coder",
            "core:remote-core-2",
            worktree="/remote/wt1",
            terminal="core:remote-core-2/t1",
        )
        hub.update_run(r1["id"], status="running")
        res_r1 = complete_bead(
            bead_id="bd-3",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            run_id=r1["id"],
            verification={"cmd": "pytest", "exit_code": 0},
            hc_runner=hc,
        )
        assert res_r1["outcome"] == "review"

        # Run 2 starts later on bd-3; calling done without new verification must NOT inherit r1's verification
        r2 = hub.create_run_intent(
            "bd-3",
            "coder",
            "core:remote-core-2",
            worktree="/remote/wt2",
            terminal="core:remote-core-2/t2",
        )
        hub.update_run(r2["id"], status="running")
        res_r2_unverified = complete_bead(
            bead_id="bd-3",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            run_id=r2["id"],
            hc_runner=hc,
        )
        assert res_r2_unverified["outcome"] == "review"
        assert res_r2_unverified["verification_gate"]["downgraded"] is True
        assert bd.issues["bd-3"]["status"] == "in_progress"

        # Remote verification execution routes through hc exec --on remote-box --cwd /remote/wt2
        def remote_exec(args: list[str]) -> subprocess.CompletedProcess[str]:
            assert "--on" in args and "remote-box" in args
            assert "--cwd" in args and "/remote/wt2" in args
            return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

        hc.exec_handler = remote_exec
        res_r2_verified = complete_bead(
            bead_id="bd-3",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            run_id=r2["id"],
            verify_cmd="pytest -q",
            hc_runner=hc,
        )
        assert res_r2_verified["outcome"] == "done"
        assert res_r2_verified["handoff"]["verification"] == {"cmd": "pytest -q", "exit_code": 0}
        assert bd.issues["bd-3"]["status"] == "closed"
        assert len(hc.exec_calls) == 1
    finally:
        hub.close()
        tc.__exit__(None, None, None)
        app.state.store.close()


def test_complete_real_subprocess_verify_timeout_and_persistent_handoff_isolation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg, app, tc, hub, bd, hc = _make_env(tmp_path)
    try:
        pers = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:local-core-1",
            project="alpha",
            worktree=str(tmp_path),
            terminal="core:local-core-1/t5",
            is_temp=False,
        )
        hub.update_run(pers["id"], status="running")

        # Real subprocess timeout -> exit_code 124, downgraded to review
        rc_to = cli.main(
            [
                "complete",
                "bd-1",
                "--outcome",
                "done",
                "--run",
                pers["id"],
                "--verify-cmd",
                "sleep 1",
                "--verify-timeout",
                "0.05",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_to == 0
        out_to = json.loads(capsys.readouterr().out)
        assert out_to["outcome"] == "review"
        assert out_to["verification_gate"]["downgraded"] is True
        assert out_to["handoff"]["verification"] == {"cmd": "sleep 1", "exit_code": 124}
        assert bd.issues["bd-1"]["status"] == "in_progress"

        # Persistent teammate moves to bd-2 and passes real subprocess check
        hub.update_run(pers["id"], bead_id="bd-2")
        rc_ok = cli.main(
            [
                "complete",
                "bd-2",
                "--outcome",
                "done",
                "--run",
                pers["id"],
                "--verify-cmd",
                "exit 0",
                "--file",
                "b.py",
                "--next",
                "Done",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc_ok == 0
        out_ok = json.loads(capsys.readouterr().out)
        assert out_ok["outcome"] == "done"
        assert out_ok["handoff"]["verification"] == {"cmd": "exit 0", "exit_code": 0}
        assert bd.issues["bd-2"]["status"] == "closed"

        # Both handoffs preserved separately by bead_id
        h1 = hub.list_handoffs(bead_id="bd-1")
        h2 = hub.list_handoffs(bead_id="bd-2")
        assert len(h1) == 1 and h1[0]["outcome"] == "review"
        assert len(h2) == 1 and h2[0]["outcome"] == "done"
    finally:
        hub.close()
        tc.__exit__(None, None, None)
        app.state.store.close()


def test_complete_bead_accepts_complete_request_dataclass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dataclasses
    import inspect

    from herdr_team import cli as cli_mod
    from herdr_team.commands import complete as complete_mod
    from herdr_team.commands.complete import CompleteRequest

    assert dataclasses.is_dataclass(CompleteRequest)
    assert cli_mod.CompleteRequest is CompleteRequest
    assert len(inspect.signature(complete_mod.complete_bead).parameters) <= 2

    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    cfg, app, tc, hub, bd, hc = _make_env(tmp_path)
    try:
        run = hub.create_run_intent(
            "bd-1",
            "coder",
            "core:local-core-1",
            project="alpha",
            worktree=str(tmp_path),
            terminal="core:local-core-1/t5",
            is_temp=False,
        )
        hub.update_run(run["id"], status="running")
        req = CompleteRequest(
            bead_id="bd-1",
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            outcome="done",
            note="Verified via CompleteRequest",
            run_id=run["id"],
            files=["a.py"],
            verify_cmd="pytest -q",
            verify_exit_code=0,
            next_step="Merge",
            cfg=cfg,
            hc_runner=hc,
        )
        res = complete_bead(req)
        assert res["outcome"] == "done"
        assert res["handoff"]["files"] == ["a.py"]
        assert bd.issues["bd-1"]["status"] == "closed"

        with pytest.raises(TypeError, match="cannot combine CompleteRequest"):
            complete_bead(req, outcome="review")
    finally:
        hub.close()
        tc.__exit__(None, None, None)
        app.state.store.close()


def test_run_verification_command_selects_powershell_on_windows_and_sh_on_posix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tmp_path
    from herdr_team.handoffs import run_verification_command
    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP

    orig_os_name = os.name
    seen: list[tuple[list[str], str | None]] = []

    def fake_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text
        seen.append((list(argv), cwd))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    # 1. Local POSIX -> /bin/sh -c
    monkeypatch.setattr(os, "name", "posix")
    ver_posix, err_posix = run_verification_command(
        "pytest -q",
        target_run={"worktree": "/tmp/herdr-wt", "machine": "local"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=fake_runner,
        timeout_sec=10.0,
    )
    assert ver_posix == {"cmd": "pytest -q", "exit_code": 0}
    assert err_posix == ""
    assert seen[-1] == (["/bin/sh", "-c", "pytest -q"], "/tmp/herdr-wt")

    # 2. Local Windows -> PowerShell
    monkeypatch.setattr(os, "name", "nt")
    ver_win_local, err_win_local = run_verification_command(
        "pytest -q",
        target_run={"worktree": "/tmp/herdr-wt", "machine": "local"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=fake_runner,
        timeout_sec=10.0,
    )
    assert ver_win_local == {"cmd": "pytest -q", "exit_code": 0}
    assert err_win_local == ""
    assert seen[-1] == (["powershell", "-NoProfile", "-NonInteractive", "-Command", "pytest -q"], "/tmp/herdr-wt")

    # Restore host os.name for remote tests
    monkeypatch.setattr(os, "name", orig_os_name)

    # 3. Remote Windows detected via drive-letter path (no extra probe call)
    remote_calls: list[list[str]] = []

    def remote_drive_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        remote_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    ver_win_drive, _ = run_verification_command(
        "pytest -q",
        target_run={"worktree": r"C:\Users\dev\wt", "machine": "win-box"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=remote_drive_runner,
        timeout_sec=10.0,
    )
    assert ver_win_drive == {"cmd": "pytest -q", "exit_code": 0}
    assert len(remote_calls) == 1
    assert remote_calls[0] == [
        "hc",
        "exec",
        "--on",
        "win-box",
        "--cwd",
        r"C:\Users\dev\wt",
        "--",
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "pytest -q",
    ]

    # 4. Remote Windows detected via OS probe when worktree/repo is empty
    probe_and_exec: list[list[str]] = []

    def remote_probe_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        probe_and_exec.append(list(argv))
        inner = argv[argv.index("--") + 1 :]
        if inner[:3] == ["python3", "-c", _HC_SCRIPT_BOOTSTRAP]:
            return subprocess.CompletedProcess(argv, 0, stdout="nt\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    ver_win_probe, _ = run_verification_command(
        "pytest -q",
        target_run={"worktree": "", "repo": "", "machine": "win-box"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=remote_probe_runner,
        timeout_sec=10.0,
    )
    assert ver_win_probe == {"cmd": "pytest -q", "exit_code": 0}
    assert len(probe_and_exec) == 2
    assert probe_and_exec[1][probe_and_exec[1].index("--") + 1 :] == [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "pytest -q",
    ]

    # 5. Remote POSIX path -> /bin/sh -c without extra probe
    posix_calls: list[list[str]] = []

    def remote_posix_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        posix_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    ver_rem_posix, _ = run_verification_command(
        "pytest -q",
        target_run={"worktree": "/srv/wt", "machine": "linux-box"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=remote_posix_runner,
        timeout_sec=10.0,
    )
    assert ver_rem_posix == {"cmd": "pytest -q", "exit_code": 0}
    assert len(posix_calls) == 1
    assert posix_calls[0][posix_calls[0].index("--") + 1 :] == ["/bin/sh", "-c", "pytest -q"]
