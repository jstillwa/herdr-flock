"""Tests for herdr/mods/port-forward/forward.py supervisor helpers."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
from pathlib import Path

FORWARD_PY = Path(__file__).resolve().parent.parent / "herdr" / "mods" / "port-forward" / "forward.py"
SPEC = importlib.util.spec_from_file_location("port_forward_helper", FORWARD_PY)
assert SPEC is not None and SPEC.loader is not None
forward = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(forward)


def test_evaluate_teardown_matrix() -> None:
    assert forward.evaluate_teardown(ssh_alive=False) == (True, "ssh_exited")
    assert forward.evaluate_teardown(source_found=False) == (True, "source_removed")
    assert forward.evaluate_teardown(source_found=True, source_state="finished") == (True, "source_finished")
    assert forward.evaluate_teardown(source_found=True, source_state="live", remote_port_alive=False) == (
        True,
        "remote_port_dead",
    )
    # Keep while source terminal is live (regardless of agent idle/done status).
    assert forward.evaluate_teardown(source_found=True, source_state="live", remote_port_alive=True) == (False, "keep")
    # Transient hc error (source_found=None) does not close prematurely while ssh & port live.
    assert forward.evaluate_teardown(source_found=None, source_state=None, remote_port_alive=True) == (False, "keep")


def test_forward_py_has_single_teardown_predicate_and_no_wait_ready() -> None:
    source = FORWARD_PY.read_text(encoding="utf-8")
    assert "--wait-ready" not in source
    assert "def wait_ready" not in source
    logic_js = (FORWARD_PY.parent / "logic.js").read_text(encoding="utf-8")
    assert "shouldTeardownForward" not in logic_js
    assert "buildSshForwardArgs" not in logic_js


def test_parse_hc_get_output_matches_real_hc_shapes() -> None:
    live = forward.parse_hc_get_output(
        0,
        json.dumps({"address": "box/t3", "state": "live", "status": "done"}),
        "",
    )
    assert live == {"ok": True, "found": True, "state": "live", "status": "done"}

    finished = forward.parse_hc_get_output(
        0,
        json.dumps({"address": "box/t3", "state": "finished", "status": None}),
        "",
    )
    assert finished == {"ok": True, "found": True, "state": "finished", "status": None}

    removed = forward.parse_hc_get_output(
        3,
        json.dumps({"error": {"hint": "see `hc ls --all`", "kind": "not_found", "message": 'no terminal "t99"'}}),
        "",
    )
    assert removed == {"ok": True, "found": False, "state": None, "status": None}


def test_probe_tunnel_port_distinguishes_alive_dead_and_unbound() -> None:
    unbound_port = forward.alloc_free_port()
    assert 1024 <= unbound_port <= 65535
    assert forward.probe_tunnel_port(unbound_port, wait_s=0.1) == "not_listening"

    # Simulate an SSH -L listener whose remote target is alive (keeps socket open silently).
    alive_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    alive_srv.bind(("127.0.0.1", 0))
    alive_srv.listen(2)
    alive_port = alive_srv.getsockname()[1]
    accepted: list[socket.socket] = []

    def _accept_silent() -> None:
        conn, _ = alive_srv.accept()
        accepted.append(conn)

    t_alive = threading.Thread(target=_accept_silent, daemon=True)
    t_alive.start()
    try:
        assert forward.probe_tunnel_port(alive_port, wait_s=0.15) == "alive"
    finally:
        for c in accepted:
            c.close()
        alive_srv.close()

    # Simulate an SSH -L listener whose remote target refuses connection (accepts then immediately closes -> EOF).
    dead_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    dead_srv.bind(("127.0.0.1", 0))
    dead_srv.listen(2)
    dead_port = dead_srv.getsockname()[1]

    def _accept_and_close() -> None:
        conn, _ = dead_srv.accept()
        conn.close()

    t_dead = threading.Thread(target=_accept_and_close, daemon=True)
    t_dead.start()
    try:
        assert forward.probe_tunnel_port(dead_port, wait_s=0.25) == "dead"
    finally:
        dead_srv.close()


def test_is_bind_failure_text() -> None:
    assert forward.is_bind_failure_text("bind [127.0.0.1]:5173: Address already in use")
    assert forward.is_bind_failure_text("Error: remote port forwarding failed\ncannot listen to port: 5173")
    assert forward.is_bind_failure_text("Permission denied (publickey).")
    assert not forward.is_bind_failure_text("ssh: Could not resolve hostname nope")


def test_forward_ps1_parity_and_single_teardown_predicate() -> None:
    ps1_path = FORWARD_PY.parent / "forward.ps1"
    assert ps1_path.is_file()
    text = ps1_path.read_text(encoding="utf-8")
    assert "--wait-ready" not in text
    assert "function Test-EvaluateTeardown" in text
    for flag in (
        "--free-port",
        "--machine",
        "--target",
        "--remote-port",
        "--local-port",
        "--source-terminal",
        "--poll-sec",
    ):
        assert flag in text, f"forward.ps1 missing CLI flag {flag}"
    for token in ("READY ", "BIND_FAILED", "ERROR: ", "CLOSING: "):
        assert token in text, f"forward.ps1 missing protocol token {token}"
