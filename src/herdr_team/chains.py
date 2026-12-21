"""Conditional workflow chains (e.g. review pass -> lint -> verifier) with cycle and hop limits."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

from herdr_team.core.errors import _BadRequest, _parse_bool
from herdr_team.core.identifiers import validate_bead_id
from herdr_team.core.time import _utc_iso
from herdr_team.dispatch import (
    _resolve_dispatch_cli_machine,
    build_team_launch_cmd,
    build_temp_spawn_cmd,
    dispatch_target,
    validate_dispatch_target,
)
from herdr_team.herdr import (
    default_json_hc_runner as _default_hc_runner,
)
from herdr_team.herdr import (
    default_json_team_cli_runner as _default_team_cli_runner,
)
from herdr_team.identity import IdentityContext, validate_durable_machine

logger = logging.getLogger(__name__)

_CHAIN_TRIGGER_EVENTS = frozenset({"bead.review", "bead.done", "bead.failed", "ci.failed", "manual"})
_CHAIN_TERMINAL_TARGETS = frozenset({"complete", "escalate", "stop"})
_STEP_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
_DEFAULT_STEP_PROMPT = (
    "Chain '{{chain}}' step '{{step}}' for bead {{bead_id}} (previous: {{prev_step}}, outcome: {{outcome}})."
)


def validate_chain_steps(
    raw_steps: Any,
    *,
    strict_identity: bool = False,
) -> list[dict[str, Any]]:
    """Validate and normalize a conditional chain's ordered step list."""
    parsed = raw_steps
    if isinstance(raw_steps, str):
        try:
            parsed = json.loads(raw_steps)
        except ValueError as exc:
            raise _BadRequest(f"invalid_steps_json: {exc}") from exc
    if not isinstance(parsed, list) or not parsed:
        raise _BadRequest("steps must be a non-empty list")
    if len(parsed) > 32:
        raise _BadRequest("steps must contain at most 32 items")

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(parsed):
        if not isinstance(item, Mapping):
            raise _BadRequest(f"steps[{idx}] must be an object")
        step_id = str(item.get("id") or "").strip()
        if not step_id or not _STEP_ID_RE.fullmatch(step_id):
            raise _BadRequest(f"steps[{idx}].id invalid: '{step_id}'")
        if step_id in _CHAIN_TERMINAL_TARGETS:
            raise _BadRequest(f"steps[{idx}].id cannot use reserved name '{step_id}'")
        if step_id in seen_ids:
            raise _BadRequest(f"duplicate step id '{step_id}'")
        seen_ids.add(step_id)

        step_name = str(item.get("name") or step_id).strip() or step_id
        raw_mode = item.get("target_mode")
        if raw_mode is not None and not isinstance(raw_mode, str):
            raise _BadRequest(f"steps[{idx}].target_mode_must_be_string")
        target_mode, agent, team_slug, _ = validate_dispatch_target(
            raw_mode,
            str(item.get("agent") or ""),
            str(item.get("team_slug") or ""),
            "",
            default_mode="temp",
            allow_default=True,
        )
        raw_machine = item.get("machine")
        if raw_machine is not None and not isinstance(raw_machine, str):
            raise _BadRequest(f"steps[{idx}].machine_must_be_string")
        machine = str(raw_machine or "").strip()
        if strict_identity and machine:
            machine = validate_durable_machine(machine, field_name=f"steps[{idx}].machine")
        bypass = _parse_bool(item.get("bypass_permissions"), f"steps[{idx}].bypass_permissions", default=False)
        raw_prompt = item.get("prompt_template")
        if raw_prompt is not None and not isinstance(raw_prompt, str):
            raise _BadRequest(f"steps[{idx}].prompt_template_must_be_string")
        on_pass = str(item.get("on_pass") or "").strip()
        on_fail = str(item.get("on_fail") or "").strip()
        normalized.append(
            {
                "id": step_id,
                "name": step_name,
                "target_mode": target_mode,
                "agent": agent,
                "team_slug": team_slug,
                "machine": machine,
                "bypass_permissions": bypass,
                "prompt_template": str(raw_prompt if raw_prompt is not None else _DEFAULT_STEP_PROMPT),
                "on_pass": on_pass,
                "on_fail": on_fail,
            }
        )

    for idx, step in enumerate(normalized):
        for edge_name in ("on_pass", "on_fail"):
            target = step[edge_name]
            if not target:
                continue
            if target in _CHAIN_TERMINAL_TARGETS or target in seen_ids:
                continue
            raise _BadRequest(f"steps[{idx}].{edge_name} references unknown step '{target}'")

    return normalized


