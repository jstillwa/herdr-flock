"""Tests for `team beads import-jira` and `herdr_team.jira_import`."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.jira_import import (
    is_jira_key,
    map_issue_type,
    map_jira_issue,
    map_priority,
    render_jira_description,
)


class _FakeBdClient:
    def __init__(self, issues: list[dict[str, Any]] | None = None) -> None:
        self.issues: list[dict[str, Any]] = list(issues or [])
        self.created_calls: list[dict[str, Any]] = []

    def list_issues(self, all_issues: bool = True, **_kwargs: Any) -> list[dict[str, Any]]:
        assert all_issues is True
        return list(self.issues)

    def create_issue(self, **kwargs: Any) -> dict[str, Any]:
        self.created_calls.append(dict(kwargs))
        new_id = f"bd-{len(self.created_calls) + 100}"
        record = {"id": new_id, "status": "open", **kwargs}
        self.issues.append(record)
        return record

    def close(self) -> None:
        return None


def _cp(cmd: list[str], stdout: str, *, returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=cmd, returncode=returncode, stdout=stdout, stderr=stderr)


def test_is_jira_key() -> None:
    assert is_jira_key("PROJ-123") is True
    assert is_jira_key("ops_2-9") is True
    assert is_jira_key("  PROJ-1 ") is True
    assert is_jira_key("project = PROJ") is False
    assert is_jira_key("PROJ") is False
    assert is_jira_key("") is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"name": "Bug"}, "bug"),
        ({"name": "Defect"}, "bug"),
        ({"name": "Epic"}, "epic"),
        ({"name": "Story"}, "feature"),
        ({"name": "New Feature"}, "feature"),
        ({"name": "Task"}, "task"),
        ({"name": "[System] Incident"}, "task"),
        (None, "task"),
    ],
)
def test_map_issue_type(raw: Any, expected: str) -> None:
    assert map_issue_type(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"name": "Highest"}, 0),
        ({"name": "Critical"}, 0),
        ({"name": "High"}, 1),
        ({"name": "Medium"}, 2),
        ({"name": "Low"}, 3),
        ({"name": "Lowest"}, 4),
        ({"name": "Custom"}, None),
        (None, None),
    ],
)
def test_map_priority(raw: Any, expected: int | None) -> None:
    assert map_priority(raw) == expected


def test_render_jira_description_adf_and_url() -> None:
    adf = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Summary"}]},
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "See "},
                    {
                        "type": "text",
                        "text": "docs",
                        "marks": [{"type": "link", "attrs": {"href": "https://example.com/docs"}}],
                    },
                    {"type": "hardBreak"},
                    {"type": "text", "text": "cmd", "marks": [{"type": "code"}]},
                    {"type": "text", "text": " for "},
                    {"type": "mention", "attrs": {"text": "@alex"}},
                ],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [{"type": "paragraph", "content": [{"type": "text", "text": "First"}]}],
                    },
                    {
                        "type": "listItem",
                        "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Second"}]}],
                    },
                ],
            },
            {
                "type": "codeBlock",
                "attrs": {"language": "bash"},
                "content": [{"type": "text", "text": "echo hi"}],
            },
        ],
    }
    desc = render_jira_description(adf, url="https://example.atlassian.net/browse/PROJ-42")
    assert desc is not None
    assert "## Summary" in desc
    assert "See [docs](https://example.com/docs)\n`cmd` for @alex" in desc
    assert "- First\n- Second" in desc
    assert "```bash\necho hi\n```" in desc
    assert desc.endswith("Jira: https://example.atlassian.net/browse/PROJ-42")


def test_map_jira_issue_strips_reserved_stage_labels() -> None:
    mapped = map_jira_issue(
        {
            "key": "proj-9",
            "summary": "Fix auth race",
            "issuetype": {"name": "Bug"},
            "priority": {"name": "High"},
            "labels": ["backend", "review", "stage:needs-human", "backend"],
            "description": "Plain text body",
            "url": "https://example.atlassian.net/browse/PROJ-9",
        },
        project="demo-app",
    )
    assert mapped["key"] == "PROJ-9"
    assert mapped["jira_label"] == "jira:PROJ-9"
    assert mapped["issue_type"] == "bug"
    assert mapped["priority"] == 1
    assert mapped["labels"] == ["backend", "jira:PROJ-9", "project:demo-app"]
    assert mapped["description"] == "Plain text body\n\nJira: https://example.atlassian.net/browse/PROJ-9"


def test_cli_import_jira_single_key_dry_run_via_remote_fallback(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("herdr_team.jira_import.shutil.which", lambda _name: None)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)

    seen_cmds: list[list[str]] = []

    def fake_hc(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        payload = {
            "apiVersion": "v2",
            "command": "jira.workitem.get",
            "data": [
                {
                    "key": "PROJ-12",
                    "summary": "Add audit log export",
                    "issuetype": {"name": "Story"},
                    "priority": {"name": "Medium"},
                    "labels": ["security"],
                    "description": {"type": "doc", "version": 1, "content": []},
                    "url": "https://example.atlassian.net/browse/PROJ-12",
                }
            ],
        }
        return _cp(cmd, json.dumps(payload))

    cfg = TeamConfig(hub_machine="dev-box", default_machine="dev-box")
    bd = _FakeBdClient()

    rc = cli.main(
        ["beads", "import-jira", "proj-12", "--project", "herdr-app", "--json"],
        cfg=cfg,
        bd_client=bd,
        hc_runner=fake_hc,
    )
    assert rc == 0
    assert len(seen_cmds) == 1
    assert seen_cmds[0][:5] == ["hc", "exec", "--on", "dev-box", "--"]
    assert seen_cmds[0][5:9] == ["twg", "jira", "workitem", "get"]
    assert "PROJ-12" in seen_cmds[0]

    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["mode"] == "key"
    assert out["runner"] == "hc:dev-box"
    assert out["would_create_count"] == 1
    assert out["created_count"] == 0
    assert out["items"][0]["action"] == "would_create"
    assert out["items"][0]["issue_type"] == "feature"
    assert out["items"][0]["priority"] == 2
    assert out["items"][0]["labels"] == ["security", "jira:PROJ-12", "project:herdr-app"]
    assert bd.created_calls == []


def test_cli_import_jira_jql_apply_dedupe_and_pagination(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "herdr_team.jira_import.shutil.which", lambda name: "/usr/local/bin/twg" if name == "twg" else None
    )
    monkeypatch.setenv("TEAM_AGENT_NAME", "planner")

    seen_cmds: list[list[str]] = []

    def fake_local_cmd(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        if "--after" not in cmd:
            payload = {
                "apiVersion": "v2",
                "command": "jira.workitem.query",
                "data": {
                    "issues": [
                        {
                            "key": "OPS-1",
                            "summary": "Already imported",
                            "issuetype": {"name": "Task"},
                            "priority": {"name": "Low"},
                            "labels": [],
                            "url": "https://example.atlassian.net/browse/OPS-1",
                        },
                        {
                            "key": "OPS-2",
                            "summary": "Fix backup alert",
                            "issuetype": {"name": "Bug"},
                            "priority": {"name": "Critical"},
                            "labels": ["ops"],
                            "description": "Disk full on backup node",
                            "url": "https://example.atlassian.net/browse/OPS-2",
                        },
                    ]
                },
                "pageInfo": {"hasNextPage": True, "nextCursor": "cur-2"},
            }
        else:
            payload = {
                "apiVersion": "v2",
                "command": "jira.workitem.query",
                "data": {
                    "issues": [
                        {
                            "key": "OPS-2",
                            "summary": "Duplicate in page 2",
                            "issuetype": {"name": "Bug"},
                            "priority": {"name": "High"},
                            "labels": [],
                        },
                        {
                            "key": "OPS-3",
                            "summary": "Q4 roadmap epic",
                            "issuetype": {"name": "Epic"},
                            "priority": {"name": "Lowest"},
                            "labels": [],
                        },
                    ]
                },
                "pageInfo": {"hasNextPage": False, "nextCursor": None},
            }
        return _cp(cmd, json.dumps(payload))

    cfg = TeamConfig(hub_machine="dev-box")
    bd = _FakeBdClient(issues=[{"id": "bd-55", "title": "Already imported", "labels": ["jira:ops-1", "project:ops"]}])

    rc = cli.main(
        [
            "beads",
            "import-jira",
            "project = OPS AND status != Done",
            "--project",
            "ops",
            "--apply",
            "--limit",
            "5",
        ],
        cfg=cfg,
        bd_client=bd,
        cmd_runner=fake_local_cmd,
    )
    assert rc == 0
    assert len(seen_cmds) == 2
    assert seen_cmds[0][0] == "/usr/local/bin/twg"
    assert "--first" in seen_cmds[0]
    assert "--after" in seen_cmds[1] and "cur-2" in seen_cmds[1]

    assert len(bd.created_calls) == 2
    assert bd.created_calls[0]["title"] == "Fix backup alert"
    assert bd.created_calls[0]["issue_type"] == "bug"
    assert bd.created_calls[0]["priority"] == 0
    assert bd.created_calls[0]["labels"] == ["ops", "jira:OPS-2", "project:ops"]
    assert bd.created_calls[0]["actor"] == "planner"
    assert bd.created_calls[1]["title"] == "Q4 roadmap epic"
    assert bd.created_calls[1]["issue_type"] == "epic"
    assert bd.created_calls[1]["priority"] == 4

    out = capsys.readouterr().out
    assert "Jira import (4 fetched: 2 created, 2 skipped)" in out
    assert "SKIP\tOPS-1 -> bd-55" in out
    assert "CREATED\tOPS-2 -> bd-101" in out
    assert "CREATED\tOPS-3 -> bd-102" in out


def test_cli_import_jira_explicit_remote_machine_overrides_local_twg(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("herdr_team.jira_import.shutil.which", lambda _name: "/usr/local/bin/twg")
    seen_hc: list[list[str]] = []

    def fake_hc(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_hc.append(cmd)
        return _cp(cmd, json.dumps({"data": []}))

    rc = cli.main(
        ["beads", "import-jira", "PROJ-99", "--machine", "remote-box", "--json"],
        cfg=TeamConfig(hub_machine="local"),
        bd_client=_FakeBdClient(),
        hc_runner=fake_hc,
    )
    assert rc == 0
    assert seen_hc[0][:5] == ["hc", "exec", "--on", "remote-box", "--"]
    out = json.loads(capsys.readouterr().out)
    assert out["runner"] == "hc:remote-box"
    assert out["fetched"] == 0


def test_cli_import_jira_twg_missing_and_twg_error_envelope(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("herdr_team.jira_import.shutil.which", lambda _name: None)

    rc_missing = cli.main(
        ["beads", "import-jira", "PROJ-1", "--json"],
        cfg=TeamConfig(hub_machine="local", default_machine="local"),
        bd_client=_FakeBdClient(),
    )
    assert rc_missing == 1
    err_missing = json.loads(capsys.readouterr().out)
    assert err_missing["error"] == "twg_not_found"

    def fake_hc_fail(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        err_json = {
            "ok": False,
            "error": {
                "code": "TWG_TOOL_EXECUTION_FAILED",
                "message": "Issue does not exist or you do not have permission to see it.",
            },
        }
        return _cp(cmd, json.dumps(err_json), returncode=1)

    rc_err = cli.main(
        ["beads", "import-jira", "PROJ-404", "--machine", "dev-box", "--json"],
        cfg=TeamConfig(),
        bd_client=_FakeBdClient(),
        hc_runner=fake_hc_fail,
    )
    assert rc_err == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["error"] == "twg_error"
    assert err_payload["twg_code"] == "TWG_TOOL_EXECUTION_FAILED"
    assert "does not exist" in err_payload["detail"]
