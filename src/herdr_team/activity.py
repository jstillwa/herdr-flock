"""Cross-harness activity detection (OS process descendants, Pi subagents, Claude JSONL)."""

from __future__ import annotations

import re
import subprocess
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from herdr_team._activity_subagents import (
    _cwds_match,
    _default_tmp_roots,
    _match_pi_subagents,
    _norm_cwd,
    _parse_claude_jsonl_tail,
    _parse_timestamp_sec,
    _realpath_key,
    _resolve_claude_session_file,
    _scan_claude_dir_files,
    _scan_pi_subagent_runs,
    detect_claude_open_subagents,
    detect_pi_subagents,
)
from herdr_team.identity import _utc_iso, is_canonical_machine

_IDLE_SHELLS = frozenset({"sh", "bash", "zsh", "fish", "dash", "login", "tmux", "script"})
_AGENT_CLIS = frozenset({"claude", "codex", "pi", "agy", "gemini"})
_BG_JOB_CMDS = frozenset(
    {
        "pytest",
        "cargo",
        "npm",
        "pnpm",
        "yarn",
        "uv",
        "python",
        "python3",
        "make",
        "go",
        "docker",
        "playwright",
        "node",
        "rustc",
        "gcc",
        "clang",
        "git",
        "rsync",
        "curl",
    }
)
_DAEMON_SUBSTRINGS = (
    "language-server",
    "pyright",
    "typescript-language-server",
    "rust-analyzer",
    "esbuild",
)
_MCP_LSP_RE = re.compile(r"(?:^|[/\s_.-])(?:mcp|lsp)(?:$|[/\s_.-])")
_TAIL_FOLLOW_RE = re.compile(r"(?:^|\s)-[a-zA-Z]*[fF]")
_CLAUDE_SUBAGENT_TOOLS = frozenset({"Agent", "Task", "TaskExecute"})
_MAX_CLAUDE_TAIL_BYTES = 65536
_PI_MAX_AGE_SEC = 1200


def _basename_lower(raw: str) -> str:
    cleaned = (raw or "").strip().strip("()")
    if not cleaned:
        return ""
    if cleaned.startswith("-") and "/" not in cleaned:
        cleaned = cleaned.lstrip("-")
    name = cleaned.rsplit("/", 1)[-1].strip().lstrip("-").lower()
    return name


def _resolve_proc_name(comm: str, args: str) -> str:
    comm_str = (comm or "").strip()
    args_str = (args or "").strip()
    arg0 = args_str.split(None, 1)[0] if args_str else ""
    comm_base = _basename_lower(comm_str)
    arg0_base = _basename_lower(arg0)
    # macOS `ps -eo comm=` truncates full executable paths at 16 chars (e.g. "/Users/name/").
    if arg0_base and (comm_str.endswith("/") or comm_str.startswith("/") or len(comm_str) >= 15 or not comm_base):
        return arg0_base
    return comm_base or arg0_base


def _is_daemon(proc_name: str, args_low: str) -> bool:
    if proc_name == "ps":
        return True
    if any(tok in proc_name or tok in args_low for tok in _DAEMON_SUBSTRINGS):
        return True
    if proc_name == "tail" and _TAIL_FOLLOW_RE.search(args_low):
        return True
    if "tail -f" in args_low:
        return True
    if "mcp" in proc_name or "lsp" in proc_name:
        return True
    return bool(_MCP_LSP_RE.search(args_low))


def _is_bg_job_cmd(proc_name: str) -> bool:
    if proc_name in _BG_JOB_CMDS:
        return True
    return bool(proc_name.startswith("python") and proc_name[6:].replace(".", "").isdigit())


