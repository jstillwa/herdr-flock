"""Runtime fingerprint extraction and inherited extra_args sanitization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from herdr_team.agents import AgentProfile
from herdr_team.herdr import (
    _CODEX_EFFORT_KEY_RE,
    _PI_THINKING_SUFFIX_RE,
    extract_pi_provider_and_model,
    strip_pi_thinking_suffix,
)


def _has_explicit_bypass_flag(harness: str, extra_args: Sequence[str]) -> bool:
    args = [str(a).strip() for a in extra_args]
    i = 0
    while i < len(args):
        s = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else ""
        if harness == "claude":
            if s == "--dangerously-skip-permissions":
                return True
            if s == "--permission-mode" and nxt == "bypassPermissions":
                return True
            if s == "--permission-mode=bypassPermissions":
                return True
        elif harness == "codex":
            if s in ("--dangerously-bypass-approvals-and-sandbox", "--approve-for-me"):
                return True
            if s in ("-s", "--sandbox") and nxt == "danger-full-access":
                return True
            if s in ("-s=danger-full-access", "--sandbox=danger-full-access"):
                return True
            if s in ("-a", "--ask-for-approval") and nxt == "never":
                return True
            if s in ("-a=never", "--ask-for-approval=never"):
                return True
        elif harness == "agy" and s == "--dangerously-skip-permissions":
            return True
        i += 1
    return False


def strip_bypass_and_sandbox_args(harness: str, extra_args: Sequence[str]) -> list[str]:
    """Remove explicit bypass/permission/sandbox flags from inherited extra_args."""
    del harness
    args = [str(a) for a in extra_args]
    out: list[str] = []
    i = 0
    while i < len(args):
        s = args[i].strip()
        if s in (
            "--dangerously-skip-permissions",
            "--dangerously-bypass-approvals-and-sandbox",
            "--approve-for-me",
        ):
            i += 1
            continue
        if s in ("--permission-mode", "-s", "--sandbox", "-a", "--ask-for-approval"):
            i += 2 if i + 1 < len(args) else 1
            continue
        if s.startswith(("--permission-mode=", "--sandbox=", "-s=", "--ask-for-approval=", "-a=")):
            i += 1
            continue
        out.append(args[i])
        i += 1
    return out


def strip_thinking_args(extra_args: Sequence[str]) -> list[str]:
    """Remove explicit thinking/effort flags from inherited extra_args."""
    args = [str(a) for a in extra_args]
    out: list[str] = []
    i = 0
    while i < len(args):
        s = args[i].strip()
        if s in ("--effort", "--thinking"):
            i += 2 if i + 1 < len(args) else 1
            continue
        if s.startswith(("--effort=", "--thinking=")):
            i += 1
            continue
        if (
            s in ("-c", "--config")
            and i + 1 < len(args)
            and _CODEX_EFFORT_KEY_RE.search(args[i + 1].strip()) is not None
        ):
            i += 2
            continue
        if s.startswith(("-c=", "--config=")) and (_CODEX_EFFORT_KEY_RE.search(s.split("=", 1)[1].strip()) is not None):
            i += 1
            continue
        out.append(args[i])
        i += 1
    return out


def strip_model_args(extra_args: Sequence[str]) -> list[str]:
    """Remove explicit --model/-m flags from inherited extra_args."""
    args = [str(a) for a in extra_args]
    out: list[str] = []
    i = 0
    while i < len(args):
        s = args[i].strip()
        if s in ("--model", "-m"):
            i += 2 if i + 1 < len(args) else 1
            continue
        if s.startswith(("--model=", "-m=")):
            i += 1
            continue
        out.append(args[i])
        i += 1
    return out


def _extract_thinking_from_args(
    harness: str,
    model: str,
    extra_args: Sequence[str],
    default_thinking: str = "",
) -> str:
    args = [str(a).strip() for a in extra_args]
    explicit = ""
    i = 0
    while i < len(args):
        s = args[i]
        if s in ("--effort", "--thinking") and i + 1 < len(args):
            explicit = args[i + 1].strip().lower()
            i += 2
            continue
        if s.startswith("--effort="):
            explicit = s[len("--effort=") :].strip().lower()
        elif s.startswith("--thinking="):
            explicit = s[len("--thinking=") :].strip().lower()
        elif s in ("-c", "--config") and i + 1 < len(args):
            if _CODEX_EFFORT_KEY_RE.search(args[i + 1]) is not None and "=" in args[i + 1]:
                explicit = args[i + 1].split("=", 1)[1].strip().strip("\"'").lower()
            i += 2
            continue
        elif _CODEX_EFFORT_KEY_RE.search(s) is not None and "=" in s:
            explicit = s.split("=", 1)[1].strip().strip("\"'").lower()
        i += 1
    if not explicit and harness == "pi":
        _, eff_model = extract_pi_provider_and_model(model, args)
        m = _PI_THINKING_SUFFIX_RE.search(eff_model)
        if m:
            explicit = m.group(0)[1:].lower()
    thinking = explicit or str(default_thinking or "").strip().lower()
    if harness != "pi" and thinking == "off":
        return ""
    return thinking


def effective_runtime_settings(profile: AgentProfile) -> dict[str, Any]:
    """Compute canonical effective runtime settings (harness, model, thinking, bypass_permissions)."""
    harness = str(profile.harness or "").strip()
    extra = [str(a) for a in (getattr(profile, "extra_args", ()) or ())]
    if harness == "pi":
        explicit_provider, eff_model = extract_pi_provider_and_model(profile.model, extra)
        clean_model = strip_pi_thinking_suffix(eff_model)
        eff_model_out = (
            f"{explicit_provider}/{clean_model}"
            if (explicit_provider and "/" not in clean_model and clean_model)
            else clean_model
        )
    else:
        eff_model_out = str(profile.model or "").strip()
        i = 0
        while i < len(extra):
            s = extra[i].strip()
            if s in ("--model", "-m") and i + 1 < len(extra):
                cand = extra[i + 1].strip()
                if cand:
                    eff_model_out = cand
                i += 2
                continue
            if s.startswith(("--model=", "-m=")):
                cand = s.split("=", 1)[1].strip()
                if cand:
                    eff_model_out = cand
            i += 1

    thinking = _extract_thinking_from_args(
        harness,
        profile.model,
        extra,
        default_thinking=getattr(profile, "thinking", "") or "",
    )
    bypass = bool(getattr(profile, "bypass_permissions", False)) or _has_explicit_bypass_flag(harness, extra)
    return {
        "harness": harness,
        "model": eff_model_out,
        "thinking": thinking,
        "bypass_permissions": bypass,
    }


def extract_runtime_from_terminal(term: dict[str, Any]) -> dict[str, Any]:
    """Extract best-known runtime metadata from terminal labels and/or foreground.argv."""
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    harness = str(labels.get("team.harness") or "").strip()
    model = str(labels.get("team.model") or "").strip()
    thinking_known = "team.thinking" in labels
    thinking = str(labels.get("team.thinking") or "").strip().lower()
    bypass: bool | None = None
    if "team.bypass" in labels:
        bypass = str(labels.get("team.bypass") or "").strip().lower() in ("1", "true", "yes")

    fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
    raw_argv = fg.get("argv") if isinstance(fg.get("argv"), list) else []
    argv = [str(a) for a in raw_argv if str(a) != ""]
    if argv:
        fg_harness = ""
        cmd_idx = 0
        head = Path(argv[0]).name.lower()
        if head in ("claude", "codex", "pi", "agy"):
            fg_harness = head
            cmd_idx = 1
        elif head in ("node", "python", "python3", "env") and len(argv) > 1:
            second = Path(argv[1]).name.lower()
            if second in ("claude", "codex", "pi", "agy"):
                fg_harness = second
                cmd_idx = 2
        if fg_harness:
            harness = harness or fg_harness
            rest = argv[cmd_idx:]
            raw_pi_model = ""
            if not model:
                if fg_harness == "pi":
                    prov, m_val = extract_pi_provider_and_model("", rest)
                    raw_pi_model = m_val
                    clean_m = strip_pi_thinking_suffix(m_val)
                    model = f"{prov}/{clean_m}" if (prov and "/" not in clean_m and clean_m) else clean_m
                else:
                    i = 0
                    while i < len(rest):
                        s = rest[i].strip()
                        if s in ("--model", "-m") and i + 1 < len(rest):
                            model = rest[i + 1].strip()
                            i += 2
                            continue
                        if s.startswith(("--model=", "-m=")):
                            model = s.split("=", 1)[1].strip()
                        i += 1
            if not thinking_known:
                thinking = _extract_thinking_from_args(fg_harness, raw_pi_model or model, rest)
                thinking_known = True
            if bypass is None:
                bypass = _has_explicit_bypass_flag(fg_harness, rest)

    if harness and harness != "pi" and thinking == "off":
        thinking = ""

    return {
        "harness": harness,
        "model": model,
        "thinking": thinking,
        "thinking_known": thinking_known,
        "bypass_permissions": bypass,
    }


def extract_pool_runtime_fields(
    labels: dict[str, Any],
    run_row: dict[str, Any] | None,
) -> dict[str, Any]:
    """Extract normalized runtime metadata fields for a persistent terminal pool entry."""
    rt_harness = str(labels.get("team.harness") or (run_row.get("harness") if run_row else "") or "").strip()
    rt_model = str(labels.get("team.model") or (run_row.get("model") if run_row else "") or "").strip()
    rt_thinking_known = bool(
        "team.thinking" in labels or (run_row is not None and (run_row.get("harness") or run_row.get("model")))
    )
    rt_thinking = (
        str(labels.get("team.thinking") or "").strip().lower()
        if "team.thinking" in labels
        else str((run_row.get("thinking") if run_row else "") or "").strip().lower()
    )
    if "team.bypass" in labels:
        rt_bypass: bool | None = str(labels.get("team.bypass") or "").strip().lower() in ("1", "true", "yes")
    elif run_row is not None and run_row.get("bypass_permissions") is not None:
        rt_bypass = bool(run_row.get("bypass_permissions"))
    else:
        rt_bypass = None
    return {
        "harness": rt_harness,
        "model": rt_model,
        "thinking": rt_thinking,
        "thinking_known": rt_thinking_known,
        "bypass_permissions": rt_bypass,
    }
