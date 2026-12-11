"""Terminal prompt inspection and paced keystroke submission driver."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from typing import Any

from herdr_team.herdr import (
    HcRunner,
    HerdrError,
    hc_get,
    hc_keys,
    hc_read,
    hc_send,
)
from herdr_team.identity import (
    IdentityContext,
    InvalidIdentityError,
    discover_identity_context,
    parse_canonical_terminal,
)
from herdr_team.prompt_parsers.jsonl import (
    find_pending_claude_ask_user_question,
    find_pending_codex_prompt,
    find_pending_pi_ask_user_question,
)
from herdr_team.prompt_parsers.screen import (
    parse_claude_wizard_screen,
    parse_generic_numbered_screen,
)
from herdr_team.worktrees import _is_local


def _extract_terminal_pids(term_info: dict[str, Any]) -> list[int]:
    fg_raw = term_info.get("foreground")
    fg = fg_raw if isinstance(fg_raw, dict) else {}
    pids: list[int] = []
    for raw in (fg.get("pid"), term_info.get("pid")):
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 and raw not in pids:
            pids.append(raw)
    return pids


def _compute_prompt_identity(
    *,
    source: str,
    tool_use_id: str,
    questions: list[dict[str, Any]],
    session_file: str = "",
) -> str:
    if not questions:
        return ""
    payload = {
        "source": source,
        "tool_use_id": tool_use_id,
        "session_file": session_file,
        "questions": questions,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return f"prompt_{digest[:16]}"


def inspect_terminal_prompt(
    target: str,
    *,
    cwd: str = "",
    machine: str | None = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Inspect a terminal's live prompt status, structured questions, and wizard state."""
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    canon_target = id_ctx.normalize_terminal(target)
    canon_mach, bare_id = parse_canonical_terminal(canon_target)
    if machine and machine.strip():
        explicit_canon = id_ctx.normalize_machine(machine.strip())
        if explicit_canon != canon_mach:
            raise InvalidIdentityError(f"Prompt inspect machine '{machine}' conflicts with terminal '{canon_target}'")
    routed_target = id_ctx.route_for_terminal(canon_target)
    hc_on = id_ctx.route_for_machine(canon_mach)
    eff_machine = hc_on or "local"

    term_info = hc_get(routed_target, runner=hc_runner)
    eff_cwd = cwd.strip() if cwd and cwd.strip() else str(term_info.get("cwd") or "").strip()
    pids = _extract_terminal_pids(term_info)

    raw_status = term_info.get("status")
    status_obj = raw_status if isinstance(raw_status, dict) else {}
    app = str(status_obj.get("app") or "")
    kind = str(status_obj.get("kind") or "")
    raw_msg = str(status_obj.get("msg") or "")
    status_state = str(status_obj.get("state") or "")
    term_state = str(term_info.get("state") or "")
    blocked = ((status_state == "blocked") or (kind == "question")) and (term_state in ("", "live"))

    screen_text = ""
    try:
        screen_text = hc_read(routed_target, lines=45, runner=hc_runner)
    except HerdrError:
        screen_text = ""

    tool_use_id = ""
    session_file = ""
    questions: list[dict[str, Any]] = []
    source = "osc"
    wizard: dict[str, Any] = {
        "answered": [],
        "current_tab": 0,
        "on_submit_tab": False,
    }

    app_norm = app.strip().lower()
    should_probe = blocked or kind == "question" or app_norm in ("claude-code", "claude", "pi", "codex")
    if should_probe:
        eff_cmd_runner = cmd_runner or (hc_runner if not _is_local(eff_machine) else None)
        probes: list[tuple[str, Callable[..., dict[str, Any] | None]]] = []
        if app_norm in ("claude-code", "claude"):
            if eff_cwd or pids:
                probes.append(("claude-jsonl", find_pending_claude_ask_user_question))
        elif app_norm == "pi":
            if eff_cwd or pids or bare_id:
                probes.append(("pi-jsonl", find_pending_pi_ask_user_question))
        elif app_norm == "codex":
            probes.append(("codex-jsonl", find_pending_codex_prompt))
        elif app_norm not in ("opencode", "agy"):
            if eff_cwd or pids:
                probes.append(("claude-jsonl", find_pending_claude_ask_user_question))
            if eff_cwd or pids or bare_id:
                probes.append(("pi-jsonl", find_pending_pi_ask_user_question))
            probes.append(("codex-jsonl", find_pending_codex_prompt))

        for src_name, finder in probes:
            found = finder(
                eff_cwd,
                machine=eff_machine,
                expected_msg=raw_msg,
                runner=eff_cmd_runner,
                pids=pids,
                terminal_id=bare_id,
                screen_text=screen_text,
            )
            if found is not None and found.get("questions"):
                tool_use_id = str(found.get("tool_use_id") or "")
                session_file = str(found.get("session_file") or "")
                questions = list(found.get("questions") or [])
                source = src_name
                if src_name == "claude-jsonl":
                    wizard = parse_claude_wizard_screen(screen_text, questions)
                else:
                    wizard = {
                        "answered": [False] * len(questions),
                        "current_tab": 0,
                        "on_submit_tab": False,
                    }
                break

        if not questions and screen_text and (blocked or kind == "question"):
            screen_found = parse_generic_numbered_screen(screen_text, raw_msg)
            if screen_found is not None and screen_found.get("questions"):
                questions = list(screen_found["questions"])
                source = "screen"
                wizard = {
                    "answered": [False] * len(questions),
                    "current_tab": 0,
                    "on_submit_tab": False,
                }

    prompt_id = _compute_prompt_identity(
        source=source,
        tool_use_id=tool_use_id,
        questions=questions,
        session_file=session_file,
    )

    return {
        "terminal": canon_target,
        "machine": canon_mach,
        "cwd": eff_cwd,
        "blocked": blocked,
        "app": app,
        "kind": kind,
        "source": source,
        "tool_use_id": tool_use_id,
        "prompt_id": prompt_id,
        "questions": questions,
        "answered": wizard["answered"],
        "current_tab": wizard["current_tab"],
        "on_submit_tab": wizard["on_submit_tab"],
        "raw_msg": raw_msg,
    }