def _parse_ps_table(
    ps_stdout: str,
) -> tuple[dict[int, list[tuple[int, str, str]]], dict[int, tuple[str, str]]]:
    tree: dict[int, list[tuple[int, str, str]]] = {}
    by_pid: dict[int, tuple[str, str]] = {}
    for raw_line in (ps_stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        comm = parts[2]
        args = parts[3] if len(parts) > 3 else comm
        tree.setdefault(ppid, []).append((pid, comm, args))
        by_pid[pid] = (comm, args)
    return tree, by_pid


def classify_descendants(
    root_pid: int,
    tree: dict[int, list[tuple[int, str, str]]],
) -> dict[str, Any]:
    """Classify all descendant processes of root_pid into subagents and background jobs."""
    if not isinstance(root_pid, int) or root_pid <= 0 or not isinstance(tree, dict):
        return {"subagents": 0, "bg_jobs": 0, "processes": []}

    visited: set[int] = {root_pid}
    queue: deque[tuple[int, str, str]] = deque(tree.get(root_pid) or [])
    subagents = 0
    bg_jobs = 0
    processes: list[str] = []
    seen_names: set[str] = set()

    def _add_proc_name(label: str) -> None:
        clean = (label or "").strip()
        if clean and clean not in seen_names and len(processes) < 4:
            seen_names.add(clean)
            processes.append(clean)

    while queue:
        pid, comm, args = queue.popleft()
        if pid in visited:
            continue
        visited.add(pid)
        for child in tree.get(pid) or []:
            if child[0] not in visited:
                queue.append(child)

        proc_name = _resolve_proc_name(comm, args)
        args_low = (args or "").lower()

        if not proc_name or proc_name in _IDLE_SHELLS:
            continue
        if _is_daemon(proc_name, args_low):
            continue

        if proc_name in _AGENT_CLIS or "pi-subagents" in args_low or "subagent" in args_low:
            subagents += 1
            label = "pi-subagents" if "pi-subagents" in args_low else proc_name
            _add_proc_name(label)
            continue

        if _is_bg_job_cmd(proc_name):
            bg_jobs += 1
            _add_proc_name(proc_name)

    return {
        "subagents": subagents,
        "bg_jobs": bg_jobs,
        "processes": processes,
    }


def _default_ps_runner() -> str:
    proc = subprocess.run(
        ["ps", "-eo", "pid=,ppid=,comm=,args="],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=3.0,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def _unwrap_shell_to_primary_agent(
    root_pid: int,
    harness: str,
    tree: dict[int, list[tuple[int, str, str]]],
    by_pid: dict[int, tuple[str, str]],
) -> int:
    info = by_pid.get(root_pid)
    if not info:
        return root_pid
    root_name = _resolve_proc_name(info[0], info[1])
    if root_name not in _IDLE_SHELLS:
        return root_pid

    expected_cli = ""
    if "claude" in harness:
        expected_cli = "claude"
    elif "codex" in harness:
        expected_cli = "codex"
    elif harness == "pi" or "pi-coding" in harness:
        expected_cli = "pi"
    elif "agy" in harness or "antigravity" in harness:
        expected_cli = "agy"
    elif "gemini" in harness:
        expected_cli = "gemini"

    agent_children: list[tuple[int, str]] = []
    for child_pid, child_comm, child_args in tree.get(root_pid) or []:
        child_name = _resolve_proc_name(child_comm, child_args)
        if child_name in _AGENT_CLIS:
            agent_children.append((child_pid, child_name))

    if expected_cli:
        matching = [cpid for cpid, cname in agent_children if cname == expected_cli]
        if len(matching) == 1:
            return matching[0]
    elif len(agent_children) == 1:
        return agent_children[0][0]
    return root_pid


def probe_terminals_activity(
    terminals: list[dict[str, Any]],
    *,
    local_machine: str = "local",
    canonical_keys_only: bool = False,
    ps_runner: Callable[[], str] | None = None,
    tmp_roots: list[Path] | None = None,
    claude_projects_dir: Path | None = None,
    claude_sessions_dir: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Probe OS descendants and harness-native subagent signals for live local terminals."""
    results: dict[str, dict[str, Any]] = {}
    if not isinstance(terminals, list) or not terminals:
        return results

    ps_stdout = ""
    try:
        runner = ps_runner or _default_ps_runner
        ps_stdout = runner() or ""
    except Exception:
        ps_stdout = ""

    tree, by_pid = _parse_ps_table(ps_stdout)
    checked_at = _utc_iso()
    clean_machine = (local_machine or "local").strip() or "local"
    strict_keys = canonical_keys_only or is_canonical_machine(clean_machine)
    pi_scanned_runs: list[dict[str, str]] | None = None
    claude_dir_cache: dict[str, list[tuple[float, Path]]] = {}
    claude_file_cache: dict[str, dict[str, Any]] = {}
    claude_root = (
        Path(claude_projects_dir) if claude_projects_dir is not None else Path("~/.claude/projects").expanduser()
    )
    claude_sess_root = (
        Path(claude_sessions_dir) if claude_sessions_dir is not None else Path("~/.claude/sessions").expanduser()
    )
    claude_root_ok = False
    try:
        claude_root_ok = claude_root.is_dir()
    except OSError:
        claude_root_ok = False
    eff_now = float(now_ts) if now_ts is not None else time.time()

    prepared: list[dict[str, Any]] = []
    verified_claude: dict[str, Path] = {}
    claimed_claude: set[str] = set()
    unverified_claude_cwds: dict[str, int] = {}

    for term in terminals:
        if not isinstance(term, dict):
            continue
        addr = str(term.get("address") or "").strip()
        if not addr:
            continue

        state = str(term.get("state") or "").strip().lower()
        if state and state != "live":
            continue
        if str(term.get("status") or "").strip().lower() == "exited":
            continue

        term_machine = str(term.get("machine") or "").strip()
        if strict_keys:
            if term_machine and term_machine != clean_machine:
                continue
            if "/" not in addr:
                continue
            prefix, bare = addr.split("/", 1)
            if prefix != clean_machine:
                continue
        elif "/" in addr:
            prefix, bare = addr.split("/", 1)
            if prefix not in ("local", clean_machine):
                continue
        else:
            bare = addr

        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        program = term.get("program") if isinstance(term.get("program"), dict) else {}
        harness = str(term.get("agent") or program.get("key") or labels.get("team.harness") or "").strip().lower()

        fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
        cwd = str(fg.get("cwd") or term.get("cwd") or "").strip()

        raw_fg_pid = fg.get("pid")
        raw_term_pid = term.get("pid")
        pids: list[int] = []
        for rp in (raw_fg_pid, raw_term_pid):
            try:
                ival = int(rp) if rp is not None else 0
            except (TypeError, ValueError):
                ival = 0
            if ival > 0 and ival not in pids:
                pids.append(ival)

        raw_pid = raw_fg_pid if raw_fg_pid is not None else raw_term_pid
        try:
            root_pid = int(raw_pid) if raw_pid is not None else 0
        except (TypeError, ValueError):
            root_pid = 0

        effective_pid = root_pid
        eff_harness = harness
        if root_pid > 0 and tree:
            try:
                effective_pid = (
                    root_pid
                    if raw_fg_pid is not None
                    else _unwrap_shell_to_primary_agent(root_pid, harness, tree, by_pid)
                )
                if effective_pid != root_pid and effective_pid not in pids:
                    pids.insert(0, effective_pid)
                if eff_harness in ("", "sh", "bash", "zsh", "fish", "node") and (info := by_pid.get(effective_pid)):
                    resolved_cli = _resolve_proc_name(info[0], info[1])
                    if resolved_cli in _AGENT_CLIS:
                        eff_harness = resolved_cli
            except (TypeError, ValueError, KeyError, IndexError):
                effective_pid = root_pid

        claude_eligible = bool(cwd and ("claude" in eff_harness or eff_harness in ("", "sh", "bash", "zsh", "fish")))
        if claude_eligible and claude_root_ok:
            try:
                vpath = _resolve_claude_session_file(
                    pids,
                    cwd,
                    claude_root,
                    claude_sess_root,
                    max_age_sec=1200,
                    now=eff_now,
                )
            except Exception:
                vpath = None
            if vpath is not None:
                verified_claude[addr] = vpath
                claimed_claude.add(_realpath_key(vpath))
            else:
                for nc in set(_norm_cwd(cwd)):
                    unverified_claude_cwds[nc] = unverified_claude_cwds.get(nc, 0) + 1

        prepared.append(
            {
                "addr": addr,
                "bare": bare,
                "eff_harness": eff_harness,
                "cwd": cwd,
                "effective_pid": effective_pid,
                "claude_eligible": claude_eligible,
            }
        )

    for info in prepared:
        addr = info["addr"]
        bare = info["bare"]
        eff_harness = info["eff_harness"]
        cwd = info["cwd"]
        effective_pid = info["effective_pid"]

        os_res: dict[str, Any] = {"subagents": 0, "bg_jobs": 0, "processes": []}
        if effective_pid > 0 and tree:
            try:
                os_res = classify_descendants(effective_pid, tree)
            except Exception:
                os_res = {"subagents": 0, "bg_jobs": 0, "processes": []}

        pi_res: dict[str, Any] = {"subagents": 0, "summary": ""}
        if cwd and (
            eff_harness == "pi"
            or "pi-coding" in eff_harness
            or eff_harness in ("", "sh", "bash", "zsh", "fish", "node")
        ):
            if pi_scanned_runs is None:
                try:
                    pi_scanned_runs = _scan_pi_subagent_runs(tmp_roots=tmp_roots, now_ts=now_ts)
                except Exception:
                    pi_scanned_runs = []
            try:
                pi_res = _match_pi_subagents(cwd, pi_scanned_runs)
            except Exception:
                pi_res = {"subagents": 0, "summary": ""}

        claude_res: dict[str, Any] = {"subagents": 0, "bg_jobs": 0, "summary": ""}
        if info["claude_eligible"] and claude_root_ok:
            target_file: Path | None = verified_claude.get(addr)
            if target_file is None:
                norm_set = set(_norm_cwd(cwd))
                if norm_set and all(unverified_claude_cwds.get(nc, 0) <= 1 for nc in norm_set):
                    try:
                        recent_files = _scan_claude_dir_files(
                            cwd,
                            claude_root,
                            max_age_sec=1200,
                            now=eff_now,
                            dir_cache=claude_dir_cache,
                        )
                        if recent_files:
                            cand = recent_files[0][1]
                            if _realpath_key(cand) not in claimed_claude:
                                target_file = cand
                    except Exception:
                        target_file = None
            if target_file is not None:
                fkey = _realpath_key(target_file)
                if fkey not in claude_file_cache:
                    try:
                        claude_file_cache[fkey] = _parse_claude_jsonl_tail(target_file)
                    except Exception:
                        claude_file_cache[fkey] = {"subagents": 0, "bg_jobs": 0, "summary": ""}
                claude_res = claude_file_cache[fkey]

        harness_subagents = int(pi_res.get("subagents") or 0) + int(claude_res.get("subagents") or 0)
        os_subagents = int(os_res.get("subagents") or 0)
        subagents = max(os_subagents, harness_subagents)

        os_bg_jobs = int(os_res.get("bg_jobs") or 0)
        claude_bg_jobs = int(claude_res.get("bg_jobs") or 0)
        bg_jobs = max(os_bg_jobs, claude_bg_jobs)

        sources: list[str] = []
        if os_subagents > 0 or os_bg_jobs > 0:
            sources.append("os_ps")
        if int(pi_res.get("subagents") or 0) > 0:
            sources.append("pi_subagents")
        if int(claude_res.get("subagents") or 0) > 0 or claude_bg_jobs > 0:
            sources.append("claude_jsonl")

        summary_parts: list[str] = []
        for s in (pi_res.get("summary"), claude_res.get("summary")):
            if s:
                summary_parts.append(str(s))
        if os_res.get("processes"):
            proc_txt = ", ".join(str(p) for p in os_res["processes"])
            if proc_txt:
                summary_parts.append(f"procs: {proc_txt}")

        entry = {
            "subagents": subagents,
            "bg_jobs": bg_jobs,
            "summary": "; ".join(summary_parts),
            "sources": sources,
            "checked_at": checked_at,
        }
        if strict_keys:
            results[f"{clean_machine}/{bare}"] = entry
        else:
            results[bare] = entry
            if addr != bare:
                results[addr] = dict(entry)
            if clean_machine != "local":
                results[f"{clean_machine}/{bare}"] = dict(entry)

    return results


__all__ = [
    "_cwds_match",
    "_default_tmp_roots",
    "_match_pi_subagents",
    "_norm_cwd",
    "_parse_claude_jsonl_tail",
    "_parse_timestamp_sec",
    "_realpath_key",
    "_resolve_claude_session_file",
    "_scan_claude_dir_files",
    "_scan_pi_subagent_runs",
    "classify_descendants",
    "detect_claude_open_subagents",
    "detect_pi_subagents",
    "probe_terminals_activity",
]
