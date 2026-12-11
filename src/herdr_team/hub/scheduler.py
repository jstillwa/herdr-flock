"""Automation schedule execution and webhook event dispatch."""

from __future__ import annotations

import logging
import sqlite3
import subprocess
from collections.abc import Callable
from typing import Any

from herdr_team.chains import dispatch_target_with_bead
from herdr_team.core.errors import _Conflict
from herdr_team.core.time import _utc_iso
from herdr_team.dispatch import dispatch_target
from herdr_team.herdr import (
    HcRunner,
    format_timeout_error,
    hc_send,
)
from herdr_team.herdr import (
    default_json_hc_runner as _default_hc_runner,
)
from herdr_team.herdr import (
    default_json_team_cli_runner as _default_team_cli_runner,
)
from herdr_team.hub.store_core import HubStore
from herdr_team.hub.wave import run_wave_automation, wave_has_pending_work
from herdr_team.identity import IdentityContext

logger = logging.getLogger("herdr_team.hub_server")


def _safe_update_webhook_event(
    store: HubStore,
    event_id: str,
    fields: dict[str, Any],
) -> dict[str, Any] | None:
    try:
        return store.update_webhook_event(event_id, fields)
    except sqlite3.ProgrammingError as exc:
        if "closed database" not in str(exc).lower():
            raise
        return None


def dispatch_webhook_event(
    store: HubStore,
    event_id: str,
    *,
    hc_runner: Callable[[list[str]], Any] | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    identity_resolver: Callable[[], IdentityContext | None] | None = None,
    bd_client: Any = None,
) -> dict[str, Any]:
    """Claim an approved webhook event into 'dispatching' and execute its target."""
    claim_state, event = store.claim_webhook_event_for_dispatch(event_id)
    if claim_state == "not_found" or event is None:
        raise RuntimeError(f"webhook_event_not_found: {event_id}")
    if claim_state != "ok":
        return event
    decided_at = event.get("decided_at") or _utc_iso()
    webhook = store.get_webhook(str(event["webhook_id"]))

    def fail_event(error: str) -> dict[str, Any]:
        updated = _safe_update_webhook_event(
            store, event_id, {"status": "failed", "error": error, "decided_at": decided_at}
        )
        return updated or event

    if webhook is None:
        return fail_event("webhook_not_found")
    if webhook.get("identity_state") == "unresolved":
        return fail_event("identity_unresolved: webhook target requires identity repair")

    eff_identity_ctx = identity_resolver() if identity_resolver is not None else identity_ctx
    if bool(webhook.get("ci_loop")) and not bool(event.get("escalated")):
        from herdr_team.ci_loop import process_ci_webhook_event

        try:
            return process_ci_webhook_event(
                store,
                webhook,
                event,
                hc_runner=hc_runner or _default_hc_runner,
                hc_sender=hc_sender or (lambda addr, body: hc_send(addr, body)),
                hub_machine=hub_machine,
                identity_ctx=eff_identity_ctx,
                bd_client=bd_client,
            )
        except subprocess.TimeoutExpired as exc:
            return fail_event(format_timeout_error(exc))
        except Exception as exc:
            return fail_event(str(exc))

    target_spec = {
        "target_mode": webhook["target_mode"],
        "agent": webhook["agent"],
        "team_slug": webhook["team_slug"],
        "bead_id": str(event.get("bead_id") or ""),
        "prompt": str(event.get("rendered_prompt") or ""),
        "machine": webhook["machine"],
        "repo": webhook["repo"],
        "project": webhook["project"],
        "bypass_permissions": webhook["bypass_permissions"],
        "allow_unscoped": bool(webhook.get("allow_unscoped", False)),
    }
    try:
        res = dispatch_target_with_bead(
            store,
            target_spec,
            hc_runner=hc_runner or _default_hc_runner,
            hc_sender=hc_sender or (lambda addr, body: hc_send(addr, body)),
            team_cli_runner=team_cli_runner or _default_team_cli_runner,
            hub_machine=hub_machine,
            identity_ctx=eff_identity_ctx,
            source_label="webhook",
        )
        updated = _safe_update_webhook_event(
            store,
            event_id,
            {
                "status": "dispatched",
                "run_id": str(res.get("run_id") or ""),
                "terminal": str(res.get("terminal") or ""),
                "summary": str(res.get("summary") or ""),
                "error": "",
                "decided_at": decided_at,
            },
        )
        return updated or event
    except subprocess.TimeoutExpired as exc:
        return fail_event(format_timeout_error(exc))
    except Exception as exc:
        return fail_event(str(exc))


