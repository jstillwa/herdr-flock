"""Structured completion handoff contract, verification execution, and gate helpers."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from herdr_team.herdr import HcRunner, HerdrError, build_shell_command_argv, format_timeout_error, hc_exec
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)
from herdr_team.worktrees import WorktreeError

VALID_HANDOFF_OUTCOMES = ("review", "done", "failed", "needs-human")
BEAD_PICKUP_COMMENT_LIMIT = 5
BEAD_PICKUP_COMMENT_CHARS = 500
BEAD_PICKUP_TOTAL_CHARS = 3000


def split_csv_items(raw: str | None) -> list[str]:
    """Split a comma-separated CLI option into stripped non-empty items."""
    if not raw:
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def parse_handoff_arg(raw: str | None) -> dict[str, Any] | None:
    """Parse `--handoff` from inline JSON or a `@path` / file path."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.startswith("@"):
        path = Path(text[1:]).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Handoff file not found: {path}")
        text = path.read_text(encoding="utf-8")
    elif not text.startswith("{"):
        cand = Path(text).expanduser()
        if cand.is_file():
            text = cand.read_text(encoding="utf-8")
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Invalid --handoff JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise TypeError("--handoff must decode to a JSON object")
    return parsed


def normalize_str_list(raw: Any, field_name: str) -> list[str]:
    """Validate and deduplicate a list/tuple of non-empty strings."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise TypeError(f"{field_name} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise TypeError(f"{field_name}[{idx}] must be a string")
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def normalize_verification(
    raw: Any,
    *,
    allow_pending_cmd: bool = False,
) -> dict[str, Any]:
    """Validate and normalize verification `{cmd, exit_code}`."""
    if raw is None:
        return {"cmd": "", "exit_code": None}
    if not isinstance(raw, dict):
        raise TypeError("verification must be an object with {cmd, exit_code}")
    raw_cmd = raw.get("cmd")
    if raw_cmd is not None and not isinstance(raw_cmd, str):
        raise TypeError("verification.cmd must be a string")
    cmd = str(raw_cmd or "").strip()

    raw_code = raw.get("exit_code")
    if raw_code is None:
        exit_code: int | None = None
    elif isinstance(raw_code, bool) or not isinstance(raw_code, int):
        raise TypeError("verification.exit_code must be an integer or null")
    else:
        exit_code = int(raw_code)

    if not cmd and exit_code is not None:
        raise ValueError("verification.exit_code requires a non-empty verification.cmd")
    if cmd and exit_code is None and not allow_pending_cmd:
        raise ValueError("verification.exit_code must be an integer when verification.cmd is set")
    return {"cmd": cmd, "exit_code": exit_code}


def is_passing_verification(verification: Any) -> bool:
    """Return True iff verification has a non-empty cmd and integer exit_code == 0."""
    if not isinstance(verification, dict):
        return False
    cmd = str(verification.get("cmd") or "").strip()
    exit_code = verification.get("exit_code")
    return bool(cmd) and isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code == 0


def enforce_verification_gate(
    *,
    requested_outcome: str,
    verification: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Require passing verification for `done`; downgrade unverified/failed `done` to `review`."""
    clean_outcome = str(requested_outcome or "").strip()
    if clean_outcome not in VALID_HANDOFF_OUTCOMES:
        raise ValueError(f"Invalid outcome '{requested_outcome}'")
    passing = is_passing_verification(verification)
    if clean_outcome == "done":
        if passing:
            return "done", {
                "required": True,
                "passed": True,
                "downgraded": False,
                "reason": "",
            }
        cmd = str(verification.get("cmd") or "").strip()
        ec = verification.get("exit_code")
        if cmd and ec is not None:
            reason = f"Verification command '{cmd}' failed (exit_code={ec}); outcome 'done' landed in 'review'."
        else:
            reason = "Outcome 'done' requires a passing verification record (cmd and exit_code=0); landed in 'review'."
        return "review", {
            "required": True,
            "passed": False,
            "downgraded": True,
            "reason": reason,
        }
    return clean_outcome, {
        "required": False,
        "passed": passing,
        "downgraded": False,
        "reason": "",
    }


def build_handoff_contract(
    *,
    outcome: str,
    artifacts: Sequence[str] | None = None,
    files: Sequence[str] | None = None,
    verification: dict[str, Any] | None = None,
    next_step: str | None = None,
    allow_pending_cmd: bool = False,
) -> dict[str, Any]:
    """Build a normalized `{outcome, artifacts, files, verification{cmd, exit_code}, next}` contract."""
    clean_outcome = str(outcome or "").strip()
    if clean_outcome not in VALID_HANDOFF_OUTCOMES:
        raise ValueError(f"Invalid outcome '{outcome}'")
    if next_step is not None and not isinstance(next_step, str):
        raise TypeError("next must be a string")
    return {
        "outcome": clean_outcome,
        "artifacts": normalize_str_list(list(artifacts) if artifacts is not None else [], "artifacts"),
        "files": normalize_str_list(list(files) if files is not None else [], "files"),
        "verification": normalize_verification(verification, allow_pending_cmd=allow_pending_cmd),
        "next": str(next_step or "").strip(),
    }


