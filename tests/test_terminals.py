"""Unit tests for canonical terminal lookup, matching, and dispatch helpers."""

from __future__ import annotations

from typing import Any

import pytest

from herdr_team.dispatch import (
    build_assign_brief,
    build_spawn_brief,
    build_team_launch_cmd,
    build_temp_spawn_cmd,
    claim_persistent_member,
    select_persistent_target,
)
from herdr_team.identity import TargetUnresolvedError
from herdr_team.terminals import (
    TerminalIndex,
    collect_live_persistent_terminals,
    extract_status,
    format_terminal_addr,
    is_live_terminal,
    local_send_addr,
    match_run_by_terminal,
    resolve_message_target,
    visible_machines_from_snapshot,
)


def _realistic_snapshot() -> dict[str, Any]:
    """Mirror real `hc ls --all --json` output: omits `labels` and `local_machine`."""
    return {
        "machines": [
            {"name": "remote-worker", "state": "connected"},
            {"name": "offline-node", "state": "disconnected"},
        ],
        "terminals": [
            {"address": "t1", "name": "planner-lead", "state": "finished", "exit_code": 1},
            {"address": "t2", "name": "planner-lead", "state": "live", "status": "idle"},
            {"address": "t3", "name": "coder-alpha1", "state": "live", "status": "done"},
            {
                "address": "t4",
                "name": "reviewer-99a",
                "state": "live",
                "status": {"state": "blocked", "msg": "Confirm?"},
                "turn": 4,
            },
            {
                "address": "remote-worker/t10",
                "name": "coder-rem",
                "state": "live",
                "status": "working",
                "turn": 2,
            },
            {
                "address": "remote-worker/t11",
                "name": "dead-remote",
                "state": "finished",
                "exit_code": 0,
            },
        ],
    }


def test_match_live_first_address_name_and_local_prefix_inference() -> None:
    snap = _realistic_snapshot()
    idx = TerminalIndex.from_snapshot(snap, hub_machine="hub-box", hostname="hub-box.local")

    # Live-first over finished when both share name "planner-lead"
    m_name = idx.match("planner-lead")
    assert m_name is not None
    assert m_name["address"] == "t2"

    # Finished terminal is returned only when live_only=False and no live match exists
    assert idx.match("dead-remote", live_only=True) is None
    m_dead = idx.match("dead-remote", live_only=False)
    assert m_dead is not None
    assert m_dead["address"] == "remote-worker/t11"

    # Exact address & <machine>/<address>
    assert idx.match("t3")["address"] == "t3"  # type: ignore[index]
    assert idx.match("remote-worker/t10")["address"] == "remote-worker/t10"  # type: ignore[index]

    # Bare name & <machine>/<name> on remote machine
    assert idx.match("coder-rem")["address"] == "remote-worker/t10"  # type: ignore[index]
    assert idx.match("remote-worker/coder-rem")["address"] == "remote-worker/t10"  # type: ignore[index]

    # Local-machine prefix inference when `local_machine` is omitted from `hc ls`
    assert idx.match("hub-box/t3")["address"] == "t3"  # type: ignore[index]
    assert idx.match("hub-box/planner-lead")["address"] == "t2"  # type: ignore[index]
    assert idx.match("local/t3")["address"] == "t3"  # type: ignore[index]

    # Unknown prefix must NEVER match bare local terminals!
    assert idx.match("workstation-1/t3") is None
    assert idx.match("remote-worker/t3") is None
    assert idx.match("offline-node/t3") is None

    # Disambiguates exact bare vs machine-prefixed when both exist
    ambig_snap = {
        "machines": [{"name": "remote-worker", "state": "connected"}],
        "terminals": [
            {"address": "remote-worker/t1", "state": "live", "status": "done"},
            {"address": "t1", "state": "live", "status": "working"},
        ],
    }
    ambig_idx = TerminalIndex.from_snapshot(ambig_snap, hostname="laptop")
    assert ambig_idx.status_of("t1") == "working"
    assert ambig_idx.status_of("remote-worker/t1") == "done"


