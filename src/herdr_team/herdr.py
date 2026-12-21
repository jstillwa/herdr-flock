"""Subprocess wrapper around herdr-core (`hc`) CLI."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from herdr_team._herdr_harness import (
    _CODEX_EFFORT_KEY_RE,
    _PI_THINKING_SUFFIX_RE,
    _has_explicit_bypass_or_sandbox_arg,
    _has_explicit_thinking_arg,
    _has_flag,
    _has_pi_model_thinking_suffix,
    _toml_basic_str,
    build_harness_argv,
    compute_effective_permissions,
    compute_effective_permissions_for_profile,
    compute_effective_permissions_for_run,
    extract_pi_provider_and_model,
    strip_pi_thinking_suffix,
    validate_capability_enforcement,
)
from herdr_team._herdr_runners import adapt_hc_runner_for_raw_exec, run_target_shell_command
from herdr_team.core.diag_log import log_subprocess_timeout
from herdr_team.core.errors import HubError
from herdr_team.identity import (
    InvalidIdentityError,
    is_canonical_machine,
    is_canonical_terminal,
)

_LOG = logging.getLogger(__name__)
TERMINAL_NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_INVALID_NAME_CHARS_RE = re.compile(r"[^a-z0-9_-]+")

DEFAULT_SUBPROCESS_TIMEOUT = 30.0
SUBPROCESS_TIMEOUTS: dict[str, float] = {
    "hc ls": 15.0,
    "hc machine": 15.0,
    "hc get": 15.0,
    "hc read": 15.0,
    "hc send": 15.0,
    "hc keys": 15.0,
    "hc interrupt": 15.0,
    "hc kill": 15.0,
    "hc run": 60.0,
    "hc exec": 30.0,
    "hc": 30.0,
    "team spawn": 120.0,
    "team teams": 120.0,
    "team": 60.0,
    "bd": 30.0,
    "git": 60.0,
}

HcRunner = Callable[..., Any]


_WIN_EXEC_SUFFIXES = frozenset({".exe", ".cmd", ".bat"})


def _normalize_prog_name(raw: str) -> str:
    p = Path(raw.replace("\\", "/"))
    return p.stem.lower() if p.suffix.lower() in _WIN_EXEC_SUFFIXES else p.name


def _normalize_argv(argv: Sequence[str]) -> list[str]:
    items = [str(part) for part in argv if str(part) != ""]
    if not items:
        return []
    if len(items) >= 3 and items[1] == "-m" and items[2] == "herdr_team.cli":
        return ["team", *items[3:]]
    return [_normalize_prog_name(items[0]), *items[1:]]


def _first_non_flag(tokens: Sequence[str], *, skip_value_flags: frozenset[str] = frozenset()) -> str:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in skip_value_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return ""


def describe_command(argv: Sequence[str]) -> str:
    """Return a concise, payload-safe command label (e.g. 'hc ls', 'team spawn', 'git status')."""
    norm = _normalize_argv(argv)
    if not norm:
        return "subprocess"
    prog = norm[0]
    if prog == "hc":
        sub = _first_non_flag(norm[1:])
        if sub == "exec" and "--" in norm:
            inner = norm[norm.index("--") + 1 :]
            if inner:
                return f"hc exec ({describe_command(inner)})"
            return "hc exec"
        if sub == "machine":
            sub2 = _first_non_flag(norm[2:])
            return f"hc machine {sub2}".strip()
        return f"hc {sub}".strip()
    if prog == "team":
        sub = _first_non_flag(norm[1:])
        if sub == "teams":
            sub2 = _first_non_flag(norm[2:])
            return f"team teams {sub2}".strip()
        return f"team {sub}".strip()
    if prog == "bd":
        sub = _first_non_flag(norm[1:])
        return f"bd {sub}".strip()
    if prog == "git":
        sub = _first_non_flag(norm[1:], skip_value_flags=frozenset({"-C", "-c"}))
        return f"git {sub}".strip()
    return prog


def timeout_for_command(argv: Sequence[str]) -> float:
    """Resolve the operation-specific timeout in seconds for a subprocess argv."""
    norm = _normalize_argv(argv)
    if not norm:
        return DEFAULT_SUBPROCESS_TIMEOUT
    prog = norm[0]
    if prog == "hc":
        sub = _first_non_flag(norm[1:])
        if sub == "exec" and "--" in norm:
            inner = norm[norm.index("--") + 1 :]
            if inner:
                inner_prog = _normalize_prog_name(inner[0])
                if inner_prog in SUBPROCESS_TIMEOUTS:
                    return SUBPROCESS_TIMEOUTS[inner_prog]
            return SUBPROCESS_TIMEOUTS["hc exec"]
        key = f"hc {sub}".strip()
        return SUBPROCESS_TIMEOUTS.get(key, SUBPROCESS_TIMEOUTS["hc"])
    if prog == "team":
        sub = _first_non_flag(norm[1:])
        key = f"team {sub}".strip()
        return SUBPROCESS_TIMEOUTS.get(key, SUBPROCESS_TIMEOUTS["team"])
    return SUBPROCESS_TIMEOUTS.get(prog, DEFAULT_SUBPROCESS_TIMEOUT)


def format_timeout_error(
    exc: subprocess.TimeoutExpired,
    *,
    cmd: Sequence[str] | None = None,
    timeout: float | None = None,
) -> str:
    """Format a TimeoutExpired exception into a message naming the command and deadline."""
    raw_cmd = (
        [str(x) for x in cmd]
        if cmd is not None
        else ([str(x) for x in exc.cmd] if isinstance(exc.cmd, (list, tuple)) else [str(exc.cmd)])
    )
    cmd_name = describe_command(raw_cmd)
    eff_timeout = timeout if timeout is not None else exc.timeout
    if eff_timeout is not None:
        return f"{cmd_name} timed out after {eff_timeout:g}s"
    return f"{cmd_name} timed out"


class HerdrError(RuntimeError):
    """Error raised when an `hc` invocation fails or returns malformed JSON."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int = 1,
        kind: str = "hc_error",
        stdout: str = "",
        stderr: str = "",
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.kind = kind
        self.stdout = stdout
        self.stderr = stderr
        self.payload = payload


