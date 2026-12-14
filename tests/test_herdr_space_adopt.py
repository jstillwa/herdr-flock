"""Tests for Herdr Space adoption of Team Leads and standalone agents."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from herdr_team._herdr_space_adopt import resolve_herdr_space_labels, should_adopt_herdr_space
from herdr_team.commands.spawn import spawn_worker
from tests._spawn_fixtures import AGENTS_DIR


def _ok_proc(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["hc"], returncode=rc, stdout=stdout, stderr=stderr)


def test_should_adopt_herdr_space_rules() -> None:
    assert should_adopt_herdr_space(is_lead=True, effective_parent="") is True
    assert should_adopt_herdr_space(is_lead=True, effective_parent="human") is True
    assert should_adopt_herdr_space(is_lead=True, effective_parent="core:aaa/t1") is True
    assert should_adopt_herdr_space(is_lead=False, effective_parent="") is True
    assert should_adopt_herdr_space(is_lead=False, effective_parent="human") is True
    assert should_adopt_herdr_space(is_lead=False, effective_parent="HUMAN") is True
    assert should_adopt_herdr_space(is_lead=False, effective_parent="core:aaa/t1") is False
    assert should_adopt_herdr_space(is_lead=False, effective_parent="dev-box-01/t1") is False


def test_resolve_herdr_space_labels_reuses_same_machine_repo_space_and_strips_prefix() -> None:
    calls: list[list[str]] = []

    def fake_hc(cmd: list[str], input_text: str | None = None, cwd: str | None = None) -> Any:
        del input_text, cwd
        calls.append(cmd)
        if cmd[:2] == ["hc", "ls"]:
            return _ok_proc(
                stdout=json.dumps(
                    {
                        "terminals": [
                            {
                                "address": "other-box/t9",
                                "state": "live",
                                "cwd": "/srv/repos/acme-api",
                            },
                            {
                                "address": "dev-box-01/t3",
                                "state": "live",
                                "cwd": "/srv/repos/acme-api",
                            },
                        ]
                    }
                )
            )
        if cmd[:3] == ["hc", "get", "dev-box-01/t3"]:
            return _ok_proc(
                stdout=json.dumps(
                    {
                        "address": "dev-box-01/t3",
                        "labels": {"herdr.space": "dev-box-01/sp11112222333344445555666677778888"},
                    }
                )
            )
        raise AssertionError(f"unexpected hc call: {cmd}")

    labels = resolve_herdr_space_labels(
        is_lead=True,
        effective_parent="",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/repos/acme-api",
        hc_on="dev-box-01",
        hc_runner=fake_hc,
    )
    assert labels["herdr.space"] == "sp11112222333344445555666677778888"
    assert re.fullmatch(r"tb[0-9a-f]{32}", labels["herdr.tab"])
    assert not any(c[:3] == ["hc", "get", "other-box/t9"] for c in calls)


def test_resolve_herdr_space_labels_skips_subordinate_worker_without_hc_calls() -> None:
    calls: list[list[str]] = []

    def fail_hc(cmd: list[str], input_text: str | None = None, cwd: str | None = None) -> Any:
        del input_text, cwd
        calls.append(cmd)
        raise AssertionError("subordinate worker must not probe hc for spaces")

    labels = resolve_herdr_space_labels(
        is_lead=False,
        effective_parent="core:aaa/t1",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/worktrees/run-1",
        hc_on="dev-box-01",
        hc_runner=fail_hc,
    )
    assert labels == {}
    assert calls == []


def test_resolve_herdr_space_labels_generates_fresh_space_when_none_matches() -> None:
    def parent_dir_only_hc(cmd: list[str], input_text: str | None = None, cwd: str | None = None) -> Any:
        del input_text, cwd
        if cmd[:2] == ["hc", "ls"]:
            return _ok_proc(
                stdout=json.dumps(
                    {
                        "terminals": [
                            {
                                "address": "t1",
                                "state": "live",
                                "cwd": "/srv/repos",
                                "labels": {"herdr.space": "sp99999999999999999999999999999999"},
                            }
                        ]
                    }
                )
            )
        raise AssertionError(f"generic parent directory must not be probed: {cmd}")

    labels = resolve_herdr_space_labels(
        is_lead=False,
        effective_parent="human",
        repo_path="/srv/repos/brand-new",
        target_cwd="/srv/repos/brand-new",
        hc_on="local",
        hc_runner=parent_dir_only_hc,
    )
    assert re.fullmatch(r"sp[0-9a-f]{32}", labels["herdr.space"])
    assert labels["herdr.space"] != "sp99999999999999999999999999999999"
    assert re.fullmatch(r"tb[0-9a-f]{32}", labels["herdr.tab"])


def test_spawn_worker_adopts_lead_and_single_agent_but_not_team_worker(
    env_setup: dict[str, Any],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo = env_setup["repo_dir"]

    # Seed an existing live terminal in the repo's Herdr Space
    hc.terminals.append(
        {
            "address": "t5",
            "state": "live",
            "cwd": str(repo),
            "labels": {"herdr.space": "spaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01"},
        }
    )

    def _run_calls() -> list[list[str]]:
        return [c for c in hc.calls if c[:2] == ["hc", "run"]]

    # 1. Team Lead -> reuses existing repo Herdr Space + gets fresh tab
    spawn_worker(
        agent="planner",
        bead_id=None,
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        agent_dirs=[AGENTS_DIR],
        repo=str(repo),
        on="local",
        is_lead=True,
        is_persistent=True,
        no_worktree=True,
        hc_runner=hc,
        launch_probe_delay_sec=0.0,
    )
    lead_cmd = _run_calls()[-1]
    assert "herdr.space=spaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01" in lead_cmd
    assert any(arg.startswith("herdr.tab=tb") for arg in lead_cmd)

    # 2. Standalone single agent (lead=human, no parent terminal) -> adopts Herdr Space + fresh tab
    spawn_worker(
        agent="coder",
        bead_id=None,
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        agent_dirs=[AGENTS_DIR],
        repo=str(repo),
        on="local",
        lead="human",
        no_worktree=True,
        hc_runner=hc,
        launch_probe_delay_sec=0.0,
    )
    single_cmd = _run_calls()[-1]
    assert "herdr.space=spaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01" in single_cmd
    assert any(arg.startswith("herdr.tab=tb") for arg in single_cmd)

    # 3. Subordinate worker spawned under a Lead -> stays headless (no herdr.space / herdr.tab)
    spawn_worker(
        agent="coder",
        bead_id=None,
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        agent_dirs=[AGENTS_DIR],
        repo=str(repo),
        on="local",
        parent_addr="t11",
        no_worktree=True,
        hc_runner=hc,
        launch_probe_delay_sec=0.0,
    )
    worker_cmd = _run_calls()[-1]
    assert not any(arg.startswith("herdr.space=") for arg in worker_cmd)
    assert not any(arg.startswith("herdr.tab=") for arg in worker_cmd)