def test_resolve_target_human_lead_direct_slug_prefix_and_no_cross_project_leakage() -> None:
    snap = _realistic_snapshot()
    active_runs = [
        {
            "id": "run-lead-alpha",
            "agent": "planner",
            "project": "alpha",
            "machine": "hub-box",
            "terminal": "hub-box/t2",
            "lead_addr": "",
            "is_temp": False,
            "status": "running",
            "updated_at": "2026-11-26T10:00:00Z",
        },
        {
            "id": "run-coder-alpha",
            "agent": "coder",
            "project": "alpha",
            "machine": "hub-box",
            "terminal": "hub-box/t3",
            "lead_addr": "hub-box/t2",
            "is_temp": False,
            "status": "running",
            "updated_at": "2026-11-26T10:01:00Z",
        },
        {
            "id": "run-coder-beta",
            "agent": "coder",
            "project": "beta",
            "machine": "remote-worker",
            "terminal": "remote-worker/t10",
            "lead_addr": "remote-worker/t99",
            "is_temp": False,
            "status": "running",
            "updated_at": "2026-11-26T10:05:00Z",
        },
    ]
    idx = TerminalIndex.from_snapshot(
        snap,
        local_machine_hint="hub-box",
        hub_machine="hub-box",
        active_runs=active_runs,
        hostname="hub-box",
    )

    # 1. "human" passthrough
    assert idx.resolve_target("human", project="alpha") == ("human", "human")

    # 2. Direct live terminal (bare -> canonicalizes via active_runs / hub_machine)
    assert idx.resolve_target("t3", project="alpha") == ("t3", "hub-box/t3")
    assert idx.resolve_target("remote-worker/t10", project="beta") == (
        "remote-worker/t10",
        "remote-worker/t10",
    )

    # 3. "lead" / "orchestrator" via resolved_run["lead_addr"] or lead_env or active lead run
    worker_run = {"id": "w1", "project": "alpha", "lead_addr": "hub-box/t2"}
    assert idx.resolve_target("lead", project="alpha", resolved_run=worker_run) == ("t2", "hub-box/t2")
    assert idx.resolve_target("orchestrator", project="alpha", lead_env="hub-box/t2") == (
        "t2",
        "hub-box/t2",
    )
    assert idx.resolve_target("lead", project="alpha") == ("t2", "hub-box/t2")

    # 4. Project-scoped agent slug resolution
    assert idx.resolve_target("coder", project="alpha") == ("t3", "hub-box/t3")
    assert idx.resolve_target("coder", project="beta") == ("remote-worker/t10", "remote-worker/t10")

    # 5. Unlabeled terminal with no active run MUST fail closed for explicit project="alpha" (F-039),
    #    resolve when project="", and resolve for project="alpha" once project metadata is present.
    with pytest.raises(TargetUnresolvedError):
        idx.resolve_target("reviewer", project="alpha")
    assert idx.resolve_target("reviewer", project="") == ("t4", "hub-box/t4")
    for term in snap["terminals"]:
        if term.get("address") == "t4":
            term["labels"] = {**(term.get("labels") or {}), "team.project": "alpha"}
    assert idx.resolve_target("reviewer", project="alpha") == ("t4", "hub-box/t4")

    # 6. Strict zero cross-project leakage: project="gamma" MUST fail closed instead of falling back to raw token
    with pytest.raises(TargetUnresolvedError):
        idx.resolve_target("coder", project="gamma")
    # Also test prefix rejection when terminal carries explicit project run or label
    snap_labeled = {
        "machines": [],
        "terminals": [
            {
                "address": "t20",
                "name": "security-beta1",
                "state": "live",
                "status": "idle",
                "labels": {"team.project": "beta", "team.agent": "security"},
            }
        ],
    }
    idx_labeled = TerminalIndex.from_snapshot(snap_labeled, hub_machine="hub-box", hostname="hub-box")
    assert idx_labeled.resolve_target("security", project="beta") == ("t20", "hub-box/t20")
    with pytest.raises(TargetUnresolvedError):
        idx_labeled.resolve_target("security", project="gamma")


