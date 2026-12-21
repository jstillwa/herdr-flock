"""Fault-injection and contract tests for unified systemd hub probe, lock, swap, and rollback."""

from __future__ import annotations

import contextlib
import fcntl
import http.server
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from herdr_team._upgrade_server import execute_systemd_hub_swap
from herdr_team._upgrade_server_scripts import (
    REMOTE_DETECT_SCRIPT,
    REMOTE_SWAP_SCRIPT,
    load_detect_namespace,
    load_swap_namespace,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy.sh"
SWAP_SCRIPT = REPO_ROOT / "scripts" / "deploy_hub_swap.sh"
REAL_UNIT_FILE = REPO_ROOT / "deploy" / "herdr-team-hub.service"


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


def _create_sqlite_db(db_path: Path, schema_ver: int, *, wal: bool = False) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER)")
        conn.execute("CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, body TEXT)")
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


def _read_notes(db_path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT id, body FROM notes ORDER BY id").fetchall()
    finally:
        conn.close()


def _render_real_unit_show(home: Path, *, env_file_override: str = "", extra_env: list[str] | None = None) -> str:
    """Convert the real deploy/herdr-team-hub.service into `systemctl --user show` output."""
    text = REAL_UNIT_FILE.read_text(encoding="utf-8")
    env_items: list[str] = []
    env_files: list[str] = []
    exec_start = ""
    work_dir = str(home)
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("Environment="):
            env_items.append(line.split("=", 1)[1].replace("%h", str(home)))
        elif line.startswith("EnvironmentFile="):
            val = line.split("=", 1)[1].replace("%h", str(home))
            if val.startswith("-"):
                env_files.append(f"{val[1:]} (ignore_errors=yes)")
            else:
                env_files.append(val)
        elif line.startswith("ExecStart="):
            exec_start = line.split("=", 1)[1].replace("%h", str(home))
        elif line.startswith("WorkingDirectory="):
            work_dir = line.split("=", 1)[1].replace("%h", str(home))
    if extra_env is not None:
        env_items = extra_env
    if env_file_override:
        env_files.append(env_file_override)
    exe = exec_start.split()[0] if exec_start else ""
    lines = [
        "LoadState=loaded",
        f"WorkingDirectory={work_dir}",
        f"ExecStart={{ path={exe} ; argv[]={exec_start} ; ignore_errors=no }}",
        f"Environment={' '.join(env_items)}",
    ]
    for ef in env_files:
        lines.append(f"EnvironmentFile={ef}")
    return "\n".join(lines) + "\n"


@contextlib.contextmanager
def _healthz_server(
    uv_state_path: Path,
    restart_count_path: Path,
    *,
    fail_first_restart: bool = False,
    healthz_sha: str = "abcdef1234567890abcdef1234567890abcdef12",
    expected_token: str = "test-tok",
) -> Iterator[str]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/healthz":
                self.send_response(404)
                self.end_headers()
                return
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {expected_token}":
                self.send_response(401)
                self.end_headers()
                return
            n = int(restart_count_path.read_text(encoding="utf-8").strip())
            if n == 1 and fail_first_restart:
                self.send_response(503)
                self.end_headers()
                return
            st = json.loads(uv_state_path.read_text(encoding="utf-8"))
            body = json.dumps({"status": "ok", "version": st.get("version"), "git_sha": healthz_sha}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)


def _setup_fake_swap_env(
    tmp_path: Path,
    *,
    has_live: bool = True,
    service_active: bool | None = None,
    has_uv_venv: bool = True,
    packaged_wheel: bool = False,
    fail_uv_forward: bool = False,
    fail_uv_rollback: bool = False,
    migrate_schema_on_first_restart: int | None = None,
    write_pre_stop_row: tuple[str, str] | None = None,
    token_rel: str = ".config/herdr-team/hub-token",
    unit_show_override: str | None = None,
) -> tuple[dict[str, str], Path, Path, Path, Path, Path]:
    home = tmp_path / "home"
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(parents=True)
    state_dir = home / ".local" / "state" / "herdr-team"
    state_dir.mkdir(parents=True)
    tok_path = home / token_rel
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("test-tok\n", encoding="utf-8")
    db_path = state_dir / "hub.db"
    _create_sqlite_db(db_path, 36, wal=True)

    live = home / ".local" / "share" / "herdr-team-src"
    new = home / ".local" / "share" / "herdr-team-src.new"
    if has_live:
        _create_fake_tree(live, "0.4.0", "1111111111111111111111111111111111111111", dep_marker="v1")
    _create_fake_tree(new, "0.4.1", "abcdef1234567890abcdef1234567890abcdef12", dep_marker="v2")

    uv_state = tmp_path / "uv_state.json"
    uv_state.write_text(
        json.dumps(
            {"target": "" if (packaged_wheel or not has_live) else str(live), "version": "0.4.0", "uv_calls": 0}
        ),
        encoding="utf-8",
    )
    if has_uv_venv:
        uv_venv = home / ".local" / "share" / "uv" / "tools" / "herdr-team"
        uv_py_dir = uv_venv / "bin"
        uv_py_dir.mkdir(parents=True)
        if packaged_wheel:
            marker = uv_venv / "lib" / "python3.13" / "site-packages" / "wheel_marker.txt"
            marker.parent.mkdir(parents=True)
            marker.write_text("packaged-wheel-0.4.0", encoding="utf-8")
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
""",
        )

    sys_log = tmp_path / "sys_calls.log"
    sys_log.write_text("", encoding="utf-8")
    restart_count_file = tmp_path / "restart_count.txt"
    restart_count_file.write_text("0", encoding="utf-8")
    is_active = has_live if service_active is None else service_active
    unit_show = unit_show_override if unit_show_override is not None else _render_real_unit_show(home)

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
marker = pathlib.Path({str(home)!r}) / ".local/share/uv/tools/herdr-team/lib/python3.13/site-packages/wheel_marker.txt"
if marker.exists():
    marker.write_text("editable-overwritten")
""",
    )

    _make_executable(
        bin_dir / "systemctl",
        f"""#!{sys.executable}
import pathlib, sqlite3, sys
pathlib.Path({str(sys_log)!r}).open("a").write("systemctl " + " ".join(sys.argv[1:]) + "\\n")
if "show" in sys.argv:
    sys.stdout.write({unit_show!r})
    sys.exit(0)
if "is-active" in sys.argv:
    sys.exit(0 if {is_active!r} else 3)
if "stop" in sys.argv:
    row = {write_pre_stop_row!r}
    if row is not None:
        conn = sqlite3.connect({str(db_path)!r})
        conn.execute("INSERT OR REPLACE INTO notes (id, body) VALUES (?, ?)", row)
        conn.commit()
        conn.close()
    sys.exit(0)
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

    _make_executable(bin_dir / "journalctl", "#!/bin/sh\necho 'fake journal'\n")

    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["HERDR_DEPLOY_HEALTHZ_TIMEOUT_SEC"] = "0.5"
    return env, home, db_path, sys_log, uv_state, restart_count_file


def test_detect_real_systemd_unit_env_expansion_token_and_db(tmp_path: Path) -> None:
    """C-163, C-152, C-164: probe expands Environment/EnvironmentFile against real deploy/herdr-team-hub.service."""
    detect = load_detect_namespace()["detect_systemd_unit"]
    home = tmp_path / "home"
    home.mkdir()
    unit_out = _render_real_unit_show(home)

    def _run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout=unit_out, stderr="")

    res = detect("herdr-team-hub.service", run_cmd=_run, home=home, os_name="Linux")
    assert res["layout"] == "systemd_uv"
    assert res["exec_host"] == "127.0.0.1"
    assert res["exec_port"] == "8421"
    assert res["token_file"] == str(home / ".config/herdr-team/hub-token")
    assert res["db_path"] == str(home / ".local/state/herdr-team/hub.db")

    # EnvironmentFile overrides Environment=HERDR_BIND_IP
    env_file = home / ".config/herdr-team/service.env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text('# comment\nHERDR_BIND_IP="10.0.0.5"\n', encoding="utf-8")
    res_override = detect("herdr-team-hub.service", run_cmd=_run, home=home, os_name="Linux")
    assert res_override["exec_host"] == "10.0.0.5"

    # Unresolved ${HERDR_BIND_IP} fails closed as unsupported (never polls http://${HERDR_BIND_IP}:8421)
    unit_unresolved = _render_real_unit_show(home, extra_env=[])
    env_file.unlink()
    res_bad = detect(
        "herdr-team-hub.service",
        run_cmd=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout=unit_unresolved, stderr=""),
        home=home,
        os_name="Linux",
    )
    assert res_bad["layout"] == "unsupported"
    assert "HERDR_BIND_IP" in res_bad["reason"]


def test_detect_custom_db_and_unknown_binary_unsupported(tmp_path: Path) -> None:
    """C-164 & C-165: parse --db / config db_path and reject unrecognized binaries."""
    detect = load_detect_namespace()["detect_systemd_unit"]
    home = tmp_path / "home"
    home.mkdir()

    custom_db = (
        "LoadState=loaded\n"
        f"WorkingDirectory={home}\n"
        f"ExecStart={{ path={home}/.local/bin/team-hub ; argv[]={home}/.local/bin/team-hub --host 127.0.0.1 --port 8421 --db /srv/custom/hub.db }}\n"
    )
    res_db = detect(
        "herdr-team-hub.service",
        run_cmd=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout=custom_db, stderr=""),
        home=home,
        os_name="Linux",
    )
    assert res_db["layout"] == "systemd_uv"
    assert res_db["db_path"] == "/srv/custom/hub.db"

    # TOML config fallback when --db is omitted
    cfg_file = home / ".config/herdr-team/config.toml"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text('db_path = "~/alt/team.db"\nhub_token_file = "~/alt/tok"\n', encoding="utf-8")
    no_db_flag = (
        "LoadState=loaded\n"
        f"WorkingDirectory={home}\n"
        f"ExecStart={{ path={home}/.local/bin/team-hub ; argv[]={home}/.local/bin/team-hub --port 8421 }}\n"
    )
    res_cfg = detect(
        "herdr-team-hub.service",
        run_cmd=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout=no_db_flag, stderr=""),
        home=home,
        os_name="Linux",
    )
    assert res_cfg["db_path"] == str(home / "alt/team.db")
    assert res_cfg["token_file"] == str(home / "alt/tok")

    # Unknown binary MUST return unsupported (never guess systemd_uv!)
    unknown = (
        "LoadState=loaded\n"
        "WorkingDirectory=/opt/herdr\n"
        "ExecStart={ path=/opt/herdr/bin/team-hub ; argv[]=/opt/herdr/bin/team-hub --port 8421 }\n"
    )
    res_unk = detect(
        "herdr-team-hub.service",
        run_cmd=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout=unknown, stderr=""),
        home=home,
        os_name="Linux",
    )
    assert res_unk["layout"] == "unsupported"


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_happy_path_config_token_and_stop_before_uv(tmp_path: Path) -> None:
    """C-152 & INV-OPS-09: real ~/.config/herdr-team/hub-token + real unit + stop before uv."""
    env, _home, _, sys_log, uv_state, restart_cnt = _setup_fake_swap_env(tmp_path, has_live=True)
    with _healthz_server(uv_state, restart_cnt, healthz_sha="abcdef1") as url:
        res = subprocess.run(
            ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890abcdef1234567890abcdef12", ""],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "healthz verified: version=0.4.1" in res.stdout
    calls = sys_log.read_text(encoding="utf-8").splitlines()
    stop_idx = next(i for i, c in enumerate(calls) if "systemctl --user stop" in c)
    uv_idx = next(i for i, c in enumerate(calls) if c.startswith("uv "))
    rst_idx = next(i for i, c in enumerate(calls) if "systemctl --user restart" in c)
    assert stop_idx < uv_idx < rst_idx


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_preserves_pre_stop_write_on_schema_rollback(tmp_path: Path) -> None:
    """C-155, C-161, C-162: stop-before-backup keeps final acknowledged write across schema rollback."""
    env, home, db_path, sys_log, uv_state, restart_cnt = _setup_fake_swap_env(
        tmp_path,
        has_live=True,
        migrate_schema_on_first_restart=37,
        write_pre_stop_row=("pre-stop-1", "committed-before-stop"),
    )
    with _healthz_server(uv_state, restart_cnt, fail_first_restart=True) as url:
        res = subprocess.run(
            ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890", ""],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert res.returncode == 9
    assert "ROLLBACK COMPLETE" in res.stderr
    assert _read_schema(db_path) == 36
    assert _read_notes(db_path) == [("pre-stop-1", "committed-before-stop")]
    assert "0.4.0" in (home / ".local/share/herdr-team-src/src/herdr_team/__init__.py").read_text(encoding="utf-8")
    assert len(list((home / ".local/share").glob("herdr-team-src.failed-*"))) == 1
    assert "systemctl --user restart" in sys_log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_rollback_uv_failure_skips_restart(tmp_path: Path) -> None:
    env, home, _, sys_log, uv_state, restart_cnt = _setup_fake_swap_env(
        tmp_path,
        has_live=True,
        fail_uv_forward=True,
        fail_uv_rollback=True,
    )
    with _healthz_server(uv_state, restart_cnt) as url:
        res = subprocess.run(
            ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890", ""],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert res.returncode == 9
    assert "ROLLBACK FAILED" in res.stderr
    assert "systemctl --user restart" not in sys_log.read_text(encoding="utf-8")
    assert len(list((home / ".local/share").glob("herdr-team-src.failed-*"))) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_deploy_hub_swap_fresh_install_failure_without_uv_venv(tmp_path: Path) -> None:
    env, _, _, _, uv_state, restart_cnt = _setup_fake_swap_env(
        tmp_path,
        has_live=False,
        has_uv_venv=False,
        fail_uv_forward=True,
    )
    with _healthz_server(uv_state, restart_cnt) as url:
        res = subprocess.run(
            ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890", ""],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert res.returncode == 9
    assert "FRESH INSTALL FAILED" in res.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX/Linux hub only")
def test_packaged_wheel_first_upgrade_rollback_restores_uv_venv(tmp_path: Path) -> None:
    """C-166: first upgrade of packaged `uv tool install .` hub restores original wheel venv."""
    env, home, _, sys_log, uv_state, restart_cnt = _setup_fake_swap_env(
        tmp_path,
        has_live=False,
        service_active=True,
        has_uv_venv=True,
        packaged_wheel=True,
    )
    marker = home / ".local/share/uv/tools/herdr-team/lib/python3.13/site-packages/wheel_marker.txt"
    with _healthz_server(uv_state, restart_cnt, fail_first_restart=True) as url:
        res = subprocess.run(
            ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890", ""],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert res.returncode == 9
    assert "ROLLBACK COMPLETE" in res.stderr
    assert marker.read_text(encoding="utf-8") == "packaged-wheel-0.4.0"
    assert not (home / ".local/share/herdr-team-src").exists()
    assert len(list((home / ".local/share").glob("herdr-team-src.failed-*"))) == 1
    uv_calls = [c for c in sys_log.read_text(encoding="utf-8").splitlines() if c.startswith("uv ")]
    assert len(uv_calls) == 1  # did NOT reinstall broken editable live_dir on rollback


def test_local_swap_copy_failure_preserves_wal_shm_and_aborts_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-156, C-157, C-159, C-161: local swap stops before backup, keeps WAL/SHM on copy fail, honest rolled_back."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    wal_file, shm_file = Path(f"{db_path}-wal"), Path(f"{db_path}-shm")
    live = tmp_path / "live"
    staged = tmp_path / "staged"
    _create_fake_tree(live, "0.4.0", "1111111")
    _create_fake_tree(staged, "0.4.1", "2222222")
    py_exe = tmp_path / "py"
    py_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    calls: list[list[str]] = []

    def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if "stop" in argv:
            conn = sqlite3.connect(str(db_path))
            conn.execute("INSERT INTO notes (id, body) VALUES ('p1', 'pre-stop')")
            conn.commit()
            conn.close()
        if "restart" in argv:
            conn = sqlite3.connect(str(db_path))
            conn.execute("UPDATE schema_version SET version = 37")
            conn.commit()
            conn.close()
            # Simulate WAL/SHM sidecars present after the migrated service ran.
            wal_file.write_bytes(b"wal-sentinel")
            shm_file.write_bytes(b"shm-sentinel")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def _enospc(_src: str, _dst: str) -> None:
        raise OSError("No space left on device")

    res = execute_systemd_hub_swap(
        live,
        staged,
        db_path=db_path,
        venv_python=py_exe,
        cmd_runner=_runner,
        health_check=lambda: False,
        copy_fn=_enospc,
    )
    assert res["ok"] is False
    assert res["rolled_back"] is False
    assert res["rollback"]["db_needed_restore"] is True
    assert res["rollback"]["db_restored"] is False
    assert wal_file.read_bytes() == b"wal-sentinel"
    assert shm_file.exists()
    restart_calls = [c for c in calls if "systemctl" in c and "restart" in c]
    assert len(restart_calls) == 1  # refused to restart old code against migrated DB

    # Direct restore_sqlite_backup copy failure must never unlink or rewrite WAL/SHM.
    shm_file.write_bytes(b"shm-sentinel")
    with pytest.raises(OSError, match="No space left on device"):
        load_swap_namespace()["restore_sqlite_backup"](
            db_path, str(res["backup_db"]), "direct-test", expected_schema=36, copy_fn=_enospc
        )
    assert wal_file.read_bytes() == b"wal-sentinel"
    assert shm_file.read_bytes() == b"shm-sentinel"
    assert not list(db_path.parent.glob(f".{db_path.name}.restore-*"))


def test_local_swap_restores_pre_stop_write_and_honest_rollback_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-155, C-156, C-157, C-159: stop-before-backup + local DB restore + honest rollback_ok."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live, staged = tmp_path / "live", tmp_path / "staged"
    _create_fake_tree(live, "0.4.0", "1111111")
    _create_fake_tree(staged, "0.4.1", "2222222")
    py_exe = tmp_path / "py"
    py_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    calls: list[list[str]] = []

    def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if "stop" in argv:
            conn = sqlite3.connect(str(db_path))
            conn.execute("INSERT INTO notes (id, body) VALUES ('p1', 'keep-me')")
            conn.commit()
            conn.close()
        if "restart" in argv and sum(1 for c in calls if "restart" in c) == 1:
            conn = sqlite3.connect(str(db_path))
            conn.execute("UPDATE schema_version SET version = 37")
            conn.commit()
            conn.close()
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    res = execute_systemd_hub_swap(
        live,
        staged,
        db_path=db_path,
        venv_python=py_exe,
        cmd_runner=_runner,
        health_check=lambda: sum(1 for c in calls if "restart" in c) >= 2,
    )
    assert res["ok"] is False
    assert res["rolled_back"] is True
    assert res["rollback"]["db_restored"] is True
    assert _read_schema(db_path) == 36
    assert _read_notes(db_path) == [("p1", "keep-me")]
    stop_i = next(i for i, c in enumerate(calls) if "stop" in c)
    rst_i = next(i for i, c in enumerate(calls) if "restart" in c)
    assert stop_i < rst_i

    # Now fail rollback restart -> rolled_back MUST be False (C-159)
    staged2 = tmp_path / "staged2"
    _create_fake_tree(staged2, "0.4.2", "3333333")
    calls.clear()

    def _fail_rb_restart(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if "restart" in argv and sum(1 for c in calls if "restart" in c) >= 2:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    res_bad = execute_systemd_hub_swap(
        live,
        staged2,
        db_path=db_path,
        venv_python=py_exe,
        cmd_runner=_fail_rb_restart,
        health_check=lambda: False,
    )
    assert res_bad["ok"] is False
    assert res_bad["rolled_back"] is False


def test_post_swap_timeout_triggers_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-160: TimeoutExpired during post-swap uv install invokes _recover_and_fail."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live, staged = tmp_path / "live", tmp_path / "staged"
    _create_fake_tree(live, "0.4.0", "1111111")
    _create_fake_tree(staged, "0.4.1", "2222222")
    uv_py = home / ".local/share/uv/tools/herdr-team/bin/python"
    uv_py.parent.mkdir(parents=True)
    uv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    uv_calls = 0

    def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        nonlocal uv_calls
        if argv[0] == "uv":
            uv_calls += 1
            if uv_calls == 1:
                raise subprocess.TimeoutExpired(argv, 120)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    res = execute_systemd_hub_swap(
        live,
        staged,
        db_path=db_path,
        venv_python=uv_py,
        mode="systemd_uv",
        cmd_runner=_runner,
        health_check=lambda: True,
    )
    assert res["ok"] is False
    assert res["error"] == "swap_exception"
    assert res["rolled_back"] is True
    assert "0.4.0" in (live / "src/herdr_team/__init__.py").read_text(encoding="utf-8")


def test_missing_token_fails_closed_for_local_healthz(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-158: without health_check/hub_client, missing token fails closed (never returns True)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live, staged = tmp_path / "live", tmp_path / "staged"
    _create_fake_tree(live, "0.4.0", "1111111")
    _create_fake_tree(staged, "0.4.1", "2222222")
    py_exe = tmp_path / "py"
    py_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    calls: list[list[str]] = []

    res = execute_systemd_hub_swap(
        live,
        staged,
        db_path=db_path,
        venv_python=py_exe,
        cmd_runner=lambda argv, **_: calls.append(argv) or subprocess.CompletedProcess(argv, 0, stdout="", stderr=""),
        health_check=None,
    )
    assert res["ok"] is False
    assert res["error"] == "missing_hub_token"
    assert not any("stop" in c or "restart" in c for c in calls)

    # Explicit missing --token-file MUST NOT fall back to ~/.config/herdr-team/hub-token
    cfg_tok = home / ".config/herdr-team/hub-token"
    cfg_tok.parent.mkdir(parents=True)
    cfg_tok.write_text("real-tok\n", encoding="utf-8")
    res_exp = execute_systemd_hub_swap(
        live,
        staged,
        db_path=db_path,
        venv_python=py_exe,
        token_file=str(home / "does-not-exist"),
        cmd_runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""),
        health_check=None,
    )
    assert res_exp["ok"] is False
    assert res_exp["error"] == "missing_hub_token"


def test_deploy_lock_serializes_bash_local_and_remote_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-153 & C-154: held deploy.lock rejects deploy_hub_swap.sh, local swap, REMOTE_SWAP_SCRIPT, and deploy.sh bootstrap."""
    env, home, db_path, _sys_log, uv_state, restart_cnt = _setup_fake_swap_env(tmp_path, has_live=True)
    monkeypatch.setenv("HOME", str(home))
    lock_path = home / ".local/state/herdr-team/deploy.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        # 1. local execute_systemd_hub_swap
        live, staged = home / ".local/share/herdr-team-src", home / ".local/share/herdr-team-src.new"
        res_local = execute_systemd_hub_swap(
            live,
            staged,
            db_path=db_path,
            venv_python=Path(sys.executable),
            cmd_runner=lambda argv, **_: pytest.fail(f"unexpected cmd while locked: {argv}"),
            health_check=lambda: True,
        )
        assert res_local["ok"] is False
        assert res_local["error"] == "deploy_in_progress"

        # 2. REMOTE_SWAP_SCRIPT subprocess
        proc_remote = subprocess.run(
            [sys.executable, "-c", REMOTE_SWAP_SCRIPT],
            input=json.dumps(
                {
                    "mode": "systemd_src",
                    "unit": "herdr-team-hub.service",
                    "repo": "jstillwa/herdr-flock",
                    "archive_url": "https://github.com/jstillwa/herdr-flock/archive/refs/tags/v0.4.1.tar.gz",
                    "target_ref": "v0.4.1",
                }
            ),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert proc_remote.returncode == 8
        assert json.loads(proc_remote.stdout)["error"] == "deploy_in_progress"

        # 3. deploy_hub_swap.sh shim
        if sys.platform != "win32":
            with _healthz_server(uv_state, restart_cnt) as url:
                proc_sh = subprocess.run(
                    ["bash", str(SWAP_SCRIPT), url, "abcdef1234567890", ""],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )
            assert proc_sh.returncode == 8
            assert "already in progress" in proc_sh.stderr

        # 4. deploy.sh bootstrap acquires lock BEFORE creating unique staging dir
        deploy_txt = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        assert 'rm -rf "$N"' not in deploy_txt
        assert ".backup" not in deploy_txt
        assert "HUB_TOKEN_FILE_OVERRIDE" not in deploy_txt
        assert '"$REMOTE_HUB_TOKEN_FILE"' in deploy_txt
        m = re.search(r"STAGE_AND_SWAP_PY <<'PYEOF' \|\| true\n(.*?)\nPYEOF", deploy_txt, re.DOTALL)
        assert m is not None
        bootstrap_py = m.group(1)
        compile(bootstrap_py, "<STAGE_AND_SWAP_PY>", "exec")
        proc_boot = subprocess.run(
            [sys.executable, "-c", bootstrap_py, "abcdef1", "http://127.0.0.1:8421", ""],
            env=env,
            input="",
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert proc_boot.returncode == 8
        assert list((home / ".local/share").glob("herdr-team-src.new-*")) == []
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_local_upgrade_lock_contention_aborts_before_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-154: _upgrade_local_systemd_hub fails fast on held deploy.lock before downloading."""
    import herdr_team._upgrade_server as up_srv

    home = tmp_path / "home"
    lock_path = home / ".local/state/herdr-team/deploy.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        up_srv,
        "download_and_extract_source",
        lambda **_kw: pytest.fail("download_and_extract_source must not run while deploy.lock is held"),
    )
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        res = up_srv._upgrade_local_systemd_hub(
            probe={
                "mode": "systemd_src",
                "unit": "herdr-team-hub.service",
                "src_dir": str(tmp_path / "live"),
                "venv_dir": "",
                "db_path": str(home / ".local/state/herdr-team/hub.db"),
                "exec_host": "127.0.0.1",
                "exec_port": "8421",
                "token_file": "",
            },
            repo="jstillwa/herdr-flock",
            channel="releases",
            target_ref="v0.4.1",
            git_sha="abcdef1",
            sha256sums_url="",
            hub_url="http://127.0.0.1:8421",
            hub_client=None,
            cmd_runner=None,
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert res["ok"] is False
    assert res["error"] == "deploy_in_progress"
    assert res["rolled_back"] is False


def test_post_swap_healthz_url_value_error_triggers_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-160: ValueError from resolve_health_url post-swap invokes _recover_and_fail instead of leaving hub stopped."""
    swap_ns = load_swap_namespace()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live, staged = tmp_path / "live", tmp_path / "staged"
    _create_fake_tree(live, "0.4.0", "1111111")
    _create_fake_tree(staged, "0.4.1", "2222222")
    py_exe = tmp_path / "py"
    py_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    calls: list[list[str]] = []

    def _boom_health() -> bool:
        raise ValueError("Invalid healthz URL: http://${HERDR_BIND_IP}:8421")

    res = swap_ns["run_swap_transaction"](
        {
            "mode": "systemd_src",
            "unit": "herdr-team-hub.service",
            "src_dir": str(live),
            "staged_dir": str(staged),
            "venv_python": str(py_exe),
            "db_path": str(db_path),
        },
        run_cmd=lambda argv, **_: (
            calls.append(list(argv)) or subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        ),
        health_check=_boom_health,
        home=home,
    )
    assert res["ok"] is False
    assert res["error"] == "healthz_failed"
    assert "0.4.0" in (live / "src/herdr_team/__init__.py").read_text(encoding="utf-8")
    assert sum(1 for c in calls if "restart" in c) >= 2


def test_upgrade_local_systemd_hub_rollback_old_sha_missing_token_and_staged_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover #74 item 1: rollback healthz accepts old git_sha, missing token fails closed, staged_dir cleaned up."""
    import herdr_team._upgrade_server as up_srv

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live = tmp_path / "live"
    _create_fake_tree(live, "0.4.0", "1111111")

    def _make_stage(label: str) -> Path:
        sd = tmp_path / f"staged-{label}"
        _create_fake_tree(sd, "0.4.1", "abcdef1")
        return sd

    class _OldShaClient:
        def healthz(self) -> dict[str, str]:
            return {"status": "ok", "version": "0.4.0", "git_sha": "1111111"}

    stage_ref: list[Path] = []

    def _fake_download(**_kw: Any) -> tuple[Path, dict[str, str]]:
        sd = _make_stage(str(len(stage_ref)))
        stage_ref.append(sd)
        return sd, {}

    monkeypatch.setattr(up_srv, "download_and_extract_source", _fake_download)
    probe = {
        "mode": "systemd_src",
        "unit": "herdr-team-hub.service",
        "src_dir": str(live),
        "venv_dir": "",
        "db_path": str(db_path),
        "exec_host": "127.0.0.1",
        "exec_port": "8421",
        "token_file": "",
    }

    def _ok_proc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    # (a) Rollback /healthz returns old git_sha -> MUST succeed as rolled_back=True
    res_rb = up_srv._upgrade_local_systemd_hub(
        probe=probe,
        repo="jstillwa/herdr-flock",
        channel="releases",
        target_ref="v0.4.1",
        git_sha="abcdef1",
        sha256sums_url="",
        hub_url="http://127.0.0.1:8421",
        hub_client=_OldShaClient(),  # type: ignore[arg-type]
        cmd_runner=_ok_proc,
    )
    assert res_rb["ok"] is False
    assert res_rb["error"] == "healthz_failed"
    assert res_rb["rolled_back"] is True
    assert res_rb["rollback"]["healthz_ok"] is True
    assert "0.4.0" in (live / "src/herdr_team/__init__.py").read_text(encoding="utf-8")

    # (b) hub_client=None with missing token -> fails closed and cleans up staged_dir
    res_tok = up_srv._upgrade_local_systemd_hub(
        probe=probe,
        repo="jstillwa/herdr-flock",
        channel="releases",
        target_ref="v0.4.1",
        git_sha="abcdef1",
        sha256sums_url="",
        hub_url="http://127.0.0.1:8421",
        hub_client=None,
        cmd_runner=_ok_proc,
    )
    assert res_tok["ok"] is False
    assert res_tok["error"] == "missing_hub_token"
    assert res_tok["rolled_back"] is False
    assert not stage_ref[-1].exists()

    # (c) invalid_health_url also cleans up staged_dir
    bad_probe = {**probe, "exec_host": "${HERDR_BIND_IP}"}
    res_url = up_srv._upgrade_local_systemd_hub(
        probe=bad_probe,
        repo="jstillwa/herdr-flock",
        channel="releases",
        target_ref="v0.4.1",
        git_sha="abcdef1",
        sha256sums_url="",
        hub_url="http://127.0.0.1:8421",
        hub_client=None,
        cmd_runner=_ok_proc,
    )
    assert res_url["ok"] is False
    assert res_url["error"] == "invalid_health_url"
    assert not stage_ref[-1].exists()


def test_packaged_wheel_post_stop_backup_failure_restarts_intact_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover #74 item 2: post-stop/pre-swap failure on packaged wheel hub restarts intact venv."""
    swap_ns = load_swap_namespace()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    db_path = home / ".local/state/herdr-team/hub.db"
    _create_sqlite_db(db_path, 36)
    live = home / ".local/share/herdr-team-src"  # absent (packaged wheel install)
    staged = tmp_path / "staged"
    _create_fake_tree(staged, "0.4.1", "abcdef1")
    uv_venv = home / ".local/share/uv/tools/herdr-team"
    uv_py = uv_venv / "bin/python"
    uv_py.parent.mkdir(parents=True)
    uv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    marker = uv_venv / "lib/python3.13/site-packages/wheel_marker.txt"
    marker.parent.mkdir(parents=True)
    marker.write_text("packaged-wheel-0.4.0", encoding="utf-8")
    calls: list[list[str]] = []

    def _boom_backup(_src: Any, _stamp: Any) -> str:
        raise RuntimeError("disk full during backup")

    orig_backup = swap_ns["backup_sqlite"]
    swap_ns["backup_sqlite"] = _boom_backup
    try:
        res = swap_ns["run_swap_transaction"](
            {
                "mode": "systemd_uv",
                "unit": "herdr-team-hub.service",
                "src_dir": str(live),
                "staged_dir": str(staged),
                "venv_python": str(uv_py),
                "db_path": str(db_path),
            },
            run_cmd=lambda argv, **_: (
                calls.append(list(argv)) or subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            ),
            health_check=lambda: True,
            home=home,
        )
    finally:
        swap_ns["backup_sqlite"] = orig_backup
    assert res["ok"] is False
    assert res["error"] == "swap_exception"
    assert res["rolled_back"] is True
    assert res["rollback"]["restarted"] is True
    assert res["fresh_install_failed"] is False
    assert marker.read_text(encoding="utf-8") == "packaged-wheel-0.4.0"
    assert list(uv_venv.parent.glob("herdr-team.bak-*")) == []
    assert any("restart" in c for c in calls)


def test_embedded_scripts_compile_and_expose_unified_primitives() -> None:
    compile(REMOTE_DETECT_SCRIPT, "<REMOTE_DETECT_SCRIPT>", "exec")
    compile(REMOTE_SWAP_SCRIPT, "<REMOTE_SWAP_SCRIPT>", "exec")
    detect_ns = load_detect_namespace()
    swap_ns = load_swap_namespace()
    assert callable(detect_ns["detect_systemd_unit"])
    assert callable(swap_ns["run_swap_transaction"])
    assert callable(swap_ns["deploy_lock"])
    assert callable(swap_ns["restore_sqlite_backup"])
    assert callable(swap_ns["snapshot_uv_venv"])
    assert '"--editable", "--force", "--reinstall-package", "herdr-team"' in REMOTE_SWAP_SCRIPT
    assert "EnvironmentFile" in REMOTE_DETECT_SCRIPT


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX only")
def test_deploy_sh_keeps_tokens_out_of_argv(tmp_path: Path) -> None:
    """F-025 & F-027: git credential helper uses env indirection and curl uses -H @- stdin."""
    deploy_txt = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "password=$tok" not in deploy_txt
    assert "password=$T" not in deploy_txt
    assert "Authorization: Bearer $(cat" not in deploy_txt
    assert "-H @-" in deploy_txt
    assert "GIT_CRED_PASS=" in deploy_txt

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    git_log = tmp_path / "git.json"
    curl_log = tmp_path / "curl.json"
    gh_tok = "SENTINEL_GH_TOK_42"
    hub_tok = "SENTINEL_HUB_TOK_99"

    _make_executable(fake_bin / "gh", f"#!/bin/sh\nprintf '%s\\n' '{gh_tok}'\n")
    _make_executable(
        fake_bin / "git",
        f"""#!{sys.executable}
import json, os, pathlib, subprocess, sys
helper_out = ""
for i, arg in enumerate(sys.argv):
    if arg.startswith("credential.helper=!"):
        helper_out = subprocess.check_output(["/bin/sh", "-c", arg[len("credential.helper=!"):]], text=True)
with pathlib.Path({str(git_log)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "argv": sys.argv[1:],
        "cred_user": os.environ.get("GIT_CRED_USER"),
        "cred_pass": os.environ.get("GIT_CRED_PASS"),
        "helper_out": helper_out,
    }}) + "\\n")
""",
    )
    _make_executable(
        fake_bin / "curl",
        f"""#!{sys.executable}
import json, pathlib, sys
pathlib.Path({str(curl_log)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "stdin": sys.stdin.read(),
}}))
print(json.dumps({{"status": "ok", "version": "0.4.1", "features": []}}))
""",
    )

    m_git_auth = re.search(r"(git_auth\(\) \{.*?\n\})", deploy_txt, re.DOTALL)
    assert m_git_auth is not None
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}", "GIT_PUSH_USER": "octo-bot"}
    res_git = subprocess.run(
        ["bash", "-c", m_git_auth.group(1) + "\ngit_auth push -q origin main"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert res_git.returncode == 0, res_git.stderr
    gdata = json.loads(git_log.read_text(encoding="utf-8").splitlines()[-1])
    assert gh_tok not in " ".join(gdata["argv"])
    assert gdata["cred_user"] == "octo-bot"
    assert gdata["cred_pass"] == gh_tok
    assert f"username=octo-bot\npassword={gh_tok}\n" == gdata["helper_out"]

    # Remote hub checkout fast-forward snippet passes checkout/user as $1/$2 and token via stdin/env
    git_log.write_text("", encoding="utf-8")
    checkout_dir = tmp_path / "hub checkout 'quoted'"
    checkout_dir.mkdir()
    m_remote = re.search(
        r"printf '%s' \"\$tok\" \| hc exec .*? (bash -c '.*?' _ \"\$HUB_CHECKOUT\" \"\$GIT_PUSH_USER\")",
        deploy_txt,
        re.DOTALL,
    )
    assert m_remote is not None
    res_rem = subprocess.run(
        ["bash", "-c", m_remote.group(1)],
        env={**env, "HUB_CHECKOUT": str(checkout_dir), "GIT_PUSH_USER": "octo-bot"},
        input=gh_tok,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert res_rem.returncode == 0, res_rem.stderr
    entries = [json.loads(line) for line in git_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all(gh_tok not in " ".join(e["argv"]) for e in entries)
    fetch_entry = next(e for e in entries if "fetch" in e["argv"])
    merge_entry = next(e for e in entries if "merge" in e["argv"])
    assert fetch_entry["cred_user"] == "octo-bot"
    assert fetch_entry["cred_pass"] == gh_tok
    assert f"username=octo-bot\npassword={gh_tok}\n" == fetch_entry["helper_out"]
    assert merge_entry["cred_pass"] is None

    # Post-deploy curl health check sends bearer header over stdin (-H @-)
    tok_file = tmp_path / "hub-token"
    tok_file.write_text(f"{hub_tok}\n", encoding="utf-8")
    m_curl = re.search(r"(  hub_tok=.*?'import json,sys;.*?'\n)", deploy_txt, re.DOTALL)
    assert m_curl is not None
    res_curl = subprocess.run(
        ["bash", "-c", m_curl.group(1)],
        env={**env, "HUB_TOKEN_FILE": str(tok_file), "HUB_URL": "http://127.0.0.1:8421"},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert res_curl.returncode == 0, res_curl.stderr
    cdata = json.loads(curl_log.read_text(encoding="utf-8"))
    assert hub_tok not in " ".join(cdata["argv"])
    assert "Authorization" not in " ".join(cdata["argv"])
    assert "-H" in cdata["argv"] and "@-" in cdata["argv"]
    assert f"Authorization: Bearer {hub_tok}\n" == cdata["stdin"]


def test_deploy_desktop_ps1_fails_closed_and_preserves_bundle(tmp_path: Path) -> None:
    """C-175 & C-176: deploy_desktop.ps1 checks fetch, merge, install_mod.sh, and doctor exit codes."""
    import shutil

    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh not installed")

    ps1_src = (REPO_ROOT / "scripts" / "deploy_desktop.ps1").read_text(encoding="utf-8")
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    repo = tmp_path / "repo"
    tool_scripts = appdata / "uv" / "tools" / "herdr-team" / "Scripts"
    for d in (home, tool_scripts, repo / "scripts"):
        d.mkdir(parents=True)

    # Initialize a real git repo with diverged remote bundle
    def _git(*args: str, cwd: Path = repo) -> None:
        subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)

    _git("init", "-b", "main")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname="herdr-team"\n', encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "base")

    # Upstream branch with a different commit
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(repo), str(other)], check=True, capture_output=True, text=True)
    _git("config", "user.email", "test@example.com", cwd=other)
    _git("config", "user.name", "Test", cwd=other)
    (other / "upstream.txt").write_text("up\n", encoding="utf-8")
    _git("add", ".", cwd=other)
    _git("commit", "-m", "upstream", cwd=other)
    bundle = home / "herdr-main.bundle"
    _git("bundle", "create", str(bundle), "main", cwd=other)

    # Diverge local checkout
    (repo / "local.txt").write_text("local\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "local")

    # Install fake python.exe, bash, and team.exe
    _make_executable(
        tool_scripts / "python.exe",
        f"#!{sys.executable}\nimport pathlib, sys\nprint({str(repo / 'src/herdr_team/__init__.py')!r})\n",
    )
    fake_bash = tmp_path / "fake-bash.sh"
    _make_executable(fake_bash, '#!/bin/sh\necho "mod install boom" >&2\nexit 17\n')
    fake_team = tmp_path / "fake-team.sh"
    _make_executable(fake_team, '#!/bin/sh\necho "doctor failed" >&2\nexit 23\n')

    ps1 = tmp_path / "deploy.ps1"
    ps1.write_text(ps1_src.replace("__REPO__", str(repo)), encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "HERDR_GIT_BASH": str(fake_bash),
        "HERDR_TEAM_EXE": str(fake_team),
    }

    # 1. Diverged merge --ff-only fails closed and preserves bundle (C-175)
    r_merge = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(ps1)], env=env, capture_output=True, text=True, check=False, timeout=30
    )
    assert r_merge.returncode != 0
    assert "git merge --ff-only failed" in r_merge.stderr
    assert bundle.is_file(), "bundle must NOT be deleted when merge --ff-only fails"

    # 2. Corrupt bundle makes git fetch fail closed and preserves bundle (C-175)
    bundle.write_text("not a git bundle", encoding="utf-8")
    r_fetch = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(ps1)], env=env, capture_output=True, text=True, check=False, timeout=30
    )
    assert r_fetch.returncode != 0
    assert "git fetch bundle failed" in r_fetch.stderr
    assert bundle.is_file(), "bundle must NOT be deleted when git fetch fails"

    # 3. Failing install_mod.sh fails closed with exit 17 (C-176)
    bundle.unlink()
    r_mod = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(ps1)], env=env, capture_output=True, text=True, check=False, timeout=30
    )
    assert r_mod.returncode == 17, f"stdout={r_mod.stdout}\nstderr={r_mod.stderr}"
    assert "install_mod.sh failed" in r_mod.stderr

    # 4. Failing team.exe doctor fails closed with exit 23
    _make_executable(fake_bash, "#!/bin/sh\necho 'mod ok'\nexit 0\n")
    r_doc = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(ps1)], env=env, capture_output=True, text=True, check=False, timeout=30
    )
    assert r_doc.returncode == 23, f"stdout={r_doc.stdout}\nstderr={r_doc.stderr}"
    assert "team.exe doctor failed" in r_doc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="bash deploy script is POSIX only")
