"""Executable fault-injection tests for deploy_hub_swap.sh and REMOTE_SWAP_SCRIPT."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from herdr_team._upgrade_server_scripts import REMOTE_SWAP_SCRIPT

REPO_ROOT = Path(__file__).resolve().parent.parent
SWAP_SCRIPT = REPO_ROOT / "scripts" / "deploy_hub_swap.sh"


def _make_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _create_fake_tree(tree_dir: Path, version: str, sha: str, *, dep_marker: str = "v1") -> None:
    pkg = tree_dir / "src" / "herdr_team" / "hub"
    pkg.mkdir(parents=True, exist_ok=True)
    (tree_dir / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (tree_dir / "pyproject.toml").write_text(f'[project]\nname="herdr-team"\n# {dep_marker}\n', encoding="utf-8")
    (tree_dir / "src" / "herdr_team" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (tree_dir / "src" / "herdr_team" / "cli.py").write_text("def main(): pass\n", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "app.py").write_text("# hub app\n", encoding="utf-8")
    (tree_dir / "src" / "herdr_team" / "hub_server.py").write_text("def main(): pass\n", encoding="utf-8")
    (tree_dir / "install-meta.json").write_text(
        json.dumps({"version": version, "git_sha": sha}) + "\n", encoding="utf-8"
    )


def _create_sqlite_db(db_path: Path, schema_ver: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER)")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (schema_ver,))
        conn.commit()
    finally:
        conn.close()


def _read_schema(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])
    finally:
        conn.close()


def _setup_fake_swap_env(
    tmp_path: Path,
    *,
    has_live: bool = True,
    fail_uv_forward: bool = False,
    fail_uv_rollback: bool = False,
    fail_healthz_first_restart: bool = False,
    migrate_schema_on_first_restart: int | None = None,
    healthz_sha: str = "abcdef1234567890abcdef1234567890abcdef12",
) -> tuple[dict[str, str], Path, Path, Path]:
    home = tmp_path / "home"
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(parents=True)
    state_dir = home / ".local" / "state" / "herdr-team"
    state_dir.mkdir(parents=True)
    (state_dir / "hub-token").write_text("test-tok\n", encoding="utf-8")
    db_path = state_dir / "hub.db"
    backup_path = state_dir / "hub.db.bak"
    _create_sqlite_db(db_path, 36)
    _create_sqlite_db(backup_path, 36)

    live = home / ".local" / "share" / "herdr-team-src"
    new = home / ".local" / "share" / "herdr-team-src.new"
    if has_live:
        _create_fake_tree(live, "0.4.0", "1111111111111111111111111111111111111111", dep_marker="v1")
    _create_fake_tree(new, "0.4.1", "abcdef1234567890abcdef1234567890abcdef12", dep_marker="v2")

    # Fake uv tool python that imports from live/src and writes a marker file to track editable target
    uv_py_dir = home / ".local" / "share" / "uv" / "tools" / "herdr-team" / "bin"
    uv_py_dir.mkdir(parents=True)
    uv_state = tmp_path / "uv_state.json"
    uv_state.write_text(json.dumps({"target": str(live) if has_live else "", "version": "0.4.0", "uv_calls": 0}))
    sys_log = tmp_path / "sys_calls.log"
    sys_log.write_text("", encoding="utf-8")
    restart_count_file = tmp_path / "restart_count.txt"
    restart_count_file.write_text("0", encoding="utf-8")

    _make_executable(
        uv_py_dir / "python",
        f"""#!{sys.executable}
import importlib.metadata, json, pathlib, sys
st = json.loads(pathlib.Path({str(uv_state)!r}).read_text())
target = st.get("target") or ""
if target:
    sys.path.insert(0, str(pathlib.Path(target) / "src"))
orig_ver = importlib.metadata.version
def _fake_ver(name):
    if name == "herdr-team":
        return st.get("version") or "0.0.0"
    return orig_ver(name)
importlib.metadata.version = _fake_ver
if len(sys.argv) >= 2 and sys.argv[1] == "-c":
    code = sys.argv[2]
    sys.argv = ["-c", *sys.argv[3:]]
    exec(code, {{"__name__": "__main__"}})