def validate_trigger_event(raw: Any) -> str:
    clean = str(raw or "bead.review").strip().lower()
    if clean not in _CHAIN_TRIGGER_EVENTS:
        raise _BadRequest(f"invalid_trigger_event: '{clean}'")
    return clean


def compute_handoff_verdict(
    *,
    outcome: str = "review",
    requested_outcome: str = "",
    verification: Mapping[str, Any] | None = None,
) -> str:
    """Derive `'pass'` or `'fail'` from a handoff record."""
    clean_out = str(outcome or "").strip().lower()
    clean_req = str(requested_outcome or "").strip().lower()
    if clean_out in ("failed", "needs-human") or clean_req in ("failed", "needs-human"):
        return "fail"
    if isinstance(verification, Mapping):
        cmd = str(verification.get("cmd") or "").strip()
        exit_code = verification.get("exit_code")
        if cmd and isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
            return "fail"
    return "pass"


def resolve_next_chain_step(
    steps: list[dict[str, Any]],
    current_step_id: str,
    verdict: str,
) -> tuple[dict[str, Any] | None, str]:
    """Return `(current_step, next_target)` where `next_target` is a step ID or terminal keyword."""
    idx = next((i for i, s in enumerate(steps) if s.get("id") == current_step_id), -1)
    if idx < 0:
        return None, "escalate"
    cur = steps[idx]
    if str(verdict).strip().lower() == "fail":
        explicit = str(cur.get("on_fail") or "").strip()
        return cur, explicit or "escalate"
    explicit = str(cur.get("on_pass") or "").strip()
    if explicit:
        return cur, explicit
    if idx + 1 < len(steps):
        return cur, str(steps[idx + 1]["id"])
    return cur, "complete"


def render_chain_step_prompt(
    template: str,
    *,
    chain_name: str,
    step: Mapping[str, Any],
    bead_id: str = "",
    branch: str = "",
    repo: str = "",
    project: str = "",
    outcome: str = "",
    prev_step: str = "",
    verdict: str = "",
) -> str:
    """Render a chain step prompt template with safe placeholder substitution."""
    eff_tpl = template if (template or "").strip() else _DEFAULT_STEP_PROMPT
    replacements = {
        "chain": chain_name,
        "step": str(step.get("name") or step.get("id") or ""),
        "step_id": str(step.get("id") or ""),
        "bead_id": bead_id or "",
        "branch": branch or "",
        "repo": repo or "",
        "project": project or "",
        "outcome": outcome or "",
        "prev_step": prev_step or "(trigger)",
        "verdict": verdict or "",
    }
    return re.sub(
        r"\{\{(chain|step|step_id|bead_id|branch|repo|project|outcome|prev_step|verdict)\}\}",
        lambda m: replacements[m.group(1)],
        eff_tpl,
    )


def _escalate_chain_bead(
    bd_client: Any,
    *,
    bead_id: str,
    chain_name: str,
    reason: str,
) -> None:
    if bd_client is None or not bead_id:
        return
    if callable(getattr(bd_client, "get_issue", None)):
        try:
            try:
                issue = bd_client.get_issue(bead_id, include_comments=False)
            except TypeError:
                issue = bd_client.get_issue(bead_id)
            if isinstance(issue, dict) and str(issue.get("status") or "").strip().lower() == "closed":
                return
        except Exception as exc:
            logger.debug("Chain escalation get_issue failed for %s: %s", bead_id, exc)
    try:
        bd_client.add_label(bead_id, "stage:needs-human")
    except Exception as exc:
        logger.debug("Chain escalation add_label failed for %s: %s", bead_id, exc)
    try:
        bd_client.add_comment(bead_id, f"Chain '{chain_name}' escalated: {reason}")
    except Exception as exc:
        logger.debug("Chain escalation add_comment failed for %s: %s", bead_id, exc)