def test_status_canonical_local_send_same_terminal_and_find_shepherd() -> None:
    snap = _realistic_snapshot()
    idx = TerminalIndex.from_snapshot(
        snap,
        local_machine_hint="hub-box",
        hub_machine="hub-box",
        hostname="hub-box",
    )

    assert idx.status_of("t2") == "idle"
    assert idx.status_of("hub-box/t3") == "done"
    assert idx.status_of("t4") == "blocked"
    assert idx.status_of("t1") is None  # finished excluded when live_only=True
    assert idx.status_of("missing") is None

    assert extract_status(snap["terminals"][3]) == ("blocked", 4, "")
    assert extract_status({"status": None, "report": {"state": "error", "msg": "auth failed"}, "turn": 2}) == (
        "error",
        2,
        "auth failed",
    )

    assert idx.canonical_addr({"address": "t2"}) == "hub-box/t2"
    assert idx.canonical_addr({"address": "t99"}) == "hub-box/t99"
    assert (
        TerminalIndex.from_snapshot(snap).canonical_addr(
            {"address": "t99"},
            requested_target="edge-box/t99",
        )
        == "edge-box/t99"
    )
    assert idx.canonical_addr({"address": "remote-worker/t10"}) == "remote-worker/t10"

    assert idx.local_send_addr("hub-box/t2") == "t2"
    assert idx.local_send_addr({"address": "hub-box/t2"}) == "t2"
    assert idx.local_send_addr("remote-worker/t10") == "remote-worker/t10"
    assert local_send_addr("local/t1", "local") == "t1"
    assert format_terminal_addr("t5", "remote-worker") == "remote-worker/t5"
    assert format_terminal_addr("t5", "local") == "t5"

    # same_terminal comparisons
    assert idx.same_terminal("t2", "hub-box/t2") is True
    assert idx.same_terminal("local/t2", "t2") is True
    assert idx.same_terminal("local/t2", "hub-box/t2") is True
    assert idx.same_terminal("remote-worker/t2", "t2") is False
    assert idx.same_terminal("t2", "t3") is False

    # find_shepherd prefers live idle/working/running over done/empty and ignores finished/exited
    shepherd_snap = {
        "terminals": [
            {"address": "t1", "name": "shepherd", "state": "finished", "status": "idle"},
            {"address": "t2", "name": "shepherd", "state": "live", "status": "exited"},
            {"address": "t3", "name": "shepherd", "state": "live", "status": "done"},
            {"address": "t4", "name": "shepherd", "state": "live", "status": "idle"},
        ]
    }
    assert TerminalIndex.from_snapshot(shepherd_snap).find_shepherd(label_filtered=False)["address"] == "t4"  # type: ignore[index]

    # With label_filtered=True (from `hc ls --label team.shepherd=1`, which omits labels)
    filtered_snap = {
        "terminals": [
            {"address": "t8", "name": "custom-shep", "state": "live", "status": "working"},
            {"address": "t9", "name": "custom-shep-2", "state": "live", "status": "done"},
        ]
    }
    assert TerminalIndex.from_snapshot(filtered_snap).find_shepherd(label_filtered=False) is None
    assert TerminalIndex.from_snapshot(filtered_snap).find_shepherd(label_filtered=True)["address"] == "t8"  # type: ignore[index]


