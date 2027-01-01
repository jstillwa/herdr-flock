"""Sync HTTP client facade composing HubTransport and domain sub-clients."""

from __future__ import annotations

from typing import Any, Self

import httpx

from herdr_team._hub_client_automation import (
    AutomationsClient,
    ChainsClient,
    RunbooksClient,
    WebhooksClient,
)
from herdr_team._hub_client_base import HubResource, HubTransport, bind_client_delegators
from herdr_team._hub_client_core import (
    LeasesClient,
    MessagesClient,
    QuestionsClient,
    RunsClient,
)
from herdr_team._hub_client_ops import (
    CopilotClient,
    MergeQueueClient,
    ResourcesClient,
)
from herdr_team.core.errors import HubError
from herdr_team.identity import IDENTITY_VERSION


class HubClient:
    """Sync HTTP client facade composing HubTransport and domain resource clients."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._transport = HubTransport(base_url, token, timeout=timeout, transport=transport)
        self.base_url = self._transport.base_url
        req = self._request
        self.runs = RunsClient(req)
        self.messages = MessagesClient(req)
        self.questions = QuestionsClient(req)
        self.leases = LeasesClient(req)
        self.automations = AutomationsClient(req)
        self.webhooks = WebhooksClient(req)
        self.chains = ChainsClient(req)
        self.runbooks = RunbooksClient(req)
        self.merge_queue = MergeQueueClient(req)
        self.copilot = CopilotClient(req)
        self.resources = ResourcesClient(req)

    @property
    def _client(self) -> httpx.Client:
        return self._transport._client

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self._transport.send(
            method,
            path,
            params=params,
            json_body=json_body,
            headers=headers,
        )

    @staticmethod
    def _raise_for_error(resp: httpx.Response) -> None:
        HubTransport.raise_for_error(resp)

    @staticmethod
    def _decode_json(resp: httpx.Response) -> Any:
        return HubTransport.decode_json(resp)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        resp = self._send(method, path, params=params, json_body=json_body)
        return self._transport.handle_response(resp)

    # --- System, health, identity, settings, and shepherd lease endpoints ---

    def healthz(self) -> dict[str, Any]:
        return self._request("GET", "/healthz")

    def check_identity_compatibility(self) -> dict[str, Any]:
        """Verify hub /healthz advertises a compatible identity_version."""
        health = self.healthz()
        ver = health.get("identity_version")
        if ver != IDENTITY_VERSION:
            raise HubError(
                426,
                f"incompatible_identity_version: hub reported {ver!r}, expected {IDENTITY_VERSION}; upgrade hub or CLI",
                payload=health,
            )
        return health

    def list_identity_repairs(
        self,
        *,
        status: str | None = None,
        entity_type: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if status is not None:
            params["status"] = status
        if entity_type is not None:
            params["entity_type"] = entity_type
        return self._request("GET", "/identity/repairs", params=params)

    def preview_identity_repairs(
        self,
        mappings: list[dict[str, Any]] | None = None,
        *,
        auto_prove: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/identity/repairs/preview",
            json_body={"mappings": list(mappings or []), "auto_prove": bool(auto_prove)},
        )

    def apply_identity_repairs(
        self,
        mappings: list[dict[str, Any]] | None = None,
        *,
        auto_prove: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/identity/repairs/apply",
            json_body={"mappings": list(mappings or []), "auto_prove": bool(auto_prove)},
        )

    def get_snapshot(self) -> dict[str, Any]:
        return self._request("GET", "/snapshot")

    def get_updates(self) -> dict[str, Any]:
        return self._request("GET", "/updates")

    def check_updates(self, *, force: bool = False) -> dict[str, Any]:
        return self._request("POST", "/updates/check", json_body={"force": bool(force)})

    def get_activity(self) -> dict[str, Any]:
        return self._request("GET", "/activity")

    def get_settings(self) -> dict[str, Any]:
        return self._request("GET", "/settings")

    def update_settings(
        self,
        *,
        max_concurrent_runs: int | None = None,
        idle_watchdog_sec: int | None = None,
        working_watchdog_sec: int | None = None,
        lead_working_watchdog_sec: int | None = None,
        loop_watchdog_count: int | None = None,
        lead_loop_watchdog_count: int | None = None,
        bead_lease_sec: int | None = None,
        breaker_interrupt_sec: int | None = None,
        breaker_release_sec: int | None = None,
        stall_watchdog_sec: int | None = None,
        stall_auto_interrupt: bool | None = None,
        protocol_reinject_tokens: int | None = None,
        protocol_reinject_on_compact: bool | None = None,
        lead_bead_notices: bool | None = None,
        triage_escalate_after_sec: int | None = None,
        shepherd: dict[str, Any] | None = None,
        repo_main_branches: dict[str, str | None] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if max_concurrent_runs is not None:
            body["max_concurrent_runs"] = max_concurrent_runs
        if idle_watchdog_sec is not None:
            body["idle_watchdog_sec"] = idle_watchdog_sec
        if working_watchdog_sec is not None:
            body["working_watchdog_sec"] = working_watchdog_sec
        if lead_working_watchdog_sec is not None:
            body["lead_working_watchdog_sec"] = lead_working_watchdog_sec
        if loop_watchdog_count is not None:
            body["loop_watchdog_count"] = loop_watchdog_count
        if lead_loop_watchdog_count is not None:
            body["lead_loop_watchdog_count"] = lead_loop_watchdog_count
        if bead_lease_sec is not None:
            body["bead_lease_sec"] = bead_lease_sec
        if breaker_interrupt_sec is not None:
            body["breaker_interrupt_sec"] = breaker_interrupt_sec
        if breaker_release_sec is not None:
            body["breaker_release_sec"] = breaker_release_sec
        if stall_watchdog_sec is not None:
            body["stall_watchdog_sec"] = stall_watchdog_sec
        if stall_auto_interrupt is not None:
            body["stall_auto_interrupt"] = bool(stall_auto_interrupt)
        if protocol_reinject_tokens is not None:
            body["protocol_reinject_tokens"] = protocol_reinject_tokens
        if protocol_reinject_on_compact is not None:
            body["protocol_reinject_on_compact"] = bool(protocol_reinject_on_compact)
        if lead_bead_notices is not None:
            body["lead_bead_notices"] = bool(lead_bead_notices)
        if triage_escalate_after_sec is not None:
            body["triage_escalate_after_sec"] = triage_escalate_after_sec
        if shepherd is not None:
            body["shepherd"] = shepherd
        if repo_main_branches is not None:
            body["repo_main_branches"] = repo_main_branches
        return self._request("PATCH", "/settings", json_body=body)

    def reconcile(self, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request("POST", "/reconcile", json_body=snapshot)

    def acquire_shepherd_lease(
        self,
        *,
        owner: str = "client",
        machine: str = "",
        lease_sec: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"owner": owner, "machine": machine}
        if lease_sec is not None:
            body["lease_sec"] = lease_sec
        return self._request("POST", "/shepherd/lease/acquire", json_body=body)

    def release_shepherd_lease(
        self,
        *,
        claim_token: str,
        terminal_addr: str = "",
        machine: str = "",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/shepherd/lease/release",
            json_body={
                "claim_token": claim_token,
                "terminal_addr": terminal_addr,
                "machine": machine,
            },
        )


_CLIENT_FACADE_SPECS: tuple[tuple[str, type[Any], tuple[str | tuple[str, str], ...]], ...] = (
    (
        "runs",
        RunsClient,
        (
            "create_run_intent",
            "list_runs",
            "get_run",
            "update_run",
            "hop",
            "stop_run",
            "prepare_protocol_refresh",
            "ack_protocol_refresh",
            "seed_resumed_run_watermarks",
            "create_handoff",
            "list_handoffs",
        ),
    ),
    (
        "messages",
        MessagesClient,
        (
            "list_messages",
            "post_message",
            "update_message",
            "claim_message",
            "ack_message",
            "delete_message",
            "retarget_delivery",
        ),
    ),
    (
        "questions",
        QuestionsClient,
        (
            "list_questions",
            "get_question",
            "create_question",
            "answer_question",
        ),
    ),
    (
        "leases",
        LeasesClient,
        (
            "list_bead_leases",
            "get_bead_lease",
            "acquire_bead_lease",
            "renew_bead_lease",
            "release_bead_lease",
        ),
    ),
    (
        "automations",
        AutomationsClient,
        (
            "list_automations",
            "create_automation",
            "create_wave_automation",
            "update_automation",
            "delete_automation",
            "run_automation",
            "list_automation_runs",
        ),
    ),
    (
        "webhooks",
        WebhooksClient,
        (
            "list_webhooks",
            "create_webhook",
            "update_webhook",
            "rotate_webhook_secret",
            "delete_webhook",
            "list_webhook_events",
            "approve_webhook_event",
            "reject_webhook_event",
        ),
    ),
    (
        "chains",
        ChainsClient,
        (
            "list_chains",
            "create_chain",
            "update_chain",
            "delete_chain",
            "trigger_chain",
            "list_chain_runs",
            "advance_chain_run",
            "stop_chain_run",
        ),
    ),
    (
        "runbooks",
        RunbooksClient,
        (
            "list_runbooks",
            "get_runbook",
            "save_runbook",
            "update_runbook",
            "delete_runbook",
            "preview_runbook",
            "launch_runbook",
            "save_epic_as_runbook",
            "list_runbook_runs",
            "create_runbook_run",
        ),
    ),
    (
        "merge_queue",
        MergeQueueClient,
        (
            "list_merge_queue",
            "get_merge_queue_item",
            "enqueue_merge_queue",
            "process_merge_queue",
            "retry_merge_queue_item",
            "cancel_merge_queue_item",
            "set_repo_verify_cmds",
        ),
    ),
    (
        "copilot",
        CopilotClient,
        (
            "list_copilot_proposals",
            "create_copilot_proposal",
            "approve_copilot_proposal",
            "reject_copilot_proposal",
            "run_shepherd_triage",
            "generate_shepherd_digest",
            "run_shepherd_retro",
            "set_batch_watchdog_reports",
            "run_shepherd_memory_upkeep",
            "act_memory_upkeep_item",
        ),
    ),
    (
        "resources",
        ResourcesClient,
        (
            "list_context_rules",
            "create_context_rule",
            "update_context_rule",
            "delete_context_rule",
            "list_notes",
            "create_note",
            "delete_note",
            "list_teams",
            "get_team",
            "save_team",
            "delete_team",
            "list_agents",
            "get_agent",
            "save_agent",
            "delete_agent",
            "list_agent_state",
            "get_agent_state",
            "update_agent_state",
            "create_team_launch_batch",
            "get_team_launch_batch",
            "find_resumable_team_launch_batch",
            "update_team_launch_batch",
        ),
    ),
)

bind_client_delegators(HubClient, _CLIENT_FACADE_SPECS)

__all__ = ["HubClient", "HubError", "HubResource", "HubTransport"]