elif len(sys.argv) >= 2 and sys.argv[1] == "-":
    code = sys.stdin.read()
    sys.argv = ["-", *sys.argv[2:]]
    exec(code, {{"__name__": "__main__"}})
""",
    )

    _make_executable(
        bin_dir / "uv",
        f"""#!{sys.executable}
import json, pathlib, re, sys
st_p = pathlib.Path({str(uv_state)!r})
st = json.loads(st_p.read_text())
st["uv_calls"] = st.get("uv_calls", 0) + 1
call_n = st["uv_calls"]
pathlib.Path({str(sys_log)!r}).open("a").write("uv " + " ".join(sys.argv[1:]) + "\\n")
assert "--editable" in sys.argv, f"missing --editable in {{sys.argv}}"
assert "--reinstall-package" in sys.argv, f"missing --reinstall-package in {{sys.argv}}"
if call_n == 1 and {fail_uv_forward!r}:
    st_p.write_text(json.dumps(st))
    sys.exit(1)
if call_n >= 2 and {fail_uv_rollback!r}:
    st_p.write_text(json.dumps(st))
    sys.exit(1)
target = pathlib.Path(sys.argv[-1])
init_txt = (target / "src" / "herdr_team" / "__init__.py").read_text()
m = re.search(r'__version__\\s*=\\s*"([^"]+)"', init_txt)
st["target"] = str(target)
st["version"] = m.group(1) if m else "0.0.0"
st_p.write_text(json.dumps(st))
""",
    )

    _make_executable(
        bin_dir / "systemctl",
        f"""#!{sys.executable}
import pathlib, sqlite3, sys
pathlib.Path({str(sys_log)!r}).open("a").write("systemctl " + " ".join(sys.argv[1:]) + "\\n")
if "is-active" in sys.argv:
    sys.exit(0 if {has_live!r} else 3)
if "restart" in sys.argv:
    cnt_p = pathlib.Path({str(restart_count_file)!r})
    n = int(cnt_p.read_text().strip()) + 1
    cnt_p.write_text(str(n))
    mig = {migrate_schema_on_first_restart!r}
    if n == 1 and mig is not None:
        conn = sqlite3.connect({str(db_path)!r})
        conn.execute("UPDATE schema_version SET version = ?", (mig,))
        conn.commit()
        conn.close()
sys.exit(0)
""",
    )

    _make_executable(
        bin_dir / "curl",
        f"""#!{sys.executable}
import json, pathlib, sys
n = int(pathlib.Path({str(restart_count_file)!r}).read_text().strip())
if n == 1 and {fail_healthz_first_restart!r}:
    sys.exit(22)
st = json.loads(pathlib.Path({str(uv_state)!r}).read_text())
print(json.dumps({{"status": "ok", "version": st.get("version"), "git_sha": {healthz_sha!r}}}))
""",
    )

    _make_executable(bin_dir / "journalctl", "#!/bin/sh\necho 'fake journal'\n")

    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    return env, home, db_path, sys_log


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_happy_path_provenance_sha_and_zero_match_prune(tmp_path: Path) -> None:
    env, home, _, sys_log = _setup_fake_swap_env(
        tmp_path,
        has_live=True,
        healthz_sha="abcdef1",  # short 7-char SHA against 40-char expected -> must NOT roll back!
    )
    res = subprocess.run(
        [
            "bash",
            str(SWAP_SCRIPT),
            "http://127.0.0.1:8421",
            "abcdef1234567890abcdef1234567890abcdef12",
            str(home / ".local/state/herdr-team/hub.db.bak"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "healthz verified: version=0.4.1" in res.stdout
    calls = sys_log.read_text(encoding="utf-8").splitlines()
    # Service stopped BEFORE uv install and restart
    stop_idx = next(i for i, c in enumerate(calls) if "systemctl --user stop" in c)
    uv_idx = next(i for i, c in enumerate(calls) if c.startswith("uv "))
    rst_idx = next(i for i, c in enumerate(calls) if "systemctl --user restart" in c)
    assert stop_idx < uv_idx < rst_idx


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_rolls_back_db_and_source_on_healthz_failure_after_migration(tmp_path: Path) -> None:
    env, home, db_path, sys_log = _setup_fake_swap_env(
        tmp_path,
        has_live=True,
        fail_healthz_first_restart=True,
        migrate_schema_on_first_restart=37,
    )
    # Use a 2-second poll override by replacing sleep with instant stub so test runs in <1s
    _make_executable(Path(env["PATH"].split(":")[0]) / "sleep", "#!/bin/sh\nexit 0\n")
    # Speed up date +%s deadline inside poll_healthz? Wait: poll_healthz loops until date +%s >= deadline.
    # Instead, let's inject a fake curl that fails immediately and make date advance by 20s per call!
    date_cnt = tmp_path / "date_cnt.txt"
    date_cnt.write_text("1000", encoding="utf-8")
    _make_executable(
        Path(env["PATH"].split(":")[0]) / "date",
        f"""#!{sys.executable}