def test_visible_machines_resolve_message_target_and_dispatch_helpers() -> None:
    snap = {
        "local_machine": "hub-box",
        "machines": [
            {"name": "remote-worker", "state": "connected"},
            {"name": "offline-node", "state": "disconnected"},
        ],
        "terminals": [
            {"address": "t2", "name": "lead-1", "state": "live", "status": "idle"},
            {"address": "remote-worker/t10", "name": "coder-rem", "state": "live", "status": "working"},
        ],
    }
    local_m, visible = visible_machines_from_snapshot(snap)
    assert local_m == "hub-box"
    assert visible == {"hub-box", "remote-worker"}

    # Bare name + qualified addr map to the exact same fairness key
    tm1, tk1, send1, mt1 = resolve_message_target({"to_addr": "lead-1"}, snap, hub_machine="hub-box")
    tm2, tk2, send2, mt2 = resolve_message_target({"to_addr": "hub-box/t2"}, snap, hub_machine="hub-box")
    assert (tm1, tk1, send1) == ("hub-box", "hub-box/t2", "t2")
    assert (tm2, tk2, send2) == ("hub-box", "hub-box/t2", "t2")
    assert mt1 is not None and mt2 is not None and mt1["address"] == mt2["address"]

    # Persistent collection + assign selection ranking
    runs = [
        {
            "id": "r-alpha",
            "agent": "coder",
            "project": "alpha",
            "machine": "hub-box",
            "terminal": "hub-box/t2",
            "is_temp": False,
            "status": "running",
        },
        {
            "id": "r-beta",
            "agent": "coder",
            "project": "beta",
            "machine": "remote-worker",
            "terminal": "remote-worker/t10",
            "is_temp": False,
            "status": "running",
        },
    ]
    pool = collect_live_persistent_terminals(snap, runs)
    picked = select_persistent_target(
        pool, snap, agent="coder", project="alpha", on_machine=None, default_machine="hub-box"
    )
    assert picked is not None
    assert picked["terminal"] == "t2"

    # Dispatch command builders
    assert build_temp_spawn_cmd(
        "coder",
        "Audit tests",
        machine="hub-box",
        repo="/srv/repo",
        project="alpha",
        bypass_permissions=True,
    ) == [
        "spawn",
        "--task",
        "Audit tests",
        "--on",
        "hub-box",
        "--repo",
        "/srv/repo",
        "--project",
        "alpha",
        "--bypass-permissions",
        "--json",
        "--",
        "coder",
    ]
    assert build_team_launch_cmd(
        "core",
        "Ship release",
        machine="hub-box",
        project="alpha",
    ) == [
        "teams",
        "launch",
        "--task",
        "Ship release",
        "--on",
        "hub-box",
        "--project",
        "alpha",
        "--json",
        "--",
        "core",
    ]
    brief = build_assign_brief("bd-9", {"title": "Fix bug", "description": "Details"}, note="Urgent")
    assert "Assigned bead bd-9: Fix bug" in brief
    assert "Note: Urgent" in brief
    spawn_brief = build_spawn_brief("bd-9", {"title": "Fix bug", "description": "S" * 1300}, extra="Extra focus")
    assert "Work on bead bd-9: Fix bug." in spawn_brief
    assert "Description:\n" + ("S" * 1197) + "..." in spawn_brief
    assert "S" * 1201 not in spawn_brief
    assert "Extra focus" in spawn_brief
    assert "team beads show bd-9" in spawn_brief
    assert is_live_terminal({"state": "live", "status": "idle"}) is True
    assert is_live_terminal({"state": "finished", "status": "idle"}) is False
    assert is_live_terminal({"state": "live", "status": "exited"}) is False


def test_resolve_target_bare_name_does_not_bypass_project_scoping() -> None:
    snap = {
        "machines": [],
        "terminals": [
            {
                "address": "t1",
                "name": "coder",
                "state": "live",
                "status": "idle",
                "labels": {"team.project": "alpha"},
            },
            {
                "address": "t2",
                "name": "coder-beta1",
                "state": "live",
                "status": "idle",
                "labels": {"team.project": "beta"},
            },
        ],
    }
    idx = TerminalIndex.from_snapshot(snap, hub_machine="hub-box", hostname="hub-box")

    assert idx.resolve_target("coder", project="beta") == ("t2", "hub-box/t2")
    with pytest.raises(TargetUnresolvedError):
        idx.resolve_target("coder", project="gamma")
    assert idx.resolve_target("coder", project="alpha") == ("t1", "hub-box/t1")
    # Direct address still works across projects
    assert idx.resolve_target("t1", project="beta") == ("t1", "hub-box/t1")


