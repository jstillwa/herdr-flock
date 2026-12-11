"""Unit tests for worktree and harness workspace trust helpers."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from herdr_team.worktrees import (
    WorktreeError,
    ensure_agy_trust,
    ensure_claude_trust,
    ensure_codex_trust,
    ensure_harness_trust,
    ensure_pi_trust,
)

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


def _set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def _tilde_candidates(tilde_expr: str, resolved_dir: Path) -> list[str]:
    expanded = os.path.expanduser(tilde_expr)
    real_str = str(resolved_dir)
    return [expanded] if expanded == real_str else [expanded, real_str]


def _make_dir_link(link_dir: Path, real_dir: Path) -> None:
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_dir), str(real_dir)],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )


def test_ensure_agy_trust_creates_settings_and_folders_with_0600_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)
    tilde_ws = tmp_path / "tilde-ws"
    tilde_ws.mkdir()
    abs_ws = tmp_path / "abs-ws"
    abs_ws.mkdir()

    ensure_agy_trust(["~/tilde-ws", str(abs_ws)])

    settings_path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
    folders_path = tmp_path / ".gemini" / "trustedFolders.json"
    assert settings_path.is_file()
    assert folders_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(folders_path.stat().st_mode) == 0o600

    tilde_cands = _tilde_candidates("~/tilde-ws", tilde_ws)
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings == {
        "trustedWorkspaces": [*tilde_cands, str(abs_ws)],
    }

    folders = json.loads(folders_path.read_text(encoding="utf-8"))
    assert folders == {
        **dict.fromkeys(tilde_cands, "TRUST_FOLDER"),
        str(abs_ws): "TRUST_FOLDER",
    }


def test_ensure_agy_trust_preserves_settings_order_no_dups_no_downgrade_and_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)

    settings_path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(
            {
                "gcp": {"project": "demo-proj", "location": "us-central1"},
                "model": "gemini-2.5-pro",
                "permissions": {"allow": ["read"]},
                "toolPermission": "ask",
                "verbosity": "normal",
                "trustedWorkspaces": ["/z-first", "/a-existing", "/a-existing"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(settings_path, 0o600)

    folders_path = tmp_path / ".gemini" / "trustedFolders.json"
    folders_path.write_text(
        json.dumps(
            {
                "/parent/dir": "TRUST_PARENT",
                "/a-existing": "TRUST_FOLDER",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(folders_path, 0o400)

    real_dir = tmp_path / "real-repo"
    real_dir.mkdir()
    link_dir = tmp_path / "link-repo"
    _make_dir_link(link_dir, real_dir)
    real_resolved = os.path.realpath(str(link_dir))
    assert real_resolved != str(link_dir)

    ensure_agy_trust(["/a-existing", "/parent/dir", str(link_dir), str(link_dir)])

    updated_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert updated_settings["gcp"] == {"project": "demo-proj", "location": "us-central1"}
    assert updated_settings["model"] == "gemini-2.5-pro"
    assert updated_settings["permissions"] == {"allow": ["read"]}
    assert updated_settings["toolPermission"] == "ask"
    assert updated_settings["verbosity"] == "normal"
    assert updated_settings["trustedWorkspaces"] == [
        "/z-first",
        "/a-existing",
        "/parent/dir",
        str(link_dir),
        real_resolved,
    ]
    if os.name == "posix":
        assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600

    updated_folders = json.loads(folders_path.read_text(encoding="utf-8"))
    assert updated_folders["/parent/dir"] == "TRUST_PARENT"
    assert updated_folders["/a-existing"] == "TRUST_FOLDER"
    assert updated_folders[str(link_dir)] == "TRUST_FOLDER"
    assert updated_folders[real_resolved] == "TRUST_FOLDER"
    if os.name == "posix":
        assert stat.S_IMODE(folders_path.stat().st_mode) == 0o400


def test_ensure_claude_and_codex_trust_handle_tilde_symlinks_and_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)

    tilde_dir = tmp_path / "tilde-ws"
    tilde_dir.mkdir()
    real_dir = tmp_path / "real-wt"
    real_dir.mkdir()
    link_dir = tmp_path / "link-wt"
    _make_dir_link(link_dir, real_dir)
    real_resolved = os.path.realpath(str(link_dir))
    assert real_resolved != str(link_dir)

    # 1. Claude: creates ~/.claude.json with 0o600, expands ~ and resolves symlink realpath
    ensure_claude_trust(["~/tilde-ws", str(link_dir)])
    claude_path = tmp_path / ".claude.json"
    if os.name == "posix":
        assert stat.S_IMODE(claude_path.stat().st_mode) == 0o600
    claude_data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data["projects"][str(tilde_dir)]["hasTrustDialogAccepted"] is True
    assert claude_data["projects"][str(link_dir)]["hasTrustDialogAccepted"] is True
    assert claude_data["projects"][real_resolved]["hasTrustDialogAccepted"] is True

    # Preserves existing permissions and existing project entries
    if os.name == "posix":
        os.chmod(claude_path, 0o640)
    extra_dir = tmp_path / "extra-claude"
    ensure_claude_trust([str(extra_dir)])
    if os.name == "posix":
        assert stat.S_IMODE(claude_path.stat().st_mode) == 0o640
    claude_data_2 = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data_2["projects"][str(link_dir)]["hasTrustDialogAccepted"] is True
    assert claude_data_2["projects"][str(extra_dir)]["hasTrustDialogAccepted"] is True

    # 2. Codex: creates ~/.codex/config.toml with 0o600, expands ~ and resolves symlink realpath
    ensure_codex_trust(["~/tilde-ws", str(link_dir)])
    codex_path = tmp_path / ".codex" / "config.toml"
    if os.name == "posix":
        assert stat.S_IMODE(codex_path.stat().st_mode) == 0o600
    codex_data = tomllib.loads(codex_path.read_text(encoding="utf-8"))
    assert codex_data["projects"][str(tilde_dir)]["trust_level"] == "trusted"
    assert codex_data["projects"][str(link_dir)]["trust_level"] == "trusted"
    assert codex_data["projects"][real_resolved]["trust_level"] == "trusted"

    # Preserves existing permissions and existing project entries
    if os.name == "posix":
        os.chmod(codex_path, 0o640)
    extra_codex = tmp_path / "extra-codex"
    ensure_codex_trust([str(extra_codex)])
    if os.name == "posix":
        assert stat.S_IMODE(codex_path.stat().st_mode) == 0o640
    codex_data_2 = tomllib.loads(codex_path.read_text(encoding="utf-8"))
    assert codex_data_2["projects"][str(link_dir)]["trust_level"] == "trusted"
    assert codex_data_2["projects"][str(extra_codex)]["trust_level"] == "trusted"


def test_ensure_pi_trust_creates_preserves_entries_handles_symlinks_and_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)

    tilde_dir = tmp_path / "tilde-pi"
    tilde_dir.mkdir()
    real_dir = tmp_path / "real-pi-wt"
    real_dir.mkdir()
    link_dir = tmp_path / "link-pi-wt"
    _make_dir_link(link_dir, real_dir)
    real_resolved = os.path.realpath(str(link_dir))
    assert real_resolved != str(link_dir)

    ensure_pi_trust(["~/tilde-pi", str(link_dir)])

    trust_path = tmp_path / ".pi" / "agent" / "trust.json"
    assert trust_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(trust_path.stat().st_mode) == 0o600
    tilde_cands = _tilde_candidates("~/tilde-pi", tilde_dir)
    data = json.loads(trust_path.read_text(encoding="utf-8"))
    assert data == {
        **dict.fromkeys(tilde_cands, True),
        str(link_dir): True,
        real_resolved: True,
    }

    # Preserves existing permissions and existing entries (including explicit false for other paths)
    if os.name == "posix":
        os.chmod(trust_path, 0o640)
    data["/other/trusted"] = True
    data["/other/blocked"] = False
    trust_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    extra_dir = tmp_path / "extra-pi"
    ensure_pi_trust([str(extra_dir)])
    if os.name == "posix":
        assert stat.S_IMODE(trust_path.stat().st_mode) == 0o640
    data_2 = json.loads(trust_path.read_text(encoding="utf-8"))
    assert data_2 == {
        **dict.fromkeys(tilde_cands, True),
        str(link_dir): True,
        real_resolved: True,
        "/other/trusted": True,
        "/other/blocked": False,
        str(extra_dir): True,
    }

    # Empty trust.json recovers cleanly to a dict; non-object root aborts without modifying file
    trust_path.write_text("", encoding="utf-8")
    ensure_pi_trust([str(tilde_dir)])
    data_3 = json.loads(trust_path.read_text(encoding="utf-8"))
    assert data_3 == {str(tilde_dir): True}

    trust_path.write_text("[]\n", encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_pi_trust([str(tilde_dir)])
    assert trust_path.read_text(encoding="utf-8") == "[]\n"


def test_ensure_harness_trust_dispatches_known_and_ignores_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()

    calls: list[list[str]] = []

    def recording_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    ensure_harness_trust("unknown", [str(ws)], runner=recording_runner)
    assert calls == []
    assert not (tmp_path / ".claude.json").exists()
    assert not (tmp_path / ".codex").exists()
    assert not (tmp_path / ".gemini").exists()
    assert not (tmp_path / ".pi").exists()

    ensure_harness_trust("claude", [str(ws)])
    ensure_harness_trust("codex", [str(ws)])
    ensure_harness_trust("agy", [str(ws)])
    ensure_harness_trust("pi", [str(ws)])

    assert (tmp_path / ".claude.json").is_file()
    assert (tmp_path / ".codex" / "config.toml").is_file()
    assert (tmp_path / ".gemini" / "antigravity-cli" / "settings.json").is_file()
    assert (tmp_path / ".gemini" / "trustedFolders.json").is_file()
    assert (tmp_path / ".pi" / "agent" / "trust.json").is_file()
    assert json.loads((tmp_path / ".pi" / "agent" / "trust.json").read_text(encoding="utf-8"))[str(ws)] is True


def test_harness_trust_non_object_root_aborts_and_leaves_files_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_home(monkeypatch, tmp_path)
    ws = str(tmp_path / "ws")

    # Claude: non-object root and non-object projects
    claude_path = tmp_path / ".claude.json"
    claude_path.write_text("[]\n", encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_claude_trust([ws])
    assert claude_path.read_text(encoding="utf-8") == "[]\n"

    claude_projects_bad = json.dumps({"theme": "dark", "projects": []}) + "\n"
    claude_path.write_text(claude_projects_bad, encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_claude_trust([ws])
    assert claude_path.read_text(encoding="utf-8") == claude_projects_bad

    # Codex: non-table projects
    codex_path = tmp_path / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_bad = 'projects = "invalid"\n'
    codex_path.write_text(codex_bad, encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_codex_trust([ws])
    assert codex_path.read_text(encoding="utf-8") == codex_bad

    # Agy: non-object settings.json, non-array trustedWorkspaces, or non-object trustedFolders.json
    settings_path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
    folders_path = tmp_path / ".gemini" / "trustedFolders.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("[]\n", encoding="utf-8")
    folders_original = json.dumps({"/keep": "TRUST_PARENT"}) + "\n"
    folders_path.write_text(folders_original, encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_agy_trust([ws])
    assert settings_path.read_text(encoding="utf-8") == "[]\n"
    assert folders_path.read_text(encoding="utf-8") == folders_original

    settings_valid = json.dumps({"model": "gemini-2.5-pro", "trustedWorkspaces": ["/keep"]}) + "\n"
    settings_path.write_text(settings_valid, encoding="utf-8")
    folders_path.write_text('"bad"\n', encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_agy_trust([ws])
    assert settings_path.read_text(encoding="utf-8") == settings_valid
    assert folders_path.read_text(encoding="utf-8") == '"bad"\n'

    settings_bad_ws = json.dumps({"trustedWorkspaces": "bad"}) + "\n"
    settings_path.write_text(settings_bad_ws, encoding="utf-8")
    folders_path.write_text(folders_original, encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_agy_trust([ws])
    assert settings_path.read_text(encoding="utf-8") == settings_bad_ws
    assert folders_path.read_text(encoding="utf-8") == folders_original

    # Pi: non-object root
    pi_path = tmp_path / ".pi" / "agent" / "trust.json"
    pi_path.parent.mkdir(parents=True, exist_ok=True)
    pi_path.write_text("123\n", encoding="utf-8")
    with pytest.raises(WorktreeError):
        ensure_pi_trust([ws])
    assert pi_path.read_text(encoding="utf-8") == "123\n"


@pytest.mark.skipif(fcntl is None, reason="POSIX fcntl.flock contention test")
def test_harness_trust_concurrent_writers_both_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fcntl is not None
    _set_home(monkeypatch, tmp_path)

    # Deterministic sidecar-lock contention check on Claude trust file:
    # hold .claude.json.lock while launching a writer, pre-write another path while locked,
    # then release lock and verify the blocked writer waits and preserves both paths.
    claude_path = tmp_path / ".claude.json"
    claude_lock = tmp_path / ".claude.json.lock"
    path_a = str(tmp_path / "wt-a")
    path_b = str(tmp_path / "wt-b")
    claude_path.write_text(json.dumps({"theme": "dark", "projects": {}}), encoding="utf-8")

    lock_fd = os.open(str(claude_lock), os.O_CREAT | os.O_RDWR, 0o600)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            done = threading.Event()

            def _writer_b() -> None:
                try:
                    ensure_claude_trust([path_b])
                finally:
                    done.set()

            fut = pool.submit(_writer_b)
            time.sleep(0.1)
            assert not done.is_set(), "writer must block on sidecar lock"
            claude_path.write_text(
                json.dumps({"theme": "dark", "projects": {path_a: {"hasTrustDialogAccepted": True}}}),
                encoding="utf-8",
            )
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        fut.result(timeout=5)

    assert done.is_set()
    claude_data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "dark"
    assert claude_data["projects"][path_a]["hasTrustDialogAccepted"] is True
    assert claude_data["projects"][path_b]["hasTrustDialogAccepted"] is True

    # Parallel multi-writer stress across all 4 harnesses
    batches = [[str(tmp_path / f"p-{i}") for i in range(j * 3, (j + 1) * 3)] for j in range(4)]
    for _harness, fn in (
        ("claude", ensure_claude_trust),
        ("codex", ensure_codex_trust),
        ("agy", ensure_agy_trust),
        ("pi", ensure_pi_trust),
    ):
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(fn, batch) for batch in batches]
            for fut in futs:
                fut.result()

    all_paths = [p for batch in batches for p in batch]
    claude_final = json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8"))
    codex_final = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8"))
    agy_settings = json.loads((tmp_path / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
    agy_folders = json.loads((tmp_path / ".gemini" / "trustedFolders.json").read_text(encoding="utf-8"))
    pi_final = json.loads((tmp_path / ".pi" / "agent" / "trust.json").read_text(encoding="utf-8"))

    for p in all_paths:
        assert claude_final["projects"][p]["hasTrustDialogAccepted"] is True
        assert codex_final["projects"][p]["trust_level"] == "trusted"
        assert p in agy_settings["trustedWorkspaces"]
        assert agy_folders[p] == "TRUST_FOLDER"
        assert pi_final[p] is True


def test_remote_and_local_harness_trust_stream_payload_via_stdin_under_argv_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER, WINDOWS_ARGV_LIMIT

    _set_home(monkeypatch, tmp_path)
    many_paths = [str(tmp_path / f"workspace-long-segment-{'x' * 60}-{i}") for i in range(450)]
    assert len(json.dumps(many_paths)) > WINDOWS_ARGV_LIMIT

    remote_calls: list[tuple[list[str], str | None]] = []

    def fake_remote_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert argv[:4] == ["hc", "exec", "--on", "win-box"]
        assert "-i" in argv[: argv.index("--")]
        inner = argv[argv.index("--") + 1 :]
        assert inner == ["python3", "-c", _HC_SCRIPT_BOOTSTRAP]
        assert len(" ".join(inner)) < WINDOWS_ARGV_LIMIT
        assert input_text is not None and _HC_SCRIPT_MARKER in input_text
        remote_calls.append((list(argv), input_text))
        return subprocess.run(
            [sys.executable, *inner[1:]],
            cwd=cwd,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    ensure_harness_trust("claude", many_paths, machine="win-box", runner=fake_remote_runner)
    ensure_harness_trust("pi", many_paths, machine="win-box", runner=fake_remote_runner)
    assert len(remote_calls) == 2

    claude_data = json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8"))
    pi_data = json.loads((tmp_path / ".pi" / "agent" / "trust.json").read_text(encoding="utf-8"))
    assert len(claude_data["projects"]) == len(many_paths)
    assert len(pi_data) == len(many_paths)
    assert claude_data["projects"][many_paths[0]]["hasTrustDialogAccepted"] is True
    assert pi_data[many_paths[-1]] is True

    local_calls: list[tuple[list[str], str | None]] = []

    def fake_local_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        assert argv[1:] == ["-c", _HC_SCRIPT_BOOTSTRAP]
        assert len(" ".join(argv)) < WINDOWS_ARGV_LIMIT
        assert input_text is not None and _HC_SCRIPT_MARKER in input_text
        local_calls.append((list(argv), input_text))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    ensure_codex_trust(many_paths, runner=fake_local_runner)
    assert len(local_calls) == 1
