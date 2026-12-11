"""Unit tests for HubClient using httpx.MockTransport."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from herdr_team._hub_client_base import HubResource, HubTransport
from herdr_team.hub_client import HubClient, HubError


def _make_hub(handler: Any, *, base_url: str = "http://hub.local/", token: str = "tok-1") -> HubClient:
    return HubClient(
        base_url=base_url,
        token=token,
        transport=httpx.MockTransport(handler),
    )


def test_hub_client_id_quoting_across_all_path_endpoints() -> None:
    raw_id = "proj/sub:1?a=1#frag space"
    encoded_id = "proj%2Fsub%3A1%3Fa%3D1%23frag%20space"
    seen_raw_paths: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path_only = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
        seen_raw_paths.append((request.method, path_only))
        return httpx.Response(200, json={"ok": True})

    with _make_hub(handler) as hub:
        hub.get_run(raw_id)
        hub.update_run(raw_id, status="running")
        hub.hop(raw_id)
        hub.update_message(raw_id, status="delivered")
        hub.delete_message(raw_id)
        hub.get_question(raw_id)
        hub.answer_question(raw_id, "yes")
        hub.update_automation(raw_id, enabled=False)
        hub.delete_automation(raw_id)
        hub.run_automation(raw_id)
        hub.update_context_rule(raw_id, enabled=True)
        hub.delete_context_rule(raw_id)
        hub.update_webhook(raw_id, enabled=False)
        hub.rotate_webhook_secret(raw_id)
        hub.delete_webhook(raw_id)
        hub.approve_webhook_event(raw_id)
        hub.reject_webhook_event(raw_id)
        hub.delete_note(raw_id)
        hub.get_team(raw_id)
        hub.delete_team(raw_id)
        hub.get_agent(raw_id)
        hub.save_agent(raw_id, markdown="---\nslug: x\n---\n")
        hub.delete_agent(raw_id)
        hub.get_agent_state(raw_id)
        hub.update_agent_state(raw_id, memory_md="hi")

    assert seen_raw_paths == [
        ("GET", f"/runs/{encoded_id}"),
        ("PATCH", f"/runs/{encoded_id}"),
        ("POST", f"/runs/{encoded_id}/hop"),
        ("PATCH", f"/messages/{encoded_id}"),
        ("DELETE", f"/messages/{encoded_id}"),
        ("GET", f"/questions/{encoded_id}"),
        ("POST", f"/questions/{encoded_id}/answer"),
        ("PATCH", f"/automations/{encoded_id}"),
        ("DELETE", f"/automations/{encoded_id}"),
        ("POST", f"/automations/{encoded_id}/run"),
        ("PATCH", f"/context-rules/{encoded_id}"),
        ("DELETE", f"/context-rules/{encoded_id}"),
        ("PATCH", f"/webhooks/{encoded_id}"),
        ("POST", f"/webhooks/{encoded_id}/rotate-secret"),
        ("DELETE", f"/webhooks/{encoded_id}"),
        ("POST", f"/webhook-events/{encoded_id}/approve"),
        ("POST", f"/webhook-events/{encoded_id}/reject"),
        ("DELETE", f"/notes/{encoded_id}"),
        ("GET", f"/teams/{encoded_id}"),
        ("DELETE", f"/teams/{encoded_id}"),
        ("GET", f"/agents/{encoded_id}"),
        ("PUT", f"/agents/{encoded_id}"),
        ("DELETE", f"/agents/{encoded_id}"),
        ("GET", f"/agent-state/{encoded_id}"),
        ("PUT", f"/agent-state/{encoded_id}"),
    ]


def test_hub_client_wraps_transport_and_json_decode_errors() -> None:
    def connect_err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("hub unreachable", request=request)

    with _make_hub(connect_err_handler) as hub:
        with pytest.raises(HubError) as exc_req:
            hub.healthz()
        assert exc_req.value.status_code == 0
        assert "hub unreachable" in exc_req.value.detail
        assert isinstance(exc_req.value.__cause__, httpx.ConnectError)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=request)

    with _make_hub(timeout_handler) as hub, pytest.raises(HubError) as exc_to:
        hub.list_runs()
    assert exc_to.value.status_code == 0
    assert isinstance(exc_to.value.__cause__, httpx.ReadTimeout)

    def bad_json_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>bad gateway</html>")

    with _make_hub(bad_json_handler) as hub:
        with pytest.raises(HubError) as exc_json:
            hub.healthz()
        assert exc_json.value.status_code == 200
        assert "Invalid JSON response" in exc_json.value.detail


def test_hub_client_error_and_204_responses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(503, text="service unavailable")
        return httpx.Response(204)

    with _make_hub(handler) as hub:
        with pytest.raises(HubError) as exc_err:
            hub.healthz()
        assert exc_err.value.status_code == 503
        assert exc_err.value.detail == "service unavailable"
        assert exc_err.value.payload is None

        assert hub._request("DELETE", "/notes/n1") is None


def test_hub_resource_crud_actions_and_quoting() -> None:
    seen: list[tuple[str, str, dict[str, Any] | None, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path_only = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
        params = dict(request.url.params) if request.url.params else None
        body = request.content.decode("utf-8") if request.content else None
        seen.append((request.method, path_only, params, body))
        if request.method == "GET" and path_only == "/items":
            return httpx.Response(200, json={"items": [{"id": "1"}]})
        return httpx.Response(200, json={"ok": True})

    transport = HubTransport("http://hub.local/", "tok-1", transport=httpx.MockTransport(handler))
    try:
        res = HubResource(transport, "/items/")
        assert res.base_path == "/items"
        assert res.list(params={"q": "hi"}) == [{"id": "1"}]
        assert res.get("a/b?c", params={"x": "1"}) == {"ok": True}
        assert res.create({"name": "n"}) == {"ok": True}
        assert res.update("a/b", enabled=False) == {"ok": True}
        assert res.put("a/b", {"memory_md": "m"}) == {"ok": True}
        assert res.delete("a/b") == {"ok": True}
        assert res.post_action("a/b", "run", json_body={"force": True}) == {"ok": True}
    finally:
        transport.close()

    assert [(m, p, q) for m, p, q, _ in seen] == [
        ("GET", "/items", {"q": "hi"}),
        ("GET", "/items/a%2Fb%3Fc", {"x": "1"}),
        ("POST", "/items", None),
        ("PATCH", "/items/a%2Fb", None),
        ("PUT", "/items/a%2Fb", None),
        ("DELETE", "/items/a%2Fb", None),
        ("POST", "/items/a%2Fb/run", None),
    ]


def test_hub_client_composition_delegation_and_send_override() -> None:
    assert HubClient.__mro__ == (HubClient, object)
    raw_id = "item/1?x=2"
    encoded_id = "item%2F1%3Fx%3D2"
    calls: list[tuple[str, str]] = []

    class _SubclassedHubClient(HubClient):
        def _send(
            self,
            method: str,
            path: str,
            *,
            params: dict[str, Any] | None = None,
            json_body: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> httpx.Response:
            calls.append((method, path))
            if path == "/teams/launches/resumable" and params == {"launch_key": "missing"}:
                return httpx.Response(404, json={"detail": "not found"})
            if path.startswith("/teams/launches/resumable"):
                return httpx.Response(500, json={"detail": "boom"})
            return httpx.Response(200, json={"items": [], "ok": True})

    with _SubclassedHubClient("http://hub.local/", "tok-1") as hub:
        # Direct sub-client calls and facade calls both route through overridden _send.
        assert hub.leases.get_bead_lease(raw_id) == {"items": [], "ok": True}
        assert hub.get_bead_lease(raw_id) == {"items": [], "ok": True}
        hub.renew_bead_lease(raw_id)
        hub.release_bead_lease(raw_id)
        hub.claim_message(raw_id)
        hub.ack_message(raw_id)
        hub.chains.update_chain(raw_id, enabled=True)
        hub.trigger_chain(raw_id)
        hub.advance_chain_run(raw_id, verdict="approve")
        hub.stop_chain_run(raw_id)
        hub.runbooks.preview_runbook(raw_id)
        hub.launch_runbook(raw_id)
        hub.merge_queue.retry_merge_queue_item(raw_id)
        hub.cancel_merge_queue_item(raw_id)
        hub.copilot.approve_copilot_proposal(raw_id)
        hub.reject_copilot_proposal(raw_id)
        hub.act_memory_upkeep_item(raw_id, item_type="role", key="k", action="approve")
        hub.resources.get_team_launch_batch(raw_id)
        hub.update_team_launch_batch(raw_id, status="done")
        assert hub.find_resumable_team_launch_batch("missing") is None
        with pytest.raises(HubError) as exc_500:
            hub.find_resumable_team_launch_batch("err")
        assert exc_500.value.status_code == 500

    assert calls == [
        ("GET", f"/leases/{encoded_id}"),
        ("GET", f"/leases/{encoded_id}"),
        ("POST", f"/leases/{encoded_id}/renew"),
        ("POST", f"/leases/{encoded_id}/release"),
        ("POST", f"/messages/{encoded_id}/claim"),
        ("POST", f"/messages/{encoded_id}/ack"),
        ("PATCH", f"/chains/{encoded_id}"),
        ("POST", f"/chains/{encoded_id}/trigger"),
        ("POST", f"/chain-runs/{encoded_id}/advance"),
        ("POST", f"/chain-runs/{encoded_id}/stop"),
        ("POST", f"/runbooks/{encoded_id}/preview"),
        ("POST", f"/runbooks/{encoded_id}/launch"),
        ("POST", f"/merge-queue/{encoded_id}/retry"),
        ("POST", f"/merge-queue/{encoded_id}/cancel"),
        ("POST", f"/copilot/proposals/{encoded_id}/approve"),
        ("POST", f"/copilot/proposals/{encoded_id}/reject"),
        ("POST", f"/copilot/proposals/{encoded_id}/memory-upkeep/item"),
        ("GET", f"/teams/launches/{encoded_id}"),
        ("PATCH", f"/teams/launches/{encoded_id}"),
        ("GET", "/teams/launches/resumable"),
        ("GET", "/teams/launches/resumable"),
    ]
