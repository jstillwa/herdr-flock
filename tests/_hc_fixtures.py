"""Shared realistic `hc` mock fixtures matching real `hc ls` / `hc get` / `hc run` contracts."""

from __future__ import annotations

import json
import posixpath
import subprocess
from collections.abc import Iterable
from typing import Any

_HC_LS_STRIPPED_FIELDS = frozenset({"labels", "foreground", "pid"})


def strip_hc_ls_terminal(term: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of `term` matching real `hc ls --all --json` (no labels/foreground/pid)."""
    return {k: v for k, v in term.items() if k not in _HC_LS_STRIPPED_FIELDS}


def _ls_machines(machines: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in machines or ():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name or name == "local":
            continue
        out.append({"name": name, "state": str(entry.get("state") or "connected")})
    return out


def filter_hc_ls_terminals(
    terminals: Iterable[dict[str, Any]],
    argv: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter `terminals` by any `--label k=v` flags and strip fields omitted by real `hc ls`."""
    req_labels: list[tuple[str, str]] = []
    args = list(argv or ())
    idx = 0
    while idx < len(args):
        if args[idx] == "--label" and idx + 1 < len(args):
            k, _, v = args[idx + 1].partition("=")
            req_labels.append((k, v))
            idx += 2
            continue
        idx += 1

    matched: list[dict[str, Any]] = []
    for term in terminals:
        t_labels = term.get("labels") or {}
        if req_labels and not (
            isinstance(t_labels, dict) and all(str(t_labels.get(k) or "") == v for k, v in req_labels)
        ):
            continue
        matched.append(strip_hc_ls_terminal(term))
    return matched


def realistic_snapshot(
    terminals: Iterable[dict[str, Any]] | None = None,
    *,
    machines: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a realistic `hc ls --all --json` payload (no `local_machine`, no terminal `labels`)."""
    return {
        "machines": _ls_machines(machines),
        "terminals": [strip_hc_ls_terminal(t) for t in (terminals or ())],
    }


def _term_machine_prefix(address: str) -> str:
    return address.split("/", 1)[0] if "/" in address else ""


class RealisticHcRunner:
    """Mock `hc` runner mirroring real `hc` CLI & Hub semantics.

    - `hc ls --all --json` omits `local_machine` and strips `labels`/`foreground`/`pid`.
    - `hc ls --label k=v` filters server-side by stored labels while still omitting `labels`.
    - `hc get <addr> --json` returns the full terminal record including `labels`.
    - `hc run` rejects duplicate live `--name` on the target machine with a `conflict` error.
    """

    def __init__(
        self,
        terminals: list[dict[str, Any]] | None = None,
        *,
        machines: list[dict[str, Any]] | None = None,
        core_id: str = "local-core-1",
        core_name: str = "local",
        record_runs: bool = True,
    ) -> None:
        self.calls: list[list[str]] = []
        self.call_inputs: list[str | None] = []
        self.terminals: list[dict[str, Any]] = list(terminals or [])
        self.machines: list[dict[str, Any]] = list(machines or [])
        self.core_id: str = core_id
        self.core_name: str = core_name
        self.machine_rc: int = 0
        self.machine_error: str = "hc machine ls failed"
        self.run_rc: int = 0
        self.run_error: str = "hc run failed"
        self.first_message_sent: bool = True
        self.next_term_idx: int = 1
        self.record_runs: bool = record_runs
        self.send_handler: Any = None
        self.exec_handler: Any = None
        self.exec_rc: int = 0
        self.read_handler: Any = None
        self.kill_calls: list[str] = []
        self.existing_remote_dirs: set[str] | None = None
        self.mkdir_rc: int = 0
        self.mkdir_error: str = "mkdir: Permission denied"
        self.remote_os: str = "Linux"
        self.remote_home: str = "/home/remote"
        self.remote_cwd: str = "/home/remote/work"

    @property
    def ls_terminals(self) -> list[dict[str, Any]]:
        return self.terminals

    @ls_terminals.setter
    def ls_terminals(self, value: list[dict[str, Any]]) -> None:
        self.terminals = list(value)

    @property
    def next_idx(self) -> int:
        return self.next_term_idx

    @next_idx.setter
    def next_idx(self, value: int) -> None:
        self.next_term_idx = value

    def hub_runner(self, args: list[str]) -> dict[str, Any]:
        """Hub-style `hc_runner(args)` adapter returning parsed JSON dict or raising RuntimeError."""
        proc = self(["hc", *args])
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"hc failed ({proc.returncode})")
        return json.loads(proc.stdout or "{}")

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        self.calls.append(list(argv))
        self.call_inputs.append(input_text)
        sub = argv[1] if len(argv) > 1 else ""

        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"core": {"id": self.core_id, "name": self.core_name}}),
                stderr="",
            )

        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            if self.machine_rc != 0:
                return subprocess.CompletedProcess(
                    argv,
                    self.machine_rc,
                    stdout="",
                    stderr=json.dumps({"error": {"kind": "hc_error", "message": self.machine_error}}),
                )
            machines_out = [
                m if "id" in m else {"id": f"{m['name']}-core", **m} for m in self.machines if m.get("name") != "local"
            ]
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": machines_out}),
                stderr="",
            )

        if sub == "ls":
            payload = {
                "machines": _ls_machines(self.machines),
                "terminals": filter_hc_ls_terminals(self.terminals, argv),
            }
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

        if sub == "get":
            target = argv[2] if len(argv) > 2 else ""
            for term in self.terminals:
                addr = str(term.get("address") or "")
                bare = addr
                if bare.startswith("local/"):
                    bare = bare[len("local/") :]
                elif bare.startswith(f"core:{self.core_id}/"):
                    bare = bare[len(f"core:{self.core_id}/") :]
                if addr == target or bare == target:
                    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(term), stderr="")
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr=json.dumps({"error": {"kind": "not_found", "message": f"terminal {target} not found"}}),
            )

        if sub == "run":
            if self.run_rc != 0:
                return subprocess.CompletedProcess(
                    argv,
                    self.run_rc,
                    stdout="",
                    stderr=json.dumps({"error": {"kind": "launch_error", "message": self.run_error}}),
                )
            labels: dict[str, str] = {}
            on_machine = ""
            term_name = ""
            run_cwd = ""
            i = 2
            while i < len(argv):
                if argv[i] == "--":
                    break
                if argv[i] == "--label" and i + 1 < len(argv):
                    k, _, v = argv[i + 1].partition("=")
                    labels[k] = v
                    i += 2
                    continue
                if argv[i] == "--on" and i + 1 < len(argv):
                    on_machine = argv[i + 1]
                    i += 2
                    continue
                if argv[i] == "--name" and i + 1 < len(argv):
                    term_name = argv[i + 1]
                    i += 2
                    continue
                if argv[i] == "--cwd" and i + 1 < len(argv):
                    run_cwd = argv[i + 1]
                    i += 2
                    continue
                i += 1

            target_prefix = "" if on_machine in ("", "local") else on_machine
            if term_name:
                for existing in self.terminals:
                    if (
                        _term_machine_prefix(str(existing.get("address") or "")) == target_prefix
                        and existing.get("name") == term_name
                        and existing.get("state") != "finished"
                        and existing.get("status") != "exited"
                    ):
                        return subprocess.CompletedProcess(
                            argv,
                            1,
                            stdout="",
                            stderr=json.dumps(
                                {
                                    "error": {
                                        "kind": "conflict",
                                        "message": f'a live terminal is already named "{term_name}"',
                                    }
                                }
                            ),
                        )

            addr = f"t{self.next_term_idx}"
            self.next_term_idx += 1
            full_addr = f"{target_prefix}/{addr}" if target_prefix else addr
            if self.record_runs:
                entry: dict[str, Any] = {
                    "address": full_addr,
                    "name": term_name,
                    "state": "live",
                    "status": "idle",
                    "labels": labels,
                }
                if run_cwd:
                    entry["cwd"] = run_cwd
                self.terminals.append(entry)
            payload = {
                "address": addr,
                "first_message": {"sent": self.first_message_sent},
            }
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

        if sub == "send":
            if self.send_handler is not None:
                return self.send_handler(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        if sub == "label":
            target = argv[2] if len(argv) > 2 else ""
            for term in self.terminals:
                addr = str(term.get("address") or "")
                bare = addr
                if bare.startswith("local/"):
                    bare = bare[len("local/") :]
                elif bare.startswith(f"core:{self.core_id}/"):
                    bare = bare[len(f"core:{self.core_id}/") :]
                if addr == target or bare == target:
                    t_labels = term.setdefault("labels", {})
                    for kv in argv[3:]:
                        k, _, v = kv.partition("=")
                        if v:
                            t_labels[k] = v
                        else:
                            t_labels.pop(k, None)
                    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr=json.dumps({"error": {"kind": "not_found", "message": f"terminal {target} not found"}}),
            )

        if sub == "kill":
            target = argv[-1]
            self.kill_calls.append(target)
            for term in self.terminals:
                addr = str(term.get("address") or "")
                bare = addr
                if bare.startswith("local/"):
                    bare = bare[len("local/") :]
                elif bare.startswith(f"core:{self.core_id}/"):
                    bare = bare[len(f"core:{self.core_id}/") :]
                if addr == target or bare == target:
                    term["state"] = "finished"
                    term["status"] = "exited"
                    term["reason"] = "killed"
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"killed": target}), stderr="")

        if sub == "read":
            if self.read_handler is not None:
                return self.read_handler(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        if sub == "exec":
            if self.exec_handler is not None:
                return (
                    self.exec_handler(argv, input_text=input_text)
                    if _accepts_input(self.exec_handler)
                    else self.exec_handler(argv)
                )
            if "--" in argv:
                inner = argv[argv.index("--") + 1 :]
                if inner == ["uname", "-s"]:
                    return subprocess.CompletedProcess(argv, 0, stdout=f"{self.remote_os}\n", stderr="")
                if len(inner) >= 4 and inner[0] == "python3" and inner[1] == "-c" and "expanduser" in inner[2]:
                    raw_path = inner[3]
                    if raw_path == "~":
                        resolved = self.remote_home
                    elif raw_path.startswith("~/"):
                        resolved = posixpath.normpath(f"{self.remote_home}/{raw_path[2:]}")
                    elif raw_path.startswith("/"):
                        resolved = posixpath.normpath(raw_path)
                    else:
                        resolved = posixpath.normpath(f"{self.remote_cwd}/{raw_path}")
                    return subprocess.CompletedProcess(argv, 0, stdout=f"{resolved}\n", stderr="")
                if len(inner) >= 3 and inner[0] == "test" and inner[1] == "-d":
                    target = inner[2]
                    if self.existing_remote_dirs is not None and target not in self.existing_remote_dirs:
                        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                if len(inner) >= 3 and inner[0] == "mkdir" and inner[1] == "-p":
                    target = inner[2]
                    if self.mkdir_rc != 0:
                        return subprocess.CompletedProcess(argv, self.mkdir_rc, stdout="", stderr=self.mkdir_error)
                    if self.existing_remote_dirs is not None:
                        self.existing_remote_dirs.add(target)
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(argv, self.exec_rc, stdout="", stderr="")

        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=f"unexpected hc cmd: {argv}")


def _accepts_input(fn: Any) -> bool:
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "input_text" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
