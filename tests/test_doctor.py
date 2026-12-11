"""Unit and CLI integration tests for `team doctor`."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import __version__, cli
from herdr_team.commands.doctor import run_doctor
from herdr_team.config import ShepherdConfig, SummaryConfig, TeamConfig
from herdr_team.herdr import HerdrError
from herdr_team.hub.app import create_app
from herdr_team.hub.context import HUB_API_VERSION
from herdr_team.hub_client import HubClient
from herdr_team.identity import IDENTITY_VERSION
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner


def _write_secret(path: Path, value: str = "secret-token", mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(mode)
    return path


def _install_fake_mod(
    herdr_home: Path,
    *,
    version: str | None = __version__,
    hub_api_version: Any = HUB_API_VERSION,
    include_main: bool = True,
) -> Path:
    mod_dir = herdr_home / "mods" / "team"
    mod_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"place": "none", "focusable": True, "palette": []}
    if version is not None:
        manifest["version"] = version
    if hub_api_version is not None:
        manifest["hub_api_version"] = hub_api_version
    (mod_dir / "mod.json").write_text(json.dumps(manifest), encoding="utf-8")
    if include_main:
        (mod_dir / "main.js").write_text("// mod entry\n", encoding="utf-8")
    return mod_dir


def _write_valid_trust_files(home_dir: Path) -> None:
    (home_dir / ".claude.json").write_text(
        json.dumps({"projects": {"/tmp/repo": {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    codex_dir = home_dir / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "config.toml").write_text(
        '[projects."/tmp/repo"]\ntrust_level = "trusted"\n',
        encoding="utf-8",
    )
    ag_dir = home_dir / ".gemini" / "antigravity-cli"
    ag_dir.mkdir(parents=True, exist_ok=True)
    (ag_dir / "settings.json").write_text(
        json.dumps({"trustedWorkspaces": ["/tmp/repo"]}),
        encoding="utf-8",
    )
    (home_dir / ".gemini" / "trustedFolders.json").write_text(
        json.dumps({"/tmp/repo": "TRUST_FOLDER"}),
        encoding="utf-8",
    )
    pi_dir = home_dir / ".pi" / "agent"
    pi_dir.mkdir(parents=True, exist_ok=True)
    (pi_dir / "trust.json").write_text(
        json.dumps({"/tmp/repo": True}),
        encoding="utf-8",
    )


def _mock_health_transport(
    status_code: int = 200,
    payload: Any = None,
    *,
    exc: Exception | None = None,
) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        if exc is not None:
            raise exc
        if isinstance(payload, (dict, list)):
            return httpx.Response(status_code, json=payload)
        return httpx.Response(status_code, text=str(payload or ""))

    return httpx.MockTransport(_handler)


def test_doctor_cli_healthy_setup_returns_zero_and_ok_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    hub_tok = _write_secret(tmp_path / "hub-token", "hub-secret", 0o600)
    bd_tok = _write_secret(tmp_path / "bd-token", "bd-secret", 0o600)
    _install_fake_mod(herdr_home)
    _write_valid_trust_files(home_dir)

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token="hub-secret",
        start_scheduler=False,
        discover_identity=False,
        agents_dir=tmp_path / "agents",
        teams_dir=tmp_path / "teams",
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://127.0.0.1:8421", "hub-secret", transport=transport)
    hc = RealisticHcRunner(
        machines=[{"id": "box1-core", "name": "box1", "state": "connected"}],
        core_id="local-core-1",
        core_name="laptop",
    )
    cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://127.0.0.1:8421",
        bd_token_file=str(bd_tok),
        hub_token_file=str(hub_tok),
        default_machine="local",
        shepherd=ShepherdConfig(machine="box1"),
    )
    try:
        rc_text = cli.main(["doctor"], cfg=cfg, hub_client=hub, hc_runner=hc)
        assert rc_text == 0
        out_text = capsys.readouterr().out.strip()
        assert out_text.startswith("OK:")
        assert __version__ in out_text
        assert "2 machine(s) reachable" in out_text

        rc_json = cli.main(["doctor", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
        assert rc_json == 0
        out_json = json.loads(capsys.readouterr().out)
        assert out_json["ok"] is True
        assert out_json["problem_count"] == 0
        assert out_json["problems"] == []
        assert out_json["versions"]["cli"] == __version__
        assert out_json["versions"]["hub"] == __version__
        assert out_json["versions"]["mod"] == __version__
        assert out_json["hc"]["ok"] is True
        assert any(argv[:4] == ["hc", "exec", "--on", "box1"] and argv[-2:] == ["hc", "--version"] for argv in hc.calls)
    finally:
        hub.close()
        app.state.store.close()


def test_doctor_detects_hub_and_mod_version_and_api_skew(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    hub_tok = _write_secret(tmp_path / "hub-token")
    mod_dir = _install_fake_mod(
        tmp_path / "herdr-home",
        version="0.1.0",
        hub_api_version=HUB_API_VERSION + 1,
    )
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    cfg = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )
    transport = _mock_health_transport(
        200,
        {
            "status": "ok",
            "version": "0.1.1",
            "api_version": HUB_API_VERSION + 2,
            "identity_version": IDENTITY_VERSION + 1,
        },
    )

    res = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=transport,
    )
    assert res["ok"] is False
    checks = {p["check"]: p["line"] for p in res["problems"]}
    assert "hub_version" in checks
    assert "0.1.1" in checks["hub_version"] and __version__ in checks["hub_version"]
    assert "hub_api_version" in checks
    assert "hub_identity_version" in checks
    assert "mod_version" in checks
    assert "0.1.0" in checks["mod_version"] and "install_mod.sh" in checks["mod_version"]
    assert "mod_api_version" in checks


def test_doctor_detects_missing_or_incomplete_mod(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    hub_tok = _write_secret(tmp_path / "hub-token")
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    cfg = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )
    transport = _mock_health_transport(
        200,
        {"status": "ok", "version": __version__, "api_version": HUB_API_VERSION, "identity_version": IDENTITY_VERSION},
    )

    missing_res = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=tmp_path / "missing-mod",
        home_dir=home_dir,
        http_transport=transport,
    )
    assert missing_res["ok"] is False
    assert any(p["check"] == "mod" and "install_mod.sh" in p["line"] for p in missing_res["problems"])

    no_ver_mod = _install_fake_mod(tmp_path / "h2", version=None, hub_api_version=None, include_main=False)
    no_main_res = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=no_ver_mod,
        home_dir=home_dir,
        http_transport=transport,
    )
    assert any(p["check"] == "mod" and "main.js" in p["line"] for p in no_main_res["problems"])

    (no_ver_mod / "main.js").write_text("// ok\n", encoding="utf-8")
    no_ver_res = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=no_ver_mod,
        home_dir=home_dir,
        http_transport=transport,
    )
    assert any(p["check"] == "mod_version" for p in no_ver_res["problems"])


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permission bits")
def test_doctor_checks_token_file_permissions_missing_empty_and_symlinks(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    mod_dir = _install_fake_mod(tmp_path / "herdr-home")
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    transport = _mock_health_transport(
        200,
        {"status": "ok", "version": __version__, "api_version": HUB_API_VERSION, "identity_version": IDENTITY_VERSION},
    )

    hub_tok = _write_secret(tmp_path / "hub-token", "hub-secret", 0o644)
    bd_tok = _write_secret(tmp_path / "bd-token", "bd-secret", 0o640)
    sum_tok = _write_secret(tmp_path / "summary-key", "", 0o600)
    cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(bd_tok),
        summary=SummaryConfig(api_key_file=str(sum_tok)),
    )
    res = run_doctor(cfg, hc_runner=hc, mod_dir=mod_dir, home_dir=home_dir, http_transport=transport)
    assert res["ok"] is False
    by_target = {p["target"]: p["line"] for p in res["problems"]}
    assert "chmod 600" in by_target["hub_token_file"]
    assert "0644" in by_target["hub_token_file"]
    assert "chmod 600" in by_target["bd_token_file"]
    assert "empty" in by_target["summary.api_key_file"]

    # Missing remote bd_token_file and symlinked hub_token_file
    real_tok = _write_secret(tmp_path / "real-tok", "abc", 0o600)
    sym_tok = tmp_path / "sym-hub-tok"
    sym_tok.symlink_to(real_tok)
    cfg2 = TeamConfig(
        bd_url="http://198.51.100.10:8420",
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(sym_tok),
        bd_token_file=str(tmp_path / "missing-remote-bd-tok"),
    )
    res2 = run_doctor(cfg2, hc_runner=hc, mod_dir=mod_dir, home_dir=home_dir, http_transport=transport)
    by_target2 = {p["target"]: p["line"] for p in res2["problems"]}
    assert "symlink" in by_target2["hub_token_file"]
    assert "missing" in by_target2["bd_token_file"]


def test_doctor_checks_harness_trust_files_validity_and_writability(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    hub_tok = _write_secret(tmp_path / "hub-token")
    mod_dir = _install_fake_mod(tmp_path / "herdr-home")
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    transport = _mock_health_transport(
        200,
        {"status": "ok", "version": __version__, "api_version": HUB_API_VERSION, "identity_version": IDENTITY_VERSION},
    )
    cfg = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )

    # 1. Invalid JSON / wrong schema / invalid TOML across harnesses
    (home_dir / ".claude.json").write_text('{"projects": []}', encoding="utf-8")
    (home_dir / ".codex").mkdir(parents=True)
    (home_dir / ".codex" / "config.toml").write_text("not = [valid toml", encoding="utf-8")
    ag_dir = home_dir / ".gemini" / "antigravity-cli"
    ag_dir.mkdir(parents=True)
    (ag_dir / "settings.json").write_text('{"trustedWorkspaces": "bad"}', encoding="utf-8")
    (home_dir / ".gemini" / "trustedFolders.json").write_text("[]", encoding="utf-8")
    pi_dir = home_dir / ".pi" / "agent"
    pi_dir.mkdir(parents=True)
    pi_trust = pi_dir / "trust.json"
    pi_trust.write_text('{"/tmp": true}', encoding="utf-8")
    if os.name == "posix":
        pi_trust.chmod(0o400)

    try:
        res = run_doctor(cfg, hc_runner=hc, mod_dir=mod_dir, home_dir=home_dir, http_transport=transport)
        assert res["ok"] is False
        trust_lines = [p["line"] for p in res["problems"] if p["check"] == "trust"]
        joined = "\n".join(trust_lines)
        assert ".claude.json" in joined
        assert "config.toml" in joined
        assert "settings.json" in joined
        assert "trustedFolders.json" in joined
        if os.name == "posix" and os.geteuid() != 0:
            assert "trust.json" in joined
    finally:
        if os.name == "posix":
            pi_trust.chmod(0o600)


def test_doctor_checks_hub_url_reachability_and_auth(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    mod_dir = _install_fake_mod(tmp_path / "herdr-home")
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    hub_tok = _write_secret(tmp_path / "hub-token")
    cfg = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )

    # Unreachable hub
    res_conn = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=_mock_health_transport(exc=httpx.ConnectError("connection refused")),
    )
    assert res_conn["ok"] is False
    assert any(p["check"] == "hub_url" and "unreachable" in p["line"] for p in res_conn["problems"])

    # Rejected token (401) when hub_token_file exists
    res_401 = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=_mock_health_transport(401, {"detail": "unauthorized"}),
    )
    assert res_401["ok"] is False
    assert any(p["check"] == "hub_auth" and "401" in p["line"] for p in res_401["problems"])

    # Missing hub_token_file + 401 should NOT duplicate hub_auth
    cfg_no_tok = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(tmp_path / "no-such-hub-token"),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )
    res_no_tok = run_doctor(
        cfg_no_tok,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=_mock_health_transport(401, {"detail": "unauthorized"}),
    )
    checks_no_tok = [p["check"] for p in res_no_tok["problems"]]
    assert "token" in checks_no_tok
    assert "hub_auth" not in checks_no_tok

    # Non-JSON / 500 response
    res_500 = run_doctor(
        cfg,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=_mock_health_transport(503, "unavailable"),
    )
    assert any(p["check"] == "hub_url" and "503" in p["line"] for p in res_500["problems"])


def test_doctor_checks_hc_reachability_per_machine_and_config_targets(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    mod_dir = _install_fake_mod(tmp_path / "herdr-home")
    hub_tok = _write_secret(tmp_path / "hub-token")
    transport = _mock_health_transport(
        200,
        {"status": "ok", "version": __version__, "api_version": HUB_API_VERSION, "identity_version": IDENTITY_VERSION},
    )

    # 1. Local hc server unreachable
    def _down_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise HerdrError("hc daemon not running", returncode=1, kind="hc_error")

    cfg = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )
    res_down = run_doctor(cfg, hc_runner=_down_hc, mod_dir=mod_dir, home_dir=home_dir, http_transport=transport)
    assert res_down["ok"] is False
    assert any(p["check"] == "hc_local" for p in res_down["problems"])

    # 2. Per-machine disconnected vs connected-but-exec-failing vs healthy + bad configured machine
    hc = RealisticHcRunner(
        machines=[
            {"id": "box-ok-core", "name": "box-ok", "state": "connected"},
            {"id": "box-down-core", "name": "box-down", "state": "disconnected"},
            {"id": "box-hung-core", "name": "box-hung", "state": "connected"},
        ],
        core_id="local-core-1",
        core_name="laptop",
    )

    def _exec_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--on" in argv:
            target = argv[argv.index("--on") + 1]
            if target == "box-hung":
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ssh transport timeout\non remote\n")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hc.exec_handler = _exec_handler
    cfg_machines = TeamConfig(
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
        default_machine="unpaired-box",
        shepherd=ShepherdConfig(machine="box-down"),
    )
    res_m = run_doctor(
        cfg_machines,
        hc_runner=hc,
        mod_dir=mod_dir,
        home_dir=home_dir,
        http_transport=transport,
    )
    assert res_m["ok"] is False
    by_machine = {m["alias"]: m for m in res_m["hc"]["machines"]}
    assert by_machine["box-ok"]["ok"] is True
    assert by_machine["box-down"]["ok"] is False
    assert by_machine["box-hung"]["ok"] is False

    # Verify every problem prints on strictly one line even with embedded newlines in stderr
    lines = [p["line"] for p in res_m["problems"]]
    assert all("\n" not in line and "\r" not in line for line in lines)
    assert any("box-down" in line and "disconnected" in line for line in lines)
    assert any("box-hung" in line and "ssh transport timeout on remote" in line for line in lines)
    assert any(p["check"] == "hc_config_machine" and "unpaired-box" in p["line"] for p in res_m["problems"])
    assert any(p["check"] == "hc_config_machine" and "box-down" in p["line"] for p in res_m["problems"])


def test_doctor_cli_prints_one_actionable_line_per_problem(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(tmp_path / "empty-herdr-home"))

    hc = RealisticHcRunner(
        machines=[{"id": "box1-core", "name": "box1", "state": "disconnected"}],
        core_id="local-core-1",
        core_name="laptop",
    )
    cfg = TeamConfig(
        hub_url="http://127.0.0.1:1",
        hub_token_file=str(tmp_path / "missing-hub-token"),
        bd_token_file=str(tmp_path / "missing-bd-token"),
    )
    rc = cli.main(["doctor"], cfg=cfg, hc_runner=hc)
    assert rc == 1
    stdout_lines = capsys.readouterr().out.strip().splitlines()
    # Expected problems: missing hub_token_file, unreachable hub_url, missing mod, disconnected box1
    assert len(stdout_lines) == 4
    for line in stdout_lines:
        assert line.startswith("[")
        assert ";" in line
