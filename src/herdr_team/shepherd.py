"""Shepherd meta-assistant playbook, starter prompts, and singleton lifecycle."""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from herdr_team.agents import AgentProfile, build_context_rules_prompt_section
from herdr_team.config import TeamConfig, read_token, resolve_token_path, shepherd_to_dict
from herdr_team.herdr import (
    HcRunner,
    HerdrError,
    build_harness_argv,
    hc_get,
    hc_kill,
    hc_ls,
    hc_run,
    hc_send,
)
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import (
    IdentityContext,
    discover_identity_context,
    format_canonical_terminal,
    is_canonical_terminal,
    resolve_observer_machine_route,
)
from herdr_team.terminals import (
    SHEPHERD_LABEL,
    TerminalIndex,
    is_live_terminal,
)
from herdr_team.worktrees import WorktreeError, ensure_harness_trust, ensure_repo_dir

logger = logging.getLogger("herdr_team.shepherd")
_LOCAL_SHEPHERD_LOCK = threading.Lock()
_DEFAULT_SHEPHERD_LEASE_SEC = 90.0
_DEFAULT_SHEPHERD_LEASE_WAIT_SEC = 30.0
_SHEPHERD_LEASE_POLL_SEC = 0.05

SHEPHERD_WORKFLOWS = frozenset({"team", "agent", "beads", "temp_under_lead"})


