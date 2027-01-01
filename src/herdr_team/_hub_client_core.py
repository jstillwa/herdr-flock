"""Composed HubClient sub-clients for runs, handoffs, messages, questions, and bead leases."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from herdr_team._hub_client_base import HubResource, RequestFn
from herdr_team.core.errors import HubError


def _retarget_delivery_body(
    from_terminals: Iterable[str] | str,
    to_terminal: str,
    to_machine: str,
    project: str | None,
    to_run_id: str = "",
) -> dict[str, Any]:
    terms = [from_terminals] if isinstance(from_terminals, str) else list(from_terminals or ())
    body: dict[str, Any] = {
        "from_terminals": [str(t) for t in terms],
        "to_terminal": str(to_terminal),
        "to_machine": str(to_machine or ""),
    }
    if project is not None:
        body["project"] = project
    if to_run_id:
        body["to_run_id"] = str(to_run_id)
    return body


class RunsClient:
    """Composed HTTP client for `/runs*` and `/handoffs`."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._runs = HubResource(request, "/runs")
        self._handoffs = HubResource(request, "/handoffs")

    def create_run_intent(
        self,
        bead_id: str = "",
        agent: str = "",
        machine: str = "",
        *,
        project: str = "",
        repo: str = "",
        worktree: str = "",
        branch: str = "",
        base_commit: str = "",
        base_branch: str = "",
        terminal: str = "",
        lead_addr: str = "",
        max_hops: int = 20,
        worktree_kept: bool | None = None,
        worktree_dir_kept: bool | None = None,
        branch_kept: bool | None = None,
        keep_worktree: str | None = None,
        is_temp: bool = True,
        harness: str = "",
        model: str = "",
        thinking: str = "",
        bypass_permissions: bool | None = None,
        groups: list[Any] | None = None,
        enforce_groups: bool | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "bead_id": bead_id,
            "agent": agent,
            "project": project,
            "repo": repo,
            "worktree": worktree,
            "branch": branch,
            "base_commit": base_commit,
            "base_branch": base_branch,
            "terminal": terminal,
            "lead_addr": lead_addr,
            "max_hops": max_hops,
            "is_temp": bool(is_temp),
        }
        if machine:
            body["machine"] = machine
        if worktree_kept is not None:
            body["worktree_kept"] = worktree_kept
        if worktree_dir_kept is not None:
            body["worktree_dir_kept"] = worktree_dir_kept
        if branch_kept is not None:
            body["branch_kept"] = branch_kept
        if keep_worktree is not None:
            body["keep_worktree"] = keep_worktree
        if harness:
            body["harness"] = harness
        if model:
            body["model"] = model
        if thinking:
            body["thinking"] = thinking
        if bypass_permissions is not None:
            body["bypass_permissions"] = bool(bypass_permissions)
        if groups is not None:
            body["groups"] = list(groups)
        if enforce_groups is not None:
            body["enforce_groups"] = bool(enforce_groups)
        return self._request("POST", "/runs/intent", json_body=body)

    def list_runs(
        self,
        bead_id: str | None = None,
        status: str | None = None,
        machine: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if bead_id is not None:
            params["bead_id"] = bead_id
        if status is not None:
            params["status"] = status
        if machine is not None:
            params["machine"] = machine
        if project is not None:
            params["project"] = project
        return self._runs.list(params=params)

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._runs.get(run_id)

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any]:
        return self._runs.update(run_id, **fields)

    def hop(self, run_id: str, action: str = "increment") -> dict[str, Any]:
        return self._runs.post_action(run_id, "hop", json_body={"action": action})

    def stop_run(self, run_id: str, *, reason: str = "", exit_code: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if reason:
            body["reason"] = reason
        if exit_code is not None:
            body["exit_code"] = exit_code
        return self._runs.post_action(run_id, "stop", json_body=body)

    def prepare_protocol_refresh(self, run_id: str) -> dict[str, Any] | None:
        try:
            return self._runs.post_action(run_id, "protocol-refresh/prepare", json_body={})
        except HubError as exc:
            if exc.status_code == 404:
                return None
            raise

    def ack_protocol_refresh(
        self,
        run_id: str,
        *,
        target_tokens: int,
        target_compactions: int,
        reason: str = "",
        refresh_bytes: int = 0,
    ) -> dict[str, Any]:
        return self._runs.post_action(
            run_id,
            "protocol-refresh/ack",
            json_body={
                "target_tokens": int(target_tokens),
                "target_compactions": int(target_compactions),
                "reason": str(reason or ""),
                "refresh_bytes": int(refresh_bytes),
            },
        )

    def seed_resumed_run_watermarks(
        self,
        run_id: str,
        *,
        sentinel: bool = True,
        prior_run: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"sentinel": bool(sentinel)}
        if prior_run is not None:
            body["prior_run"] = dict(prior_run)
        return self._runs.post_action(run_id, "protocol-refresh/seed", json_body=body)

    def create_handoff(
        self,
        *,
        bead_id: str,
        run_id: str = "",
        agent: str = "",
        project: str = "",
        outcome: str = "review",
        requested_outcome: str | None = None,
        artifacts: list[str] | None = None,
        files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        next_step: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "bead_id": bead_id,
            "run_id": run_id,
            "agent": agent,
            "project": project,
            "outcome": outcome,
            "artifacts": list(artifacts or []),
            "files": list(files or []),
            "next": next_step,
        }
        if requested_outcome is not None:
            body["requested_outcome"] = requested_outcome
        if verification is not None:
            body["verification"] = verification
        return self._handoffs.create(body)

    def list_handoffs(
        self,
        *,
        bead_id: str | None = None,
        run_id: str | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if bead_id is not None:
            params["bead_id"] = bead_id
        if run_id is not None:
            params["run_id"] = run_id
        if project is not None:
            params["project"] = project
        return self._handoffs.list(params=params)


class MessagesClient:
    """Composed HTTP client for `/messages*`."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._resource = HubResource(request, "/messages")

    def list_messages(
        self,
        limit: int = 200,
        q: str | None = None,
        bead_id: str | None = None,
        status: str | None = None,
        project: str | None = None,
        to_addr: str | None = None,
        order: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if q is not None:
            params["q"] = q
        if bead_id is not None:
            params["bead_id"] = bead_id
        if status is not None:
            params["status"] = status
        if project is not None:
            params["project"] = project
        if to_addr is not None:
            params["to_addr"] = to_addr
        if order is not None:
            params["order"] = order
        return self._resource.list(params=params)

    def post_message(
        self,
        from_addr: str,
        to_addr: str,
        body: str,
        *,
        bead_id: str = "",
        run_id: str = "",
        kind: str = "request",
        mode: str = "send",
        status: str = "delivered",
        from_agent: str = "",
        to_agent: str = "",
        project: str = "",
        last_error: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "from_addr": from_addr,
            "to_addr": to_addr,
            "body": body,
            "bead_id": bead_id,
            "run_id": run_id,
            "kind": kind,
            "mode": mode,
            "status": status,
            "from_agent": from_agent,
            "to_agent": to_agent,
            "project": project,
        }
        if last_error:
            payload["last_error"] = last_error
        return self._resource.create(payload)

    def update_message(self, msg_id: str, **fields: Any) -> dict[str, Any]:
        return self._resource.update(msg_id, **fields)

    def claim_message(
        self,
        msg_id: str,
        *,
        owner: str = "client",
        lease_sec: float | None = None,
        require_fifo: bool = False,
        target_aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"owner": owner, "require_fifo": bool(require_fifo)}
        if lease_sec is not None:
            body["lease_sec"] = lease_sec
        if target_aliases:
            body["target_aliases"] = list(target_aliases)
        return self._resource.post_action(msg_id, "claim", json_body=body)

    def ack_message(
        self,
        msg_id: str,
        *,
        status: str = "delivered",
        claim_token: str = "",
        delivered_to: str | None = None,
        last_error: str | None = None,
        max_attempts: int | None = None,
        consume_attempt: bool | None = None,
        next_retry_at: str | None = None,
        to_addr: str | None = None,
        to_agent: str | None = None,
        project: str | None = None,
        bounced_to: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"status": status, "claim_token": claim_token}
        if delivered_to is not None:
            body["delivered_to"] = delivered_to
        if last_error is not None:
            body["last_error"] = last_error
        if max_attempts is not None:
            body["max_attempts"] = max_attempts
        if consume_attempt is not None:
            body["consume_attempt"] = consume_attempt
        if next_retry_at is not None:
            body["next_retry_at"] = next_retry_at
        if to_addr is not None:
            body["to_addr"] = to_addr
        if to_agent is not None:
            body["to_agent"] = to_agent
        if project is not None:
            body["project"] = project
        if bounced_to is not None:
            body["bounced_to"] = bounced_to
        return self._resource.post_action(msg_id, "ack", json_body=body)

    def delete_message(self, msg_id: str) -> dict[str, Any]:
        return self._resource.delete(msg_id)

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


class QuestionsClient:
    """Composed HTTP client for `/questions*`."""

    def __init__(self, request: RequestFn) -> None:
        self._resource = HubResource(request, "/questions")

    def list_questions(
        self,
        status: str | None = None,
        bead_id: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if status is not None:
            params["status"] = status
        if bead_id is not None:
            params["bead_id"] = bead_id
        return self._resource.list(params=params or None)

    def get_question(self, qid: str) -> dict[str, Any]:
        return self._resource.get(qid)

    def create_question(
        self,
        bead_id: str,
        question: str,
        *,
        run_id: str = "",
        agent: str = "",
        terminal: str = "",
        lead_addr: str = "",
        options: list[str] | None = None,
        recommended: int | None = None,
        multi: bool = False,
        asked_turn: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "bead_id": bead_id,
            "question": question,
            "run_id": run_id,
            "agent": agent,
            "terminal": terminal,
            "lead_addr": lead_addr,
            "options": list(options or []),
            "multi": multi,
        }
        if recommended is not None:
            body["recommended"] = recommended
        if asked_turn is not None:
            body["asked_turn"] = asked_turn
        return self._resource.create(body)

    def answer_question(
        self,
        qid: str,
        answer: str,
        chosen: list[int] | None = None,
        *,
        force: bool = False,
        answer_source: str | None = None,
        claim_owner: str | None = None,
        lease_sec: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"answer": answer}
        if chosen is not None:
            body["chosen"] = chosen
        if force:
            body["force"] = True
        if answer_source:
            body["answer_source"] = answer_source
        if claim_owner:
            body["claim_owner"] = claim_owner
        if lease_sec is not None:
            body["lease_sec"] = lease_sec
        return self._resource.post_action(qid, "answer", json_body=body)


class LeasesClient:
    """Composed HTTP client for `/leases*`."""

    def __init__(self, request: RequestFn) -> None:
        self._request = request
        self._resource = HubResource(request, "/leases")

    def list_bead_leases(
        self,
        *,
        status: str | None = None,
        bead_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if status is not None:
            params["status"] = status
        if bead_id is not None:
            params["bead_id"] = bead_id
        if run_id is not None:
            params["run_id"] = run_id
        return self._resource.list(params=params)

    def get_bead_lease(self, bead_id: str) -> dict[str, Any]:
        return self._resource.get(bead_id)

    def acquire_bead_lease(
        self,
        bead_id: str,
        *,
        agent: str,
        run_id: str = "",
        machine: str = "",
        terminal: str = "",
        lease_sec: float | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "bead_id": bead_id,
            "agent": agent,
            "run_id": run_id,
            "machine": machine,
            "terminal": terminal,
            "force": bool(force),
        }
        if lease_sec is not None:
            body["lease_sec"] = lease_sec
        return self._request("POST", "/leases/acquire", json_body=body)

    def renew_bead_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        agent: str = "",
        machine: str = "",
        terminal: str = "",
        lease_sec: float | None = None,
        create_missing: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "run_id": run_id,
            "agent": agent,
            "machine": machine,
            "terminal": terminal,
            "create_missing": bool(create_missing),
        }
        if lease_sec is not None:
            body["lease_sec"] = lease_sec
        return self._resource.post_action(bead_id, "renew", json_body=body)

    def release_bead_lease(
        self,
        bead_id: str,
        *,
        run_id: str = "",
        reason: str = "released",
    ) -> dict[str, Any]:
        return self._resource.post_action(
            bead_id,
            "release",
            json_body={"run_id": run_id, "reason": reason},
        )
