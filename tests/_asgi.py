"""Synchronous httpx transport adapter over httpx.ASGITransport for tests."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx


class SyncASGITransport(httpx.BaseTransport):
    """Wrap httpx.ASGITransport so sync httpx.Client / HubClient works cleanly in tests."""

    def __init__(self, app: Any) -> None:
        self._async_transport = httpx.ASGITransport(app=app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def _call() -> httpx.Response:
            async_req = httpx.Request(
                method=request.method,
                url=request.url,
                headers=request.headers,
                content=request.read(),
            )
            resp = await self._async_transport.handle_async_request(async_req)
            body = await resp.aread()
            return httpx.Response(
                status_code=resp.status_code,
                headers=resp.headers,
                content=body,
                extensions=resp.extensions,
            )

        return asyncio.run(_call())

    def close(self) -> None:
        return None