def dispatch_target_with_bead(
    store: Any,
    target_spec: Mapping[str, Any],
    *,
    hc_runner: Callable[[list[str]], Any],
    hc_sender: Callable[[str, str], Any],
    team_cli_runner: Callable[[list[str]], Any],
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    source_label: str = "chain",
) -> dict[str, Any]:
    """Dispatch `target_spec`, forwarding optional `bead_id` to `team spawn` / `team teams launch`."""
    spec = dict(target_spec)
    bead_id = str(spec.get("bead_id") or "").strip()
    target_mode = str(spec.get("target_mode") or "temp").strip().lower()
    if not bead_id or target_mode == "persistent":
        return dispatch_target(
            store,
            spec,
            hc_runner=hc_runner,
            hc_sender=hc_sender,
            team_cli_runner=team_cli_runner,
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            source_label=source_label,
        )

    bead_id = validate_bead_id(bead_id)
    strict = bool(getattr(store, "strict_identity", False))
    machine = _resolve_dispatch_cli_machine(
        str(spec.get("machine") or ""),
        identity_ctx=identity_ctx,
        strict_identity=strict,
    )
    prompt = str(spec.get("prompt") or "").strip()
    repo = str(spec.get("repo") or "").strip()
    project = str(spec.get("project") or "").strip()
    bypass = bool(spec.get("bypass_permissions", False))

    if target_mode == "team":
        team_slug = str(spec.get("team_slug") or "").strip()
        cli_args = build_team_launch_cmd(
            team_slug,
            prompt,
            bead_id=bead_id,
            machine=machine,
            repo=repo,
            project=project,
            bypass_permissions=bypass,
        )
        res = team_cli_runner(cli_args)
        runs = res.get("runs") or []
        reused = res.get("reused") or []
        first_terminal = str(res.get("lead_terminal") or "")
        first_run_id = ""
        if runs and isinstance(runs[0], dict):
            r0 = runs[0]
            r0_run = r0.get("run") or {}
            if not first_terminal:
                first_terminal = str(r0.get("terminal") or r0_run.get("terminal") or "")
            first_run_id = str(r0_run.get("id") or r0.get("run_id") or "")
        elif reused and isinstance(reused[0], dict):
            if not first_terminal:
                first_terminal = str(reused[0].get("terminal") or "")
            first_run_id = str(reused[0].get("run_id") or "")
        mode_used = str(res.get("mode") or "")
        summary = (
            f"Launched team {team_slug}"
            + (f" ({mode_used})" if mode_used else "")
            + (f" -> {first_terminal}" if first_terminal else "")
        )
        return {"run_id": first_run_id, "terminal": first_terminal, "summary": summary}

    agent = str(spec.get("agent") or "").strip()
    cli_args = build_temp_spawn_cmd(
        agent,
        prompt,
        bead_id=bead_id,
        machine=machine,
        repo=repo,
        project=project,
        bypass_permissions=bypass,
    )
    res = team_cli_runner(cli_args)
    run_obj = res.get("run") or {}
    run_id = str(run_obj.get("id") or res.get("run_id") or "")
    terminal = str(res.get("terminal") or run_obj.get("terminal") or "")
    res_bead = str(run_obj.get("bead_id") or res.get("bead_id") or bead_id)
    summary = f"Spawned {agent}" + (f" ({terminal})" if terminal else "")
    return {"run_id": run_id, "terminal": terminal, "bead_id": res_bead, "summary": summary}