def _parse_strict_int(val: Any, label: str) -> int:
    if isinstance(val, bool) or val is None or not isinstance(val, int):
        raise ValueError(f"{label} must be an integer, got {type(val).__name__}")
    return val


def _press_keys_checked(
    target: str,
    keys: list[str],
    *,
    runner: HcRunner | None,
) -> None:
    ok, msg = hc_keys(target, keys, runner=runner)
    if not ok:
        raise HerdrError(msg or f"hc keys failed for {target}")


def _format_answer_summary(
    questions: list[dict[str, Any]],
    answers_by_idx: dict[int, dict[str, Any]],
) -> str:
    parts: list[str] = []
    for idx in sorted(answers_by_idx):
        q = questions[idx]
        ans = answers_by_idx[idx]
        header = str(q.get("header") or "").strip() or f"Q{idx + 1}"
        options = q.get("options") or []
        custom_text = str(ans.get("custom_text") or "").strip()
        if q.get("multiSelect"):
            chosen_indices = sorted({_parse_strict_int(i, "option_index") for i in (ans.get("option_indices") or [])})
            labels = [
                str(options[i].get("label") or f"Option {i + 1}") for i in chosen_indices if 0 <= i < len(options)
            ]
            if custom_text:
                labels.append(custom_text)
            ans_text = ", ".join(labels) if labels else "(none)"
        else:
            if custom_text:
                ans_text = custom_text
            else:
                opt_idx = _parse_strict_int(ans["option_index"], "option_index")
                ans_text = str(options[opt_idx].get("label") or f"Option {opt_idx + 1}")
        parts.append(f"{header}: {ans_text}")
    return "; ".join(parts)


