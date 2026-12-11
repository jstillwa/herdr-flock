"""Tests for Shepherd config, hub settings, agents/teams save sync, playbook, and lifecycle."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.agents import AgentProfile
from herdr_team.config import (
    ShepherdConfig,
    TeamConfig,
)
from herdr_team.herdr import HerdrError, build_harness_argv
from herdr_team.hub_client import HubClient, HubError
from herdr_team.shepherd import (
    SHEPHERD_LABEL,
    ensure_shepherd,
    shepherd_status,
    stop_shepherd,
)
from herdr_team.terminals import TerminalIndex
from herdr_team.worktrees import WorktreeError
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import HUB_TOKEN


def test_shepherd_lifecycle_status_ensure_reuse_restart_stop_and_zero_runs(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    # 1. Offline status
    rc_s0 = cli.main(["shepherd", "status", "--json"], cfg=cfg, hc_runner=hc)
    assert rc_s0 == 0
    s0 = json.loads(capsys.readouterr().out)
    assert s0["running"] is False
    assert s0["status"] == "stopped"

    # 2. Ensure spawns Shepherd singleton with exact labels and zero `runs` rows
    rc_e1 = cli.main(["shepherd", "ensure", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
    assert rc_e1 == 0
    e1 = json.loads(capsys.readouterr().out)
    assert e1["ok"] is True
    assert e1["action"] == "spawned"
    assert e1["terminal_addr"] == "core:local-core-1/t1"
    assert e1["sent"] is False
    assert hub.list_runs() == []

    hc_run_call = [c for c in hc.calls if c[1] == "run"][-1]
    assert f"{SHEPHERD_LABEL}=1" in hc_run_call
    assert "team.persistent=1" in hc_run_call
    assert "team.managed=1" in hc_run_call
    assert "team.agent=shepherd" in hc_run_call
    assert "team.role=Shepherd" in hc_run_call
    assert "team.title=Shepherd" in hc_run_call
    assert "team.harness=pi" in hc_run_call
    assert "team.model=inception/mercury-3" in hc_run_call

    # 3. Online status
    rc_s1 = cli.main(["shepherd", "status", "--json"], cfg=cfg, hc_runner=hc)
    assert rc_s1 == 0
    s1 = json.loads(capsys.readouterr().out)
    assert s1["running"] is True
    assert s1["terminal_addr"] == "core:local-core-1/t1"

    # 4. Ensure reuses existing live terminal and sends --task
    rc_e2 = cli.main(
        ["shepherd", "ensure", "--task", "Design a QA team", "--mode", "send", "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc_e2 == 0
    e2 = json.loads(capsys.readouterr().out)
    assert e2["action"] == "reused"
    assert e2["terminal_addr"] == "core:local-core-1/t1"
    assert e2["sent"] is True
    send_calls = [c for c in hc.calls if c[1] == "send"]
    assert len(send_calls) == 1
    assert "--if" in send_calls[0]
    assert "idle" in send_calls[0]

    # 5. Steer mode omits --if idle
    rc_e3 = cli.main(
        ["shepherd", "ensure", "--task", "Steer message", "--mode", "steer", "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc_e3 == 0
    capsys.readouterr()
    steer_call = [c for c in hc.calls if c[1] == "send"][-1]
    assert "--if" not in steer_call

    # 6. --restart kills old terminal and respawns
    rc_e4 = cli.main(
        ["shepherd", "ensure", "--restart", "--task", "Fresh start", "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc_e4 == 0
    e4 = json.loads(capsys.readouterr().out)
    assert e4["action"] == "spawned"
    assert e4["terminal_addr"] == "core:local-core-1/t2"
    assert e4["sent"] is True
    assert hc.kill_calls == ["t1"]

    # 7. Finished/exited terminals are ignored by TerminalIndex.find_shepherd
    assert TerminalIndex.from_snapshot({"terminals": list(hc.terminals)}).find_shepherd()["address"] == "t2"  # type: ignore[index]

    # 8. Stop kills live terminal
    rc_stop = cli.main(["shepherd", "stop", "--json"], cfg=cfg, hc_runner=hc)
    assert rc_stop == 0
    stop_out = json.loads(capsys.readouterr().out)
    assert stop_out["stopped"] == ["core:local-core-1/t2"]
    assert stop_out["count"] == 1
    assert TerminalIndex.from_snapshot({"terminals": list(hc.terminals)}).find_shepherd() is None
    assert shepherd_status(cfg, hc_runner=hc)["running"] is False
    assert hub.list_runs() == []


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
def test_shepherd_supports_all_harnesses_and_falls_back_when_repo_unavailable(
    shepherd_env: dict[str, Any],
    harness: str,
) -> None:
    tmp_path: Path = shepherd_env["tmp_path"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    # Point default_repo to an invalid cross-OS path so ensure_repo_dir falls back cleanly to HOME
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        default_repo="/home/other/nonexistent"
        if Path.home().as_posix().startswith("/Users/")
        else "/Users/other/nonexistent",
        shepherd=ShepherdConfig(
            enabled=True,
            harness=harness,
            model="test-model",
            thinking="high",
            bypass_permissions=True,
            custom_prompt="Follow strict ASCII.",
        ),
    )

    res = ensure_shepherd(cfg, task="Hello Shepherd", hc_runner=hc)
    assert res["ok"] is True
    assert res["action"] == "spawned"
    assert res["harness"] == harness

    hc_run_call = [c for c in hc.calls if c[1] == "run"][-1]
    assert hc_run_call[hc_run_call.index("--cwd") + 1] == str(tmp_path)
    assert f"team.harness={harness}" in hc_run_call
    assert "team.thinking=high" in hc_run_call

    sep = hc_run_call.index("--")
    harness_argv = hc_run_call[sep + 1 :]
    assert harness_argv[0] == harness
    joined = "\n".join(harness_argv)
    assert "Strict /grill-me Confirmation Rule" in joined
    assert "Follow strict ASCII." in joined

    stop_res = stop_shepherd(cfg, hc_runner=hc)
    assert stop_res["count"] == 1


def test_ensure_shepherd_with_agy_harness_pretrusts_cwd_before_hc_run(
    shepherd_env: dict[str, Any],
) -> None:
    tmp_path: Path = shepherd_env["tmp_path"]
    repo_dir: Path = shepherd_env["repo_dir"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    trust_at_hc_run: list[dict[str, Any]] = []

    class ObservingShepherdRunner:
        def __init__(self, inner: RealisticHcRunner) -> None:
            self._inner = inner

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if len(argv) > 1 and argv[1] == "run":
                s_path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
                f_path = tmp_path / ".gemini" / "trustedFolders.json"
                trust_at_hc_run.append(
                    {
                        "settings": json.loads(s_path.read_text(encoding="utf-8")) if s_path.is_file() else None,
                        "folders": json.loads(f_path.read_text(encoding="utf-8")) if f_path.is_file() else None,
                    }
                )
            return self._inner(argv, input_text=input_text, cwd=cwd)

    obs = ObservingShepherdRunner(hc)
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        default_repo=str(repo_dir),
        shepherd=ShepherdConfig(
            enabled=True,
            harness="agy",
            model="gemini-2.5-pro",
            thinking="high",
            bypass_permissions=True,
        ),
    )

    res = ensure_shepherd(cfg, task="Plan a team", hc_runner=obs)
    assert res["ok"] is True
    assert res["action"] == "spawned"
    assert res["harness"] == "agy"

    assert len(trust_at_hc_run) == 1
    snap = trust_at_hc_run[0]
    assert snap["settings"] is not None
    assert snap["folders"] is not None
    assert str(repo_dir) in snap["settings"]["trustedWorkspaces"]
    assert snap["folders"][str(repo_dir)] == "TRUST_FOLDER"

    stop_shepherd(cfg, hc_runner=hc)

    # Remote Shepherd on worker-1 executes trust snippet via hc exec before hc run
    remote_repo = "/srv/remote-shepherd-ws"
    hc.machines = [{"id": "worker-1-core", "name": "worker-1", "state": "connected"}]
    remote_cfg = TeamConfig(
        default_machine="worker-1",
        hub_machine="local",
        default_repo=remote_repo,
        shepherd=ShepherdConfig(
            enabled=True,
            harness="agy",
            model="gemini-2.5-pro",
            machine="worker-1",
        ),
    )
    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER, WINDOWS_ARGV_LIMIT

    start_idx = len(hc.calls)
    rem_res = ensure_shepherd(remote_cfg, hc_runner=hc)
    assert rem_res["ok"] is True
    rem_calls = hc.calls[start_idx:]
    rem_inputs = hc.call_inputs[start_idx:]
    trust_idx = next(
        i
        for i, c in enumerate(rem_calls)
        if len(c) > 6
        and c[1] == "exec"
        and "--on" in c
        and c[c.index("--on") + 1] == "worker-1"
        and "python3" in c
        and c[c.index("-c") + 1] == _HC_SCRIPT_BOOTSTRAP
        and rem_inputs[i] is not None
        and "trustedWorkspaces" in rem_inputs[i]
    )
    run_idx = next(i for i, c in enumerate(rem_calls) if len(c) > 1 and c[1] == "run")
    assert trust_idx < run_idx
    prog = rem_calls[trust_idx][rem_calls[trust_idx].index("--") + 1 :]
    assert len(" ".join(prog)) < WINDOWS_ARGV_LIMIT
    script_part, marker, payload_part = (rem_inputs[trust_idx] or "").partition(_HC_SCRIPT_MARKER)
    assert marker == _HC_SCRIPT_MARKER
    assert "trustedWorkspaces" in script_part
    assert json.loads(payload_part) == [remote_repo]


def test_shepherd_hub_lease_prevents_concurrent_cross_machine_spawn_and_handles_expiry(
    shepherd_env: dict[str, Any],
) -> None:
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]
    repo_dir: Path = shepherd_env["repo_dir"]
    hc.machines = [{"id": "worker-1-core", "name": "worker-1", "state": "connected"}]

    # 1. Lease API semantics: acquire -> 409 conflict -> wrong-token release 409 -> release -> expiry takeover
    acq1 = hub.acquire_shepherd_lease(owner="caller-a", machine="core:local-core-1", lease_sec=30.0)
    assert acq1["acquired"] is True
    tok1 = acq1["claim_token"]
    with pytest.raises(HubError) as conflict_exc:
        hub.acquire_shepherd_lease(owner="caller-b", machine="core:worker-1-core", lease_sec=30.0)
    assert conflict_exc.value.status_code == 409
    with pytest.raises(HubError) as mismatch_exc:
        hub.release_shepherd_lease(claim_token="wrong-token")
    assert mismatch_exc.value.status_code == 409
    rel1 = hub.release_shepherd_lease(
        claim_token=tok1,
        terminal_addr="core:local-core-1/t1",
        machine="core:local-core-1",
    )
    assert rel1["released"] is True
    assert rel1["lease"]["terminal_addr"] == "core:local-core-1/t1"

    acq_short = hub.acquire_shepherd_lease(owner="crasher", machine="core:local-core-1", lease_sec=0.05)
    assert acq_short["acquired"] is True
    time.sleep(0.08)
    acq_takeover = hub.acquire_shepherd_lease(owner="recoverer", machine="core:worker-1-core", lease_sec=30.0)
    assert acq_takeover["acquired"] is True
    hub.release_shepherd_lease(claim_token=acq_takeover["claim_token"])

    # 2. Concurrent ensure_shepherd across two machines -> exactly ONE Shepherd spawned
    transport = hub._client._transport
    hub_a = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    hub_b = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    hc_lock = threading.Lock()
    entered_run = threading.Event()

    class SynchronizedSlowHcRunner:
        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if len(argv) > 1 and argv[1] == "run":
                entered_run.set()
                time.sleep(0.12)
            with hc_lock:
                return hc(argv, input_text=input_text, cwd=cwd)

    sync_hc = SynchronizedSlowHcRunner()
    cfg_local = TeamConfig(
        default_machine="local",
        hub_machine="local",
        default_repo=str(repo_dir),
        shepherd=ShepherdConfig(enabled=True, harness="pi", model="m1", machine="local"),
    )
    cfg_remote = TeamConfig(
        default_machine="worker-1",
        hub_machine="local",
        default_repo="/srv/remote-ws",
        shepherd=ShepherdConfig(enabled=True, harness="pi", model="m1", machine="worker-1"),
    )
    start_barrier = threading.Barrier(2)

    def _run_a() -> dict[str, Any]:
        start_barrier.wait(timeout=5.0)
        return ensure_shepherd(cfg_local, hub_client=hub_a, hc_runner=sync_hc)

    def _run_b() -> dict[str, Any]:
        start_barrier.wait(timeout=5.0)
        # Wait until the winner enters hc run (or slightly after) so both overlap under contention
        entered_run.wait(timeout=2.0)
        return ensure_shepherd(cfg_remote, hub_client=hub_b, hc_runner=sync_hc)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(_run_a)
            fut_b = pool.submit(_run_b)
            res_a = fut_a.result(timeout=10.0)
            res_b = fut_b.result(timeout=10.0)
    finally:
        hub_a.close()
        hub_b.close()

    run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(run_calls) == 1
    actions = sorted([res_a["action"], res_b["action"]])
    assert actions == ["reused", "spawned"]
    assert res_a["terminal_addr"] == res_b["terminal_addr"]


def test_stop_shepherd_collects_per_host_results_and_continues_after_failure(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg: TeamConfig = shepherd_env["cfg"]
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]
    hc.machines = [
        {"id": "worker-1-core", "name": "worker-1", "state": "connected"},
        {"id": "worker-2-core", "name": "worker-2", "state": "connected"},
    ]
    hc.terminals = [
        {
            "address": "t1",
            "name": "shepherd",
            "state": "live",
            "status": "idle",
            "labels": {SHEPHERD_LABEL: "1"},
        },
        {
            "address": "worker-1/t5",
            "name": "shepherd",
            "state": "live",
            "status": "idle",
            "labels": {SHEPHERD_LABEL: "1"},
        },
        {
            "address": "worker-2/t9",
            "name": "shepherd",
            "state": "live",
            "status": "idle",
            "labels": {SHEPHERD_LABEL: "1"},
        },
    ]

    class FailingMiddleKillRunner:
        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if len(argv) > 1 and argv[1] == "kill" and argv[-1] == "worker-1/t5":
                hc.calls.append(list(argv))
                hc.kill_calls.append(argv[-1])
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout="",
                    stderr=json.dumps({"error": {"kind": "unreachable", "message": "worker-1 offline"}}),
                )
            return hc(argv, input_text=input_text, cwd=cwd)

    failing_hc = FailingMiddleKillRunner()

    # Restart refuses to spawn a duplicate while an existing Shepherd could not be stopped
    with pytest.raises(HerdrError) as restart_exc:
        ensure_shepherd(cfg, restart=True, hub_client=hub, hc_runner=failing_hc)
    assert restart_exc.value.kind == "shepherd_stop_failed"
    assert not [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert restart_exc.value.payload["stopped"] == ["core:local-core-1/t1", "core:worker-2-core/t9"]
    assert restart_exc.value.payload["count"] == 2
    assert len(restart_exc.value.payload["failed"]) == 1
    assert restart_exc.value.payload["failed"][0]["terminal_addr"] == "core:worker-1-core/t5"
    assert restart_exc.value.payload["failed"][0]["machine"] == "core:worker-1-core"
    assert "worker-1 offline" in restart_exc.value.payload["failed"][0]["error"]

    # Re-seed local + worker-2 and verify CLI `shepherd stop --json` collects per-host results and exits 1
    hc.kill_calls.clear()
    for t in hc.terminals:
        t["state"] = "live"
        t["status"] = "idle"
    rc = cli.main(["shepherd", "stop", "--json"], cfg=cfg, hc_runner=failing_hc)
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["count"] == 2
    assert out["stopped"] == ["core:local-core-1/t1", "core:worker-2-core/t9"]
    assert [f["terminal_addr"] for f in out["failed"]] == ["core:worker-1-core/t5"]
    assert len(out["results"]) == 3
    assert out["by_host"]["core:local-core-1"]["ok"] is True
    assert out["by_host"]["core:worker-1-core"]["ok"] is False
    assert out["by_host"]["core:worker-2-core"]["ok"] is True
    assert "worker-1 offline" in out["error"]
    assert hc.kill_calls == ["t1", "worker-1/t5", "worker-2/t9"]


def test_ensure_shepherd_reports_trust_errors_and_releases_lease(
    shepherd_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    tmp_path: Path = shepherd_env["tmp_path"]
    repo_dir: Path = shepherd_env["repo_dir"]
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    settings_path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("[]\n", encoding="utf-8")

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        hub_url="http://testserver",
        hub_token_file=str(tmp_path / "hub-token"),
        default_repo=str(repo_dir),
        shepherd=ShepherdConfig(enabled=True, harness="agy", model="gemini-2.5-pro"),
    )

    with pytest.raises(WorktreeError, match="Failed to trust Shepherd workspace"):
        ensure_shepherd(cfg, hub_client=hub, hc_runner=hc)
    assert not [c for c in hc.calls if len(c) > 1 and c[1] == "run"]

    rc = cli.main(["shepherd", "ensure", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
    assert rc == 1
    err_out = json.loads(capsys.readouterr().out)
    assert "Failed to trust Shepherd workspace" in err_out["error"]

    # Lease was released in finally so fixing trust lets the next ensure succeed immediately
    settings_path.write_text("{}\n", encoding="utf-8")
    res = ensure_shepherd(cfg, hub_client=hub, hc_runner=hc)
    assert res["ok"] is True
    assert res["action"] == "spawned"


def test_shepherd_agy_standby_injects_identity_and_rules_without_breaking_spawn_standby(
    shepherd_env: dict[str, Any],
) -> None:
    tmp_path: Path = shepherd_env["tmp_path"]
    repo_dir: Path = shepherd_env["repo_dir"]
    hub: HubClient = shepherd_env["hub"]
    hc: RealisticHcRunner = shepherd_env["hc"]

    hub.create_context_rule(
        "Shepherd Rule",
        "Always check existing teams before creating new ones.",
        scope_type="agent",
        scope_value="shepherd",
        priority=10,
    )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        hub_url="http://testserver",
        hub_token_file=str(tmp_path / "hub-token"),
        default_repo=str(repo_dir),
        shepherd=ShepherdConfig(
            enabled=True,
            harness="agy",
            model="gemini-2.5-pro",
            thinking="high",
            bypass_permissions=True,
            custom_prompt="Keep team rosters lean.",
        ),
    )

    res = ensure_shepherd(cfg, task="", hub_client=hub, hc_runner=hc)
    assert res["ok"] is True
    assert res["action"] == "spawned"
    assert res["sent"] is False

    run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    harness_argv = run_call[run_call.index("--") + 1 :]
    assert harness_argv[0] == "agy"
    assert "--prompt-interactive" in harness_argv
    standby_text = harness_argv[harness_argv.index("--prompt-interactive") + 1]
    assert "Strict /grill-me Confirmation Rule" in standby_text
    assert "Keep team rosters lean." in standby_text
    assert "=== STANDING CONTEXT RULES ===" in standby_text
    assert "Always check existing teams before creating new ones." in standby_text
    assert "Stand by and wait for operator instructions." in standby_text

    # Regular build_harness_argv without standby_prompt=True keeps existing spawn standby behavior
    plain_profile = AgentProfile(name="ag", harness="agy", model="gemini-2.5-pro", role="Worker")
    assert build_harness_argv(plain_profile, "SYS", None) == ["agy", "--model", "gemini-2.5-pro"]
    assert build_harness_argv(plain_profile, "SYS", None, standby_prompt=True) == [
        "agy",
        "--model",
        "gemini-2.5-pro",
        "--prompt-interactive",
        "SYS\n\nStand by and wait for operator instructions.",
    ]