def resolve_handoff_inputs(
    *,
    handoff: dict[str, Any] | None = None,
    artifacts: Sequence[str] | None = None,
    files: Sequence[str] | None = None,
    verification: dict[str, Any] | None = None,
    verify_cmd: str | None = None,
    verify_exit_code: int | None = None,
    next_step: str | None = None,
) -> tuple[list[str], list[str], str, dict[str, Any] | None]:
    """Normalize and merge CLI/API handoff fields with an optional handoff dictionary."""
    handoff_dict = handoff or {}
    eff_artifacts = (
        normalize_str_list(list(artifacts), "artifacts")
        if artifacts is not None
        else normalize_str_list(handoff_dict.get("artifacts"), "artifacts")
    )
    eff_files = (
        normalize_str_list(list(files), "files")
        if files is not None
        else normalize_str_list(handoff_dict.get("files"), "files")
    )
    raw_next = next_step if next_step is not None else handoff_dict.get("next")
    if raw_next is not None and not isinstance(raw_next, str):
        raise TypeError("next must be a string")
    eff_next = str(raw_next or "").strip()

    raw_ver_from_handoff = handoff_dict.get("verification")
    if verify_cmd is not None:
        clean_cmd = str(verify_cmd).strip()
        if not clean_cmd:
            raise ValueError("verify_cmd must be non-empty")
        eff_ver_input: dict[str, Any] | None = normalize_verification(
            {"cmd": clean_cmd, "exit_code": verify_exit_code},
            allow_pending_cmd=True,
        )
    elif verify_exit_code is not None:
        if isinstance(raw_ver_from_handoff, dict) and str(raw_ver_from_handoff.get("cmd") or "").strip():
            eff_ver_input = normalize_verification(
                {"cmd": raw_ver_from_handoff.get("cmd"), "exit_code": verify_exit_code},
                allow_pending_cmd=True,
            )
        else:
            raise ValueError("verify_exit_code requires verify_cmd")
    elif verification is not None:
        eff_ver_input = normalize_verification(verification, allow_pending_cmd=True)
    elif raw_ver_from_handoff is not None:
        eff_ver_input = normalize_verification(raw_ver_from_handoff, allow_pending_cmd=True)
    else:
        eff_ver_input = None

    return eff_artifacts, eff_files, eff_next, eff_ver_input


def run_verification_command(
    cmd: str,
    *,
    target_run: dict[str, Any] | None,
    id_ctx: IdentityContext | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    timeout_sec: float,
) -> tuple[dict[str, Any], str]:
    """Execute a verification shell command in the run's worktree/repo (local or via `hc exec`)."""
    clean_cmd = cmd.strip()
    work_cwd: str | None = None
    hc_on: str | None = None
    if target_run is not None:
        work_cwd = str(target_run.get("worktree") or target_run.get("repo") or "").strip() or None
        run_machine = str(target_run.get("machine") or "").strip()
        if run_machine and run_machine != "local":
            if id_ctx is not None:
                try:
                    _, hc_on = resolve_observer_machine_route(run_machine, id_ctx)
                except (IdentityError, ValueError) as exc:
                    return {"cmd": clean_cmd, "exit_code": 1}, str(exc)
            elif is_canonical_machine(run_machine):
                return (
                    {"cmd": clean_cmd, "exit_code": 1},
                    f"Cannot route canonical machine '{run_machine}' without identity discovery",
                )
            else:
                hc_on = run_machine
    else:
        work_cwd = os.getcwd()

    argv = build_shell_command_argv(
        clean_cmd,
        on=hc_on,
        paths=(
            work_cwd,
            str(target_run.get("worktree") or "").strip() if target_run else None,
            str(target_run.get("repo") or "").strip() if target_run else None,
        ),
        runner=cmd_runner or hc_runner,
    )
    try:
        if hc_on is None:
            if cmd_runner is not None:
                proc = cmd_runner(argv, input_text=None, cwd=work_cwd)
            else:
                if work_cwd and not Path(work_cwd).is_dir():
                    return (
                        {"cmd": clean_cmd, "exit_code": 1},
                        f"Verification directory does not exist: {work_cwd}",
                    )
                proc = subprocess.run(
                    argv,
                    cwd=work_cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_sec,
                    check=False,
                )
        else:
            proc = hc_exec(
                argv,
                on=hc_on,
                cwd=work_cwd,
                runner=cmd_runner or hc_runner,
            )
        rc = int(getattr(proc, "returncode", 1))
        if rc == 0:
            return {"cmd": clean_cmd, "exit_code": 0}, ""
        stderr = str(getattr(proc, "stderr", "") or "").strip()
        stdout = str(getattr(proc, "stdout", "") or "").strip()
        excerpt = (stderr or stdout).splitlines()[-1] if (stderr or stdout) else ""
        detail = f"Verification command '{clean_cmd}' exited {rc}"
        if excerpt:
            detail = f"{detail}: {excerpt[:200]}"
        return {"cmd": clean_cmd, "exit_code": rc}, detail
    except subprocess.TimeoutExpired as exc:
        return {"cmd": clean_cmd, "exit_code": 124}, format_timeout_error(exc, cmd=argv, timeout=timeout_sec)
    except HerdrError as exc:
        rc = 124 if exc.kind == "timeout" else (int(exc.returncode) or 1)
        return {"cmd": clean_cmd, "exit_code": rc}, str(exc)
    except (WorktreeError, FileNotFoundError, OSError) as exc:
        return {"cmd": clean_cmd, "exit_code": 1}, str(exc)


