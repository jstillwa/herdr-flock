"""Shared fixtures for clean, teardown, and git-worktree test suites."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / "agents"
TEAMS_DIR = REPO_ROOT / "teams"
HUB_TOKEN = "clean-teardown-test-token"


def _init_git_repo(repo_dir: Path) -> str:
    return copy_git_template(repo_dir)


def _branch_exists(repo_dir: Path, branch: str) -> bool:
    proc = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=repo_dir,
        check=False,
        capture_output=True,
    )
    return proc.returncode == 0


def _commit_file(wt_dir: Path, filename: str, content: str, message: str) -> None:
    (wt_dir / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", filename], cwd=wt_dir, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=wt_dir, check=True, capture_output=True)


def _init_repo_with_submodule(base_dir: Path, *, ignore_all: bool = False) -> tuple[Path, str]:
    sub_origin = base_dir / "sub_origin"
    sub_origin.mkdir(parents=True, exist_ok=True)
    _init_git_repo(sub_origin)
    _commit_file(sub_origin, "sub_tracked.txt", "original sub\n", "sub tracked")

    repo = base_dir / "main_repo"
    _init_git_repo(repo)
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "add", str(sub_origin), "deps/sub"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    if ignore_all:
        subprocess.run(
            ["git", "config", "-f", ".gitmodules", "submodule.deps/sub.ignore", "all"],
            cwd=repo,
            check=True,
        )
        subprocess.run(["git", "add", ".gitmodules"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add submodule"], cwd=repo, check=True, capture_output=True)
    rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True)
    return repo, rev.stdout.strip()


class _FakeBd:
    def __init__(self, initial_issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = {}
        for bid, data in (initial_issues or {}).items():
            self.issues[bid] = {
                "id": bid,
                "title": data.get("title", bid),
                "description": data.get("description", ""),
                "status": data.get("status", "open"),
                "labels": list(data.get("labels") or []),
                "comments": list(data.get("comments") or []),
            }

    def get_issue(self, bead_id: str, include_comments: bool = True) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        res = dict(self.issues[bead_id])
        if not include_comments:
            res.pop("comments", None)
        return res

    def list_issues(
        self,
        all_issues: bool = True,
        limit: int = 100,
        status: list[str] | str | None = None,
        **_: Any,
    ) -> list[dict[str, Any]]:
        del limit
        req_statuses = [status] if isinstance(status, str) else list(status or [])
        out: list[dict[str, Any]] = []
        for issue in self.issues.values():
            if not all_issues and issue.get("status") == "closed":
                continue
            if req_statuses and issue.get("status") not in req_statuses:
                continue
            out.append(dict(issue))
        return out

    def add_label(self, bead_id: str, label: str, **_: Any) -> dict[str, Any]:
        lbls = self.issues[bead_id].setdefault("labels", [])
        if label not in lbls:
            lbls.append(label)
        return dict(self.issues[bead_id])

    def remove_label(self, bead_id: str, label: str, **_: Any) -> dict[str, Any]:
        lbls = self.issues[bead_id].setdefault("labels", [])
        if label in lbls:
            lbls.remove(label)
        return dict(self.issues[bead_id])

    def add_comment(self, bead_id: str, text: str, **_: Any) -> dict[str, Any]:
        self.issues[bead_id].setdefault("comments", []).append({"text": text})
        return {"ok": True}

    def close_issue(self, bead_id: str, reason: str | None = None, **_: Any) -> dict[str, Any]:
        del reason
        self.issues[bead_id]["status"] = "closed"
        return dict(self.issues[bead_id])


def _filter_hc_ls_terminals(terminals: list[dict[str, Any]], argv: list[str]) -> list[dict[str, Any]]:
    req_labels: list[tuple[str, str]] = []
    idx = 0
    while idx < len(argv):
        if argv[idx] == "--label" and idx + 1 < len(argv):
            k, _, v = argv[idx + 1].partition("=")
            req_labels.append((k, v))
            idx += 2
            continue
        idx += 1
    out: list[dict[str, Any]] = []
    for term in terminals:
        t_labels = term.get("labels") or {}
        if all(isinstance(t_labels, dict) and str(t_labels.get(k) or "") == v for k, v in req_labels):
            out.append({k: v for k, v in term.items() if k not in ("labels", "foreground", "pid")})
    return out


class _FakeHc:
    """Simulated `hc` runner matching real `hc ls` (no labels/local_machine) and `hc get` (labels)."""

    def __init__(self, terminals: list[dict[str, Any]] | None = None) -> None:
        self.terminals: list[dict[str, Any]] = list(terminals or [])
        self.machines: list[dict[str, Any]] = [
            {"id": "remote-box-core", "name": "remote-box", "state": "connected"},
        ]
        self.sent: list[dict[str, Any]] = []
        self.killed: list[str] = []

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        if argv[:3] == ["hc", "server", "status"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": self.machines}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            sanitized = _filter_hc_ls_terminals(self.terminals, argv)
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": [], "terminals": sanitized}),
                stderr="",
            )
        if argv[:2] == ["hc", "get"]:
            target = argv[2] if len(argv) > 2 else ""
            for term in self.terminals:
                if term.get("address") == target:
                    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(term), stderr="")
            return subprocess.CompletedProcess(
                argv,
                3,
                stdout="",
                stderr=json.dumps({"error": {"kind": "not_found", "message": f'no terminal "{target}"'}}),
            )
        if argv[:2] == ["hc", "send"]:
            self.sent.append({"target": argv[2], "body": input_text or ""})
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        if argv[:2] == ["hc", "kill"]:
            target = argv[-1]
            self.killed.append(target)
            for term in self.terminals:
                if term.get("address") == target:
                    term["state"] = "finished"
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True, "address": target}), stderr="")
        if argv[:2] == ["hc", "read"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"output": ""}), stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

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
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = _FakeBd(
        {
            "bd-open": {"title": "Open task", "status": "open"},
            "bd-closed": {"title": "Closed task", "status": "closed"},
            "bd-review": {"title": "Review task", "status": "open"},
        }
    )
    hc = _FakeHc()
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
        }
    finally:
        hub.close()
        app.state.store.close()