def test_bare_local_addr_never_matches_remote_run_and_hostname_gated_against_remote_machines() -> None:
    snap = {
        "machines": [{"name": "remote-worker", "state": "connected"}],
        "terminals": [
            {"address": "remote-worker/t1", "name": "worker-rem", "state": "live", "status": "idle"},
            {"address": "t1", "name": "worker-loc", "state": "live", "status": "idle"},
        ],
    }
    active_runs = [
        {
            "id": "run-remote",
            "agent": "coder",
            "machine": "remote-worker",
            "terminal": "remote-worker/t1",
            "status": "running",
        },
        {
            "id": "run-local",
            "agent": "coder",
            "machine": "hub-box",
            "terminal": "hub-box/t1",
            "status": "running",
        },
    ]
    idx = TerminalIndex.from_snapshot(
        snap,
        hub_machine="hub-box",
        active_runs=active_runs,
        hostname="hub-box",
    )
    assert idx.canonical_addr({"address": "t1"}) == "hub-box/t1"
    assert match_run_by_terminal(active_runs[:1], "t1", hub_machine="hub-box") is None

    # Hostname matching a known remote machine when local_machine is hub-box must NOT become local alias
    snap_host = {
        "local_machine": "hub-box",
        "machines": [{"name": "my-laptop", "state": "connected"}],
        "terminals": [
            {"address": "t1", "name": "worker", "state": "live", "status": "idle"},
            {"address": "my-laptop/t1", "name": "worker", "state": "live", "status": "idle"},
        ],
    }
    idx_host = TerminalIndex.from_snapshot(
        snap_host,
        hub_machine="hub-box",
        hostname="my-laptop",
    )
    assert idx_host.same_terminal("t1", "my-laptop/t1") is False
    matched_remote = idx_host.match("my-laptop/worker")
    assert matched_remote is not None
    assert matched_remote["address"] == "my-laptop/t1"


def test_narrowed_remote_suffix_shadowing_status_fallback_and_claim_member() -> None:
    # 1. Exited bare local t1 run must NOT match live remote-worker/t1 in find_for_run
    snap_exited = {
        "local_machine": "hub-box",
        "machines": [{"name": "remote-worker", "state": "connected"}],
        "terminals": [
            {"address": "t1", "name": "local-dead", "state": "finished", "exit_code": 0},
            {"address": "remote-worker/t1", "name": "rem-live", "state": "live", "status": "idle"},
        ],
    }
    idx_exited = TerminalIndex.from_snapshot(snap_exited, hub_machine="hub-box", hostname="hub-box")
    assert idx_exited.find_for_run({"id": "r-dead", "terminal": "t1"}, live_only=True) is None
    # live_only=False match("t1") finds finished local t1 before remote-worker/t1
    m_fin = idx_exited.match("t1", live_only=False)
    assert m_fin is not None
    assert m_fin["address"] == "t1"

    # 2. <local_alias>/<t_bare>: exact addr == t_bare takes priority over name == t_bare
    snap_shadow = {
        "local_machine": "hub-box",
        "terminals": [
            {"address": "t2", "name": "t1", "state": "live", "status": "working"},
            {"address": "t1", "name": "real-t1", "state": "live", "status": "idle"},
        ],
    }
    idx_shadow = TerminalIndex.from_snapshot(snap_shadow, hub_machine="hub-box", hostname="hub-box")
    m_local = idx_shadow.match("hub-box/t1")
    assert m_local is not None
    assert m_local["address"] == "t1"

    # 3. Empty string status falls back to report.state in status_of
    snap_report = {
        "terminals": [
            {"address": "t5", "state": "live", "status": "", "report": {"state": "error", "msg": "boom"}},
            {"address": "t6", "state": "live", "status": ""},
        ]
    }
    idx_report = TerminalIndex.from_snapshot(snap_report)
    assert idx_report.status_of("t5") == "error"
    assert idx_report.status_of("t6") == ""

    # 4. claim_persistent_member pops matching persistent member from pool
    pool = [
        {
            "agent": "coder",
            "project": "alpha",
            "machine": "local",
            "repo": "/srv/repo-a",
            "terminal": "t1",
            "is_lead": False,
        },
        {
            "agent": "coder",
            "project": "alpha",
            "machine": "local",
            "repo": "/srv/repo-a",
            "terminal": "t2",
            "is_lead": True,
        },
    ]
    claimed = claim_persistent_member(pool, agent="coder", project="alpha", machine="local", prefer_lead=True)
    assert claimed is not None and claimed["terminal"] == "t2"
    assert len(pool) == 1

    # 5. claim_persistent_member rejects cross-repo persistent terminals when target repo differs
    cross_pool = [
        {
            "agent": "coder",
            "project": "",
            "machine": "local",
            "repo": "/srv/repo-a",
            "terminal": "t10",
            "is_lead": True,
        },
        {
            "agent": "coder",
            "project": "",
            "machine": "local",
            "repo": "/srv/repo-b",
            "terminal": "t11",
            "is_lead": True,
        },
    ]
    assert claim_persistent_member(cross_pool, agent="coder", project="", machine="local", repo="/srv/repo-c") is None
    matched_b = claim_persistent_member(cross_pool, agent="coder", project="", machine="local", repo="/srv/repo-b/")
    assert matched_b is not None and matched_b["terminal"] == "t11"
    assert len(cross_pool) == 1

    # collect_live_persistent_terminals records normalized repo from run.repo or term.cwd
    repo_snap = {
        "terminals": [
            {
                "address": "t20",
                "state": "live",
                "cwd": "/srv/cwd-fallback/",
                "labels": {"team.agent": "coder", "team.persistent": "1"},
            },
            {
                "address": "t21",
                "state": "live",
                "cwd": "/srv/other",
                "labels": {"team.agent": "planner", "team.lead": "1", "team.run": "r-21"},
            },
        ]
    }
    repo_runs = [
        {
            "id": "r-21",
            "agent": "planner",
            "machine": "local",
            "repo": "/srv/canonical-repo/",
            "terminal": "t21",
            "is_temp": False,
            "status": "running",
        },
    ]
    collected = collect_live_persistent_terminals(repo_snap, repo_runs)
    by_term = {item["terminal"]: item for item in collected}
    assert by_term["t20"]["repo"] == "/srv/cwd-fallback"
    assert by_term["t21"]["repo"] == "/srv/canonical-repo"


