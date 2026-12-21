"""CLI integration tests for `team upgrade` (check, status, client, server, --all) and `team doctor` git SHAs."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, Self

import httpx
import pytest

from herdr_team import __version__, cli
from herdr_team.config import TeamConfig
from herdr_team.herdr import _HC_SCRIPT_MARKER
from herdr_team.hub.context import HUB_API_VERSION
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.identity import IDENTITY_VERSION
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "test-upgrade-hub-token-9999"


def _make_release_tarball_bytes(version: str = "0.3.0") -> bytes:
    """Build an in-memory `.tar.gz` matching GitHub's repo archive layout."""
    buf = io.BytesIO()
    prefix = f"herdr-flock-{version}"
    files = {
        f"{prefix}/pyproject.toml": (f'[project]\nname = "herdr-team"\nversion = "{version}"\n'),
        f"{prefix}/src/herdr_team/__init__.py": f'__version__ = "{version}"\n',
        f"{prefix}/herdr/mods/team/mod.json": json.dumps(
            {"name": "team", "version": version, "hub_api_version": HUB_API_VERSION, "place": "none"}
        ),
        f"{prefix}/herdr/mods/team/main.js": f"// team main {version}\n",
        f"{prefix}/herdr/mods/team/client.js": "// client\n",
        f"{prefix}/herdr/layouts/team.json": json.dumps({"name": "team", "link_handlers": []}) + "\n",
        f"{prefix}/herdr/layouts/team.svg": "<svg>team</svg>\n",
    }
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, content in files.items():
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=rel)
            info.size = len(raw)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _make_fake_repo_checkout(root: Path, *, version: str = "0.3.0") -> Path:
    (root / ".git").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(f'[project]\nname = "herdr-team"\nversion = "{version}"\n', encoding="utf-8")
    mod_dir = root / "herdr" / "mods" / "team"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "mod.json").write_text(
        json.dumps({"name": "team", "version": version, "hub_api_version": HUB_API_VERSION, "place": "none"}),
        encoding="utf-8",
    )
    (mod_dir / "main.js").write_text(f"// synced main {version}\n", encoding="utf-8")
    layouts_dir = root / "herdr" / "layouts"
    layouts_dir.mkdir(parents=True, exist_ok=True)
    (layouts_dir / "team.json").write_text('{"name":"team","link_handlers":[]}\n', encoding="utf-8")
    (layouts_dir / "team.svg").write_text("<svg>team</svg>\n", encoding="utf-8")
    return root


def _sample_cached_updates(*, tag: str = "v0.3.0", main_sha: str = "bbbb2223333444455556666") -> dict[str, Any]:
    return {
        "repo": "jstillwa/herdr-flock",
        "checked_at": "2026-12-14T12:00:00+00:00",
        "releases_etag": '"rel-etag-1"',
        "main_etag": '"main-etag-1"',
        "releases": [
            {
                "tag_name": tag,
                "name": tag,
                "body": f"- Release {tag}",
                "published_at": "2026-12-14T00:00:00Z",
                "html_url": f"https://github.com/jstillwa/herdr-flock/releases/tag/{tag}",
                "tarball_url": f"https://github.com/jstillwa/herdr-flock/archive/refs/tags/{tag}.tar.gz",
            }
        ],
        "main": {
            "sha": main_sha,
            "short_sha": main_sha[:7],
            "message": "feat: upgrade support",
            "date": "2026-12-14T10:00:00Z",
            "html_url": f"https://github.com/jstillwa/herdr-flock/commit/{main_sha}",
            "commits": [
                {
                    "sha": main_sha,
                    "short_sha": main_sha[:7],
                    "message": "feat: upgrade support",
                    "author": "Dev",
                    "date": "2026-12-14T10:00:00Z",
                },
            ],
        },
        "unreleased_changelog": "- Added team upgrade command",
        "last_error": "",
    }


def _install_fake_local_mod(
    herdr_home: Path,
    *,
    version: str = "0.2.0",
    git_sha: str = "aaaa111",
    tag: str = "v0.2.0",
) -> Path:
    mod_dir = herdr_home / "mods" / "team"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "mod.json").write_text(
        json.dumps({"name": "team", "version": version, "hub_api_version": HUB_API_VERSION, "place": "none"}),
        encoding="utf-8",
    )
    (mod_dir / "main.js").write_text(f"// existing mod {version}\n", encoding="utf-8")
    (mod_dir / "install-meta.json").write_text(
        json.dumps(
            {
                "version": version,
                "git_sha": git_sha,
                "channel": "releases",
                "tag": tag,
                "source": "tarball",
            }
        ),
        encoding="utf-8",
    )
    return mod_dir