def dispatch_chain_step(
    store: Any,
    chain: Mapping[str, Any],
    chain_run: Mapping[str, Any],
    step: Mapping[str, Any],
    *,
    outcome: str = "",
    prev_step: str = "",
    verdict: str = "",
    expected_step_id: str | None = None,
    expected_hops: int | None = None,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
) -> dict[str, Any]:
    """Dispatch the current step of a chain run and update `current_run_id` (or escalate on failure)."""
    cr_id = str(chain_run["id"])
    fence_step = expected_step_id if expected_step_id is not None else str(chain_run.get("current_step_id") or "")
    fence_hops = (
        expected_hops
        if expected_hops is not None
        else (int(chain_run["hops"]) if chain_run.get("hops") is not None else None)
    )
    bead_id = str(chain_run.get("bead_id") or "").strip()
    branch = str(chain_run.get("branch") or "").strip()
    repo = str(chain_run.get("repo") or chain.get("repo") or "").strip()
    project = str(chain_run.get("project") or chain.get("project") or "").strip()
    prompt = render_chain_step_prompt(
        str(step.get("prompt_template") or ""),
        chain_name=str(chain.get("name") or chain["id"]),
        step=step,
        bead_id=bead_id,
        branch=branch,
        repo=repo,
        project=project,
        outcome=outcome,
        prev_step=prev_step,
        verdict=verdict,
    )
    target_spec = {
        "target_mode": step.get("target_mode") or "temp",
        "agent": step.get("agent") or "",
        "team_slug": step.get("team_slug") or "",
        "bead_id": bead_id,
        "prompt": prompt,
        "machine": str(step.get("machine") or chain.get("machine") or "").strip(),
        "repo": repo,
        "project": project,
        "bypass_permissions": bool(step.get("bypass_permissions", False)),
    }
    try:
        res = dispatch_target_with_bead(
            store,
            target_spec,
            hc_runner=hc_runner or _default_hc_runner,
            hc_sender=hc_sender or (lambda addr, body: None),
            team_cli_runner=team_cli_runner or _default_team_cli_runner,
            hub_machine=hub_machine,
            identity_ctx=identity_ctx,
            source_label="chain",
        )
        run_id = str(res.get("run_id") or "").strip()
        updated = store.update_chain_run(
            cr_id,
            {"current_run_id": run_id, "error": ""},
            expected_step_id=fence_step or None,
            expected_hops=fence_hops,
            expected_status="running",
        )
        if updated is None:
            logger.warning(
                "Skipped stale chain dispatch update for %s (expected step=%s hops=%s)",
                cr_id,
                fence_step,
                fence_hops,
            )
            return dict(chain_run)
        return updated
    except Exception as exc:
        err_msg = f"step '{step.get('id')}' dispatch failed: {exc}"
        updated = store.update_chain_run(
            cr_id,
            {
                "status": "failed",
                "error": err_msg,
                "ended_at": _utc_iso(),
            },
            expected_step_id=fence_step or None,
            expected_hops=fence_hops,
            expected_status="running",
        )
        if updated is None:
            logger.warning(
                "Skipped stale chain failure update for %s (expected step=%s hops=%s): %s",
                cr_id,
                fence_step,
                fence_hops,
                err_msg,
            )
            return dict(chain_run)
        _escalate_chain_bead(
            bd_client,
            bead_id=bead_id,
            chain_name=str(chain.get("name") or chain["id"]),
            reason=err_msg,
        )
        return updated


def advance_chain_run(
    store: Any,
    cr_id: str,
    *,
    verdict: str,
    outcome: str = "",
    run_id: str = "",
    note: str = "",
    dispatch_next: bool = True,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
    async_dispatcher: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any] | None:
    """Advance an active chain run, enforcing hop & cycle limits before dispatching next step."""
    clean_verdict = str(verdict or "").strip().lower()
    if clean_verdict not in ("pass", "fail"):
        raise _BadRequest(f"invalid_verdict: '{clean_verdict}'")

    outcome_state, payload = store.transition_chain_run_step(
        cr_id,
        verdict=clean_verdict,
        outcome=outcome,
        run_id=run_id,
        note=note,
    )
    if outcome_state == "not_found" or payload is None:
        return None
    updated_cr = payload["chain_run"]
    chain = payload["chain"]
    next_step = payload.get("next_step")
    if outcome_state in ("escalated", "halted"):
        _escalate_chain_bead(
            bd_client,
            bead_id=str(updated_cr.get("bead_id") or ""),
            chain_name=str(chain.get("name") or chain["id"]),
            reason=str(updated_cr.get("error") or f"step '{updated_cr.get('current_step_id')}' {outcome_state}"),
        )
        return updated_cr
    if outcome_state != "next_step" or next_step is None or not dispatch_next:
        return updated_cr

    step_ctx = {
        "chain": chain,
        "step": next_step,
        "outcome": outcome,
        "prev_step": str(payload.get("prev_step_id") or ""),
        "verdict": clean_verdict,
        "expected_step_id": str(updated_cr.get("current_step_id") or ""),
        "expected_hops": int(updated_cr.get("hops") or 0),
    }
    if async_dispatcher is not None:
        async_dispatcher(cr_id, step_ctx)
        return updated_cr
    return dispatch_chain_step(
        store,
        chain,
        updated_cr,
        next_step,
        outcome=outcome,
        prev_step=step_ctx["prev_step"],
        verdict=clean_verdict,
        expected_step_id=step_ctx["expected_step_id"],
        expected_hops=step_ctx["expected_hops"],
        hc_runner=hc_runner,
        hc_sender=hc_sender,
        team_cli_runner=team_cli_runner,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
        bd_client=bd_client,
    )


