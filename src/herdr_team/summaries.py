"""Fleet-wide coding-agent transcript extraction and LLM summarization."""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from herdr_team import _summary_extract as _summary_extract_mod
from herdr_team import _summary_extract_common as _summary_extract_common_mod
from herdr_team._json_cache import read_cache_payload, update_json_cache
from herdr_team._summaries_llm import (
    _META_KEY,
    cached_entry_with_status,
    cached_fleet_response,
    clear_terminal_journal,
    execute_llm_with_cap,
    make_heuristic_item,
    merge_summary_cache_updates,
    normalize_journal,
    reconcile_returned_epochs,
    within_cooldown,
)
from herdr_team._summary_extract import extract_terminal_batch
from herdr_team.config import SummaryConfig, TeamConfig, effective_summary_model, resolve_summary_api_key
from herdr_team.core.time import parse_iso as _parse_iso
from herdr_team.herdr import HcRunner, HerdrError, hc_exec_python_script, hc_get, hc_ls
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    _utc_iso,
    discover_identity_context,
    is_canonical_terminal,
)
from herdr_team.prompt_parsers import jsonl as _jsonl_mod
from herdr_team.prompt_parsers.jsonl import _slice_marked_source
from herdr_team.terminals import TerminalIndex, extract_status, is_live_terminal

DEFAULT_SUMMARY_CACHE_PATH = "~/.cache/herdr-team/summaries.json"
BACKGROUND_COOLDOWN_SEC = 60.0
MAX_CALLS_PER_HOUR = 120

_IDLE_SHELLS = frozenset({"sh", "bash", "zsh", "fish", "dash", "tcsh", "ksh", "login", "tmux", "script"})
_RUNTIMES = frozenset({"node", "nodejs", "bun", "deno", "npx", "uv", "python", "python3", "env", "tsx"})
_HARNESS_ALIASES: dict[str, str] = {
    "pi": "pi",
    "pi-coding": "pi",
    "pi-coding-agent": "pi",
    "claude": "claude",
    "claude-code": "claude",
    "codex": "codex",
    "agy": "agy",
    "antigravity": "agy",
    "antigravity-cli": "agy",
    "opencode": "opencode",
}
_HARNESS_BOUNDARIES: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (k, m, re.compile(rf"(?:^|[/@]){re.escape(k)}(?:$|[/@])"))
    for k, m in sorted(_HARNESS_ALIASES.items(), key=lambda kv: -len(kv[0]))
)
_TITLE_HARNESS_RE = re.compile(r"\b(opencode|claude-code|claude|codex|antigravity|agy|pi)\b", re.IGNORECASE)


def _token_to_harness(raw: str) -> str:
    cleaned = (raw or "").strip().strip("()").lower()
    if not cleaned:
        return ""
    if (base := cleaned.lstrip("-").rsplit("/", 1)[-1]) in _HARNESS_ALIASES:
        return _HARNESS_ALIASES[base]
    return next((mapped for _, mapped, pat in _HARNESS_BOUNDARIES if pat.search(cleaned)), "")


def detect_harness(term: dict[str, Any]) -> str:
    """Detect coding-agent harness ('pi', 'claude', 'codex', 'agy', 'opencode') or ''."""
    if not isinstance(term, dict):
        return ""
    fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
    fg_name = (str(fg.get("name") or "").strip().strip("()").rsplit("/", 1)[-1]).lstrip("-").lower()
    fg_argv = [str(a) for a in (fg.get("argv") or [])] if isinstance(fg.get("argv"), list) else []
    if fg_argv:
        arg0_base = fg_argv[0].strip().strip("()").rsplit("/", 1)[-1].lstrip("-").lower()
        if hit := _token_to_harness(arg0_base):
            return hit
        if arg0_base in _RUNTIMES or fg_name in _RUNTIMES:
            for arg in fg_argv[1:]:
                if not arg.startswith("-") and (hit := _token_to_harness(arg)):
                    return hit
    if fg_name:
        if hit := _token_to_harness(fg_name):
            return hit
        if fg_name in _IDLE_SHELLS:
            return ""
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    program = term.get("program") if isinstance(term.get("program"), dict) else {}
    for candidate in (labels.get("team.harness"), term.get("agent"), program.get("key")):
        if hit := _token_to_harness(str(candidate or "")):
            return hit
    m = _TITLE_HARNESS_RE.search(str(term.get("title") or labels.get("team.title") or ""))
    return _HARNESS_ALIASES.get(m.group(1).lower(), "") if m else ""