def default_hc_runner(
    argv: list[str],
    *,
    input_text: str | None = None,
    cwd: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess with UTF-8 decoding, operation-specific timeout, and captured output."""
    eff_timeout = timeout_for_command(argv) if timeout is None else timeout
    try:
        return subprocess.run(
            argv,
            input=input_text,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        detail = format_timeout_error(exc, cmd=argv, timeout=eff_timeout)
        log_subprocess_timeout(_LOG, describe_command(argv), eff_timeout, detail)
        raise HerdrError(detail, returncode=124, kind="timeout", stderr=str(exc)) from exc


def _runner_accepts_timeout(run_fn: HcRunner) -> bool:
    if run_fn is default_hc_runner:
        return True
    try:
        params = inspect.signature(run_fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "timeout" or p.kind == inspect.Parameter.VAR_KEYWORD for p in params)


def _invoke_hc_runner(
    runner: HcRunner | None,
    cmd: list[str],
    *,
    input_text: str | None = None,
    cwd: str | None = None,
    timeout: float | None = None,
) -> Any:
    run_fn = runner or default_hc_runner
    try:
        if timeout is not None and _runner_accepts_timeout(run_fn):
            return run_fn(cmd, input_text=input_text, cwd=cwd, timeout=timeout)
        return run_fn(cmd, input_text=input_text, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(
            format_timeout_error(exc, cmd=cmd, timeout=timeout),
            returncode=124,
            kind="timeout",
            stderr=str(exc),
        ) from exc


def _try_parse_json(text: str) -> Any:
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        return None


def _raise_hc_error(proc: Any, cmd: list[str]) -> None:
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    rc = int(getattr(proc, "returncode", 1))
    parsed = _try_parse_json(stdout) or _try_parse_json(stderr)
    kind = "hc_error"
    msg = stderr.strip() or stdout.strip() or f"{' '.join(cmd[:2])} failed with exit code {rc}"
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            kind = str(err.get("kind") or kind)
            msg = str(err.get("message") or msg)
        elif parsed.get("detail"):
            msg = str(parsed["detail"])
    raise HerdrError(msg, returncode=rc, kind=kind, stdout=stdout, stderr=stderr, payload=parsed)


def _run_hc_json(cmd: list[str], *, runner: HcRunner | None = None) -> dict[str, Any]:
    proc = _invoke_hc_runner(runner, cmd, input_text=None, cwd=None)
    if int(getattr(proc, "returncode", 1)) != 0:
        _raise_hc_error(proc, cmd)
    stdout = getattr(proc, "stdout", "") or ""
    stripped = stdout.strip()
    if not stripped:
        raise HerdrError(
            f"Empty JSON output from {describe_command(cmd)}",
            returncode=0,
            kind="invalid_json",
            stdout=stdout,
        )
    try:
        parsed = json.loads(stripped)
    except ValueError as exc:
        raise HerdrError(
            f"Malformed JSON output from {describe_command(cmd)}: {exc}",
            returncode=0,
            kind="invalid_json",
            stdout=stdout,
        ) from exc
    if not isinstance(parsed, dict):
        raise HerdrError(
            f"Expected JSON object from {describe_command(cmd)}",
            returncode=0,
            kind="invalid_json",
            stdout=stdout,
        )
    return parsed


def sanitize_terminal_name(raw: str) -> str:
    """Sanitize a string into a valid hc terminal name (1-32 chars of [a-z0-9_-])."""
    lowered = (raw or "").strip().lower()
    cleaned = _INVALID_NAME_CHARS_RE.sub("-", lowered).strip("-")
    if not cleaned:
        return "worker"
    truncated = cleaned[:32].rstrip("-")
    if not truncated:
        return "worker"
    if not TERMINAL_NAME_RE.match(truncated):
        return "worker"
    return truncated


def hc_ls(
    all_terminals: bool = True,
    label: str | list[str] | None = None,
    *,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Run `hc ls --json` and return the parsed JSON dictionary."""
    cmd = ["hc", "ls", "--json"]
    if all_terminals:
        cmd.append("--all")
    if isinstance(label, str) and label:
        cmd.extend(["--label", label])
    elif isinstance(label, list):
        for entry in label:
            if entry:
                cmd.extend(["--label", entry])
    parsed = _run_hc_json(cmd, runner=runner)
    if not isinstance(parsed.get("terminals"), list):
        raise HerdrError(
            "Invalid hc ls snapshot: missing 'terminals' list",
            returncode=0,
            kind="invalid_snapshot",
            payload=parsed,
        )
    return parsed


def hc_server_status(*, runner: HcRunner | None = None) -> dict[str, Any]:
    """Run `hc server status --json` and return the parsed JSON dictionary."""
    return _run_hc_json(["hc", "server", "status", "--json"], runner=runner)


def hc_machine_ls(*, runner: HcRunner | None = None) -> dict[str, Any]:
    """Run `hc machine ls --json` and return the parsed JSON dictionary."""
    return _run_hc_json(["hc", "machine", "ls", "--json"], runner=runner)


def _require_routed_machine(on: str | None) -> None:
    if on and is_canonical_machine(on):
        raise InvalidIdentityError(
            f"Cannot pass canonical machine '{on}' directly to hc --on; translate via IdentityContext.route_for_machine"
        )


def _require_routed_terminal(target: str) -> None:
    if target and (is_canonical_terminal(target) or target.startswith("core:")):
        raise InvalidIdentityError(
            f"Cannot pass canonical terminal '{target}' directly to hc; translate via IdentityContext.route_for_terminal"
        )


def hc_exec(
    argv: list[str],
    on: str | None = None,
    cwd: str | None = None,
    input_text: str | None = None,
    *,
    runner: HcRunner | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one non-terminal program locally or on a remote machine via `hc exec`."""
    if not argv:
        raise ValueError("argv must be non-empty")
    _require_routed_machine(on)
    cmd = ["hc", "exec"]
    if on and on != "local":
        cmd.extend(["--on", on])
    if cwd:
        cmd.extend(["--cwd", cwd])
    if input_text is not None:
        cmd.append("-i")
    cmd.append("--")
    cmd.extend(argv)

    return _invoke_hc_runner(runner, cmd, input_text=input_text, cwd=None, timeout=timeout)


# Windows refuses to spawn a process whose command line exceeds 32767 characters
# (WinError 206, "The filename or extension is too long"). A generated Python
# program passed as `python3 -c <script>` counts toward that limit, so ship the
# program over stdin behind a small fixed bootstrap instead.
WINDOWS_ARGV_LIMIT = 32767

# Split point between the generated program and the caller's payload on stdin.
_HC_SCRIPT_MARKER = "\x00HERDR-PAYLOAD\x00"

# Kept small on purpose: this is the only part that reaches argv.
_HC_SCRIPT_BOOTSTRAP = (
    "import pathlib, shutil, subprocess, sys, tempfile\n"
    "raw = sys.stdin.buffer.read()\n"
    f"script, _, payload = raw.partition({_HC_SCRIPT_MARKER!r}.encode())\n"
    "d = tempfile.mkdtemp(prefix='herdr-script-')\n"
    "try:\n"
    "    path = pathlib.Path(d) / 'program.py'\n"
    "    path.write_bytes(script)\n"
    "    proc = subprocess.run([sys.executable, str(path), *sys.argv[1:]], input=payload)\n"
    "    sys.exit(proc.returncode)\n"
    "finally:\n"
    "    shutil.rmtree(d, ignore_errors=True)\n"
)


_WINDOWS_TARGET_CACHE_TTL_SEC = 300.0
_WINDOWS_TARGET_CACHE_LOCK = threading.Lock()
_WINDOWS_TARGET_CACHE: dict[str, tuple[float, bool]] = {}


def clear_windows_target_cache() -> None:
    """Clear the per-machine Windows target detection cache."""
    with _WINDOWS_TARGET_CACHE_LOCK:
        _WINDOWS_TARGET_CACHE.clear()


def _is_missing_python3_result(proc: Any) -> bool:
    rc = int(getattr(proc, "returncode", 0))
    if rc == 0:
        return False
    if rc == 9009:
        return True
    combined = f"{getattr(proc, 'stderr', '') or ''}\n{getattr(proc, 'stdout', '') or ''}".lower()
    if rc == 127 and ("python3" in combined or "not found" in combined):
        return True
    return any(
        needle in combined
        for needle in (
            "python was not found",
            "microsoft store",
            "executable file not found",
            "'python3' is not recognized",
            '"python3" is not recognized',
            "python3: not found",
            "python3: command not found",
            "no such file or directory: 'python3'",
        )
    )


def hc_exec_python_script(
    script: str,
    args: list[str],
    on: str | None = None,
    *,
    input_text: str | None = None,
    runner: HcRunner | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a generated Python program locally or remotely without putting it in argv.

    The program text rides on stdin behind a small fixed bootstrap, framed from the
    caller's payload, so neither the program nor the payload counts against the Windows
    command-line limit. Use this instead of `["python3", "-c", script, ...]` for any
    generated script.
    """
    framed = script + _HC_SCRIPT_MARKER + (input_text or "")
    proc = hc_exec(
        ["python3", "-c", _HC_SCRIPT_BOOTSTRAP, *args],
        on=on,
        input_text=framed,
        runner=runner,
        timeout=timeout,
    )
    if _is_missing_python3_result(proc):
        return hc_exec(
            ["python", "-c", _HC_SCRIPT_BOOTSTRAP, *args],
            on=on,
            input_text=framed,
            runner=runner,
            timeout=timeout,
        )
    return proc


def is_windows_path(path: str | None) -> bool:
    """Return True if `path` looks like a Windows drive-letter or UNC path."""
    clean = (path or "").strip()
    if len(clean) >= 2 and clean[0].isascii() and clean[0].isalpha() and clean[1] == ":":
        return len(clean) == 2 or clean[2] in ("\\", "/")
    return clean.startswith("\\\\")


def is_windows_target(
    *,
    on: str | None = None,
    paths: Sequence[str | None] = (),
    runner: HcRunner | None = None,
) -> bool:
    """Detect whether local or remote `on` target runs Windows."""
    clean_paths = [str(p or "").strip() for p in paths if str(p or "").strip()]
    if any(is_windows_path(p) for p in clean_paths):
        return True
    if not on or on == "local":
        return os.name == "nt"
    if any(p.startswith("/") for p in clean_paths):
        return False
    use_cache = runner is None
    if use_cache:
        now = time.monotonic()
        with _WINDOWS_TARGET_CACHE_LOCK:
            cached = _WINDOWS_TARGET_CACHE.get(on)
            if cached is not None and (now - cached[0]) < _WINDOWS_TARGET_CACHE_TTL_SEC:
                return cached[1]
    try:
        proc = hc_exec_python_script("import os; print(os.name)", [], on=on, runner=runner)
    except (HerdrError, FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False
    if int(getattr(proc, "returncode", 1)) != 0:
        return False
    is_win = (getattr(proc, "stdout", "") or "").strip().lower() == "nt"
    if use_cache:
        with _WINDOWS_TARGET_CACHE_LOCK:
            _WINDOWS_TARGET_CACHE[on] = (time.monotonic(), is_win)
    return is_win


def build_shell_command_argv(
    cmd: str,
    *,
    on: str | None = None,
    paths: Sequence[str | None] = (),
    runner: HcRunner | None = None,
) -> list[str]:
    """Return PowerShell argv on Windows targets or `/bin/sh -c` argv on POSIX targets."""
    if is_windows_target(on=on, paths=paths, runner=runner):
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd]
    return ["/bin/sh", "-c", cmd]


def hc_run(
    argv: list[str],
    name: str,
    cwd: str,
    on: str | None = None,
    labels: dict[str, str] | None = None,
    bg: bool = True,
    outlive_parent: bool = True,
    no_parent: bool = True,
    *,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Launch a program directly in a new `hc` terminal and return parsed JSON."""
    if not argv:
        raise ValueError("argv must be non-empty")
    _require_routed_machine(on)
    cmd = ["hc", "run"]
    if bg:
        cmd.append("--bg")
    cmd.append("--json")
    cmd.extend(["--name", sanitize_terminal_name(name)])
    if cwd:
        cmd.extend(["--cwd", cwd])
    if on and on != "local":
        cmd.extend(["--on", on])
    if outlive_parent:
        cmd.append("--outlive-parent")
    if no_parent:
        cmd.append("--no-parent")
    if labels:
        for k, v in labels.items():
            cmd.extend(["--label", f"{k}={v}"])
    cmd.append("--")
    cmd.extend(argv)
    return _run_hc_json(cmd, runner=runner)


def hc_send(
    target: str,
    message: str,
    if_status: str | None = None,
    force: bool = False,
    *,
    runner: HcRunner | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Send text to a terminal, distinguishing status_mismatch / busy errors."""
    _require_routed_terminal(target)
    cmd = ["hc", "send", "--json"]
    if if_status:
        cmd.extend(["--if", if_status])
    if force:
        cmd.append("--force")
    cmd.append("--")
    cmd.extend([target, message])

    proc = _invoke_hc_runner(runner, cmd, input_text=None, cwd=None)
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    rc = int(getattr(proc, "returncode", 1))
    parsed = _try_parse_json(stdout) or _try_parse_json(stderr)

    if rc == 0:
        if isinstance(parsed, dict):
            return True, parsed
        return True, {"ok": True}

    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            return False, dict(err)
        return False, parsed

    raw_msg = stderr.strip() or stdout.strip() or f"hc send failed ({rc})"
    lowered = raw_msg.lower()
    if "blocked" in lowered:
        return False, {"kind": "blocked", "message": raw_msg}
    if "unfinished draft" in lowered or "status_mismatch" in lowered or "not idle" in lowered or "busy" in lowered:
        return False, {"kind": "status_mismatch", "message": raw_msg}
    return False, {"kind": "hc_error", "message": raw_msg}


def hc_interrupt(target: str, *, runner: HcRunner | None = None) -> dict[str, Any]:
    """Press stop key on a terminal via `hc interrupt --json`."""
    _require_routed_terminal(target)
    return _run_hc_json(["hc", "interrupt", "--json", target], runner=runner)


def hc_kill(target: str, *, runner: HcRunner | None = None) -> dict[str, Any]:
    """Terminate a terminal program via `hc kill --json`."""
    _require_routed_terminal(target)
    return _run_hc_json(["hc", "kill", "--json", target], runner=runner)


def hc_get(target: str, runner: HcRunner | None = None) -> dict[str, Any]:
    """Run `hc get <target> --json` and return the parsed JSON dictionary."""
    _require_routed_terminal(target)
    return _run_hc_json(["hc", "get", target, "--json"], runner=runner)


def hc_label(
    target: str,
    labels: dict[str, str],
    *,
    runner: HcRunner | None = None,
) -> None:
    """Set or clear labels on a terminal via `hc label <target> k=v...`."""
    _require_routed_terminal(target)
    pairs = [f"{k}={v}" for k, v in labels.items()]
    if not pairs:
        return
    cmd = ["hc", "label", target, *pairs]
    proc = _invoke_hc_runner(runner, cmd, input_text=None, cwd=None)
    if int(getattr(proc, "returncode", 1)) != 0:
        _raise_hc_error(proc, cmd)


def hc_read(target: str, lines: int = 45, runner: HcRunner | None = None) -> str:
    """Run `hc read --lines <lines> <target>` and return stdout text."""
    _require_routed_terminal(target)
    cmd = ["hc", "read", "--lines", str(int(lines)), target]
    proc = _invoke_hc_runner(runner, cmd, input_text=None, cwd=None)
    if int(getattr(proc, "returncode", 1)) != 0:
        _raise_hc_error(proc, cmd)
    return getattr(proc, "stdout", "") or ""


def hc_keys(
    target: str,
    keys: list[str] | tuple[str, ...],
    runner: HcRunner | None = None,
) -> tuple[bool, str]:
    """Press named keys on a terminal via `hc keys <target> <k1> <k2> ...`."""
    _require_routed_terminal(target)
    key_list = [str(k) for k in keys if str(k) != ""]
    if not key_list:
        raise ValueError("keys must be non-empty")
    cmd = ["hc", "keys", target, *key_list]
    proc = _invoke_hc_runner(runner, cmd, input_text=None, cwd=None)
    rc = int(getattr(proc, "returncode", 1))
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if rc == 0:
        return True, stdout.strip()
    parsed = _try_parse_json(stdout) or _try_parse_json(stderr)
    msg = stderr.strip() or stdout.strip() or f"hc keys failed ({rc})"
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and err.get("message"):
            msg = str(err["message"])
        elif parsed.get("detail"):
            msg = str(parsed["detail"])
    return False, msg


def _run_json_cli(cmd: list[str], label: str) -> dict[str, Any]:
    timeout = timeout_for_command(cmd)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        cmd_name = describe_command(cmd)
        detail = format_timeout_error(exc, cmd=cmd, timeout=timeout)
        log_subprocess_timeout(_LOG, cmd_name, timeout, detail)
        raise HubError(504, detail, payload={"error": "timeout", "command": cmd_name, "timeout_sec": timeout}) from exc
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"{label} failed ({proc.returncode})")
    return json.loads(proc.stdout or "{}")


def default_json_hc_runner(args: list[str]) -> dict[str, Any]:
    """Run ``hc <args>`` and parse stdout as JSON, translating timeouts to HubError(504)."""
    return _run_json_cli(["hc", *args], "hc")


def default_json_team_cli_runner(args: list[str]) -> dict[str, Any]:
    """Run ``team <args>`` and parse stdout as JSON, translating timeouts to HubError(504)."""
    cmd_bin = shutil.which("team")
    cmd = [cmd_bin, *args] if cmd_bin else [sys.executable, "-m", "herdr_team.cli", *args]
    return _run_json_cli(cmd, "team")


__all__ = [
    "DEFAULT_SUBPROCESS_TIMEOUT",
    "SUBPROCESS_TIMEOUTS",
    "TERMINAL_NAME_RE",
    "WINDOWS_ARGV_LIMIT",
    "_CODEX_EFFORT_KEY_RE",
    "_PI_THINKING_SUFFIX_RE",
    "HcRunner",
    "HerdrError",
    "_has_explicit_bypass_or_sandbox_arg",
    "_has_explicit_thinking_arg",
    "_has_flag",
    "_has_pi_model_thinking_suffix",
    "_toml_basic_str",
    "adapt_hc_runner_for_raw_exec",
    "build_harness_argv",
    "build_shell_command_argv",
    "clear_windows_target_cache",
    "compute_effective_permissions",
    "compute_effective_permissions_for_profile",
    "compute_effective_permissions_for_run",
    "default_hc_runner",
    "default_json_hc_runner",
    "default_json_team_cli_runner",
    "describe_command",
    "extract_pi_provider_and_model",
    "format_timeout_error",
    "hc_exec",
    "hc_exec_python_script",
    "hc_get",
    "hc_interrupt",
    "hc_keys",
    "hc_kill",
    "hc_label",
    "hc_ls",
    "hc_machine_ls",
    "hc_read",
    "hc_run",
    "hc_send",
    "hc_server_status",
    "is_windows_path",
    "is_windows_target",
    "run_target_shell_command",
    "sanitize_terminal_name",
    "strip_pi_thinking_suffix",
    "timeout_for_command",
    "validate_capability_enforcement",
]
