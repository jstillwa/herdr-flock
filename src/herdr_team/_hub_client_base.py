"""HTTP transport, REST resource helper, and facade delegator binding for HubClient."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

import httpx

from herdr_team.core.errors import HubError

RequestFn = Callable[..., Any]

# Keep idle pooled client sockets safely below uvicorn's timeout_keep_alive=65 (hub_server.py).
DEFAULT_HTTPX_KEEPALIVE_EXPIRY_SEC: float = 55.0
DEFAULT_HTTPX_LIMITS = httpx.Limits(
    max_connections=20,
    max_keepalive_connections=10,
    keepalive_expiry=DEFAULT_HTTPX_KEEPALIVE_EXPIRY_SEC,
)
_STALE_SOCKET_RETRY_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)


class HubTransport:
    """Sync httpx transport wrapper with Bearer auth and HubError normalization."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
        limits: httpx.Limits | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        client_kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "headers": headers,
            "timeout": timeout,
            "transport": transport,
        }
        if transport is None:
            client_kwargs["limits"] = limits or DEFAULT_HTTPX_LIMITS
        self._client = httpx.Client(**client_kwargs)

    def close(self) -> None:
        self._client.close()

    def send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        max_attempts = 2 if method.upper() == "GET" else 1
        try:
            for attempt in range(max_attempts):
                try:
                    return self._client.request(
                        method,
                        path,
                        params=params,
                        json=json_body,
                        headers=headers,
                    )
                except _STALE_SOCKET_RETRY_ERRORS:
                    if attempt + 1 < max_attempts:
                        continue
                    raise
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise HubError(0, str(exc) or exc.__class__.__name__) from exc
        raise AssertionError("unreachable")

    @staticmethod
    def raise_for_error(resp: httpx.Response) -> None:
        payload: Any = None
        detail = resp.text
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                detail = str(payload.get("detail") or detail)
        except ValueError:
            pass
        raise HubError(resp.status_code, detail, payload=payload)

    @staticmethod
    def decode_json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise HubError(resp.status_code, f"Invalid JSON response: {exc}") from exc

    @classmethod
    def handle_response(cls, resp: httpx.Response) -> Any:
        if resp.status_code >= 400:
            cls.raise_for_error(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        return cls.decode_json(resp)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        resp = self.send(method, path, params=params, json_body=json_body)
        return self.handle_response(resp)


class HubResource:
    """Reusable REST collection/item helper bound to a hub request callable."""

    def __init__(self, transport: HubTransport | RequestFn, base_path: str) -> None:
        self._request: RequestFn = transport if callable(transport) else transport.request
        self.base_path = base_path.rstrip("/")

    def item_path(self, item_id: str, suffix: str = "") -> str:
        return f"{self.base_path}/{quote(item_id, safe='')}{suffix}"

    def list(self, *, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        data = self._request("GET", self.base_path, params=params or None)
        return list(data.get("items") or []) if isinstance(data, dict) else []

    def get(self, item_id: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request("GET", self.item_path(item_id), params=params or None)

    def create(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request("POST", self.base_path, json_body=body)

    def update(self, item_id: str, **fields: Any) -> dict[str, Any]:
        return self._request("PATCH", self.item_path(item_id), json_body=fields)

    def put(self, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", self.item_path(item_id), json_body=body)

    def delete(self, item_id: str) -> dict[str, Any]:
        return self._request("DELETE", self.item_path(item_id))

    def post_action(
        self,
        item_id: str,
        action: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", self.item_path(item_id, f"/{action}"), json_body=json_body)


def _make_client_delegator(sub_attr: str, sub_cls: type[Any], facade_name: str, target_name: str) -> Any:
    raw_attr = inspect.getattr_static(sub_cls, target_name)
    if isinstance(raw_attr, staticmethod):
        return raw_attr
    target = getattr(sub_cls, target_name)

    @functools.wraps(target)
    def _delegated(self: Any, *args: Any, **kwargs: Any) -> Any:
        return getattr(getattr(self, sub_attr), target_name)(*args, **kwargs)

    _delegated.__name__ = facade_name
    _delegated.__qualname__ = f"HubClient.{facade_name}"
    return _delegated


def bind_client_delegators(
    facade_cls: type[Any],
    specs: Iterable[tuple[str, type[Any], tuple[str | tuple[str, str], ...]]],
) -> None:
    """Attach thin forwarding methods on a facade class from composed sub-clients."""
    for sub_attr, sub_cls, entries in specs:
        for entry in entries:
            facade_name, target_name = entry if isinstance(entry, tuple) else (entry, entry)
            setattr(facade_cls, facade_name, _make_client_delegator(sub_attr, sub_cls, facade_name, target_name))
