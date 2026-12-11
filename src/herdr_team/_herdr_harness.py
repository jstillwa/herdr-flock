"""Harness argv construction, thinking-level parsing, and capability enforcement."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from herdr_team.agents import VALID_GROUPS, AgentProfile, resolve_capability_policy


def _toml_basic_str(value: str) -> str:
    """Format a Python string as a valid TOML 1.0 basic string."""
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        elif 0xD800 <= code <= 0xDFFF:
            out.append("\\ufffd")
        elif code > 0xFFFF:
            out.append(f"\\U{code:08x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


_PI_THINKING_SUFFIX_RE = re.compile(
    r":(?:off|minimal|low|medium|high|xhigh|max)$",
    re.IGNORECASE,
)
_CODEX_EFFORT_KEY_RE = re.compile(r"(?:^|\s|=)model_reasoning_effort\s*=")


def extract_pi_provider_and_model(
    model: str,
    extra_args: Sequence[str] = (),
) -> tuple[str | None, str]:
    """Extract effective (provider, model) for Pi from profile.model and extra_args."""
    eff_provider: str | None = None
    eff_model = str(model or "").strip()
    i = 0
    args = list(extra_args)
    while i < len(args):
        s = str(args[i]).strip()
        if s == "--provider" and i + 1 < len(args):
            cand = str(args[i + 1]).strip()
            if cand:
                eff_provider = cand
            i += 2
            continue
        if s.startswith("--provider="):
            cand = s[len("--provider=") :].strip()
            if cand:
                eff_provider = cand
        elif s in ("--model", "-m") and i + 1 < len(args):
            cand = str(args[i + 1]).strip()
            if cand:
                eff_model = cand
            i += 2
            continue
        elif s.startswith(("--model=", "-m=")):
            cand = s.split("=", 1)[1].strip()
            if cand:
                eff_model = cand
        i += 1
    return eff_provider, eff_model


def strip_pi_thinking_suffix(model: str) -> str:
    """Strip an optional `:<thinking>` suffix from a Pi model pattern."""
    clean = str(model or "").strip()
    return _PI_THINKING_SUFFIX_RE.sub("", clean)


def _has_pi_model_thinking_suffix(model: str, extra_args: list[str]) -> bool:
    if _PI_THINKING_SUFFIX_RE.search(str(model or "").strip()):
        return True
    i = 0
    while i < len(extra_args):
        s = str(extra_args[i]).strip()
        if s in ("--model", "-m") and i + 1 < len(extra_args):
            if _PI_THINKING_SUFFIX_RE.search(str(extra_args[i + 1]).strip()):
                return True
            i += 2
            continue
        if s.startswith("--model="):
            if _PI_THINKING_SUFFIX_RE.search(s[len("--model=") :].strip()):
                return True
        elif s.startswith("-m=") and _PI_THINKING_SUFFIX_RE.search(s[len("-m=") :].strip()):
            return True
        i += 1
    return False


def _has_explicit_thinking_arg(extra_args: list[str]) -> bool:
    for arg in extra_args:
        s = str(arg).strip()
        if (
            s in ("--effort", "--thinking")
            or s.startswith(("--effort=", "--thinking="))
            or _CODEX_EFFORT_KEY_RE.search(s) is not None
        ):
            return True
    return False


def _has_flag(extra_args: Sequence[str], *names: str) -> bool:
    prefixes = tuple(f"{n}=" for n in names)
    for arg in extra_args:
        s = str(arg).strip()
        if s in names or s.startswith(prefixes):
            return True
    return False


def _has_explicit_bypass_or_sandbox_arg(harness: str, extra_args: list[str]) -> bool:
    for arg in extra_args:
        s = str(arg).strip()
        if harness == "claude":
            if s == "--dangerously-skip-permissions" or s == "--permission-mode" or s.startswith("--permission-mode="):
                return True
        elif harness == "codex":
            if (
                s == "--dangerously-bypass-approvals-and-sandbox"
                or s in ("-s", "--sandbox", "-a", "--ask-for-approval", "--approve-for-me")
                or s.startswith(("--sandbox=", "--ask-for-approval="))
            ):
                return True
        elif harness == "agy" and s == "--dangerously-skip-permissions":
            return True
    return False


def validate_capability_enforcement(
    harness: str,
    policy: dict[str, Any],
    *,
    enforce_groups: bool,
) -> None:
    """Reject enforced no-command profiles on harnesses that cannot allow-list team/hc CLI."""
    if not enforce_groups or not policy.get("restricted") or policy.get("command"):
        return
    if harness != "claude":
        raise ValueError(
            f"Cannot enforce no-command capability groups on harness '{harness}': "
            f"'{harness}' cannot allow-list 'team' or 'hc' reporting commands without the 'command' group. "
            "Use harness 'claude' (which supports Bash(team:*)/Bash(hc:*)), add 'command' to groups, "
            "or leave enforce_groups=false."
        )


def _claude_disallowed_tools(policy: dict[str, Any]) -> list[str]:
    disallowed: list[str] = []
    if not policy["read"]:
        disallowed.extend(["Read", "Grep", "Glob"])
    if not policy["edit"]:
        disallowed.extend(["Edit", "Write", "NotebookEdit"])
    if not policy["mcp"]:
        disallowed.append("mcp__*")
    return disallowed


def _compile_capability_flag_pairs(
    harness: str,
    policy: dict[str, Any],
    *,
    bypass_permissions: bool,
    enforced_restricted: bool,
    extra_args: Sequence[str] = (),
) -> list[tuple[str, ...]]:
    """Compile capability/permission CLI flag pairs for a harness."""
    args_list = list(extra_args)
    has_explicit_bypass = _has_explicit_bypass_or_sandbox_arg(harness, args_list)
    pairs: list[tuple[str, ...]] = []
    if harness == "claude":
        if enforced_restricted and not policy["command"]:
            if not has_explicit_bypass and not _has_flag(args_list, "--permission-mode"):
                pairs.append(("--permission-mode", "dontAsk"))
            if not _has_flag(args_list, "--allowedTools", "--allowed-tools"):
                allowed: list[str] = []
                if policy["read"]:
                    allowed.extend(["Read", "Grep", "Glob"])
                if policy["edit"]:
                    allowed.extend(["Edit", "Write", "NotebookEdit"])
                allowed.extend(["Bash(team:*)", "Bash(hc:*)"])
                if policy["mcp"]:
                    allowed.append("mcp__*")
                pairs.append(("--allowedTools", ",".join(allowed)))
            disallowed = _claude_disallowed_tools(policy)
            if disallowed and not _has_flag(args_list, "--disallowedTools", "--disallowed-tools"):
                pairs.append(("--disallowedTools", ",".join(disallowed)))
        else:
            if bypass_permissions and not has_explicit_bypass:
                pairs.append(("--dangerously-skip-permissions",))
            if enforced_restricted:
                disallowed = _claude_disallowed_tools(policy)
                if disallowed and not _has_flag(args_list, "--disallowedTools", "--disallowed-tools"):
                    pairs.append(("--disallowedTools", ",".join(disallowed)))
    elif harness == "pi":
        if enforced_restricted:
            if not _has_flag(
                args_list,
                "--tools",
                "-t",
                "--no-tools",
                "-nt",
                "--no-builtin-tools",
                "-nbt",
            ):
                pi_tools: list[str] = []
                if policy["read"]:
                    pi_tools.extend(["read", "grep", "find", "ls"])
                if policy["edit"]:
                    pi_tools.extend(["edit", "write"])
                if policy["command"]:
                    pi_tools.append("bash")
                if pi_tools:
                    pairs.append(("--tools", ",".join(pi_tools)))
                else:
                    pairs.append(("--no-builtin-tools",))
            if not policy["mcp"] and "--no-mcp" not in [str(a).strip() for a in args_list]:
                pairs.append(("--no-mcp",))
    elif harness == "codex":
        if enforced_restricted and not has_explicit_bypass:
            if not policy["edit"]:
                pairs.append(("--sandbox", "read-only"))
                if bypass_permissions:
                    pairs.append(("-a", "never"))
            elif bypass_permissions:
                pairs.append(("--dangerously-bypass-approvals-and-sandbox",))
            else:
                pairs.append(("--sandbox", "workspace-write"))
        elif bypass_permissions and not has_explicit_bypass:
            pairs.append(("--dangerously-bypass-approvals-and-sandbox",))
    elif harness == "agy":
        if enforced_restricted and not policy["edit"]:
            if not _has_flag(args_list, "--mode"):
                pairs.append(("--mode", "plan"))
            if not has_explicit_bypass and not _has_flag(args_list, "--sandbox"):
                pairs.append(("--sandbox",))
        elif bypass_permissions and not has_explicit_bypass:
            pairs.append(("--dangerously-skip-permissions",))
    return pairs


def _format_group_label(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, (list, tuple)) and len(entry) >= 2 and isinstance(entry[1], dict):
        name = str(entry[0] or "group")
        opts = entry[1]
        if opts.get("fileRegex"):
            return f"{name} ({opts['fileRegex']})"
        if opts.get("description"):
            return f"{name}: {opts['description']}"
        return name
    return str(entry or "")


def compute_effective_permissions(
    *,
    harness: str = "",
    groups: Iterable[Any] | None = None,
    enforce_groups: bool = False,
    bypass_permissions: bool | None = False,
    extra_args: Sequence[str] = (),
    worktree: str = "",
    branch: str = "",
    has_run: bool = False,
    source: str = "default",
) -> dict[str, Any]:
    """Compute canonical effective capability permissions and CLI flags summary."""
    clean_harness = str(harness or "").strip().lower()
    raw_groups = list(groups) if groups is not None else []
    policy = resolve_capability_policy(raw_groups)
    restricted = bool(policy["restricted"])
    effective_enforced = bool(enforce_groups and restricted)

    clean_wt = str(worktree or "").strip()
    clean_br = str(branch or "").strip()
    worktree_mode = ""
    if clean_wt:
        worktree_mode = f"worktree ({clean_br})" if clean_br else "worktree"

    if not clean_harness and bypass_permissions is None and not restricted:
        if not worktree_mode and has_run:
            worktree_mode = "no worktree"
        unknown_tooltip_parts = [
            "Mode: Unknown (no launch data)",
            "Bypass: unknown",
        ]
        if worktree_mode:
            unknown_tooltip_parts.append(f"Worktree: {worktree_mode}")
        return {
            "harness": "",
            "source": "unknown",
            "restricted": False,
            "enforced": False,
            "read": True,
            "edit": True,
            "command": True,
            "mcp": True,
            "read_only": False,
            "unsupported_no_command": False,
            "bypass": None,
            "bypass_label": "bypass: ?",
            "edit_file_regex": "",
            "group_names": [],
            "group_labels": [],
            "flags": [],
            "mode_label": "Unknown (no launch data)",
            "worktree_mode": worktree_mode,
            "tooltip": " | ".join(unknown_tooltip_parts),
        }

    bypass_known = bypass_permissions is not None
    bypass_bool = bool(bypass_permissions)
    bypass_out: bool | None = bypass_bool if bypass_known else None

    read = bool(policy["read"]) if effective_enforced else True
    edit = bool(policy["edit"]) if effective_enforced else True
    command = bool(policy["command"]) if effective_enforced else True
    mcp = bool(policy["mcp"]) if effective_enforced else True
    read_only = bool(effective_enforced and not edit)
    unsupported_no_command = bool(effective_enforced and not command and clean_harness and clean_harness != "claude")

    flag_pairs = _compile_capability_flag_pairs(
        clean_harness,
        policy,
        bypass_permissions=bypass_bool,
        enforced_restricted=effective_enforced,
        extra_args=extra_args,
    )
    flags = [" ".join(pair) for pair in flag_pairs]

    mode_label = "Unrestricted"
    if restricted and not effective_enforced:
        mode_label = "Advisory (prompt only)"
    elif unsupported_no_command:
        mode_label = "Unsupported (no command)"
    elif effective_enforced:
        if not edit and not command:
            mode_label = "Read-only (team CLI)" if read else "Team CLI only"
        elif not edit and command:
            mode_label = "Read + Command (no edit)"
        elif edit and policy["edit_file_regex"]:
            mode_label = "Scoped edit"
        elif edit and not command:
            mode_label = "Edit (team CLI)"
        else:
            mode_label = "Workspace write"

    group_labels = (
        ([_format_group_label(entry) for entry in raw_groups] if raw_groups else ["none"])
        if restricted
        else ["all defaults"]
    )

    if not worktree_mode:
        if read_only:
            worktree_mode = "no worktree (no edit)"
        elif has_run:
            worktree_mode = "no worktree"

    if not bypass_known:
        bypass_label = "bypass: ?"
    elif bypass_bool and effective_enforced and clean_harness == "codex" and read_only:
        bypass_label = "bypass: approvals only"
    elif bypass_bool and effective_enforced and clean_harness == "claude" and not command:
        bypass_label = "bypass: overridden (dontAsk)"
    else:
        bypass_label = "bypass: on" if bypass_bool else "bypass: off"

    bypass_tooltip = "unknown" if not bypass_known else ("on" if bypass_bool else "off")
    tooltip_parts = [
        f"Mode: {mode_label}",
        f"Enforcement: {'enforced' if effective_enforced else 'advisory'}",
        f"Groups ({source}): {', '.join(group_labels)}",
        f"Flags: {' '.join(flags) if flags else 'default harness flags'}",
        f"Bypass: {bypass_tooltip}",
    ]
    if worktree_mode:
        tooltip_parts.append(f"Worktree: {worktree_mode}")

    return {
        "harness": clean_harness,
        "source": source,
        "restricted": restricted,
        "enforced": effective_enforced,
        "read": read,
        "edit": edit,
        "command": command,
        "mcp": mcp,
        "read_only": read_only,
        "unsupported_no_command": unsupported_no_command,
        "bypass": bypass_out,
        "bypass_label": bypass_label,
        "edit_file_regex": str(policy["edit_file_regex"] or ""),
        "group_names": list(policy["group_names"]),
        "group_labels": group_labels,
        "flags": flags,
        "mode_label": mode_label,
        "worktree_mode": worktree_mode,
        "tooltip": " | ".join(tooltip_parts),
    }


def compute_effective_permissions_for_profile(profile: AgentProfile) -> dict[str, Any]:
    """Compute effective permissions summary for an AgentProfile."""
    groups = getattr(profile, "groups", None) or []
    return compute_effective_permissions(
        harness=getattr(profile, "harness", ""),
        groups=groups,
        enforce_groups=bool(getattr(profile, "enforce_groups", False)),
        bypass_permissions=bool(getattr(profile, "bypass_permissions", False)),
        extra_args=getattr(profile, "extra_args", ()) or (),
        has_run=False,
        source="profile" if groups else "default",
    )


def _parse_optional_label_bool(labels: Mapping[str, Any], key: str) -> bool | None:
    if key not in labels:
        return None
    raw = labels.get(key)
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    val = str(raw).strip().lower()
    if not val:
        return None
    if val in ("1", "true", "yes"):
        return True
    if val in ("0", "false", "no"):
        return False
    return None


def _parse_groups_from_labels(labels: Mapping[str, Any]) -> list[Any] | None:
    if "team.groups" in labels:
        raw = str(labels.get("team.groups") or "").strip()
        if raw == "none":
            return []
        if raw:
            edit_regex = str(labels.get("team.edit_regex") or "").strip()
            parsed: list[Any] = []
            for part in raw.split(","):
                g = part.strip()
                if g not in VALID_GROUPS:
                    continue
                if g == "edit" and edit_regex:
                    parsed.append(["edit", {"fileRegex": edit_regex}])
                else:
                    parsed.append(g)
            return parsed
    if str(labels.get("team.readonly") or "").strip() == "1":
        return ["read"]
    return None


def _profile_attr(profile: AgentProfile | Mapping[str, Any] | None, key: str, default: Any = None) -> Any:
    if profile is None:
        return default
    if isinstance(profile, Mapping):
        return profile.get(key, default)
    return getattr(profile, key, default)


def compute_effective_permissions_for_run(
    run: Mapping[str, Any],
    *,
    terminal: Mapping[str, Any] | None = None,
    labels: Mapping[str, Any] | None = None,
    profile: AgentProfile | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute effective permissions summary for a hub run dictionary."""
    harness = str(run.get("harness") or "").strip().lower()
    raw_bp = run.get("bypass_permissions")
    bypass_permissions: bool | None = None if raw_bp is None else bool(raw_bp)
    raw_groups = run.get("groups")
    has_run_groups = isinstance(raw_groups, list)
    eff_groups: Iterable[Any] | None = raw_groups if has_run_groups else None
    raw_enforce = run.get("enforce_groups")
    enforce_groups: bool | None = None if raw_enforce is None else bool(raw_enforce)
    extra_args: Sequence[str] = ()

    term_labels: Mapping[str, Any] = {}
    if isinstance(labels, Mapping):
        term_labels = labels
    elif isinstance(terminal, Mapping) and isinstance(terminal.get("labels"), Mapping):
        term_labels = terminal["labels"]
    elif isinstance(run.get("labels"), Mapping):
        term_labels = run["labels"]

    used_labels = False
    used_profile = False

    if term_labels:
        if not harness:
            lbl_harness = str(term_labels.get("team.harness") or "").strip().lower()
            if lbl_harness:
                harness = lbl_harness
                used_labels = True
        if bypass_permissions is None:
            lbl_bp = _parse_optional_label_bool(term_labels, "team.bypass")
            if lbl_bp is not None:
                bypass_permissions = lbl_bp
                used_labels = True
        if eff_groups is None:
            lbl_groups = _parse_groups_from_labels(term_labels)
            if lbl_groups is not None:
                eff_groups = lbl_groups
                if lbl_groups:
                    used_labels = True
        if enforce_groups is None:
            lbl_eg = _parse_optional_label_bool(term_labels, "team.enforce_groups")
            if lbl_eg is not None:
                enforce_groups = lbl_eg
                if lbl_eg and eff_groups:
                    used_labels = True
            elif str(term_labels.get("team.readonly") or "").strip() == "1":
                enforce_groups = True
                used_labels = True

    if profile is not None:
        if not harness:
            prof_harness = str(_profile_attr(profile, "harness", "") or "").strip().lower()
            if prof_harness:
                harness = prof_harness
                used_profile = True
        if bypass_permissions is None:
            prof_bp = _profile_attr(profile, "bypass_permissions", None)
            if prof_bp is not None:
                bypass_permissions = bool(prof_bp)
                used_profile = True
        if eff_groups is None:
            prof_groups = _profile_attr(profile, "groups", None)
            if isinstance(prof_groups, (list, tuple)):
                eff_groups = list(prof_groups)
                if eff_groups:
                    used_profile = True
        if enforce_groups is None:
            prof_eg = _profile_attr(profile, "enforce_groups", None)
            if prof_eg is not None:
                enforce_groups = bool(prof_eg)
                if enforce_groups and eff_groups:
                    used_profile = True
        if used_profile:
            prof_extra = _profile_attr(profile, "extra_args", ())
            if isinstance(prof_extra, (list, tuple)):
                extra_args = prof_extra

    if has_run_groups:
        source = "run"
    elif used_labels:
        source = "labels"
    elif used_profile:
        source = "profile"
    else:
        source = "default"

    return compute_effective_permissions(
        harness=harness,
        groups=eff_groups if eff_groups is not None else (),
        enforce_groups=bool(enforce_groups),
        bypass_permissions=bypass_permissions,
        extra_args=extra_args,
        worktree=str(run.get("worktree") or ""),
        branch=str(run.get("branch") or ""),
        has_run=True,
        source=source,
    )