def _make_bounded_hc_runner(hc_runner: HcRunner | None, timeout_sec: int) -> HcRunner:
    if hc_runner is not None:
        return hc_runner

    def _run(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            input=input_text,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )

    return _run


@functools.lru_cache(maxsize=1)
def _remote_extractor_script() -> str:
    preamble = (
        "from __future__ import annotations\n\n"
        "import json, os, posixpath, re, sqlite3, subprocess, sys, tempfile\n"
        "from pathlib import Path\nfrom typing import Any\n\n"
    )
    shared = _slice_marked_source(_jsonl_mod.__file__, "SESSION_DIRS")
    common = _slice_marked_source(_summary_extract_common_mod.__file__, "EXTRACTOR_COMMON")
    extractor = _slice_marked_source(_summary_extract_mod.__file__, "EXTRACTOR")
    return (
        f"{preamble}{shared}\n\n{common}\n\n{extractor}\n\n"
        "print(json.dumps(extract_terminal_batch(json.loads(sys.stdin.read()))))\n"
    )


def _run_machine_extract(
    machine: str,
    items: list[dict[str, Any]],
    *,
    max_turns: int,
    force: bool,
    hc_runner: HcRunner,
    identity_ctx: IdentityContext | None = None,
    target_addresses: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], str]:
    payload: dict[str, Any] = {"items": items, "max_turns": max_turns, "force": force}
    if target_addresses is not None:
        payload["target_addresses"] = target_addresses
    hc_on: str | None = None if machine == "local" else machine
    if identity_ctx is not None:
        try:
            hc_on = identity_ctx.route_for_machine(machine)
        except IdentityError as exc:
            return {}, f"{machine}: {exc}"
    if hc_on is None:
        try:
            return extract_terminal_batch(payload), ""
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
            return {}, f"{machine}: {exc}"
    try:
        # The extractor script is ~37k characters, past Windows' 32767-char command-line
        # limit (WinError 206), so stage it in a file on the target instead of argv.
        proc = hc_exec_python_script(
            _remote_extractor_script(),
            [],
            on=hc_on,
            input_text=json.dumps(payload),
            runner=hc_runner,
        )
    except (HerdrError, OSError, subprocess.SubprocessError) as exc:
        return {}, f"{machine}: {exc}"
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"exit code {rc}").strip()
        return {}, f"{machine}: {detail}"
    try:
        parsed = json.loads((getattr(proc, "stdout", "") or "").strip() or "{}")
    except ValueError as exc:
        return {}, f"{machine}: invalid extractor JSON ({exc})"
    if not isinstance(parsed, dict):
        return {}, f"{machine}: extractor returned non-object JSON"
    return parsed, ""


