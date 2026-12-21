"""Composed HubClient sub-clients for merge queue, copilot, and roster/state resources."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from herdr_team._hub_client_base import HubResource, RequestFn
from herdr_team._hub_client_core import _retarget_delivery_body
from herdr_team.core.errors import HubError


class MergeQueueClient:
    """Composed HTTP client for `/merge-queue*` and repo verify commands."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._resource = HubResource(request, "/merge-queue")

    def list_merge_queue(
        self,
        *,
        repo: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if repo is not None:
            params["repo"] = repo
        if status is not None:
            params["status"] = status
        if bead_id is not None:
            params["bead_id"] = bead_id
        if run_id is not None:
            params["run_id"] = run_id
        return self._resource.list(params=params)

    def get_merge_queue_item(self, item_id: str) -> dict[str, Any]:
        return self._resource.get(item_id)

    def enqueue_merge_queue(
        self,
        *,
        target_id: str = "",
        repo: str = "",
        branch: str = "",
        base_branch: str = "",
        require_checked_out_base: bool = False,
        worktree: str = "",
        machine: str = "",
        run_id: str = "",
        bead_id: str = "",
        agent: str = "",
        terminal: str = "",
        lead_addr: str = "",
        project: str = "",
        verify_cmd: str = "",
        allow_unverified: bool = False,
        close_on_merge: bool = False,
        yes: bool = False,
        auto_process: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "allow_unverified": bool(allow_unverified),
            "close_on_merge": bool(close_on_merge),
            "yes": bool(yes),
            "auto_process": bool(auto_process),
        }
        if require_checked_out_base:
            body["require_checked_out_base"] = True
        for key, val in (
            ("target_id", target_id),
            ("repo", repo),
            ("branch", branch),
            ("base_branch", base_branch),
            ("worktree", worktree),
            ("machine", machine),
            ("run_id", run_id),
            ("bead_id", bead_id),
            ("agent", agent),
            ("terminal", terminal),
            ("lead_addr", lead_addr),
            ("project", project),
            ("verify_cmd", verify_cmd),
        ):
            if val:
                body[key] = val
        return self._resource.create(body)

    def process_merge_queue(
        self,
        *,
        item_id: str | None = None,
        repo: str | None = None,
        machine: str | None = None,
        verify_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if item_id:
            body["item_id"] = item_id
        if repo:
            body["repo"] = repo
        if machine:
            body["machine"] = machine
        if verify_timeout_sec is not None:
            body["verify_timeout_sec"] = verify_timeout_sec
        return self._request("POST", "/merge-queue/process", json_body=body)

    def retry_merge_queue_item(
        self,
        item_id: str,
        *,
        verify_cmd: str | None = None,
        allow_unverified: bool | None = None,
        auto_process: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"auto_process": bool(auto_process)}
        if verify_cmd is not None:
            body["verify_cmd"] = verify_cmd
        if allow_unverified is not None:
            body["allow_unverified"] = bool(allow_unverified)
        return self._resource.post_action(item_id, "retry", json_body=body)

    def cancel_merge_queue_item(self, item_id: str) -> dict[str, Any]:
        return self._resource.post_action(item_id, "cancel")

    def set_repo_verify_cmds(self, repo_verify_cmds: dict[str, str | None]) -> dict[str, Any]:
        return self._request("PATCH", "/settings", json_body={"repo_verify_cmds": repo_verify_cmds})


class CopilotClient:
    """Composed HTTP client for `/copilot/proposals*` and `/shepherd/{triage,digest,retro,memory-upkeep}`."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._proposals = HubResource(request, "/copilot/proposals")

    def list_copilot_proposals(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        target_audience: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if kind:
            params["kind"] = kind
        if status:
            params["status"] = status
        if bead_id:
            params["bead_id"] = bead_id
        if run_id:
            params["run_id"] = run_id
        if project:
            params["project"] = project
        if target_audience:
            params["target_audience"] = target_audience
        return self._proposals.list(params=params)

    def create_copilot_proposal(
        self,
        *,
        kind: str,
        title: str,
        summary: str = "",
        recommended_action: str = "",
        payload: dict[str, Any] | None = None,
        project: str = "",
        bead_id: str = "",
        run_id: str = "",
        agent: str = "",
        log_excerpt: str = "",
        untrusted_sources: list[str] | None = None,
        contains_untrusted: bool | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "kind": kind,
            "title": title,
            "summary": summary,
            "recommended_action": recommended_action,
            "payload": dict(payload or {}),
            "project": project,
            "bead_id": bead_id,
            "run_id": run_id,
            "agent": agent,
            "log_excerpt": log_excerpt,
        }
        if untrusted_sources is not None:
            body["untrusted_sources"] = list(untrusted_sources)
        if contains_untrusted is not None:
            body["contains_untrusted"] = bool(contains_untrusted)
        return self._proposals.create(body)

    def approve_copilot_proposal(
        self,
        proposal_id: str,
        *,
        action: str | None = None,
        target_agent: str | None = None,
        subtasks: list[dict[str, Any]] | None = None,
        note: str = "",
        rule_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if action:
            body["action"] = action
        if target_agent:
            body["target_agent"] = target_agent
        if subtasks is not None:
            body["subtasks"] = subtasks
        if note:
            body["note"] = note
        if rule_overrides:
            body.update(rule_overrides)
        return self._proposals.post_action(proposal_id, "approve", json_body=body)

    def reject_copilot_proposal(
        self,
        proposal_id: str,
        *,
        status: str = "rejected",
        note: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"status": status}
        if note:
            body["note"] = note
        return self._proposals.post_action(proposal_id, "reject", json_body=body)

    def run_shepherd_triage(
        self,
        *,
        run_id: str = "",
        bead_id: str = "",
        no_llm: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/shepherd/triage",
            json_body={
                "run_id": run_id,
                "bead_id": bead_id,
                "no_llm": bool(no_llm),
            },
        )

    def generate_shepherd_digest(
        self,
        *,
        project: str = "",
        since_hours: int = 24,
        prompt: str = "",
        no_llm: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/shepherd/digest",
            json_body={
                "project": project,
                "since_hours": int(since_hours),
                "prompt": prompt,
                "no_llm": bool(no_llm),
            },
        )

    def run_shepherd_retro(
        self,
        bead_id: str,
        *,
        note: str = "",
        handoff: dict[str, Any] | None = None,
        no_llm: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "bead_id": bead_id,
            "note": note,
            "no_llm": bool(no_llm),
        }
        if handoff is not None:
            body["handoff"] = handoff
        return self._request("POST", "/shepherd/retro", json_body=body)

    def set_batch_watchdog_reports(self, enabled: bool) -> dict[str, Any]:
        return self._request(
            "PATCH",
            "/settings",
            json_body={"batch_watchdog_reports": bool(enabled)},
        )

    def run_shepherd_memory_upkeep(
        self,
        *,
        project: str = "",
        repo: str = "",
        prompt: str = "",
        no_llm: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/shepherd/memory-upkeep",
            json_body={
                "project": project,
                "repo": repo,
                "prompt": prompt,
                "no_llm": bool(no_llm),
            },
        )

    def act_memory_upkeep_item(
        self,
        proposal_id: str,
        *,
        item_type: str,
        key: str,
        action: str,
        note: str = "",
        integration_branch: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "item_type": item_type,
            "key": key,
            "action": action,
        }
        if note:
            body["note"] = note
        if integration_branch:
            body["integration_branch"] = integration_branch
        return self._proposals.post_action(proposal_id, "memory-upkeep/item", json_body=body)


class ResourcesClient:
    """Composed HTTP client for context rules, notes, teams, agents, agent state, and launch batches."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._context_rules = HubResource(request, "/context-rules")
        self._notes = HubResource(request, "/notes")
        self._teams = HubResource(request, "/teams")
        self._agents = HubResource(request, "/agents")
        self._agent_state = HubResource(request, "/agent-state")
        self._launch_batches = HubResource(request, "/teams/launches")

    def list_context_rules(
        self,
        *,
        enabled: bool | None = None,
        project: str | None = None,
        folder: str | None = None,
        agent: str | None = None,
        match: bool = False,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if enabled is not None:
            params["enabled"] = "1" if enabled else "0"
        if project:
            params["project"] = project
        if folder:
            params["folder"] = folder
        if agent:
            params["agent"] = agent
        if match:
            params["match"] = "1"
        return self._context_rules.list(params=params or None)

    def create_context_rule(
        self,
        name: str,
        body: str,
        *,
        scope_type: str = "global",
        scope_value: str = "",
        priority: int = 100,
        enabled: bool = True,
    ) -> dict[str, Any]:
        return self._context_rules.create(
            {
                "name": name,
                "body": body,
                "scope_type": scope_type,
                "scope_value": scope_value,
                "priority": priority,
                "enabled": enabled,
            }
        )

    def update_context_rule(self, rule_id: str, **fields: Any) -> dict[str, Any]:
        return self._context_rules.update(rule_id, **fields)

    def delete_context_rule(self, rule_id: str) -> dict[str, Any]:
        return self._context_rules.delete(rule_id)

    def list_notes(
        self,
        agent: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if agent is not None:
            params["agent"] = agent
        if kind is not None:
            params["kind"] = kind
        if q is not None:
            params["q"] = q
        return self._notes.list(params=params)

    def create_note(
        self,
        body: str,
        *,
        agent: str = "",
        kind: str = "note",
        title: str = "",
        bead_id: str = "",
    ) -> dict[str, Any]:
        return self._notes.create(
            {
                "body": body,
                "agent": agent,
                "kind": kind,
                "title": title,
                "bead_id": bead_id,
            }
        )

    def delete_note(self, nid: str) -> dict[str, Any]:
        return self._notes.delete(nid)

    def list_teams(self, project: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] | None = {"project": project} if project is not None else None
        return self._teams.list(params=params)

    def get_team(self, slug: str) -> dict[str, Any]:
        return self._teams.get(slug)

    def save_team(
        self,
        payload: dict[str, Any] | str,
        yaml_text: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(payload, dict):
            return self._teams.create(payload)
        if isinstance(payload, str) and yaml_text is not None:
            from herdr_team.teams import parse_team_yaml, team_to_dict

            preset = parse_team_yaml(yaml_text)
            if preset.slug != payload:
                raise ValueError(f"Team YAML slug '{preset.slug}' does not match '{payload}'")
            return self._teams.create(team_to_dict(preset))
        raise ValueError("save_team expects a team dict or (slug, yaml_text)")

    def delete_team(self, slug: str) -> dict[str, Any]:
        return self._teams.delete(slug)

    def list_agents(self) -> list[dict[str, Any]]:
        return self._agents.list()

    def get_agent(self, slug: str) -> dict[str, Any]:
        return self._agents.get(slug)

    def save_agent(
        self,
        slug: str,
        *,
        markdown: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if markdown is not None and data is not None:
            raise ValueError("Pass either markdown or data, not both")
        if markdown is not None:
            body: dict[str, Any] = {"markdown": markdown}
        elif data is not None:
            body = dict(data)
        else:
            raise ValueError("Either markdown or data must be provided")
        return self._agents.put(slug, body)

    def delete_agent(self, slug: str) -> dict[str, Any]:
        return self._agents.delete(slug)

    def list_agent_state(
        self,
        project: str | None = None,
        agent: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if project is not None:
            params["project"] = project
        if agent is not None:
            params["agent"] = agent
        return self._agent_state.list(params=params or None)

    def get_agent_state(self, agent: str, project: str = "global") -> dict[str, Any]:
        params = {"project": project} if project else None
        return self._agent_state.get(agent, params=params)

    def update_agent_state(
        self,
        agent: str,
        *,
        memory_md: str = "",
        project: str = "global",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "project": project or "global",
            "memory_md": memory_md,
        }
        return self._agent_state.put(agent, body)

    def create_team_launch_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._launch_batches.create(payload)

    def get_team_launch_batch(self, batch_id: str) -> dict[str, Any]:
        return self._launch_batches.get(batch_id)

    def find_resumable_team_launch_batch(self, launch_key: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", "/teams/launches/resumable", params={"launch_key": launch_key})
        except HubError as exc:
            if exc.status_code == 404:
                return None
            raise

    def update_team_launch_batch(self, batch_id: str, **fields: Any) -> dict[str, Any]:
        return self._launch_batches.update(batch_id, **fields)

    def retarget_delivery(
        self,
        from_terminals: Iterable[str] | str,
        to_terminal: str,
        to_machine: str = "",
        *,
        to_run_id: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        body = _retarget_delivery_body(from_terminals, to_terminal, to_machine, project, to_run_id=to_run_id)
        return self._request("POST", "/messages/retarget", json_body=body)
