"""Unit tests for UpgradeConfig, install identity metadata, and GitHub update checking."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import __version__, cli
from herdr_team.agents import FileParseError
from herdr_team.config import TeamConfig, config_to_dict, load_config, save_config


def test_upgrade_config_defaults_and_team_config_integration() -> None:
    from herdr_team.config import UpgradeConfig, upgrade_to_dict

    default = UpgradeConfig()
    assert default.channel == "releases"
    assert default.repo == "jstillwa/herdr-flock"
    assert default.auto_check is True
    assert default.check_interval_hours == 6

    cfg = TeamConfig()
    assert cfg.upgrade == default

    expected_dict = {
        "channel": "releases",
        "repo": "jstillwa/herdr-flock",
        "auto_check": True,
        "check_interval_hours": 6,
    }
    assert upgrade_to_dict(default) == expected_dict
    assert config_to_dict(cfg)["upgrade"] == expected_dict


def test_upgrade_config_validation_rules() -> None:
    from herdr_team.config import UpgradeConfig, upgrade_from_dict, validate_upgrade_config

    valid_main = validate_upgrade_config(
        UpgradeConfig(
            channel="main",
            repo="org_1/repo-2.py",
            auto_check=False,
            check_interval_hours=1,
        )
    )
    assert valid_main.channel == "main"
    assert valid_main.repo == "org_1/repo-2.py"
    assert valid_main.auto_check is False
    assert valid_main.check_interval_hours == 1

    valid_max = validate_upgrade_config(UpgradeConfig(check_interval_hours=168))
    assert valid_max.check_interval_hours == 168

    for bad_channel in ("beta", "nightly", "", 123):
        with pytest.raises(ValueError):
            validate_upgrade_config(UpgradeConfig(channel=bad_channel))  # type: ignore[arg-type]

    for bad_repo in (
        "https://evil.test/x",
        "../bad",
        "noslash",
        "a/b/c",
        "",
        "owner /repo",
        "owner/repo?x=1",
    ):
        with pytest.raises(ValueError):
            validate_upgrade_config(UpgradeConfig(repo=bad_repo))

    for bad_auto in ("true", 1, 0, None):
        with pytest.raises(ValueError):
            validate_upgrade_config(UpgradeConfig(auto_check=bad_auto))  # type: ignore[arg-type]

    for bad_hours in (True, False, 0, -1, 169, "6", 1.5, None):
        with pytest.raises(ValueError):
            validate_upgrade_config(UpgradeConfig(check_interval_hours=bad_hours))  # type: ignore[arg-type]

    merged = upgrade_from_dict(
        {"channel": "main", "check_interval_hours": 24},
        base=UpgradeConfig(repo="owner/custom", auto_check=False),
    )
    assert merged == UpgradeConfig(
        channel="main",
        repo="owner/custom",
        auto_check=False,
        check_interval_hours=24,
    )

    with pytest.raises(ValueError):
        upgrade_from_dict("not-a-dict")  # type: ignore[arg-type]


def test_upgrade_config_toml_round_trip_and_invalid_section(tmp_path: Path) -> None:
    from herdr_team.config import UpgradeConfig

    cfg_path = tmp_path / "config.toml"
    cfg = TeamConfig(
        upgrade=UpgradeConfig(
            channel="main",
            repo="owner/repo",
            auto_check=False,
            check_interval_hours=12,
        )
    )
    save_config(cfg, cfg_path)
    raw = cfg_path.read_text(encoding="utf-8")
    assert "[upgrade]" in raw

    loaded = load_config(cfg_path, apply_env=False)
    assert loaded.upgrade == cfg.upgrade

    minimal_path = tmp_path / "minimal.toml"
    minimal_path.write_text('default_machine = "local"\n', encoding="utf-8")
    loaded_default = load_config(minimal_path, apply_env=False)
    assert loaded_default.upgrade == UpgradeConfig()

    bad_path = tmp_path / "bad.toml"
    bad_path.write_text('[upgrade]\nchannel = "invalid"\n', encoding="utf-8")
    with pytest.raises((FileParseError, ValueError)):
        load_config(bad_path, apply_env=False)


def test_cli_config_set_persists_upgrade_section(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.toml"
    rc = cli.main(
        [
            "config",
            "set",
            "--upgrade-channel",
            "main",
            "--upgrade-repo",
            "owner/repo",
            "--no-upgrade-auto-check",
            "--upgrade-check-interval-hours",
            "12",
            "--json",
        ],
        config_path=cfg_path,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["config"]["upgrade"] == {
        "channel": "main",
        "repo": "owner/repo",
        "auto_check": False,
        "check_interval_hours": 12,
    }

    reloaded = load_config(cfg_path, apply_env=False)
    assert reloaded.upgrade.channel == "main"
    assert reloaded.upgrade.repo == "owner/repo"
    assert reloaded.upgrade.auto_check is False
    assert reloaded.upgrade.check_interval_hours == 12

    rc2 = cli.main(
        ["config", "set", "--upgrade-auto-check", "--json"],
        config_path=cfg_path,
    )
    assert rc2 == 0
    payload2 = json.loads(capsys.readouterr().out)
    assert payload2["config"]["upgrade"]["auto_check"] is True


def test_parse_semver_and_compare_versions() -> None:
    from herdr_team._install_meta import (
        INSTALL_META_FILENAME,
        compare_versions,
        parse_semver,
    )

    assert INSTALL_META_FILENAME == "install-meta.json"

    assert parse_semver("v0.2.0") == (0, 2, 0)
    assert parse_semver("0.2.0") == (0, 2, 0)
    assert parse_semver("v1.12.3") == (1, 12, 3)

    for non_stable in ("v0.2.0-rc1", "0.2.0-alpha.1", "0.2", "invalid", "", "v1.2.3+build.1"):
        assert parse_semver(non_stable) is None

    assert compare_versions("0.2.0", "v0.3.0") == -1
    assert compare_versions("v0.2.0", "0.2.0") == 0
    assert compare_versions("0.10.0", "0.2.0") == 1
    assert compare_versions("0.2.1", "0.2.0") == 1


def test_write_install_meta_and_detect_local_mod_install(tmp_path: Path) -> None:
    from herdr_team._install_meta import (
        INSTALL_META_FILENAME,
        detect_local_mod_install,
        write_install_meta,
    )

    herdr_home = tmp_path / "herdr-home"
    missing = detect_local_mod_install(herdr_home)
    assert set(missing.keys()) >= {"installed", "version", "git_sha", "tag", "channel"}
    assert missing["installed"] is False

    mod_dir = herdr_home / "mods" / "team"
    mod_dir.mkdir(parents=True)
    (mod_dir / "mod.json").write_text(json.dumps({"name": "team", "version": "0.2.0"}), encoding="utf-8")
    (mod_dir / "main.js").write_text("// mod\n", encoding="utf-8")

    no_meta = detect_local_mod_install(herdr_home)
    assert no_meta["installed"] is True
    assert no_meta["version"] == "0.2.0"
    assert not no_meta["git_sha"]

    written = write_install_meta(
        mod_dir,
        version="0.3.0",
        git_sha="abc1234deadbeef",
        channel="releases",
        tag="v0.3.0",
        source="tarball",
    )
    assert written == mod_dir / INSTALL_META_FILENAME
    raw_meta = json.loads(written.read_text(encoding="utf-8"))
    assert raw_meta["version"] == "0.3.0"
    assert raw_meta["git_sha"] == "abc1234deadbeef"
    assert raw_meta["channel"] == "releases"
    assert raw_meta["tag"] == "v0.3.0"
    assert raw_meta["source"] == "tarball"

    with_meta = detect_local_mod_install(herdr_home)
    assert with_meta["installed"] is True
    assert with_meta["version"] == "0.3.0"
    assert with_meta["git_sha"] == "abc1234deadbeef"
    assert with_meta["tag"] == "v0.3.0"
    assert with_meta["channel"] == "releases"


def test_detect_local_cli_install_modes(tmp_path: Path) -> None:
    from herdr_team._install_meta import detect_local_cli_install

    # 1. Editable git checkout (clean vs dirty)
    git_repo = tmp_path / "git-repo"
    (git_repo / ".git").mkdir(parents=True)
    (git_repo / "pyproject.toml").write_text('[project]\nname = "herdr-team"\n', encoding="utf-8")
    pkg_git = git_repo / "src" / "herdr_team" / "__init__.py"
    pkg_git.parent.mkdir(parents=True)
    pkg_git.write_text('__version__ = "0.2.0"\n', encoding="utf-8")

    def _make_git_runner(dirty_output: str) -> Any:
        def _run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            cmd = " ".join(argv)
            if "rev-parse" in cmd and "--abbrev-ref" in cmd:
                return subprocess.CompletedProcess(argv, 0, stdout="main\n", stderr="")
            if "rev-parse" in cmd and "HEAD" in cmd:
                return subprocess.CompletedProcess(argv, 0, stdout="111111122222223333333\n", stderr="")
            if "status" in cmd and "--porcelain" in cmd:
                return subprocess.CompletedProcess(argv, 0, stdout=dirty_output, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        return _run

    clean_info = detect_local_cli_install(pkg_file=pkg_git, cmd_runner=_make_git_runner(""))
    assert set(clean_info.keys()) >= {"mode", "repo_root", "version", "git_sha", "dirty", "branch"}
    assert clean_info["mode"] == "editable_git"
    assert Path(str(clean_info["repo_root"])).resolve() == git_repo.resolve()
    assert str(clean_info["git_sha"]).startswith("1111111")
    assert clean_info["branch"] == "main"
    assert clean_info["dirty"] is False
    assert clean_info["version"] == __version__

    dirty_info = detect_local_cli_install(
        pkg_file=pkg_git,
        cmd_runner=_make_git_runner(" M src/herdr_team/cli.py\n"),
    )
    assert dirty_info["mode"] == "editable_git"
    assert dirty_info["dirty"] is True

    # Failing runner proves git is NEVER invoked outside .git repos.
    def _forbid_git(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"git must not be invoked outside a .git repo: {argv}")

    # 2. Standalone source checkout (pyproject.toml present, no .git)
    src_root = tmp_path / "standalone"
    src_root.mkdir()
    (src_root / "pyproject.toml").write_text('[project]\nname = "herdr-team"\n', encoding="utf-8")
    pkg_src = src_root / "src" / "herdr_team" / "__init__.py"
    pkg_src.parent.mkdir(parents=True)
    pkg_src.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    standalone_info = detect_local_cli_install(pkg_file=pkg_src, cmd_runner=_forbid_git)
    assert standalone_info["mode"] == "standalone_src"

    # 3. Installed uv tool (site-packages without .git or pyproject.toml)
    pkg_tool = tmp_path / "venv" / "lib" / "python3.13" / "site-packages" / "herdr_team" / "__init__.py"
    pkg_tool.parent.mkdir(parents=True)
    pkg_tool.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    tool_info = detect_local_cli_install(pkg_file=pkg_tool, cmd_runner=_forbid_git)
    assert tool_info["mode"] == "uv_tool"


def _sample_releases_json() -> str:
    return json.dumps(
        [
            {
                "tag_name": "v0.5.0",
                "name": "Draft Release",
                "body": "Work in progress",
                "published_at": "2026-12-14T00:00:00Z",
                "html_url": "https://github.com/jstillwa/herdr-flock/releases/tag/v0.5.0",
                "draft": True,
                "prerelease": False,
            },
            {
                "tag_name": "v0.4.0-rc1",
                "name": "RC 1",
                "body": "Release candidate",
                "published_at": "2026-12-13T00:00:00Z",
                "html_url": "https://github.com/jstillwa/herdr-flock/releases/tag/v0.4.0-rc1",
                "draft": False,
                "prerelease": True,
            },
            {
                "tag_name": "v0.3.0",
                "name": "v0.3.0",
                "body": "- Added upgrades",
                "published_at": "2026-12-12T00:00:00Z",
                "html_url": "https://github.com/jstillwa/herdr-flock/releases/tag/v0.3.0",
                "draft": False,
                "prerelease": False,
            },
            {
                "tag_name": "v0.2.0",
                "name": "v0.2.0",
                "body": "- Initial release",
                "published_at": "2026-12-01T00:00:00Z",
                "html_url": "https://github.com/jstillwa/herdr-flock/releases/tag/v0.2.0",
                "draft": False,
                "prerelease": False,
            },
        ]
    )


def _sample_main_commit_json(sha: str = "aaaaaaa111111122222223333333444444455555") -> str:
    return json.dumps(
        {
            "sha": sha,
            "html_url": f"https://github.com/jstillwa/herdr-flock/commit/{sha}",
            "commit": {
                "message": "feat: add upgrade checker\n\nDetails",
                "author": {"date": "2026-12-14T10:00:00Z", "name": "Dev"},
            },
        }
    )


def _sample_commits_list_json(head_sha: str = "aaaaaaa111111122222223333333444444455555") -> str:
    return json.dumps(
        [
            {
                "sha": head_sha,
                "commit": {
                    "message": "feat: add upgrade checker",
                    "author": {"name": "Dev", "date": "2026-12-14T10:00:00Z"},
                },
            },
            {
                "sha": "bbbbbbb111111122222223333333444444455555",
                "commit": {
                    "message": "fix: tighten installer",
                    "author": {"name": "Dev", "date": "2026-12-13T10:00:00Z"},
                },
            },
        ]
    )


_SAMPLE_CHANGELOG = (
    "# Changelog\n\n"
    "## [Unreleased]\n\n"
    "### Added\n"
    "- Added upgrade availability banner and CLI.\n\n"
    "## [0.3.0] - 2026-12-12\n\n"
    "- Previous release item.\n"
)


def test_fetch_github_updates_filters_drafts_prereleases_and_honors_ttl_cache(tmp_path: Path) -> None:
    from herdr_team.updates import fetch_github_updates

    cache_path = tmp_path / "updates-cache.json"
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        calls.append((url, dict(headers)))
        if "/releases" in url:
            return 200, {"ETag": '"rel-etag-1"'}, _sample_releases_json()
        if "/commits/main" in url:
            return 200, {"ETag": '"main-etag-1"'}, _sample_main_commit_json()
        if "/commits" in url:
            return 200, {}, _sample_commits_list_json()
        if "CHANGELOG.md" in url:
            return 200, {}, _SAMPLE_CHANGELOG
        return 404, {}, ""

    t0 = 1_700_000_000.0
    first = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=False,
        interval_hours=6,
        http_get=fake_get,
        now_ts=t0,
    )
    assert cache_path.is_file()
    assert len(calls) >= 2
    assert set(first.keys()) >= {
        "repo",
        "checked_at",
        "releases_etag",
        "main_etag",
        "releases",
        "main",
        "unreleased_changelog",
        "last_error",
    }
    tags = [r["tag_name"] for r in first["releases"]]
    assert tags == ["v0.3.0", "v0.2.0"]
    assert first["main"]["sha"].startswith("aaaaaaa")
    assert first["main"]["short_sha"] == "aaaaaaa"
    assert first["releases_etag"] == '"rel-etag-1"'
    assert first["main_etag"] == '"main-etag-1"'
    assert "Added upgrade availability banner" in first["unreleased_changelog"]
    assert first["last_error"] == ""

    # Within TTL (1 hour < 6 hours) and force=False -> zero HTTP requests
    calls.clear()
    cached = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=False,
        interval_hours=6,
        http_get=fake_get,
        now_ts=t0 + 3600.0,
    )
    assert calls == []
    assert [r["tag_name"] for r in cached["releases"]] == ["v0.3.0", "v0.2.0"]
    assert cached["main"]["sha"] == first["main"]["sha"]

    # After TTL expiry (6h + 1s) with force=False -> performs conditional ETag re-fetch!
    calls.clear()
    refetched = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=False,
        interval_hours=6,
        http_get=lambda url, hdrs: (calls.append((url, dict(hdrs))) or (304, {}, "")),
        now_ts=t0 + 6 * 3600 + 1.0,
    )
    assert len(calls) >= 2
    inm_after_ttl = {
        hdrs.get("If-None-Match") or hdrs.get("if-none-match")
        for _, hdrs in calls
        if hdrs.get("If-None-Match") or hdrs.get("if-none-match")
    }
    assert '"rel-etag-1"' in inm_after_ttl
    assert '"main-etag-1"' in inm_after_ttl
    assert [r["tag_name"] for r in refetched["releases"]] == ["v0.3.0", "v0.2.0"]
    assert refetched["checked_at"] != first["checked_at"]


def test_fetch_github_updates_etag_304_preserves_data_and_updates_checked_at(tmp_path: Path) -> None:
    from herdr_team.updates import fetch_github_updates

    cache_path = tmp_path / "updates-cache.json"

    def initial_get(url: str, _headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        if "/releases" in url:
            return 200, {"ETag": '"rel-etag-1"'}, _sample_releases_json()
        if "/commits/main" in url:
            return 200, {"ETag": '"main-etag-1"'}, _sample_main_commit_json()
        if "/commits" in url:
            return 200, {}, _sample_commits_list_json()
        if "CHANGELOG.md" in url:
            return 200, {}, _SAMPLE_CHANGELOG
        return 404, {}, ""

    t0 = 1_700_000_000.0
    first = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=initial_get,
        now_ts=t0,
    )
    first_checked_at = first.get("checked_at")

    seen_headers: list[tuple[str, dict[str, str]]] = []

    def not_modified_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        seen_headers.append((url, dict(headers)))
        return 304, {}, ""

    second = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=not_modified_get,
        now_ts=t0 + 7200.0,
    )
    inm_values = {
        hdrs.get("If-None-Match") or hdrs.get("if-none-match")
        for _, hdrs in seen_headers
        if hdrs.get("If-None-Match") or hdrs.get("if-none-match")
    }
    assert '"rel-etag-1"' in inm_values
    assert '"main-etag-1"' in inm_values
    assert [r["tag_name"] for r in second["releases"]] == ["v0.3.0", "v0.2.0"]
    assert second["main"]["sha"] == first["main"]["sha"]
    assert second.get("checked_at") != first_checked_at
    assert not second.get("last_error")


def test_fetch_github_updates_preserves_cache_on_http_and_network_errors(tmp_path: Path) -> None:
    from herdr_team.updates import fetch_github_updates

    cache_path = tmp_path / "updates-cache.json"

    def good_get(url: str, _headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        if "/releases" in url:
            return 200, {"ETag": '"rel-1"'}, _sample_releases_json()
        if "/commits/main" in url:
            return 200, {"ETag": '"main-1"'}, _sample_main_commit_json()
        if "/commits" in url:
            return 200, {}, _sample_commits_list_json()
        if "CHANGELOG.md" in url:
            return 200, {}, _SAMPLE_CHANGELOG
        return 404, {}, ""

    t0 = 1_700_000_000.0
    baseline = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=good_get,
        now_ts=t0,
    )

    # HTTP 403 rate limit
    res_403 = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=lambda _u, _h: (403, {}, '{"message": "API rate limit exceeded"}'),
        now_ts=t0 + 100.0,
    )
    assert [r["tag_name"] for r in res_403["releases"]] == ["v0.3.0", "v0.2.0"]
    assert res_403["main"]["sha"] == baseline["main"]["sha"]
    assert res_403.get("last_error")

    # HTTP 500 server error
    res_500 = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=lambda _u, _h: (500, {}, "internal server error"),
        now_ts=t0 + 200.0,
    )
    assert [r["tag_name"] for r in res_500["releases"]] == ["v0.3.0", "v0.2.0"]
    assert res_500["main"]["sha"] == baseline["main"]["sha"]
    assert res_500.get("last_error")

    # Network exception
    def network_boom(_url: str, _headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        raise OSError("network unreachable")

    res_net = fetch_github_updates(
        repo="jstillwa/herdr-flock",
        cache_path=cache_path,
        force=True,
        interval_hours=6,
        http_get=network_boom,
        now_ts=t0 + 300.0,
    )
    assert [r["tag_name"] for r in res_net["releases"]] == ["v0.3.0", "v0.2.0"]
    assert res_net["main"]["sha"] == baseline["main"]["sha"]
    assert res_net.get("last_error")


def test_fetch_github_updates_rejects_invalid_repo_slugs(tmp_path: Path) -> None:
    from herdr_team.updates import fetch_github_updates

    called = False

    def fail_if_called(_url: str, _headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        nonlocal called
        called = True
        return 200, {}, "{}"

    for bad_repo in ("https://evil.test/x", "../bad", "noslash", "a/b/c", ""):
        with pytest.raises(ValueError):
            fetch_github_updates(
                repo=bad_repo,
                cache_path=tmp_path / "cache.json",
                force=True,
                http_get=fail_if_called,
            )
    assert called is False


def test_evaluate_update_status_releases_channel_multi_hop_and_skip() -> None:
    from herdr_team.updates import evaluate_update_status

    cached = {
        "releases": [
            {"tag_name": "v0.4.0", "name": "v0.4.0", "body": "Fourth", "published_at": "2026-12-14T00:00:00Z"},
            {"tag_name": "v0.3.0", "name": "v0.3.0", "body": "Third", "published_at": "2026-12-10T00:00:00Z"},
            {"tag_name": "v0.2.0", "name": "v0.2.0", "body": "Second", "published_at": "2026-12-05T00:00:00Z"},
            {"tag_name": "v0.1.0", "name": "v0.1.0", "body": "First", "published_at": "2026-12-01T00:00:00Z"},
        ],
        "main": {},
        "unreleased_changelog": "",
    }

    status = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.2.0", "git_sha": "aaa"},
        mod_info={"installed": True, "version": "0.2.0", "git_sha": "aaa"},
        hub_info={"version": "0.2.0", "git_sha": "aaa"},
        skipped_id="",
    )
    assert status["target_id"] == "v0.4.0"
    assert status["cli_behind"] is True
    assert status["mod_behind"] is True
    assert status["client_behind"] is True
    assert status["hub_behind"] is True
    assert status["skew_only"] is False
    assert status["skipped"] is False
    changelog_tags = [entry["tag_name"] for entry in status["changelog"]]
    assert changelog_tags == ["v0.4.0", "v0.3.0"]

    skipped = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.2.0"},
        mod_info={"installed": True, "version": "0.2.0"},
        hub_info={"version": "0.2.0"},
        skipped_id="v0.4.0",
    )
    assert skipped["skipped"] is True

    mod_only = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.4.0"},
        mod_info={"installed": True, "version": "0.3.0"},
        hub_info={"version": "0.4.0"},
    )
    assert mod_only["cli_behind"] is False
    assert mod_only["mod_behind"] is True
    assert mod_only["client_behind"] is True
    assert mod_only["hub_behind"] is False


def test_evaluate_update_status_releases_channel_skew_only_and_up_to_date() -> None:
    from herdr_team.updates import evaluate_update_status

    cached = {
        "releases": [
            {"tag_name": "v0.4.0", "name": "v0.4.0", "body": "Fourth"},
            {"tag_name": "v0.3.0", "name": "v0.3.0", "body": "Third"},
        ],
        "main": {},
        "unreleased_changelog": "",
    }

    # Hub already on latest v0.4.0, Desktop behind on 0.3.0 -> skew_only=True
    hub_ahead = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.3.0"},
        mod_info={"installed": True, "version": "0.3.0"},
        hub_info={"version": "0.4.0"},
    )
    assert hub_ahead["hub_behind"] is False
    assert hub_ahead["client_behind"] is True
    assert hub_ahead["skew_only"] is True

    # Desktop already on latest v0.4.0, Hub behind on 0.3.0 -> skew_only=True
    desktop_ahead = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.4.0"},
        mod_info={"installed": True, "version": "0.4.0"},
        hub_info={"version": "0.3.0"},
    )
    assert desktop_ahead["hub_behind"] is True
    assert desktop_ahead["client_behind"] is False
    assert desktop_ahead["skew_only"] is True

    # All components on v0.4.0 -> up to date
    current = evaluate_update_status(
        cached=cached,
        channel="releases",
        cli_info={"version": "0.4.0"},
        mod_info={"installed": True, "version": "0.4.0"},
        hub_info={"version": "0.4.0"},
    )
    assert current["cli_behind"] is False
    assert current["mod_behind"] is False
    assert current["client_behind"] is False
    assert current["hub_behind"] is False
    assert current["skew_only"] is False


def test_evaluate_update_status_main_channel_commits_and_unreleased() -> None:
    from herdr_team.updates import evaluate_update_status

    head_sha = "ccccccc333333333333333333333333333333333"
    mid_sha = "bbbbbbb222222222222222222222222222222222"
    old_sha = "aaaaaaa111111111111111111111111111111111"
    cached = {
        "releases": [],
        "main": {
            "sha": head_sha,
            "short_sha": "ccccccc",
            "message": "feat: third commit",
            "date": "2026-12-14T10:00:00Z",
            "html_url": f"https://github.com/jstillwa/herdr-flock/commit/{head_sha}",
            "commits": [
                {
                    "sha": head_sha,
                    "short_sha": "ccccccc",
                    "message": "feat: third commit",
                    "author": "Dev",
                    "date": "2026-12-14T10:00:00Z",
                },
                {
                    "sha": mid_sha,
                    "short_sha": "bbbbbbb",
                    "message": "fix: second commit",
                    "author": "Dev",
                    "date": "2026-12-13T10:00:00Z",
                },
                {
                    "sha": old_sha,
                    "short_sha": "aaaaaaa",
                    "message": "chore: first commit",
                    "author": "Dev",
                    "date": "2026-12-12T10:00:00Z",
                },
            ],
        },
        "unreleased_changelog": "- New feature on main",
    }

    status = evaluate_update_status(
        cached=cached,
        channel="main",
        cli_info={"version": "0.2.0", "git_sha": mid_sha},
        mod_info={"installed": True, "version": "0.2.0", "git_sha": old_sha[:7]},
        hub_info={"version": "0.2.0", "git_sha": head_sha},
        skipped_id="",
    )
    assert status["cli_behind"] is True
    assert status["mod_behind"] is True
    assert status["client_behind"] is True
    assert status["hub_behind"] is False
    assert status["target_id"] == "ccccccc"
    assert "New feature on main" in status["unreleased_changelog"]

    changelog = status["changelog"]
    assert isinstance(changelog, list)
    for entry in changelog:
        assert set(entry.keys()) >= {"sha", "short_sha", "message"}
    short_shas = [entry["short_sha"] for entry in changelog]
    assert short_shas == ["ccccccc", "bbbbbbb"]

    skipped_short = evaluate_update_status(
        cached=cached,
        channel="main",
        cli_info={"version": "0.2.0", "git_sha": mid_sha},
        mod_info={"installed": True, "version": "0.2.0", "git_sha": old_sha[:7]},
        hub_info={"version": "0.2.0", "git_sha": head_sha},
        skipped_id="ccccccc",
    )
    assert skipped_short["skipped"] is True

    up_to_date = evaluate_update_status(
        cached=cached,
        channel="main",
        cli_info={"version": "0.2.0", "git_sha": head_sha},
        mod_info={"installed": True, "version": "0.2.0", "git_sha": "ccccccc"},
        hub_info={"version": "0.2.0", "git_sha": head_sha[:7]},
    )
    assert up_to_date["cli_behind"] is False
    assert up_to_date["mod_behind"] is False
    assert up_to_date["client_behind"] is False
    assert up_to_date["hub_behind"] is False
