"""Tests for harness-aware model discovery, TTL cache, remote hc exec, and `team models list`."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team import models as models_mod
from herdr_team.agents import AgentProfile
from herdr_team.commands._common import CliError
from herdr_team.config import TeamConfig
from herdr_team.herdr import build_harness_argv, extract_pi_provider_and_model
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.models import (
    CLAUDE_CANONICAL_ALIASES,
    CODEX_FALLBACK_MODELS,
    discover_all_models,
    discover_models,
    extract_claude_models_from_settings,
    load_models_cache,
    parse_agy_models,
    parse_codex_models_cache,
    parse_pi_models,
    resolve_pi_model,
    save_models_cache,
    update_models_cache,
)
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import (
    AGENTS_DIR,
    HUB_TOKEN,
    TEAMS_DIR,
    FakeBeadsClient,
    ScriptedHcRunner,
    _init_git_repo,
)


def _proc(argv: list[str], rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr=stderr)


def test_parse_pi_models() -> None:
    sample = (
        "provider        model                          context  max-out  thinking  images\n"
        "--------------------------------------------------------------------------------\n"
        "provider-a      anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
        "provider-a      anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
        "provider-b      gpt-5.3-codex                  200K     64K      no        no    "
    )
    parsed = parse_pi_models(sample)
    assert parsed == [
        {
            "id": "anthropic/claude-opus-4-6",
            "label": "anthropic/claude-opus-4-6",
            "group": "provider-a",
            "thinking": True,
        },
        {"id": "gpt-5.3-codex", "label": "gpt-5.3-codex", "group": "provider-b", "thinking": False},
    ]


def test_parse_agy_models() -> None:
    sample = (
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        "gemini-4-carbon-medium\tGemini 4 Carbon (Medium)\n"
        "claude-sonnet-4-6\tClaude Sonnet 4.6"
    )
    parsed = parse_agy_models(sample)
    assert parsed == [
        {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "group": "gemini", "thinking": False},
        {"id": "gemini-4-carbon-medium", "label": "Gemini 4 Carbon (Medium)", "group": "gemini", "thinking": False},
        {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "group": "claude", "thinking": False},
    ]


def test_codex_discovery_and_missing_fallback(tmp_path: Path) -> None:
    cache_file = tmp_path / "models_cache.json"
    codex_file = tmp_path / "codex_models_cache.json"
    codex_file.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-5.3-codex",
                        "display_name": "GPT-5.3 Codex",
                        "description": "Coding model",
                        "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
                    },
                    {
                        "slug": "o4-mini",
                        "description": "Fast reasoning model",
                        "supported_reasoning_levels": [],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    res = discover_models("codex", cache_path=cache_file, codex_cache_path=codex_file, now_epoch=1000.0)
    assert res["harness"] == "codex"
    assert res["machine"] == "local"
    assert res["cached"] is False
    assert res["error"] == ""
    assert res["thinking_levels"] == ["", "low", "high"]
    assert res["models"] == [
        {"id": "gpt-5.3-codex", "label": "GPT-5.3 Codex", "group": "gpt", "thinking": True},
        {"id": "o4-mini", "label": "Fast reasoning model", "group": "o4", "thinking": False},
    ]

    missing_res = discover_models(
        "codex",
        refresh=True,
        cache_path=cache_file,
        codex_cache_path=tmp_path / "does_not_exist.json",
        now_epoch=1005.0,
    )
    assert missing_res["source"] == "defaults"
    assert missing_res["error"] == ""
    assert missing_res["models"] == [dict(m) for m in CODEX_FALLBACK_MODELS]


def test_parse_codex_models_cache_handles_non_list() -> None:
    assert parse_codex_models_cache("{}") == ([], None)


def test_claude_discovery_aliases_settings_and_cached_models(tmp_path: Path) -> None:
    cache_file = tmp_path / "models.json"
    # Pre-seed cache with pi models on local so claude discovery merges claude-* entries
    calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return _proc(
            argv,
            0,
            "provider  model  context  max-out  thinking  images\np1  provider/claude-haiku-5-5  1M  64K  yes  yes\n",
        )

    discover_models("pi", cache_path=cache_file, cmd_runner=fake_cmd, now_epoch=1000.0)
    assert len(calls) == 1

    settings_file = tmp_path / "claude_settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "model": "claude-opus-4-7",
                "env": {
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-4-6",
                    "OTHER_VAR": "ignored",
                },
                "enabledPlugins": {
                    "some-plugin@claude-plugins-official": True,
                },
            }
        ),
        encoding="utf-8",
    )
    assert extract_claude_models_from_settings(json.loads(settings_file.read_text(encoding="utf-8"))) == [
        "claude-opus-4-7",
        "claude-sonnet-4-6",
    ]

    res = discover_models(
        "claude",
        cache_path=cache_file,
        claude_settings_path=settings_file,
        now_epoch=1001.0,
    )
    ids = [m["id"] for m in res["models"]]
    for alias in CLAUDE_CANONICAL_ALIASES:
        assert alias in ids
    assert "claude-opus-4-7" in ids
    assert "claude-sonnet-4-6" in ids
    assert "claude-haiku-5-5" in ids
    assert "some-plugin@claude-plugins-official" not in ids


def test_cache_0o600_ttl_hit_expiry_and_refresh_bypass(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "models.json"
    calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return _proc(argv, 0, "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\n")

    first = discover_models("agy", cache_path=cache_file, cmd_runner=fake_cmd, now_epoch=1000.0)
    assert first["cached"] is False
    assert len(calls) == 1
    assert cache_file.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(cache_file.stat().st_mode) == 0o600
    assert "local:agy" in load_models_cache(cache_file)

    # Hit within 10-minute TTL (t=1500 < 1000+600)
    second = discover_models("agy", cache_path=cache_file, cmd_runner=fake_cmd, now_epoch=1500.0)
    assert second["cached"] is True
    assert len(calls) == 1
    assert second["models"] == first["models"]

    # Bypass with refresh=True within TTL
    refreshed = discover_models("agy", refresh=True, cache_path=cache_file, cmd_runner=fake_cmd, now_epoch=1510.0)
    assert refreshed["cached"] is False
    assert len(calls) == 2

    # Expired after 10-minute TTL (t=2200 >= 1510+600)
    expired = discover_models("agy", cache_path=cache_file, cmd_runner=fake_cmd, now_epoch=2200.0)
    assert expired["cached"] is False
    assert len(calls) == 3


def test_remote_hc_exec_and_timeout_handling(tmp_path: Path) -> None:
    cache_file = tmp_path / "models.json"
    hc_calls: list[list[str]] = []

    def fake_hc(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        hc_calls.append(list(argv))
        if argv[-2:] == ["pi", "--list-models"]:
            return _proc(
                argv,
                0,
                "provider  model  context  max-out  thinking  images\nremote-p  claude-opus-5  1M  128K  yes  yes\n",
            )
        if "models_cache.json" in argv[-1]:
            return _proc(
                argv,
                0,
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "gpt-5.3-codex",
                                "display_name": "GPT 5.3",
                                "supported_reasoning_levels": [{"effort": "high"}],
                            }
                        ]
                    }
                ),
            )
        if "settings.json" in argv[-1]:
            return _proc(argv, 0, json.dumps({"model": "claude-sonnet-5"}))
        return _proc(argv, 1, stderr="unexpected")

    pi_res = discover_models("pi", machine="gpu-01", cache_path=cache_file, hc_runner=fake_hc, now_epoch=100.0)
    assert pi_res["machine"] == "gpu-01"
    assert pi_res["models"][0]["id"] == "claude-opus-5"
    assert hc_calls[0][:5] == ["hc", "exec", "--on", "gpu-01", "--"]
    assert hc_calls[0][5:] == ["pi", "--list-models"]

    codex_res = discover_models("codex", machine="gpu-01", cache_path=cache_file, hc_runner=fake_hc, now_epoch=101.0)
    assert codex_res["source"] == "remote:~/.codex/models_cache.json"
    assert codex_res["models"][0]["id"] == "gpt-5.3-codex"

    claude_res = discover_models("claude", machine="gpu-01", cache_path=cache_file, hc_runner=fake_hc, now_epoch=102.0)
    assert any(m["id"] == "claude-sonnet-5" for m in claude_res["models"])

    def timeout_hc(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 15)

    timed_out = discover_models("agy", machine="gpu-02", cache_path=cache_file, hc_runner=timeout_hc, now_epoch=103.0)
    assert timed_out["models"] == []
    assert "timed out" in timed_out["error"].lower()


def test_cli_models_list_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cache_file = tmp_path / "models.json"
    monkeypatch.setattr(models_mod, "DEFAULT_MODELS_CACHE_PATH", str(cache_file))

    seen_hc: list[list[str]] = []

    def fake_hc(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen_hc.append(list(argv))
        if argv[:3] == ["hc", "server", "status"]:
            return _proc(argv, 0, json.dumps({"core": {"id": "local-core-1", "name": "local"}}))
        if argv[:3] == ["hc", "machine", "ls"]:
            return _proc(
                argv, 0, json.dumps({"machines": [{"id": "gpu-core-1", "name": "gpu-01", "state": "connected"}]})
            )
        if argv[-2:] == ["agy", "models"]:
            return _proc(argv, 0, "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\n")
        return _proc(argv, 0, "")

    rc = cli.main(
        ["models", "list", "--harness", "agy", "--on", "gpu-01", "--refresh", "--json"],
        cfg=TeamConfig(),
        hc_runner=fake_hc,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["harness"] == "agy"
    assert payload["machine"] == "gpu-01"
    assert payload["cached"] is False
    assert payload["models"][0]["id"] == "gemini-4-neon-high"
    assert next(c for c in seen_hc if c[:2] == ["hc", "exec"])[:5] == ["hc", "exec", "--on", "gpu-01", "--"]

    # Without --harness returns all 4 harnesses
    def fake_local(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["pi", "--list-models"]:
            return _proc(argv, 0, "p1  model-a  100K  16K  yes  no\n")
        if argv[:2] == ["agy", "models"]:
            return _proc(argv, 0, "gemini-4-neon-high\tGemini 4 Neon (High)\n")
        return _proc(argv, 0, "")

    rc_all = cli.main(
        ["models", "list", "--json"],
        cfg=TeamConfig(default_machine="local"),
        cmd_runner=fake_local,
    )
    assert rc_all == 0
    all_payload = json.loads(capsys.readouterr().out)
    assert all_payload["machine"] == "local"
    assert set(all_payload["harnesses"].keys()) == {"agy", "claude", "codex", "pi"}
    assert set(discover_all_models(cache_path=cache_file, cmd_runner=fake_local)["harnesses"].keys()) == {
        "agy",
        "claude",
        "codex",
        "pi",
    }


def test_models_cache_concurrent_writers_both_persist(tmp_path: Path) -> None:
    cache_file = tmp_path / "models.json"
    barrier = threading.Barrier(2, timeout=5)

    def race_cmd(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        barrier.wait()
        if argv[:2] == ["pi", "--list-models"]:
            return _proc(argv, 0, "p1  pi-model  100K  16K  yes  no\n")
        if argv[:2] == ["agy", "models"]:
            return _proc(argv, 0, "agy-model\tAgy Model\n")
        return _proc(argv, 1, stderr="unexpected")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pi = pool.submit(discover_models, "pi", cache_path=cache_file, cmd_runner=race_cmd, now_epoch=100.0)
        f_agy = pool.submit(discover_models, "agy", cache_path=cache_file, cmd_runner=race_cmd, now_epoch=100.0)
        res_pi = f_pi.result()
        res_agy = f_agy.result()

    assert res_pi["error"] == ""
    assert res_agy["error"] == ""
    cached = load_models_cache(cache_file)
    assert cached["local:pi"]["models"][0]["id"] == "pi-model"
    assert cached["local:agy"]["models"][0]["id"] == "agy-model"


def test_models_cache_non_object_root_aborts_and_leaves_file_unchanged(tmp_path: Path) -> None:
    cache_file = tmp_path / "models.json"
    cache_file.write_text("[]\n", encoding="utf-8")

    with pytest.raises(ValueError):
        load_models_cache(cache_file)
    with pytest.raises(ValueError):
        discover_models("agy", cache_path=cache_file, cmd_runner=lambda a, **_k: _proc(a, 0, "m1\tM1\n"))
    with pytest.raises(ValueError):
        update_models_cache({"local:agy": {"models": []}}, cache_file)
    with pytest.raises(ValueError):
        save_models_cache({"local:agy": {"models": []}}, cache_file)
    assert cache_file.read_text(encoding="utf-8") == "[]\n"

    bad_entries = json.dumps({"version": 1, "entries": []}) + "\n"
    cache_file.write_text(bad_entries, encoding="utf-8")
    with pytest.raises(ValueError):
        load_models_cache(cache_file)
    with pytest.raises(ValueError):
        update_models_cache({"local:agy": {"models": []}}, cache_file)
    assert cache_file.read_text(encoding="utf-8") == bad_entries


def test_parse_pi_models_qualifies_duplicate_ids_across_providers(tmp_path: Path) -> None:
    sample = (
        "provider        model                          context  max-out  thinking  images\n"
        "--------------------------------------------------------------------------------\n"
        "bifrost         daybreak/gpt-6-sol             1M       128K     yes       yes   \n"
        "bifrost-openai  daybreak/gpt-6-sol             1M       128K     no        yes   \n"
        "bifrost         anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
        "bifrost         anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
    )
    parsed = parse_pi_models(sample)
    assert parsed == [
        {
            "id": "bifrost/daybreak/gpt-6-sol",
            "label": "bifrost/daybreak/gpt-6-sol",
            "group": "bifrost",
            "thinking": True,
        },
        {
            "id": "bifrost-openai/daybreak/gpt-6-sol",
            "label": "bifrost-openai/daybreak/gpt-6-sol",
            "group": "bifrost-openai",
            "thinking": False,
        },
        {"id": "anthropic/claude-opus-4-6", "label": "anthropic/claude-opus-4-6", "group": "bifrost", "thinking": True},
    ]

    # Legacy stale cache entries with duplicate ids across providers are also qualified on read
    cache_file = tmp_path / "models.json"
    save_models_cache(
        {
            "local:pi": {
                "harness": "pi",
                "machine": "local",
                "models": [
                    {"id": "daybreak/gpt-6-sol", "label": "daybreak/gpt-6-sol", "group": "bifrost", "thinking": True},
                    {
                        "id": "daybreak/gpt-6-sol",
                        "label": "daybreak/gpt-6-sol",
                        "group": "bifrost-openai",
                        "thinking": False,
                    },
                ],
                "thinking_levels": ["", "high"],
                "source": "pi --list-models",
                "updated_at": "2026-01-01T00:00:00+00:00",
                "updated_epoch": 1000.0,
            }
        },
        cache_file,
    )
    cached_res = discover_models("pi", cache_path=cache_file, now_epoch=1100.0)
    assert cached_res["cached"] is True
    assert [m["id"] for m in cached_res["models"]] == [
        "bifrost/daybreak/gpt-6-sol",
        "bifrost-openai/daybreak/gpt-6-sol",
    ]


def test_resolve_pi_model_and_build_harness_argv_provider_handling(tmp_path: Path) -> None:
    cache_file = tmp_path / "models.json"
    pi_table = (
        "provider        model                          context  max-out  thinking  images\n"
        "bifrost         daybreak/gpt-6-sol             1M       128K     yes       yes   \n"
        "bifrost-openai  daybreak/gpt-6-sol             1M       128K     yes       yes   \n"
        "bifrost         anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
    )

    def fake_cmd(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        return _proc(argv, 0, pi_table)

    amb = resolve_pi_model("daybreak/gpt-6-sol", cache_path=cache_file, cmd_runner=fake_cmd)
    assert amb["status"] == "ambiguous"
    assert amb["candidates"] == ["bifrost-openai/daybreak/gpt-6-sol", "bifrost/daybreak/gpt-6-sol"]

    amb_suffix = resolve_pi_model("daybreak/gpt-6-sol:high", cache_path=cache_file, cmd_runner=fake_cmd)
    assert amb_suffix["status"] == "ambiguous"
    assert amb_suffix["candidates"] == ["bifrost-openai/daybreak/gpt-6-sol", "bifrost/daybreak/gpt-6-sol"]

    qual = resolve_pi_model("bifrost/daybreak/gpt-6-sol", cache_path=cache_file, cmd_runner=fake_cmd)
    assert qual["status"] == "resolved"
    assert qual["provider"] == "bifrost"

    unique = resolve_pi_model("anthropic/claude-opus-4-6", cache_path=cache_file, cmd_runner=fake_cmd)
    assert unique["status"] == "resolved"
    assert unique["provider"] == "bifrost"

    with_flag = resolve_pi_model(
        "daybreak/gpt-6-sol",
        extra_args=["--provider", "bifrost-openai"],
        cache_path=cache_file,
        cmd_runner=fake_cmd,
    )
    assert with_flag["status"] == "resolved"
    assert with_flag["provider"] == "bifrost-openai"

    assert extract_pi_provider_and_model("m1", ["--provider=p2", "-m", "m2"]) == ("p2", "m2")

    p_qual = AgentProfile(name="sec", harness="pi", model="bifrost/daybreak/gpt-6-sol", role="Reviewer")
    assert build_harness_argv(p_qual, "SYS", "TASK", pi_provider="bifrost") == [
        "pi",
        "--provider",
        "bifrost",
        "--model",
        "bifrost/daybreak/gpt-6-sol",
        "--append-system-prompt",
        "SYS",
        "TASK",
    ]
    p_explicit = AgentProfile(
        name="sec",
        harness="pi",
        model="daybreak/gpt-6-sol",
        role="Reviewer",
        extra_args=["--provider", "bifrost-openai"],
    )
    assert build_harness_argv(p_explicit, "SYS", None, pi_provider="bifrost") == [
        "pi",
        "--model",
        "daybreak/gpt-6-sol",
        "--provider",
        "bifrost-openai",
        "--append-system-prompt",
        "SYS",
    ]


def _make_spawn_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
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
    bd = FakeBeadsClient({"bd-1": {"title": "Audit auth", "description": "Check auth"}})
    return {"repo_dir": repo_dir, "wt_root": wt_root, "cfg": cfg, "app": app, "hub": hub, "bd": bd}


def test_spawn_ambiguous_pi_model_fails_early_and_lists_candidates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _make_spawn_test_env(tmp_path, monkeypatch)
    hub: HubClient = env["hub"]
    bd: FakeBeadsClient = env["bd"]
    cfg: TeamConfig = env["cfg"]
    hc = ScriptedHcRunner()
    pi_table = (
        "provider        model                          context  max-out  thinking  images\n"
        "bifrost         daybreak/gpt-6-sol             1M       128K     yes       yes   \n"
        "bifrost-openai  daybreak/gpt-6-sol             1M       128K     yes       yes   \n"
        "bifrost         anthropic/claude-opus-4-6      1M       128K     yes       yes   \n"
    )

    def cmd_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["pi", "--list-models"]:
            return _proc(argv, 0, pi_table)
        if argv[:2] == ["mkdir", "-p"]:
            for target_dir in argv[2:]:
                Path(target_dir).mkdir(parents=True, exist_ok=True)
            return _proc(argv, 0, "")
        return subprocess.run(argv, input=input_text, cwd=cwd, capture_output=True, text=True, check=False)

    try:
        rc = cli.main(
            [
                "spawn",
                "security-reviewer",
                "bd-1",
                "--on",
                "local",
                "--harness",
                "pi",
                "--model",
                "daybreak/gpt-6-sol",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            cmd_runner=cmd_runner,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc != 0
        captured = capsys.readouterr()
        err_payload = json.loads(captured.err or captured.out)
        assert err_payload["error"] == "ambiguous_model"
        assert err_payload["candidates"] == ["bifrost-openai/daybreak/gpt-6-sol", "bifrost/daybreak/gpt-6-sol"]
        assert "bifrost/daybreak/gpt-6-sol" in err_payload["detail"]
        assert "bifrost-openai/daybreak/gpt-6-sol" in err_payload["detail"]
        # Failed before creating runs, worktrees, claims, or launching terminals
        assert hub.list_runs() == []
        assert bd.issues["bd-1"]["status"] == "open"
        assert bd.issues["bd-1"]["assignee"] is None
        assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)
        assert list(env["wt_root"].glob("*")) == []

        # Qualified model succeeds
        rc_ok = cli.main(
            [
                "spawn",
                "security-reviewer",
                "bd-1",
                "--on",
                "local",
                "--harness",
                "pi",
                "--model",
                "bifrost/daybreak/gpt-6-sol",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            cmd_runner=cmd_runner,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc_ok == 0
        capsys.readouterr()
        run_call = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
        inner = run_call[run_call.index("--") + 1 :]
        assert inner[:5] == ["pi", "--provider", "bifrost", "--model", "bifrost/daybreak/gpt-6-sol"]

        # Remote (--on dev-host-1) validates via routed alias (`hc exec --on dev-host-1`), not canonical `core:...`
        hc_remote = ScriptedHcRunner()
        hc_remote.machines = [{"id": "gpu-core-1", "name": "dev-host-1", "state": "connected"}]

        def remote_exec(argv: list[str]) -> subprocess.CompletedProcess[str]:
            inner_cmd = argv[argv.index("--") + 1 :] if "--" in argv else []
            if inner_cmd[:2] == ["pi", "--list-models"]:
                return _proc(argv, 0, pi_table)
            return _proc(argv, 0, "")

        hc_remote.exec_handler = remote_exec
        rc_rem = cli.main(
            [
                "spawn",
                "security-reviewer",
                "bd-1",
                "--on",
                "dev-host-1",
                "--harness",
                "pi",
                "--model",
                "daybreak/gpt-6-sol",
                "--json",
            ],
            cfg=TeamConfig(
                default_machine="local",
                hub_machine="local",
                worktree_root=str(env["wt_root"]),
                default_repo="/srv/repo",
                repos={"dev-host-1": "/srv/repo"},
                agents_dir=str(AGENTS_DIR),
                teams_dir=str(TEAMS_DIR),
            ),
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc_remote,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc_rem != 0
        rem_cap = capsys.readouterr()
        rem_err = json.loads((rem_cap.out or rem_cap.err or "").strip())
        assert rem_err["error"] == "ambiguous_model"
        assert rem_err["machine"] == "core:gpu-core-1"
        assert any(
            c[:5] == ["hc", "exec", "--on", "dev-host-1", "--"] and c[5:7] == ["pi", "--list-models"]
            for c in hc_remote.calls
        )
    finally:
        hub.close()
        env["app"].state.store.close()


def test_spawn_fast_exit_inside_probe_window_fails_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _make_spawn_test_env(tmp_path, monkeypatch)
    hub: HubClient = env["hub"]
    bd: FakeBeadsClient = env["bd"]
    cfg: TeamConfig = env["cfg"]

    class ProbeHcRunner(ScriptedHcRunner):
        def __init__(self, get_states: list[dict[str, Any]], read_text: str = "") -> None:
            super().__init__()
            self.get_states = list(get_states)
            self.read_text = read_text
            self.get_calls = 0

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            sub = argv[1] if len(argv) > 1 else ""
            if sub == "get":
                self.calls.append(list(argv))
                idx = min(self.get_calls, len(self.get_states) - 1)
                self.get_calls += 1
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.get_states[idx]), stderr="")
            if sub == "read":
                self.calls.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, stdout=self.read_text, stderr="")
            return super().__call__(argv, input_text=input_text, cwd=cwd)

    def noop_pi_cmd(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["pi", "--list-models"]:
            return _proc(argv, 0, "")
        if argv[:2] == ["mkdir", "-p"]:
            for target_dir in argv[2:]:
                Path(target_dir).mkdir(parents=True, exist_ok=True)
            return _proc(argv, 0, "")
        return subprocess.run(argv, input=input_text, cwd=cwd, capture_output=True, text=True, check=False)

    try:
        # 1. Immediate exit on first hc get -> launch failure + full rollback
        hc_crash_now = ProbeHcRunner(
            [{"address": "t1", "state": "finished", "exit_code": 1}],
            read_text='Error: Model "daybreak/gpt-6-sol" is ambiguous across providers\n',
        )
        with pytest.raises(CliError) as exc_info:
            cli.spawn_worker(
                agent="security-reviewer",
                bead_id="bd-1",
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                on="local",
                inline_profile=AgentProfile(
                    name="security-reviewer", harness="pi", model="daybreak/gpt-6-sol", role="Reviewer"
                ),
                hc_runner=hc_crash_now,
                cmd_runner=noop_pi_cmd,
                launch_probe_delay_sec=0.05,
            )
        assert exc_info.value.payload["error"] == "spawn_failed"
        assert exc_info.value.payload["rolled_back"] is True
        assert "Agent exited immediately (exit 1)" in exc_info.value.payload["detail"]
        assert "ambiguous across providers" in exc_info.value.payload["detail"]
        runs = hub.list_runs()
        assert len(runs) == 1
        assert runs[0]["status"] == "aborted"
        assert bd.issues["bd-1"]["status"] == "open"
        assert bd.issues["bd-1"]["assignee"] is None
        assert bd.issues["bd-1"]["labels"] == []
        assert list((env["wt_root"] / "repo").glob("*")) == []

        # 2. Starts live, then exits inside probe window -> caught on second hc get
        hc_crash_delayed = ProbeHcRunner(
            [
                {"address": "t2", "state": "live", "exit_code": None},
                {"address": "t2", "state": "finished", "exit_code": 1},
            ],
            read_text="Error: Unknown model\n",
        )
        with pytest.raises(CliError) as exc_delayed:
            cli.spawn_worker(
                agent="security-reviewer",
                bead_id="bd-1",
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                on="local",
                inline_profile=AgentProfile(name="security-reviewer", harness="pi", model="bad-model", role="Reviewer"),
                hc_runner=hc_crash_delayed,
                cmd_runner=noop_pi_cmd,
                launch_probe_delay_sec=0.05,
            )
        assert hc_crash_delayed.get_calls == 2
        assert exc_delayed.value.payload["rolled_back"] is True
        assert "Unknown model" in exc_delayed.value.payload["detail"]
        assert bd.issues["bd-1"]["status"] == "open"

        # 3. Stays live across probe window -> succeeds as running
        hc_healthy = ProbeHcRunner([{"address": "t3", "state": "live", "exit_code": None}])
        res_ok = cli.spawn_worker(
            agent="security-reviewer",
            bead_id="bd-1",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="local",
            inline_profile=AgentProfile(name="security-reviewer", harness="pi", model="good-model", role="Reviewer"),
            hc_runner=hc_healthy,
            cmd_runner=noop_pi_cmd,
            launch_probe_delay_sec=0.02,
        )
        assert res_ok["run"]["status"] == "running"
        assert res_ok["terminal"] == "core:local-core-1/t1"
        assert hc_healthy.get_calls >= 2
    finally:
        hub.close()
        env["app"].state.store.close()