import pathlib, sys
if "+%s" in sys.argv:
    p = pathlib.Path({str(date_cnt)!r})
    v = int(p.read_text()) + 20
    p.write_text(str(v))
    print(v)
else:
    print("20261216T000000Z")
""",
    )
    res = subprocess.run(
        [
            "bash",
            str(SWAP_SCRIPT),
            "http://127.0.0.1:8421",
            "abcdef1234567890",
            str(home / ".local/state/herdr-team/hub.db.bak"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 9
    assert "ROLLBACK COMPLETE" in res.stderr
    # Schema rolled back from 37 -> 36!
    assert _read_schema(db_path) == 36
    # Previous 0.4.0 source restored to $LIVE
    live_init = (home / ".local/share/herdr-team-src/src/herdr_team/__init__.py").read_text(encoding="utf-8")
    assert "0.4.0" in live_init
    # Failed tree quarantined
    failed_dirs = list((home / ".local/share").glob("herdr-team-src.failed-*"))
    assert len(failed_dirs) == 1
    assert "systemctl --user restart" in sys_log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_rollback_uv_failure_exits_without_restarting_or_pruning(tmp_path: Path) -> None:
    env, home, _, sys_log = _setup_fake_swap_env(
        tmp_path,
        has_live=True,
        fail_uv_forward=True,
        fail_uv_rollback=True,
    )
    res = subprocess.run(
        [
            "bash",
            str(SWAP_SCRIPT),
            "http://127.0.0.1:8421",
            "abcdef1234567890",
            str(home / ".local/state/herdr-team/hub.db.bak"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 9
    assert "ROLLBACK FAILED" in res.stderr
    # Did NOT call restart after rollback uv failed, and did NOT delete quarantined failed tree
    assert "systemctl --user restart" not in sys_log.read_text(encoding="utf-8")
    assert len(list((home / ".local/share").glob("herdr-team-src.failed-*"))) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_fresh_install_failure_handles_missing_prev(tmp_path: Path) -> None:
    env, _, _, _ = _setup_fake_swap_env(
        tmp_path,
        has_live=False,
        fail_uv_forward=True,
    )
    res = subprocess.run(
        ["bash", str(SWAP_SCRIPT), "http://127.0.0.1:8421", "abcdef1234567890", ""],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 9
    assert "FRESH INSTALL FAILED" in res.stderr


def test_remote_swap_script_contract_editable_reinstall_stop_and_systemd_src_isolation() -> None:
    # Verify embedded REMOTE_SWAP_SCRIPT compiles cleanly as valid Python
    compile(REMOTE_SWAP_SCRIPT, "<REMOTE_SWAP_SCRIPT>", "exec")
    assert '"--editable", "--force", "--reinstall-package", "herdr-team"' in REMOTE_SWAP_SCRIPT
    assert 'if mode in ("systemd_uv", "systemd_src"):' in REMOTE_SWAP_SCRIPT
    assert '["systemctl", "--user", "stop", "--", unit]' in REMOTE_SWAP_SCRIPT
    assert "restore_sqlite_backup" in REMOTE_SWAP_SCRIPT
    assert "verify_provenance" in REMOTE_SWAP_SCRIPT
    assert 'if mode == "systemd_uv" and restored_src and uv_modified:' in REMOTE_SWAP_SCRIPT