def test_deploy_sh_dry_run_performs_no_local_or_remote_mutations(tmp_path: Path) -> None:
    """F-026: scripts/deploy.sh --dry-run must guard find -delete under run() and invoke zero mutations."""
    deploy_txt = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "run find herdr \\( -name gpui-kit.d.ts -o -name jsconfig.json \\) -type f -delete" in deploy_txt

    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    mod_dir = repo / "herdr" / "mods" / "team"
    deploy_dir = repo / "deploy"
    scripts.mkdir(parents=True)
    mod_dir.mkdir(parents=True)
    deploy_dir.mkdir(parents=True)
    shutil_mod = __import__("shutil")
    shutil_mod.copy2(DEPLOY_SCRIPT, scripts / "deploy.sh")
    (mod_dir / "gpui-kit.d.ts").write_text("sentinel-dts\n", encoding="utf-8")
    (mod_dir / "jsconfig.json").write_text('{"sentinel": true}\n', encoding="utf-8")
    (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")
    env_file = deploy_dir / "fleet.env"
    env_file.write_text('HUB_MACHINE="hub-1"\nHUB_URL="http://127.0.0.1:8421"\n', encoding="utf-8")

    shim_log = tmp_path / "shim.log"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ("hc", "curl", "gh", "ssh", "scp"):
        _make_executable(fake_bin / tool, f'#!/bin/sh\necho "{tool} $*" >> "{shim_log}"\nexit 99\n')
    _make_executable(scripts / "install_mod.sh", f'#!/bin/sh\necho "install_mod $*" >> "{shim_log}"\nexit 99\n')

    for args in (["init", "-b", "main"], ["config", "user.email", "t@e.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "add", "LICENSE"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}", "HERDR_DEPLOY_ENV": str(env_file)}
    res = subprocess.run(
        ["bash", str(scripts / "deploy.sh"), "--dry-run"],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert res.returncode == 0, res.stderr
    assert "[dry-run] find herdr" in res.stdout
    assert (mod_dir / "gpui-kit.d.ts").read_text(encoding="utf-8") == "sentinel-dts\n"
    assert (mod_dir / "jsconfig.json").read_text(encoding="utf-8") == '{"sentinel": true}\n'
    assert not shim_log.exists(), f"Unexpected external commands ran: {shim_log.read_text(encoding='utf-8')}"