def _is_context_file_ref(value: str) -> bool:
    return value.endswith(".md") or "/" in value or "\\" in value


def build_harness_argv(
    profile: AgentProfile,
    system_prompt: str,
    task: str | None = None,
    *,
    pi_provider: str | None = None,
    standby_prompt: bool = False,
    enforce_groups: bool | None = None,
    resume_session: str | None = None,
) -> list[str]:
    """Build direct harness binary argv (never wrapped in a .sh script)."""
    has_task = bool(task and task.strip())
    clean_resume = (resume_session or "").strip()
    thinking = (getattr(profile, "thinking", "") or "").strip().lower()
    has_explicit_thinking = _has_explicit_thinking_arg(profile.extra_args)
    bypass_permissions = bool(getattr(profile, "bypass_permissions", False))
    eff_enforce = bool(getattr(profile, "enforce_groups", False)) if enforce_groups is None else bool(enforce_groups)
    policy = resolve_capability_policy(getattr(profile, "groups", None))
    enforced_restricted = bool(eff_enforce and policy["restricted"])
    validate_capability_enforcement(profile.harness, policy, enforce_groups=eff_enforce)
    cap_pairs = _compile_capability_flag_pairs(
        profile.harness,
        policy,
        bypass_permissions=bypass_permissions,
        enforced_restricted=enforced_restricted,
        extra_args=profile.extra_args,
    )

    if profile.harness == "claude":
        argv = [
            "claude",
            "--model",
            profile.model,
        ]
        if thinking and not has_explicit_thinking and thinking != "off":
            mapped = "low" if thinking == "minimal" else thinking
            argv.extend(["--effort", mapped])
        for pair in cap_pairs:
            argv.extend(pair)
        if clean_resume:
            argv.extend(["--resume", clean_resume])
        argv.extend(
            [
                *profile.extra_args,
                "--append-system-prompt",
                system_prompt,
            ]
        )
        if has_task:
            argv.append(task)  # type: ignore[arg-type]
        return argv
    if profile.harness == "pi":
        explicit_provider, _ = extract_pi_provider_and_model(profile.model, profile.extra_args)
        eff_provider = (pi_provider or "").strip() if not explicit_provider else ""
        argv = ["pi"]
        if eff_provider:
            argv.extend(["--provider", eff_provider])
        argv.extend(["--model", profile.model])
        if (
            thinking
            and not has_explicit_thinking
            and not _has_pi_model_thinking_suffix(profile.model, profile.extra_args)
        ):
            argv.extend(["--thinking", thinking])
        for pair in cap_pairs:
            argv.extend(pair)
        if clean_resume:
            argv.extend(["--session", clean_resume])
        argv.extend(
            [
                *profile.extra_args,
                "--append-system-prompt",
                system_prompt,
            ]
        )
        if has_task:
            argv.append(task)  # type: ignore[arg-type]
        return argv
    if profile.harness == "codex":
        argv = ["codex"]
        if clean_resume:
            argv.append("resume")
        argv.extend(["--no-daemon", "-m", profile.model])
        if thinking and not has_explicit_thinking and thinking != "off":
            mapped = "low" if thinking == "minimal" else ("xhigh" if thinking == "max" else thinking)
            argv.extend(["-c", f"model_reasoning_effort={_toml_basic_str(mapped)}"])
        for pair in cap_pairs:
            argv.extend(pair)
        argv.extend(profile.extra_args)
        if clean_resume:
            if system_prompt and system_prompt.strip():
                argv.extend(["-c", f"developer_instructions={_toml_basic_str(system_prompt)}"])
            argv.append(clean_resume)
            if has_task:
                argv.append(task)  # type: ignore[arg-type]
            return argv
        if has_task:
            combined_task = f"{system_prompt}\n\n{task}" if system_prompt else str(task)
            argv.append(combined_task)
            return argv
        if system_prompt and system_prompt.strip():
            argv.extend(["-c", f"developer_instructions={_toml_basic_str(system_prompt)}"])
        return argv
    if profile.harness == "agy":
        argv = [
            "agy",
            "--model",
            profile.model,
        ]
        if thinking and not has_explicit_thinking and thinking != "off":
            mapped = "low" if thinking == "minimal" else thinking
            argv.extend(["--effort", mapped])
        for pair in cap_pairs:
            argv.extend(pair)
        if clean_resume and not _is_context_file_ref(clean_resume):
            argv.extend(["--conversation", clean_resume])
        argv.extend(profile.extra_args)
        if clean_resume and _is_context_file_ref(clean_resume):
            ctx_note = f"Continue from migrated session context file: {clean_resume}"
            body = f"{ctx_note}\n\n{task}" if has_task else ctx_note
            combined = f"{system_prompt}\n\n{body}" if system_prompt else body
            argv.extend(["--prompt-interactive", combined])
        elif has_task:
            combined = f"{system_prompt}\n\n{task}" if system_prompt else str(task)
            argv.extend(["--prompt-interactive", combined])
        elif standby_prompt and system_prompt and system_prompt.strip():
            combined = f"{system_prompt.strip()}\n\nStand by and wait for operator instructions."
            argv.extend(["--prompt-interactive", combined])
        return argv
    raise ValueError(f"Unsupported harness: {profile.harness}")
