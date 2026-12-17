"""Tests for versioned WORKER-PROTOCOL.md, LEAD-PROTOCOL.md, repo PROC injection, and wheel packaging."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.protocol import (
    LEAD_PROTOCOL_VERSION,
    WORKER_PROTOCOL_VERSION,
    lead_protocol_path,
    load_lead_protocol,
    load_protocol,
    load_worker_protocol,
    worker_protocol_path,
)
from tests._spawn_fixtures import AGENTS_DIR, REPO_ROOT, _init_git_repo

_HISTORY_WORDS_RE = re.compile(r"\b(?:previously|used to|was changed to|historically|deprecated)\b", re.IGNORECASE)


def test_worker_protocol_doc_is_versioned_generic_and_current_truth() -> None:
    proto_path = worker_protocol_path()
    assert proto_path.is_file()
    proto = load_worker_protocol()
    assert proto == proto_path.read_text(encoding="utf-8").strip()
    assert load_protocol(is_lead=False) == proto
    assert f"Version: {WORKER_PROTOCOL_VERSION}" in proto

    for required in (
        '<protocol role="worker">',
        "<role>",
        "<workflow>",
        "<git_and_worktrees>",
        "<board_and_messaging>",
        "<handoff_and_memory>",
        "<constraints>",
        "team beads show",
        "team beads comment",
        "<type>(<area>): <summary>",
        "Unless explicitly instructed by the Lead or human operator",
        "team clean",
        "stage:*",
        "team ask",
        "team send lead",
        "team complete",
        "--outcome",
        "outcome",
        "files",
        "verification",
        "next",
    ):
        assert required in proto, f"WORKER-PROTOCOL.md missing expected guidance: {required}"

    assert "Never merge, push, rebase onto `main`" not in proto

    lower = proto.lower()
    for forbidden in ("herdr-app", "pytest", "test_mod_", "ruff", "herdr-app check", ".project/reports"):
        assert forbidden not in lower, f"WORKER-PROTOCOL.md must stay generic (found {forbidden!r})"

    assert _HISTORY_WORDS_RE.search(proto) is None


def test_lead_protocol_doc_is_versioned_generic_and_owns_integration() -> None:
    proto_path = lead_protocol_path()
    assert proto_path.is_file()
    proto = load_lead_protocol()
    assert proto == proto_path.read_text(encoding="utf-8").strip()
    assert load_protocol(is_lead=True) == proto
    assert f"Version: {LEAD_PROTOCOL_VERSION}" in proto

    for required in (
        '<protocol role="lead">',
        "<role>",
        "<workflow>",
        "<git_and_integration>",
        "<board_and_messaging>",
        "<constraints>",
        "team beads create",
        "team beads list --project <TEAM_PROJECT> --all",
        "stage:review",
        "stage:failed",
        "stage:needs-human",
        "team assign",
        "team spawn",
        "team merge",
        "--queue",
        "team beads close",
        "team clean",
        "team stop",
        "force-push",
    ):
        assert required in proto, f"LEAD-PROTOCOL.md missing expected guidance: {required}"

    assert proto.index("team assign") < proto.index("team spawn")
    assert "MUST NOT merge into `main`" not in proto

    lower = proto.lower()
    for forbidden in ("herdr-app", "pytest", "test_mod_", "ruff", "herdr-app check", ".project/reports"):
        assert forbidden not in lower, f"LEAD-PROTOCOL.md must stay generic (found {forbidden!r})"

    assert _HISTORY_WORDS_RE.search(proto) is None


def test_herdr_app_proc_bead_workflow_exists_and_is_indexed() -> None:
    proc_path = REPO_ROOT / ".agent" / "project" / "PROC-Bead-Workflow.md"
    assert proc_path.is_file()
    proc_text = proc_path.read_text(encoding="utf-8")

    for required in (
        "herdr-app",
        "project:herdr-app",
        "uv run --python 3.13 pytest",
        "node --test tests/test_mod_*.mjs",
        "ruff check",
        "ruff format",
        "herdr-app check",
        "800",
        "7-bit ASCII",
        "Reports/review-2026-11-30",
        "migrations.py",
        "CHANGELOG.md",
    ):
        assert required in proc_text, f"PROC-Bead-Workflow.md missing {required!r}"

    assert _HISTORY_WORDS_RE.search(proc_text) is None

    index_text = (REPO_ROOT / "PROJECT_AGENTS.md").read_text(encoding="utf-8")
    assert ".agent/project/PROC-Bead-Workflow.md" in index_text


def test_spawn_prompt_injects_worker_protocol_once_without_old_duplicated_bullets(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    rc = cli.main(
        [
            "spawn",
            "coder",
            "bd-1",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "sample-proj",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    capsys.readouterr()
    call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt = call[call.index("--append-system-prompt") + 1]

    proto = load_worker_protocol()
    assert sys_prompt.count(proto) == 1
    assert load_lead_protocol() not in sys_prompt
    assert "TEAM_PROJECT=sample-proj" in sys_prompt
    assert "--project sample-proj" in sys_prompt

    for old_bullet in (
        "Herdr Runtime Environment (AUTHORITATIVE):",
        "ALWAYS use `team beads` for the Board",
        "Project Beads Protocol:",
        "ALWAYS pass `--project sample-proj` to `team beads create`",
        "Filter board queries with `team beads list --project sample-proj --all`",
        "Inspect or comment on beads with `team beads show <bead_id>`",
    ):
        assert old_bullet not in sys_prompt, f"Old duplicated bullet still present: {old_bullet!r}"


def test_lead_spawn_injects_lead_protocol_without_worker_git_ban(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    rc = cli.main(
        [
            "spawn",
            "orchestrator",
            "--as-lead",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "sample-proj",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    capsys.readouterr()
    call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt = call[call.index("--append-system-prompt") + 1]

    lead_proto = load_lead_protocol()
    assert sys_prompt.count(lead_proto) == 1
    assert load_worker_protocol() not in sys_prompt
    assert "TEAM_IS_LEAD=1" in sys_prompt
    assert "MUST NOT merge into `main`" not in sys_prompt
    assert "team merge" in sys_prompt
    assert "team clean" in sys_prompt


def test_spawn_prompt_injects_repo_proc_only_when_present_local_and_remote(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir: Path = env_setup["repo_dir"]

    # 1. Local repo WITHOUT .agent/project/PROC-Bead-Workflow.md
    rc_no_proc = cli.main(
        [
            "spawn",
            "coder",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--no-worktree",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_no_proc == 0
    capsys.readouterr()
    prompt_no_proc = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_no_proc = prompt_no_proc[prompt_no_proc.index("--append-system-prompt") + 1]
    assert "=== REPO BEAD WORKFLOW" not in sys_no_proc
    assert sys_no_proc.count(load_worker_protocol()) == 1

    # 2. Local repo WITH committed .agent/project/PROC-Bead-Workflow.md (in worktree)
    proc_file = repo_dir / ".agent" / "project" / "PROC-Bead-Workflow.md"
    proc_file.parent.mkdir(parents=True, exist_ok=True)
    proc_marker = "CUSTOM_REPO_PROC_VERIFICATION_RULE=check-local-proc"
    proc_file.write_text(f"# Custom Repo Workflow\n\n- {proc_marker}\n", encoding="utf-8")
    subprocess.run(["git", "add", ".agent/project/PROC-Bead-Workflow.md"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add repo proc"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )

    rc_with_proc = cli.main(
        [
            "spawn",
            "coder",
            "bd-1",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_with_proc == 0
    capsys.readouterr()
    prompt_with_proc = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_with_proc = prompt_with_proc[prompt_with_proc.index("--append-system-prompt") + 1]
    assert "=== REPO BEAD WORKFLOW (.agent/project/PROC-Bead-Workflow.md) ===" in sys_with_proc
    assert sys_with_proc.count(proc_marker) == 1
    assert sys_with_proc.count(load_worker_protocol()) == 1

    # 3. Remote machine WITH vs WITHOUT .agent/project/PROC-Bead-Workflow.md
    hc.machines = [{"id": "remote-core-1", "name": "remote-box", "state": "connected"}]
    remote_repo = "/srv/remote-repo"
    hc.existing_remote_dirs = {remote_repo}
    remote_marker = "REMOTE_REPO_PROC_GATE=make-check"
    serve_remote_proc = False

    def _exec_handler(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        del input_text
        if "--" in argv:
            inner = argv[argv.index("--") + 1 :]
            if inner == ["uname", "-s"]:
                return subprocess.CompletedProcess(argv, 0, stdout="Linux\n", stderr="")
            if len(inner) >= 2 and inner[0] == "test" and inner[1] == "-d":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if len(inner) >= 2 and inner[0] == "sh" and "PROC-Bead-Workflow.md" in " ".join(inner):
                stdout = f"# Remote Repo Workflow\n\n- {remote_marker}\n" if serve_remote_proc else ""
                return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hc.exec_handler = _exec_handler

    serve_remote_proc = False
    rc_rem_absent = cli.main(
        [
            "spawn",
            "coder",
            "--on",
            "remote-box",
            "--repo",
            remote_repo,
            "--no-worktree",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_absent == 0
    capsys.readouterr()
    call_rem_absent = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_rem_absent = call_rem_absent[call_rem_absent.index("--append-system-prompt") + 1]
    assert "=== REPO BEAD WORKFLOW" not in sys_rem_absent
    assert sys_rem_absent.count(load_worker_protocol()) == 1

    serve_remote_proc = True
    rc_rem_present = cli.main(
        [
            "spawn",
            "coder",
            "--on",
            "remote-box",
            "--repo",
            remote_repo,
            "--no-worktree",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_present == 0
    capsys.readouterr()
    call_rem_present = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_rem_present = call_rem_present[call_rem_present.index("--append-system-prompt") + 1]
    assert "=== REPO BEAD WORKFLOW (.agent/project/PROC-Bead-Workflow.md) ===" in sys_rem_present
    assert sys_rem_present.count(remote_marker) == 1
    assert sys_rem_present.count(load_worker_protocol()) == 1

    # Also verify assign --spawn-if-missing injects both WORKER-PROTOCOL and repo PROC
    other_repo = env_setup["tmp_path"] / "other_repo"
    _init_git_repo(other_repo)
    other_proc = other_repo / ".agent" / "project" / "PROC-Bead-Workflow.md"
    other_proc.parent.mkdir(parents=True, exist_ok=True)
    other_proc.write_text("# Other Repo\n\n- OTHER_PROC_TOKEN=yes\n", encoding="utf-8")
    subprocess.run(["git", "add", ".agent/project/PROC-Bead-Workflow.md"], cwd=other_repo, check=True)
    subprocess.run(["git", "commit", "-m", "add other proc"], cwd=other_repo, check=True, capture_output=True)

    rc_assign = cli.main(
        [
            "assign",
            "coder",
            "bd-2",
            "--repo",
            str(other_repo),
            "--spawn-if-missing",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_assign == 0
    out_assign = json.loads(capsys.readouterr().out)
    assert out_assign["spawned"] is True
    call_assign = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_assign = call_assign[call_assign.index("--append-system-prompt") + 1]
    assert "OTHER_PROC_TOKEN=yes" in sys_assign
    assert sys_assign.count(load_worker_protocol()) == 1


def test_worker_protocol_ships_in_wheel(tmp_path: Path) -> None:
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        pytest.skip("uv executable not found on PATH; skipping wheel packaging test")
    out_dir = tmp_path / "dist"
    proc = subprocess.run(
        [uv_bin, "build", "--wheel", "--offline", "--out-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, f"uv build --wheel failed:\n{proc.stdout}\n{proc.stderr}"
    wheels = list(out_dir.glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
        for target, src_path in (
            ("herdr_team/protocol/WORKER-PROTOCOL.md", worker_protocol_path()),
            ("herdr_team/protocol/LEAD-PROTOCOL.md", lead_protocol_path()),
        ):
            assert target in names, f"{target} missing from wheel"
            assert zf.read(target) == src_path.read_bytes()