def submit_terminal_prompt_answers(
    target: str,
    answers: list[dict[str, Any]],
    *,
    prompt_id: str = "",
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Submit structured answers to a live prompt dialog with paced keystrokes."""
    expected_prompt_id = str(prompt_id or "").strip()
    if not expected_prompt_id:
        raise ValueError("missing_prompt_id: prompt_id from inspect is required")

    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    canon_target = id_ctx.normalize_terminal(target)
    routed_target = id_ctx.route_for_terminal(canon_target)

    info = inspect_terminal_prompt(
        canon_target,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        identity_ctx=id_ctx,
    )
    if not info.get("blocked"):
        raise ValueError(f"terminal_not_blocked: {canon_target}")
    questions: list[dict[str, Any]] = list(info.get("questions") or [])
    if not questions:
        raise ValueError("no_structured_questions")
    actual_prompt_id = str(info.get("prompt_id") or "").strip()
    if actual_prompt_id != expected_prompt_id:
        raise ValueError(f"prompt_changed: expected {expected_prompt_id}, found {actual_prompt_id or 'none'}")

    validated_entries: list[tuple[int, dict[str, Any]]] = []
    for pos, entry in enumerate(answers):
        if not isinstance(entry, dict):
            raise ValueError(f"answer entry {pos} must be a dict")
        if "index" not in entry:
            raise ValueError(f"answer entry {pos} missing 'index'")
        idx = _parse_strict_int(entry["index"], f"answer[{pos}].index")
        if idx < 0 or idx >= len(questions):
            raise ValueError(f"question index {idx} out of range")
        validated_entries.append((idx, entry))

    answers_by_idx: dict[int, dict[str, Any]] = {}
    for idx, entry in sorted(validated_entries, key=lambda pair: pair[0]):
        q = questions[idx]
        options = q.get("options") or []
        custom_text = str(entry.get("custom_text") or "").strip()
        normalized_entry = dict(entry)
        normalized_entry["index"] = idx
        if q.get("multiSelect"):
            raw_indices = entry.get("option_indices")
            if raw_indices is None:
                raw_indices = []
            if not isinstance(raw_indices, list):
                raise ValueError(f"option_indices must be a list for question {idx}")
            clean_indices: list[int] = []
            for raw_i in raw_indices:
                oi = _parse_strict_int(raw_i, f"option_index for question {idx}")
                if oi < 0 or oi >= len(options):
                    raise ValueError(f"option_index {oi} out of range for question {idx}")
                clean_indices.append(oi)
            if not clean_indices and not custom_text:
                raise ValueError(f"multiSelect question {idx} requires option_indices or custom_text")
            normalized_entry["option_indices"] = clean_indices
        else:
            if custom_text:
                if info.get("source") == "screen" and not str(q.get("custom_selector") or "").strip():
                    raise ValueError(f"custom_text not supported for question {idx}: no custom option on screen")
            else:
                oi = _parse_strict_int(entry.get("option_index"), f"option_index for question {idx}")
                if oi < 0 or oi >= len(options):
                    raise ValueError(f"option_index {oi} out of range for question {idx}")
                normalized_entry["option_index"] = oi
        answers_by_idx[idx] = normalized_entry

    if not answers_by_idx:
        raise ValueError("no_valid_answers")

    current_tab = int(info.get("current_tab") or 0)
    min_idx = min(answers_by_idx)

    if min_idx < current_tab:
        for _ in range(current_tab - min_idx):
            _press_keys_checked(routed_target, ["left"], runner=hc_runner)
            sleep_fn(0.15)

    start_tab = min(current_tab, min_idx)
    for cur in range(start_tab, len(questions)):
        if cur not in answers_by_idx:
            _press_keys_checked(routed_target, ["right"], runner=hc_runner)
            sleep_fn(0.15)
            continue

        q = questions[cur]
        ans = answers_by_idx[cur]
        options = q.get("options") or []
        custom_text = str(ans.get("custom_text") or "").strip()

        if q.get("multiSelect"):
            cursor = 0
            chosen_indices = sorted(set(ans.get("option_indices") or []))
            for oi in chosen_indices:
                steps = oi - cursor
                for _ in range(steps):
                    _press_keys_checked(routed_target, ["down"], runner=hc_runner)
                    sleep_fn(0.05)
                cursor = oi
                _press_keys_checked(routed_target, ["space"], runner=hc_runner)
                sleep_fn(0.05)
            if custom_text:
                steps = len(options) - cursor
                for _ in range(steps):
                    _press_keys_checked(routed_target, ["down"], runner=hc_runner)
                    sleep_fn(0.05)
                _press_keys_checked(routed_target, ["space"], runner=hc_runner)
                sleep_fn(0.18)
                ok_send, send_err = hc_send(routed_target, custom_text, force=True, runner=hc_runner)
                if not ok_send:
                    raise HerdrError(str(send_err.get("message") or send_err))
            if len(questions) > 1:
                _press_keys_checked(routed_target, ["right"], runner=hc_runner)
            else:
                _press_keys_checked(routed_target, ["enter"], runner=hc_runner)
        else:
            if custom_text:
                custom_digit = str(q.get("custom_selector") or (len(options) + 1))
                _press_keys_checked(routed_target, [custom_digit], runner=hc_runner)
                sleep_fn(0.18)
                ok_send, send_err = hc_send(routed_target, custom_text, force=True, runner=hc_runner)
                if not ok_send:
                    raise HerdrError(str(send_err.get("message") or send_err))
            else:
                opt_idx = int(ans["option_index"])
                selected_opt = options[opt_idx]
                opt_digit = str(selected_opt.get("selector") or (opt_idx + 1))
                _press_keys_checked(routed_target, [opt_digit], runner=hc_runner)

        sleep_fn(0.2)

    if len(questions) > 1:
        screen_after = hc_read(routed_target, lines=35, runner=hc_runner)
        after_parsed = parse_claude_wizard_screen(screen_after, questions)
        lower_after = screen_after.lower()
        still_on_submit = (
            bool(after_parsed.get("on_submit_tab"))
            or "review your answers" in lower_after
            or "ready to submit" in lower_after
            or "submit answers" in lower_after
            or ("only its screen: it is blocked" in lower_after and "enter to select" in lower_after)
        )
        if still_on_submit:
            _press_keys_checked(routed_target, ["enter"], runner=hc_runner)
            sleep_fn(0.2)

    transitioned = False
    for attempt in range(3):
        if attempt > 0:
            sleep_fn(0.25)
        after_info = inspect_terminal_prompt(
            canon_target,
            cwd=str(info.get("cwd") or ""),
            machine=str(info.get("machine") or ""),
            hc_runner=hc_runner,
            cmd_runner=cmd_runner,
            identity_ctx=id_ctx,
        )
        after_prompt_id = str(after_info.get("prompt_id") or "").strip()
        if not after_info.get("blocked") or after_prompt_id != expected_prompt_id:
            transitioned = True
            break
    if not transitioned:
        raise HerdrError(
            f"prompt_not_transitioned: dialog {expected_prompt_id} remained active on {canon_target}",
            kind="prompt_not_transitioned",
        )

    summary = _format_answer_summary(questions, answers_by_idx)
    return {
        "submitted": True,
        "terminal": canon_target,
        "prompt_id": expected_prompt_id,
        "answered_count": len(answers_by_idx),
        "summary": summary,
    }
