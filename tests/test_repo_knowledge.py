"""Tests for `--repo-knowledge` auto-promotion, git safety, and Inbox proposal hold-back."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig, load_config
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import (
    AGENTS_DIR,
    HUB_TOKEN,
    TEAMS_DIR,
    FakeBeadsClient,
    _init_git_repo,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}"
    return proc.stdout.strip()


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True, text=True)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _git(repo, "branch", "-M", "main")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    return repo, bare


def _make_hub(tmp_path: Path, bd: FakeBeadsClient):
    db_path = tmp_path / "hub.db"
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="local",
        bd_client=bd,
        agents_dir=AGENTS_DIR,
        teams_dir=TEAMS_DIR,
        hc_runner=lambda _args: {"machines": [], "terminals": []},
        hc_sender=lambda _t, _m: {"ok": True},
        team_cli_runner=lambda _args: {"ok": True},
        start_scheduler=False,
    )
    return HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))


def _make_run_for_repo(hub: HubClient, bd: FakeBeadsClient, repo: Path, bead_id: str) -> dict[str, Any]:
    bd.issues[bead_id] = {
        "id": bead_id,
        "title": f"Task {bead_id}",
        "status": "in_progress",
        "labels": ["project:alpha", "agent:coder"],
        "comments": [],
    }
    run = hub.create_run_intent(
        bead_id=bead_id,
        agent="coder",
        machine="local",
        project="alpha",
        repo=str(repo),
        base_branch="main",
        terminal="t1",
        lead_addr="human",
        is_temp=True,
    )
    hub.update_run(run["id"], status="running")
    return run


def test_clean_add_new_doc_commits_with_project_agents_index_and_never_pushes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, bare = _init_repo_with_bare_remote(tmp_path)
    (repo / "PROJECT_AGENTS.md").write_text(
        "# Project Instructions\n\n## Reference Documents (Project)\n\n| Document | Purpose |\n| --- | --- |\n",
        encoding="utf-8",
    )
    _git(repo, "add", "PROJECT_AGENTS.md")
    _git(repo, "commit", "-m", "chore: seed index")
    _git(repo, "push", "origin", "main")
    remote_head_before = _git(bare, "rev-parse", "refs/heads/main")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-1")
        rk_file = tmp_path / "knowledge.md"
        rk_file.write_text(
            "---\n"
            "path: .agent/project/REF/REF-Cache-Rules.md\n"
            "summary: document cache ttl invariant\n"
            "purpose: Cache TTL and invalidation rules\n"
            "---\n"
            "# Cache Rules\n\n"
            "- Cache entries expire after 60 seconds.\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("HERDR_TEAM_CONFIG", str(tmp_path / "missing.toml"))
        rc = cli.main(
            [
                "complete",
                "bd-rk-1",
                "--outcome",
                "review",
                "--repo-knowledge",
                str(rk_file),
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        rk = out["repo_knowledge"]
        assert rk["status"] == "committed"
        assert rk["path"] == ".agent/project/REF/REF-Cache-Rules.md"
        assert rk["index_updated"] is True
        assert rk["commit_message"] == "docs(agent): document cache ttl invariant [bd-rk-1]"

        head_msg = _git(repo, "log", "-1", "--pretty=%s")
        assert head_msg == "docs(agent): document cache ttl invariant [bd-rk-1]"
        committed_files = sorted(_git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines())
        assert committed_files == [
            ".agent/project/REF/REF-Cache-Rules.md",
            "PROJECT_AGENTS.md",
        ]
        index_text = (repo / "PROJECT_AGENTS.md").read_text(encoding="utf-8")
        assert "| `REF-Cache-Rules.md` | Cache TTL and invalidation rules |" in index_text
        assert _git(repo, "status", "--porcelain") == ""
        assert _git(bare, "rev-parse", "refs/heads/main") == remote_head_before


def test_clean_add_rewrites_section_in_place_without_appending_or_duplicating_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    doc_rel = Path(".agent/project/REF/REF-Cache-Rules.md")
    (repo / doc_rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / doc_rel).write_text(
        "# Cache Rules\n\n## TTL\n\n- Cache entries expire after 60 seconds.\n\n## Eviction\n\n- Use LRU eviction.\n",
        encoding="utf-8",
    )
    (repo / "PROJECT_AGENTS.md").write_text(
        "# Project Instructions\n\n## Reference Documents (Project)\n\n"
        "| Document | Purpose |\n| --- | --- |\n"
        "| `REF-Cache-Rules.md` | Cache rules |\n",
        encoding="utf-8",
    )
    _git(repo, "add", str(doc_rel), "PROJECT_AGENTS.md")
    _git(repo, "commit", "-m", "chore: seed doc")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-2")
        stdin_md = (
            "---\n"
            "path: .agent/project/REF/REF-Cache-Rules.md\n"
            "section: TTL\n"
            "summary: add jitter rule to TTL\n"
            "---\n"
            "- Cache entries expire after 60 seconds.\n"
            "- Add 10% jitter to avoid stampedes.\n"
        )
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin_md))
        rc = cli.main(
            ["complete", "bd-rk-2", "--outcome", "review", "--repo-knowledge", "-", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["repo_knowledge"]["status"] == "committed"
        assert out["repo_knowledge"]["index_updated"] is False

        committed_files = sorted(_git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines())
        assert committed_files == [".agent/project/REF/REF-Cache-Rules.md"]
        updated_doc = (repo / doc_rel).read_text(encoding="utf-8")
        assert updated_doc.count("## TTL") == 1
        assert updated_doc.index("- Add 10% jitter to avoid stampedes.") < updated_doc.index("## Eviction")
        assert "- Use LRU eviction." in updated_doc


def test_contradiction_holds_proposal_on_bead_and_inbox_apply_commits(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    doc_rel = Path(".agent/project/REF/REF-Cache-Rules.md")
    (repo / doc_rel).parent.mkdir(parents=True, exist_ok=True)
    original_text = "# Cache Rules\n\n## TTL\n\n- Cache entries expire after 60 seconds.\n"
    (repo / doc_rel).write_text(original_text, encoding="utf-8")
    _git(repo, "add", str(doc_rel))
    _git(repo, "commit", "-m", "chore: seed doc")
    head_before = _git(repo, "rev-parse", "HEAD")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-3")
        rk_file = tmp_path / "contradiction.md"
        rk_file.write_text(
            "---\n"
            "path: .agent/project/REF/REF-Cache-Rules.md\n"
            "section: TTL\n"
            "summary: change cache ttl to 120s\n"
            "---\n"
            "- Cache entries expire after 120 seconds.\n",
            encoding="utf-8",
        )
        rc = cli.main(
            ["complete", "bd-rk-3", "--outcome", "review", "--repo-knowledge", str(rk_file), "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        rk = out["repo_knowledge"]
        assert rk["status"] == "held"
        assert rk["reason"] == "contradiction"
        assert rk["contradiction"] is True
        assert "- Cache entries expire after 60 seconds." in rk["removed_lines"]

        # Repo was NOT modified or committed
        assert _git(repo, "rev-parse", "HEAD") == head_before
        assert (repo / doc_rel).read_text(encoding="utf-8") == original_text

        # Bead comment and pending proposal recorded
        issue = bd.get_issue("bd-rk-3", include_comments=True)
        assert any("contradiction" in str(c).lower() for c in issue["comments"])
        props = hub.list_copilot_proposals(kind="repo_knowledge", bead_id="bd-rk-3", status="pending")
        assert len(props) == 1
        prop_id = props[0]["id"]
        assert props[0]["payload"]["reason"] == "contradiction"

        # Operator clicks Apply in Inbox -> commits to repo
        applied = hub.approve_copilot_proposal(prop_id)
        assert applied["proposal"]["status"] == "approved"
        assert applied["executed"]["status"] == "committed"
        assert _git(repo, "rev-parse", "HEAD") != head_before
        assert _git(repo, "log", "-1", "--pretty=%s") == "docs(agent): change cache ttl to 120s [bd-rk-3]"
        assert "- Cache entries expire after 120 seconds." in (repo / doc_rel).read_text(encoding="utf-8")
        assert "- Cache entries expire after 60 seconds." not in (repo / doc_rel).read_text(encoding="utf-8")


def test_dirty_tree_holds_proposal_blocks_early_apply_and_reject_leaves_repo_clean(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    (repo / "README.md").write_text("# Dirty readme\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("do not commit me\n", encoding="utf-8")
    head_before = _git(repo, "rev-parse", "HEAD")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-4")
        rk_file = tmp_path / "dirty_add.md"
        rk_file.write_text(
            "---\n"
            "path: .agent/project/PROC-Deploy.md\n"
            "summary: add deploy checklist\n"
            "---\n"
            "# Deploy Checklist\n\n- Run tests first.\n",
            encoding="utf-8",
        )
        rc = cli.main(
            ["complete", "bd-rk-4", "--outcome", "review", "--repo-knowledge", str(rk_file), "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        rk = out["repo_knowledge"]
        assert rk["status"] == "held"
        assert rk["reason"] == "dirty_tree"
        assert _git(repo, "rev-parse", "HEAD") == head_before
        assert not (repo / ".agent/project/PROC-Deploy.md").exists()

        props = hub.list_copilot_proposals(kind="repo_knowledge", bead_id="bd-rk-4", status="pending")
        assert len(props) == 1
        prop_id = props[0]["id"]

        # Apply fails while repo is still dirty and keeps proposal pending
        with pytest.raises(HubError) as exc_info:
            hub.approve_copilot_proposal(prop_id)
        assert exc_info.value.status_code == 502
        still_pending = hub.list_copilot_proposals(kind="repo_knowledge", bead_id="bd-rk-4", status="pending")
        assert len(still_pending) == 1

        # Reject closes proposal without touching repo
        rej = hub.reject_copilot_proposal(prop_id, status="rejected")
        assert rej["proposal"]["status"] == "rejected"
        assert _git(repo, "rev-parse", "HEAD") == head_before
        assert not (repo / ".agent/project/PROC-Deploy.md").exists()


def test_wrong_branch_held_and_configured_integration_branch_commits(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    _git(repo, "checkout", "-b", "feature/wip")
    head_feature = _git(repo, "rev-parse", "HEAD")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-5")
        rk_file = tmp_path / "branch_add.md"
        rk_file.write_text(
            "---\n"
            "path: .agent/project/STD/STD-Lint.md\n"
            "summary: add lint standard\n"
            "---\n"
            "# Lint Standard\n\n- Run ruff check.\n",
            encoding="utf-8",
        )
        rc = cli.main(
            ["complete", "bd-rk-5", "--outcome", "review", "--repo-knowledge", str(rk_file), "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["repo_knowledge"]["status"] == "held"
        assert out["repo_knowledge"]["reason"] == "wrong_branch"
        assert _git(repo, "rev-parse", "HEAD") == head_feature

        # Configure repo's integration branch to feature/wip via hub settings and Apply
        hub.update_settings(repo_main_branches={str(repo): "feature/wip"})
        props = hub.list_copilot_proposals(kind="repo_knowledge", bead_id="bd-rk-5", status="pending")
        assert len(props) == 1
        applied = hub.approve_copilot_proposal(props[0]["id"])
        assert applied["executed"]["status"] == "committed"
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature/wip"
        assert _git(repo, "log", "-1", "--pretty=%s") == "docs(agent): add lint standard [bd-rk-5]"


@pytest.mark.parametrize(
    "bad_path",
    [
        "README.md",
        "src/herdr_team/evil.md",
        "../outside.md",
        ".agent/project/../../outside.md",
        ".agent/other/notes.md",
        "/tmp/abs.md",
        ".agent/project/",
        "",
    ],
)
def test_path_outside_agent_project_is_rejected_without_mutating_bead(
    tmp_path: Path,
    bad_path: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-bad")
        rk_file = tmp_path / "bad.md"
        rk_file.write_text(
            f"---\npath: {json.dumps(bad_path)}\n---\n# Bad\n\n- Should fail.\n",
            encoding="utf-8",
        )
        rc = cli.main(
            ["complete", "bd-rk-bad", "--outcome", "review", "--repo-knowledge", str(rk_file), "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 2
        err_payload = json.loads(capsys.readouterr().out)
        assert err_payload["error"] == "invalid_repo_knowledge_path"
        issue = bd.get_issue("bd-rk-bad")
        assert "stage:review" not in (issue.get("labels") or [])


def test_config_cli_persists_repo_main_branches(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.toml"
    rc = cli.main(
        [
            "config",
            "set",
            "--repo-main-branch",
            "/tmp/my-repo=integration/v2",
            "--json",
        ],
        config_path=cfg_path,
    )
    assert rc == 0
    capsys.readouterr()
    loaded = load_config(cfg_path, apply_env=False)
    assert loaded.repo_main_branches == {"/tmp/my-repo": "integration/v2"}


def test_symlink_escape_inside_agent_project_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    (repo / ".agent" / "project").mkdir(parents=True, exist_ok=True)
    (repo / ".agent" / "project" / "link.md").symlink_to(outside)
    _git(repo, "add", ".agent/project/link.md")
    _git(repo, "commit", "-m", "chore: add symlink")

    bd = FakeBeadsClient()
    cfg = TeamConfig()
    with _make_hub(tmp_path, bd) as hub:
        _make_run_for_repo(hub, bd, repo, "bd-rk-sym")
        rk_file = tmp_path / "sym.md"
        rk_file.write_text(
            "---\npath: .agent/project/link.md\n---\n# Overwrite\n\n- Evil.\n",
            encoding="utf-8",
        )
        rc = cli.main(
            ["complete", "bd-rk-sym", "--outcome", "review", "--repo-knowledge", str(rk_file), "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        assert rc != 0
        capsys.readouterr()
        assert outside.read_text(encoding="utf-8") == "# Secret\n"


def test_remote_target_machine_commits_via_hc_exec(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = _init_repo_with_bare_remote(tmp_path)
    core_remote = "core:" + ("2" * 32)

    hc_exec_calls: list[list[str]] = []

    def fake_cmd_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        # Translate `hc exec --on dev-box [--cwd CWD] -- <cmd...>` into local execution on temp repo
        assert argv[:2] == ["hc", "exec"]
        hc_exec_calls.append(list(argv))
        idx = argv.index("--")
        sub_cwd = cwd
        if "--cwd" in argv[:idx]:
            sub_cwd = argv[argv.index("--cwd") + 1]
        inner_cmd = argv[idx + 1 :]
        return subprocess.run(
            inner_cmd,
            cwd=sub_cwd,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )

    bd = FakeBeadsClient()
    bd.issues["bd-rk-rem"] = {
        "id": "bd-rk-rem",
        "title": "Remote task",
        "status": "in_progress",
        "labels": ["project:alpha", "agent:coder"],
        "comments": [],
    }

    def fake_hc_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if "server" in argv and "status" in argv:
            out = json.dumps({"core": {"id": "1" * 32, "name": "local"}})
        elif "machine" in argv:
            out = json.dumps({"machines": [{"id": "2" * 32, "name": "dev-box", "state": "connected"}]})
        else:
            out = '{"terminals": []}'
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    with _make_hub(tmp_path, bd) as hub:
        run = hub.create_run_intent(
            bead_id="bd-rk-rem",
            agent="coder",
            machine=core_remote,
            project="alpha",
            repo=str(repo),
            base_branch="main",
            terminal=f"{core_remote}/t1",
            lead_addr="human",
            is_temp=True,
        )
        hub.update_run(run["id"], status="running")

        from herdr_team.commands.complete import complete_bead

        res = complete_bead(
            bead_id="bd-rk-rem",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            repo_knowledge=(
                "---\n"
                "path: .agent/project/REF/REF-Remote.md\n"
                "summary: document remote rule\n"
                "---\n"
                "# Remote Rule\n\n"
                "- Executed on remote target machine.\n"
            ),
            hc_runner=fake_hc_runner,
            cmd_runner=fake_cmd_runner,
        )
        assert res["repo_knowledge"]["status"] == "committed"
        assert res["repo_knowledge"]["commit_message"] == "docs(agent): document remote rule [bd-rk-rem]"
        assert len(hc_exec_calls) >= 4
        assert (repo / ".agent/project/REF/REF-Remote.md").is_file()
        assert "REF-Remote.md" in (repo / "PROJECT_AGENTS.md").read_text(encoding="utf-8")
        capsys.readouterr()


def test_remote_repo_files_stream_payload_over_stdin_under_windows_argv_limit(tmp_path: Path) -> None:
    from herdr_team._repo_knowledge_git import read_repo_files, write_repo_files
    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER, WINDOWS_ARGV_LIMIT

    repo, _ = _init_repo_with_bare_remote(tmp_path)
    large_body = "# Large Doc\n\n" + ("- Invariant rule line.\n" * 2000)
    assert len(large_body) > WINDOWS_ARGV_LIMIT

    recorded: list[tuple[list[str], str | None]] = []

    def fake_cmd_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert argv[:4] == ["hc", "exec", "--on", "win-box"]
        assert "-i" in argv[: argv.index("--")]
        inner = argv[argv.index("--") + 1 :]
        assert inner[0] == "python3" and inner[1] == "-c" and inner[2] == _HC_SCRIPT_BOOTSTRAP
        assert len(" ".join(inner)) < WINDOWS_ARGV_LIMIT
        assert large_body not in " ".join(argv)
        assert input_text is not None and _HC_SCRIPT_MARKER in input_text
        recorded.append((list(argv), input_text))
        return subprocess.run(
            inner,
            cwd=cwd,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )

    files = {".agent/project/REF/REF-Large.md": large_body}
    write_repo_files(str(repo), files, machine="win-box", runner=fake_cmd_runner)
    assert (repo / ".agent/project/REF/REF-Large.md").read_text(encoding="utf-8") == large_body

    read_back = read_repo_files(
        str(repo),
        [".agent/project/REF/REF-Large.md", ".agent/project/REF/REF-Missing.md"],
        machine="win-box",
        runner=fake_cmd_runner,
    )
    assert read_back == {
        ".agent/project/REF/REF-Large.md": large_body,
        ".agent/project/REF/REF-Missing.md": None,
    }
    assert len(recorded) == 2