def run_claimed_automation(
    store: HubStore,
    automation: dict[str, Any],
    *,
    ar: dict[str, Any],
    claim_token: str,
    automation_runner: Callable[[dict[str, Any]], Any] | None = None,
    bd_client: Any = None,
    hc_runner: Callable[[list[str]], Any] | None = None,
    cmd_runner: HcRunner | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    merge_runner: Callable[..., dict[str, Any]] | None = None,
    wave_seen_state: dict[str, dict[str, tuple[str, str, str]]] | None = None,
) -> dict[str, Any]:
    aid = str(automation["id"])
    ar_id = str(ar["id"])
    fields: dict[str, Any] = {
        "status": "failed",
        "error": "interrupted",
        "ended_at": _utc_iso(),
    }
    try:
        if str(automation.get("identity_state") or "canonical") == "unresolved":
            raise RuntimeError("identity_unresolved: automation target requires identity repair")
        if automation_runner is not None:
            res = automation_runner(automation)
        elif str(automation.get("kind") or "schedule").strip().lower() == "wave":
            res = run_wave_automation(
                store,
                automation,
                bd_client=bd_client,
                hc_runner=hc_runner,  # type: ignore[arg-type]
                cmd_runner=cmd_runner,
                team_cli_runner=team_cli_runner or _default_team_cli_runner,
                hub_machine=hub_machine,
                identity_ctx=identity_ctx,
                merge_runner=merge_runner,
                seen_state=wave_seen_state,
            )
        elif str(automation.get("target_mode") or "").strip().lower() == "shepherd_digest":
            from herdr_team.shepherd_copilot import generate_shepherd_digest

            note = generate_shepherd_digest(
                store,
                bd_client=bd_client,
                project=str(automation.get("project") or ""),
                prompt=str(automation.get("prompt") or ""),
            )
            res = {
                "run_id": "",
                "terminal": "",
                "bead_id": "",
                "summary": f"Digest created ({note['id']}): {note['title']}",
            }
        elif str(automation.get("target_mode") or "").strip().lower() == "shepherd_memory_upkeep":
            from herdr_team._memory_upkeep import run_memory_upkeep_pass

            upkeep = run_memory_upkeep_pass(
                store,
                project=str(automation.get("project") or ""),
                repo=str(automation.get("repo") or ""),
                prompt=str(automation.get("prompt") or ""),
            )
            prop = upkeep.get("proposal")
            res = {
                "run_id": "",
                "terminal": "",
                "bead_id": "",
                "summary": str(
                    upkeep.get("summary")
                    or (f"Memory upkeep proposed ({prop['id']})" if prop else "Memory upkeep: all current")
                ),
            }
        else:
            res = dispatch_target(
                store,
                automation,
                hc_runner=hc_runner or _default_hc_runner,
                hc_sender=hc_sender or (lambda addr, body: hc_send(addr, body)),
                team_cli_runner=team_cli_runner or _default_team_cli_runner,
                hub_machine=hub_machine,
                identity_ctx=identity_ctx,
                source_label="automation",
            )
        run_id = ""
        terminal = ""
        bead_id = ""
        summary = ""
        if isinstance(res, dict):
            run_id = str(res.get("run_id") or "")
            terminal = str(res.get("terminal") or "")
            bead_id = str(res.get("bead_id") or "")
            summary = str(res.get("summary") or "")
        elif res is not None:
            summary = str(res)
        fields = {
            "status": "succeeded",
            "run_id": run_id,
            "terminal": terminal,
            "bead_id": bead_id,
            "summary": summary,
            "ended_at": _utc_iso(),
        }
    except subprocess.TimeoutExpired as exc:
        fields = {
            "status": "failed",
            "error": format_timeout_error(exc),
            "ended_at": _utc_iso(),
        }
    except Exception as exc:
        fields = {
            "status": "failed",
            "error": str(exc),
            "ended_at": _utc_iso(),
        }
    finally:
        try:
            updated = store.finish_automation_run(
                aid,
                ar_id,
                claim_token=claim_token,
                fields=fields,
            )
        except sqlite3.ProgrammingError as exc:
            if "closed database" not in str(exc).lower():
                raise
            updated = None
    return updated or ar


