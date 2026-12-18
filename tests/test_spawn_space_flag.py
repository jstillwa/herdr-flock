"""RED-phase tests for explicit Herdr Space targeting (`team spawn --space`, `team teams launch --space`).

Covers:
- `herdr_team._herdr_space_adopt.validate_herdr_space_id`, `verify_explicit_herdr_space`,
  `resolve_herdr_space_labels(explicit_space_id=...)`, and `verify_spawned_space_attachment`.
- `SpawnRequest.space` / `spawn_worker(space=...)` / `team spawn --space`.
- `launch_team(space=...)` / `team teams launch --space`.

All `hc` interactions use `RealisticHcRunner`: `hc ls` omits terminal `labels`, `hc ls --label k=v`
filters server-side, and only `hc get` returns full labels.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from herdr_team import _herdr_space_adopt as space_adopt
from herdr_team import cli
from herdr_team.commands._common import CliError
from herdr_team.commands.spawn import SpawnRequest, spawn_worker
from herdr_team.commands.teams import launch_team
from herdr_team.identity import IdentityContext, discover_identity_context
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import AGENTS_DIR, _setup_team_launch_env, _sync_live_terminals_from_runs

SPACE_A = "sp" + "a" * 32
SPACE_B = "sp" + "b" * 32
SPACE_MISSING = "sp" + "c" * 32
LOCAL_CORE_ID = "local-core-1"
REMOTE_ALIAS = "dev-box-01"
REMOTE_CORE_ID = "dev-box-01-core"
REMOTE_MACHINE = {"id": REMOTE_CORE_ID, "name": REMOTE_ALIAS, "state": "connected"}
TAB_RE = re.compile(r"tb[0-9a-f]{32}")


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


def _adopt(name: str) -> Any:
    """Resolve a `_herdr_space_adopt` attribute per test so missing contracts fail individually."""
    return getattr(space_adopt, name)


def _space_terminal(
    address: str,
    space_label: str,
    *,
    cwd: str = "/home/dev/scratch",
    state: str = "live",
    team_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    labels: dict[str, str] = {"herdr.space": space_label, "herdr.tab": "tb" + "1" * 32}
    labels.update(team_labels or {})
    return {
        "address": address,
        "name": "",
        "state": state,
        "status": "exited" if state == "finished" else "idle",
        "cwd": cwd,
        "program": {"shell": True},
        "labels": labels,
    }


def _identity(hc: RealisticHcRunner) -> IdentityContext:
    return discover_identity_context(hc_runner=hc)


def _run_calls(hc: RealisticHcRunner) -> list[list[str]]:
    return [c for c in hc.calls if c[:2] == ["hc", "run"]]


def _label_values(cmd: list[str], key: str) -> list[str]:
    prefix = f"{key}="
    return [arg[len(prefix) :] for arg in cmd if arg.startswith(prefix)]


def _warning_text(result: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in result.items() if "warning" in k.lower()}).lower()


def _spawn_kwargs(env: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "cfg": env["cfg"],
        "hub_client": env["hub"],
        "bd_client": env["bd"],
        "agent_dirs": [AGENTS_DIR],
        "repo": str(env["repo_dir"]),
        "on": "local",
        "hc_runner": env["hc"],
        "launch_probe_delay_sec": 0.0,
    }
    base.update(overrides)
    return base


def _assert_no_spawn_mutation(env: dict[str, Any]) -> None:
    assert _run_calls(env["hc"]) == []
    assert env["hub"].list_runs(limit=500) == []
    wt_root: Path = env["wt_root"]
    assert not wt_root.exists() or not any(wt_root.iterdir())
    assert env["bd"].issues["bd-1"]["status"] == "open"
    assert env["bd"].issues["bd-1"]["assignee"] is None


def _fail_on_any_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
    del input_text, cwd
    raise AssertionError(f"unexpected hc call: {argv}")


class _SpaceDroppingHc:
    """Wrap a RealisticHcRunner so the spawned terminal never reports its requested `herdr.space`."""

    def __init__(self, inner: RealisticHcRunner) -> None:
        self.inner = inner

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        proc = self.inner(argv, input_text=input_text, cwd=cwd)
        if argv[:2] == ["hc", "run"] and proc.returncode == 0 and self.inner.terminals:
            labels = self.inner.terminals[-1].get("labels")
            if isinstance(labels, dict):
                labels.pop("herdr.space", None)
        return proc


# --------------------------------------------------------------------------------------------
# 1a. validate_herdr_space_id
# --------------------------------------------------------------------------------------------


def test_validate_herdr_space_id_accepts_bare_id() -> None:
    machine, bare = _adopt("validate_herdr_space_id")(SPACE_B)
    assert not machine
    assert bare == SPACE_B


@pytest.mark.parametrize(
    ("raw", "expected_machine"),
    [
        (f"local/{SPACE_B}", "local"),
        (f"{REMOTE_ALIAS}/{SPACE_B}", REMOTE_ALIAS),
        (f"core:abc-123/{SPACE_B}", "core:abc-123"),
    ],
)
def test_validate_herdr_space_id_splits_machine_prefix(raw: str, expected_machine: str) -> None:
    machine, bare = _adopt("validate_herdr_space_id")(raw)
    assert machine == expected_machine
    assert bare == SPACE_B


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        f"sp\x00{'b' * 31}",
        f"sp\n{'b' * 31}",
        f"../{SPACE_B}",
        "local/..",
        f"a/b/{SPACE_B}",
        "local/",
        f"/{SPACE_B}",
        "sp1;id",
        "sp$(id)",
        "sp`id`",
        "sp b",
        "s" + "a" * 64,
        "sp.1",
    ],
)
def test_validate_herdr_space_id_rejects_malformed_ids(raw: str) -> None:
    with pytest.raises((ValueError, CliError)):
        _adopt("validate_herdr_space_id")(raw)


# --------------------------------------------------------------------------------------------
# 1b. verify_explicit_herdr_space
# --------------------------------------------------------------------------------------------


def test_verify_explicit_space_returns_bare_id_for_live_local_space() -> None:
    hc = RealisticHcRunner([_space_terminal("t5", SPACE_B)])
    bare = _adopt("verify_explicit_herdr_space")(
        raw_space_id=SPACE_B, hc_on=None, identity_ctx=_identity(hc), hc_runner=hc
    )
    assert bare == SPACE_B


def test_verify_explicit_space_accepts_shell_only_space_without_team_labels() -> None:
    shell_only = _space_terminal("t7", SPACE_B)
    assert not any(k.startswith("team.") for k in shell_only["labels"])
    hc = RealisticHcRunner([shell_only])
    bare = _adopt("verify_explicit_herdr_space")(
        raw_space_id=SPACE_B, hc_on="local", identity_ctx=_identity(hc), hc_runner=hc
    )
    assert bare == SPACE_B


@pytest.mark.parametrize(
    "raw",
    [f"local/{SPACE_B}", f"core:{LOCAL_CORE_ID}/{SPACE_B}", f"workstation-01/{SPACE_B}"],
)
def test_verify_explicit_space_normalizes_local_prefixes_and_hostname_alias(raw: str) -> None:
    hc = RealisticHcRunner([_space_terminal("t5", SPACE_B)], core_name="workstation-01")
    bare = _adopt("verify_explicit_herdr_space")(raw_space_id=raw, hc_on=None, identity_ctx=_identity(hc), hc_runner=hc)
    assert bare == SPACE_B


@pytest.mark.parametrize(
    "raw",
    [f"{REMOTE_ALIAS}/{SPACE_B}", f"core:{REMOTE_CORE_ID}/{SPACE_B}", SPACE_B],
)
def test_verify_explicit_space_matches_remote_alias_and_canonical_id(raw: str) -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", SPACE_B, cwd="/home/remote/work")],
        machines=[REMOTE_MACHINE],
    )
    bare = _adopt("verify_explicit_herdr_space")(
        raw_space_id=raw, hc_on=REMOTE_ALIAS, identity_ctx=_identity(hc), hc_runner=hc
    )
    assert bare == SPACE_B


def test_verify_explicit_space_accepts_machine_prefixed_label_from_hc_get() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", f"{REMOTE_ALIAS}/{SPACE_B}", cwd="/home/remote/work")],
        machines=[REMOTE_MACHINE],
    )
    bare = _adopt("verify_explicit_herdr_space")(
        raw_space_id=SPACE_B, hc_on=REMOTE_ALIAS, identity_ctx=_identity(hc), hc_runner=hc
    )
    assert bare == SPACE_B


def test_verify_explicit_space_rejects_remote_prefix_when_target_is_local() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", SPACE_B), _space_terminal("t5", SPACE_B)],
        machines=[REMOTE_MACHINE],
    )
    with pytest.raises(CliError) as exc_info:
        _adopt("verify_explicit_herdr_space")(
            raw_space_id=f"{REMOTE_ALIAS}/{SPACE_B}", hc_on="local", identity_ctx=_identity(hc), hc_runner=hc
        )
    assert exc_info.value.exit_code == 2


def test_verify_explicit_space_rejects_local_prefix_when_target_is_remote() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", SPACE_B), _space_terminal("t5", SPACE_B)],
        machines=[REMOTE_MACHINE],
    )
    with pytest.raises(CliError) as exc_info:
        _adopt("verify_explicit_herdr_space")(
            raw_space_id=f"local/{SPACE_B}", hc_on=REMOTE_ALIAS, identity_ctx=_identity(hc), hc_runner=hc
        )
    assert exc_info.value.exit_code == 2


def test_verify_explicit_space_rejects_missing_space() -> None:
    hc = RealisticHcRunner([_space_terminal("t5", SPACE_A)])
    with pytest.raises(CliError) as exc_info:
        _adopt("verify_explicit_herdr_space")(
            raw_space_id=SPACE_MISSING, hc_on=None, identity_ctx=_identity(hc), hc_runner=hc
        )
    assert exc_info.value.exit_code == 2


def test_verify_explicit_space_rejects_closed_space() -> None:
    hc = RealisticHcRunner([_space_terminal("t5", SPACE_B, state="finished")])
    with pytest.raises(CliError) as exc_info:
        _adopt("verify_explicit_herdr_space")(
            raw_space_id=SPACE_B, hc_on=None, identity_ctx=_identity(hc), hc_runner=hc
        )
    assert exc_info.value.exit_code == 2


def test_verify_explicit_space_ignores_space_live_only_on_another_machine() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t3", SPACE_B)],
        machines=[REMOTE_MACHINE],
    )
    with pytest.raises(CliError) as exc_info:
        _adopt("verify_explicit_herdr_space")(
            raw_space_id=SPACE_B, hc_on="local", identity_ctx=_identity(hc), hc_runner=hc
        )
    assert exc_info.value.exit_code == 2


# --------------------------------------------------------------------------------------------
# 1c. resolve_herdr_space_labels(explicit_space_id=...)
# --------------------------------------------------------------------------------------------


def test_resolve_labels_with_explicit_space_overrides_repo_path_match() -> None:
    hc = RealisticHcRunner(
        [
            _space_terminal("t5", SPACE_A, cwd="/srv/repos/acme-api"),
            _space_terminal("t6", SPACE_B, cwd="/home/dev/elsewhere"),
        ]
    )
    labels = space_adopt.resolve_herdr_space_labels(
        is_lead=True,
        effective_parent="",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/repos/acme-api",
        hc_on=None,
        hc_runner=hc,
        explicit_space_id=SPACE_B,
        identity_ctx=_identity(hc),
    )
    assert labels["herdr.space"] == SPACE_B
    assert TAB_RE.fullmatch(labels["herdr.tab"])


def test_resolve_labels_with_explicit_prefixed_space_stamps_bare_id() -> None:
    hc = RealisticHcRunner([_space_terminal("t6", SPACE_B)])
    labels = space_adopt.resolve_herdr_space_labels(
        is_lead=False,
        effective_parent="human",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/repos/acme-api",
        hc_on=None,
        hc_runner=hc,
        explicit_space_id=f"local/{SPACE_B}",
        identity_ctx=_identity(hc),
    )
    assert labels["herdr.space"] == SPACE_B
    assert TAB_RE.fullmatch(labels["herdr.tab"])


def test_resolve_labels_with_explicit_space_stays_empty_for_subordinate_worker() -> None:
    ctx = _identity(RealisticHcRunner())
    labels = space_adopt.resolve_herdr_space_labels(
        is_lead=False,
        effective_parent=f"core:{LOCAL_CORE_ID}/t1",
        repo_path="/srv/repos/acme-api",
        target_cwd="/srv/worktrees/run-1",
        hc_on=None,
        hc_runner=_fail_on_any_hc,
        explicit_space_id=SPACE_B,
        identity_ctx=ctx,
    )
    assert labels == {}


# --------------------------------------------------------------------------------------------
# 1d. verify_spawned_space_attachment
# --------------------------------------------------------------------------------------------


def test_verify_spawned_space_attachment_true_for_matching_bare_label() -> None:
    hc = RealisticHcRunner([_space_terminal("t9", SPACE_B)])
    assert _adopt("verify_spawned_space_attachment")("t9", SPACE_B, hc_runner=hc) is True


def test_verify_spawned_space_attachment_true_for_machine_prefixed_label() -> None:
    hc = RealisticHcRunner(
        [_space_terminal(f"{REMOTE_ALIAS}/t9", f"{REMOTE_ALIAS}/{SPACE_B}")],
        machines=[REMOTE_MACHINE],
    )
    assert _adopt("verify_spawned_space_attachment")(f"{REMOTE_ALIAS}/t9", SPACE_B, hc_runner=hc) is True


def test_verify_spawned_space_attachment_false_on_mismatch() -> None:
    hc = RealisticHcRunner([_space_terminal("t9", SPACE_A)])
    assert _adopt("verify_spawned_space_attachment")("t9", SPACE_B, hc_runner=hc) is False


def test_verify_spawned_space_attachment_false_when_hc_get_fails() -> None:
    hc = RealisticHcRunner([])
    assert _adopt("verify_spawned_space_attachment")("t404", SPACE_B, hc_runner=hc) is False


# --------------------------------------------------------------------------------------------
# 2. team spawn --space
# --------------------------------------------------------------------------------------------


def test_spawn_request_exposes_optional_space_field() -> None:
    fields = {f.name: f for f in dataclasses.fields(SpawnRequest)}
    assert "space" in fields
    assert fields["space"].default is None


def test_spawn_standalone_space_wins_over_shared_repo_checkout(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    repo = str(env_setup["repo_dir"])
    # Two Herdr Spaces share the same repo checkout; path matching alone would pick SPACE_A (t5 sorts first).
    hc.terminals.extend([_space_terminal("t5", SPACE_A, cwd=repo), _space_terminal("t6", SPACE_B, cwd=repo)])
    hc.next_term_idx = 10

    res = spawn_worker(agent="coder", bead_id="bd-1", space=SPACE_B, **_spawn_kwargs(env_setup))

    run_cmd = _run_calls(hc)[-1]
    assert _label_values(run_cmd, "herdr.space") == [SPACE_B]
    tabs = _label_values(run_cmd, "herdr.tab")
    assert len(tabs) == 1 and TAB_RE.fullmatch(tabs[0])
    assert tabs[0] != "tb" + "1" * 32
    assert res.get("space_attachment_verified") is not False


def test_spawn_lead_space_targets_space_whose_terminals_are_elsewhere(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    repo = str(env_setup["repo_dir"])
    hc.terminals.extend(
        [_space_terminal("t5", SPACE_A, cwd=repo), _space_terminal("t6", SPACE_B, cwd="/home/dev/elsewhere")]
    )
    hc.next_term_idx = 10

    spawn_worker(
        agent="planner",
        bead_id=None,
        is_lead=True,
        is_persistent=True,
        no_worktree=True,
        space=f"local/{SPACE_B}",
        **_spawn_kwargs(env_setup),
    )

    run_cmd = _run_calls(hc)[-1]
    assert "team.lead=1" in run_cmd
    assert _label_values(run_cmd, "herdr.space") == [SPACE_B]
    assert len(_label_values(run_cmd, "herdr.tab")) == 1


def test_spawn_rejects_space_for_subordinate_worker_before_mutation(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.terminals.append(_space_terminal("t6", SPACE_B))
    hc.next_term_idx = 10

    with pytest.raises(CliError) as exc_info:
        spawn_worker(agent="coder", bead_id="bd-1", parent_addr="t11", space=SPACE_B, **_spawn_kwargs(env_setup))
    assert exc_info.value.exit_code == 2
    assert exc_info.value.payload["error"] == "space_not_supported_for_subordinate"
    _assert_no_spawn_mutation(env_setup)


def test_spawn_rejects_missing_space_before_mutation(env_setup: dict[str, Any]) -> None:
    env_setup["hc"].terminals.append(_space_terminal("t6", SPACE_B))
    env_setup["hc"].next_term_idx = 10

    with pytest.raises(CliError) as exc_info:
        spawn_worker(agent="coder", bead_id="bd-1", space=SPACE_MISSING, **_spawn_kwargs(env_setup))
    assert exc_info.value.exit_code == 2
    _assert_no_spawn_mutation(env_setup)


def test_spawn_rejects_closed_space_before_mutation(env_setup: dict[str, Any]) -> None:
    env_setup["hc"].terminals.append(_space_terminal("t6", SPACE_B, state="finished"))
    env_setup["hc"].next_term_idx = 10

    with pytest.raises(CliError) as exc_info:
        spawn_worker(agent="coder", bead_id="bd-1", space=SPACE_B, **_spawn_kwargs(env_setup))
    assert exc_info.value.exit_code == 2
    _assert_no_spawn_mutation(env_setup)


def test_spawn_rejects_remote_space_for_local_target_before_mutation(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.machines = [REMOTE_MACHINE]
    hc.terminals.append(_space_terminal(f"{REMOTE_ALIAS}/t6", SPACE_B))
    hc.next_term_idx = 10

    with pytest.raises(CliError) as exc_info:
        spawn_worker(agent="coder", bead_id="bd-1", space=f"{REMOTE_ALIAS}/{SPACE_B}", **_spawn_kwargs(env_setup))
    assert exc_info.value.exit_code == 2
    _assert_no_spawn_mutation(env_setup)


def test_spawn_rejects_local_space_for_remote_target_before_mutation(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.machines = [REMOTE_MACHINE]
    hc.terminals.append(_space_terminal("t6", SPACE_B))
    hc.next_term_idx = 10

    with pytest.raises(CliError) as exc_info:
        spawn_worker(
            agent="coder",
            bead_id="bd-1",
            space=f"local/{SPACE_B}",
            **_spawn_kwargs(env_setup, on=REMOTE_ALIAS),
        )
    assert exc_info.value.exit_code == 2
    _assert_no_spawn_mutation(env_setup)
    assert not any(c[:2] == ["hc", "exec"] and "worktree" in c for c in hc.calls)


def test_spawn_rejects_malformed_space_before_mutation(env_setup: dict[str, Any]) -> None:
    with pytest.raises(CliError) as exc_info:
        spawn_worker(agent="coder", bead_id="bd-1", space="sp1;id", **_spawn_kwargs(env_setup))
    assert exc_info.value.exit_code == 2
    _assert_no_spawn_mutation(env_setup)


def test_spawn_reports_unverified_space_attachment_with_warning(env_setup: dict[str, Any]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.terminals.append(_space_terminal("t6", SPACE_B))
    hc.next_term_idx = 10

    res = spawn_worker(
        agent="coder",
        bead_id=None,
        no_worktree=True,
        space=SPACE_B,
        **_spawn_kwargs(env_setup, hc_runner=_SpaceDroppingHc(hc)),
    )

    assert res["space_attachment_verified"] is False
    assert "space" in _warning_text(res)


def test_cli_spawn_accepts_space_flag(env_setup: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.terminals.append(_space_terminal("t6", SPACE_B))
    hc.next_term_idx = 10

    rc = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(env_setup["repo_dir"]), "--space", SPACE_B, "--json"],
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    json.loads(capsys.readouterr().out)
    assert _label_values(_run_calls(hc)[-1], "herdr.space") == [SPACE_B]


def test_cli_spawn_rejects_malformed_space_with_exit_code_2(
    env_setup: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--space", "../sp1", "--json"],
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        hc_runner=env_setup["hc"],
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 2
    assert "error" in json.loads(capsys.readouterr().out)
    _assert_no_spawn_mutation(env_setup)


def test_cli_spawn_rejects_space_for_subordinate_with_exit_code_2(
    env_setup: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    hc: RealisticHcRunner = env_setup["hc"]
    hc.terminals.append(_space_terminal("t6", SPACE_B))
    hc.next_term_idx = 10

    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--parent", "t1", "--space", "sp1", "--json"],
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 2
    assert json.loads(capsys.readouterr().out)["error"] == "space_not_supported_for_subordinate"
    _assert_no_spawn_mutation(env_setup)


# --------------------------------------------------------------------------------------------
# 3. team teams launch --space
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


def _launch_kwargs(env: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "cfg": env["cfg"],
        "hub_client": env["hub"],
        "bd_client": env["bd"],
        "on": "local",
        "hc_runner": env["hc"],
        "agent_dirs": [env["agents_dir"]],
        "team_dirs": [env["teams_dir"]],
    }
    base.update(overrides)
    return base


def _spy_launch_batches(monkeypatch: pytest.MonkeyPatch, hub: Any) -> list[str]:
    calls: list[str] = []
    for name in ("create_team_launch_batch", "find_resumable_team_launch_batch", "update_team_launch_batch"):
        original = getattr(hub, name)

        def _wrapped(*args: Any, _original: Any = original, _name: str = name, **kwargs: Any) -> Any:
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(hub, name, _wrapped)
    return calls


def _assert_no_team_mutation(env: dict[str, Any], batch_calls: list[str]) -> None:
    assert batch_calls == []
    assert _run_calls(env["hc"]) == []
    assert env["hub"].list_runs(limit=500) == []
    wt_root = Path(env["cfg"].worktree_root)
    assert not wt_root.exists() or not any(wt_root.iterdir())
    assert set(env["bd"].issues) == {"bd-1", "bd-2"}
    for issue in env["bd"].issues.values():
        assert issue["status"] == "open"
        assert issue["assignee"] is None


def test_launch_team_exposes_optional_space_parameter() -> None:
    param = inspect.signature(launch_team).parameters.get("space")
    assert param is not None
    assert param.default is None


def test_launch_team_mode_stamps_space_only_on_lead(team_env: dict[str, Any]) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.terminals.append(_space_terminal("t5", SPACE_B, cwd="/home/dev/elsewhere"))

    launch_team(slug="squad", space=SPACE_B, **_launch_kwargs(team_env))

    run_cmds = _run_calls(hc)
    assert len(run_cmds) == 3
    lead_cmd, *teammate_cmds = run_cmds
    assert "team.lead=1" in lead_cmd
    assert _label_values(lead_cmd, "herdr.space") == [SPACE_B]
    assert len(_label_values(lead_cmd, "herdr.tab")) == 1
    for cmd in teammate_cmds:
        assert _label_values(cmd, "herdr.space") == []
        assert _label_values(cmd, "herdr.tab") == []


def test_launch_lead_mode_stamps_space_on_lead(team_env: dict[str, Any]) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.terminals.append(_space_terminal("t5", SPACE_B, cwd="/home/dev/elsewhere"))

    launch_team(slug="squad", mode="lead", space=f"local/{SPACE_B}", **_launch_kwargs(team_env))

    run_cmds = _run_calls(hc)
    assert len(run_cmds) == 1
    assert "team.lead=1" in run_cmds[0]
    assert _label_values(run_cmds[0], "herdr.space") == [SPACE_B]


def test_launch_team_rejects_missing_space_before_batch_or_bead_mutation(
    team_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    team_env["hc"].terminals.append(_space_terminal("t5", SPACE_A))
    batch_calls = _spy_launch_batches(monkeypatch, team_env["hub"])

    with pytest.raises(CliError) as exc_info:
        launch_team(slug="squad", bead_id="bd-2", mode="lead", space=SPACE_MISSING, **_launch_kwargs(team_env))
    assert exc_info.value.exit_code == 2
    _assert_no_team_mutation(team_env, batch_calls)


def test_launch_team_rejects_space_on_wrong_machine_before_mutation(
    team_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.machines = [REMOTE_MACHINE]
    hc.terminals.append(_space_terminal(f"{REMOTE_ALIAS}/t5", SPACE_B))
    batch_calls = _spy_launch_batches(monkeypatch, team_env["hub"])

    with pytest.raises(CliError) as exc_info:
        launch_team(slug="squad", space=f"{REMOTE_ALIAS}/{SPACE_B}", **_launch_kwargs(team_env))
    assert exc_info.value.exit_code == 2
    _assert_no_team_mutation(team_env, batch_calls)


def test_launch_fanout_without_lead_rejects_space_before_mutation(
    team_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    team_env["hc"].terminals.append(_space_terminal("t5", SPACE_B))
    batch_calls = _spy_launch_batches(monkeypatch, team_env["hub"])

    with pytest.raises(CliError) as exc_info:
        launch_team(slug="swarm", bead_id="bd-1", space=SPACE_B, **_launch_kwargs(team_env))
    assert exc_info.value.exit_code == 2
    _assert_no_team_mutation(team_env, batch_calls)


def test_launch_team_rejects_space_when_lead_override_moves_lead_to_other_machine(
    team_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.machines = [REMOTE_MACHINE]
    hc.terminals.append(_space_terminal("t5", SPACE_B))
    batch_calls = _spy_launch_batches(monkeypatch, team_env["hub"])

    with pytest.raises(CliError) as exc_info:
        launch_team(
            slug="squad",
            space=SPACE_B,
            member_overrides={"lead-one": {"machine": REMOTE_ALIAS}},
            **_launch_kwargs(team_env),
        )
    assert exc_info.value.exit_code == 2
    _assert_no_team_mutation(team_env, batch_calls)


def test_launch_team_with_reused_floor_lead_does_not_silently_ignore_space(team_env: dict[str, Any]) -> None:
    # Contract: a reused Lead cannot be re-homed into another Space, so `--space` MUST surface.
    # Either outcome passes: (a) CliError with exit code 2 whose payload mentions "space", or
    # (b) success that reuses the Lead without spawning and returns a warning mentioning "space".
    hc: RealisticHcRunner = team_env["hc"]
    launch_team(slug="squad", **_launch_kwargs(team_env))
    _sync_live_terminals_from_runs(team_env)
    hc.terminals.append(_space_terminal("t50", SPACE_B, cwd="/home/dev/elsewhere"))
    runs_before = len(_run_calls(hc))

    try:
        res = launch_team(slug="squad", space=SPACE_B, **_launch_kwargs(team_env))
    except CliError as exc:
        assert exc.exit_code == 2
        assert "space" in json.dumps(exc.payload).lower()
        return
    assert any(r.get("is_lead") for r in res["reused"])
    assert len(_run_calls(hc)) == runs_before
    assert "space" in _warning_text(res)


def test_cli_teams_launch_accepts_space_flag(team_env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    hc: RealisticHcRunner = team_env["hc"]
    hc.terminals.append(_space_terminal("t5", SPACE_B))

    rc = cli.main(
        ["teams", "launch", "squad", "--on", "local", "--mode", "lead", "--space", SPACE_B, "--json"],
        cfg=team_env["cfg"],
        hub_client=team_env["hub"],
        bd_client=team_env["bd"],
        hc_runner=hc,
        agent_dirs=[team_env["agents_dir"]],
        team_dirs=[team_env["teams_dir"]],
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "lead"
    assert _label_values(_run_calls(hc)[-1], "herdr.space") == [SPACE_B]


def test_cli_teams_launch_rejects_missing_space_with_exit_code_2(
    team_env: dict[str, Any], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_calls = _spy_launch_batches(monkeypatch, team_env["hub"])

    rc = cli.main(
        ["teams", "launch", "squad", "--on", "local", "--space", SPACE_MISSING, "--json"],
        cfg=team_env["cfg"],
        hub_client=team_env["hub"],
        bd_client=team_env["bd"],
        hc_runner=team_env["hc"],
        agent_dirs=[team_env["agents_dir"]],
        team_dirs=[team_env["teams_dir"]],
    )
    assert rc == 2
    assert "error" in json.loads(capsys.readouterr().out)
    _assert_no_team_mutation(team_env, batch_calls)
