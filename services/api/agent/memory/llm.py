"""The ONLY place where the memory package calls the generation model.

Same gateway and settings as data/pipelines/rag.py, so there is no new configuration.
Tests replace `chat_text` with a fake, so no live model is ever needed.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from data.pipelines.rag import _generation_settings

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

# Optional streaming hooks, set by the WebSocket chat layer for ONE turn. When `token_sink` is
# set and the call runs inside `streaming_call()`, the provider is called with "stream": true, every
# raw delta is passed to the sink, and chat_text still returns the full text. `cancel_event`
# is checked inside the streaming loop; setting it closes the HTTP response.
token_sink: ContextVar[Callable[[str], None] | None] = ContextVar("chat_token_sink", default=None)
cancel_event: ContextVar[threading.Event | None] = ContextVar("chat_cancel_event", default=None)
_streaming_call: ContextVar[bool] = ContextVar("chat_streaming_call", default=False)


class GenerationCancelled(BaseException):
    """Raised when a streaming generation is aborted.

    Deliberately a BaseException: the graph nodes wrap model calls in `except Exception`, which
    must NOT swallow the cancellation (otherwise the turn would carry on and save a proposal).
    """


def _stream_chat_text(
    sink: Callable[[str], None], messages: list[dict], temperature: float, timeout: float
) -> str:
    base_url, api_key, model = _generation_settings()
    cancel = cancel_event.get()
    parts: list[str] = []
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled()
    with httpx.stream(
        "POST",
        f"{base_url}/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "temperature": temperature, "messages": messages, "stream": True},
        timeout=timeout,
    ) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled()  # leaving the `with` closes the provider connection
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                delta = json.loads(payload)["choices"][0].get("delta", {}).get("content")
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            if delta:
                parts.append(delta)
                sink(delta)
    return "".join(parts).strip()


@contextmanager
def streaming_call():
    """Marks the chat_text call made inside it as the one whose tokens may be streamed."""
    marker = _streaming_call.set(True)
    try:
        yield
    finally:
        _streaming_call.reset(marker)


def chat_text(messages: list[dict], temperature: float = 0.0, timeout: float = 60.0) -> str:
    sink = token_sink.get() if _streaming_call.get() else None
    if sink is not None:
        return _stream_chat_text(sink, messages, temperature, timeout)
    base_url, api_key, model = _generation_settings()
    response = httpx.post(
        f"{base_url}/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "temperature": temperature, "messages": messages},
        timeout=timeout,
    )
    response.raise_for_status()
    return (response.json()["choices"][0]["message"]["content"] or "").strip()


def parse_json_object(text: str) -> dict:
    """Extract the first JSON object from a model answer (tolerates ```json fences)."""
    cleaned = _FENCE.sub("", (text or "").strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found")
    data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON answer is not an object")
    return data
