"""Tests for `team assign --force` and 409 already-claimed handling."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport

REPO_ROOT = Path(__file__).resolve().parents[1]
TEAMS_DIR = REPO_ROOT / "teams"
HUB_TOKEN = "assign-force-test-token"


class RecordingBeadsClient:
    """Fake bd client recording call order and enforcing 409 already_claimed."""

    def __init__(self, initial_issues: dict[str, dict[str, Any]], *, actor: str = "team-cli") -> None:
        self.actor = actor
        self.calls: list[tuple[Any, ...]] = []
        self.issues: dict[str, dict[str, Any]] = {}
        for bid, data in initial_issues.items():
            self.issues[bid] = {
                "id": bid,
                "title": data.get("title", bid),
                "description": data.get("description", ""),
                "issue_type": data.get("issue_type", "task"),
                "priority": data.get("priority", 1),
                "status": data.get("status", "open"),
                "assignee": data.get("assignee"),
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

    def claim_issue(self, bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        self.calls.append(("claim_issue", bead_id, assignee))
        issue = self.issues[bead_id]
        if issue.get("status") == "in_progress" or issue.get("assignee"):
            owner = issue.get("assignee") or "unknown"
            raise BeadsError(
                409,
                f"Issue {bead_id} is already claimed by {owner}",
                code="already_claimed",
            )
        issue["status"] = "in_progress"
        issue["assignee"] = assignee
        return dict(issue)

    def release_issue(self, bead_id: str, force: bool = False, **_: Any) -> dict[str, Any]:
        self.calls.append(("release_issue", bead_id, force))
        issue = self.issues[bead_id]
        issue["status"] = "open"
        issue["assignee"] = None
        return dict(issue)

    def remove_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        self.calls.append(("remove_label", bead_id, label))
        issue = self.issues[bead_id]
        issue["labels"] = [x for x in issue["labels"] if x != label]
        return dict(issue)

    def add_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        self.calls.append(("add_label", bead_id, label))
        labels = self.issues[bead_id]["labels"]
        if label not in labels:
            labels.append(label)
        return dict(self.issues[bead_id])

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        self.calls.append(("add_comment", bead_id, text))
        self.issues[bead_id]["comments"].append(text)
        return {"bead_id": bead_id, "author": author or self.actor, "text": text}


class RecordingHcRunner:
    """Minimal `hc` runner with live persistent terminals."""

    def __init__(self, terminals: list[dict[str, Any]]) -> None:
        self.terminals = terminals
        self.calls: list[list[str]] = []
        self.send_handler: Any = None

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )
        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
        if sub == "ls":
            payload = {"machines": [], "terminals": self.terminals}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")
        if sub == "send":
            if self.send_handler is not None:
                return self.send_handler(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=f"unexpected hc cmd: {argv}")


@pytest.fixture
def assign_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(tmp_path / "repo"),
        agents_dir=str(tmp_path / "agents"),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=4,
    )
    app = create_app(
        db_path=tmp_path / "assign_force.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=TEAMS_DIR,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)

    coder_run = hub.create_run_intent(
        "",
        "coder",
        "core:local-core-1",
        project="herdr-app",
        terminal="core:local-core-1/t2",
        lead_addr="core:local-core-1/t1",
        is_temp=False,
    )
    hub.update_run(coder_run["id"], status="running")

    hc = RecordingHcRunner(
        terminals=[
            {
                "address": "t2",
                "state": "live",
                "status": "idle",
                "labels": {
                    "team.run": coder_run["id"],
                    "team.agent": "coder",
                    "team.project": "herdr-app",
                    "team.persistent": "1",
                    "team.parent": "t1",
                },
            }
        ]
    )

    try:
        yield {
            "cfg": cfg,
            "hub": hub,
            "hc": hc,
            "coder_run": coder_run,
        }
    finally:
        hub.close()
        app.state.store.close()


def test_assign_without_force_names_owner_and_suggests_force_on_409(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-nea.9": {
                "title": "Stuck bead",
                "status": "in_progress",
                "assignee": "swe-lead",
                "labels": ["agent:swe-lead", "project:herdr-app"],
            }
        }
    )

    rc = cli.main(
        ["assign", "coder", "herdr-nea.9", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc == 1
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "already_claimed"
    assert err["current_owner"] == "swe-lead"
    assert "swe-lead" in err["message"]
    assert "--force" in err["message"]
    assert "--force" in err["hint"]

    assert bd.calls == [("claim_issue", "herdr-nea.9", "coder")]
    assert bd.issues["herdr-nea.9"]["assignee"] == "swe-lead"
    assert "agent:swe-lead" in bd.issues["herdr-nea.9"]["labels"]
    assert "agent:coder" not in bd.issues["herdr-nea.9"]["labels"]


def test_assign_force_releases_relabels_comments_then_claims_in_order(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEAM_AGENT_NAME", "michael")
    bd = RecordingBeadsClient(
        {
            "herdr-nea.9": {
                "title": "Stuck bead",
                "description": "Move off stuck agent",
                "status": "in_progress",
                "assignee": "swe-lead",
                "labels": ["agent:swe-lead", "area:watchdog", "project:herdr-app"],
            }
        }
    )

    rc = cli.main(
        ["assign", "coder", "herdr-nea.9", "--force", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["assigned"] is True
    assert out["agent"] == "coder"
    assert out["bead_id"] == "herdr-nea.9"
    assert out["sent"] is True

    assert bd.calls == [
        ("release_issue", "herdr-nea.9", True),
        ("remove_label", "herdr-nea.9", "agent:swe-lead"),
        ("add_comment", "herdr-nea.9", "reassigned from swe-lead to coder by michael"),
        ("claim_issue", "herdr-nea.9", "coder"),
        ("add_label", "herdr-nea.9", "agent:coder"),
        ("add_label", "herdr-nea.9", "project:herdr-app"),
    ]

    issue = bd.issues["herdr-nea.9"]
    assert issue["status"] == "in_progress"
    assert issue["assignee"] == "coder"
    assert "agent:swe-lead" not in issue["labels"]
    assert "agent:coder" in issue["labels"]
    assert "area:watchdog" in issue["labels"]
    assert "project:herdr-app" in issue["labels"]
    assert issue["comments"] == ["reassigned from swe-lead to coder by michael"]

    updated_run = assign_env["hub"].get_run(assign_env["coder_run"]["id"])
    assert updated_run["bead_id"] == "herdr-nea.9"


def test_assign_force_missing_terminal_does_not_mutate_bead(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-nea.9": {
                "title": "Stuck bead",
                "status": "in_progress",
                "assignee": "swe-lead",
                "labels": ["agent:swe-lead", "project:herdr-app"],
            }
        }
    )

    rc = cli.main(
        ["assign", "reviewer", "herdr-nea.9", "--force", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc == 1
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "no_live_persistent_agent"
    assert bd.calls == []
    assert bd.issues["herdr-nea.9"]["assignee"] == "swe-lead"


def test_assign_force_on_open_unclaimed_bead_and_default_actor(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-open": {
                "title": "Open bead",
                "status": "open",
                "assignee": None,
                "labels": ["project:herdr-app"],
            },
            "herdr-claimed": {
                "title": "Claimed bead",
                "status": "in_progress",
                "assignee": "swe-lead",
                "labels": ["agent:swe-lead", "project:herdr-app"],
            },
        },
        actor="team-cli",
    )

    rc_open = cli.main(
        ["assign", "coder", "herdr-open", "--force", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc_open == 0
    capsys.readouterr()
    assert bd.calls == [
        ("claim_issue", "herdr-open", "coder"),
        ("add_label", "herdr-open", "agent:coder"),
        ("add_label", "herdr-open", "project:herdr-app"),
    ]

    bd.calls.clear()
    rc_claimed = cli.main(
        ["assign", "coder", "herdr-claimed", "--force", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc_claimed == 0
    capsys.readouterr()
    assert ("add_comment", "herdr-claimed", "reassigned from swe-lead to coder by team-cli") in bd.calls


def test_assign_rework_strips_stale_stage_review(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-rev": {
                "title": "Awaiting merge bead sent back for rework",
                "status": "in_progress",
                "assignee": "coder",
                "labels": ["agent:coder", "stage:review", "review", "project:herdr-app"],
            },
            "herdr-rev-open": {
                "title": "Open bead with stale stage:review",
                "status": "open",
                "assignee": None,
                "labels": ["stage:review", "project:herdr-app"],
            },
        },
        actor="lead",
    )

    rc_force = cli.main(
        ["assign", "coder", "herdr-rev", "--force", "--note", "Fix review comments", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc_force == 0
    capsys.readouterr()
    assert "stage:review" not in bd.issues["herdr-rev"]["labels"]
    assert "review" not in bd.issues["herdr-rev"]["labels"]
    assert "agent:coder" in bd.issues["herdr-rev"]["labels"]
    assert "project:herdr-app" in bd.issues["herdr-rev"]["labels"]

    rc_open = cli.main(
        ["assign", "coder", "herdr-rev-open", "--json"],
        cfg=assign_env["cfg"],
        hub_client=assign_env["hub"],
        bd_client=bd,
        hc_runner=assign_env["hc"],
    )
    assert rc_open == 0
    capsys.readouterr()
    assert "stage:review" not in bd.issues["herdr-rev-open"]["labels"]
    assert bd.issues["herdr-rev-open"]["labels"] == ["project:herdr-app", "agent:coder"]


def test_assign_hub_queue_failure_precedes_bead_and_run_mutations(
    assign_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-qfail": {
                "title": "Outbox first",
                "status": "open",
                "assignee": None,
                "labels": ["project:herdr-app"],
            }
        }
    )
    hub: HubClient = assign_env["hub"]

    def fail_post(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise HubError(503, "hub unavailable")

    monkeypatch.setattr(hub, "post_message", fail_post)

    with pytest.raises(HubError, match="hub unavailable"):
        cli.assign_bead(
            agent_name="coder",
            bead_id="herdr-qfail",
            cfg=assign_env["cfg"],
            bd_client=bd,
            hub_client=hub,
            hc_runner=assign_env["hc"],
        )

    assert bd.calls == []
    assert bd.issues["herdr-qfail"]["status"] == "open"
    assert bd.issues["herdr-qfail"]["assignee"] is None
    assert hub.get_run(assign_env["coder_run"]["id"])["bead_id"] == ""


@pytest.mark.parametrize("failure_mode", ["exception", "nonzero_stderr"])
def test_assign_injected_send_failure_queues_dispatch_and_retry_is_idempotent(
    assign_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    failure_mode: str,
) -> None:
    bead_id = f"herdr-send-{failure_mode}"
    bd = RecordingBeadsClient(
        {
            bead_id: {
                "title": "Send failure recovery",
                "description": "Verify outbox durability",
                "status": "open",
                "assignee": None,
                "labels": ["project:herdr-app"],
            }
        }
    )
    hc: RecordingHcRunner = assign_env["hc"]
    hub: HubClient = assign_env["hub"]

    def fail_send(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if failure_mode == "exception":
            raise RuntimeError("injected send failure")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="connection refused")

    hc.send_handler = fail_send
    rc1 = cli.main(
        ["assign", "coder", bead_id, "--json"],
        cfg=assign_env["cfg"],
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc1 == 1
    out1 = json.loads(capsys.readouterr().out)
    assert out1["assigned"] is True
    assert out1["sent"] is False
    assert out1["queued"] is True
    assert out1["recoverable"] is True
    assert out1["error"] == "dispatch_queued_delivery_failed"
    assert out1["dispatch_id"] == out1["message"]["id"]

    # Bead claimed, durable queued dispatch exists, run NOT bound prematurely.
    assert bd.issues[bead_id]["status"] == "in_progress"
    assert bd.issues[bead_id]["assignee"] == "coder"
    assert hub.get_run(assign_env["coder_run"]["id"])["bead_id"] == ""
    msgs_after_fail = hub.list_messages(bead_id=bead_id)
    assert len(msgs_after_fail) == 1
    assert msgs_after_fail[0]["id"] == out1["dispatch_id"]
    assert msgs_after_fail[0]["status"] == "queued"
    assert msgs_after_fail[0]["kind"] == "dispatch"
    assert msgs_after_fail[0]["attempts"] == 1
    assert msgs_after_fail[0]["last_error"]

    # Retry without --force is idempotent: reuses same dispatch, does not 409, binds run.
    hc.send_handler = None
    bd.calls.clear()
    rc2 = cli.main(
        ["assign", "coder", bead_id, "--json"],
        cfg=assign_env["cfg"],
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["assigned"] is True
    assert out2["sent"] is True
    assert out2["queued"] is False
    assert out2["dispatch_id"] == out1["dispatch_id"]
    assert out2["message"]["status"] == "delivered"
    assert not any(c[0] == "claim_issue" for c in bd.calls)

    msgs_after_retry = hub.list_messages(bead_id=bead_id)
    assert len(msgs_after_retry) == 1
    assert msgs_after_retry[0]["id"] == out1["dispatch_id"]
    assert msgs_after_retry[0]["status"] == "delivered"
    assert hub.get_run(assign_env["coder_run"]["id"])["bead_id"] == bead_id


def test_assign_post_claim_label_failure_returns_recoverable_and_retries_cleanly(
    assign_env: dict[str, Any],
) -> None:
    bd = RecordingBeadsClient(
        {
            "herdr-lblfail": {
                "title": "Label failure recovery",
                "status": "open",
                "assignee": None,
                "labels": ["project:herdr-app"],
            }
        }
    )
    hub: HubClient = assign_env["hub"]
    orig_add_label = bd.add_label
    fail_once = {"armed": True}

    def flaky_add_label(bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise BeadsError(500, "transient label write error", code="internal")
        return orig_add_label(bead_id, label, actor=actor)

    bd.add_label = flaky_add_label  # type: ignore[method-assign]

    res1 = cli.assign_bead(
        agent_name="coder",
        bead_id="herdr-lblfail",
        cfg=assign_env["cfg"],
        bd_client=bd,
        hub_client=hub,
        hc_runner=assign_env["hc"],
    )
    assert res1["assigned"] is True
    assert res1["sent"] is False
    assert res1["queued"] is True
    assert res1["recoverable"] is True
    assert res1["partial_failure"] == "bead_labels_failed"
    assert res1["error"] == "assign_partial_failure"
    assert bd.issues["herdr-lblfail"]["assignee"] == "coder"
    assert hub.get_run(assign_env["coder_run"]["id"])["bead_id"] == ""

    res2 = cli.assign_bead(
        agent_name="coder",
        bead_id="herdr-lblfail",
        cfg=assign_env["cfg"],
        bd_client=bd,
        hub_client=hub,
        hc_runner=assign_env["hc"],
    )
    assert res2["assigned"] is True
    assert res2["sent"] is True
    assert res2["queued"] is False
    assert res2["dispatch_id"] == res1["dispatch_id"]
    assert "agent:coder" in bd.issues["herdr-lblfail"]["labels"]
    assert len(hub.list_messages(bead_id="herdr-lblfail")) == 1
    assert hub.get_run(assign_env["coder_run"]["id"])["bead_id"] == "herdr-lblfail"


def test_assign_conditional_run_binding_rejects_stale_ownership(
    assign_env: dict[str, Any],
) -> None:
    hub: HubClient = assign_env["hub"]
    run_id = assign_env["coder_run"]["id"]
    bd = RecordingBeadsClient(
        {
            "herdr-win": {"title": "Winner", "status": "open", "labels": ["project:herdr-app"]},
            "herdr-race": {"title": "Racer", "status": "open", "labels": ["project:herdr-app"]},
        }
    )

    # First assign binds the run to herdr-win.
    res1 = cli.assign_bead(
        agent_name="coder",
        bead_id="herdr-win",
        cfg=assign_env["cfg"],
        bd_client=bd,
        hub_client=hub,
        hc_runner=assign_env["hc"],
    )
    assert res1["sent"] is True
    assert hub.get_run(run_id)["bead_id"] == "herdr-win"

    # Direct conditional update_run with stale expected_bead_id="" is rejected with 409.
    with pytest.raises(HubError) as conflict_err:
        hub.update_run(run_id, expected_bead_id="", bead_id="herdr-race")
    assert conflict_err.value.status_code == 409

    # Concurrent assign using a stale snapshot where run.bead_id appeared "" does NOT overwrite herdr-win.
    stale_runs = [{**assign_env["coder_run"], "bead_id": "", "status": "running"}]
    res2 = cli.assign_bead(
        agent_name="coder",
        bead_id="herdr-race",
        cfg=assign_env["cfg"],
        bd_client=bd,
        hub_client=hub,
        hc_runner=assign_env["hc"],
        active_runs=stale_runs,
    )
    assert res2["sent"] is True
    assert hub.get_run(run_id)["bead_id"] == "herdr-win"

    # Rebinding with matching expected_bead_id succeeds when ownership matches.
    rebound = hub.update_run(run_id, expected_bead_id="herdr-win", bead_id="herdr-race")
    assert rebound["bead_id"] == "herdr-race"


def test_assign_module_reexports_and_monkeypatch_targets_stable(
    assign_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import _assign_dispatch as dispatch_mod
    from herdr_team.commands import assign as assign_mod

    for attr in (
        "assign_bead",
        "assign_task",
        "register",
        "_build_assignment_index",
        "_execute_persistent_assignment",
        "_force_release_relabel_comment",
        "_raise_already_claimed",
        "_ack_dispatch_message",
        "_safe_get_message",
        "_release_dispatch_to_queued",
        "_discard_aborted_dispatch",
        "_cancel_stale_other_dispatches",
        "_find_pending_dispatch",
        "_has_older_pending_for_recipient",
        "_attempt_hc_send",
        "_assign_result",
        "_apply_bead_claim_and_labels",
    ):
        assert hasattr(assign_mod, attr), f"Missing expected assign attribute: {attr}"

    for mod in (assign_mod, dispatch_mod):
        mod_path = Path(mod.__file__ or "")
        assert len(mod_path.read_text(encoding="utf-8").splitlines()) <= 800

    bd = RecordingBeadsClient(
        {"herdr-reexp": {"title": "Reexport test", "status": "open", "labels": ["project:herdr-app"]}}
    )
    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(
        assign_mod,
        "_execute_persistent_assignment",
        lambda **kw: captured.append(kw) or {"assigned": True, "reused": True, "sent": True, "queued": False},
    )
    res = assign_mod.assign_bead(
        agent_name="coder",
        bead_id="herdr-reexp",
        cfg=assign_env["cfg"],
        bd_client=bd,
        hub_client=assign_env["hub"],
        hc_runner=assign_env["hc"],
    )
    assert res["assigned"] is True
    assert len(captured) == 1
    assert captured[0]["clean_bead_id"] == "herdr-reexp"