def test_terminal_index_match_run_aliases_remote_bare_prefixed_and_unmatched() -> None:
    snap_explicit_local = {
        "local_machine": "hub-box",
        "machines": [{"name": "remote-worker", "state": "connected"}],
        "terminals": [],
    }
    runs = [
        {"id": "r-loc-pref", "terminal": "hub-box/t1", "machine": "hub-box", "status": "running"},
        {"id": "r-loc-bare", "terminal": "t2", "machine": "local", "status": "running"},
        {"id": "r-loc-alias", "terminal": "local/t3", "machine": "local", "status": "running"},
        {"id": "r-rem-t1", "terminal": "remote-worker/t1", "machine": "remote-worker", "status": "running"},
        {"id": "r-rem-pref", "terminal": "remote-worker/t10", "machine": "remote-worker", "status": "running"},
        {"id": "r-rem-bare", "terminal": "t11", "machine": "remote-worker", "status": "running"},
    ]
    idx = TerminalIndex.from_snapshot(
        snap_explicit_local,
        hub_machine="hub-box",
        active_runs=runs,
        hostname="hub-box",
    )

    # Local matching with explicit local_machine="hub-box" (bare -> hub-box/t1 and local/t3; local/t2 -> bare t2)
    assert idx.match_run("t1")["id"] == "r-loc-pref"  # type: ignore[index]
    assert idx.match_run("t1", machine_hint="hub-box")["id"] == "r-loc-pref"  # type: ignore[index]
    assert idx.match_run("t1", machine_hint="remote-worker")["id"] == "r-rem-t1"  # type: ignore[index]
    assert idx.match_run("t2", machine_hint="remote-worker") is None
    assert idx.match_run("hub-box/t1")["id"] == "r-loc-pref"  # type: ignore[index]
    assert idx.match_run("local/t2")["id"] == "r-loc-bare"  # type: ignore[index]
    assert idx.match_run("t3")["id"] == "r-loc-alias"  # type: ignore[index]
    assert idx.match_run("local/t3")["id"] == "r-loc-alias"  # type: ignore[index]
    # Explicit local_machine="hub-box" keeps "local/" distinct from "hub-box/"
    assert idx.match_run("local/t1") is None

    # Bare remote run (terminal="t11", machine="remote-worker") never matches bare/local queries without allow_remote_bare_suffix
    assert idx.match_run("t11") is None
    assert idx.match_run("t11", machine_hint="hub-box") is None
    assert idx.match_run("t11", machine_hint="remote-worker")["id"] == "r-rem-bare"  # type: ignore[index]
    assert idx.canonical_addr({"address": "t11"}) == "hub-box/t11"

    # When local_machine is omitted (real `hc ls` shape), both "local" and hub_machine are local aliases
    idx_omitted = TerminalIndex.from_snapshot(
        {"machines": [{"name": "remote-worker", "state": "connected"}], "terminals": []},
        hub_machine="hub-box",
        active_runs=runs,
        hostname="hub-box",
    )
    assert idx_omitted.match_run("local/t1")["id"] == "r-loc-pref"  # type: ignore[index]
    assert idx_omitted.match_run("hub-box/t2")["id"] == "r-loc-bare"  # type: ignore[index]
    assert idx_omitted.match_run("hub-box/t3")["id"] == "r-loc-alias"  # type: ignore[index]

    # Remote matching (prefixed query against prefixed and bare remote run)
    assert idx.match_run("remote-worker/t10")["id"] == "r-rem-pref"  # type: ignore[index]
    assert idx.match_run("remote-worker/t11")["id"] == "r-rem-bare"  # type: ignore[index]
    assert idx.match_run("remote-worker/t1")["id"] == "r-rem-t1"  # type: ignore[index]

    # Bare local query MUST NOT match remote run unless machine_hint is explicitly provided
    assert idx.match_run("t10") is None
    assert idx.match_run("t10", machine_hint="remote-worker")["id"] == "r-rem-pref"  # type: ignore[index]

    # Unmatched and empty inputs
    assert idx.match_run("") is None
    assert idx.match_run("   ") is None
    assert idx.match_run("t999") is None
    assert idx.match_run("other-box/t10") is None
    assert idx.match_run("t1", runs=[]) is None

    # Trailing-slash / empty-segment queries must return None for both match and match_run
    idx_trailing = TerminalIndex.from_snapshot(
        {
            "local_machine": "hub-box",
            "machines": [{"name": "remote-worker", "state": "connected"}],
            "terminals": [
                {"address": "t1", "name": "", "state": "live", "status": "idle"},
                {"address": "remote-worker/t10", "name": "", "state": "live", "status": "idle"},
            ],
        },
        hub_machine="hub-box",
        active_runs=[
            {"id": "r-starting", "terminal": "", "machine": "hub-box", "status": "starting"},
            {"id": "r-rem-starting", "terminal": "", "machine": "remote-worker", "status": "starting"},
        ],
    )
    for bad_addr in ("hub-box/", "remote-worker/", "/", "/t1"):
        assert idx_trailing.match(bad_addr) is None
        assert idx_trailing.match_run(bad_addr) is None
    assert not idx_trailing.same_terminal("/t1", "hub-box/t1")
    assert not idx_trailing.same_terminal("hub-box/t1", "/t1")
    assert not idx_trailing.same_terminal("/t1", "t1")

    # find_for_run must NEVER match a live terminal whose friendly name equals run["terminal"]
    idx_name_collision = TerminalIndex.from_snapshot(
        {
            "local_machine": "hub-box",
            "terminals": [{"address": "t99", "name": "t404", "state": "live", "status": "idle"}],
        },
        hub_machine="hub-box",
    )
    assert idx_name_collision.find_for_run({"id": "r-gone", "terminal": "t404"}, live_only=False) is None


