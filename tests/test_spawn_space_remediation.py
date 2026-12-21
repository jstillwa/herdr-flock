"""Phase 4a remediation regressions for explicit Herdr Space targeting (`--space`).

- `verify_spawned_space_attachment` trusts Herdr's live `space` over an echoed `herdr.space` label.
- `launch_team --space` verifies the space once up front instead of again inside `spawn_worker`.
- `verify_explicit_herdr_space` finds a remote space through its route-prefixed label without
  falling back to per-terminal `hc get` probes.
- `resolve_lead_launch_target` matches the Load Team dialog's Lead precedence in every launch mode
  (same matrix as `tests/test_mod_space_remediation.mjs`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from herdr_team import _herdr_space_adopt as space_adopt
from herdr_team.commands import spawn as spawn_cmd
from herdr_team.commands import teams as teams_cmd
from herdr_team.commands._common import CliError
from herdr_team.commands._teams_batches import resolve_lead_launch_target
from herdr_team.commands.teams import launch_team
from herdr_team.identity import discover_identity_context
from herdr_team.teams import TeamMember, TeamPreset
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import _setup_team_launch_env

SPACE_REQUESTED = "sp" + "d" * 32
SPACE_ACTUAL = "sp" + "e" * 32
REMOTE_ALIAS = "dev-box-01"
REMOTE_MACHINE = {"id": "dev-box-01-core", "name": REMOTE_ALIAS, "state": "connected"}
UNLABELED_REMOTE_TERMINALS = 40


def _terminal(address: str, *, labels: dict[str, str] | None = None, live_space: str | None = None) -> dict[str, Any]:
    term: dict[str, Any] = {
        "address": address,
        "name": "",
        "state": "live",
        "status": "idle",
        "cwd": "/srv/scratch",
        "program": {"shell": True},
        "labels": dict(labels or {}),
    }
    if live_space is not None:
        term["space"] = live_space
    return term


def _space_labels(space_label: str) -> dict[str, str]:
    return {"herdr.space": space_label, "herdr.tab": "tb" + "1" * 32}


def _hc_get_calls(hc: RealisticHcRunner) -> list[list[str]]:
    return [c for c in hc.calls if c[:2] == ["hc", "get"]]


def _hc_ls_calls(hc: RealisticHcRunner) -> list[list[str]]:
    return [c for c in hc.calls if c[:2] == ["hc", "ls"]]


def _space_label_queries(hc: RealisticHcRunner) -> list[str]:
    return [c[c.index("--label") + 1] for c in _hc_ls_calls(hc) if "--label" in c]


# --------------------------------------------------------------------------------------------
# Quality M-2 / Adversary M2: live `space` wins over the echoed `herdr.space` label
# --------------------------------------------------------------------------------------------


def test_attachment_unverified_when_live_space_differs_from_echoed_requested_label() -> None:
    hc = RealisticHcRunner([_terminal("t9", labels=_space_labels(SPACE_REQUESTED), live_space=SPACE_ACTUAL)])
    assert space_adopt.verify_spawned_space_attachment("t9", SPACE_REQUESTED, hc_runner=hc) is False
    assert len(_hc_get_calls(hc)) == 1


def test_attachment_unverified_for_remote_route_when_prefixed_live_space_differs() -> None:
    addr = f"{REMOTE_ALIAS}/t9"
    hc = RealisticHcRunner(
        [_terminal(addr, labels=_space_labels(SPACE_REQUESTED), live_space=f"{REMOTE_ALIAS}/{SPACE_ACTUAL}")],
        machines=[REMOTE_MACHINE],
    )
    assert space_adopt.verify_spawned_space_attachment(addr, SPACE_REQUESTED, hc_runner=hc) is False


def test_attachment_verified_when_live_space_matches_despite_stale_label() -> None:
    addr = f"{REMOTE_ALIAS}/t9"
    hc = RealisticHcRunner(
        [_terminal(addr, labels=_space_labels(SPACE_ACTUAL), live_space=f"{REMOTE_ALIAS}/{SPACE_REQUESTED}")],
        machines=[REMOTE_MACHINE],
    )
    assert space_adopt.verify_spawned_space_attachment(addr, f"{REMOTE_ALIAS}/{SPACE_REQUESTED}", hc_runner=hc) is True


# --------------------------------------------------------------------------------------------
# Adversary M5: remote space found via the route-prefixed label, no per-terminal `hc get` fallback
# --------------------------------------------------------------------------------------------


def _remote_fleet(*, with_space_terminal: bool) -> list[dict[str, Any]]:
    fleet = [_terminal(f"{REMOTE_ALIAS}/u{i:02d}") for i in range(UNLABELED_REMOTE_TERMINALS)]
    if with_space_terminal:
        fleet.append(_terminal(f"{REMOTE_ALIAS}/t-space", labels=_space_labels(f"{REMOTE_ALIAS}/{SPACE_REQUESTED}")))
    return fleet


def test_verify_explicit_remote_space_uses_prefixed_label_without_hc_get_fallback() -> None:
    hc = RealisticHcRunner(_remote_fleet(with_space_terminal=True), machines=[REMOTE_MACHINE])
    bare = space_adopt.verify_explicit_herdr_space(
        raw_space_id=f"{REMOTE_ALIAS}/{SPACE_REQUESTED}",
        hc_on=REMOTE_ALIAS,
        identity_ctx=discover_identity_context(hc_runner=hc),
        hc_runner=hc,
    )
    assert bare == SPACE_REQUESTED
    assert _space_label_queries(hc) == [
        f"herdr.space={SPACE_REQUESTED}",
        f"herdr.space={REMOTE_ALIAS}/{SPACE_REQUESTED}",
    ]
    assert all("--label" in c for c in _hc_ls_calls(hc)), "no unfiltered `hc ls` scan once a label query matched"
    # F-031: when `hc ls` omits inline `space`, confirm the single label-matched candidate via `hc get`.
    assert _hc_get_calls(hc) == [["hc", "get", f"{REMOTE_ALIAS}/t-space", "--json"]]


def test_verify_explicit_remote_space_fallback_probes_stay_bounded_when_no_label_matches() -> None:
    hc = RealisticHcRunner(_remote_fleet(with_space_terminal=False), machines=[REMOTE_MACHINE])
    with pytest.raises(CliError) as excinfo:
        space_adopt.verify_explicit_herdr_space(
            raw_space_id=SPACE_REQUESTED,
            hc_on=REMOTE_ALIAS,
            identity_ctx=discover_identity_context(hc_runner=hc),
            hc_runner=hc,
        )
    assert excinfo.value.payload["error"] == "space_not_found"
    assert len(_hc_get_calls(hc)) <= space_adopt._MAX_SPACE_PROBES < UNLABELED_REMOTE_TERMINALS


def test_auto_space_match_with_identity_ctx_scopes_to_canonical_machine_with_bounded_probes() -> None:
    fleet = [_terminal(f"{REMOTE_ALIAS}/u{i:02d}") for i in range(UNLABELED_REMOTE_TERMINALS)]
    fleet.append(_terminal("t-local", labels=_space_labels(SPACE_ACTUAL)))
    hc = RealisticHcRunner(fleet, machines=[REMOTE_MACHINE])
    ctx = discover_identity_context(hc_runner=hc)
    labels = space_adopt.resolve_herdr_space_labels(
        is_lead=True,
        effective_parent="",
        repo_path="/srv/scratch",
        target_cwd="/srv/scratch",
        hc_on=f"core:{REMOTE_MACHINE['id']}",
        hc_runner=hc,
        identity_ctx=ctx,
    )
    assert labels["herdr.space"] not in {SPACE_ACTUAL, ""}, "a same-cwd local terminal never lends its space"
    gets = _hc_get_calls(hc)
    assert 0 < len(gets) <= space_adopt._MAX_SPACE_PROBES
    assert all(c[2].startswith(f"{REMOTE_ALIAS}/") for c in gets)

    hc_hit = RealisticHcRunner(
        [_terminal(f"{REMOTE_ALIAS}/t-space", labels=_space_labels(f"{REMOTE_ALIAS}/{SPACE_REQUESTED}"))],
        machines=[REMOTE_MACHINE],
    )
    hit = space_adopt.resolve_herdr_space_labels(
        is_lead=True,
        effective_parent="",
        repo_path="/srv/scratch",
        target_cwd="/srv/scratch",
        hc_on=f"core:{REMOTE_MACHINE['id']}",
        hc_runner=hc_hit,
        identity_ctx=discover_identity_context(hc_runner=hc_hit),
    )
    assert hit["herdr.space"] == SPACE_REQUESTED


# --------------------------------------------------------------------------------------------
# Thermonuclear M1 / Adversary M5: `launch_team --space` verifies once, not again in spawn_worker
# --------------------------------------------------------------------------------------------


@pytest.fixture
def team_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    env = _setup_team_launch_env(tmp_path, monkeypatch)
    env["hc"].next_term_idx = 10
    try:
        yield env
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def _spy_space_verification(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count `verify_explicit_herdr_space` calls through every module that can reach it."""
    calls: list[str] = []
    original: Callable[..., str] = space_adopt.verify_explicit_herdr_space

    def _spy(**kwargs: Any) -> str:
        calls.append(str(kwargs.get("raw_space_id") or ""))
        return original(**kwargs)

    for module in (space_adopt, spawn_cmd, teams_cmd):
        monkeypatch.setattr(module, "verify_explicit_herdr_space", _spy)
    return calls


