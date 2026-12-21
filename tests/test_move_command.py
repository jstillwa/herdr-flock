"""End-to-end and unit tests for `team move` CLI command (single-agent & --team)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands import move as move_cmd
from herdr_team.commands.move import MoveRequest, ResumeRequest, SwapRequest, move_agent, resume_agent, swap_agent
from herdr_team.config import TeamConfig
from herdr_team.herdr import _HC_SCRIPT_MARKER
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir
from herdr_team.session_readers import extract_session_payload
from herdr_team.session_writers import materialize_session_payload
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import AGENTS_DIR, HUB_TOKEN, FakeBeadsClient


def _write_claude_verified_session(
    home: Path,
    *,
    fg_pid: int,
    session_id: str,
    cwd: str,
    turns: list[tuple[str, str]],
) -> Path:
    sess_dir = home / ".claude" / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (sess_dir / f"{fg_pid}.json").write_text(
        json.dumps({"pid": fg_pid, "sessionId": session_id, "cwd": cwd}),
        encoding="utf-8",
    )
    proj_dir = home / ".claude" / "projects" / encode_claude_project_dir(cwd)
    proj_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = proj_dir / f"{session_id}.jsonl"

    records: list[dict[str, Any]] = []
    parent_uuid: str | None = None
    for idx, (role, text) in enumerate(turns):
        uid = f"u-{idx}"
        msg: dict[str, Any] = {"role": role, "content": [{"type": "text", "text": text}]}
        if role == "assistant":
            msg["id"] = f"msg-{idx}"
            msg["stop_reason"] = "end_turn"
        records.append(
            {
                "type": role,
                "uuid": uid,
                "parentUuid": parent_uuid,
                "sessionId": session_id,
                "cwd": cwd,
                "message": msg,
            }
        )
        parent_uuid = uid
    jsonl_path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return jsonl_path


@pytest.fixture
def move_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    local_home = tmp_path / "local_home"
    remote_home = tmp_path / "remote_home"
    local_home.mkdir()
    remote_home.mkdir()
    monkeypatch.setenv("HOME", str(local_home))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    local_repo = tmp_path / "local_repo"
    copy_git_template(local_repo)
    remote_repo = "/home/dev/remote_repo"

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "worktrees"),
        default_repo=str(local_repo),
        repos={"dev-box": remote_repo, "local": str(local_repo)},
        agents_dir=str(AGENTS_DIR),
        max_concurrent_runs=8,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient(
        {
            "bd-1": {"title": "Migrate worker task", "description": "Details for bd-1"},
            "bd-2": {"title": "Second worker task", "description": "Details for bd-2"},
            "bd-3": {"title": "Third worker task", "description": "Details for bd-3"},
        }
    )

    hc = RealisticHcRunner(
        machines=[{"id": "remote-core-1", "name": "dev-box", "state": "connected"}],
        core_id="local-core-1",
        core_name="local",
    )
    hc.existing_remote_dirs = {remote_repo}
    hc.remote_home = "/home/dev"
    hc.remote_cwd = remote_repo

    remote_script_calls: list[dict[str, Any]] = []

    def _exec_handler(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        if "--" not in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        inner = argv[argv.index("--") + 1 :]
        on_mach = ""
        if "--on" in argv:
            on_mach = argv[argv.index("--on") + 1]
        target_home = remote_home if on_mach == "dev-box" else local_home

        if input_text and _HC_SCRIPT_MARKER in input_text:
            script_part, _, payload_part = input_text.partition(_HC_SCRIPT_MARKER)
            payload = json.loads(payload_part or "{}")
            if isinstance(payload, dict):
                payload["home"] = str(target_home)
            if "materialize_session_payload(json.loads" in script_part:
                remote_script_calls.append({"kind": "write", "on": on_mach, "payload": payload})
                if "context_dir" not in payload:
                    payload["context_dir"] = str(target_home / "tmp-contexts")
                res = materialize_session_payload(payload)
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(res), stderr="")
            if "extract_session_payload(json.loads" in script_part:
                remote_script_calls.append({"kind": "read", "on": on_mach, "payload": payload})
                prev_home = os.environ.get("HOME")
                os.environ["HOME"] = str(target_home)
                try:
                    res = extract_session_payload(payload)
                finally:
                    if prev_home is not None:
                        os.environ["HOME"] = prev_home
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(res), stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        if inner == ["uname", "-s"]:
            return subprocess.CompletedProcess(argv, 0, stdout="Linux\n", stderr="")
        if len(inner) >= 3 and inner[0] == "test" and inner[1] == "-d":
            ok = hc.existing_remote_dirs is None or inner[2] in hc.existing_remote_dirs
            return subprocess.CompletedProcess(argv, 0 if ok else 1, stdout="", stderr="")
        if len(inner) >= 3 and inner[0] == "mkdir" and inner[1] == "-p":
            if hc.existing_remote_dirs is not None:
                hc.existing_remote_dirs.add(inner[2])
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if len(inner) >= 2 and inner[0] == "python3":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hc.exec_handler = _exec_handler

    try:
        yield {
            "tmp_path": tmp_path,
            "local_home": local_home,
            "remote_home": remote_home,
            "local_repo": local_repo,
            "remote_repo": remote_repo,
            "cfg": cfg,
            "hub": hub,
            "bd": bd,
            "hc": hc,
            "app": app,
            "remote_script_calls": remote_script_calls,
        }
    finally:
        hub.close()
        app.state.store.close()


def _seed_running_worker(
    env: dict[str, Any],
    *,
    bare_id: str = "t1",
    agent: str = "coder",
    bead_id: str = "bd-1",
    project: str = "proj-alpha",
    lead_addr: str = "",
    is_lead: bool = False,
    is_persistent: bool = False,
    harness: str = "claude",
    model: str = "sonnet",
    thinking: str = "medium",
    bypass_permissions: bool = True,
    groups: list[Any] | None = None,
    enforce_groups: bool = False,
    title: str = "",
    status: str = "idle",
    fg_pid: int = 41001,
    session_id: str = "11111111-1111-4111-8111-111111111111",
    turns: list[tuple[str, str]] | None = None,
    machine: str = "core:local-core-1",
    home_dir: Path | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    hub: HubClient = env["hub"]
    hc: RealisticHcRunner = env["hc"]
    eff_home = home_dir or env["local_home"]
    eff_cwd = cwd or str(env["local_repo"])
    is_local = machine == "core:local-core-1"
    term_canon = f"{machine}/{bare_id}"
    term_ls_addr = bare_id if is_local else f"dev-box/{bare_id}"

    _, run = env["app"].state.store.create_run_intent(
        bead_id=bead_id,
        agent=agent,
        machine=machine,
        project=project,
        repo=eff_cwd,
        worktree=eff_cwd if bead_id else "",
        lead_addr=lead_addr,
        is_temp=not (is_lead or is_persistent),
        harness=harness,
        model=model,
        thinking=thinking,
        bypass_permissions=bypass_permissions,
        groups=groups,
        enforce_groups=enforce_groups,
    )
    run = hub.update_run(run["id"], terminal=term_canon, status="running")

    labels: dict[str, str] = {
        "team.run": run["id"],
        "team.agent": agent,
        "team.harness": harness,
        "team.model": model,
        "team.bypass": "1" if bypass_permissions else "0",
    }
    if thinking:
        labels["team.thinking"] = thinking
    if bead_id:
        labels["team.bead"] = bead_id
    if project:
        labels["team.project"] = project
    if is_lead:
        labels["team.lead"] = "1"
        labels["team.persistent"] = "1"
    elif is_persistent:
        labels["team.persistent"] = "1"
    else:
        labels["team.temp"] = "1"
    if lead_addr and not is_lead:
        labels["team.parent"] = lead_addr
    if title:
        labels["team.title"] = title
    if groups is not None:
        labels["team.groups"] = ",".join(str(g) for g in groups) or "none"
        labels["team.enforce_groups"] = "1" if enforce_groups else "0"

    hc.terminals.append(
        {
            "address": term_ls_addr,
            "name": f"{agent}-{bead_id}" if bead_id else f"{agent}-{run['id'][:6]}",
            "state": "live",
            "status": status,
            "cwd": eff_cwd,
            "pid": fg_pid - 1,
            "foreground": {"pid": fg_pid, "name": harness, "cwd": eff_cwd, "argv": [harness, "--model", model]},
            "labels": labels,
        }
    )

    if harness == "claude":
        _write_claude_verified_session(
            eff_home,
            fg_pid=fg_pid,
            session_id=session_id,
            cwd=eff_cwd,
            turns=turns or [("user", "Start task"), ("assistant", "Working on it.")],
        )
    return run


def test_move_single_worker_cross_host_and_retargets_messages_questions(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    old_run = _seed_running_worker(
        move_env,
        bare_id="t1",
        agent="coder",
        bead_id="bd-1",
        project="proj-alpha",
        lead_addr="core:local-core-1/t99",
        harness="claude",
        model="sonnet",
        thinking="high",
        title="Feature Coder",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        turns=[("user", "Implement feature X"), ("assistant", "Halfway done with feature X.")],
    )

    q_msg = hub.post_message(
        "core:local-core-1/t99",
        "core:local-core-1/t1",
        "Check edge case Y",
        bead_id="bd-1",
        run_id=old_run["id"],
        status="queued",
        project="proj-alpha",
    )
    pending_q = hub.create_question(
        "bd-1",
        "Which schema?",
        run_id=old_run["id"],
        agent="coder",
        terminal="core:local-core-1/t1",
        lead_addr="core:local-core-1/t99",
    )

    res = move_agent(
        MoveRequest(
            target="t1",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )

    assert res["ok"] is True
    assert res["fast_path"] is False
    assert res["source"]["terminal"] == "core:local-core-1/t1"
    assert res["destination"]["machine"] == "core:remote-core-1"
    assert res["destination"]["repo"] == move_env["remote_repo"]
    assert res["destination"]["mode"] == "native"
    new_term = res["terminal"]
    assert new_term.startswith("core:remote-core-1/")

    # Old run stopped with reason & old terminal killed
    stopped_old = hub.get_run(old_run["id"])
    assert stopped_old["status"] == "stopped_by_lead"
    assert stopped_old["stop_reason"] == "moved to dev-box"
    assert "t1" in hc.kill_calls

    # New run preserves bead, project, lead_addr, groups, no_worktree
    new_run = res["run"]
    assert new_run["bead_id"] == "bd-1"
    assert new_run["project"] == "proj-alpha"
    assert new_run["lead_addr"] == "core:local-core-1/t99"
    assert new_run["worktree"] == ""
    assert new_run["status"] == "running"
    assert new_run["groups"] == ["read", "edit", "command"]
    assert new_run["enforce_groups"] is True

    # Remote writer executed via hc_exec_python_script and created native claude session under remote_home
    assert any(c["kind"] == "write" and c["on"] == "dev-box" for c in move_env["remote_script_calls"])
    new_session_id = res["destination"]["session"]
    remote_jsonl = (
        move_env["remote_home"]
        / ".claude"
        / "projects"
        / encode_claude_project_dir(move_env["remote_repo"])
        / f"{new_session_id}.jsonl"
    )
    assert remote_jsonl.is_file()

    # hc run received --resume <new_session_id> and preserved title label
    run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(run_calls) == 1
    run_cmd = run_calls[0]
    assert "--on" in run_cmd and run_cmd[run_cmd.index("--on") + 1] == "dev-box"
    assert "team.title=Feature Coder" in run_cmd
    argv = run_cmd[run_cmd.index("--") + 1 :]
    assert argv[argv.index("--resume") + 1] == new_session_id

    # Queued message and pending question retargeted to new terminal
    assert res["retargeted"]["messages"] == 1
    assert res["retargeted"]["questions"] == 1
    msgs = hub.list_messages(bead_id="bd-1")
    retargeted_msg = next(m for m in msgs if m["id"] == q_msg["id"])
    assert retargeted_msg["to_addr"] == new_term
    got_q = hub.get_question(pending_q["id"])
    assert got_q["terminal"] == new_term


def test_move_lead_only_reparents_live_children(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    lead_run = _seed_running_worker(
        move_env,
        bare_id="t10",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        harness="claude",
        model="opus",
        fg_pid=42000,
        session_id="22222222-2222-4222-8222-222222222222",
    )
    child_run = _seed_running_worker(
        move_env,
        bare_id="t11",
        agent="coder",
        bead_id="bd-1",
        lead_addr="core:local-core-1/t10",
        fg_pid=42001,
        session_id="22222222-2222-4222-8222-222222222223",
    )
    child_q = hub.create_question(
        "bd-1",
        "Lead approval?",
        run_id=child_run["id"],
        agent="coder",
        terminal="core:local-core-1/t11",
        lead_addr="core:local-core-1/t10",
    )

    res = move_agent(
        MoveRequest(
            target="t10",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )

    new_lead = res["terminal"]
    assert new_lead.startswith("core:remote-core-1/")
    assert hub.get_run(lead_run["id"])["status"] == "stopped_by_lead"
    # Child was NOT killed, but was reparented in both hub run and hc label
    assert "t11" not in hc.kill_calls
    assert hub.get_run(child_run["id"])["lead_addr"] == new_lead
    child_term = next(t for t in hc.terminals if t["address"] == "t11")
    assert child_term["labels"]["team.parent"] == new_lead
    assert "core:local-core-1/t11" in res["reparented"]["reparented_terminals"]
    assert child_run["id"] in res["reparented"]["reparented_runs"]
    assert hub.get_question(child_q["id"])["lead_addr"] == new_lead


def test_move_team_extracts_all_first_moves_lead_then_children(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    lead_run = _seed_running_worker(
        move_env,
        bare_id="t20",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        harness="claude",
        model="opus",
        title="Original Lead",
        fg_pid=43000,
        session_id="33333333-3333-4333-8333-333333333330",
        turns=[("user", "Coordinate squad"), ("assistant", "Coordinating.")],
    )
    c1_run = _seed_running_worker(
        move_env,
        bare_id="t21",
        agent="coder",
        bead_id="bd-1",
        lead_addr="core:local-core-1/t20",
        harness="claude",
        model="sonnet",
        title="Coder One",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        fg_pid=43001,
        session_id="33333333-3333-4333-8333-333333333331",
        turns=[("user", "Work on bd-1"), ("assistant", "Coding bd-1.")],
    )
    c2_run = _seed_running_worker(
        move_env,
        bare_id="t22",
        agent="reviewer",
        bead_id="bd-2",
        lead_addr="core:local-core-1/t20",
        harness="claude",
        model="haiku",
        title="Reviewer Two",
        groups=["read"],
        enforce_groups=True,
        fg_pid=43002,
        session_id="33333333-3333-4333-8333-333333333332",
        turns=[("user", "Review bd-2"), ("assistant", "Reviewing bd-2.")],
    )

    msg_c1 = hub.post_message(
        "core:local-core-1/t20",
        "core:local-core-1/t21",
        "Queued for child 1",
        bead_id="bd-1",
        status="queued",
        project="proj-alpha",
    )

    res = move_agent(
        MoveRequest(
            target="t20",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            override_harness="codex",
            override_model="gpt-5.3-codex",
            title="New Lead Title",
            team=True,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )

    assert res["ok"] is True
    assert res["team"] is True
    assert res["moved_count"] == 3

    # Verify Lead got overrides & new title; children kept their own harness/model/bead/title/groups
    new_lead_term = res["lead"]["terminal"]
    assert res["lead"]["destination"]["harness"] == "codex"
    assert res["lead"]["destination"]["model"] == "gpt-5.3-codex"
    assert len(res["children"]) == 2
    by_bead = {c["bead_id"]: c for c in res["children"]}
    assert by_bead["bd-1"]["destination"]["harness"] == "claude"
    assert by_bead["bd-1"]["destination"]["model"] == "sonnet"
    assert by_bead["bd-1"]["run"]["lead_addr"] == new_lead_term
    assert by_bead["bd-1"]["run"]["groups"] == ["read", "edit", "command"]
    assert by_bead["bd-2"]["destination"]["harness"] == "claude"
    assert by_bead["bd-2"]["destination"]["model"] == "haiku"
    assert by_bead["bd-2"]["run"]["lead_addr"] == new_lead_term
    assert by_bead["bd-2"]["run"]["groups"] == ["read"]

    # Check child titles preserved on hc run
    run_cmds = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(run_cmds) == 3
    assert "team.title=New Lead Title" in run_cmds[0]
    assert any("team.title=Coder One" in cmd for cmd in run_cmds[1:])
    assert any("team.title=Reviewer Two" in cmd for cmd in run_cmds[1:])

    # Verify all 3 extractions/writes happened BEFORE any hc kill (Lead stopped first, then children)
    write_indices = [
        i
        for i, c in enumerate(hc.calls)
        if len(c) > 1
        and c[1] == "exec"
        and "-i" in c
        and "--on" in c
        and c[c.index("--on") + 1] == "dev-box"
        and hc.call_inputs[i] is not None
        and "materialize_session_payload(json.loads" in (hc.call_inputs[i] or "")
    ]
    kill_indices = [i for i, c in enumerate(hc.calls) if len(c) > 1 and c[1] == "kill"]
    assert len(write_indices) == 3
    assert len(kill_indices) == 3
    assert max(write_indices) < min(kill_indices)
    assert hc.kill_calls[0] == "t20"

    # Old runs stopped and queued message retargeted to new child 1 terminal
    for rid in (lead_run["id"], c1_run["id"], c2_run["id"]):
        assert hub.get_run(rid)["status"] == "stopped_by_lead"
    got_msg = next(m for m in hub.list_messages(bead_id="bd-1") if m["id"] == msg_c1["id"])
    assert got_msg["to_addr"] == by_bead["bd-1"]["terminal"]


def test_wait_for_idle_timeout_aborts_without_mutations_and_force_interrupts(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    run = _seed_running_worker(
        move_env,
        bare_id="t30",
        agent="coder",
        bead_id="bd-1",
        status="working",
        fg_pid=44001,
        session_id="44444444-4444-4444-8444-444444444441",
    )

    # 1. Timeout expires -> busy_timeout, zero mutations
    with pytest.raises(cli.CliError) as exc_info:
        move_agent(
            MoveRequest(
                target="t30",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                wait_timeout_sec=0.03,
                poll_interval_sec=0.01,
                hc_runner=hc,
                agent_dirs=[AGENTS_DIR],
            )
        )
    assert exc_info.value.payload["error"] == "busy_timeout"
    assert hub.get_run(run["id"])["status"] == "running"
    assert hc.kill_calls == []
    assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)
    assert move_env["remote_script_calls"] == []

    # 2. Transitions from working -> idle on 3rd hc get poll -> succeeds cleanly
    polls = 0
    orig_call = hc.__call__

    def _transition_runner(argv: list[str], *, input_text: str | None = None, cwd: str | None = None):
        nonlocal polls
        if len(argv) >= 3 and argv[1] == "get" and argv[2] == "t30":
            polls += 1
            if polls >= 3:
                hc.terminals[0]["status"] = "idle"
        return orig_call(argv, input_text=input_text, cwd=cwd)

    res = move_agent(
        MoveRequest(
            target="t30",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            wait_timeout_sec=1.0,
            poll_interval_sec=0.01,
            hc_runner=_transition_runner,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res["ok"] is True
    assert polls >= 3

    # 3. Working terminal with --force succeeds immediately without waiting
    run2 = _seed_running_worker(
        move_env,
        bare_id="t31",
        agent="coder",
        bead_id="bd-2",
        status="working",
        fg_pid=44002,
        session_id="44444444-4444-4444-8444-444444444442",
    )
    res_force = move_agent(
        MoveRequest(
            target="t31",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            force=True,
            wait_timeout_sec=0.0,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_force["ok"] is True
    assert hub.get_run(run2["id"])["status"] == "stopped_by_lead"


def test_same_host_fast_path_and_harness_swap_non_fast_path(
    move_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    sid = "55555555-5555-4555-8555-555555555551"
    _seed_running_worker(
        move_env,
        bare_id="t40",
        agent="coder",
        bead_id="bd-1",
        harness="claude",
        model="sonnet",
        fg_pid=45001,
        session_id=sid,
    )

    write_calls: list[dict[str, Any]] = []
    orig_write = move_cmd.run_session_write if hasattr(move_cmd, "run_session_write") else None
    del orig_write

    import herdr_team.commands._move_session as move_session_mod

    real_write = move_session_mod.run_session_write

    def _spy_write(payload: dict[str, Any], **kw: Any) -> dict[str, Any]:
        write_calls.append(payload)
        return real_write(payload, **kw)

    monkeypatch.setattr(move_session_mod, "run_session_write", _spy_write)

    # 1. Same host, same harness, same cwd, verified native session -> fast_path!
    res_fast = move_agent(
        MoveRequest(
            target="t40",
            on="local",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_fast["fast_path"] is True
    assert res_fast["destination"]["mode"] == "fast_path"
    assert res_fast["destination"]["session"] == sid
    assert write_calls == []
    run_cmd_fast = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    argv_fast = run_cmd_fast[run_cmd_fast.index("--") + 1 :]
    assert argv_fast[argv_fast.index("--resume") + 1] == sid

    # 2. Same host, harness swapped claude -> codex -> NOT fast_path, materializes codex rollout
    new_bare = res_fast["terminal"].split("/", 1)[1]
    new_term = next(t for t in hc.terminals if t["address"] == new_bare)
    new_term["pid"] = 45001
    new_term["foreground"] = {
        "pid": 45001,
        "name": "claude",
        "cwd": str(move_env["local_repo"]),
        "argv": ["claude", "--model", "sonnet"],
    }
    res_swap = move_agent(
        MoveRequest(
            target=new_bare,
            on="local",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            override_harness="codex",
            override_model="gpt-5.3-codex",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_swap["fast_path"] is False
    assert res_swap["destination"]["mode"] == "native"
    assert res_swap["destination"]["harness"] == "codex"
    assert len(write_calls) == 1
    assert write_calls[0]["harness"] == "codex"


def test_shepherd_exclusion_dry_run_and_unmanaged_opencode_rules(
    move_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    # 1. Shepherd terminal is excluded
    hc.terminals.append(
        {
            "address": "t_shep",
            "name": "shepherd",
            "state": "live",
            "status": "idle",
            "cwd": str(move_env["local_repo"]),
            "labels": {"team.shepherd": "1", "team.agent": "shepherd", "team.harness": "pi", "team.model": "sonnet"},
        }
    )
    with pytest.raises(cli.CliError) as shep_exc:
        move_agent(
            MoveRequest(
                target="t_shep",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
        )
    assert shep_exc.value.exit_code == 2
    assert shep_exc.value.payload["error"] == "shepherd_excluded"

    # 2. --dry-run makes zero mutations
    run = _seed_running_worker(
        move_env,
        bare_id="t50",
        agent="coder",
        bead_id="bd-1",
        fg_pid=46001,
        session_id="66666666-6666-4666-8666-666666666661",
    )
    hc.calls.clear()
    move_env["remote_script_calls"].clear()
    dry = move_agent(
        MoveRequest(
            target="t50",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            dry_run=True,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    )
    assert dry["dry_run"] is True
    assert dry["turns_extracted"] == 2
    assert dry["destination"]["planned_mode"] == "native"
    assert hub.get_run(run["id"])["status"] == "running"
    assert hc.kill_calls == []
    assert not any(c["kind"] == "write" for c in move_env["remote_script_calls"])
    assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)

    # 3. Unmanaged opencode terminal rejected without --override-harness, allowed with --override-harness agy
    hc.terminals.append(
        {
            "address": "t_oc",
            "name": "oc-pane",
            "state": "live",
            "status": "idle",
            "cwd": str(move_env["local_repo"]),
            "foreground": {"pid": 46999, "name": "opencode", "cwd": str(move_env["local_repo"]), "argv": ["opencode"]},
            "labels": {},
        }
    )
    with pytest.raises(cli.CliError) as oc_exc:
        move_agent(
            MoveRequest(
                target="t_oc",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                hc_runner=hc,
            )
        )
    assert oc_exc.value.payload["error"] == "unsupported_target_harness"

    import herdr_team.commands._move_session as move_session_mod

    monkeypatch.setattr(
        move_session_mod,
        "run_session_read",
        lambda *_a, **_kw: {
            "ok": True,
            "harness": "opencode",
            "session_id": "ses_oc1",
            "session_path": "",
            "session_verified": True,
            "session_cwd": str(move_env["local_repo"]),
            "turns": [{"origin": "opencode", "role": "user", "text": "Hello from opencode"}],
        },
    )
    res_oc = move_agent(
        MoveRequest(
            target="t_oc",
            on="dev-box",
            cfg=move_env["cfg"],
            hub_client=hub,
            override_harness="agy",
            override_model="gemini-2.5-pro",
            hc_runner=hc,
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_oc["ok"] is True
    assert res_oc["destination"]["mode"] == "context_file"
    ctx_path = res_oc["destination"]["context_path"]
    assert ctx_path.endswith(".md")
    assert Path(ctx_path).is_file()
    oc_run_cmd = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    oc_argv = oc_run_cmd[oc_run_cmd.index("--") + 1 :]
    assert ctx_path in oc_argv[oc_argv.index("--prompt-interactive") + 1]


def test_recovery_error_includes_materialized_session_when_spawn_fails_after_stop(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    old_run = _seed_running_worker(
        move_env,
        bare_id="t60",
        agent="coder",
        bead_id="bd-1",
        fg_pid=47001,
        session_id="77777777-7777-4777-8777-777777777771",
    )
    hc.run_rc = 1
    hc.run_error = "simulated hc run launch failure"

    with pytest.raises(cli.CliError) as exc_info:
        move_agent(
            MoveRequest(
                target="t60",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[AGENTS_DIR],
            )
        )

    payload = exc_info.value.payload
    assert payload["error"] == "move_spawn_failed"
    assert payload["source_stopped"] is True
    assert payload["old_run_id"] == old_run["id"]
    assert payload["materialized"]["mode"] == "native"
    assert payload["materialized"]["session"]
    assert payload["materialized"]["path"].endswith(".jsonl")
    assert "team spawn coder bd-1 --on dev-box" in payload["recovery_command"]
    assert payload["materialized"]["session"] in str(exc_info.value)


def test_team_move_partial_failure_reports_moved_and_failed_children(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    _seed_running_worker(
        move_env,
        bare_id="t70",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        fg_pid=48000,
        session_id="88888888-8888-4888-8888-888888888880",
    )
    _seed_running_worker(
        move_env,
        bare_id="t71",
        agent="coder",
        bead_id="bd-1",
        lead_addr="core:local-core-1/t70",
        fg_pid=48001,
        session_id="88888888-8888-4888-8888-888888888881",
    )
    _seed_running_worker(
        move_env,
        bare_id="t72",
        agent="reviewer",
        bead_id="bd-2",
        lead_addr="core:local-core-1/t70",
        fg_pid=48002,
        session_id="88888888-8888-4888-8888-888888888882",
    )

    run_count = 0
    orig_call = hc.__call__

    def _fail_third_run(argv: list[str], *, input_text: str | None = None, cwd: str | None = None):
        nonlocal run_count
        if len(argv) > 1 and argv[1] == "run":
            run_count += 1
            if run_count == 3:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout="",
                    stderr=json.dumps({"error": {"kind": "launch_error", "message": "third child launch boom"}}),
                )
        return orig_call(argv, input_text=input_text, cwd=cwd)

    with pytest.raises(cli.CliError) as exc_info:
        move_agent(
            MoveRequest(
                target="t70",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                team=True,
                hc_runner=_fail_third_run,
                agent_dirs=[AGENTS_DIR],
                launch_probe_delay_sec=0.0,
            )
        )

    payload = exc_info.value.payload
    assert payload["error"] == "partial_team_move"
    assert payload["lead"]["ok"] is True
    assert len(payload["children"]) == 1
    assert len(payload["failed_children"]) == 1
    assert payload["failed_children"][0]["details"]["error"] == "move_spawn_failed"
    assert payload["failed_children"][0]["details"]["materialized"]["session"]


def test_cli_main_move_json_roundtrip(move_env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    _seed_running_worker(
        move_env,
        bare_id="t80",
        agent="coder",
        bead_id="bd-1",
        fg_pid=49001,
        session_id="99999999-9999-4999-8999-999999999991",
    )

    rc = cli.main(
        [
            "move",
            "t80",
            "--on",
            "dev-box",
            "--override-thinking",
            "low",
            "--bypass-permissions",
            "--force",
            "--dry-run",
            "--json",
        ],
        cfg=move_env["cfg"],
        hub_client=move_env["hub"],
        bd_client=move_env["bd"],
        hc_runner=move_env["hc"],
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["dry_run"] is True
    assert out["destination"]["thinking"] == "low"
    assert out["source"]["terminal"] == "core:local-core-1/t80"


def test_move_remote_to_local_and_resolve_by_run_id_or_name(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    remote_run = _seed_running_worker(
        move_env,
        bare_id="t90",
        agent="coder",
        bead_id="bd-1",
        machine="core:remote-core-1",
        home_dir=move_env["remote_home"],
        cwd=move_env["remote_repo"],
        fg_pid=50001,
        session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        turns=[("user", "Remote work"), ("assistant", "Remote reply.")],
    )

    # Resolve by run_id and move from remote dev-box -> local
    res = move_agent(
        MoveRequest(
            target=remote_run["id"],
            on="local",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res["ok"] is True
    assert res["source"]["machine"] == "core:remote-core-1"
    assert res["destination"]["machine"] == "core:local-core-1"
    assert res["destination"]["repo"] == str(move_env["local_repo"])
    assert res["destination"]["mode"] == "native"
    assert any(c["kind"] == "read" and c["on"] == "dev-box" for c in move_env["remote_script_calls"])
    new_sid = res["destination"]["session"]
    local_jsonl = (
        move_env["local_home"]
        / ".claude"
        / "projects"
        / encode_claude_project_dir(str(move_env["local_repo"]))
        / f"{new_sid}.jsonl"
    )
    assert local_jsonl.is_file()


def test_preflight_rejects_unreachable_dest_bad_capabilities_and_non_lead_team(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    run = _seed_running_worker(
        move_env,
        bare_id="t95",
        agent="reviewer",
        bead_id="bd-1",
        groups=["read"],
        enforce_groups=True,
        fg_pid=51001,
        session_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    )

    # 1. Non-lead with --team rejected
    with pytest.raises(cli.CliError) as team_exc:
        move_agent(
            MoveRequest(
                target="t95",
                on="dev-box",
                team=True,
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[AGENTS_DIR],
            )
        )
    assert team_exc.value.exit_code == 2
    assert team_exc.value.payload["error"] == "not_a_lead"

    # 2. Enforced no-command profile switching to pi rejected in preflight before stopping source
    with pytest.raises(cli.CliError) as cap_exc:
        move_agent(
            MoveRequest(
                target="t95",
                on="dev-box",
                override_harness="pi",
                override_model="sonnet",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[AGENTS_DIR],
            )
        )
    assert cap_exc.value.exit_code == 2
    assert cap_exc.value.payload["error"] == "unsupported_capability_enforcement"
    assert hub.get_run(run["id"])["status"] == "running"

    # 3. Disconnected destination machine rejected in preflight
    hc.machines[0]["state"] = "disconnected"
    with pytest.raises(Exception, match="disconnected"):
        move_agent(
            MoveRequest(
                target="t95",
                on="dev-box",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[AGENTS_DIR],
            )
        )
    assert hub.get_run(run["id"])["status"] == "running"


def test_resume_live_agent_defaults_to_source_machine_fast_path_and_retargets(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    sid = "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
    old_run = _seed_running_worker(
        move_env,
        bare_id="t100",
        agent="coder",
        bead_id="bd-1",
        project="proj-alpha",
        lead_addr="core:remote-core-1/t999",
        machine="core:remote-core-1",
        home_dir=move_env["remote_home"],
        cwd=move_env["remote_repo"],
        harness="claude",
        model="sonnet",
        thinking="high",
        title="Remote Worker",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        fg_pid=52001,
        session_id=sid,
        turns=[("user", "Fix bug"), ("assistant", "Investigating bug.")],
    )
    q_msg = hub.post_message(
        "core:remote-core-1/t999",
        "core:remote-core-1/t100",
        "Check tests after restart",
        bead_id="bd-1",
        run_id=old_run["id"],
        status="queued",
        project="proj-alpha",
    )
    pending_q = hub.create_question(
        "bd-1",
        "Deploy now?",
        run_id=old_run["id"],
        agent="coder",
        terminal="core:remote-core-1/t100",
        lead_addr="core:remote-core-1/t999",
    )

    # Omit --on -> defaults to source machine (core:remote-core-1 / dev-box)
    res = resume_agent(
        ResumeRequest(
            target="dev-box/t100",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )

    assert res["ok"] is True
    assert res["fast_path"] is True
    assert res["destination"]["machine"] == "core:remote-core-1"
    assert res["destination"]["repo"] == move_env["remote_repo"]
    assert res["destination"]["mode"] == "fast_path"
    assert res["destination"]["session"] == sid
    assert res["stopped"]["run_id"] == old_run["id"]
    assert hub.get_run(old_run["id"])["status"] == "stopped_by_lead"
    assert "dev-box/t100" in hc.kill_calls

    new_term = res["terminal"]
    assert new_term.startswith("core:remote-core-1/")
    assert res["run"]["bead_id"] == "bd-1"
    assert res["run"]["lead_addr"] == "core:remote-core-1/t999"
    assert res["run"]["groups"] == ["read", "edit", "command"]
    assert res["retargeted"]["messages"] == 1
    assert res["retargeted"]["questions"] == 1
    assert next(m for m in hub.list_messages(bead_id="bd-1") if m["id"] == q_msg["id"])["to_addr"] == new_term
    assert hub.get_question(pending_q["id"])["terminal"] == new_term


def test_resume_exited_and_orphaned_lead_reparents_children_and_skips_stop(
    move_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    lead_sid = "dddddddd-dddd-4ddd-8ddd-ddddddddddd0"
    lead_run = _seed_running_worker(
        move_env,
        bare_id="t110",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        harness="claude",
        model="opus",
        fg_pid=53000,
        session_id=lead_sid,
        turns=[("user", "Plan sprint"), ("assistant", "Sprint planned.")],
    )
    # Mark Lead terminal finished and run completed (orphaned lead)
    lead_term = next(t for t in hc.terminals if t["address"] == "t110")
    lead_term["state"] = "finished"
    lead_term["exit_code"] = 0
    lead_term["foreground"] = {}
    lead_term["pid"] = 0
    hub.update_run(lead_run["id"], status="completed", outcome="completed", exit_code=0)

    child_cwd = move_env["tmp_path"] / "child_wt_111"
    child_cwd.mkdir(parents=True, exist_ok=True)
    child_run = _seed_running_worker(
        move_env,
        bare_id="t111",
        agent="coder",
        bead_id="bd-1",
        lead_addr="core:local-core-1/t110",
        fg_pid=53001,
        session_id="dddddddd-dddd-4ddd-8ddd-ddddddddddd1",
        cwd=str(child_cwd),
    )

    # Simulate PID session file cleaned up on clean exit -> fallback to session JSONL on disk
    (move_env["local_home"] / ".claude" / "sessions" / "53000.json").unlink()

    import herdr_team.commands._move_session as move_session_mod

    monkeypatch.setattr(
        move_session_mod,
        "wait_for_terminals_idle",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            AssertionError("wait_for_terminals_idle must be skipped for exited source")
        ),
    )

    res = resume_agent(
        ResumeRequest(
            target="t110",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )

    assert res["ok"] is True
    assert res["stopped"]["reason"] == "already exited"
    assert res["stopped"]["killed_terminal"] is False
    assert "t110" not in hc.kill_calls
    assert hub.get_run(lead_run["id"])["status"] == "completed"
    assert res["turns_extracted"] == 2
    assert res["destination"]["mode"] == "native"
    assert res["destination"]["session"]

    # Live child was NOT killed and was reparented to the resumed Lead
    new_lead = res["terminal"]
    assert "t111" not in hc.kill_calls
    assert hub.get_run(child_run["id"])["lead_addr"] == new_lead
    child_term = next(t for t in hc.terminals if t["address"] == "t111")
    assert child_term["labels"]["team.parent"] == new_lead
    assert "core:local-core-1/t111" in res["reparented"]["reparented_terminals"]
    assert child_run["id"] in res["reparented"]["reparented_runs"]


def test_resume_exited_run_pruned_from_hc_by_run_id_and_team_with_exited_lead(
    move_env: dict[str, Any],
) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    # 1. Exited worker whose terminal was pruned from hc ls, resolved by run_id (status=exited_unreported)
    exited_sid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1"
    exited_run = _seed_running_worker(
        move_env,
        bare_id="t120",
        agent="coder",
        bead_id="bd-2",
        harness="claude",
        model="sonnet",
        fg_pid=54001,
        session_id=exited_sid,
        turns=[("user", "Start bd-2"), ("assistant", "Halfway through bd-2.")],
    )
    hc.terminals[:] = [t for t in hc.terminals if t["address"] != "t120"]
    hub.update_run(exited_run["id"], status="exited_unreported", exit_code=1)

    res_pruned = resume_agent(
        ResumeRequest(
            target=exited_run["id"],
            override_harness="agy",
            override_model="gemini-2.5-pro",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_pruned["ok"] is True
    assert res_pruned["destination"]["harness"] == "agy"
    assert res_pruned["destination"]["mode"] == "context_file"
    assert res_pruned["stopped"]["reason"] == "already exited"
    assert res_pruned["run"]["bead_id"] == "bd-2"

    # 2. Exited Lead + live child with --team -> skips stop on Lead, stops live child, resumes both
    lead_run = _seed_running_worker(
        move_env,
        bare_id="t130",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        harness="claude",
        model="opus",
        fg_pid=55000,
        session_id="ffffffff-ffff-4fff-8fff-fffffffffff0",
    )
    lead_term = next(t for t in hc.terminals if t["address"] == "t130")
    lead_term["state"] = "finished"
    lead_term["exit_code"] = 1
    hub.stop_run(lead_run["id"], reason="crashed")

    child_run = _seed_running_worker(
        move_env,
        bare_id="t131",
        agent="reviewer",
        bead_id="bd-3",
        lead_addr="core:local-core-1/t130",
        fg_pid=55001,
        session_id="ffffffff-ffff-4fff-8fff-fffffffffff1",
    )

    res_team = resume_agent(
        ResumeRequest(
            target="t130",
            team=True,
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res_team["ok"] is True
    assert res_team["team"] is True
    assert res_team["moved_count"] == 2
    assert res_team["lead"]["stopped"]["reason"] == "already exited"
    assert res_team["children"][0]["stopped"]["run_id"] == child_run["id"]
    assert res_team["children"][0]["run"]["lead_addr"] == res_team["lead"]["terminal"]
    assert hub.get_run(child_run["id"])["status"] == "stopped_by_lead"


def test_cli_main_resume_json_roundtrip(move_env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    _seed_running_worker(
        move_env,
        bare_id="t140",
        agent="coder",
        bead_id="bd-1",
        fg_pid=56001,
        session_id="12121212-1212-4121-8121-121212121212",
    )

    rc = cli.main(
        ["resume", "t140", "--dry-run", "--json"],
        cfg=move_env["cfg"],
        hub_client=move_env["hub"],
        bd_client=move_env["bd"],
        hc_runner=move_env["hc"],
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["dry_run"] is True
    assert out["fast_path"] is True
    assert out["destination"]["planned_mode"] == "fast_path"
    assert out["destination"]["machine"] == "core:local-core-1"


def test_swap_live_agent_across_harnesses_preserves_metadata_and_retargets(
    move_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    sid = "13131313-1313-4131-8131-131313131313"
    old_run = _seed_running_worker(
        move_env,
        bare_id="t150",
        agent="coder",
        bead_id="bd-1",
        project="proj-alpha",
        lead_addr="core:remote-core-1/t999",
        machine="core:remote-core-1",
        home_dir=move_env["remote_home"],
        cwd=move_env["remote_repo"],
        harness="claude",
        model="sonnet",
        thinking="medium",
        title="Remote Coder",
        groups=["read", "edit", "command"],
        enforce_groups=True,
        fg_pid=57001,
        session_id=sid,
        turns=[("user", "Implement swap"), ("assistant", "Working on swap.")],
    )
    q_msg = hub.post_message(
        "core:remote-core-1/t999",
        "core:remote-core-1/t150",
        "Keep tests passing after swap",
        bead_id="bd-1",
        run_id=old_run["id"],
        status="queued",
        project="proj-alpha",
    )
    pending_q = hub.create_question(
        "bd-1",
        "Proceed with codex?",
        run_id=old_run["id"],
        agent="coder",
        terminal="core:remote-core-1/t150",
        lead_addr="core:remote-core-1/t999",
    )

    res = swap_agent(
        SwapRequest(
            target="dev-box/t150",
            harness="codex",
            model="gpt-5.3-codex",
            thinking="high",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res["ok"] is True
    assert res["fast_path"] is False
    assert res["source"]["harness"] == "claude"
    assert res["destination"]["machine"] == "core:remote-core-1"
    assert res["destination"]["repo"] == move_env["remote_repo"]
    assert res["destination"]["harness"] == "codex"
    assert res["destination"]["model"] == "gpt-5.3-codex"
    assert res["destination"]["thinking"] == "high"
    assert res["destination"]["mode"] == "native"
    assert res["stopped"]["run_id"] == old_run["id"]
    assert hub.get_run(old_run["id"])["status"] == "stopped_by_lead"
    assert hub.get_run(old_run["id"])["stop_reason"] == "swapped harness to codex"
    assert "dev-box/t150" in hc.kill_calls

    new_term = res["terminal"]
    assert new_term.startswith("core:remote-core-1/")
    assert res["run"]["bead_id"] == "bd-1"
    assert res["run"]["lead_addr"] == "core:remote-core-1/t999"
    assert res["run"]["groups"] == ["read", "edit", "command"]
    assert res["retargeted"]["messages"] == 1
    assert res["retargeted"]["questions"] == 1
    assert next(m for m in hub.list_messages(bead_id="bd-1") if m["id"] == q_msg["id"])["to_addr"] == new_term
    assert hub.get_question(pending_q["id"])["terminal"] == new_term

    # Swap back to base profile's native harness (claude) without --model -> restores base_profile.model ("sonnet")
    codex_bare = new_term.split("/", 1)[1]
    codex_term = next(t for t in hc.terminals if t["address"] == f"dev-box/{codex_bare}")
    codex_sid = res["destination"]["session"]
    codex_term["pid"] = 57002
    codex_term["foreground"] = {
        "pid": 57002,
        "name": "codex",
        "cwd": move_env["remote_repo"],
        "argv": ["codex", "--model", "gpt-5.3-codex", "resume", codex_sid],
    }
    rc = cli.main(
        ["swap", f"dev-box/{codex_bare}", "--harness", "claude", "--dry-run", "--json"],
        cfg=move_env["cfg"],
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    back = json.loads(capsys.readouterr().out)
    assert back["ok"] is True
    assert back["dry_run"] is True
    assert back["destination"]["harness"] == "claude"
    assert back["destination"]["model"] == "sonnet"


def test_swap_exited_and_orphaned_lead_reparents_and_supports_agy_fallback(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    lead_sid = "14141414-1414-4141-8141-141414141410"
    lead_run = _seed_running_worker(
        move_env,
        bare_id="t160",
        agent="lead",
        bead_id="",
        is_lead=True,
        is_persistent=True,
        harness="claude",
        model="opus",
        fg_pid=58000,
        session_id=lead_sid,
        turns=[("user", "Coordinate sprint"), ("assistant", "Sprint coordinated.")],
    )
    lead_term = next(t for t in hc.terminals if t["address"] == "t160")
    lead_term["state"] = "finished"
    lead_term["exit_code"] = 0
    lead_term["foreground"] = {}
    lead_term["pid"] = 0
    hub.update_run(lead_run["id"], status="completed", outcome="completed", exit_code=0)

    child_cwd = move_env["tmp_path"] / "child_wt_161"
    child_cwd.mkdir(parents=True, exist_ok=True)
    child_run = _seed_running_worker(
        move_env,
        bare_id="t161",
        agent="coder",
        bead_id="bd-1",
        lead_addr="core:local-core-1/t160",
        fg_pid=58001,
        session_id="14141414-1414-4141-8141-141414141411",
        cwd=str(child_cwd),
    )
    (move_env["local_home"] / ".claude" / "sessions" / "58000.json").unlink()

    res = swap_agent(
        SwapRequest(
            target="t160",
            harness="agy",
            model="gemini-2.5-pro",
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
            launch_probe_delay_sec=0.0,
        )
    )
    assert res["ok"] is True
    assert res["stopped"]["reason"] == "already exited"
    assert res["stopped"]["killed_terminal"] is False
    assert "t160" not in hc.kill_calls
    assert res["destination"]["harness"] == "agy"
    assert res["destination"]["mode"] == "context_file"
    assert Path(res["destination"]["context_path"]).is_file()

    new_lead = res["terminal"]
    assert hub.get_run(child_run["id"])["lead_addr"] == new_lead
    child_term = next(t for t in hc.terminals if t["address"] == "t161")
    assert child_term["labels"]["team.parent"] == new_lead


def test_swap_validation_rejects_empty_invalid_harness_and_shepherd(move_env: dict[str, Any]) -> None:
    hub: HubClient = move_env["hub"]
    hc: RealisticHcRunner = move_env["hc"]
    bd: FakeBeadsClient = move_env["bd"]

    _seed_running_worker(
        move_env,
        bare_id="t170",
        agent="coder",
        bead_id="bd-1",
        fg_pid=59001,
        session_id="15151515-1515-4151-8151-151515151515",
    )

    with pytest.raises(cli.CliError) as empty_exc:
        swap_agent(
            SwapRequest(
                target="t170",
                harness="   ",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
        )
    assert empty_exc.value.exit_code == 2
    assert empty_exc.value.payload["error"] == "missing_harness"

    with pytest.raises(cli.CliError) as bad_exc:
        swap_agent(
            SwapRequest(
                target="t170",
                harness="bogus",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
        )
    assert bad_exc.value.exit_code == 2
    assert bad_exc.value.payload["error"] == "unsupported_target_harness"

    with pytest.raises(SystemExit) as sys_exc:
        cli.main(
            ["swap", "t170", "--harness", ""],
            cfg=move_env["cfg"],
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
    assert sys_exc.value.code == 2

    hc.terminals.append(
        {
            "address": "t_shep_swap",
            "name": "shepherd",
            "state": "live",
            "status": "idle",
            "cwd": str(move_env["local_repo"]),
            "labels": {"team.shepherd": "1", "team.agent": "shepherd", "team.harness": "pi", "team.model": "sonnet"},
        }
    )
    with pytest.raises(cli.CliError) as shep_exc:
        swap_agent(
            SwapRequest(
                target="t_shep_swap",
                harness="claude",
                model="sonnet",
                cfg=move_env["cfg"],
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
        )
    assert shep_exc.value.exit_code == 2
    assert shep_exc.value.payload["error"] == "shepherd_excluded"


def test_cli_main_swap_dry_run_text_output(
    move_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_running_worker(
        move_env,
        bare_id="t180",
        agent="coder",
        bead_id="bd-1",
        fg_pid=60001,
        session_id="16161616-1616-4161-8161-161616161616",
    )

    rc = cli.main(
        [
            "swap",
            "t180",
            "--harness",
            "pi",
            "--model",
            "anthropic/claude-sonnet-4-5",
            "--thinking",
            "high",
            "--bypass-permissions",
            "--force",
            "--dry-run",
        ],
        cfg=move_env["cfg"],
        hub_client=move_env["hub"],
        bd_client=move_env["bd"],
        hc_runner=move_env["hc"],
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    stdout = capsys.readouterr().out.strip()
    assert stdout.startswith("[dry-run] Would swap core:local-core-1/t180 -> core:local-core-1 (pi, mode=native")
