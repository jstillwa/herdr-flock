"""Harness-aware model discovery with bounded timeouts and 0o600 disk cache."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from herdr_team._json_cache import read_cache_payload, update_json_cache
from herdr_team.agents import VALID_HARNESSES, VALID_THINKING_LEVELS
from herdr_team.herdr import (
    HcRunner,
    HerdrError,
    extract_pi_provider_and_model,
    hc_exec,
    strip_pi_thinking_suffix,
)
from herdr_team.identity import _utc_iso

DEFAULT_MODELS_CACHE_PATH = "~/.cache/herdr-team/models.json"
DEFAULT_MODELS_TTL_SEC = 600
DISCOVERY_TIMEOUT_SEC = 15
CLAUDE_CANONICAL_ALIASES: tuple[str, ...] = ("opus", "sonnet", "haiku", "fable")

THINKING_LEVELS_BY_HARNESS: dict[str, tuple[str, ...]] = {
    "pi": ("", "off", "minimal", "low", "medium", "high", "xhigh", "max"),
    "claude": ("", "low", "medium", "high", "xhigh", "max"),
    "agy": ("", "low", "medium", "high", "xhigh", "max"),
    "codex": ("", "low", "medium", "high", "xhigh"),
}

CODEX_FALLBACK_MODELS: tuple[dict[str, Any], ...] = (
    {"id": "gpt-5.3-codex", "label": "gpt-5.3-codex", "group": "gpt", "thinking": True},
    {"id": "gpt-5.2-codex", "label": "gpt-5.2-codex", "group": "gpt", "thinking": True},
    {"id": "gpt-5-codex", "label": "gpt-5-codex", "group": "gpt", "thinking": True},
    {"id": "o4-mini", "label": "o4-mini", "group": "o4", "thinking": True},
)


def normalize_machine(machine: str | None) -> str:
    raw = (machine or "").strip()
    return "local" if not raw or raw in ("local", "default") else raw


def models_cache_key(machine: str | None, harness: str) -> str:
    return f"{normalize_machine(machine)}:{harness}"


def thinking_levels_for_harness(harness: str) -> list[str]:
    return list(THINKING_LEVELS_BY_HARNESS.get(harness, THINKING_LEVELS_BY_HARNESS["claude"]))


def _timed_subprocess_runner(timeout: int) -> HcRunner:
    def _run(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            input=input_text,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    return _run


def _run_discovery_cmd(
    argv: list[str],
    *,
    machine: str,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    timeout: int = DISCOVERY_TIMEOUT_SEC,
) -> subprocess.CompletedProcess[str]:
    if machine == "local":
        return (cmd_runner or _timed_subprocess_runner(timeout))(argv, input_text=None, cwd=None)
    return hc_exec(argv, on=machine, runner=hc_runner or cmd_runner or _timed_subprocess_runner(timeout))


def _read_remote_json_file(
    tilde_path: str,
    *,
    machine: str,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[bool, str, str]:
    script = "import os, pathlib, sys; p = pathlib.Path(os.path.expanduser(sys.argv[1])); sys.stdout.write(p.read_text(encoding='utf-8') if p.is_file() else '')"
    proc = _run_discovery_cmd(
        ["python3", "-c", script, tilde_path], machine=machine, hc_runner=hc_runner, cmd_runner=cmd_runner
    )
    rc, stdout, stderr = (
        int(getattr(proc, "returncode", 1)),
        getattr(proc, "stdout", "") or "",
        getattr(proc, "stderr", "") or "",
    )
    if rc != 0:
        return False, "", stderr.strip() or stdout.strip() or f"exit code {rc}"
    return (True, stdout, "") if stdout.strip() else (False, "", "")


def parse_pi_models(output: str) -> list[dict[str, Any]]:
    """Parse `pi --list-models` whitespace table, qualifying ids shared across providers."""
    rows: list[tuple[str, str, bool]] = []
    seen: set[tuple[str, str]] = set()
    providers_by_model: dict[str, set[str]] = {}
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("---", "===")):
            continue
        cols = line.split()
        if len(cols) < 2 or (cols[0].lower() == "provider" and cols[1].lower() == "model"):
            continue
        provider, model_id = cols[0].strip(), cols[1].strip()
        if not provider or not model_id or (provider, model_id) in seen:
            continue
        seen.add((provider, model_id))
        thinking = len(cols) >= 5 and cols[4].strip().lower() == "yes"
        rows.append((provider, model_id, thinking))
        providers_by_model.setdefault(model_id.lower(), set()).add(provider.lower())

    models: list[dict[str, Any]] = []
    for provider, model_id, thinking in rows:
        qualified_id = f"{provider}/{model_id}" if len(providers_by_model.get(model_id.lower(), ())) > 1 else model_id
        models.append({"id": qualified_id, "label": qualified_id, "group": provider, "thinking": thinking})
    return models


def qualify_pi_models(models: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure cached or parsed Pi models with duplicate ids across providers are provider-qualified."""
    providers_by_id: dict[str, set[str]] = {}
    for entry in models:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("id") or "").strip()
        prov = str(entry.get("group") or "").strip()
        if mid and prov:
            providers_by_id.setdefault(mid.lower(), set()).add(prov.lower())
    out: list[dict[str, Any]] = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        mid = str(item.get("id") or "").strip()
        prov = str(item.get("group") or "").strip()
        if mid and prov and len(providers_by_id.get(mid.lower(), ())) > 1:
            qualified = f"{prov}/{mid}"
            item["id"] = qualified
            item["label"] = qualified
        out.append(item)
    return out