def _patch_upgrade_symbols(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cli_info: dict[str, Any] | None = None,
    cached_updates: dict[str, Any] | None = None,
    tarball_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Patch public update/install-meta/HTTP seams cleanly without touching real network."""
    import herdr_team._install_meta as install_meta_mod
    import herdr_team.commands.upgrade as upgrade_mod
    import herdr_team.updates as updates_mod

    recorded: dict[str, Any] = {"fetch_calls": [], "download_urls": []}

    if cli_info is not None:

        def fake_detect_cli(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return dict(cli_info)

        monkeypatch.setattr(install_meta_mod, "detect_local_cli_install", fake_detect_cli)
        if hasattr(upgrade_mod, "detect_local_cli_install"):
            monkeypatch.setattr(upgrade_mod, "detect_local_cli_install", fake_detect_cli)

    if cached_updates is not None:

        def fake_fetch(*args: Any, **kwargs: Any) -> dict[str, Any]:
            recorded["fetch_calls"].append({"args": args, "kwargs": dict(kwargs)})
            return dict(cached_updates)

        monkeypatch.setattr(updates_mod, "fetch_github_updates", fake_fetch)
        if hasattr(upgrade_mod, "fetch_github_updates"):
            monkeypatch.setattr(upgrade_mod, "fetch_github_updates", fake_fetch)

    if tarball_bytes is not None:

        class _FakeUrlopenResp(io.BytesIO):
            status = 200

            def __enter__(self) -> Self:
                return self

            def __exit__(self, *_: object) -> None:
                self.close()

        import urllib.request

        def fake_urlopen(req: Any, *_args: Any, **_kwargs: Any) -> _FakeUrlopenResp:
            url = req.full_url if hasattr(req, "full_url") else str(req)
            recorded["download_urls"].append(url)
            return _FakeUrlopenResp(tarball_bytes)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

        real_httpx_client = httpx.Client

        def fake_httpx_client(*args: Any, **kwargs: Any) -> httpx.Client:
            if kwargs.get("transport") is not None:
                return real_httpx_client(*args, **kwargs)

            def _handler(request: httpx.Request) -> httpx.Response:
                recorded["download_urls"].append(str(request.url))
                return httpx.Response(200, content=tarball_bytes)

            kwargs["transport"] = httpx.MockTransport(_handler)
            return real_httpx_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", fake_httpx_client)
        monkeypatch.setattr(
            httpx,
            "get",
            lambda url, *a, **kw: (
                recorded["download_urls"].append(str(url)) or httpx.Response(200, content=tarball_bytes)
            ),
        )

    return recorded


def _make_mock_hub_client(
    *,
    version: str = "0.2.0",
    git_sha: str = "aaaa111",
    health_ok: bool = True,
    offline: bool = False,
    cached_updates: dict[str, Any] | None = None,
) -> tuple[HubClient, list[dict[str, Any]]]:
    requests_log: list[dict[str, Any]] = []
    updates_payload = cached_updates if cached_updates is not None else _sample_cached_updates()

    def _handler(request: httpx.Request) -> httpx.Response:
        body: Any = None
        if request.content:
            try:
                body = json.loads(request.content.decode("utf-8"))
            except ValueError:
                body = request.content.decode("utf-8", errors="replace")
        requests_log.append({"method": request.method, "path": request.url.path, "body": body})
        if offline:
            raise httpx.ConnectError("connection refused")
        if request.url.path == "/healthz":
            if not health_ok:
                return httpx.Response(503, json={"detail": "service unavailable"})
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "version": version,
                    "git_sha": git_sha,
                    "api_version": HUB_API_VERSION,
                    "identity_version": IDENTITY_VERSION,
                    "features": ["snapshot", "updates"],
                },
            )
        if request.url.path in ("/updates", "/updates/check"):
            return httpx.Response(
                200,
                json={
                    "hub_version": version,
                    "hub_git_sha": git_sha,
                    "updates": updates_payload,
                },
            )
        return httpx.Response(200, json={})

    client = HubClient("http://198.51.100.10:8421", HUB_TOKEN, transport=httpx.MockTransport(_handler))
    return client, requests_log


def _make_macos_unsupported_hc_runner(machine: str = "mac-hub") -> RealisticHcRunner:
    hc = RealisticHcRunner(
        machines=[{"id": f"{machine}-core", "name": machine, "state": "connected"}],
        core_id="local-core-1",
        core_name="laptop",
    )

    def _macos_exec(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        inner = argv[argv.index("--") + 1 :] if "--" in argv else list(argv)
        joined = " ".join(inner)
        if inner == ["uname", "-s"]:
            return subprocess.CompletedProcess(argv, 0, stdout="Darwin\n", stderr="")
        if "systemctl" in joined:
            return subprocess.CompletedProcess(argv, 127, stdout="", stderr="systemctl: command not found")
        if "python" in joined and input_text:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"os": "Darwin", "layout": "unsupported"}),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unsupported")

    hc.exec_handler = _macos_exec
    return hc


def test_upgrade_check_cli_json_canonical_contract_force_and_non_systemd_support(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0", git_sha="aaaa111")

    sample = _sample_cached_updates(tag="v0.3.0", main_sha="bbbb2223333444455556666")
    recorded = _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
        cached_updates=sample,
    )
    hc_systemd, _ = _make_systemd_hub_hc_runner(healthy_after_restart=True)
    hub, hub_requests = _make_mock_hub_client(version="0.2.0", git_sha="aaaa111", cached_updates=sample)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(["upgrade", "check", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc_systemd)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)

        # Full canonical `team upgrade check --json` payload assertions
        assert out["ok"] is True
        assert out["channel"] == "releases"
        assert out["update_available"] is True
        assert out["target_id"] == "v0.3.0"
        assert isinstance(out["target_label"], str) and out["target_label"]
        assert out["client_behind"] is True
        assert out["mod_behind"] is True
        assert out["cli_behind"] is True
        assert out["hub_behind"] is True
        assert out["skew_only"] is False
        assert out["skipped"] is False
        assert isinstance(out["checked_at"], str) and out["checked_at"]
        assert isinstance(out["releases"], list) and len(out["releases"]) == 1
        assert isinstance(out["main"], dict) and out["main"]["short_sha"] == "bbbb222"
        assert isinstance(out["unreleased_changelog"], str)
        assert isinstance(out["changelog"], list) and len(out["changelog"]) == 1

        client_info = out["client"]
        assert client_info["mode"] == "uv_tool"
        assert client_info["repo_root"] == ""
        assert client_info["mod_version"] == "0.2.0"
        assert client_info["cli_version"] == "0.2.0"
        assert client_info["dirty"] is False
        assert client_info["behind"] is True
        assert set(client_info.keys()) >= {
            "mode",
            "repo_root",
            "version",
            "mod_version",
            "cli_version",
            "git_sha",
            "short_sha",
            "dirty",
            "branch",
            "behind",
        }

        server_info = out["server"]
        assert server_info["version"] == "0.2.0"
        assert server_info["git_sha"] == "aaaa111"
        assert server_info["short_sha"] == "aaaa111"
        assert server_info["behind"] is True
        assert server_info["reachable"] is True
        assert server_info["machine"] == "dev-box-01"

        hub_support = out["hub_support"]
        assert set(hub_support.keys()) >= {"supported", "mode", "reason", "manual_steps"}
        assert isinstance(hub_support["supported"], bool)
        assert isinstance(hub_support["manual_steps"], list)

        # --force --channel main MUST propagate force=True either to POST /updates/check or fetch_github_updates
        hub_requests.clear()
        recorded["fetch_calls"].clear()
        rc_main = cli.main(
            ["upgrade", "check", "--force", "--channel", "main", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc_systemd,
        )
        assert rc_main == 0
        out_main = json.loads(capsys.readouterr().out)
        assert out_main["channel"] == "main"
        assert out_main["target_id"] == "bbbb222"
        assert isinstance(out_main["changelog"], list) and len(out_main["changelog"]) >= 1
        assert out_main["changelog"][0]["short_sha"] == "bbbb222"

        hub_forced = any(
            req["method"] == "POST"
            and req["path"] == "/updates/check"
            and isinstance(req["body"], dict)
            and req["body"].get("force") is True
            for req in hub_requests
        )
        local_forced = any(call["kwargs"].get("force") is True for call in recorded["fetch_calls"])
        assert hub_forced or local_forced, (
            f"Expected --force to trigger POST /updates/check {{force: true}} or fetch_github_updates(force=True); "
            f"hub_requests={hub_requests!r}, fetch_calls={recorded['fetch_calls']!r}"
        )

        # Non-systemd hub check MUST report hub_support.supported is False with non-empty manual_steps
        hc_mac = _make_macos_unsupported_hc_runner("mac-hub")
        cfg_mac = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="mac-hub")
        rc_mac = cli.main(["upgrade", "check", "--json"], cfg=cfg_mac, hub_client=hub, hc_runner=hc_mac)
        assert rc_mac == 0
        out_mac = json.loads(capsys.readouterr().out)
        assert out_mac["hub_support"]["supported"] is False
        assert isinstance(out_mac["hub_support"]["manual_steps"], list)
        assert len(out_mac["hub_support"]["manual_steps"]) > 0
    finally:
        hub.close()


def test_upgrade_check_offline_hub_falls_back_to_direct_github_fetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0", git_sha="aaaa111")

    recorded = _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
    )
    import herdr_team.herdr as herdr_mod

    def _forbid_real_hc(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("real default_hc_runner must not be invoked in offline test")

    monkeypatch.setattr(herdr_mod, "default_hc_runner", _forbid_real_hc)
    hc_calls: list[list[str]] = []

    def _fake_offline_hc(
        argv: list[str], *, input_text: str | None = None, **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        del input_text
        hc_calls.append(list(argv))
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps({"os": "", "layout": "unsupported", "reason": "offline"}),
            stderr="",
        )

    offline_hub, _ = _make_mock_hub_client(offline=True)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(["upgrade", "check", "--json"], cfg=cfg, hub_client=offline_hub, hc_runner=_fake_offline_hc)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["server"]["reachable"] is False
        assert out["target_id"] == "v0.3.0"
        assert out["client_behind"] is True
        assert len(recorded["fetch_calls"]) >= 1
        assert len(hc_calls) >= 1
    finally:
        offline_hub.close()


def test_upgrade_dry_run_makes_no_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    mod_dir = _install_fake_local_mod(herdr_home, version="0.2.0")

    repo_dir = _make_fake_repo_checkout(tmp_path / "repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "main",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
    )

    cmd_calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--client", "--dry-run", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            cmd_runner=fake_cmd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("dry_run") is True
        assert not any("merge" in argv or "install" in argv for argv in cmd_calls)
        assert (mod_dir / "main.js").read_text(encoding="utf-8") == "// existing mod 0.2.0\n"
    finally:
        hub.close()


def test_upgrade_client_editable_git_dirty_checkout_aborts_and_touches_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    mod_dir = _install_fake_local_mod(herdr_home, version="0.2.0")

    repo_dir = _make_fake_repo_checkout(tmp_path / "dirty-repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": True,
            "branch": "main",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
    )

    cmd_calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        if "status" in argv and "--porcelain" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout=" M src/herdr_team/cli.py\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--client", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            cmd_runner=fake_cmd,
        )
        assert rc != 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("error") == "dirty_checkout"
        assert not any("merge" in argv for argv in cmd_calls)
        assert not any(argv and argv[0] == "uv" for argv in cmd_calls)
        assert (mod_dir / "main.js").read_text(encoding="utf-8") == "// existing mod 0.2.0\n"
    finally:
        hub.close()


def test_upgrade_client_editable_git_clean_skips_uv_syncs_mods_and_restarts_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    home_dir = tmp_path / "home"
    drain_unit = home_dir / ".config" / "systemd" / "user" / "herdr-team-drain.service"
    drain_unit.parent.mkdir(parents=True)
    drain_unit.write_text("[Unit]\nDescription=Herdr Team Drain\n", encoding="utf-8")

    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")

    repo_dir = _make_fake_repo_checkout(tmp_path / "clean-repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "main",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0", main_sha="bbbb22233334444"),
    )

    cmd_calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        joined = " ".join(argv)
        if "git" in argv[0] and "status" in joined and "--porcelain" in joined:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if "git" in argv[0] and "diff" in joined and "--name-only" in joined:
            return subprocess.CompletedProcess(argv, 0, stdout="herdr/mods/team/main.js\n", stderr="")
        if "git" in argv[0] and "rev-parse" in joined and "HEAD" in joined:
            return subprocess.CompletedProcess(argv, 0, stdout="bbbb22233334444\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--client", "--channel", "main", "--json"],
            cfg=cfg,
            hub_client=hub,
            cmd_runner=fake_cmd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True

        joined_calls = [" ".join(c) for c in cmd_calls]
        assert any("git" in c and "fetch" in c for c in joined_calls), joined_calls
        assert any("git" in c and "merge" in c and "--ff-only" in c for c in joined_calls), joined_calls
        assert not any("uv" in c and "tool" in c and "install" in c for c in joined_calls), joined_calls
        assert (herdr_home / "mods" / "team" / "main.js").read_text(encoding="utf-8") == "// synced main 0.3.0\n"
        assert any("drain" in c for c in joined_calls), joined_calls
    finally:
        hub.close()


def test_upgrade_client_standalone_extracts_tarball_runs_uv_and_stamps_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")

    tar_bytes = _make_release_tarball_bytes(version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
        tarball_bytes=tar_bytes,
    )

    cmd_calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--client", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            cmd_runner=fake_cmd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True

        joined_calls = [" ".join(c) for c in cmd_calls]
        assert any("uv" in c and "tool" in c and "install" in c for c in joined_calls), joined_calls
        assert (herdr_home / "mods" / "team" / "main.js").read_text(encoding="utf-8") == "// team main 0.3.0\n"
        meta_path = herdr_home / "mods" / "team" / "install-meta.json"
        assert meta_path.is_file()
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["version"] == "0.3.0"
        assert meta["tag"] == "v0.3.0"
    finally:
        hub.close()


def test_upgrade_client_windows_handoff_spawns_powershell_and_status_reads_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    # Python 3.13 shutil.which() consults _winapi when sys.platform is win32, which is None on POSIX.
    fake_windows_bins = {
        "uv": "C:\\Users\\test\\.local\\bin\\uv.exe",
        "powershell": "powershell.exe",
        "pwsh": "powershell.exe",
    }
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_k: fake_windows_bins.get(str(name)))
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(home_dir / "AppData" / "Local"))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")

    tar_bytes = _make_release_tarball_bytes(version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
        tarball_bytes=tar_bytes,
    )

    spawned: list[dict[str, Any]] = []

    class _FakePopen:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            self.pid = 42424
            spawned.append({"argv": list(argv), "kwargs": dict(kwargs)})

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--client", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            cmd_runner=fake_cmd,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("handed_off") is True
        status_file_raw = out.get("status_file")
        assert isinstance(status_file_raw, str) and status_file_raw
        assert len(spawned) >= 1

        spawn_argv = [str(x) for x in spawned[0]["argv"]]
        ps_argv = " ".join(spawn_argv).lower()
        assert "powershell" in ps_argv or "pwsh" in ps_argv

        # Assert detached process creation flags
        spawn_kwargs = spawned[0]["kwargs"]
        creationflags = int(spawn_kwargs.get("creationflags") or 0)
        start_new_session = bool(spawn_kwargs.get("start_new_session"))
        assert creationflags > 0 or start_new_session, f"Expected detached process flags, got {spawn_kwargs!r}"

        # Assert the generated .ps1 script exists on disk
        ps1_args = [arg for arg in spawn_argv if arg.lower().endswith(".ps1")]
        assert len(ps1_args) >= 1, f"Expected a .ps1 script path in {spawn_argv!r}"
        assert Path(ps1_args[0]).is_file(), f"Generated PowerShell helper missing: {ps1_args[0]}"

        # Verify initial status file if created, then overwrite with canonical completed schema
        status_path = Path(status_file_raw)
        if status_path.is_file():
            initial_status = json.loads(status_path.read_text(encoding="utf-8"))
            assert isinstance(initial_status, dict)
            assert initial_status.get("status") in ("running", "completed", "failed")
        else:
            status_path.parent.mkdir(parents=True, exist_ok=True)

        completed_payload = {
            "status": "completed",
            "ok": True,
            "target": "v0.3.0",
            "steps": [{"name": "install_cli", "ok": True}],
            "error": "",
        }
        status_path.write_text(json.dumps(completed_payload), encoding="utf-8")

        rc_status = cli.main(["upgrade", "status", "--json"], cfg=cfg, hub_client=hub)
        assert rc_status == 0
        status_out = json.loads(capsys.readouterr().out)
        assert status_out["status"] == "completed"
        assert status_out["ok"] is True
        assert status_out["target"] == "v0.3.0"
        assert status_out["steps"] == [{"name": "install_cli", "ok": True}]
        assert status_out["error"] == ""
        assert status_out["status_file"] == status_file_raw
    finally:
        hub.close()


def _make_systemd_hub_hc_runner(*, healthy_after_restart: bool = True) -> tuple[RealisticHcRunner, list[str]]:
    """Build a RealisticHcRunner simulating a Linux systemd_src hub on dev-box-01."""
    hc = RealisticHcRunner(
        machines=[{"id": "dev-box-01-core", "name": "dev-box-01", "state": "connected"}],
        core_id="local-core-1",
        core_name="laptop",
    )
    remote_ops: list[str] = []

    def _exec_handler(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        inner = argv[argv.index("--") + 1 :] if "--" in argv else list(argv)
        joined = " ".join(inner)
        script_text, marker_found, _stdin_payload = (input_text or "").partition(_HC_SCRIPT_MARKER)
        payload_text = f"{joined}\n{input_text or ''}"
        remote_ops.append(payload_text)

        if inner == ["uname", "-s"]:
            return subprocess.CompletedProcess(argv, 0, stdout="Linux\n", stderr="")
        if "systemctl" in joined and ("show" in joined or "cat" in joined or "status" in joined):
            unit_info = (
                "LoadState=loaded\n"
                "ActiveState=active\n"
                "WorkingDirectory=/srv/herdr-flock\n"
                "ExecStart=/srv/herdr-flock/.venv/bin/team-hub\n"
                "FragmentPath=/home/remote/.config/systemd/user/herdr-team-hub.service\n"
            )
            return subprocess.CompletedProcess(argv, 0, stdout=unit_info, stderr="")
        if marker_found and "def run_swap_transaction" in script_text:
            if not healthy_after_restart:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps(
                        {
                            "ok": False,
                            "error": "healthz_failed",
                            "rolled_back": True,
                            "rollback": {"ok": True, "restored": "/srv/herdr-flock.prev"},
                        }
                    ),
                    stderr="post-restart /healthz failed; rolled back",
                )
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "layout": "systemd_src",
                        "backed_up_db": "/home/remote/.local/state/herdr-team/hub.db.bak",
                        "cold_import_ok": True,
                        "restarted": True,
                        "healthz_ok": True,
                    }
                ),
                stderr="",
            )
        if marker_found and "def detect_systemd_unit" in script_text:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "os": "Linux",
                        "layout": "systemd_src",
                        "unit": "herdr-team-hub.service",
                        "src_dir": "/srv/herdr-flock",
                        "venv_dir": "/srv/herdr-flock/.venv",
                        "db_path": "/home/remote/.local/state/herdr-team/hub.db",
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.exec_handler = _exec_handler
    return hc, remote_ops


def _make_real_swap_systemd_hc_runner(
    tmp_path: Path,
    *,
    tarball_bytes: bytes,
    healthy_after_restart: bool = False,
) -> tuple[RealisticHcRunner, dict[str, Any]]:
    """Execute the real REMOTE_SWAP_SCRIPT received on stdin against a local temp hub fixture."""
    remote_home = tmp_path / "remote-home"
    live_dir, _staged_dir, db_path, venv_python = _setup_local_hub_swap_fixture(tmp_path / "remote-hub")
    remote_home.mkdir(parents=True, exist_ok=True)
    state: dict[str, Any] = {
        "live_dir": live_dir,
        "db_path": db_path,
        "restarts": [],
        "swap_executed": False,
        "health_checks": [],
    }
    hc = RealisticHcRunner(
        machines=[{"id": "dev-box-01-core", "name": "dev-box-01", "state": "connected"}],
        core_id="local-core-1",
        core_name="laptop",
    )

    def _fake_run_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["systemctl", "--user", "restart"]:
            state["restarts"].append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    def _health_check(*, is_rollback: bool = False) -> bool:
        state["health_checks"].append(is_rollback)
        return is_rollback or healthy_after_restart

    _health_check._supports_is_rollback = True  # type: ignore[attr-defined]

    def _exec_handler(argv: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        script_text, marker_found, stdin_payload = (input_text or "").partition(_HC_SCRIPT_MARKER)
        if marker_found and "def detect_systemd_unit" in script_text:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "os": "Linux",
                        "layout": "systemd_src",
                        "unit": "herdr-team-hub.service",
                        "src_dir": str(live_dir),
                        "venv_dir": str(venv_python.parent.parent),
                        "db_path": str(db_path),
                    }
                ),
                stderr="",
            )
        if marker_found and "def run_swap_transaction" in script_text:
            state["swap_executed"] = True
            ns: dict[str, Any] = {"__name__": "test_remote_swap"}
            exec(compile(script_text, "<REMOTE_SWAP_SCRIPT>", "exec"), ns)  # noqa: S102
            ns["safe_download"] = lambda _url, _max_bytes, timeout=60: tarball_bytes
            payload = json.loads(stdin_payload)
            result = ns["run_swap_transaction"](
                payload,
                run_cmd=_fake_run_cmd,
                health_check=_health_check,
                home=remote_home,
            )
            return subprocess.CompletedProcess(
                argv,
                0 if result.get("ok") else 1,
                stdout=json.dumps(result),
                stderr="" if result.get("ok") else str(result.get("error") or ""),
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.exec_handler = _exec_handler
    return hc, state


def test_upgrade_server_linux_systemd_hub_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    _patch_upgrade_symbols(
        monkeypatch,
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
        tarball_bytes=_make_release_tarball_bytes(version="0.3.0"),
    )

    hc, remote_ops = _make_systemd_hub_hc_runner(healthy_after_restart=True)
    hub, _ = _make_mock_hub_client(version="0.3.0", git_sha="bbbb222", health_ok=True)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--server", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("ok") is True
        assert any("--on" in call and "dev-box-01" in call for call in hc.calls)
        assert len(remote_ops) >= 1
    finally:
        hub.close()


def test_upgrade_server_rolls_back_when_healthz_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    tarball_bytes = _make_release_tarball_bytes(version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
        tarball_bytes=tarball_bytes,
    )

    hc, swap_state = _make_real_swap_systemd_hc_runner(
        tmp_path,
        tarball_bytes=tarball_bytes,
        healthy_after_restart=False,
    )
    hub, _ = _make_mock_hub_client(version="0.2.0", git_sha="aaaa111", health_ok=False)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--server", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc,
        )
        assert rc != 0
        assert swap_state["swap_executed"] is True
        out = json.loads(capsys.readouterr().out)
        assert out.get("ok") is False
        server_out = out["server"]
        assert server_out["rolled_back"] is True
        assert isinstance(server_out.get("rollback"), dict)
        assert server_out["rollback"].get("ok") is True
        assert (swap_state["live_dir"] / "MARKER").read_text(encoding="utf-8") == "v1-live\n"
        assert len(swap_state["restarts"]) >= 2
        assert swap_state["health_checks"] == [False, True]
    finally:
        hub.close()


def test_upgrade_server_unsupported_non_systemd_hub_returns_manual_steps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    _patch_upgrade_symbols(
        monkeypatch,
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
    )

    hc = _make_macos_unsupported_hc_runner("mac-hub")
    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="mac-hub")
    try:
        rc = cli.main(
            ["upgrade", "--server", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc,
        )
        assert rc != 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("error") == "unsupported_hub_layout" or out.get("layout") == "unsupported_hub_layout"
        manual_steps = out.get("manual_steps")
        assert isinstance(manual_steps, list) and len(manual_steps) > 0
    finally:
        hub.close()


def test_upgrade_all_runs_server_first_and_aborts_before_client_on_server_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    mod_dir = _install_fake_local_mod(herdr_home, version="0.2.0")

    repo_dir = _make_fake_repo_checkout(tmp_path / "repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "main",
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0"),
        tarball_bytes=_make_release_tarball_bytes(version="0.3.0"),
    )

    # Server fails healthz -> rollback & fail
    hc, _ = _make_systemd_hub_hc_runner(healthy_after_restart=False)
    hub, _ = _make_mock_hub_client(version="0.2.0", git_sha="aaaa111", health_ok=False)
    client_cmd_calls: list[list[str]] = []

    def tracking_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        client_cmd_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(
            ["upgrade", "--all", "--ref", "v0.3.0", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=hc,
            cmd_runner=tracking_cmd,
        )
        assert rc != 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("ok") is False
        assert out["server"]["rolled_back"] is True
        assert out["server"]["rollback"]["ok"] is True
        # Client upgrade MUST NOT have executed after server failure!
        assert not any("merge" in argv or "fetch" in argv or (argv and argv[0] == "uv") for argv in client_cmd_calls)
        assert (mod_dir / "main.js").read_text(encoding="utf-8") == "// existing mod 0.2.0\n"
    finally:
        hub.close()


def _setup_local_hub_swap_fixture(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """Create real SQLite hub.db, live_dir (v1), staged_dir (v2), and fake venv python path."""
    db_path = tmp_path / "state" / "hub.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, status TEXT NOT NULL)")
        conn.execute("INSERT INTO runs (id, status) VALUES ('run-1', 'running')")
        conn.commit()
    finally:
        conn.close()

    live_dir = tmp_path / "herdr-flock"
    (live_dir / "src" / "herdr_team").mkdir(parents=True)
    (live_dir / "src" / "herdr_team" / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    (live_dir / "MARKER").write_text("v1-live\n", encoding="utf-8")

    staged_dir = tmp_path / "staged-v2"
    (staged_dir / "src" / "herdr_team").mkdir(parents=True)
    (staged_dir / "src" / "herdr_team" / "__init__.py").write_text('__version__ = "0.3.0"\n', encoding="utf-8")
    (staged_dir / "MARKER").write_text("v2-staged\n", encoding="utf-8")

    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n", encoding="utf-8")
    return live_dir, staged_dir, db_path, venv_python


def test_execute_systemd_hub_swap_real_sqlite_backup_atomic_swap_and_prev_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from herdr_team._upgrade_server import execute_systemd_hub_swap

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    live_dir, staged_dir, db_path, venv_python = _setup_local_hub_swap_fixture(tmp_path)
    cmd_calls: list[list[str]] = []

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    res = execute_systemd_hub_swap(
        live_dir,
        staged_dir,
        db_path=db_path,
        venv_python=venv_python,
        unit_name="herdr-team-hub.service",
        cmd_runner=fake_cmd,
        health_check=lambda: True,
    )
    assert res["ok"] is True
    assert res.get("rolled_back") is False

    # (a) SQLite .backup() produced a real, readable SQLite backup copy with intact rows
    backup_db = Path(str(res["backup_db"]))
    assert backup_db.is_file()
    bconn = sqlite3.connect(str(backup_db))
    try:
        rows = bconn.execute("SELECT id, status FROM runs").fetchall()
    finally:
        bconn.close()
    assert rows == [("run-1", "running")]

    # (c) Atomic swap replaced live_dir with staged v2 and retained .prev-* sibling with v1
    assert (live_dir / "MARKER").read_text(encoding="utf-8") == "v2-staged\n"
    prev_dirs = [p for p in tmp_path.iterdir() if p.is_dir() and p.name.startswith(f"{live_dir.name}.prev")]
    assert len(prev_dirs) == 1
    assert (prev_dirs[0] / "MARKER").read_text(encoding="utf-8") == "v1-live\n"
    assert any("systemctl" in " ".join(c) and "restart" in " ".join(c) for c in cmd_calls)


def test_execute_systemd_hub_swap_cold_import_failure_aborts_before_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from herdr_team._upgrade_server import execute_systemd_hub_swap

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    live_dir, staged_dir, db_path, venv_python = _setup_local_hub_swap_fixture(tmp_path)
    cmd_calls: list[list[str]] = []

    def failing_cold_import(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(list(argv))
        if str(venv_python) in argv[0] or "python" in argv[0]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ImportError: broken wheel")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    res = execute_systemd_hub_swap(
        live_dir,
        staged_dir,
        db_path=db_path,
        venv_python=venv_python,
        unit_name="herdr-team-hub.service",
        cmd_runner=failing_cold_import,
        health_check=lambda: True,
    )
    assert res["ok"] is False
    # (b) Live tree MUST remain completely untouched and systemctl restart MUST NOT run
    assert (live_dir / "MARKER").read_text(encoding="utf-8") == "v1-live\n"
    assert not any("systemctl" in " ".join(c) and "restart" in " ".join(c) for c in cmd_calls)


def test_execute_systemd_hub_swap_healthz_failure_restores_prev_and_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from herdr_team._upgrade_server import execute_systemd_hub_swap

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    live_dir, staged_dir, db_path, venv_python = _setup_local_hub_swap_fixture(tmp_path)
    restart_calls: list[list[str]] = []
    health_calls = 0

    def fake_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        joined = " ".join(argv)
        if "systemctl" in joined and "restart" in joined:
            restart_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def flaky_health() -> bool:
        nonlocal health_calls
        health_calls += 1
        return health_calls >= 2

    res = execute_systemd_hub_swap(
        live_dir,
        staged_dir,
        db_path=db_path,
        venv_python=venv_python,
        unit_name="herdr-team-hub.service",
        cmd_runner=fake_cmd,
        health_check=flaky_health,
    )
    assert res["ok"] is False
    assert res.get("rolled_back") is True
    # (d) Failed post-restart /healthz MUST genuinely restore .prev-* back to live_dir and restart unit again
    assert (live_dir / "MARKER").read_text(encoding="utf-8") == "v1-live\n"
    assert len(restart_calls) >= 2, f"Expected initial restart + rollback restart, got {restart_calls!r}"


def test_doctor_json_includes_cli_hub_and_mod_git_shas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    hub_tok = tmp_path / "hub-token"
    hub_tok.write_text(f"{HUB_TOKEN}\n", encoding="utf-8")
    hub_tok.chmod(0o600)
    _install_fake_local_mod(herdr_home, version=__version__, git_sha="mod9876", tag=f"v{__version__}")

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        discover_identity=False,
        hub_git_sha="hub5432",
        agents_dir=tmp_path / "agents",
        teams_dir=tmp_path / "teams",
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://127.0.0.1:8421", HUB_TOKEN, transport=transport)
    hc = RealisticHcRunner(core_id="local-core-1", core_name="laptop")
    cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://127.0.0.1:8421",
        hub_token_file=str(hub_tok),
        bd_token_file=str(tmp_path / "missing-bd-token"),
        default_machine="local",
    )
    try:
        rc = cli.main(["doctor", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
        assert rc in (0, 1)
        out = json.loads(capsys.readouterr().out)
        versions = out["versions"]
        assert "cli_git_sha" in versions
        assert "hub_git_sha" in versions
        assert "mod_git_sha" in versions
        assert versions["hub_git_sha"] == "hub5432"
        assert versions["mod_git_sha"] == "mod9876"
    finally:
        hub.close()
        app.state.store.close()


def test_upgrade_editable_main_pins_exact_target_sha_and_fetches_missing_sha(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """C-168: editable --channel main merges exact cached SHA instead of moving origin/main."""
    monkeypatch.setattr(sys, "platform", "linux")
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")

    pinned_sha = "1111aaa2222bbb3333ccc4444"
    repo_dir = _make_fake_repo_checkout(tmp_path / "pin-repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "0000aaa1111",
            "dirty": False,
            "branch": "main",
        },
        cached_updates=_sample_cached_updates(main_sha=pinned_sha),
    )

    calls: list[list[str]] = []

    def _cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if "cat-file" in argv:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="missing")
        if "rev-parse" in argv and "HEAD" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{pinned_sha}\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client(cached_updates=_sample_cached_updates(main_sha=pinned_sha))
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(["upgrade", "--client", "--channel", "main", "--json"], cfg=cfg, hub_client=hub, cmd_runner=_cmd)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert any(c[-3:] == ["fetch", "origin", pinned_sha] for c in calls), calls
        merge_calls = [c for c in calls if "merge" in c and "--ff-only" in c]
        assert len(merge_calls) == 1
        assert merge_calls[0][-1] == pinned_sha
        assert "origin/main" not in merge_calls[0]
    finally:
        hub.close()


@pytest.mark.parametrize(
    ("extra_args", "branch"),
    [
        (["--channel", "releases"], "feat/topic"),
        (["--channel", "releases", "--ref", "v0.3.0"], "feat/topic"),
        (["--channel", "main", "--ref", "1111aaa2222bbb"], "feat/topic"),
        (["--channel", "releases"], ""),
    ],
)
def test_upgrade_editable_rejects_non_main_branch_unconditionally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra_args: list[str],
    branch: str,
) -> None:
    """C-167: non-main branch guard applies across releases, main, --ref, and detached HEAD."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")

    repo_dir = _make_fake_repo_checkout(tmp_path / "branch-repo", version="0.3.0")
    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "editable_git",
            "repo_root": str(repo_dir),
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": branch,
        },
        cached_updates=_sample_cached_updates(tag="v0.3.0", main_sha="1111aaa2222bbb"),
    )

    calls: list[list[str]] = []

    def _cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if "--abbrev-ref" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="HEAD\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hub, _ = _make_mock_hub_client()
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(["upgrade", "--client", *extra_args, "--json"], cfg=cfg, hub_client=hub, cmd_runner=_cmd)
        assert rc != 0
        out = json.loads(capsys.readouterr().out)
        assert out["error"] == "non_main_branch"
        assert not any("fetch" in c or "merge" in c or (c and c[0] == "uv") for c in calls)
    finally:
        hub.close()


