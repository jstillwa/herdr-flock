"""SSH local port-forward supervisor for the herdr port-forward mod."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections import deque


def resolve_hc_bin() -> str:
    found = shutil.which("hc")
    if found:
        return found
    for candidate in (
        os.path.expanduser("~/.local/bin/hc"),
        "/opt/homebrew/bin/hc",
        "/usr/local/bin/hc",
        os.path.expanduser("~/bin/hc"),
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "hc"


def alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _linux_port_owned_by_pid(local_port: int, pid: int) -> bool:
    fd_dir = f"/proc/{pid}/fd"
    socket_inodes: set[str] = set()
    try:
        entries = os.listdir(fd_dir)
    except OSError:
        return False
    for entry in entries:
        try:
            target = os.readlink(os.path.join(fd_dir, entry))
        except OSError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            socket_inodes.add(target[8:-1])
    if not socket_inodes:
        return False
    port_hex = f"{local_port:04X}"
    loopback_v4 = {"0100007F", "00000000"}
    loopback_v6 = {
        "00000000000000000000000001000000",
        "00000000000000000000000000000000",
        "0000000000000000FFFF00000100007F",
    }
    for proc_file, allowed_addrs in (("/proc/net/tcp", loopback_v4), ("/proc/net/tcp6", loopback_v6)):
        try:
            with open(proc_file, encoding="ascii", errors="ignore") as fh:
                lines = fh.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":
                continue
            addr_hex, sep, p_hex = parts[1].partition(":")
            if not sep or p_hex.upper() != port_hex or addr_hex.upper() not in allowed_addrs:
                continue
            if parts[9] in socket_inodes:
                return True
    return False


def is_port_owned_by_pid(local_port: int, pid: int) -> bool:
    """Return True only when ``pid`` owns a TCP LISTEN socket bound to ``local_port``."""
    if pid <= 0 or local_port <= 0:
        return False
    if os.path.isdir(f"/proc/{pid}/fd"):
        return _linux_port_owned_by_pid(local_port, pid)
    lsof_bin = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.isfile("/usr/sbin/lsof") else "")
    if not lsof_bin:
        return False
    try:
        proc = subprocess.run(
            [lsof_bin, "-nP", "-a", "-p", str(pid), f"-iTCP:{local_port}", "-sTCP:LISTEN", "-Fp"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    return f"p{pid}" in proc.stdout.splitlines()


def probe_tunnel_port(local_port: int, wait_s: float = 0.8) -> str:
    """Return 'not_listening', 'alive', or 'dead' for an SSH -L local port."""
    sock = None
    try:
        sock = socket.create_connection(("127.0.0.1", local_port), timeout=1.0)
        sock.settimeout(wait_s)
        try:
            data = sock.recv(1)
            return "alive" if data else "dead"
        except TimeoutError:
            return "alive"
        except OSError:
            return "dead"
    except OSError:
        return "not_listening"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def parse_hc_get_output(returncode: int, stdout: str, stderr: str) -> dict[str, object]:
    raw = (stdout or "").strip() or (stderr or "").strip()
    data = None
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None

    if returncode == 0 and isinstance(data, dict):
        return {
            "ok": True,
            "found": True,
            "state": data.get("state"),
            "status": data.get("status"),
        }

    err = data.get("error") if isinstance(data, dict) else None
    kind = err.get("kind") if isinstance(err, dict) else None
    msg = (err.get("message") if isinstance(err, dict) else None) or raw
    if kind == "not_found" or "no terminal" in str(msg).lower():
        return {"ok": True, "found": False, "state": None, "status": None}

    return {"ok": False, "found": None, "state": None, "status": None, "error": str(msg)}


def query_terminal_state(hc_bin: str, terminal_addr: str) -> dict[str, object]:
    try:
        proc = subprocess.run(
            [hc_bin, "get", terminal_addr, "--json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return parse_hc_get_output(proc.returncode, proc.stdout, proc.stderr)
    except Exception as exc:
        return {"ok": False, "found": None, "state": None, "status": None, "error": str(exc)}


def evaluate_teardown(
    *,
    ssh_alive: bool = True,
    source_found: bool | None = True,
    source_state: str | None = "live",
    remote_port_alive: bool = True,
) -> tuple[bool, str]:
    if not ssh_alive:
        return True, "ssh_exited"
    if source_found is False:
        return True, "source_removed"
    if source_found is True and source_state != "live":
        return True, "source_finished"
    if not remote_port_alive:
        return True, "remote_port_dead"
    return False, "keep"


def is_bind_failure_text(text: str) -> bool:
    lower = text.lower()
    return any(
        needle in lower
        for needle in (
            "address already in use",
            "cannot listen to port",
            "could not request local forwarding",
            "permission denied",
        )
    )


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass


def run_forward(
    *,
    machine: str,
    target: str,
    remote_port: int,
    local_port: int,
    source_terminal: str,
    poll_sec: float = 2.0,
    probe_timeout_s: float = 0.8,
    grace_misses: int = 2,
) -> int:
    hc_bin = resolve_hc_bin()
    ssh_cmd = [
        "ssh",
        "-N",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-L",
        f"127.0.0.1:{local_port}:localhost:{remote_port}",
        target,
    ]

    ssh_proc = subprocess.Popen(
        ssh_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    output_lines: deque[str] = deque(maxlen=40)

    def _drain_output() -> None:
        assert ssh_proc.stdout is not None
        for line in ssh_proc.stdout:
            output_lines.append(line.rstrip("\r\n"))

    drain_thread = threading.Thread(target=_drain_output, daemon=True)
    drain_thread.start()

    stop_requested = False

    def _on_signal(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    try:
        # Startup phase: wait for SSH tunnel to bind and verify remote port responds.
        startup_deadline = time.monotonic() + 15.0
        dead_startup_checks = 0
        ready = False
        while not stop_requested and time.monotonic() < startup_deadline:
            if ssh_proc.poll() is not None:
                drain_thread.join(timeout=0.5)
                err_text = " | ".join(output_lines).strip() or f"ssh exited with code {ssh_proc.returncode}"
                if is_bind_failure_text(err_text):
                    print("BIND_FAILED", flush=True)
                print(f"ERROR: {err_text}", flush=True)
                time.sleep(1.5)
                return ssh_proc.returncode or 1

            src = query_terminal_state(hc_bin, source_terminal)
            close, _reason = evaluate_teardown(
                ssh_alive=True,
                source_found=src["found"],  # type: ignore[arg-type]
                source_state=src["state"],  # type: ignore[arg-type]
                remote_port_alive=True,
            )
            if close:
                return 0

            if not is_port_owned_by_pid(local_port, ssh_proc.pid):
                if ssh_proc.poll() is not None:
                    continue
                time.sleep(0.1)
                continue

            probe = probe_tunnel_port(local_port, wait_s=probe_timeout_s)
            if probe == "alive":
                if ssh_proc.poll() is not None or not is_port_owned_by_pid(local_port, ssh_proc.pid):
                    continue
                ready = True
                break
            if probe == "dead":
                dead_startup_checks += 1
                if dead_startup_checks >= 2:
                    print(f"ERROR: Remote port {remote_port} on {machine} is not answering", flush=True)
                    time.sleep(1.5)
                    return 1
                time.sleep(0.25)
                continue
            time.sleep(0.1)

        if stop_requested:
            return 0
        if not ready:
            print(f"ERROR: Timed out waiting for forward to {machine}:{remote_port}", flush=True)
            time.sleep(1.5)
            return 1

        print(f"READY 127.0.0.1:{local_port} -> {machine}:localhost:{remote_port}", flush=True)

        consecutive_dead = 0
        while not stop_requested:
            time.sleep(poll_sec)
            if stop_requested:
                break

            ssh_alive = ssh_proc.poll() is None
            if not ssh_alive:
                return ssh_proc.returncode or 0

            src = query_terminal_state(hc_bin, source_terminal)
            probe = probe_tunnel_port(local_port, wait_s=probe_timeout_s)
            if probe == "alive":
                consecutive_dead = 0
            elif probe in ("dead", "not_listening"):
                consecutive_dead += 1

            remote_port_alive = consecutive_dead < grace_misses
            close, reason = evaluate_teardown(
                ssh_alive=ssh_alive,
                source_found=src["found"],  # type: ignore[arg-type]
                source_state=src["state"],  # type: ignore[arg-type]
                remote_port_alive=remote_port_alive,
            )
            if close:
                print(f"CLOSING: {reason}", flush=True)
                return 0
    finally:
        _terminate_proc(ssh_proc)

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Herdr SSH port-forward helper")
    parser.add_argument("--free-port", action="store_true")
    parser.add_argument("--machine")
    parser.add_argument("--target")
    parser.add_argument("--remote-port", type=int)
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--source-terminal")
    parser.add_argument("--poll-sec", type=float, default=2.0)
    args = parser.parse_args(argv)

    if args.free_port:
        print(alloc_free_port())
        return 0

    for req in ("machine", "target", "remote_port", "local_port", "source_terminal"):
        if getattr(args, req) is None:
            parser.error(f"--{req.replace('_', '-')} is required")

    return run_forward(
        machine=args.machine,
        target=args.target,
        remote_port=args.remote_port,
        local_port=args.local_port,
        source_terminal=args.source_terminal,
        poll_sec=args.poll_sec,
    )


if __name__ == "__main__":
    raise SystemExit(main())