def test_three_core_same_t12_conflicting_prefix_ambiguous_names_and_message_run_id_isolation() -> None:
    from herdr_team.identity import (
        IdentityContext,
        InvalidIdentityError,
        TargetAmbiguousError,
        TargetUnresolvedError,
        UnreachableMachineError,
    )

    ctx_a = IdentityContext.from_discovery(
        {"core": {"id": "core-a-111", "name": "laptop-a"}},
        {
            "machines": [
                {"id": "core-b-222", "name": "box-b", "state": "connected"},
                {"id": "core-c-333", "name": "offline-c", "state": "disconnected"},
                {"id": "core-h-999", "name": "hub", "state": "connected"},
            ]
        },
    )
    # Realistic hc ls --all --json omits labels and local_machine; t12 exists on all 3 cores
    raw_ls = {
        "machines": [
            {"name": "box-b", "state": "connected"},
            {"name": "offline-c", "state": "disconnected"},
            {"name": "hub", "state": "connected"},
        ],
        "terminals": [
            {"address": "t12", "name": "planner", "state": "live", "status": "idle"},
            {"address": "box-b/t12", "name": "planner", "state": "live", "status": "working"},
            {"address": "hub/t12", "name": "coder-hub", "state": "live", "status": "done"},
            {"address": "box-b/t99", "name": "remote-only", "state": "live", "status": "idle"},
        ],
    }
    active_runs = [
        {
            "id": "run-a",
            "agent": "planner",
            "project": "alpha",
            "machine": "core:core-a-111",
            "terminal": "core:core-a-111/t12",
            "is_temp": False,
            "status": "running",
        },
        {
            "id": "run-b",
            "agent": "coder",
            "project": "beta",
            "machine": "core:core-b-222",
            "terminal": "core:core-b-222/t12",
            "is_temp": False,
            "status": "running",
        },
        {
            "id": "run-h",
            "agent": "reviewer",
            "project": "alpha",
            "machine": "core:core-h-999",
            "terminal": "core:core-h-999/t12",
            "is_temp": False,
            "status": "running",
        },
    ]
    idx = TerminalIndex.from_snapshot(raw_ls, active_runs=active_runs, identity_ctx=ctx_a)

    # Bare t12 means caller's own core ONLY; remote box-b/t12 and hub/t12 coexist cleanly
    assert idx.resolve_target("t12") == ("t12", "core:core-a-111/t12")
    assert idx.resolve_target("local/t12") == ("t12", "core:core-a-111/t12")
    assert idx.resolve_target("box-b/t12") == ("box-b/t12", "core:core-b-222/t12")
    assert idx.resolve_target("core:core-b-222/t12") == ("box-b/t12", "core:core-b-222/t12")
    assert idx.resolve_target("hub/t12") == ("hub/t12", "core:core-h-999/t12")
    # Bare t99 exists only on box-b -> unresolved on caller's own core!
    with pytest.raises(TargetUnresolvedError):
        idx.resolve_target("t99")

    # Unknown alias or disconnected machine fail explicitly before any hc call
    with pytest.raises(InvalidIdentityError):
        idx.resolve_target("unknown-box/t12")
    with pytest.raises(UnreachableMachineError):
        idx.resolve_target("offline-c/t12")
    with pytest.raises(UnreachableMachineError):
        idx.resolve_target("core:core-c-333/t12")

    # Ambiguous friendly name ("planner" live on both core-a and core-b) fails explicitly
    with pytest.raises(TargetAmbiguousError):
        idx.resolve_target("planner")

    # find_for_run qualifies bare run terminal from recorded canonical machine and rejects conflicts
    assert (
        idx.find_for_run({"id": "r-bare-b", "machine": "core:core-b-222", "terminal": "t12"})["address"]
        == "core:core-b-222/t12"
    )  # type: ignore[index]
    with pytest.raises(InvalidIdentityError):
        idx.find_for_run({"id": "run-a", "machine": "core:core-a-111", "terminal": "core:core-b-222/t12"})
    with pytest.raises(InvalidIdentityError):
        idx.find_for_run({"id": "run-a", "machine": "core:core-a-111", "terminal": "box-b/t12"})

    # resolve_message_target never infers recipient machine from message run_id
    tm, tk, send_a, mt = resolve_message_target(
        {"to_addr": "core:core-b-222/t12", "run_id": "run-a"},
        idx,
        active_runs=active_runs,
        hub_machine="core:core-a-111",
    )
    assert (tm, tk, send_a) == ("core:core-b-222", "core:core-b-222/t12", "box-b/t12")
    assert mt is not None and mt["address"] == "core:core-b-222/t12"