def test_upgrade_ignores_hub_updates_with_mismatched_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """C-169: _probe_hub_and_fetch_updates rejects hub /updates from a different repo."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0", git_sha="aaaa111")

    wrong_repo_updates = {**_sample_cached_updates(tag="v9.9.9"), "repo": "evil/fork"}
    expected_updates = _sample_cached_updates(tag="v0.3.0")
    recorded = _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
        cached_updates=expected_updates,
    )
    hub, _ = _make_mock_hub_client(version="0.2.0", git_sha="aaaa111", cached_updates=wrong_repo_updates)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        rc = cli.main(["upgrade", "check", "--json"], cfg=cfg, hub_client=hub)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["target_id"] == "v0.3.0"
        assert len(recorded["fetch_calls"]) == 1
        assert recorded["fetch_calls"][0]["kwargs"]["repo"] == "jstillwa/herdr-flock"
    finally:
        hub.close()


def test_normalize_releases_fails_closed_on_invalid_sha256sums_asset(tmp_path: Path) -> None:
    """C-170: invalid, empty, or duplicate SHA256SUMS.txt assets fail closed instead of dropping verification."""
    from herdr_team.updates import _normalize_releases, fetch_github_updates

    repo = "jstillwa/herdr-flock"
    for bad_assets in (
        [{"name": "SHA256SUMS.txt", "browser_download_url": "https://evil.test/SHA256SUMS.txt"}],
        [{"name": "SHA256SUMS.txt", "browser_download_url": ""}],
        [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": f"https://github.com/{repo}/releases/download/v0.3.0/SHA256SUMS.txt",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://evil.test/SHA256SUMS.txt",
            },
        ],
    ):
        raw = json.dumps(
            [
                {
                    "tag_name": "v0.3.0",
                    "name": "v0.3.0",
                    "published_at": "2026-12-14T00:00:00Z",
                    "draft": False,
                    "prerelease": False,
                    "assets": bad_assets,
                }
            ]
        )
        with pytest.raises(ValueError, match="SHA256SUMS"):
            _normalize_releases(raw, repo)

    # fetch_github_updates preserves prior cache and sets last_error rather than caching an unverified release
    cache_path = tmp_path / "update-cache.json"
    good_raw = json.dumps(
        [
            {
                "tag_name": "v0.2.0",
                "name": "v0.2.0",
                "published_at": "2026-12-01T00:00:00Z",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": f"https://github.com/{repo}/releases/download/v0.2.0/SHA256SUMS.txt",
                    }
                ],
            }
        ]
    )
    bad_raw = json.dumps(
        [
            {
                "tag_name": "v0.3.0",
                "name": "v0.3.0",
                "published_at": "2026-12-14T00:00:00Z",
                "draft": False,
                "prerelease": False,
                "assets": [{"name": "SHA256SUMS.txt", "browser_download_url": "https://evil.test/SHA256SUMS.txt"}],
            }
        ]
    )
    first = fetch_github_updates(
        repo=repo,
        cache_path=cache_path,
        force=True,
        http_get=lambda url, _h: (200, {}, good_raw) if "/releases" in url else (304, {}, ""),
    )
    assert [r["tag_name"] for r in first["releases"]] == ["v0.2.0"]
    second = fetch_github_updates(
        repo=repo,
        cache_path=cache_path,
        force=True,
        http_get=lambda url, _h: (200, {}, bad_raw) if "/releases" in url else (304, {}, ""),
    )
    assert [r["tag_name"] for r in second["releases"]] == ["v0.2.0"]
    assert "SHA256SUMS" in second["last_error"]


def test_upgrade_dry_run_hub_unreachable_does_not_write_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """C-178: team upgrade --dry-run never creates or mutates update-cache.json when hub is unreachable."""
    import herdr_team.updates as updates_mod

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    herdr_home = tmp_path / "herdr-home"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    _install_fake_local_mod(herdr_home, version="0.2.0")
    cache_path = home_dir / ".local" / "state" / "herdr-team" / "update-cache.json"

    _patch_upgrade_symbols(
        monkeypatch,
        cli_info={
            "mode": "uv_tool",
            "repo_root": "",
            "version": "0.2.0",
            "git_sha": "aaaa111",
            "dirty": False,
            "branch": "",
        },
    )

    def _unreachable_get(_url: str, _headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        raise OSError("network unreachable")

    monkeypatch.setattr(updates_mod, "_default_http_get", _unreachable_get)
    hub, _ = _make_mock_hub_client(offline=True)
    cfg = TeamConfig(hub_url="http://198.51.100.10:8421", hub_machine="dev-box-01")
    try:
        # 1. With --ref v0.3.0: dry-run skips update fetch entirely and creates no cache file
        rc_ref = cli.main(["upgrade", "--client", "--dry-run", "--ref", "v0.3.0", "--json"], cfg=cfg, hub_client=hub)
        assert rc_ref == 0
        out_ref = json.loads(capsys.readouterr().out)
        assert out_ref["dry_run"] is True
        assert not cache_path.exists()

        # 2. Without --ref: fetch runs with persist_cache=False and still creates no cache file
        rc_no_ref = cli.main(["upgrade", "--client", "--dry-run", "--json"], cfg=cfg, hub_client=hub)
        assert rc_no_ref != 0  # no cached release found
        capsys.readouterr()
        assert not cache_path.exists()

        # 3. Existing stale cache file is never modified during --dry-run
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        stale = '{"repo":"jstillwa/herdr-flock","checked_at":"2020-01-01T00:00:00Z","releases":[],"main":{}}\n'
        cache_path.write_text(stale, encoding="utf-8")
        cli.main(["upgrade", "--client", "--dry-run", "--json"], cfg=cfg, hub_client=hub)
        capsys.readouterr()
        assert cache_path.read_text(encoding="utf-8") == stale
    finally:
        hub.close()


def test_handoff_windows_upgrade_locks_and_uses_per_run_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C-173: concurrent Windows handoffs lock upgrade.lock and write immutable per-run handoff directories."""
    import fcntl
    import os as _os

    from herdr_team._upgrade_client import _handoff_windows_upgrade

    home_dir = tmp_path / "home"
    herdr_home = tmp_path / "herdr-home"
    status_path = home_dir / ".local" / "state" / "herdr-team" / "upgrade-status.json"
    spawned: list[list[str]] = []

    class _FakeProc:
        pid = 4242

    def _fake_popen(argv: list[str], **_kw: Any) -> _FakeProc:
        spawned.append(list(argv))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    base_kw: dict[str, Any] = {
        "src_dir": tmp_path / "src",
        "staged_dir": None,
        "editable": False,
        "herdr_home": herdr_home,
        "home_dir": home_dir,
        "status_path": status_path,
        "target_ref": "v0.3.0",
        "channel": "releases",
        "meta": {"version": "0.3.0"},
        "steps": [],
    }
    r1 = _handoff_windows_upgrade(**base_kw)
    r2 = _handoff_windows_upgrade(**{**base_kw, "target_ref": "v0.3.1", "steps": []})
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["handoff_config"] != r2["handoff_config"]
    assert r1["helper_script"] != r2["helper_script"]
    assert Path(r1["handoff_config"]).is_file() and Path(r2["handoff_config"]).is_file()
    assert json.loads(Path(r1["handoff_config"]).read_text(encoding="utf-8"))["target_ref"] == "v0.3.0"
    assert json.loads(Path(r2["handoff_config"]).read_text(encoding="utf-8"))["target_ref"] == "v0.3.1"

    # Holding upgrade.lock blocks a concurrent handoff without overwriting upgrade-status.json
    prev_status = status_path.read_text(encoding="utf-8")
    lock_path = status_path.parent / "upgrade.lock"
    fd = _os.open(str(lock_path), _os.O_CREAT | _os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r_blocked = _handoff_windows_upgrade(**{**base_kw, "target_ref": "v9.9.9", "steps": []})
        assert r_blocked["ok"] is False
        assert r_blocked["error"] == "upgrade_in_progress"
        assert len(spawned) == 2
        assert status_path.read_text(encoding="utf-8") == prev_status
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        _os.close(fd)


def test_windows_handoff_drain_process_filter_is_scoped() -> None:
    """C-174: Test-IsHerdrDrainProcess kills only uv-tool / drain --watch / drain-runner processes."""
    import re
    import shutil

    from herdr_team._upgrade_client import _WINDOWS_HANDOFF_PS1

    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh not installed")
    match = re.search(r"(function Test-IsHerdrDrainProcess.*?\n\})", _WINDOWS_HANDOFF_PS1, re.DOTALL)
    assert match is not None
    ps_script = (
        match.group(1)
        + """
$uv = 'C:\\Users\\u\\AppData\\Roaming\\uv\\tools\\herdr-team'
$bin = 'C:\\Users\\u\\.local\\bin'
$cases = @(
  @{ n='team.exe'; e='C:\\Users\\u\\AppData\\Roaming\\uv\\tools\\herdr-team\\Scripts\\team.exe'; c='team.exe status'; want=$true },
  @{ n='team.exe'; e='C:\\Users\\u\\.local\\bin\\team.exe'; c='team.exe messages drain --watch'; want=$true },
  @{ n='team.exe'; e='C:\\Users\\u\\.local\\bin\\team.exe'; c='team.exe status'; want=$false },
  @{ n='team.exe'; e='C:\\other\\team.exe'; c='team.exe messages drain --watch'; want=$false },
  @{ n='python.exe'; e='C:\\Users\\u\\AppData\\Roaming\\uv\\tools\\herdr-team-other\\python.exe'; c='python.exe'; want=$false },
  @{ n='Code.exe'; e='C:\\VSCode\\Code.exe'; c='Code.exe drain-runner.ps1'; want=$false },
  @{ n='pwsh.exe'; e='C:\\pwsh\\pwsh.exe'; c='pwsh.exe -c "pytest -k messages drain"'; want=$false },
  @{ n='powershell.exe'; e='C:\\ps\\powershell.exe'; c='powershell.exe -NoProfile -File "C:\\Users\\u\\AppData\\Local\\herdr-team\\drain-runner.ps1"'; want=$true }
)
foreach ($tc in $cases) {
  $got = Test-IsHerdrDrainProcess $tc.n $tc.e $tc.c $uv $bin
  if ($got -ne $tc.want) { Write-Error "Mismatch for $($tc.n) / $($tc.c): got=$got want=$($tc.want)"; exit 1 }
}
"""
    )
    proc = subprocess.run([pwsh, "-NoProfile", "-Command", ps_script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