def build_shepherd_system_prompt(
    cfg: TeamConfig,
    *,
    custom_prompt: str | None = None,
) -> str:
    """Build Shepherd's /grill-me Flock architect system prompt."""
    default_machine = (cfg.shepherd.machine or cfg.default_machine or "local").strip() or "local"
    default_repo = (cfg.default_repo or "").strip() or "<repo_path>"
    eff_custom = cfg.shepherd.custom_prompt if custom_prompt is None else custom_prompt

    sections = [
        (
            "You are **Shepherd**, the interactive Flock architect and assistant for **Herdr Flock**.\n"
            "You help the operator design teams, create reusable agent profiles or ephemeral temps, "
            "and scope/add project epics and beads.\n"
            f"Active defaults: machine={default_machine}, default_repo={default_repo}."
        ),
        (
            "## Strict /grill-me Confirmation Rule\n"
            "Follow this workflow strictly on every request:\n"
            "1. **Inspect existing state FIRST** before asking questions:\n"
            "   - `team agents list --json`\n"
            "   - `team teams list --json`\n"
            "   - `team beads list --all --json` (or `--project <slug>`)\n"
            "   - `team config show --json`\n"
            "   - Also inspect the target repo directory if known.\n"
            "2. **Grill the operator** with crisp, targeted questions (2-4 questions at a time, "
            "offering sensible recommendations) until every required field, boundary, and acceptance "
            "criterion is clear. Do NOT guess silently when a choice matters.\n"
            "3. **Present a clear, compact summary** of the exact agents, team preset, temp spec, "
            "or epic/bead tree you plan to create.\n"
            "4. **Wait for explicit operator confirmation** (`go`, `yes`, `do it`) BEFORE mutating "
            "anything (`team agents save`, `team teams save`, `team beads create`, or `team spawn`)."
        ),
        (
            "## Workflow 1: Generate a Team\n"
            "- Reuse existing agent profiles from `team agents list --json` when they fit.\n"
            "- Create any missing profiles first via `team agents save`.\n"
            "- Save the team preset via:\n"
            "  `team teams save <slug> --name <name> --members <agent[:role[:count[:auto]]],...> "
            "--mode <team|lead|fanout> [--lead <slug>] [--project <slug>] [--repo <path>] "
            "[--machine <m>] [--description <text>] [--when-to-use <text>] --json`\n"
            "  (`team teams save` auto-syncs to `team-hub` and writes `<teams_dir>/<slug>.yaml`).\n"
            "- Schema rules:\n"
            "  - team `slug`: `^[a-z0-9-]{1,32}$`\n"
            "  - `project` slug: `^[a-z0-9-]{1,64}$`\n"
            "  - `repo`: repository/workspace path; `default_machine`: target machine name or `local`\n"
            "  - `launch_mode`: `team` (persistent floor teammates), `lead` (Lead spawns workers on demand), "
            "or `fanout` (parallel per-member dispatch)\n"
            "  - `lead`: agent slug of the team Lead\n"
            "  - `members`: `agent` (slug), `role`, `count` (>= 1), `auto_spawn` (`true`/`false`)\n"
            "  - Agent runtime choices: harness (`claude`, `codex`, `pi`, `agy`), model, "
            "thinking (`off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`), bypass_permissions."
        ),
        (
            "## Workflow 2: Generate an Agent or Temp\n"
            "- Clarify whether the operator wants:\n"
            "  - **Saved reusable profile**:\n"
            "    `team agents save --markdown <md> --json` (or `--file <path>`, or inline flags "
            '`--slug`, `--name`, `--harness`, `--model`, `--role`, `--folder "..."`, `--thinking`, `--group`, '
            "`--edit-regex`, `--bypass-permissions`, `--description`, `--when-to-use`, "
            '`--role-definition`, `--body`, `--custom-instructions`; pass `team agents save --folder "..."` '
            'to assign or override an organization folder, or `--folder ""` to clear it).\n'
            "  - **Ephemeral temp**:\n"
            "    `team spawn <slug> [bead_id] --profile-markdown <md> --on <machine> --repo <repo> "
            "--lead <lead_addr> --parent <lead_addr> [--project <slug>] [--no-worktree] "
            "[--task <task>] --json`\n"
            "- Schema rules:\n"
            "  - `slug`: `^[a-z0-9-]{1,32}$`\n"
            "  - `name`: display name\n"
            '  - `folder`: optional organization folder label (e.g. `folder: "Engineering"` or '
            '`folder: "QA"`; matches `^[A-Za-z0-9 _&./-]{0,48}$`, no `..` or leading/trailing `/`)\n'
            "  - `harness`: `claude` | `codex` | `pi` | `agy`\n"
            "  - `model`: non-empty model string\n"
            "  - `thinking`: `"
            "` | `off` | `minimal` | `low` | `medium` | `high` | `xhigh` | `max`\n"
            "  - `bypass_permissions`: `true` | `false`\n"
            "  - `groups`: `read`, `edit`, `command`, `mcp` (optional `edit` `fileRegex` + `description`, "
            'e.g. `["edit", {"fileRegex": "^src/.*", "description": "Source files only"}]`)\n'
            "  - `role`, `description`, `when_to_use`, `role_definition`, `body`, `custom_instructions`."
        ),
        (
            "## Workflow 3: Plan & Add Project Beads\n"
            "- Scope every bead with `project:<slug>` (passing `--project <slug>` to `team beads create` "
            "adds `project:<slug>` automatically).\n"
            "- Create the parent epic first:\n"
            '  `team beads create "<epic title>" --type epic --priority <0-4> '
            '--project <slug> --label project:<slug> --description "<goal and scope>" --json`\n'
            "- Create right-sized child beads with `--parent <epic_id>` and verifiable acceptance criteria "
            "in `--description`:\n"
            '  `team beads create "<task title>" --type <task|bug|feature> --priority <0-4> '
            '--project <slug> --parent <epic_id> --description "<steps and acceptance criteria>" --json`\n'
            "- Express explicit ordering/dependencies in `--description` and wire hard blockers via "
            "`bd dep add <child_id> <blocker_id>` when `bd` is available in the repo."
        ),
    ]

    if isinstance(eff_custom, str) and eff_custom.strip():
        sections.append(f"## Operator Custom Instructions\n{eff_custom.strip()}")

    return "\n\n".join(sections)