def parse_agy_models(output: str) -> list[dict[str, Any]]:
    """Parse `agy models` tab-delimited `<slug>\\t<Display Name>` lines."""
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_line in (output or "").splitlines():
        line = raw_line.strip("\r\n")
        if "\t" not in line:
            continue
        slug, display_name = (part.strip() for part in line.split("\t", 1))
        if not slug or slug.lower() in ("slug", "id", "model") or slug in seen:
            continue
        seen.add(slug)
        models.append(
            {
                "id": slug,
                "label": display_name or slug,
                "group": slug.split("-", 1)[0] if "-" in slug else slug,
                "thinking": "thinking" in slug.lower(),
            }
        )
    return models


def parse_codex_models_cache(raw_text: str) -> tuple[list[dict[str, Any]], list[str] | None]:
    """Parse ~/.codex/models_cache.json into normalized models and optional reasoning levels."""
    data = json.loads(raw_text)
    raw_models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(raw_models, list):
        return [], None
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    found_levels, seen_levels = [""], {""}
    for entry in raw_models:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug") or entry.get("id") or "").strip()
        if not slug or slug in seen:
            continue
        seen.add(slug)
        label = str(entry.get("display_name") or entry.get("description") or slug).strip()
        group = slug.split("-", 1)[0] if "-" in slug else "codex"
        raw_levels = entry.get("supported_reasoning_levels") or []
        has_thinking = False
        for lvl in raw_levels if isinstance(raw_levels, list) else ():
            effort = str(lvl.get("effort") if isinstance(lvl, dict) else lvl).strip().lower()
            if effort:
                has_thinking = True
                if effort in VALID_THINKING_LEVELS and effort not in seen_levels:
                    seen_levels.add(effort)
                    found_levels.append(effort)
        models.append({"id": slug, "label": label, "group": group, "thinking": has_thinking})
    return models, (found_levels if len(found_levels) > 1 else None)


def extract_claude_models_from_settings(settings_data: Any) -> list[str]:
    """Extract `claude-*` model identifiers from ~/.claude/settings.json."""
    if not isinstance(settings_data, dict):
        return []
    found, seen = [], set()

    def _add(raw: Any) -> None:
        if isinstance(raw, str) and raw.strip().lower().startswith("claude-") and raw.strip() not in seen:
            seen.add(raw.strip())
            found.append(raw.strip())

    _add(settings_data.get("model"))
    raw_models = settings_data.get("models")
    for item in (
        raw_models
        if isinstance(raw_models, list)
        else (list(raw_models.keys()) + list(raw_models.values()) if isinstance(raw_models, dict) else ())
    ):
        _add(item)
    env_map = settings_data.get("env")
    if isinstance(env_map, dict):
        for k, v in env_map.items():
            if "MODEL" in str(k).upper() or (isinstance(v, str) and v.strip().lower().startswith("claude-")):
                _add(v)
    return found


