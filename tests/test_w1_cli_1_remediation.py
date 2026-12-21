"""Regression tests for PR-W1-CLI-1 (INV-CLI-02, INV-CLI-05, INV-CLI-06, INV-CLI-07, INV-CLI-17)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import _herdr_space_adopt as space_adopt
from herdr_team._merge_queue_bounce import _update_bead_on_bounce, finalize_merged_bead
from herdr_team._runbook_ops import _agent_uses_worktree, launch_runbook
from herdr_team._summaries_llm import execute_llm_with_cap
from herdr_team.agents import AgentProfile
from herdr_team.beads import BeadsError
from herdr_team.commands import complete as complete_cmd
from herdr_team.commands import merge as merge_cmd
from herdr_team.commands import move as move_cmd
from herdr_team.commands import spawn as spawn_cmd
from herdr_team.commands import stop as stop_cmd
from herdr_team.commands import teams as teams_cmd
from herdr_team.commands._move_preflight import ResolvedTarget, _lookup_active_run_for_terminal
from herdr_team.commands._move_session import retarget_member_delivery, wait_for_terminals_idle
from herdr_team.commands._spawn_rollback import _probe_live_run_terminal_state, _rollback_spawn, _SpawnCtx
from herdr_team.commands._teams_batches import init_or_resume_batch
from herdr_team.commands._teams_launch import launch_fanout
from herdr_team.commands.messages import drain_local_messages_once
from herdr_team.commands.messaging import _recipient_has_pending_messages, send_message
from herdr_team.config import SummaryConfig, TeamConfig
from herdr_team.core.errors import BeadsError as CoreBeadsError
from herdr_team.core.errors import CliError, _BadRequest
from herdr_team.dispatch import claim_persistent_member
from herdr_team.herdr import HerdrError
from herdr_team.hub.app import HubDeps, create_app
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext
from herdr_team.runbooks import RunbookTemplate, runbook_from_dict
from herdr_team.session_readers import extract_session_payload
from herdr_team.shepherd_copilot import triage_run_or_bead
from herdr_team.teams import TeamMember, TeamPreset
from herdr_team.terminals import TerminalIndex
from tests._hub_fixtures import SyncASGITransport

HUB_TOKEN = "test-w1-cli-1-token"


def _id_ctx(own: str = "core:local-a", aliases: dict[str, str] | None = None) -> IdentityContext:
    from herdr_team.identity import MachineBinding

    core_id = own.removeprefix("core:")
    alias_map = {"local": own, **(aliases or {})}
    return IdentityContext(
        own_core_id=core_id,
        own_machine=own,
        own_name="local",
        machines_by_id={
            mid: MachineBinding(
                core_id=mid.removeprefix("core:"),
                canonical_machine=mid,
                alias="" if mid == own else alias,
                state="connected",
            )
            for alias, mid in alias_map.items()
        },
        alias_to_machine=alias_map,
        machine_to_alias={v: k for k, v in alias_map.items()},
        discovered_at="2026-12-21T00:00:00Z",
    )


def _sample_runbook(mode: str = "lead") -> RunbookTemplate:
    return runbook_from_dict(
        {
            "slug": "sample-rb",
            "name": "Sample RB",
            "description": "desc",
            "team": "coding",
            "project": "proj",
            "repo": "/repo",
            "default_machine": "local",
            "launch_mode": mode,
            "merge_into": "main",
            "auto_merge": False,
            "epic": {"title": "Epic {{title}}", "description": "", "priority": 2, "labels": []},
            "beads": [{"id": "b1", "title": "Task 1", "agent": "coder", "issue_type": "task", "priority": 2}],
        }
    )


def _make_agent(slug: str = "coder", *, groups: list[Any] | None = None, enforce: bool = False) -> AgentProfile:
    return AgentProfile(
        slug=slug,
        name=slug.title(),
        harness="claude",
        model="sonnet",
        role="Worker",
        groups=groups or [],
        enforce_groups=enforce,
    )


class _RecordingBd:
    def __init__(self, *, close_error: Exception | None = None, label_error: Exception | None = None) -> None:
        self.created: list[dict[str, Any]] = []
        self.removed_labels: list[tuple[str, list[str]]] = []
        self.added_labels: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []
        self.close_error = close_error
        self.label_error = label_error
        self.issues: dict[str, dict[str, Any]] = {}

    def create_issue(self, **kw: Any) -> dict[str, Any]:
        bid = f"bd-{len(self.created) + 1}"
        rec = {"id": bid, **kw}
        self.created.append(rec)
        self.issues[bid] = rec
        return rec

    def add_dependency(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    def get_issue(self, bead_id: str, include_comments: bool = True) -> dict[str, Any]:
        del include_comments
        return dict(self.issues.get(bead_id, {"id": bead_id, "labels": []}))

    def update_issue(
        self, bead_id: str, *, actor: str | None = None, remove_labels: list[str] | None = None
    ) -> dict[str, Any]:
        del actor
        if remove_labels:
            self.removed_labels.append((bead_id, list(remove_labels)))
        return {"id": bead_id}

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        if self.label_error is not None:
            raise self.label_error
        self.added_labels.append((bead_id, label))
        return {"id": bead_id}

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        self.comments.append((bead_id, text))
        return {}

    def close_issue(self, bead_id: str, reason: str = "") -> dict[str, Any]:
        del reason
        if self.close_error is not None:
            raise self.close_error
        return {"id": bead_id, "status": "closed"}


# ---------------------------------------------------------------------------
# INV-CLI-02: F-003, F-036, F-048, C-254
# ---------------------------------------------------------------------------


def test_f003_launch_runbook_preflight_blocks_missing_launcher_before_beads(tmp_path: Path) -> None:
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    (teams_dir / "coding.yaml").write_text(
        "slug: coding\nname: Coding\nproject: proj\nlaunch_mode: lead\nlead: coder\nmembers:\n  - agent: coder\n",
        encoding="utf-8",
    )
    bd = _RecordingBd()
    cfg = TeamConfig(teams_dir=str(teams_dir), agents_dir=str(tmp_path))
    with pytest.raises(ValueError, match="team_launcher or hub_client"):
        launch_runbook(
            _sample_runbook("lead"),
            cfg=cfg,
            bd_client=bd,
            hub_client=None,
            team_launcher=None,
            team_dirs=[teams_dir],
            agent_dirs=[tmp_path],
        )
    assert bd.created == []


def test_f003_http_runbook_launch_dispatches_via_team_cli_runner(tmp_path: Path) -> None:
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    (teams_dir / "coding.yaml").write_text(
        "slug: coding\nname: Coding\nproject: proj\nlaunch_mode: lead\nlead: coder\nmembers:\n  - agent: coder\n",
        encoding="utf-8",
    )
    rb_dir = tmp_path / "runbooks"
    rb_dir.mkdir()
    (rb_dir / "sample-rb.yaml").write_text(
        "slug: sample-rb\nname: Sample\nteam: coding\nproject: proj\nrepo: /repo\nlaunch_mode: lead\n"
        "epic:\n  title: Ep\nbeads:\n  - id: b1\n    title: T1\n    agent: coder\n",
        encoding="utf-8",
    )
    bd = _RecordingBd()
    cli_calls: list[list[str]] = []

    def _runner(args: list[str]) -> dict[str, Any]:
        cli_calls.append(list(args))
        return {"ok": True, "mode": "lead"}

    def _hc(argv: list[str], **_kw: Any) -> dict[str, Any]:
        if argv[:3] == ["server", "status", "--json"]:
            return {"core": {"id": "local-a", "name": "local"}}
        if argv[:2] == ["machine", "ls"]:
            return {"machines": []}
        if argv[:1] == ["ls"]:
            return {"machines": [], "terminals": []}
        return {}

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:local-a",
        deps=HubDeps(bd_client=bd, hc_runner=_hc, team_cli_runner=_runner),  # type: ignore[arg-type]
        teams_dir=teams_dir,
        runbooks_dir=rb_dir,
        start_scheduler=False,
    )
    with TestClient(app) as client:
        resp = client.post(
            "/runbooks/sample-rb/launch",
            headers={"Authorization": f"Bearer {HUB_TOKEN}"},
            json={"mode": "lead", "project": "proj", "repo": "/repo"},
        )
    assert resp.status_code == 201, resp.text
    assert len(cli_calls) == 1
    assert cli_calls[0][:2] == ["teams", "launch"]
    assert "--" in cli_calls[0]
    pos = cli_calls[0][cli_calls[0].index("--") + 1 :]
    assert pos[0] == "coding"
    assert pos[1] == "bd-1"


def test_f036_agent_uses_worktree_handles_list_form_scoped_edit_group() -> None:
    prof = _make_agent(groups=[["edit", {"fileRegex": "docs/.*"}]], enforce=True)
    assert _agent_uses_worktree(prof, cfg=TeamConfig(), no_worktree=False) is True
    ro_prof = _make_agent(groups=["read"], enforce=True)
    assert _agent_uses_worktree(ro_prof, cfg=TeamConfig(), no_worktree=False) is False


def test_f048_explicit_batch_id_rejects_mismatched_bead_or_project() -> None:
    class _FakeBatchHub:
        def __init__(self, batch: dict[str, Any]) -> None:
            self.batch = batch
            self.updates = 0

        def get_team_launch_batch(self, _bid: str) -> dict[str, Any]:
            return dict(self.batch)

        def update_team_launch_batch(self, _bid: str, **_kw: Any) -> dict[str, Any]:
            self.updates += 1
            return dict(self.batch)

    hub = _FakeBatchHub(
        {
            "id": "batch-a",
            "team_slug": "coding",
            "mode": "fanout",
            "bead_id": "bead-A",
            "project": "proj",
            "launch_key": "key-A",
            "status": "failed",
            "members": [{"agent": "coder"}],
        }
    )
    with pytest.raises(CliError) as exc:
        init_or_resume_batch(
            hub,  # type: ignore[arg-type]
            team_slug="coding",
            mode="fanout",
            bead_id="bead-B",
            project="proj",
            repo="/repo",
            launch_key="key-B",
            planned_slots=[{"agent": "coder"}],
            batch_id="batch-a",
        )
    assert exc.value.payload["error"] == "launch_batch_mismatch"
    assert hub.updates == 0


def test_c254_unknown_machine_with_space_returns_exit_2(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "coder.md").write_text(
        "---\nslug: coder\nname: Coder\nharness: claude\nmodel: sonnet\nrole: Worker\n---\n\nWork.\n",
        encoding="utf-8",
    )
    ctx = _id_ctx()
    with pytest.raises(CliError) as exc_spawn:
        spawn_cmd.spawn_worker(
            agent="coder",
            cfg=TeamConfig(agents_dir=str(agents_dir)),
            hub_client=SimpleNamespace(),  # type: ignore[arg-type]
            on="ghost-machine",
            space="sp123",
            identity_ctx=ctx,
            agent_dirs=[agents_dir],
        )
    assert exc_spawn.value.exit_code == 2
    assert exc_spawn.value.payload["error"] == "unknown_space_machine"

    preset = TeamPreset(slug="t1", name="T1", lead="coder", launch_mode="lead", members=[TeamMember(agent="coder")])
    with pytest.raises(CliError) as exc_team:
        teams_cmd._preflight_team_space(
            "sp123",
            eff_mode="lead",
            preset=preset,
            lead_slug="coder",
            lead_target=(True, "ghost-machine"),
            agents={"coder": _make_agent()},
            cfg=TeamConfig(),
            identity_ctx=ctx,
            hc_runner=None,
        )
    assert exc_team.value.exit_code == 2
    assert exc_team.value.payload["error"] == "unknown_space_machine"


# ---------------------------------------------------------------------------
# INV-CLI-05: F-007, C-256, F-031, F-044, F-067, C-127, C-134, C-255
# ---------------------------------------------------------------------------


def test_f007_stop_never_matches_remote_bare_suffix() -> None:
    remote_run = {"id": "run-b", "terminal": "core:B/t12", "status": "running", "started_at": "2026-12-21T01:00:00Z"}
    assert (
        stop_cmd._find_matching_run(
            [remote_run], target="t12", matched_term_addr="", idx=None, id_ctx=_id_ctx("core:A")
        )
        is None
    )


def test_c256_claim_persistent_member_enriches_and_fails_closed() -> None:
    item: dict[str, Any] = {
        "agent": "coder",
        "project": "proj",
        "machine": "core:local-a",
        "repo": "/repo",
        "terminal": "core:local-a/t1",
        "is_lead": False,
        "harness": "claude",
        "model": "sonnet",
        "bypass_permissions": None,
    }
    enriched_called = 0

    def _enrich(it: dict[str, Any]) -> None:
        nonlocal enriched_called
        enriched_called += 1
        it["bypass_permissions"] = True

    mismatches: list[dict[str, Any]] = []
    got = claim_persistent_member(
        [item],
        agent="coder",
        project="proj",
        machine="core:local-a",
        repo="/repo",
        harness="claude",
        model="sonnet",
        bypass_permissions=False,
        mismatches_out=mismatches,
        enrich_runtime=_enrich,
    )
    assert got is None
    assert enriched_called == 1
    assert mismatches[0]["mismatches"]["bypass_permissions"] == {"live": True, "requested": False}

    # Still-missing model fails closed even after enrichment
    item2 = {**item, "model": "", "bypass_permissions": False}
    got2 = claim_persistent_member(
        [item2],
        agent="coder",
        project="proj",
        machine="core:local-a",
        repo="/repo",
        harness="claude",
        model="sonnet",
        bypass_permissions=False,
        enrich_runtime=lambda _it: None,
    )
    assert got2 is None


def test_f031_and_c238_space_preflight_checks_live_space_and_probe_errors() -> None:
    ctx = _id_ctx("core:local-a")

    def _stale_runner(argv: list[str], **_kw: Any) -> Any:
        if argv[:2] == ["hc", "ls"]:
            data = {"terminals": [{"address": "t1", "state": "live", "space": "spA", "labels": {"herdr.space": "spB"}}]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
        raise AssertionError(f"unexpected {argv}")

    with pytest.raises(CliError) as exc_stale:
        space_adopt.verify_explicit_herdr_space(
            raw_space_id="spB", hc_on="local", identity_ctx=ctx, hc_runner=_stale_runner
        )
    assert exc_stale.value.exit_code == 2
    assert exc_stale.value.payload["error"] == "space_not_found"

    def _err_runner(argv: list[str], **_kw: Any) -> Any:
        if argv[:2] == ["hc", "ls"]:
            data = {"terminals": [{"address": "t1", "state": "live", "labels": {"herdr.space": "spB"}}]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
        raise HerdrError("hc get timeout", returncode=1, kind="timeout")

    with pytest.raises(CliError) as exc_err:
        space_adopt.verify_explicit_herdr_space(
            raw_space_id="spB", hc_on="local", identity_ctx=ctx, hc_runner=_err_runner
        )
    assert exc_err.value.exit_code == 1
    assert exc_err.value.payload["error"] == "space_verification_failed"


def test_f044_move_preflight_rejects_mismatched_label_run() -> None:
    ctx = _id_ctx("core:A", {"b": "core:B"})
    idx = TerminalIndex.from_snapshot({"terminals": []}, identity_ctx=ctx)
    wrong_run = {"id": "run-b", "terminal": "core:B/t9", "status": "running"}

    class _FakeHub:
        def get_run(self, _rid: str) -> dict[str, Any]:
            return wrong_run

    found = _lookup_active_run_for_terminal(
        "core:A/t1",
        {"team.run": "run-b"},
        matched_run=None,
        active_runs=[wrong_run],
        idx=idx,
        hub_client=_FakeHub(),  # type: ignore[arg-type]
    )
    assert found is None


def test_f067_session_readers_rejects_ambiguous_unverified_shared_cwd(tmp_path: Path) -> None:
    from herdr_team.prompt_parsers._jsonl_probes import encode_claude_project_dir

    home = tmp_path / "home"
    cwd = tmp_path / "shared_repo"
    cwd.mkdir(parents=True)
    pdir = home / ".claude" / "projects" / encode_claude_project_dir(str(cwd))
    pdir.mkdir(parents=True)
    (pdir / "sess-1.jsonl").write_text('{"type":"user","message":{"role":"user","content":"one"}}\n', encoding="utf-8")
    (pdir / "sess-2.jsonl").write_text('{"type":"user","message":{"role":"user","content":"two"}}\n', encoding="utf-8")
    res = extract_session_payload(
        {"harness": "claude", "cwd": str(cwd), "cwds": [str(cwd)], "home": str(home), "allow_unverified": False}
    )
    assert res["ok"] is False
    assert res["error"] == "session_ambiguous"


def test_c127_triage_rejects_mismatched_run_and_bead(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "hub.db")
    try:
        _, run = store.create_run_intent(bead_id="bd-other", agent="coder", machine="core:local-a")
        with pytest.raises(_BadRequest, match="run_bead_mismatch"):
            triage_run_or_bead(store, run_id=run["id"], bead_id="bd-target", no_llm=True)
    finally:
        store.close()


def test_c134_summaries_throttle_skips_stale_owner_cache(tmp_path: Path) -> None:
    out, throttled = execute_llm_with_cap(
        [("core:a/t1", "tr", {"task": "new", "done": "", "now": ""}, "", False)],
        cache={"core:a/t1": {"task": "OLD OWNER SECRET", "done": "old", "now": "old", "mode": "llm"}},
        meta_by_addr={
            "core:a/t1": {
                "address": "core:a/t1",
                "machine": "core:a",
                "name": "t1",
                "status": "idle",
                "harness": "claude",
                "cwd": "/new",
            }
        },
        extracted_by_addr={"core:a/t1": {"sig": "s2"}},
        journal_ctx_by_addr={
            "core:a/t1": {
                "journal": [],
                "journal_updated_at": "",
                "journal_sig": "",
                "journal_session_id": "",
                "journal_pid": 0,
                "journal_fg_pid": 0,
                "journal_epoch": 0,
                "journal_cleared_at": "",
                "ownership_reset": True,
            }
        },
        summary_cfg=SummaryConfig(),
        api_key="k",
        eff_model="m",
        background=True,
        now_iso="2026-12-21T00:00:00Z",
        now_ts=100.0,
        http_client=None,
        cache_path=tmp_path / "cache.json",
        default_cache_path=str(tmp_path / "cache.json"),
        max_calls_per_hour=0,
    )
    assert throttled is True
    assert out["core:a/t1"]["task"] == "new"
    assert "OLD OWNER" not in json.dumps(out)


def test_c255_adhoc_fanout_sets_adopt_space_false_for_non_lead() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeHub:
        def update_team_launch_batch(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {}

    preset = TeamPreset(
        slug="f",
        name="Fanout",
        lead="lead",
        launch_mode="fanout",
        members=[TeamMember(agent="lead"), TeamMember(agent="worker")],
    )
    batch = {"id": "b1", "members": [{"slot": 0, "agent": "lead"}, {"slot": 1, "agent": "worker"}]}
    launch_fanout(
        preset=preset,
        clean_bead_id=None,
        effective_project="proj",
        extra_task="go",
        title=None,
        on="local",
        lead_on="local",
        roster_prompt="roster",
        hub_client=_FakeHub(),  # type: ignore[arg-type]
        bd_client=None,
        spawn=lambda **kw: calls.append(kw) or {"run": {"id": f"r-{kw['agent']}"}, "terminal": f"core:a/{kw['agent']}"},
        batch=batch,
        resumed=False,
    )
    by_agent = {c["agent"]: c for c in calls}
    assert by_agent["lead"]["adopt_space"] is True
    assert by_agent["worker"]["adopt_space"] is False


# ---------------------------------------------------------------------------
# INV-CLI-06: F-045, F-046, F-047, F-051
# ---------------------------------------------------------------------------


def test_f045_wait_for_terminals_idle_treats_probe_error_as_busy() -> None:
    tgt = ResolvedTarget(
        canon_terminal="core:local-a/t1",
        route_terminal="t1",
        bare_id="t1",
        src_machine="core:local-a",
        src_hc_on=None,
        detail={"state": "live"},
        run=None,
        labels={},
        src_harness="claude",
        source_cwd="/repo",
        cwds=["/repo"],
        fg_argv=[],
        pid=1,
        fg_pid=1,
        is_lead=False,
        is_persistent=False,
        bead_id="bd-1",
        project="proj",
        lead_addr="",
        title="",
        agent_slug="coder",
        is_live=True,
    )

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise HerdrError("timeout", returncode=1, kind="timeout")

    with pytest.raises(CliError) as exc:
        wait_for_terminals_idle([tgt], timeout_sec=0.0, poll_interval_sec=0.01, hc_runner=_boom)
    assert exc.value.payload["error"] == "busy_timeout"
    assert exc.value.payload["busy_terminals"][0]["status"] == "probe_error"


def test_f046_and_f047_spawn_probe_unknown_and_preexisting_worktree_preserved() -> None:
    ctx = _SpawnCtx(
        profile=_make_agent(),
        bead_id="bd-1",
        machine_label="core:local-a",
        hc_on=None,
        repo_path="/repo",
        repo_created=False,
        worktree_root="/wt",
        lead_addr="",
        project="proj",
        is_lead=False,
        is_persistent=False,
        effective_parent="",
        cmd_runner=None,
        hub_client=SimpleNamespace(),  # type: ignore[arg-type]
        bd_client=None,
        identity_ctx=_id_ctx("core:local-a"),
    )

    def _ls_err(*_a: Any, **_kw: Any) -> Any:
        raise HerdrError("timeout", returncode=1, kind="timeout")

    outcome = _probe_live_run_terminal_state(ctx, "run-1", hc_runner=_ls_err)
    assert outcome.state == "unknown"

    removed: list[Any] = []
    with pytest.raises(CliError):
        _rollback_spawn(
            RuntimeError("boom"),
            ctx,
            run_id="run-1",
            wt={"worktree": "/wt/bd-1", "branch": "bead/bd-1", "base_branch": "main", "base_commit": "abc"},
            wt_created=False,
            wt_preexisting_dir=True,
            bead_claimed=False,
            label_added=False,
            remove_worktree_fn=lambda *a, **kw: removed.append((a, kw)) or {},
        )
    assert removed == []


def test_f051_cutover_refuses_spawn_when_source_kill_unconfirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    tgt = ResolvedTarget(
        canon_terminal="core:local-a/t1",
        route_terminal="t1",
        bare_id="t1",
        src_machine="core:local-a",
        src_hc_on=None,
        detail={"state": "live"},
        run={"id": "r1", "status": "running"},
        labels={},
        src_harness="claude",
        source_cwd="/repo",
        cwds=["/repo"],
        fg_argv=[],
        pid=1,
        fg_pid=1,
        is_lead=False,
        is_persistent=False,
        bead_id="bd-1",
        project="proj",
        lead_addr="",
        title="",
        agent_slug="coder",
        is_live=True,
    )
    prep = SimpleNamespace(
        target=tgt,
        is_lead=False,
        is_persistent=False,
        profile=_make_agent(),
        bead_id="bd-1",
        dest_hc_on=None,
        dest_machine="core:local-a",
        dest_machine_display="local",
        dest_repo="/repo",
        project="proj",
        lead_addr_for_spawn="",
        parent_addr_for_spawn="",
        bypass_permissions=False,
        title="",
        target_harness="claude",
    )
    spawned = False
    monkeypatch.setattr(
        move_cmd, "stop_run_or_terminal", lambda **_kw: {"killed_terminal": False, "kill_note": "denied"}
    )
    monkeypatch.setattr(move_cmd, "hc_get", lambda *_a, **_kw: {"address": "t1", "state": "live"})
    monkeypatch.setattr(move_cmd, "spawn_agent", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("spawned")))
    req = SimpleNamespace(
        hub_client=SimpleNamespace(),
        bd_client=None,
        cfg=TeamConfig(),
        hc_runner=None,
        cmd_runner=None,
        agent_dirs=None,
        launch_probe_delay_sec=0.0,
    )
    with pytest.raises(CliError) as exc:
        move_cmd._execute_cutover_one(prep, {}, {"mode": "fast_path"}, req, _id_ctx("core:local-a"))  # type: ignore[arg-type]
    assert exc.value.payload["error"] == "cutover_source_kill_failed"
    assert exc.value.payload["replacement_spawned"] is False
    assert not spawned


# ---------------------------------------------------------------------------
# INV-CLI-07: F-006, F-032, F-035, F-049, F-050
# ---------------------------------------------------------------------------


def test_f006_complete_post_merge_reopen_persists_review_and_requested_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, hub_machine="core:local-a", start_scheduler=False
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = _RecordingBd()
    bd.issues["bd-1"] = {"id": "bd-1", "title": "T", "status": "closed", "labels": ["stage:review"]}
    run = hub.create_run_intent("bd-1", "coder", "core:local-a", project="proj", terminal="core:local-a/t1")
    hub.update_run(run["id"], status="running")
    monkeypatch.setattr(
        complete_cmd,
        "handle_closed_bead_on_complete",
        lambda **_kw: ({"unmerged": True, "comment": "unmerged commits remain"}, None, "bead/bd-1"),
    )

    def _hc_complete(argv: list[str], **_kw: Any) -> Any:
        if argv[:3] == ["hc", "server", "status"]:
            return SimpleNamespace(
                returncode=0, stdout=json.dumps({"core": {"id": "local-a", "name": "local"}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"machines": []}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"machines": [], "terminals": []}), stderr="")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    res = complete_cmd.complete_bead(
        complete_cmd.CompleteRequest(
            bead_id="bd-1",
            outcome="done",
            verify_cmd="true",
            verify_exit_code=0,
            cfg=TeamConfig(),
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            run_id=run["id"],
            hc_runner=_hc_complete,
        )
    )
    assert res["outcome"] == "review"
    handoffs = hub.list_handoffs(bead_id="bd-1")
    assert handoffs[0]["outcome"] == "review"
    assert handoffs[0]["requested_outcome"] == "done"


def test_f032_and_f035_merge_queue_bounce_strips_all_stage_labels_and_keeps_lease_on_close_err() -> None:
    bd = _RecordingBd(close_error=BeadsError(502, "bd down"))
    bd.issues["bd-1"] = {"id": "bd-1", "labels": ["stage:review", "stage:custom", "failed", "bug"]}
    _update_bead_on_bounce(
        bd,
        bead_id="bd-1",
        bounced_to="core:a/t1",
        phase="verify",
        error_code="e",
        error="err",
        conflict_files=[],
        output_excerpt="",
    )
    assert bd.removed_labels == [("bd-1", ["stage:review", "stage:custom", "failed"])]

    released: list[str] = []

    class _FakeStore:
        def release_bead_lease(self, bead_id: str, **_kw: Any) -> None:
            released.append(bead_id)

    res = finalize_merged_bead(
        _FakeStore(),
        {"bead_id": "bd-1", "run_id": "r1", "branch": "b", "base_branch": "main", "close_on_merge": True},
        merge_commit="abcdef123456",
        verify_cmd="pytest",
        bd_client=bd,
    )
    assert res["closed"] is False
    assert res["finalization_incomplete"] is True
    assert "bd down" in res["close_error"]
    assert released == []


def test_f049_merge_queue_enforces_require_verification() -> None:
    enqueued = False

    class _FakeHub:
        def get_run(self, _rid: str) -> dict[str, Any]:
            return {"id": "r1", "bead_id": "bd-1", "branch": "bead/bd-1", "repo": "/repo"}

        def list_handoffs(self, **_kw: Any) -> list[dict[str, Any]]:
            return []

        def enqueue_merge_queue(self, **_kw: Any) -> dict[str, Any]:
            nonlocal enqueued
            enqueued = True
            return {}

    ctx = SimpleNamespace(cfg=TeamConfig(), hub_client=_FakeHub(), bd_client=None, hc_runner=None, cmd_runner=None)
    args = SimpleNamespace(
        target_id="r1",
        json=True,
        queue=True,
        dry_run=False,
        into="main",
        verify_cmd="none",
        allow_unverified=False,
        require_verification=True,
        close=False,
        yes=False,
    )
    with pytest.raises(CliError) as exc:
        merge_cmd._cmd_merge(args, ctx)  # type: ignore[arg-type]
    assert exc.value.payload["error"] == "verification_required"
    assert enqueued is False


def test_f050_max_hops_reports_label_failure_truthfully(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, hub_machine="core:local-a", start_scheduler=False
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    r1 = hub.create_run_intent("bd-1", "coder", "core:local-a", terminal="core:local-a/t1", lead_addr="core:local-a/t0")
    hub.update_run(r1["id"], status="running", hops=5, max_hops=5)
    bd = _RecordingBd(label_error=CoreBeadsError(502, "bd unavailable"))
    monkeypatch.setenv("HC_TERMINAL_ID", "core:local-a/t2")

    def _hc(argv: list[str], **_kw: Any) -> Any:
        if argv[:3] == ["hc", "server", "status"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "local-a", "name": "local"}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            data = {
                "terminals": [
                    {"address": "t1", "state": "live", "status": "idle"},
                    {"address": "t2", "state": "live", "status": "idle"},
                ]
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
        raise AssertionError(f"unexpected {argv}")

    with pytest.raises(CliError) as exc:
        send_message(
            target="core:local-a/t1",
            message="hi",
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=_hc,
            hub_machine="core:local-a",
            kind="request",
            run_id=r1["id"],
            bead_id="bd-1",
            identity_ctx=_id_ctx("core:local-a"),
        )
    assert "failed to label bead" in str(exc.value)
    assert "labeled bead stage:needs-human" not in str(exc.value)
    assert exc.value.payload["labeled_needs_human"] is False
    assert "bd unavailable" in exc.value.payload["label_error"]


# ---------------------------------------------------------------------------
# INV-CLI-17: C-230, C-250 + C-233
# ---------------------------------------------------------------------------


def test_c230_drain_limit_1_delivers_oldest_message_fifo(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, hub_machine="core:local-a", start_scheduler=False
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    m1 = hub.post_message("core:local-a/t0", "core:local-a/t1", "FIRST", status="queued")
    m2 = hub.post_message("core:local-a/t0", "core:local-a/t1", "SECOND", status="queued")
    m3 = hub.post_message("core:local-a/t0", "core:local-a/t1", "THIRD", status="queued")

    def _hc(argv: list[str], **_kw: Any) -> Any:
        if argv[:3] == ["hc", "server", "status"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "local-a", "name": "local"}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            data = {"terminals": [{"address": "t1", "state": "live", "status": "idle"}]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
        raise AssertionError(f"unexpected {argv}")

    sent: list[str] = []
    res = drain_local_messages_once(
        hub,
        hc_runner=_hc,
        hc_sender=lambda _a, body: sent.append(body) or True,
        limit=1,
        identity_ctx=_id_ctx("core:local-a"),
    )
    assert sent == ["FIRST"]
    assert [m["id"] for m in res["delivered"]] == [m1["id"]]
    with pytest.raises(HubError) as exc:
        hub.claim_message(m3["id"], owner="other", require_fifo=True)
    assert exc.value.status_code == 409
    assert "earlier_queued_message_exists" in str(exc.value)
    assert hub.claim_message(m2["id"], owner="other", require_fifo=True)["id"] == m2["id"]


def test_c250_recipient_pending_check_filters_by_to_addr_and_asc() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeHub:
        def list_messages(self, **kw: Any) -> list[dict[str, Any]]:
            calls.append(kw)
            if kw.get("status") == "queued" and kw.get("to_addr") == "core:local-a/t1":
                return [{"id": "m1", "to_addr": "core:local-a/t1", "status": "queued"}]
            return []

    found = _recipient_has_pending_messages(
        hub_client=_FakeHub(),  # type: ignore[arg-type]
        index=None,
        canonical_to="core:local-a/t1",
        resolved_target="t1",
        logged_to_addr="core:local-a/t1",
        resolved_run=None,
        hub_machine="core:local-a",
    )
    assert found is True
    assert calls[0] == {"status": "queued", "to_addr": "core:local-a/t1", "limit": 1, "order": "asc"}


def test_c233_retarget_member_delivery_forwards_to_run_id() -> None:
    seen: list[dict[str, Any]] = []

    class _FakeHub:
        def retarget_delivery(
            self, from_terminals: Any, to_terminal: str, to_machine: str = "", **kw: Any
        ) -> dict[str, Any]:
            seen.append({"from": list(from_terminals), "to": to_terminal, "machine": to_machine, **kw})
            return {"messages": 1, "questions": 0}

    retarget_member_delivery(
        old_aliases=["core:a/t1"],
        new_terminal="core:b/t2",
        dest_machine="core:b",
        to_run_id="run-new-2",
        project="proj",
        hub_client=_FakeHub(),  # type: ignore[arg-type]
    )
    assert seen == [
        {"from": ["core:a/t1"], "to": "core:b/t2", "machine": "core:b", "to_run_id": "run-new-2", "project": "proj"}
    ]
