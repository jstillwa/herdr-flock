"""Composed HubClient sub-clients for automations, webhooks, chains, and runbooks."""

from __future__ import annotations

from typing import Any

from herdr_team._hub_client_base import HubResource, RequestFn


class AutomationsClient:
    """Composed HTTP client for `/automations*` and `/automation-runs`."""

    def __init__(self, request: RequestFn) -> None:
        self._automations = HubResource(request, "/automations")
        self._automation_runs = HubResource(request, "/automation-runs")

    def list_automations(self) -> list[dict[str, Any]]:
        return self._automations.list()

    def create_automation(
        self,
        name: str,
        agent: str = "",
        prompt: str = "",
        *,
        machine: str = "",
        repo: str = "",
        interval_sec: int = 3600,
        enabled: bool = True,
        next_run_at: str | None = None,
        schedule_kind: str = "interval",
        schedule_spec: str = "",
        timezone: str = "UTC",
        target_mode: str = "temp",
        team_slug: str = "",
        project: str = "",
        bypass_permissions: bool = False,
        allow_unscoped: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": name,
            "agent": agent,
            "prompt": prompt,
            "machine": machine,
            "repo": repo,
            "interval_sec": interval_sec,
            "enabled": enabled,
            "schedule_kind": schedule_kind,
            "schedule_spec": schedule_spec,
            "timezone": timezone,
            "target_mode": target_mode,
            "team_slug": team_slug,
            "project": project,
            "bypass_permissions": bypass_permissions,
            "allow_unscoped": allow_unscoped,
        }
        if next_run_at is not None:
            body["next_run_at"] = next_run_at
        return self._automations.create(body)

    def create_wave_automation(
        self,
        name: str,
        *,
        epic_id: str,
        merge_into: str,
        agent: str = "",
        prompt: str = "",
        machine: str = "",
        repo: str = "",
        enabled: bool = True,
        target_mode: str = "temp",
        project: str = "",
        bypass_permissions: bool = False,
        allow_unscoped: bool = False,
        no_worktree: bool = False,
        auto_merge: bool = False,
        max_concurrent_runs: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": name,
            "kind": "wave",
            "epic_id": epic_id,
            "merge_into": merge_into,
            "agent": agent,
            "prompt": prompt,
            "machine": machine,
            "repo": repo,
            "enabled": enabled,
            "target_mode": target_mode,
            "project": project,
            "bypass_permissions": bypass_permissions,
            "allow_unscoped": allow_unscoped,
            "no_worktree": no_worktree,
            "auto_merge": auto_merge,
        }
        if max_concurrent_runs is not None:
            body["max_concurrent_runs"] = max_concurrent_runs
        return self._automations.create(body)

    def update_automation(self, aid: str, **fields: Any) -> dict[str, Any]:
        return self._automations.update(aid, **fields)

    def delete_automation(self, aid: str) -> dict[str, Any]:
        return self._automations.delete(aid)

    def run_automation(self, aid: str) -> dict[str, Any]:
        return self._automations.post_action(aid, "run")

    def list_automation_runs(
        self,
        automation_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if automation_id is not None:
            params["automation_id"] = automation_id
        return self._automation_runs.list(params=params)


class WebhooksClient:
    """Composed HTTP client for `/webhooks*` and `/webhook-events*`."""

    def __init__(self, request: RequestFn) -> None:
        self._webhooks = HubResource(request, "/webhooks")
        self._events = HubResource(request, "/webhook-events")

    def list_webhooks(self) -> list[dict[str, Any]]:
        return self._webhooks.list()

    def create_webhook(
        self,
        slug: str,
        name: str,
        *,
        target_mode: str = "persistent",
        agent: str = "",
        team_slug: str = "",
        project: str = "",
        machine: str = "",
        repo: str = "",
        bypass_permissions: bool = False,
        allow_unscoped: bool = False,
        ci_loop: bool = False,
        ci_max_retries: int = 3,
        payload_filter: dict[str, Any] | None = None,
        require_approval: bool = True,
        enabled: bool = True,
        prompt_template: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "slug": slug,
            "name": name,
            "target_mode": target_mode,
            "agent": agent,
            "team_slug": team_slug,
            "project": project,
            "machine": machine,
            "repo": repo,
            "bypass_permissions": bypass_permissions,
            "allow_unscoped": allow_unscoped,
            "ci_loop": ci_loop,
            "ci_max_retries": ci_max_retries,
            "require_approval": require_approval,
            "enabled": enabled,
            "prompt_template": prompt_template,
        }
        if payload_filter is not None:
            body["payload_filter"] = payload_filter
        return self._webhooks.create(body)

    def update_webhook(self, wid: str, **fields: Any) -> dict[str, Any]:
        return self._webhooks.update(wid, **fields)

    def rotate_webhook_secret(self, wid: str) -> dict[str, Any]:
        return self._webhooks.post_action(wid, "rotate-secret")

    def delete_webhook(self, wid: str) -> dict[str, Any]:
        return self._webhooks.delete(wid)

    def list_webhook_events(
        self,
        *,
        webhook_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if webhook_id is not None:
            params["webhook_id"] = webhook_id
        if status is not None:
            params["status"] = status
        return self._events.list(params=params)

    def approve_webhook_event(self, eid: str) -> dict[str, Any]:
        return self._events.post_action(eid, "approve")

    def reject_webhook_event(self, eid: str) -> dict[str, Any]:
        return self._events.post_action(eid, "reject")


class ChainsClient:
    """Composed HTTP client for `/chains*` and `/chain-runs*`."""

    def __init__(self, request: RequestFn) -> None:
        self._chains = HubResource(request, "/chains")
        self._chain_runs = HubResource(request, "/chain-runs")

    def list_chains(self) -> list[dict[str, Any]]:
        return self._chains.list()

    def create_chain(
        self,
        name: str,
        steps: list[dict[str, Any]],
        *,
        trigger_event: str = "bead.review",
        project: str = "",
        machine: str = "",
        repo: str = "",
        max_hops: int = 5,
        max_cycles: int = 2,
        enabled: bool = True,
    ) -> dict[str, Any]:
        return self._chains.create(
            {
                "name": name,
                "steps": steps,
                "trigger_event": trigger_event,
                "project": project,
                "machine": machine,
                "repo": repo,
                "max_hops": max_hops,
                "max_cycles": max_cycles,
                "enabled": enabled,
            }
        )

    def update_chain(self, cid: str, **fields: Any) -> dict[str, Any]:
        return self._chains.update(cid, **fields)

    def delete_chain(self, cid: str) -> dict[str, Any]:
        return self._chains.delete(cid)

    def trigger_chain(
        self,
        cid: str,
        *,
        bead_id: str = "",
        branch: str = "",
        repo: str = "",
        project: str = "",
        outcome: str = "review",
    ) -> dict[str, Any]:
        return self._chains.post_action(
            cid,
            "trigger",
            json_body={
                "bead_id": bead_id,
                "branch": branch,
                "repo": repo,
                "project": project,
                "outcome": outcome,
            },
        )

    def list_chain_runs(
        self,
        *,
        chain_id: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if chain_id is not None:
            params["chain_id"] = chain_id
        if bead_id is not None:
            params["bead_id"] = bead_id
        if status is not None:
            params["status"] = status
        return self._chain_runs.list(params=params)

    def advance_chain_run(
        self,
        cr_id: str,
        *,
        verdict: str,
        outcome: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"verdict": verdict, "note": note}
        if outcome:
            body["outcome"] = outcome
        return self._chain_runs.post_action(cr_id, "advance", json_body=body)

    def stop_chain_run(self, cr_id: str) -> dict[str, Any]:
        return self._chain_runs.post_action(cr_id, "stop")


class RunbooksClient:
    """Composed HTTP client for `/runbooks*` and `/runbook-runs`."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._runbooks = HubResource(request, "/runbooks")
        self._runbook_runs = HubResource(request, "/runbook-runs")

    def list_runbooks(self, *, project: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] | None = {"project": project} if project else None
        return self._runbooks.list(params=params)

    def get_runbook(self, slug: str) -> dict[str, Any]:
        return self._runbooks.get(slug)

    def save_runbook(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._runbooks.create(payload)

    def update_runbook(self, slug: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._runbooks.put(slug, payload)

    def delete_runbook(self, slug: str) -> dict[str, Any]:
        return self._runbooks.delete(slug)

    def preview_runbook(self, slug: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._runbooks.post_action(slug, "preview", json_body=payload or {})

    def launch_runbook(self, slug: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._runbooks.post_action(slug, "launch", json_body=payload or {})

    def save_epic_as_runbook(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/runbooks/from-epic", json_body=payload)

    def list_runbook_runs(
        self,
        *,
        epic_id: str | None = None,
        runbook_slug: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if epic_id:
            params["epic_id"] = epic_id
        if runbook_slug:
            params["runbook_slug"] = runbook_slug
        return self._runbook_runs.list(params=params)

    def create_runbook_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._runbook_runs.create(payload)