def _lead_space_labels(hc: RealisticHcRunner) -> list[str]:
    values: list[str] = []
    for cmd in hc.calls:
        if cmd[:2] != ["hc", "run"] or "team.lead=1" not in cmd:
            continue
        for flag, value in pairwise(cmd):
            if flag == "--label" and value.startswith("herdr.space="):
                values.append(value.split("=", 1)[1])
    return values


@pytest.mark.parametrize("mode", ["team", "lead", "fanout"])
def test_launch_team_space_is_verified_once_up_front(
    team_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.terminals.append(_terminal("t5", labels=_space_labels(SPACE_REQUESTED)))
    verify_calls = _spy_space_verification(monkeypatch)

    res = launch_team(
        slug="squad",
        mode=mode,
        space=SPACE_REQUESTED,
        cfg=team_env["cfg"],
        hub_client=team_env["hub"],
        bd_client=team_env["bd"],
        on="local",
        hc_runner=hc,
        agent_dirs=[team_env["agents_dir"]],
        team_dirs=[team_env["teams_dir"]],
    )

    assert verify_calls == [SPACE_REQUESTED], "the space is verified exactly once per launch"
    assert _space_label_queries(hc) == [f"herdr.space={SPACE_REQUESTED}"]
    assert _lead_space_labels(hc) == [SPACE_REQUESTED], "the verified space still reaches the Lead"
    assert "space_warning" not in res


# --------------------------------------------------------------------------------------------
# Thermonuclear H1 / Quality M-6: Lead placement parity with the Load Team dialog
# --------------------------------------------------------------------------------------------

LAUNCH_ON = "dev-box-01"

# Same matrix as tests/test_mod_space_remediation.mjs::LEAD_PARITY_CASES (`--on` is dev-box-01).
LEAD_PARITY_CASES: list[tuple[str, str, dict[str, dict[str, Any]], str | None, tuple[bool, str | None]]] = [
    ("team: --on wins over member.machine", "team", {}, None, (True, LAUNCH_ON)),
    ("team: override.machine wins over --on", "team", {"lead-one": {"machine": "ov-box"}}, None, (True, "ov-box")),
    ("team: override default keeps --on", "team", {"lead-one": {"machine": "default"}}, None, (True, LAUNCH_ON)),
    ("lead: --on with a bead", "lead", {}, "bd-1", (True, LAUNCH_ON)),
    ("lead: override.machine wins over --on", "lead", {"lead-one": {"machine": "ov-box"}}, None, (True, "ov-box")),
    ("fanout: no bead keeps the auto-spawned preset.lead", "fanout", {}, None, (True, LAUNCH_ON)),
    ("fanout: a bead launches no Lead", "fanout", {}, "bd-1", (False, None)),
]


def _parity_preset(*, lead_auto: bool = True, worker_auto: bool = True) -> TeamPreset:
    return TeamPreset(
        slug="squad",
        name="Squad",
        lead="lead-one",
        default_machine="local",
        members=[
            TeamMember(agent="lead-one", role="Orchestrator", machine="lead-box", auto_spawn=lead_auto),
            TeamMember(agent="worker-one", role="Implementer", auto_spawn=worker_auto),
        ],
    )


@pytest.mark.parametrize(
    ("mode", "overrides", "bead_id", "expected"),
    [case[1:] for case in LEAD_PARITY_CASES],
    ids=[case[0] for case in LEAD_PARITY_CASES],
)
def test_resolve_lead_launch_target_parity_with_load_team_dialog(
    mode: str, overrides: dict[str, dict[str, Any]], bead_id: str | None, expected: tuple[bool, str | None]
) -> None:
    assert resolve_lead_launch_target(mode, _parity_preset(), LAUNCH_ON, overrides, bead_id) == expected


def test_fanout_lead_requires_auto_spawn_unless_no_member_auto_spawns() -> None:
    assert resolve_lead_launch_target("fanout", _parity_preset(lead_auto=False), LAUNCH_ON, {}, None) == (False, None)
    no_auto = _parity_preset(lead_auto=False, worker_auto=False)
    assert resolve_lead_launch_target("fanout", no_auto, LAUNCH_ON, {}, None) == (True, LAUNCH_ON)
