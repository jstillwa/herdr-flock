"""Regression tests for PR-W0-CLI-1 (INV-CLI-01 and INV-CLI-03)."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli, herdr
from herdr_team._dispatch_cmds import (
    SendResult,
    build_team_launch_cmd,
    build_temp_spawn_cmd,
    invoke_hc_sender_result,
)
from herdr_team._merge_queue_bounce import bounce_merge_queue_item
from herdr_team._runbook_ops import launch_runbook
from herdr_team._worktree_trust import SNIPPETS
from herdr_team.agents import AgentProfile
from herdr_team.chains import dispatch_target_with_bead
from herdr_team.ci_loop import extract_check_run_info, infer_bead_id_from_branch
from herdr_team.commands._move_preflight import PreparedMove, ResolvedTarget
from herdr_team.commands._move_session import build_move_recovery_error
from herdr_team.config import TeamConfig
from herdr_team.handoffs import run_verification_command
from herdr_team.hub.context import adapt_hc_runner
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.wave import build_wave_child_spawn_cmd, dispatch_wave_child
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.merge_queue import _run_integ_verification, process_merge_queue_item
from herdr_team.runbooks import load_runbook
from tests._asgi import SyncASGITransport


def test_dispatch_argv_builders_round_trip_through_cli_parser() -> None:
    parser = cli.build_parser()

    wave_argv = build_wave_child_spawn_cmd(
        "coder",
        "epic-1.1",
        prompt="- [ ] fix leading dash prompt",
        machine="dev-box",
        repo="/srv/repo",
        project="alpha",
        no_worktree=True,
        bypass_permissions=False,
    )
    parsed_wave = parser.parse_args(wave_argv)
    assert parsed_wave.command == "spawn"
    assert parsed_wave.agent == "coder"
    assert parsed_wave.bead_id == "epic-1.1"
    assert parsed_wave.task == "- [ ] fix leading dash prompt"
    assert parsed_wave.machine == "dev-box"
    assert parsed_wave.repo == "/srv/repo"
    assert parsed_wave.project == "alpha"
    assert parsed_wave.no_worktree is True
    assert parsed_wave.bypass_permissions is False
    assert parsed_wave.json is True

    temp_argv = build_temp_spawn_cmd(
        "reviewer",
        "--bypass-permissions",
        bead_id="herdr-42",
        no_worktree=False,
        bypass_permissions=False,
    )
    parsed_temp = parser.parse_args(temp_argv)
    assert parsed_temp.agent == "reviewer"
    assert parsed_temp.bead_id == "herdr-42"
    assert parsed_temp.task == "--bypass-permissions"
    assert parsed_temp.bypass_permissions is False
    assert parsed_temp.no_worktree is False

    team_argv = build_team_launch_cmd(
        "core",
        "-ship it",
        bead_id="bd-7",
        machine="local",
        repo="/srv/app",
        project="core",
        mode="lead",
        no_worktree=True,
        bypass_permissions=False,
    )
    parsed_team = parser.parse_args(team_argv)
    assert parsed_team.command == "teams"
    assert parsed_team.teams_command == "launch"
    assert parsed_team.slug == "core"
    assert parsed_team.bead_id == "bd-7"
    assert parsed_team.task == "-ship it"
    assert parsed_team.mode == "lead"
    assert parsed_team.no_worktree is True
    assert parsed_team.bypass_permissions is False


@pytest.mark.parametrize(
    "bad_bead",
    [
        "--bypass-permissions",
        "--profile-markdown=/tmp/evil.md",
        "-x",
        "bad..id",
        "has space",
        "bad\nid",
    ],
)
def test_bead_id_option_injection_fails_closed_everywhere(bad_bead: str) -> None:
    with pytest.raises(ValueError, match="invalid bead_id"):
        build_temp_spawn_cmd("coder", "ok", bead_id=bad_bead)
    with pytest.raises(ValueError, match="invalid bead_id"):
        build_team_launch_cmd("core", "ok", bead_id=bad_bead)
    with pytest.raises(ValueError, match="invalid bead_id"):
        build_wave_child_spawn_cmd("coder", bad_bead)

    calls: list[list[str]] = []
    for target_mode in ("temp", "team"):
        with pytest.raises(ValueError, match="invalid bead_id"):
            dispatch_target_with_bead(
                object(),
                {
                    "target_mode": target_mode,
                    "agent": "coder",
                    "team_slug": "core",
                    "bead_id": bad_bead,
                    "prompt": "check",
                },
                hc_runner=lambda _a: {"terminals": []},
                hc_sender=lambda _t, _b: (True, {}),
                team_cli_runner=lambda args: calls.append(args) or {},
            )
    assert calls == []

    if bad_bead.startswith("-"):
        assert infer_bead_id_from_branch(f"bead/{bad_bead}--abcdef") == ""
        info = extract_check_run_info(
            {
                "bead_id": bad_bead,
                "branch": f"bead/{bad_bead}--abcdef",
                "conclusion": "failure",
            }
        )
        assert info["bead_id"] == ""


def test_spawn_cli_rejects_leading_dash_bead_id_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(
        ["spawn", "--json", "--", "coder", "--bypass-permissions"],
        cfg=TeamConfig(),
        hub_client=object(),  # type: ignore[arg-type]
        bd_client=object(),  # type: ignore[arg-type]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "invalid_bead_id"


def test_wave_no_worktree_preserved_from_runbook_through_dispatch(tmp_path: Path) -> None:
    class _Bd:
        def __init__(self) -> None:
            self._n = 0
            self.issues: dict[str, dict[str, Any]] = {}

        def create_issue(self, *, title: str, issue_type: str = "task", **kw: Any) -> dict[str, Any]:
            self._n += 1
            bid = f"nw-{self._n}"
            rec = {"id": bid, "title": title, "issue_type": issue_type, "status": "open", **kw}
            self.issues[bid] = rec
            return rec

        def add_dependency(self, _a: str, _b: str, dep_type: str = "blocks") -> None:
            del dep_type

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token="tok-nw",
        bd_client=_Bd(),
        hc_runner=lambda _a: {"terminals": []},
        hub_machine="local",
        start_scheduler=False,
    )
    with TestClient(app) as tc:
        client = HubClient("http://testserver", "tok-nw", transport=SyncASGITransport(tc.app))
        try:
            rb = load_runbook("audit-wave")
            res = launch_runbook(
                rb,
                cfg=TeamConfig(),
                bd_client=_Bd(),
                hub_client=client,
                title="No WT Audit",
                project="core",
                repo=str(tmp_path),
                merge_into="main",
                no_worktree=True,
            )
            auto = res["automation"]
            assert auto["no_worktree"] is True

            listed = client.list_automations()
            assert listed[0]["no_worktree"] is True

            captured: list[list[str]] = []
            dispatch_wave_child(
                auto,
                agent="coder",
                bead_id="nw-2",
                team_cli_runner=lambda args: captured.append(list(args)) or {"run_id": "r1", "terminal": "t1"},
            )
            parsed = cli.build_parser().parse_args(captured[0])
            assert parsed.no_worktree is True
            assert parsed.bead_id == "nw-2"

            updated = app.state.store.update_automation(auto["id"], {"no_worktree": False})
            assert updated is not None and updated["no_worktree"] is False
        finally:
            client.close()


def test_move_recovery_command_shell_quotes_spaces_and_task() -> None:
    profile = AgentProfile(slug="coder", name="Coder", harness="claude", model="sonnet", role="Temp", body="")
    for dest_repo, expect_win in (("/tmp/my repo dir", False), (r"C:\Program Files\my repo", True)):
        target = ResolvedTarget(
            canon_terminal="local/t1",
            route_terminal="t1",
            bare_id="t1",
            src_machine="local",
            src_hc_on=None,
            detail={},
            run=None,
            labels={},
            src_harness="claude",
            source_cwd="/src/repo",
            cwds=["/src/repo"],
            fg_argv=[],
            pid=1,
            fg_pid=1,
            is_lead=False,
            is_persistent=False,
            bead_id="bd-9",
            project="proj",
            lead_addr="",
            title="",
            agent_slug="coder",
        )
        prep = PreparedMove(
            target=target,
            dest_machine="local",
            dest_hc_on=None,
            dest_machine_display="local",
            dest_repo=dest_repo,
            repo_exists=True,
            profile=profile,
            target_harness="claude",
            target_model="sonnet",
            target_thinking="",
            bypass_permissions=False,
            title=None,
            lead_addr_for_spawn="",
            parent_addr_for_spawn="",
            is_lead=False,
            is_persistent=False,
            bead_id="bd-9",
            project="proj",
            pi_provider=None,
            policy={"restricted": False, "edit": True},
            enforce_groups=False,
        )
        ctx_path = f"{dest_repo}\\ctx file.md" if expect_win else f"{dest_repo}/ctx file.md"
        err = build_move_recovery_error(
            RuntimeError("boom"),
            prep,
            {"mode": "context", "context_path": ctx_path},
            old_run_id="run-1",
        )
        cmd = err.payload["recovery_command"]
        if expect_win:
            assert f"'{dest_repo}'" in cmd
            assert f"'Continue from migrated session context file: {ctx_path}'" in cmd
        else:
            tokens = shlex.split(cmd)
            assert tokens[tokens.index("--repo") + 1] == dest_repo
            assert tokens[tokens.index("--task") + 1] == f"Continue from migrated session context file: {ctx_path}"


def test_adapt_hc_runner_routes_hc_exec_off_json_default(monkeypatch: pytest.MonkeyPatch) -> None:
    import herdr_team.hub.context as context_mod

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_raw(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), dict(kwargs)))
        return subprocess.CompletedProcess(argv, 1, stdout="abc123\n", stderr="not ancestor")

    monkeypatch.setattr(herdr, "default_hc_runner", fake_raw)
    monkeypatch.setattr(context_mod, "default_hc_runner", fake_raw)
    adapted = herdr.adapt_hc_runner_for_raw_exec(herdr.default_json_hc_runner)
    proc = adapted(
        ["hc", "exec", "--on", "rem", "--cwd", "/srv/repo", "--", "git", "merge-base", "--is-ancestor", "a", "b"],
        timeout=77.0,
    )
    assert proc.returncode == 1
    assert proc.stdout == "abc123\n"
    assert calls[0][1]["timeout"] == 77.0

    ctx_adapted = adapt_hc_runner(herdr.default_json_hc_runner)
    proc2 = ctx_adapted(["hc", "exec", "--on", "rem", "--", "git", "rev-parse", "HEAD"], timeout=12.0)
    assert proc2.returncode == 1
    assert proc2.stdout == "abc123\n"


def test_merge_queue_remote_json_runner_and_catch_all_bounce(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = HubStore(tmp_path / "mq.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo="/srv/remote-repo",
            branch="bead/mq-1--abc",
            base_branch="main",
            machine="remote-box",
            bead_id="mq-1",
            allow_unverified=True,
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = str(claimed.pop("_claim_token"))

        def fake_raw_git(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            del kwargs
            raise RuntimeError("boom in git runner")

        monkeypatch.setattr(herdr, "default_hc_runner", fake_raw_git)
        out = process_merge_queue_item(
            store,
            claimed,
            claim_token=token,
            hc_runner=herdr.default_json_hc_runner,
            hub_machine="local",
        )
        assert out["status"] == "bounced"
        assert out["error_code"] == "internal_error"
        assert "RuntimeError: boom in git runner" in out["error"]

        persisted = store.get_merge_queue_item(item["id"])
        assert persisted is not None and persisted["status"] == "bounced"
    finally:
        store.close()


def test_merge_queue_threads_cmd_runner_through_routes_and_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import herdr_team.hub.routes.merge_queue as mq_routes
    import herdr_team.hub.runtime as runtime_mod

    seen: list[Any] = []
    sentinel_cmd = object()

    def fake_process(*_args: Any, **kwargs: Any) -> tuple[str, None]:
        seen.append(kwargs.get("cmd_runner"))
        return "empty", None

    monkeypatch.setattr(mq_routes, "process_next_merge_queue_item", fake_process)
    monkeypatch.setattr(runtime_mod, "process_next_merge_queue_item", fake_process)

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token="tok-mq",
        cmd_runner=sentinel_cmd,
        hub_machine="local",
        start_scheduler=False,
    )
    with TestClient(app) as tc:
        resp = tc.post("/merge-queue/process", json={}, headers={"Authorization": "Bearer tok-mq"})
        assert resp.status_code == 200
        assert seen == [sentinel_cmd]

    app2 = create_app(
        db_path=tmp_path / "hub2.db",
        hub_token="tok-mq",
        cmd_runner=sentinel_cmd,
        hub_machine="local",
        start_scheduler=False,
    )

    async def _run_worker() -> None:
        sup = runtime_mod.HubSupervisor(app2.state.ctx)
        sup._scheduler_active = True
        task = sup.spawn_merge_queue("repo-k")
        assert task is not None
        await task

    try:
        asyncio.run(_run_worker())
    finally:
        app2.state.ctx.close()
        app2.state.store.close()
    assert seen == [sentinel_cmd, sentinel_cmd]


def test_remote_verification_forwards_timeout_sec() -> None:
    timeouts_handoff: list[float | None] = []

    def handoff_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        timeouts_handoff.append(timeout)
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    ver, err = run_verification_command(
        "pytest -q",
        target_run={"worktree": "/srv/wt", "machine": "linux-box"},
        id_ctx=None,
        hc_runner=None,
        cmd_runner=handoff_runner,
        timeout_sec=120.0,
    )
    assert ver == {"cmd": "pytest -q", "exit_code": 0}
    assert err == ""
    assert timeouts_handoff == [120.0]

    timeouts_mq: list[float | None] = []

    def mq_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        timeouts_mq.append(timeout)
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    rc, _excerpt = _run_integ_verification(
        "pytest -q",
        integ_dir="/srv/mq",
        machine="linux-box",
        runner=mq_runner,
        timeout_sec=120.0,
    )
    assert rc == 0
    assert timeouts_mq == [120.0]


def test_send_result_bool_and_failed_bounce_remains_queued(tmp_path: Path) -> None:
    fail_res = invoke_hc_sender_result(lambda _t, _b: (False, {"kind": "busy", "message": "not idle"}), "t1", "hi")
    assert isinstance(fail_res, SendResult)
    assert isinstance(fail_res, tuple)
    assert fail_res == (False, "not idle", "busy")
    assert bool(fail_res) is False
    ok, msg, kind = fail_res
    assert (ok, msg, kind) == (False, "not idle", "busy")

    ok_res = invoke_hc_sender_result(lambda _t, _b: (True, {"ok": True}), "t1", "hi")
    assert bool(ok_res) is True

    store = HubStore(tmp_path / "bounce.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo="/srv/repo",
            branch="bead/b-1--aa",
            base_branch="main",
            terminal="local/t1",
            bead_id="b-1",
            allow_unverified=True,
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = str(claimed.pop("_claim_token"))

        bounced = bounce_merge_queue_item(
            store,
            claimed,
            claim_token=token,
            phase="rebasing",
            error_code="rebase_conflict",
            error="conflict",
            hc_runner=lambda _a: {"terminals": [{"address": "t1", "state": "live", "status": "idle"}]},
            hc_sender=lambda _t, _b: (False, {"kind": "busy", "message": "not idle"}),
            hub_machine="local",
        )
        msg_rec = store.get_message(bounced["bounced_msg_id"])
        assert msg_rec is not None
        assert msg_rec["status"] == "queued"
    finally:
        store.close()


def test_worktree_trust_snippets_work_without_fchmod_or_fcntl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock_events: list[tuple[int, int]] = []
    fake_msvcrt = types.SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        locking=lambda _fd, mode, size: lock_events.append((mode, size)),
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delattr(os, "fchmod", raising=False)
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(sys, "argv", ["snippet.py", json.dumps([str(tmp_path / "ws")])])

    for name, snippet in SNIPPETS.items():
        lock_events.clear()
        ns: dict[str, Any] = {"__name__": "__main__"}
        try:
            exec(compile(snippet, f"<trust:{name}>", "exec"), ns)  # noqa: S102
        except SystemExit as exc:
            assert exc.code in (0, None), f"{name} exited {exc.code}"
        assert lock_events, f"{name} did not invoke msvcrt.locking fallback"
        assert lock_events[0] == (1, 1)
        assert lock_events[-1] == (2, 1)

    assert (tmp_path / ".claude.json").is_file()
    assert (tmp_path / ".codex" / "config.toml").is_file()
    assert (tmp_path / ".gemini" / "antigravity-cli" / "settings.json").is_file()
    assert (tmp_path / ".gemini" / "trustedFolders.json").is_file()
    assert (tmp_path / ".pi" / "agent" / "trust.json").is_file()