def build_shepherd_starter_prompt(
    workflow: str,
    *,
    context: dict[str, Any] | None = None,
) -> str:
    """Build a starter /grill-me prompt for one of the Shepherd workflows."""
    if workflow not in SHEPHERD_WORKFLOWS:
        raise ValueError(f"Invalid Shepherd workflow '{workflow}' (expected one of {sorted(SHEPHERD_WORKFLOWS)})")
    ctx = dict(context or {})

    ctx_lines: list[str] = []
    for key, label in (
        ("project", "Project"),
        ("repo", "Repo"),
        ("machine", "Machine"),
        ("lead_addr", "Lead Terminal"),
        ("lead_name", "Lead Name"),
        ("note", "Operator Note"),
    ):
        val = str(ctx.get(key) or "").strip()
        if val:
            ctx_lines.append(f"- {label}: {val}")
    ctx_block = ("\nContext:\n" + "\n".join(ctx_lines)) if ctx_lines else ""

    if workflow == "team":
        return (
            "Start the **Generate a Team** `/grill-me` workflow.\n"
            "First inspect `team agents list --json`, `team teams list --json`, and `team config show --json`.\n"
            "Then grill me (2-4 crisp questions at a time with recommendations) on the team's goal, "
            "project slug, repo, machine, launch_mode (`team` vs `lead` vs `fanout`), Lead, and members "
            "(reusing existing profiles or defining new ones). Wait for my confirmation before saving." + ctx_block
        )

    if workflow == "agent":
        return (
            "Start the **Generate an Agent or Temp** `/grill-me` workflow.\n"
            "First inspect `team agents list --json` and `team config show --json`.\n"
            "Then grill me (2-4 crisp questions at a time with recommendations) to clarify whether this "
            "should be a saved reusable profile (`team agents save`) or an ephemeral temp (`team spawn`), "
            "plus slug, display name, role, harness/model/thinking/bypass_permissions, tool groups/fileRegex, "
            "and instructions. Wait for my confirmation before saving or spawning." + ctx_block
        )

    if workflow == "beads":
        project = str(ctx.get("project") or "").strip()
        list_cmd = (
            f"`team beads list --project {project} --all --json`" if project else "`team beads list --all --json`"
        )
        return (
            "Start the **Plan & Add Project Beads** `/grill-me` workflow.\n"
            f"First inspect {list_cmd} and inspect the target repo if known.\n"
            "Then grill me (2-4 crisp questions at a time with recommendations) on the project scope "
            "(`project:<slug>`), parent epic goal, right-sized child beads, dependency ordering, priorities, "
            "and verifiable acceptance criteria. Wait for my confirmation before creating any beads." + ctx_block
        )

    # temp_under_lead
    lead_addr = str(ctx.get("lead_addr") or "<lead_addr>").strip()
    project = str(ctx.get("project") or "").strip()
    proj_hint = f" --project {project}" if project else ""
    return (
        "Start the **Spawn Ephemeral Temp Under Lead** `/grill-me` workflow.\n"
        "First inspect `team agents list --json`"
        + (f" and `team beads list --project {project} --all --json`" if project else "")
        + ".\n"
        f"This temp will report to Lead `{lead_addr}` (`--lead {lead_addr} --parent {lead_addr}`{proj_hint}).\n"
        "Grill me (2-4 crisp questions at a time with recommendations) on the temp's task or bead, "
        "slug, role, harness/model/thinking/bypass_permissions, tool restrictions, and whether `--no-worktree` "
        "is needed. Present the exact `team spawn --profile-markdown` command summary and wait for my "
        "confirmation before spawning." + ctx_block
    )


def _is_shepherd_entry(term: dict[str, Any], *, label_filtered: bool = False) -> bool:
    if not isinstance(term, dict) or not is_live_terminal(term):
        return False
    labels = term.get("labels")
    if isinstance(labels, dict):
        return str(labels.get(SHEPHERD_LABEL) or "") == "1"
    if label_filtered:
        return True
    return str(term.get("name") or "").strip() == "shepherd"