def _load_summary_cache_and_meta(
    cache_path: str | Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    path = Path(cache_path or DEFAULT_SUMMARY_CACHE_PATH).expanduser()
    _, entries = read_cache_payload(path)
    meta = dict(entries.pop(_META_KEY, {}) or {})
    return entries, meta


def load_summary_cache(cache_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Load cached fleet summaries keyed by terminal address (excluding internal metadata)."""
    entries, _ = _load_summary_cache_and_meta(cache_path)
    return entries


def save_summary_cache(entries: dict[str, dict[str, Any]], cache_path: str | Path | None = None) -> Path:
    """Lock, validate, and atomically write cached fleet summaries with 0o600 permissions."""
    dest = Path(cache_path or DEFAULT_SUMMARY_CACHE_PATH).expanduser()
    return update_json_cache(dest, entries, updated_at=_utc_iso(), prefix=".summaries-", replace_all=True)


def update_summary_cache(
    updates: dict[str, dict[str, Any]],
    *,
    evict: Iterable[str] = (),
    cache_path: str | Path | None = None,
) -> Path:
    """Lock, validate, merge ``updates`` into cached summaries, and atomically write."""
    dest = Path(cache_path or DEFAULT_SUMMARY_CACHE_PATH).expanduser()
    return update_json_cache(dest, updates, updated_at=_utc_iso(), prefix=".summaries-", evict=evict)


def _matches_machine(
    term_machine: str,
    *,
    machine_filter: str | None,
    local_only: bool,
    index: TerminalIndex,
) -> bool:
    own = index.identity_ctx.own_machine if index.identity_ctx is not None else "local"
    if local_only and term_machine != own:
        return False
    if machine_filter:
        clean_req = machine_filter.strip()
        if index.identity_ctx is not None:
            return term_machine == index.identity_ctx.normalize_machine(clean_req)
        return term_machine == ("local" if (clean_req in index.local_aliases or clean_req == "local") else clean_req)
    return True


def _term_display(term: dict[str, Any], bare_id: str, term_machine: str) -> tuple[str, str]:
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    return str(term.get("name") or labels.get("team.agent") or bare_id).strip(), str(
        term.get("where") or term_machine or "local"
    ).strip()


def _enrich_live_terminals(
    live_terms: list[dict[str, Any]],
    hc_runner: HcRunner,
    *,
    identity_ctx: IdentityContext | None = None,
) -> list[dict[str, Any]]:
    if not live_terms:
        return []

    def _fetch(term: dict[str, Any]) -> dict[str, Any]:
        if not (addr := str(term.get("address") or "").strip()):
            return term
        try:
            target = (
                identity_ctx.route_for_terminal(addr)
                if identity_ctx is not None and is_canonical_terminal(addr)
                else addr
            )
            detail = hc_get(target, runner=hc_runner)
            if not isinstance(detail, dict):
                return term
            merged = {**term, **detail}
            merged["address"] = addr
            if term.get("machine"):
                merged["machine"] = term["machine"]
            return merged
        except (IdentityError, HerdrError, OSError, subprocess.SubprocessError):
            return term

    with ThreadPoolExecutor(max_workers=12) as pool:
        return list(pool.map(_fetch, live_terms))


def _build_fleet_payload(
    items: list[dict[str, Any]],
    *,
    cached_only: bool,
    llm_configured: bool,
    model: str,
    background_journal: bool = False,
    throttled: bool = False,
    error: str = "",
) -> dict[str, Any]:
    norm_items = [
        {
            **it,
            "journal": normalize_journal(it.get("journal")),
            "journal_updated_at": str(it.get("journal_updated_at") or ""),
        }
        for it in items
    ]
    llm_errs = [str(it["llm_error"]) for it in norm_items if it.get("llm_error")]
    return {
        "items": norm_items,
        "count": len(norm_items),
        "cached_only": cached_only,
        "llm_configured": llm_configured,
        "llm_model": model if llm_configured else "",
        "background_journal": bool(background_journal),
        "throttled": bool(throttled),
        "summarized_count": 0 if cached_only else sum(1 for it in norm_items if not it.get("cached")),
        "cached_count": len(norm_items) if cached_only else sum(1 for it in norm_items if it.get("cached")),
        "error": error,
        "llm_error": llm_errs[0] if llm_errs else "",
        "updated_at": _utc_iso(),
    }


def _filter_live_terminals(
    all_live: list[dict[str, Any]],
    *,
    index: TerminalIndex,
    id_ctx: IdentityContext,
    machine: str | None,
    local_only: bool,
    terminal: str | None,
) -> list[tuple[dict[str, Any], str]]:
    clean_terminal = (terminal or "").strip()
    pool = all_live
    if clean_terminal:
        matched = index.match(clean_terminal, live_only=True)
        pool = [matched] if matched is not None else []
    return [
        (t, str(t.get("machine") or id_ctx.own_machine))
        for t in pool
        if _matches_machine(
            str(t.get("machine") or id_ctx.own_machine), machine_filter=machine, local_only=local_only, index=index
        )
    ]


def _build_extract_requests(
    enriched: list[dict[str, Any]],
    filtered: list[tuple[dict[str, Any], str]],
    *,
    peer_terminals: list[tuple[dict[str, Any], str]] = (),
    cache: dict[str, dict[str, Any]],
    force: bool,
    llm_configured: bool,
    eff_model: str,
    max_turns: int,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]], set[str], dict[str, list[str]]]:
    by_machine: dict[str, list[dict[str, Any]]] = {}
    meta_by_addr: dict[str, dict[str, Any]] = {}
    idle_shell_addrs: set[str] = set()
    target_addrs_by_machine: dict[str, list[str]] = {}
    peer_machines: set[str] = set()
    expected_mode = "llm" if llm_configured else "heuristic"
    all_entries = [(term, t_mach, True) for term, (_, t_mach) in zip(enriched, filtered, strict=True)] + [
        (p_term, p_mach, False) for p_term, p_mach in peer_terminals
    ]
    for term, t_mach, is_target in all_entries:
        if not is_target and t_mach not in by_machine:
            continue
        addr = str(term.get("address") or "").strip()
        if not (harness := detect_harness(term)):
            if is_target:
                idle_shell_addrs.add(addr)
            continue
        bare_id = addr.split("/", 1)[1] if "/" in addr else addr
        fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
        fg_argv = [str(a) for a in (fg.get("argv") or [])] if isinstance(fg.get("argv"), list) else []
        cwds = list(
            dict.fromkeys(c for c in (str(fg.get("cwd") or "").strip(), str(term.get("cwd") or "").strip()) if c)
        )
        cwd_primary = cwds[0] if cwds else ""
        pid = int(term["pid"]) if isinstance(term.get("pid"), int) and not isinstance(term.get("pid"), bool) else 0
        fg_pid = int(fg["pid"]) if isinstance(fg.get("pid"), int) and not isinstance(fg.get("pid"), bool) else 0
        status_str, _, report_msg = extract_status(term)
        status_obj = term.get("status") if isinstance(term.get("status"), dict) else {}
        status_msg = str(status_obj.get("msg") or report_msg or "").strip()
        cached_sig = cached_sid = ""
        if is_target and not force and (ce := cache.get(addr)):
            stale = (
                ce.get("mode") != expected_mode
                or (llm_configured and ce.get("model") != eff_model)
                or ce.get("max_turns") != max_turns
                or ce.get("harness") != harness
                or ce.get("cwd") != cwd_primary
                or (bool(ce.get("fg_pid")) and bool(fg_pid) and ce.get("fg_pid") != fg_pid)
                or (bool(ce.get("pid")) and bool(pid) and ce.get("pid") != pid)
            )
            if not stale:
                cached_sig, cached_sid = str(ce.get("sig") or ""), str(ce.get("session_id") or "")
        peer_dict: dict[str, Any] = {"address": addr, "bare_id": bare_id, "harness": harness, "pid": pid}
        peer_dict.update(fg_pid=fg_pid, fg_argv=fg_argv, cwd=cwd_primary, cwds=cwds, status=status_str)
        peer_dict.update(status_msg=status_msg, cached_sig=cached_sig, cached_session_id=cached_sid)
        by_machine.setdefault(t_mach, []).append(peer_dict)
        if is_target:
            name, where = _term_display(term, bare_id, t_mach)
            target_addrs_by_machine.setdefault(t_mach, []).append(addr)
            m_dict: dict[str, Any] = {"address": addr, "name": name, "where": where, "machine": t_mach}
            m_dict.update(harness=harness, status=status_str, status_msg=status_msg, cwd=cwd_primary)
            m_dict.update(pid=pid, fg_pid=fg_pid)
            meta_by_addr[addr] = m_dict
        else:
            peer_machines.add(t_mach)
    scoped_targets = {m: target_addrs_by_machine[m] for m in peer_machines if m in target_addrs_by_machine}
    return by_machine, meta_by_addr, idle_shell_addrs, scoped_targets


def _cached_ownership_matches(cached_entry: dict[str, Any], meta: dict[str, Any]) -> bool:
    for key, jkey in (("pid", "journal_pid"), ("fg_pid", "journal_fg_pid")):
        prev_i, cur_i = int(cached_entry.get(jkey) or cached_entry.get(key) or 0), int(meta.get(key) or 0)
        if prev_i and cur_i and prev_i != cur_i:
            return False
    for key in ("harness", "cwd"):
        prev_s, cur_s = str(cached_entry.get(key) or ""), str(meta.get(key) or "")
        if prev_s and cur_s and prev_s != cur_s:
            return False
    return True


def _build_journal_ctx(
    cached_entry: dict[str, Any],
    meta: dict[str, Any],
    *,
    sid: str,
    s_verified: bool,
    start_epoch: int = 0,
) -> tuple[dict[str, Any], bool]:
    prev_j_sid = str(cached_entry.get("journal_session_id") or cached_entry.get("session_id") or "")
    cur_pid, cur_fg_pid = int(meta.get("pid") or 0), int(meta.get("fg_pid") or 0)
    ownership_reset = (not _cached_ownership_matches(cached_entry, meta)) or bool(
        prev_j_sid and sid and sid != prev_j_sid
    )
    if ownership_reset:
        jctx: dict[str, Any] = {
            "journal": [],
            "journal_updated_at": "",
            "journal_sig": "",
            "journal_session_id": sid if (sid and s_verified) else "",
            "journal_pid": cur_pid,
            "journal_fg_pid": cur_fg_pid,
        }
    else:
        jctx = {
            "journal": normalize_journal(cached_entry.get("journal")),
            "journal_updated_at": str(cached_entry.get("journal_updated_at") or ""),
            "journal_sig": str(
                cached_entry.get("journal_sig")
                or (cached_entry.get("sig") if cached_entry.get("mode") == "llm" else "")
                or ""
            ),
            "journal_session_id": sid if (sid and s_verified) else prev_j_sid,
            "journal_pid": cur_pid or int(cached_entry.get("journal_pid") or cached_entry.get("pid") or 0),
            "journal_fg_pid": cur_fg_pid or int(cached_entry.get("journal_fg_pid") or cached_entry.get("fg_pid") or 0),
        }
    jctx["journal_epoch"] = max(int(cached_entry.get("journal_epoch") or 0), start_epoch)
    jctx["journal_cleared_at"] = str(cached_entry.get("journal_cleared_at") or "")
    jctx["ownership_reset"] = ownership_reset
    return jctx, ownership_reset


def _collect_extracted_items(
    by_machine: dict[str, list[dict[str, Any]]],
    meta_by_addr: dict[str, dict[str, Any]],
    *,
    scoped_targets: dict[str, list[str]] | None = None,
    cache: dict[str, dict[str, Any]],
    start_epochs: dict[str, int],
    summary_cfg: SummaryConfig,
    force: bool,
    background: bool,
    llm_configured: bool,
    eff_hc: HcRunner,
    id_ctx: IdentityContext,
    now_iso: str,
    now_ts: float,
) -> tuple[Any, ...]:
    extracted_by_addr: dict[str, dict[str, Any]] = {}
    machine_errors: dict[str, str] = {}
    if by_machine:
        with ThreadPoolExecutor(max_workers=min(8, len(by_machine))) as pool:
            futs = {
                m: pool.submit(
                    _run_machine_extract,
                    m,
                    items,
                    max_turns=summary_cfg.max_turns,
                    force=force,
                    hc_runner=eff_hc,
                    identity_ctx=id_ctx,
                    target_addresses=(scoped_targets or {}).get(m),
                )
                for m, items in by_machine.items()
            }
            for m, fut in futs.items():
                ext_map, err = fut.result()
                extracted_by_addr.update(ext_map)
                if err:
                    machine_errors[m] = err

    need_llm: list[tuple[str, str, dict[str, str], str, bool]] = []
    journal_ctx_by_addr: dict[str, dict[str, Any]] = {}
    items_out: dict[str, dict[str, Any]] = {}
    status_updated_addrs: set[str] = set()
    failed_uncached: set[str] = set()
    for addr, meta in meta_by_addr.items():
        raw_ep = start_epochs.get(addr, 0)
        start_ep = raw_ep if isinstance(raw_ep, int) and not isinstance(raw_ep, bool) else 0
        if m_err := machine_errors.get(meta["machine"]):
            if addr in cache and _cached_ownership_matches(cache[addr], meta):
                items_out[addr], _ = cached_entry_with_status(cache[addr], meta, extra={"error": m_err})
            else:
                failed_uncached.add(addr)
                empty_jctx, _ = _build_journal_ctx({}, meta, sid="", s_verified=False, start_epoch=start_ep)
                err_kw = {"sig": "", "sid": "", "s_verified": False, "max_turns": summary_cfg.max_turns}
                items_out[addr] = make_heuristic_item(
                    meta,
                    task="(unavailable)",
                    done="Remote extraction failed",
                    now="Host unreachable",
                    jctx=empty_jctx,
                    now_iso=now_iso,
                    error=m_err,
                    **err_kw,
                )
            continue
        ext = extracted_by_addr.get(addr) or {}
        if ext.get("unchanged") and addr in cache:
            items_out[addr], st_changed = cached_entry_with_status(cache[addr], meta)
            if st_changed:
                status_updated_addrs.add(addr)
            continue
        sig, transcript = str(ext.get("sig") or ""), str(ext.get("transcript") or "")
        sid, s_verified = str(ext.get("session_id") or ""), bool(ext.get("session_verified"))
        cached_entry = cache.get(addr) or {}
        jctx, ownership_reset = _build_journal_ctx(
            cached_entry, meta, sid=sid, s_verified=s_verified, start_epoch=start_ep
        )
        journal_ctx_by_addr[addr] = jctx
        heuristic = (
            ext.get("heuristic")
            if isinstance(ext.get("heuristic"), dict)
            else {"task": "(no transcript yet)", "done": "Session started", "now": "Active session"}
        )
        bg_disabled = background and not summary_cfg.background_journal
        bg_unverified = background and not s_verified
        can_llm = llm_configured and bool(transcript.strip()) and not bg_disabled and not bg_unverified
        in_cooldown = (
            can_llm
            and background
            and not force
            and not ownership_reset
            and addr in cache
            and within_cooldown(cached_entry, now_ts, BACKGROUND_COOLDOWN_SEC)
        )
        if can_llm and not in_cooldown:
            need_llm.append((addr, transcript, heuristic, sid, s_verified))
        elif in_cooldown or (bg_disabled and addr in cache and not ownership_reset):
            items_out[addr], st_changed = cached_entry_with_status(
                cached_entry, meta, journal=jctx["journal"], journal_updated_at=jctx["journal_updated_at"]
            )
            if st_changed:
                status_updated_addrs.add(addr)
        else:
            hk = {"sig": sig, "sid": sid, "s_verified": s_verified, "max_turns": summary_cfg.max_turns}
            items_out[addr] = make_heuristic_item(
                meta,
                task=heuristic.get("task", ""),
                done=heuristic.get("done", ""),
                now=heuristic.get("now", ""),
                jctx=jctx,
                now_iso=now_iso,
                **hk,
            )
    return (
        extracted_by_addr,
        items_out,
        need_llm,
        journal_ctx_by_addr,
        status_updated_addrs,
        failed_uncached,
        machine_errors,
    )


def _discover_filtered_terminals(
    eff_hc: HcRunner,
    summary_cfg: SummaryConfig,
    identity_ctx: IdentityContext | None,
    *,
    machine: str | None,
    local_only: bool,
    terminal: str | None,
) -> tuple[Any, ...]:
    id_ctx = identity_ctx or discover_identity_context(hc_runner=eff_hc)
    try:
        snap = id_ctx.enrich_snapshot(hc_ls(all_terminals=True, runner=eff_hc))
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"hc ls timed out after {summary_cfg.timeout_sec}s", kind="timeout") from exc
    index = TerminalIndex.from_snapshot(snap, identity_ctx=id_ctx)
    all_live = [
        t
        for t in (snap.get("terminals") or [])
        if isinstance(t, dict) and is_live_terminal(t) and str(t.get("address") or "").strip()
    ]
    live_addrs = {str(t["address"]).strip() for t in all_live}
    filtered = _filter_live_terminals(
        all_live, index=index, id_ctx=id_ctx, machine=machine, local_only=local_only, terminal=terminal
    )
    enriched = _enrich_live_terminals([t for t, _ in filtered], eff_hc, identity_ctx=id_ctx)
    target_addrs = {str(t.get("address") or "").strip() for t, _ in filtered}
    cwd_machines = {
        t_mach
        for term, (_, t_mach) in zip(enriched, filtered, strict=True)
        if detect_harness(term) in ("pi", "claude", "codex", "opencode")
        and (
            str((term.get("foreground") if isinstance(term.get("foreground"), dict) else {}).get("cwd") or "").strip()
            or str(term.get("cwd") or "").strip()
        )
    }
    peer_raw = (
        [
            t
            for t in all_live
            if str(t.get("machine") or id_ctx.own_machine) in cwd_machines
            and str(t["address"]).strip() not in target_addrs
        ]
        if cwd_machines
        else []
    )
    peers = [
        (t, str(t.get("machine") or id_ctx.own_machine))
        for t in _enrich_live_terminals(peer_raw, eff_hc, identity_ctx=id_ctx)
    ]
    return id_ctx, live_addrs, filtered, enriched, peers


def summarize_fleet(
    cfg: TeamConfig,
    *,
    cached_only: bool = False,
    force: bool = False,
    background: bool = False,
    clear_journal: bool = False,
    machine: str | None = None,
    local_only: bool = False,
    terminal: str | None = None,
    no_llm: bool = False,
    hc_runner: HcRunner | None = None,
    http_client: httpx.Client | None = None,
    cache_path: str | Path | None = None,
    auth_json_path: Path | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Extract live coding-agent transcripts across machines and summarize them."""
    summary_cfg = cfg.summary
    eff_model = effective_summary_model(cfg)
    eff_hc = _make_bounded_hc_runner(hc_runner, summary_cfg.timeout_sec)
    api_key, _ = resolve_summary_api_key(summary_cfg, auth_json_path=auth_json_path)
    llm_configured = (not no_llm) and summary_cfg.enabled and bool(summary_cfg.api_url.strip()) and bool(api_key)
    bg_enabled = bool(summary_cfg.background_journal and llm_configured)
    cache, cache_meta = _load_summary_cache_and_meta(cache_path)
    if not (isinstance(raw_eps := cache_meta.get("journal_epochs"), dict)):
        raw_eps = {}
    start_epochs = raw_eps

    if clear_journal:
        return clear_terminal_journal(
            cache,
            terminal=terminal,
            llm_configured=llm_configured,
            eff_model=eff_model,
            background_journal=bg_enabled,
            eff_hc=eff_hc,
            identity_ctx=identity_ctx,
            cache_path=cache_path,
            default_cache_path=DEFAULT_SUMMARY_CACHE_PATH,
            build_payload=_build_fleet_payload,
            now_iso=_utc_iso(),
        )
    if cached_only:
        return cached_fleet_response(
            cache,
            machine=machine,
            local_only=local_only,
            terminal=terminal,
            llm_configured=llm_configured,
            model=eff_model,
            background_journal=bg_enabled,
            hc_runner=eff_hc,
            identity_ctx=identity_ctx,
            matches_machine=_matches_machine,
            term_display=_term_display,
            build_payload=_build_fleet_payload,
            start_epochs=start_epochs,
            cache_path=cache_path,
            default_cache_path=DEFAULT_SUMMARY_CACHE_PATH,
        )

    id_ctx, live_addrs, filtered, enriched, peers = _discover_filtered_terminals(
        eff_hc, summary_cfg, identity_ctx, machine=machine, local_only=local_only, terminal=terminal
    )
    by_machine, meta_by_addr, idle_shell_addrs, scoped_targets = _build_extract_requests(
        enriched,
        filtered,
        peer_terminals=peers,
        cache=cache,
        force=force,
        llm_configured=llm_configured,
        eff_model=eff_model,
        max_turns=summary_cfg.max_turns,
    )
    now_iso = _utc_iso()
    now_ts = _parse_iso(now_iso).timestamp()
    (
        extracted_by_addr,
        items_out,
        need_llm,
        journal_ctx_by_addr,
        status_updated_addrs,
        failed_uncached,
        machine_errors,
    ) = _collect_extracted_items(
        by_machine,
        meta_by_addr,
        scoped_targets=scoped_targets,
        cache=cache,
        start_epochs=start_epochs,
        summary_cfg=summary_cfg,
        force=force,
        background=background,
        llm_configured=llm_configured,
        eff_hc=eff_hc,
        id_ctx=id_ctx,
        now_iso=now_iso,
        now_ts=now_ts,
    )

    throttled = False
    if need_llm:
        llm_out, throttled = execute_llm_with_cap(
            need_llm,
            cache=cache,
            meta_by_addr=meta_by_addr,
            extracted_by_addr=extracted_by_addr,
            journal_ctx_by_addr=journal_ctx_by_addr,
            summary_cfg=summary_cfg,
            api_key=api_key,
            eff_model=eff_model,
            background=background,
            now_iso=now_iso,
            now_ts=now_ts,
            http_client=http_client,
            cache_path=cache_path,
            default_cache_path=DEFAULT_SUMMARY_CACHE_PATH,
            max_calls_per_hour=MAX_CALLS_PER_HOUR,
        )
        items_out.update(llm_out)

    updates = {
        addr: dict(entry)
        for addr, entry in items_out.items()
        if (addr not in failed_uncached and not entry.get("cached")) or addr in status_updated_addrs
    }
    evict_addrs = (
        {addr for addr in cache if addr not in live_addrs} | idle_shell_addrs
        if not machine and not local_only and not (terminal or "").strip()
        else set()
    )
    dest = Path(cache_path or DEFAULT_SUMMARY_CACHE_PATH).expanduser()
    merged, current_epochs = merge_summary_cache_updates(dest, updates, evict=evict_addrs, now_iso=_utc_iso())
    reconcile_returned_epochs(items_out, merged, current_epochs, start_epochs)
    ordered = [items_out[addr] for addr in sorted(items_out)]
    return _build_fleet_payload(
        ordered,
        cached_only=False,
        llm_configured=llm_configured,
        model=eff_model,
        background_journal=bg_enabled,
        throttled=throttled,
        error="; ".join(machine_errors[m] for m in sorted(machine_errors)),
    )