def find_reusable_passing_verification(
    hub_client: HubClient,
    *,
    bead_id: str,
    target_run: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Reuse an already-recorded passing verification for the same run (or latest handoff with no newer run)."""
    list_handoffs = getattr(hub_client, "list_handoffs", None)
    if not callable(list_handoffs):
        return None
    try:
        prior = list_handoffs(bead_id=bead_id, limit=20)
    except HubError as exc:
        if exc.status_code == 404:
            return None
        raise
    if not prior:
        return None
    if target_run is not None:
        run_id = str(target_run.get("id") or "")
        for item in prior:
            if str(item.get("run_id") or "") == run_id:
                ver = item.get("verification")
                if is_passing_verification(ver):
                    return normalize_verification(ver)
                return None
        return None

    latest = prior[0]
    ver = latest.get("verification")
    if not is_passing_verification(ver):
        return None
    latest_ts = str(latest.get("created_at") or "")
    try:
        runs = hub_client.list_runs(bead_id=bead_id, limit=20)
    except (HubError, OSError, ValueError):
        runs = []
    for r in runs:
        if str(r.get("bead_id") or "").strip() != bead_id:
            continue
        if latest_ts and str(r.get("started_at") or "") > latest_ts:
            return None
    return normalize_verification(ver)


def resolve_and_gate_handoff(
    *,
    hub_client: HubClient,
    bead_id: str,
    requested_outcome: str,
    artifacts: list[str],
    files: list[str],
    next_step: str,
    verification_input: dict[str, Any] | None,
    target_run: dict[str, Any] | None,
    id_ctx: IdentityContext | None,
    hc_runner: HcRunner | None,
    cmd_runner: HcRunner | None,
    verify_timeout_sec: float,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Resolve verification (executing if pending), enforce gate, and return `(outcome, gate_info, contract)`."""
    verify_run_detail = ""
    if verification_input is not None:
        if verification_input["cmd"] and verification_input["exit_code"] is None:
            eff_verification, verify_run_detail = run_verification_command(
                verification_input["cmd"],
                target_run=target_run,
                id_ctx=id_ctx,
                hc_runner=hc_runner,
                cmd_runner=cmd_runner,
                timeout_sec=float(verify_timeout_sec),
            )
        else:
            eff_verification = verification_input
    else:
        reused = find_reusable_passing_verification(
            hub_client,
            bead_id=bead_id,
            target_run=target_run,
        )
        eff_verification = reused if reused is not None else {"cmd": "", "exit_code": None}

    effective_outcome, gate_info = enforce_verification_gate(
        requested_outcome=requested_outcome,
        verification=eff_verification,
    )
    if verify_run_detail and gate_info["downgraded"]:
        gate_info["reason"] = f"{verify_run_detail}; outcome 'done' landed in 'review'."

    contract = build_handoff_contract(
        outcome=effective_outcome,
        artifacts=artifacts,
        files=files,
        verification=eff_verification,
        next_step=next_step,
    )
    return effective_outcome, gate_info, contract


def persist_handoff_record(
    hub_client: HubClient,
    *,
    bead_id: str,
    run_id: str,
    agent: str,
    project: str,
    requested_outcome: str,
    contract: dict[str, Any],
) -> dict[str, Any]:
    """Persist structured handoff to hub if supported (ignoring 404 on older hubs)."""
    saved_handoff: dict[str, Any] = dict(contract)
    create_handoff_fn = getattr(hub_client, "create_handoff", None)
    if callable(create_handoff_fn):
        try:
            persisted = create_handoff_fn(
                bead_id=bead_id,
                run_id=run_id,
                agent=agent,
                project=project,
                outcome=requested_outcome,
                artifacts=contract["artifacts"],
                files=contract["files"],
                verification=contract["verification"],
                next_step=contract["next"],
            )
            if isinstance(persisted, dict):
                saved_handoff = persisted
        except HubError as exc:
            if exc.status_code != 404:
                raise
    return saved_handoff


def format_handoff_notice_suffix(
    contract: dict[str, Any],
    gate_info: dict[str, Any],
) -> str:
    """Format concise structured handoff details for Lead completion notifications."""
    parts: list[str] = []
    if gate_info.get("downgraded"):
        parts.append(f" [{gate_info['reason']}]")
    ver = contract.get("verification") or {}
    if ver.get("cmd"):
        parts.append(f" Verified: {ver['cmd']} (exit {ver.get('exit_code')}).")
    if contract.get("files"):
        parts.append(f" Files: {', '.join(contract['files'])}.")
    if contract.get("next"):
        parts.append(f" Next: {contract['next']}.")
    return "".join(parts)


def _format_bead_comment_line(comment: Any, *, max_chars: int = BEAD_PICKUP_COMMENT_CHARS) -> str:
    if isinstance(comment, dict):
        author = str(comment.get("author") or "").strip()
        text = str(comment.get("text") or comment.get("body") or "").strip()
        line = f"[{author}] {text}" if (author and text) else (text or author)
    else:
        line = str(comment or "").strip()
    if not line:
        return ""
    if len(line) > max_chars:
        return line[: max(1, max_chars - 3)].rstrip() + "..."
    return line


def format_bead_current_state(
    bead_id: str,
    bead: dict[str, Any] | None = None,
    *,
    latest_handoff: dict[str, Any] | None = None,
    max_comments: int = BEAD_PICKUP_COMMENT_LIMIT,
    max_comment_chars: int = BEAD_PICKUP_COMMENT_CHARS,
    max_total_chars: int = BEAD_PICKUP_TOTAL_CHARS,
) -> str:
    """Format a bead's latest structured handoff and bounded recent comments as its current state."""
    clean_bead = (bead_id or "").strip()
    if not clean_bead:
        return ""

    blocks: list[str] = []
    if isinstance(latest_handoff, dict):
        ho_bead = str(latest_handoff.get("bead_id") or "").strip()
        if not ho_bead or ho_bead == clean_bead:
            ho_lines: list[str] = []
            outcome = str(latest_handoff.get("outcome") or "").strip()
            agent = str(latest_handoff.get("agent") or "").strip()
            if outcome:
                ho_lines.append(f"- Outcome: {outcome}" + (f" (agent: {agent})" if agent else ""))
            ver = latest_handoff.get("verification")
            if isinstance(ver, dict) and str(ver.get("cmd") or "").strip():
                ver_cmd = str(ver.get("cmd") or "").strip()
                ver_ec = ver.get("exit_code")
                ec_str = str(ver_ec) if ver_ec is not None else "pending"
                ho_lines.append(f"- Verification: {ver_cmd} (exit {ec_str})")
            files = [str(f).strip() for f in (latest_handoff.get("files") or []) if str(f).strip()]
            if files:
                ho_lines.append(f"- Files: {', '.join(files)}")
            artifacts = [str(a).strip() for a in (latest_handoff.get("artifacts") or []) if str(a).strip()]
            if artifacts:
                ho_lines.append(f"- Artifacts: {', '.join(artifacts)}")
            next_step = str(latest_handoff.get("next") or "").strip()
            if next_step:
                ho_lines.append(f"- Next: {next_step}")
            if ho_lines:
                blocks.append("Latest Handoff:\n" + "\n".join(ho_lines))

    raw_comments = (bead or {}).get("comments") if isinstance(bead, dict) else None
    if isinstance(raw_comments, list) and raw_comments:
        formatted_all = [
            ln for ln in (_format_bead_comment_line(c, max_chars=max_comment_chars) for c in raw_comments) if ln
        ]
        if formatted_all:
            eff_limit = max(1, int(max_comments))
            recent = formatted_all[-eff_limit:]
            header = (
                f"Recent Comments (latest {len(recent)} of {len(formatted_all)}):"
                if len(formatted_all) > len(recent)
                else "Recent Comments:"
            )
            blocks.append(header + "\n" + "\n".join(f"- {ln}" for ln in recent))

    if not blocks:
        return ""
    text = f"=== BEAD CURRENT STATE ({clean_bead}) ===\n" + "\n\n".join(blocks)
    if len(text) > max_total_chars:
        text = text[: max(1, max_total_chars - 16)].rstrip() + "\n... [truncated]"
    return text
