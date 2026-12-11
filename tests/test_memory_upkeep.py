"""Tests for `team complete --role-memory`, weekly Shepherd memory upkeep, auto-promotion, and .agent/project/ scan."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team._memory_upkeep import find_historical_lines_in_markdown, promote_project_knowledge
from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT
from herdr_team.commands.complete import complete_bead
from herdr_team.config import TeamConfig
from herdr_team.hub.scheduler import run_automation_now
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.identity import discover_identity_context
from herdr_team.protocol import load_worker_protocol
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "memory-upkeep-test-token"
CORE_ID = "33333333333333333333333333333333"
CORE_LOCAL = f"core:{CORE_ID}"


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HERDR_TEAM_CONFIG", raising=False)
    monkeypatch.setattr("herdr_team.shepherd_copilot._try_copilot_llm_json", lambda *a, **kw: None)


class _FakeBd:
    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = dict(issues or {})
        self.comments: list[tuple[str, str]] = []
        self.closed: list[tuple[str, str | None]] = []

    def get_issue(self, issue_id: str, **_: Any) -> dict[str, Any]:
        return dict(self.issues[issue_id])

    def list_issues(self, **_: Any) -> list[dict[str, Any]]:
        return [dict(v) for v in self.issues.values()]

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        return [dict(v) for v in self.issues.values() if v.get("status") == "open"]

    def add_comment(self, issue_id: str, text: str) -> None:
        self.comments.append((issue_id, text))

    def add_label(self, issue_id: str, label: str) -> None:
        lbls = list(self.issues[issue_id].get("labels") or [])
        if label not in lbls:
            lbls.append(label)
        self.issues[issue_id]["labels"] = lbls

    def remove_label(self, issue_id: str, label: str) -> None:
        lbls = [x for x in (self.issues[issue_id].get("labels") or []) if x != label]
        self.issues[issue_id]["labels"] = lbls

    def close_issue(self, issue_id: str, reason: str | None = None) -> dict[str, Any]:
        self.closed.append((issue_id, reason))
        self.issues[issue_id]["status"] = "closed"
        return dict(self.issues[issue_id])


def _init_git_repo(repo_dir: Path, *, branch: str = "main") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", branch], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "PROJECT_AGENTS.md").write_text(
        "# Project Index\n\n| Document | Purpose |\n| --- | --- |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "PROJECT_AGENTS.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_complete_role_memory_file_stdin_budget_and_protocol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proto = load_worker_protocol()
    assert "--role-memory <file|->" in proto
    assert "beyond this project" in proto
    assert "correct or remove" in proto

    tok = tmp_path / "hub-token"
    tok.write_text(HUB_TOKEN, encoding="utf-8")
    cfg = TeamConfig(hub_url="http://testserver", hub_token_file=str(tok), db_path=str(tmp_path / "c.db"))
    bd = _FakeBd(
        {
            "bd-rm-1": {"id": "bd-rm-1", "title": "Task 1", "status": "in_progress", "assignee": "coder", "labels": []},
            "bd-rm-2": {"id": "bd-rm-2", "title": "Task 2", "status": "in_progress", "assignee": "coder", "labels": []},
            "bd-rm-3": {"id": "bd-rm-3", "title": "Task 3", "status": "in_progress", "assignee": "coder", "labels": []},
        }
    )
    hc_runner = RealisticHcRunner(core_id=CORE_ID)
    id_ctx = discover_identity_context(hc_runner=hc_runner)
    app = create_app(
        db_path=tmp_path / "c.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc_runner.hub_runner,
        hub_machine=CORE_LOCAL,
        identity_context=id_ctx,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    transport = SyncASGITransport(app)
    try:
        store.upsert_agent_state("coder", scope="global", memory_md="Old wrong rule.")
        mem_file = tmp_path / "coder-mem.md"
        mem_file.write_text("Always check boundary lengths.\n", encoding="utf-8")

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # 1. File rewrite via CLI `--role-memory <file>`
            rc = cli.main(
                [
                    "complete",
                    "bd-rm-1",
                    "--outcome",
                    "review",
                    "--note",
                    "Done 1",
                    "--role-memory",
                    str(mem_file),
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc_runner,
            )
            assert rc == 0
            out1 = json.loads(capsys.readouterr().out)
            assert out1["role_memory"]["memory_md"] == "Always check boundary lengths.\n"
            assert store.get_agent_state("coder")["memory_md"] == "Always check boundary lengths.\n"

            # 2. Stdin rewrite via `--role-memory -`
            monkeypatch.setattr("sys.stdin", io.StringIO("Prefer smallest concrete diff.\n"))
            rc2 = cli.main(
                [
                    "complete",
                    "bd-rm-2",
                    "--outcome",
                    "review",
                    "--note",
                    "Done 2",
                    "--role-memory",
                    "-",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc_runner,
            )
            assert rc2 == 0
            capsys.readouterr()
            assert store.get_agent_state("coder")["memory_md"] == "Prefer smallest concrete diff.\n"

            # 3. Over budget fails BEFORE mutating bead state
            with pytest.raises(cli.CliError) as exc_info:
                complete_bead(
                    bead_id="bd-rm-3",
                    hub_client=hub,
                    bd_client=bd,
                    hc_runner=hc_runner,
                    outcome="done",
                    verify_cmd="pytest -q",
                    verify_exit_code=0,
                    role_memory="X" * (ROLE_MEMORY_CHAR_LIMIT + 1),
                )
            assert exc_info.value.payload["error"] == "role_memory_too_large"
            assert bd.issues["bd-rm-3"]["status"] == "in_progress"
            assert store.get_agent_state("coder")["memory_md"] == "Prefer smallest concrete diff.\n"
    finally:
        store.close()


def test_weekly_shepherd_upkeep_stubbed_llm_diff_and_gated_apply_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_dir = tmp_path / "repo-alpha"
    _init_git_repo(repo_dir, branch="main")
    doc_path = repo_dir / ".agent" / "project" / "REF" / "REF-Sample.md"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(
        "# Sample Reference\n\n"
        "- Always validate tokens cleanly (2026-11-30).\n"
        "- Previously we used polling; now use SSE.\n"
        '- Rule: Never include "previously" or dates in rules.\n'
        "```bash\n# 2026-11-30 previously used old-cmd\n```\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", ".agent/project/REF/REF-Sample.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add sample doc"], cwd=repo_dir, check=True, capture_output=True)

    app = create_app(
        db_path=tmp_path / "upkeep.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    transport = SyncASGITransport(app)

    store.upsert_agent_state(
        "coder",
        scope="global",
        memory_md=(
            "- Check edge cases before commit.\n"
            "- Check edge cases before commit.\n"
            "- Used to push straight to main (2026-11-22).\n"
            "- For repo-alpha: always run make check-alpha.\n"
        ),
    )
    store.upsert_agent_state(
        "reviewer",
        scope="global",
        memory_md="- Verify test coverage on every diff.\n- Previously checked old lint.\n",
    )

    llm_prompts: list[str] = []

    def stub_llm(prompt: str, **_: Any) -> dict[str, Any]:
        llm_prompts.append(prompt)
        if "agent 'coder'" in prompt:
            return {
                "rewritten_md": "- Check edge cases before commit.\n",
                "summary": "Merged duplicate, removed dated contradiction, moved repo-alpha check",
                "removed_lines": ["- Used to push straight to main (2026-11-22)."],
                "project_promotions": [
                    {
                        "repo": str(repo_dir),
                        "target_path": ".agent/project/REF/REF-Alpha-Checks.md",
                        "section": "Verification",
                        "content": "- Always run `make check-alpha` before review.",
                        "summary": "promote alpha verification rule",
                    }
                ],
            }
        if "agent 'reviewer'" in prompt:
            return {
                "rewritten_md": "- Verify test coverage on every diff.\n",
                "summary": "Removed historical phrasing",
                "removed_lines": ["- Previously checked old lint."],
                "project_promotions": [],
            }
        return {
            "rewrites": [
                {"line_number": 3, "proposed_line": "- Always validate tokens cleanly."},
                {"line_number": 4, "proposed_line": "- Use SSE for live updates."},
            ]
        }

    monkeypatch.setattr("herdr_team.shepherd_copilot._try_copilot_llm_json", stub_llm)

    try:
        # 1. Schedule weekly Shepherd memory upkeep automation reusing t7i.15 scheduling
        auto = store.create_automation(
            name="Weekly Memory Upkeep",
            agent="shepherd",
            repo=str(repo_dir),
            prompt="Tighten role memories and .agent/project/ docs",
            schedule_kind="weekly",
            schedule_spec="sun@18:00",
            timezone="UTC",
            target_mode="shepherd_memory_upkeep",
            project="alpha",
        )
        assert auto["target_mode"] == "shepherd_memory_upkeep"
        ar = run_automation_now(store, auto)
        assert ar["status"] == "succeeded"
        assert len(llm_prompts) == 3

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            props = hub.list_copilot_proposals(kind="memory_upkeep", status="pending")
            assert len(props) == 1
            prop = props[0]
            payload = prop["payload"]

            # No automatic apply happened before operator clicks Apply!
            assert "Used to push straight to main" in store.get_agent_state("coder")["memory_md"]
            assert "Previously checked old lint" in store.get_agent_state("reviewer")["memory_md"]
            assert not (repo_dir / ".agent" / "project" / "REF" / "REF-Alpha-Checks.md").exists()
            assert "(2026-11-30)" in doc_path.read_text(encoding="utf-8")

            # Verify diffs and non-false-positive scanning of quoted/fenced lines
            roles_by_agent = {r["agent"]: r for r in payload["roles"]}
            assert set(roles_by_agent) == {"coder", "reviewer"}
            assert "-- Used to push straight to main" in roles_by_agent["coder"]["diff"]
            assert len(payload["doc_rewrites"]) == 1
            doc_entry = payload["doc_rewrites"][0]
            assert [f["line_number"] for f in doc_entry["findings"]] == [3, 4]
            assert "--- a/.agent/project/REF/REF-Sample.md" in doc_entry["diff"]

            # 2. Skip reviewer -> keeps reviewer memory untouched and proposal pending
            skip_res = hub.act_memory_upkeep_item(
                prop["id"],
                item_type="role",
                key="reviewer",
                action="skip",
            )
            assert skip_res["item"]["status"] == "skipped"
            assert skip_res["proposal"]["status"] == "pending"
            assert "Previously checked old lint" in store.get_agent_state("reviewer")["memory_md"]

            # 3. Apply coder -> rewrites coder role memory AND auto-promotes to .agent/project/ with git commit + index
            apply_coder = hub.act_memory_upkeep_item(
                prop["id"],
                item_type="role",
                key="coder",
                action="apply",
            )
            assert apply_coder["item"]["status"] == "applied"
            assert apply_coder["proposal"]["status"] == "pending"
            assert store.get_agent_state("coder")["memory_md"] == "- Check edge cases before commit."
            promo_res = apply_coder["item"]["promotion_results"][0]
            assert promo_res["status"] == "committed"
            promoted_file = repo_dir / ".agent" / "project" / "REF" / "REF-Alpha-Checks.md"
            assert promoted_file.is_file()
            assert "make check-alpha" in promoted_file.read_text(encoding="utf-8")
            assert "REF-Alpha-Checks.md" in (repo_dir / "PROJECT_AGENTS.md").read_text(encoding="utf-8")
            last_msg = subprocess.run(
                ["git", "log", "-1", "--pretty=%s"],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            assert last_msg.startswith("docs(agent):")

            # 4. Apply doc rewrite -> updates .agent/project/REF/REF-Sample.md and finalizes proposal to approved
            apply_doc = hub.act_memory_upkeep_item(
                prop["id"],
                item_type="doc",
                key=doc_entry["id"],
                action="apply",
            )
            assert apply_doc["item"]["status"] == "applied"
            assert apply_doc["proposal"]["status"] == "approved"
            updated_doc = doc_path.read_text(encoding="utf-8")
            assert "(2026-11-30)" not in updated_doc
            assert "Use SSE for live updates." in updated_doc
            assert 'Rule: Never include "previously" or dates in rules.' in updated_doc
    finally:
        store.close()


def test_deterministic_upkeep_cli_and_promotion_holdback_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_dir = tmp_path / "repo-guards"
    _init_git_repo(repo_dir, branch="main")

    # 1. Path outside .agent/project/ rejected
    bad_path = promote_project_knowledge({"repo": str(repo_dir), "target_path": "README.md", "content": "nope"})
    assert bad_path["status"] == "held"

    # 2. Feature branch held
    subprocess.run(["git", "checkout", "-b", "bead/feature-1"], cwd=repo_dir, check=True, capture_output=True)
    feat_res = promote_project_knowledge(
        {
            "repo": str(repo_dir),
            "target_path": ".agent/project/REF/REF-Rule.md",
            "content": "- rule",
        }
    )
    assert feat_res["status"] == "held"
    assert feat_res["reason"] == "not_on_integration_branch"

    # 3. Dirty tree on main held
    subprocess.run(["git", "checkout", "main"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "dirty.txt").write_text("uncommitted", encoding="utf-8")
    dirty_res = promote_project_knowledge(
        {
            "repo": str(repo_dir),
            "target_path": ".agent/project/REF/REF-Rule.md",
            "content": "- rule",
        }
    )
    assert dirty_res["status"] == "held"
    assert dirty_res["reason"] == "dirty_working_tree"
    (repo_dir / "dirty.txt").unlink()

    # 4. Existing section contradiction holdback creates pending proposal
    doc = repo_dir / ".agent" / "project" / "REF" / "REF-Existing.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# Existing\n\n## Rules\n\n- Old rule.\n- Changed on 2026-11-30.\n", encoding="utf-8")
    subprocess.run(["git", "add", ".agent/project/REF/REF-Existing.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add existing"], cwd=repo_dir, check=True, capture_output=True)

    tok = tmp_path / "hub-token"
    tok.write_text(HUB_TOKEN, encoding="utf-8")
    cfg = TeamConfig(hub_url="http://testserver", hub_token_file=str(tok), db_path=str(tmp_path / "g.db"))
    app = create_app(
        db_path=tmp_path / "g.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    transport = SyncASGITransport(app)
    try:
        contra_res = promote_project_knowledge(
            {
                "repo": str(repo_dir),
                "target_path": ".agent/project/REF/REF-Existing.md",
                "section": "Rules",
                "content": "- Replacement rule.",
            },
            store=store,
            project="demo",
        )
        assert contra_res["status"] == "held"
        assert contra_res["reason"] == "contradiction_or_existing_section"
        assert len(store.list_copilot_proposals(kind="context_rule", status="pending")) == 1

        # 5. Deterministic CLI `team shepherd memory-upkeep --no-llm`
        store.upsert_agent_state(
            "coder",
            scope="global",
            memory_md="- Duplicate line\n- Duplicate line\n- Git push to main.\n- Previously used v1.\n",
        )
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            rc = cli.main(
                ["shepherd", "memory-upkeep", "--repo", str(repo_dir), "--no-llm", "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["status"] == "proposed"
            assert out["proposal"]["kind"] == "memory_upkeep"
            coder_entry = out["roles"][0]
            assert coder_entry["proposed_md"] == "- Duplicate line"
            assert len(out["doc_rewrites"]) == 1

            rc_list = cli.main(
                ["shepherd", "proposals", "--kind", "memory_upkeep", "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_list == 0
            listed = json.loads(capsys.readouterr().out)
            assert len(listed) == 1
    finally:
        store.close()


def test_find_historical_lines_ignores_report_slugs_and_fenced_code() -> None:
    sample = (
        "- Reports live under `.project/Reports/review-2026-11-30/`.\n"
        "- Decision recorded (2026-11-30).\n"
        "- This was changed from old behavior.\n"
        "```\n"
        "- previously inside code fence 2026-11-30\n"
        "```\n"
    )
    hits = find_historical_lines_in_markdown(sample)
    assert [h["line_number"] for h in hits] == [2, 3]
