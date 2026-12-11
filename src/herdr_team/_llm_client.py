"""Shared OpenAI-compatible chat-completion HTTP client."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import httpx


class LlmResponseError(ValueError):
    """Raised when an LLM chat-completion response has an invalid or empty shape."""


class LlmRetryThrottledError(LlmResponseError):
    """Raised when a compatibility retry is blocked by an hourly call cap."""


def post_chat_completion(
    *,
    api_url: str,
    api_key: str,
    model: str,
    messages: Sequence[dict[str, str]],
    max_tokens: int = 300,
    timeout_sec: float = 25.0,
    http_client: httpx.Client | None = None,
    before_retry: Callable[[], bool] | None = None,
) -> Any:
    """Send a chat completion request and return raw message content.

    Sends ``reasoning_effort="none"`` and retries once without it on HTTP 400
    errors rejecting ``reasoning_effort``. Raises ``httpx.HTTPError`` or
    ``LlmResponseError`` on invalid or empty responses.
    """
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_tokens),
        "reasoning_effort": "none",
        "messages": list(messages),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=float(timeout_sec or 25.0))
    try:
        resp = client.post(api_url, json=payload, headers=headers)
        if resp.status_code == 400 and "reasoning_effort" in (resp.text or "").lower():
            if before_retry is not None and not before_retry():
                raise LlmRetryThrottledError("hourly LLM call limit reached before compatibility retry")
            resp = client.post(
                api_url,
                json={k: v for k, v in payload.items() if k != "reasoning_effort"},
                headers=headers,
            )
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise LlmResponseError("invalid LLM response shape: expected JSON object")
        choices = body.get("choices")
        if choices is not None and not isinstance(choices, list):
            raise LlmResponseError("invalid LLM response shape: expected choices list")
        if not choices or not isinstance(choices[0], dict):
            raise LlmResponseError("empty or unparseable LLM response")
        msg = choices[0].get("message")
        return msg.get("content") if isinstance(msg, dict) else ""
    finally:
        if own_client:
            client.close()
