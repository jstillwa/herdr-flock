"""Regression tests for `--space` verification hardening (live `space` field, prefixed labels, single probe)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from herdr_team._herdr_space_adopt import (
    resolve_herdr_space_labels,
    verify_explicit_herdr_space,
    verify_spawned_space_attachment,
)
from herdr_team.commands._teams_batches import resolve_lead_launch_target
from herdr_team.commands.teams import launch_team
from herdr_team.identity import discover_identity_context
from herdr_team.teams import TeamMember, TeamPreset
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import _setup_team_launch_env

SPACE_A = "sp" + "a" * 32
SPACE_B = "sp" + "b" * 32
REMOTE_ALIAS = "dev-box-01"
REMOTE_MACHINE = {"id": "dev-box-01-core", "name": REMOTE_ALIAS, "state": "connected"}


def _space_terminal(address: str, space_label: str, *, live_space: str | None = None) -> dict[str, Any]:
    term: dict[str, Any] = {
        "address": address,
        "name": "",
        "state": "live",
        "status": "idle",
        "cwd": "/home/dev/scratch",
        "program": {"shell": True},
        "labels": {"herdr.space": space_label, "herdr.tab": "tb" + "1" * 32},
    }
    if live_space is not None:
        term["space"] = live_space
    return term


def _space_label_queries(hc: RealisticHcRunner) -> list[str]:
    return [c[c.index("--label") + 1] for c in hc.calls if c[:2] == ["hc", "ls"] and "--label" in c]


def _fail_on_any_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
    del input_text, cwd
    raise AssertionError(f"unexpected hc call: {argv}")


def test_verify_spawned_space_attachment_prefers_live_space_over_echoed_label() -> None:
    hc = RealisticHcRunner([_space_terminal("t9", SPACE_B, live_space=SPACE_A)])
    assert verify_spawned_space_attachment("t9", SPACE_B, hc_runner=hc) is False


def test_verify_spawned_space_attachment_accepts_machine_prefixed_live_space() -> None:
    hc = RealisticHcRunner([_space_terminal("t9", SPACE_A, live_space=f"local/{SPACE_B}")])
    assert verify_spawned_space_attachment("t9", SPACE_B, hc_runner=hc) is True


def test_verify_spawned_space_attachment_falls_back_to_label_when_live_space_empty() -> None:
    hc = RealisticHcRunner([_space_terminal("t9", SPACE_B, live_space="")])
    assert verify_spawned_space_attachment("t9", SPACE_B, hc_runner=hc) is True


def test_verify_explicit_space_queries_route_prefixed_label_without_hc_get() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", f"{REMOTE_ALIAS}/{SPACE_B}")],
        machines=[REMOTE_MACHINE],
    )
    bare = verify_explicit_herdr_space(
        raw_space_id=SPACE_B,
        hc_on=REMOTE_ALIAS,
        identity_ctx=discover_identity_context(hc_runner=hc),
        hc_runner=hc,
    )
    assert bare == SPACE_B
    assert _space_label_queries(hc) == [f"herdr.space={SPACE_B}", f"herdr.space={REMOTE_ALIAS}/{SPACE_B}"]
    # F-031: when `hc ls` omits inline `space`, confirm the single label-matched candidate via `hc get`.
    assert [c for c in hc.calls if c[:2] == ["hc", "get"]] == [["hc", "get", f"{REMOTE_ALIAS}/t3", "--json"]]


def test_verify_explicit_space_trusts_inline_live_space_from_hc_ls_without_hc_get() -> None:
    term = _space_terminal("t5", SPACE_A, live_space=SPACE_B)
    term["labels"] = {}
    hc = RealisticHcRunner([term])
    bare = verify_explicit_herdr_space(
        raw_space_id=SPACE_B, hc_on=None, identity_ctx=discover_identity_context(hc_runner=hc), hc_runner=hc
    )
    assert bare == SPACE_B
    assert not any(c[:2] == ["hc", "get"] for c in hc.calls)


def test_resolve_labels_with_verified_space_makes_no_hc_calls() -> None:
    labels = resolve_herdr_space_labels(
        is_lead=True,
        effective_parent="",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/repos/acme-api",
        hc_on=None,
        hc_runner=_fail_on_any_hc,
        explicit_space_id=SPACE_B,
        space_verified=True,
    )
    assert labels["herdr.space"] == SPACE_B


def _preset(**overrides: Any) -> TeamPreset:
    base: dict[str, Any] = {
        "slug": "squad",
        "name": "Squad",
        "lead": "lead-one",
        "default_machine": "local",
        "members": [
            TeamMember(agent="lead-one", role="Orchestrator", machine="lead-box", auto_spawn=True),
            TeamMember(agent="worker-one", role="Implementer", auto_spawn=True),
        ],
    }
    base.update(overrides)
    return TeamPreset(**base)


@pytest.mark.parametrize(
    ("mode", "on", "overrides", "bead_id", "expected"),
    [
        ("team", None, {}, None, (True, "lead-box")),
        ("team", None, {"lead-one": {"machine": "ov-box"}}, None, (True, "ov-box")),
        ("lead", None, {}, None, (True, "local")),
        ("lead", "cli-box", {"lead-one": {"machine": "ov-box"}}, None, (True, "ov-box")),
        ("lead", "cli-box", {"lead-one": {"machine": "default"}}, None, (True, "cli-box")),
        ("fanout", None, {}, None, (True, "lead-box")),
        ("fanout", None, {}, "bd-1", (False, None)),
    ],
)
def test_resolve_lead_launch_target_matches_each_launch_mode(
    mode: str, on: str | None, overrides: dict[str, dict[str, Any]], bead_id: str | None, expected: tuple[Any, ...]
) -> None:
    assert resolve_lead_launch_target(mode, _preset(), on, overrides, bead_id) == expected


@pytest.fixture
def team_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    env = _setup_team_launch_env(tmp_path, monkeypatch)
    env["hc"].next_term_idx = 10
    try:
        yield env
    finally:
        env["hub"].close()
        env["app"].state.store.close()


@pytest.mark.parametrize("mode", ["team", "lead"])
def test_launch_team_verifies_space_once_per_launch(team_env: dict[str, Any], mode: str) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.terminals.append(_space_terminal("t5", SPACE_B))

    res = launch_team(
        slug="squad",
        mode=mode,
        space=SPACE_B,
        cfg=team_env["cfg"],
        hub_client=team_env["hub"],
        bd_client=team_env["bd"],
        on="local",
        hc_runner=hc,
        agent_dirs=[team_env["agents_dir"]],
        team_dirs=[team_env["teams_dir"]],
    )

    assert _space_label_queries(hc) == [f"herdr.space={SPACE_B}"]
    assert "space_warning" not in res