def run_automation_now(
    store: HubStore,
    automation: dict[str, Any],
    *,
    automation_runner: Callable[[dict[str, Any]], Any] | None = None,
    bd_client: Any = None,
    hc_runner: Callable[[list[str]], Any] | None = None,
    cmd_runner: HcRunner | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    trigger_source: str = "manual",
    merge_runner: Callable[..., dict[str, Any]] | None = None,
    wave_seen_state: dict[str, dict[str, tuple[str, str, str]]] | None = None,
) -> dict[str, Any]:
    status, payload = store.claim_automation_run(
        str(automation["id"]),
        trigger_source=trigger_source,
    )
    if status == "invalid_schedule" and payload is not None:
        return payload
    if status == "not_found":
        raise LookupError("automation_not_found")
    if status != "ok" or payload is None:
        detail = "automation_already_running" if status == "already_running" else f"automation_{status}"
        raise _Conflict(detail)
    return run_claimed_automation(
        store,
        payload["automation"],
        ar=payload["automation_run"],
        claim_token=payload["claim_token"],
        automation_runner=automation_runner,
        bd_client=bd_client,
        hc_runner=hc_runner,
        cmd_runner=cmd_runner,
        hc_sender=hc_sender,
        team_cli_runner=team_cli_runner,
        hub_machine=hub_machine,
        identity_ctx=identity_ctx,
        merge_runner=merge_runner,
        wave_seen_state=wave_seen_state,
    )


def run_due_automations(
    store: HubStore,
    automation_runner: Callable[[dict[str, Any]], Any] | None = None,
    *,
    bd_client: Any = None,
    hc_runner: Callable[[list[str]], Any] | None = None,
    cmd_runner: HcRunner | None = None,
    hc_sender: Callable[[str, str], Any] | None = None,
    team_cli_runner: Callable[[list[str]], Any] | None = None,
    hub_machine: str = "local",
    identity_ctx: IdentityContext | None = None,
    merge_runner: Callable[..., dict[str, Any]] | None = None,
    wave_seen_state: dict[str, dict[str, tuple[str, str, str]]] | None = None,
) -> list[dict[str, Any]]:
    now_iso = _utc_iso()
    due = store.list_due_automations(now_iso)
    seen_ids = {str(a["id"]) for a in due}
    if bd_client is not None:
        for wave_auto in store.list_enabled_wave_automations(now_iso):
            if str(wave_auto["id"]) in seen_ids:
                continue
            try:
                if wave_has_pending_work(store, wave_auto, bd_client=bd_client, seen_state=wave_seen_state):
                    due.append(wave_auto)
                    seen_ids.add(str(wave_auto["id"]))
            except Exception:
                logger.exception("Wave precheck %s failed unexpectedly", wave_auto.get("id"))
    results: list[dict[str, Any]] = []
    for auto in due:
        is_wave = str(auto.get("kind") or "schedule").strip().lower() == "wave"
        try:
            status, payload = store.claim_automation_run(
                str(auto["id"]),
                trigger_source=("wave" if is_wave else "schedule"),
            )
            if status == "invalid_schedule" and payload is not None:
                results.append(payload)
                continue
            if status != "ok" or payload is None:
                continue
            results.append(
                run_claimed_automation(
                    store,
                    payload["automation"],
                    ar=payload["automation_run"],
                    claim_token=payload["claim_token"],
                    automation_runner=automation_runner,
                    bd_client=bd_client,
                    hc_runner=hc_runner,
                    cmd_runner=cmd_runner,
                    hc_sender=hc_sender,
                    team_cli_runner=team_cli_runner,
                    hub_machine=hub_machine,
                    identity_ctx=identity_ctx,
                    merge_runner=merge_runner,
                    wave_seen_state=wave_seen_state,
                )
            )
        except Exception:
            logger.exception("Scheduled automation %s failed unexpectedly", auto.get("id"))
    return results