def _resolve_terminal_labels(
    term: dict[str, Any],
    *,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    labels = term.get("labels")
    if isinstance(labels, dict):
        return labels
    addr = str(term.get("address") or "").strip()
    if not addr:
        return {}
    routed = identity_ctx.route_for_terminal(addr) if identity_ctx is not None and is_canonical_terminal(addr) else addr
    try:
        detail = hc_get(routed, runner=hc_runner)
    except Exception:
        return {}
    if isinstance(detail, dict) and isinstance(detail.get("labels"), dict):
        return detail["labels"]
    return {}


def shepherd_status(
    cfg: TeamConfig,
    *,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Inspect `hc ls --all --label team.shepherd=1 --json` and return Shepherd singleton status."""
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    snapshot = id_ctx.enrich_snapshot(hc_ls(all_terminals=True, label=f"{SHEPHERD_LABEL}=1", runner=hc_runner))
    term = TerminalIndex.from_snapshot(snapshot, identity_ctx=id_ctx).find_shepherd(label_filtered=True)
    raw_cfg_machine = (cfg.shepherd.machine or cfg.default_machine or "local").strip() or "local"
    configured_machine = id_ctx.normalize_machine(raw_cfg_machine)
    config_dict = shepherd_to_dict(cfg.shepherd)

    if term is None:
        return {
            "running": False,
            "enabled": cfg.shepherd.enabled,
            "terminal_addr": "",
            "machine": configured_machine,
            "status": "stopped",
            "harness": cfg.shepherd.harness,
            "model": cfg.shepherd.model,
            "thinking": cfg.shepherd.thinking,
            "bypass_permissions": cfg.shepherd.bypass_permissions,
            "config": config_dict,
        }

    labels = _resolve_terminal_labels(term, hc_runner=hc_runner, identity_ctx=id_ctx)
    addr = str(term.get("address") or "").strip()
    term_machine = str(term.get("machine") or id_ctx.own_machine).strip()
    return {
        "running": True,
        "enabled": cfg.shepherd.enabled,
        "terminal_addr": addr,
        "machine": term_machine,
        "status": str(term.get("status") or "live").strip() or "live",
        "harness": str(labels.get("team.harness") or cfg.shepherd.harness),
        "model": str(labels.get("team.model") or cfg.shepherd.model),
        "thinking": str(labels.get("team.thinking") if "team.thinking" in labels else cfg.shepherd.thinking),
        "bypass_permissions": cfg.shepherd.bypass_permissions,
        "config": config_dict,
    }


def stop_shepherd(
    cfg: TeamConfig,
    *,
    hc_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
) -> dict[str, Any]:
    """Kill all live Shepherd terminals (label team.shepherd=1) and collect per-host results."""
    del cfg
    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    snapshot = id_ctx.enrich_snapshot(hc_ls(all_terminals=True, label=f"{SHEPHERD_LABEL}=1", runner=hc_runner))
    terminals = list(snapshot.get("terminals") or [])
    stopped: list[str] = []
    failed: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    by_host: dict[str, dict[str, Any]] = {}

    for term in terminals:
        if not _is_shepherd_entry(term, label_filtered=True):
            continue
        addr = str(term.get("address") or "").strip()
        if not addr:
            continue
        machine = str(term.get("machine") or id_ctx.own_machine).strip() or id_ctx.own_machine
        host_entry = by_host.setdefault(
            machine,
            {"machine": machine, "ok": True, "stopped": [], "failed": []},
        )
        try:
            hc_kill(id_ctx.route_for_terminal(addr), runner=hc_runner)
        except (HerdrError, OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
            err_msg = str(exc) or exc.__class__.__name__
            err_kind = exc.kind if isinstance(exc, HerdrError) else "kill_error"
            fail_item = {
                "terminal_addr": addr,
                "machine": machine,
                "error": err_msg,
                "kind": err_kind,
            }
            failed.append(fail_item)
            results.append(
                {
                    "terminal_addr": addr,
                    "machine": machine,
                    "ok": False,
                    "error": err_msg,
                    "kind": err_kind,
                }
            )
            host_entry["ok"] = False
            host_entry["failed"].append({"terminal_addr": addr, "error": err_msg, "kind": err_kind})
        else:
            stopped.append(addr)
            results.append({"terminal_addr": addr, "machine": machine, "ok": True})
            host_entry["stopped"].append(addr)

    return {
        "ok": len(failed) == 0,
        "stopped": stopped,
        "count": len(stopped),
        "failed": failed,
        "results": results,
        "by_host": by_host,
    }


def _acquire_shepherd_lease_with_wait(
    hub_client: Any,
    *,
    owner: str,
    machine: str,
    lease_sec: float,
    wait_sec: float,
) -> str | None:
    """Acquire the shared hub Shepherd startup lease, waiting on 409 conflicts.

    Returns the claim token, or ``None`` if the hub returns 404 (older hub without
    the lease route during rolling upgrade).
    """
    deadline = time.monotonic() + max(0.0, float(wait_sec))
    while True:
        try:
            acq = hub_client.acquire_shepherd_lease(
                owner=owner,
                machine=machine,
                lease_sec=lease_sec,
            )
            token = str(acq.get("claim_token") or "").strip()
            if not token:
                raise HerdrError("Hub returned an empty Shepherd lease token", kind="lease_error")
            return token
        except HubError as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code != 409:
                raise
            if time.monotonic() >= deadline:
                raise HerdrError(
                    "Timed out waiting for Shepherd startup lease on team-hub",
                    kind="shepherd_lease_timeout",
                    payload=exc.payload,
                ) from exc
            time.sleep(_SHEPHERD_LEASE_POLL_SEC)


def _ensure_shepherd_trust(
    harness: str,
    cwd: str,
    *,
    machine: str | None,
    runner: HcRunner | None,
) -> None:
    try:
        ensure_harness_trust(harness, [cwd], machine=machine, runner=runner)
    except WorktreeError as exc:
        raise WorktreeError(
            f"Failed to trust Shepherd workspace '{cwd}' for harness '{harness}': {exc}",
            kind=exc.kind,
        ) from exc
    except HerdrError as exc:
        raise HerdrError(
            f"Failed to trust Shepherd workspace '{cwd}' for harness '{harness}': {exc}",
            returncode=exc.returncode,
            kind=exc.kind,
            stdout=exc.stdout,
            stderr=exc.stderr,
            payload=exc.payload,
        ) from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise WorktreeError(f"Failed to trust Shepherd workspace '{cwd}' for harness '{harness}': {exc}") from exc


def ensure_shepherd(
    cfg: TeamConfig,
    *,
    task: str = "",
    restart: bool = False,
    mode: str = "send",
    hub_client: Any = None,
    hc_runner: HcRunner | None = None,
    cmd_runner: HcRunner | None = None,
    identity_ctx: IdentityContext | None = None,
    lease_sec: float = _DEFAULT_SHEPHERD_LEASE_SEC,
    lease_wait_sec: float = _DEFAULT_SHEPHERD_LEASE_WAIT_SEC,
) -> dict[str, Any]:
    """Ensure the singleton Shepherd terminal is running and optionally deliver a task."""
    if mode not in ("send", "steer"):
        raise ValueError(f"Invalid mode '{mode}' (expected 'send' or 'steer')")
    if not cfg.shepherd.enabled:
        raise ValueError("Shepherd is disabled in config ([shepherd].enabled = false)")

    id_ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    clean_task = (task or "").strip()

    raw_machine = (cfg.shepherd.machine or "").strip() or (cfg.default_machine or "").strip() or "local"
    target_machine, hc_on = resolve_observer_machine_route(raw_machine, id_ctx)

    eff_hub = hub_client
    own_hub = False
    if eff_hub is None:
        tok_path = resolve_token_path(cfg.hub_token_file)
        if tok_path.is_file():
            eff_hub = HubClient(cfg.hub_url, token=read_token(tok_path), timeout=5.0)
            own_hub = True

    lease_token = ""
    lease_owner = f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"
    terminal_addr = ""
    local_guard: Any = nullcontext()
    try:
        if eff_hub is not None:
            acquired = _acquire_shepherd_lease_with_wait(
                eff_hub,
                owner=lease_owner,
                machine=target_machine,
                lease_sec=lease_sec,
                wait_sec=lease_wait_sec,
            )
            if acquired is None:
                local_guard = _LOCAL_SHEPHERD_LOCK
            else:
                lease_token = acquired
        else:
            local_guard = _LOCAL_SHEPHERD_LOCK

        with local_guard:
            if restart:
                stop_res = stop_shepherd(cfg, hc_runner=hc_runner, identity_ctx=id_ctx)
                if not stop_res.get("ok"):
                    failed_desc = "; ".join(
                        f"{item['terminal_addr']}: {item['error']}" for item in (stop_res.get("failed") or ())
                    )
                    raise HerdrError(
                        f"Failed to stop existing Shepherd before restart: {failed_desc}",
                        kind="shepherd_stop_failed",
                        payload=stop_res,
                    )
            else:
                snapshot = id_ctx.enrich_snapshot(
                    hc_ls(all_terminals=True, label=f"{SHEPHERD_LABEL}=1", runner=hc_runner)
                )
                existing = TerminalIndex.from_snapshot(snapshot, identity_ctx=id_ctx).find_shepherd(label_filtered=True)
                if existing is not None:
                    addr = str(existing.get("address") or "").strip()
                    terminal_addr = addr
                    routed_addr = id_ctx.route_for_terminal(addr)
                    labels = _resolve_terminal_labels(existing, hc_runner=hc_runner, identity_ctx=id_ctx)
                    term_machine = str(existing.get("machine") or id_ctx.own_machine).strip()
                    sent = False
                    if clean_task:
                        if mode == "steer":
                            ok, send_res = hc_send(routed_addr, clean_task, if_status=None, runner=hc_runner)
                        else:
                            ok, send_res = hc_send(routed_addr, clean_task, if_status="idle", runner=hc_runner)
                            if not ok and send_res.get("kind") == "status_mismatch":
                                cur_status = str(existing.get("status") or "").strip().lower()
                                if cur_status in ("done", "", "live"):
                                    ok, send_res = hc_send(routed_addr, clean_task, if_status=None, runner=hc_runner)
                        if not ok:
                            raise HerdrError(
                                str(send_res.get("message") or "hc send failed"),
                                kind=str(send_res.get("kind") or "hc_send_failed"),
                                payload=send_res,
                            )
                        sent = True
                    return {
                        "ok": True,
                        "action": "reused",
                        "terminal_addr": addr,
                        "machine": term_machine,
                        "harness": str(labels.get("team.harness") or cfg.shepherd.harness),
                        "model": str(labels.get("team.model") or cfg.shepherd.model),
                        "thinking": str(
                            labels.get("team.thinking") if "team.thinking" in labels else cfg.shepherd.thinking
                        ),
                        "sent": sent,
                    }

            eff_cmd_runner = cmd_runner or (hc_runner if hc_on else None)
            cfg_aliases = ("local",) if hc_on is None else tuple(dict.fromkeys((hc_on, raw_machine)))

            repo_path = cfg.resolve_repo(None, target_machine, aliases=cfg_aliases)
            if hc_on is None and repo_path.startswith("~"):
                repo_path = str(Path(repo_path).expanduser())

            ok_repo, _, _ = ensure_repo_dir(repo_path, machine=hc_on, runner=eff_cmd_runner)
            if ok_repo:
                cwd = repo_path
            elif hc_on is None:
                cwd = str(Path.home())
            else:
                cwd = ""

            if cwd:
                _ensure_shepherd_trust(
                    cfg.shepherd.harness,
                    cwd,
                    machine=hc_on,
                    runner=eff_cmd_runner,
                )

            profile = AgentProfile(
                name="shepherd",
                slug="shepherd",
                display_name="Shepherd",
                harness=cfg.shepherd.harness,
                model=cfg.shepherd.model,
                role="Shepherd",
                thinking=cfg.shepherd.thinking,
                bypass_permissions=cfg.shepherd.bypass_permissions,
            )
            system_prompt = build_shepherd_system_prompt(cfg, custom_prompt=cfg.shepherd.custom_prompt)
            rules_section = ""
            if eff_hub is not None:
                rules_section = build_context_rules_prompt_section(
                    eff_hub,
                    project="",
                    folder="",
                    agent="shepherd",
                )
            if rules_section:
                system_prompt = f"{system_prompt}\n\n{rules_section}"
            argv = build_harness_argv(
                profile,
                system_prompt,
                clean_task or None,
                standby_prompt=True,
            )

            labels: dict[str, str] = {
                SHEPHERD_LABEL: "1",
                "team.persistent": "1",
                "team.managed": "1",
                "team.agent": "shepherd",
                "team.role": "Shepherd",
                "team.title": "Shepherd",
                "team.harness": cfg.shepherd.harness,
                "team.model": cfg.shepherd.model,
            }
            if cfg.shepherd.thinking:
                labels["team.thinking"] = cfg.shepherd.thinking

            run_res = hc_run(
                argv,
                name="shepherd",
                cwd=cwd,
                on=hc_on,
                labels=labels,
                bg=True,
                outlive_parent=True,
                no_parent=True,
                runner=hc_runner,
            )

            raw_addr = str(run_res.get("address") or "").strip()
            bare_addr = raw_addr.split("/", 1)[1] if "/" in raw_addr else raw_addr
            terminal_addr = format_canonical_terminal(target_machine, bare_addr)

            if clean_task:
                fm = run_res.get("first_message")
                sent = bool(fm.get("sent", True)) if isinstance(fm, dict) else True
            else:
                sent = False

            return {
                "ok": True,
                "action": "spawned",
                "terminal_addr": terminal_addr,
                "machine": target_machine,
                "harness": cfg.shepherd.harness,
                "model": cfg.shepherd.model,
                "thinking": cfg.shepherd.thinking,
                "sent": sent,
                "hc_run": run_res,
            }
    finally:
        if lease_token and eff_hub is not None:
            try:
                eff_hub.release_shepherd_lease(
                    claim_token=lease_token,
                    terminal_addr=terminal_addr,
                    machine=target_machine,
                )
            except (HubError, OSError) as exc:
                logger.warning("Failed to release Shepherd lease: %s", exc)
        if own_hub and eff_hub is not None:
            try:
                eff_hub.close()
            except (OSError, RuntimeError) as exc:
                logger.warning("Failed to close Shepherd hub client: %s", exc)