def handle_handoff_chains(
    store: Any,
    handoff: Mapping[str, Any],
    *,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    bd_client: Any = None,
    async_dispatcher: Callable[[str, dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Advance any matching active chain run for `bead_id`, or trigger matching chains on event."""
    bead_id = str(handoff.get("bead_id") or "").strip()
    if not bead_id:
        return []
    run_id = str(handoff.get("run_id") or "").strip()
    outcome = str(handoff.get("outcome") or "review").strip().lower()
    requested_outcome = str(handoff.get("requested_outcome") or "").strip().lower()
    project = str(handoff.get("project") or "").strip()
    verdict = compute_handoff_verdict(
        outcome=outcome,
        requested_outcome=requested_outcome,
        verification=handoff.get("verification"),
    )

    active = store.list_active_chain_runs_for_bead(bead_id)
    if active:
        matched: list[dict[str, Any]] = []
        for cr in active:
            cur_rid = str(cr.get("current_run_id") or "").strip()
            if cur_rid and run_id and cur_rid != run_id:
                continue
            matched.append(cr)
        if not matched and len(active) == 1 and not run_id:
            matched = active
        if matched:
            results: list[dict[str, Any]] = []
            for cr in matched:
                adv = advance_chain_run(
                    store,
                    str(cr["id"]),
                    verdict=verdict,
                    outcome=outcome,
                    run_id=run_id,
                    note=str(handoff.get("next_step") or ""),
                    hc_runner=hc_runner,
                    hc_sender=hc_sender,
                    team_cli_runner=team_cli_runner,
                    hub_machine=hub_machine,
                    identity_ctx=identity_ctx,
                    bd_client=bd_client,
                    async_dispatcher=async_dispatcher,
                )
                if adv is not None:
                    results.append(adv)
            return results

    trigger_name = f"bead.{outcome}"
    if trigger_name not in _CHAIN_TRIGGER_EVENTS:
        return []

    branch = ""
    repo = ""
    if run_id:
        run_rec = store.get_run(run_id)
        if run_rec is not None:
            branch = str(run_rec.get("branch") or "").strip()
            repo = str(run_rec.get("repo") or "").strip()
            if not project:
                project = str(run_rec.get("project") or "").strip()

    triggered: list[dict[str, Any]] = []
    for chain in store.list_matching_chains(trigger_event=trigger_name, project=project):
        if run_id and store.chain_run_seen_source_run(str(chain["id"]), bead_id, run_id):
            continue
        cr = store.start_chain_run(
            str(chain["id"]),
            bead_id=bead_id,
            project=project,
            branch=branch,
            repo=repo,
            source_run_id=run_id,
            outcome=outcome,
        )
        if cr is None:
            continue
        steps = chain.get("steps") or []
        if not steps:
            continue
        step0 = steps[0]
        step_ctx = {
            "chain": chain,
            "step": step0,
            "outcome": outcome,
            "prev_step": "(trigger)",
            "verdict": verdict,
            "expected_step_id": str(cr.get("current_step_id") or ""),
            "expected_hops": int(cr.get("hops") or 0),
        }
        if async_dispatcher is not None:
            async_dispatcher(str(cr["id"]), step_ctx)
            triggered.append(cr)
        else:
            triggered.append(
                dispatch_chain_step(
                    store,
                    chain,
                    cr,
                    step0,
                    outcome=outcome,
                    prev_step="(trigger)",
                    verdict=verdict,
                    expected_step_id=step_ctx["expected_step_id"],
                    expected_hops=step_ctx["expected_hops"],
                    hc_runner=hc_runner,
                    hc_sender=hc_sender,
                    team_cli_runner=team_cli_runner,
                    hub_machine=hub_machine,
                    identity_ctx=identity_ctx,
                    bd_client=bd_client,
                )
            )
    return triggered
