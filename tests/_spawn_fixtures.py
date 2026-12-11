"""Shared test fixtures for spawn, rollback, teams, messaging, and cleanup suites."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / "agents"
TEAMS_DIR = REPO_ROOT / "teams"
HUB_TOKEN = "spawn-test-token-5678"


def _init_git_repo(repo_dir: Path) -> str:
    return copy_git_template(repo_dir)


class FakeBeadsClient:
    """In-memory Beads client simulating bd serve state transitions and failure hooks."""

    def __init__(self, initial_issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = {}
        for bid, data in (initial_issues or {}).items():
            self.issues[bid] = {
                "id": bid,
                "title": data.get("title", bid),
                "description": data.get("description", ""),
                "issue_type": data.get("issue_type", "task"),
                "priority": data.get("priority", 2),
                "status": data.get("status", "open"),
                "assignee": data.get("assignee"),
                "labels": list(data.get("labels") or []),
                "comments": list(data.get("comments") or []),
                "parent_id": data.get("parent_id"),
            }
        self._next_seq = 1
        self.fail_on_claim: bool = False
        self.release_calls: list[str] = []
        self.list_calls: list[dict[str, Any]] = []

    def list_issues(
        self,
        all_issues: bool = True,
        limit: int = 100,
        status: list[str] | str | None = None,
        issue_type: str | None = None,
        assignee: str | None = None,
        label: list[str] | str | None = None,
        **_: Any,
    ) -> list[dict[str, Any]]:
        self.list_calls.append(
            {
                "all_issues": all_issues,
                "limit": limit,
                "status": status,
                "issue_type": issue_type,
                "assignee": assignee,
                "label": label,
            }
        )
        req_labels = [label] if isinstance(label, str) else list(label or [])
        req_statuses = [status] if isinstance(status, str) else list(status or [])
        out: list[dict[str, Any]] = []
        for issue in self.issues.values():
            if not all_issues and issue.get("status") == "closed":
                continue
            if req_statuses and issue.get("status") not in req_statuses:
                continue
            if issue_type is not None and issue.get("issue_type") != issue_type:
                continue
            if assignee is not None and issue.get("assignee") != assignee:
                continue
            if req_labels and not all(lbl in (issue.get("labels") or []) for lbl in req_labels):
                continue
            out.append(dict(issue))
        return out

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        return [dict(issue) for issue in self.issues.values() if issue.get("status") == "open"]

    def get_issue(self, bead_id: str, include_comments: bool = True) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        res = dict(self.issues[bead_id])
        if not include_comments:
            res.pop("comments", None)
        return res

    def create_issue(
        self,
        title: str,
        issue_type: str = "task",
        description: str | None = None,
        priority: int | None = None,
        assignee: str | None = None,
        parent_id: str | None = None,
        labels: list[str] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        bid = f"bd-child-{self._next_seq}"
        self._next_seq += 1
        issue = {
            "id": bid,
            "title": title,
            "issue_type": issue_type,
            "priority": priority if priority is not None else 2,
            "description": description or "",
            "status": "open",
            "assignee": assignee,
            "labels": list(labels or []),
            "comments": [],
            "parent_id": parent_id,
        }
        self.issues[bid] = issue
        return dict(issue)

    def claim_issue(self, bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        if self.fail_on_claim:
            raise BeadsError(500, "simulated claim_issue failure", code="claim_failed")
        issue = self.issues[bead_id]
        issue["status"] = "in_progress"
        issue["assignee"] = assignee
        return dict(issue)

    def release_issue(
        self,
        bead_id: str,
        actor: str | None = None,
        expected_assignee: str | None = None,
        force: bool = False,
        **_: Any,
    ) -> dict[str, Any]:
        del actor
        issue = self.issues[bead_id]
        if not force and expected_assignee is not None and issue.get("assignee") != expected_assignee:
            raise BeadsError(
                409,
                f"Issue {bead_id} assignee is {issue.get('assignee')!r}, expected {expected_assignee!r}",
                code="conflict",
            )
        self.release_calls.append(bead_id)
        issue["status"] = "open"
        issue["assignee"] = None
        return dict(issue)

    def update_issue(self, bead_id: str, **patch_fields: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        for key in ("title", "description", "status", "assignee", "priority"):
            if key in patch_fields and patch_fields[key] is not None:
                issue[key] = patch_fields[key]
        for lbl in patch_fields.get("add_labels") or []:
            if lbl not in issue["labels"]:
                issue["labels"].append(lbl)
        for lbl in patch_fields.get("remove_labels") or []:
            issue["labels"] = [x for x in issue["labels"] if x != lbl]
        return dict(issue)

    def close_issue(self, bead_id: str, reason: str | None = None, **_: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        issue["status"] = "closed"
        if reason:
            issue["comments"].append(f"Closed: {reason}")
        return dict(issue)

    def reopen_issue(self, bead_id: str, reason: str | None = None, **_: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        issue["status"] = "open"
        if reason:
            issue["comments"].append(f"Reopened: {reason}")
        return dict(issue)

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        entry = f"[{author}] {text}" if author else text
        self.issues[bead_id]["comments"].append(entry)
        return {"bead_id": bead_id, "author": author or "team-cli", "text": text}

    def add_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        labels = self.issues[bead_id]["labels"]
        if label not in labels:
            labels.append(label)
        return dict(self.issues[bead_id])

    def remove_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        labels = self.issues[bead_id]["labels"]
        self.issues[bead_id]["labels"] = [x for x in labels if x != label]
        return dict(self.issues[bead_id])

    def get_context(self) -> dict[str, Any]:
        return {"project_id": "proj-test", "bead_count": len(self.issues)}


class FailingBeadsClient:
    """Beads stub that fails loudly if ANY method is called (asserts zero bd calls)."""

    def __getattr__(self, name: str) -> Any:
        def _fail(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(f"Unexpected bd_client.{name} call: args={args}, kwargs={kwargs}")

        return _fail


# Shared realistic hc mock (re-exported as ScriptedHcRunner for sibling test modules).
ScriptedHcRunner = RealisticHcRunner


@pytest.fixture
def env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    base_commit = _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=4,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=TEAMS_DIR,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FakeBeadsClient(
        {
            "bd-1": {"title": "Implement feature X", "description": "Details for feature X"},
            "bd-2": {"title": "Second task", "description": "Details for second task"},
        }
    )
    hc = ScriptedHcRunner()

    try:
        yield {
            "tmp_path": tmp_path,
            "repo_dir": repo_dir,
            "base_commit": base_commit,
            "wt_root": wt_root,
            "cfg": cfg,
            "hub": hub,
            "bd": bd,
            "hc": hc,
            "app": app,
        }
    finally:
        hub.close()
        app.state.store.close()


@pytest.fixture
def shepherd_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setenv("HERDR_TEAM_CONFIG", str(cfg_path))

    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    hub_agents_dir = tmp_path / "hub-agents"
    hub_teams_dir = tmp_path / "hub-teams"
    repo_dir = tmp_path / "workspace"
    agents_dir.mkdir(parents=True, exist_ok=True)
    teams_dir.mkdir(parents=True, exist_ok=True)
    hub_agents_dir.mkdir(parents=True, exist_ok=True)
    hub_teams_dir.mkdir(parents=True, exist_ok=True)
    repo_dir.mkdir(parents=True, exist_ok=True)

    hub_tok = tmp_path / "hub-token"
    hub_tok.write_text(HUB_TOKEN, encoding="utf-8")

    cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://testserver",
        bd_token_file=str(tmp_path / "missing-bd-token"),
        hub_token_file=str(hub_tok),
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "worktrees"),
        default_repo=str(repo_dir),
        agents_dir=str(agents_dir),
        teams_dir=str(teams_dir),
        db_path=str(tmp_path / "hub.db"),
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=hub_agents_dir,
        teams_dir=hub_teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    raw_client = httpx.Client(
        base_url="http://testserver",
        transport=transport,
        headers={"Authorization": f"Bearer {HUB_TOKEN}"},
    )
    hc = RealisticHcRunner()

    try:
        yield {
            "tmp_path": tmp_path,
            "cfg_path": cfg_path,
            "cfg": cfg,
            "agents_dir": agents_dir,
            "teams_dir": teams_dir,
            "repo_dir": repo_dir,
            "hub": hub,
            "raw_client": raw_client,
            "hc": hc,
        }
    finally:
        raw_client.close()
        hub.close()
        app.state.store.close()


def _setup_team_launch_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "lead-one.md").write_text(
        "---\n"
        "slug: lead-one\n"
        "name: Lead One\n"
        "harness: claude\n"
        "model: opus\n"
        "thinking: medium\n"
        "role: Orchestrator\n"
        "---\n\nLead instructions.\n",
        encoding="utf-8",
    )
    (agents_dir / "worker-one.md").write_text(
        "---\n"
        "slug: worker-one\n"
        "name: Worker One\n"
        "harness: claude\n"
        "model: sonnet\n"
        "thinking: medium\n"
        "role: Implementer\n"
        "---\n\nWorker one instructions.\n",
        encoding="utf-8",
    )
    (agents_dir / "worker-two.md").write_text(
        "---\n"
        "slug: worker-two\n"
        "name: Worker Two\n"
        "harness: claude\n"
        "model: haiku\n"
        "role: Reviewer\n"
        "---\n\nWorker two instructions.\n",
        encoding="utf-8",
    )

    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    (teams_dir / "squad.yaml").write_text(
        "slug: squad\n"
        "name: Squad\n"
        "project: proj-alpha\n"
        "launch_mode: team\n"
        "lead: lead-one\n"
        "default_machine: local\n"
        "members:\n"
        "  - agent: lead-one\n"
        "    role: Orchestrator\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
        "  - agent: worker-one\n"
        "    role: Implementer\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
        "  - agent: worker-two\n"
        "    role: Reviewer\n"
        "    count: 1\n"
        "    auto_spawn: true\n",
        encoding="utf-8",
    )
    (teams_dir / "swarm.yaml").write_text(
        "slug: swarm\n"
        "name: Swarm\n"
        "project: proj-alpha\n"
        "launch_mode: fanout\n"
        "default_machine: local\n"
        "members:\n"
        "  - agent: worker-one\n"
        "    role: Implementer\n"
        "    count: 2\n"
        "    auto_spawn: true\n"
        "  - agent: worker-two\n"
        "    role: Reviewer\n"
        "    count: 1\n"
        "    auto_spawn: true\n",
        encoding="utf-8",
    )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(agents_dir),
        teams_dir=str(teams_dir),
        max_concurrent_runs=8,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient(
        {
            "bd-1": {"title": "Parent Epic", "description": "Deliver feature", "labels": ["project:proj-alpha"]},
            "bd-2": {"title": "Floor Task", "description": "Lead coordinates", "labels": ["project:proj-alpha"]},
        }
    )
    hc = ScriptedHcRunner()
    return {
        "tmp_path": tmp_path,
        "repo_dir": repo_dir,
        "agents_dir": agents_dir,
        "teams_dir": teams_dir,
        "cfg": cfg,
        "hub": hub,
        "bd": bd,
        "hc": hc,
        "app": app,
    }


def _sync_live_terminals_from_runs(env: dict[str, Any]) -> None:
    """Populate realistic hc terminals for all currently running persistent runs."""
    terms: list[dict[str, Any]] = []
    for run in env["hub"].list_runs(status="running", limit=100):
        addr = str(run.get("terminal") or "")
        bare = addr.split("/", 1)[1] if "/" in addr else addr
        labels = {
            "team.run": run["id"],
            "team.agent": run["agent"],
            "team.project": run.get("project", ""),
            "team.persistent": "1",
        }
        if not run.get("lead_addr"):
            labels["team.lead"] = "1"
        else:
            labels["team.parent"] = run["lead_addr"]
        if run.get("harness"):
            labels["team.harness"] = run["harness"]
        if run.get("model"):
            labels["team.model"] = run["model"]
        if run.get("thinking"):
            labels["team.thinking"] = run["thinking"]
        if run.get("bypass_permissions") is not None:
            labels["team.bypass"] = "1" if run["bypass_permissions"] else "0"
        terms.append(
            {
                "address": bare,
                "state": "live",
                "status": "idle",
                "cwd": run.get("repo", ""),
                "labels": labels,
            }
        )
    env["hc"].ls_terminals = terms