def _extract_claude_from_cache(cache: dict[str, dict[str, Any]], machine: str) -> list[str]:
    found, seen = [], set()
    prefix = f"{machine}:"
    for key, entry in cache.items():
        if not key.startswith(prefix) or not isinstance(entry, dict):
            continue
        for item in entry.get("models") or []:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            candidate = mid.rsplit("/", 1)[-1] if "/claude-" in mid.lower() else mid
            if candidate.lower().startswith("claude-") and candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
    return found


def load_models_cache(cache_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Load cached harness model catalogs keyed by `<machine>:<harness>`."""
    path = Path(cache_path or DEFAULT_MODELS_CACHE_PATH).expanduser()
    _, entries = read_cache_payload(path)
    return entries


def save_models_cache(entries: dict[str, dict[str, Any]], cache_path: str | Path | None = None) -> Path:
    """Lock, validate, and atomically write cached harness model catalogs with 0o600 permissions."""
    dest = Path(cache_path or DEFAULT_MODELS_CACHE_PATH).expanduser()
    return update_json_cache(dest, entries, updated_at=_utc_iso(), prefix=".models-", replace_all=True)


def update_models_cache(updates: dict[str, dict[str, Any]], cache_path: str | Path | None = None) -> Path:
    """Lock, validate, merge ``updates`` into cached model catalogs, and atomically write."""
    dest = Path(cache_path or DEFAULT_MODELS_CACHE_PATH).expanduser()
    return update_json_cache(dest, updates, updated_at=_utc_iso(), prefix=".models-")


def _entry_is_fresh(entry: dict[str, Any], *, ttl_sec: int, now_ts: float) -> bool:
    if ttl_sec <= 0:
        return False
    raw_epoch = entry.get("updated_epoch")
    entry_ts: float | None = (
        float(raw_epoch) if isinstance(raw_epoch, (int, float)) and not isinstance(raw_epoch, bool) else None
    )
    if entry_ts is None:
        raw_iso = str(entry.get("updated_at") or "").strip()
        if raw_iso:
            try:
                entry_ts = datetime.fromisoformat(raw_iso).timestamp()
            except ValueError:
                return False
    return entry_ts is not None and (now_ts - entry_ts) < ttl_sec


def _discover_cli_models(
    argv: list[str],
    parser_fn: Any,
    *,
    machine: str,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
) -> tuple[list[dict[str, Any]], str, str]:
    source = " ".join(argv)
    try:
        proc = _run_discovery_cmd(argv, machine=machine, hc_runner=hc_runner, cmd_runner=cmd_runner)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, HerdrError) as exc:
        return [], source, str(exc)
    rc, stdout, stderr = (
        int(getattr(proc, "returncode", 1)),
        getattr(proc, "stdout", "") or "",
        getattr(proc, "stderr", "") or "",
    )
    if rc != 0:
        return [], source, stderr.strip() or stdout.strip() or f"{argv[0]} exited with code {rc}"
    return parser_fn(stdout), source, ""


def _discover_codex_models(
    *,
    machine: str,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    codex_cache_path: str | Path | None,
) -> tuple[list[dict[str, Any]], list[str], str, str]:
    default_levels = thinking_levels_for_harness("codex")
    try:
        if machine == "local":
            path = Path(codex_cache_path or "~/.codex/models_cache.json").expanduser()
            if not path.is_file():
                return [dict(m) for m in CODEX_FALLBACK_MODELS], default_levels, "defaults", ""
            raw_text = path.read_text(encoding="utf-8")
        else:
            exists, raw_text, err = _read_remote_json_file(
                "~/.codex/models_cache.json", machine=machine, hc_runner=hc_runner, cmd_runner=cmd_runner
            )
            if err:
                return [], default_levels, "remote:~/.codex/models_cache.json", err
            if not exists:
                return [dict(m) for m in CODEX_FALLBACK_MODELS], default_levels, "defaults", ""
        models, parsed_levels = parse_codex_models_cache(raw_text)
        if not models:
            return [dict(m) for m in CODEX_FALLBACK_MODELS], default_levels, "defaults", ""
        return (
            models,
            (parsed_levels or default_levels),
            ("~/.codex/models_cache.json" if machine == "local" else "remote:~/.codex/models_cache.json"),
            "",
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError, HerdrError) as exc:
        return [dict(m) for m in CODEX_FALLBACK_MODELS], default_levels, "defaults", str(exc)


def _discover_claude_models(
    *,
    machine: str,
    cache: dict[str, dict[str, Any]],
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    claude_settings_path: str | Path | None,
) -> tuple[list[dict[str, Any]], str, str]:
    models = [{"id": a, "label": a, "group": "alias", "thinking": True} for a in CLAUDE_CANONICAL_ALIASES]
    seen, err_msg, settings_models = set(CLAUDE_CANONICAL_ALIASES), "", []
    try:
        if machine == "local":
            path = Path(claude_settings_path or "~/.claude/settings.json").expanduser()
            if path.is_file():
                settings_models = extract_claude_models_from_settings(json.loads(path.read_text(encoding="utf-8")))
        else:
            exists, raw_text, err = _read_remote_json_file(
                "~/.claude/settings.json", machine=machine, hc_runner=hc_runner, cmd_runner=cmd_runner
            )
            if err:
                err_msg = err
            elif exists:
                settings_models = extract_claude_models_from_settings(json.loads(raw_text))
    except (subprocess.TimeoutExpired, OSError, ValueError, HerdrError) as exc:
        err_msg = str(exc)
    for mid in [*settings_models, *_extract_claude_from_cache(cache, machine)]:
        if mid not in seen:
            seen.add(mid)
            models.append({"id": mid, "label": mid, "group": "claude", "thinking": True})
    return models, ("aliases+settings" if settings_models else "aliases"), err_msg


def discover_models(
    harness: str,
    *,
    machine: str | None = None,
    refresh: bool = False,
    cache_path: str | Path | None = None,
    ttl_sec: int = DEFAULT_MODELS_TTL_SEC,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    codex_cache_path: str | Path | None = None,
    claude_settings_path: str | Path | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Discover available models for a harness on `machine` with 10-minute TTL disk cache."""
    clean_harness = (harness or "").strip().lower()
    if clean_harness not in VALID_HARNESSES:
        raise ValueError(f"Unsupported harness '{harness}' (expected one of {sorted(VALID_HARNESSES)})")
    norm_machine, now_ts = normalize_machine(machine), (time.time() if now_epoch is None else float(now_epoch))
    key, cache = models_cache_key(norm_machine, clean_harness), load_models_cache(cache_path)

    if not refresh and key in cache and _entry_is_fresh(cache[key], ttl_sec=ttl_sec, now_ts=now_ts):
        c = cache[key]
        cached_models = list(c.get("models") or [])
        if clean_harness == "pi":
            cached_models = qualify_pi_models(cached_models)
        return {
            "harness": clean_harness,
            "machine": norm_machine,
            "models": cached_models,
            "thinking_levels": list(c.get("thinking_levels") or thinking_levels_for_harness(clean_harness)),
            "source": str(c.get("source") or "cache"),
            "cached": True,
            "updated_at": str(c.get("updated_at") or ""),
            "error": "",
        }

    thinking_levels = thinking_levels_for_harness(clean_harness)
    if clean_harness == "pi":
        models, source, error = _discover_cli_models(
            ["pi", "--list-models"], parse_pi_models, machine=norm_machine, hc_runner=hc_runner, cmd_runner=cmd_runner
        )
    elif clean_harness == "agy":
        models, source, error = _discover_cli_models(
            ["agy", "models"], parse_agy_models, machine=norm_machine, hc_runner=hc_runner, cmd_runner=cmd_runner
        )
    elif clean_harness == "codex":
        models, thinking_levels, source, error = _discover_codex_models(
            machine=norm_machine, hc_runner=hc_runner, cmd_runner=cmd_runner, codex_cache_path=codex_cache_path
        )
    else:
        models, source, error = _discover_claude_models(
            machine=norm_machine,
            cache=cache,
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            claude_settings_path=claude_settings_path,
        )

    updated_at = _utc_iso(now_ts)
    if not error:
        entry = {
            "harness": clean_harness,
            "machine": norm_machine,
            "models": models,
            "thinking_levels": thinking_levels,
            "source": source,
            "updated_at": updated_at,
            "updated_epoch": now_ts,
        }
        update_models_cache({key: entry}, cache_path)
    return {
        "harness": clean_harness,
        "machine": norm_machine,
        "models": models,
        "thinking_levels": thinking_levels,
        "source": source,
        "cached": False,
        "updated_at": updated_at,
        "error": error,
    }


def _raw_pi_model_id(entry: dict[str, Any]) -> str:
    mid = str(entry.get("id") or "").strip()
    prov = str(entry.get("group") or "").strip()
    if prov and mid.lower().startswith(f"{prov.lower()}/"):
        return mid[len(prov) + 1 :]
    return mid


def resolve_pi_model(
    model: str,
    *,
    extra_args: Sequence[str] = (),
    machine: str | None = None,
    cache_path: str | Path | None = None,
    ttl_sec: int = DEFAULT_MODELS_TTL_SEC,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Validate and resolve a Pi model selector against the target host's discovered catalog."""
    explicit_provider, effective_model = extract_pi_provider_and_model(model, extra_args)
    if not effective_model:
        return {"status": "unlisted", "provider": explicit_provider, "model": "", "candidates": [], "error": ""}

    discovery = discover_models(
        "pi",
        machine=machine,
        cache_path=cache_path,
        ttl_sec=ttl_sec,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
    )
    raw_models = list(discovery.get("models") or [])
    if discovery.get("error") or not raw_models:
        return {
            "status": "unverified",
            "provider": explicit_provider,
            "model": effective_model,
            "candidates": [],
            "error": str(discovery.get("error") or ""),
        }

    catalog = qualify_pi_models(raw_models)
    if explicit_provider:
        return {
            "status": "resolved",
            "provider": explicit_provider,
            "model": effective_model,
            "candidates": [effective_model],
            "error": "",
        }

    stripped = strip_pi_thinking_suffix(effective_model)
    probes = [effective_model] if stripped == effective_model else [effective_model, stripped]

    for candidate in probes:
        cand_lower = candidate.lower()
        exact = [m for m in catalog if str(m.get("id") or "").strip().lower() == cand_lower]
        if exact:
            provs = {str(m.get("group") or "").strip().lower() for m in exact if str(m.get("group") or "").strip()}
            if len(provs) > 1 or len(exact) > 1:
                cands = sorted(
                    {
                        f"{m['group']}/{m['id']}"
                        if m.get("group")
                        and not str(m.get("id") or "").lower().startswith(f"{str(m.get('group')).lower()}/")
                        else str(m.get("id") or "")
                        for m in exact
                    }
                )
                return {"status": "ambiguous", "provider": None, "model": candidate, "candidates": cands, "error": ""}
            return {
                "status": "resolved",
                "provider": str(exact[0].get("group") or "").strip() or None,
                "model": effective_model,
                "candidates": [str(exact[0].get("id") or "").strip()],
                "error": "",
            }

    for candidate in probes:
        cand_lower = candidate.lower()
        raw_matches = [m for m in catalog if _raw_pi_model_id(m).lower() == cand_lower]
        if raw_matches:
            provs = {
                str(m.get("group") or "").strip().lower() for m in raw_matches if str(m.get("group") or "").strip()
            }
            if len(provs) > 1 or len(raw_matches) > 1:
                cands = sorted({str(m.get("id") or "").strip() for m in raw_matches if str(m.get("id") or "").strip()})
                return {"status": "ambiguous", "provider": None, "model": candidate, "candidates": cands, "error": ""}
            return {
                "status": "resolved",
                "provider": str(raw_matches[0].get("group") or "").strip() or None,
                "model": effective_model,
                "candidates": [str(raw_matches[0].get("id") or "").strip()],
                "error": "",
            }

    return {"status": "unlisted", "provider": None, "model": effective_model, "candidates": [], "error": ""}


def discover_all_models(
    *,
    machine: str | None = None,
    refresh: bool = False,
    cache_path: str | Path | None = None,
    ttl_sec: int = DEFAULT_MODELS_TTL_SEC,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Discover models across all supported harnesses on `machine`."""
    norm_machine = normalize_machine(machine)
    return {
        "machine": norm_machine,
        "harnesses": {
            h: discover_models(
                h,
                machine=norm_machine,
                refresh=refresh,
                cache_path=cache_path,
                ttl_sec=ttl_sec,
                hc_runner=hc_runner,
                cmd_runner=cmd_runner,
            )
            for h in sorted(VALID_HARNESSES)
        },
    }
