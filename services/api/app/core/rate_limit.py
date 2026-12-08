"""Per-user rate limiting for the routes that spend model or pipeline budget.

A sliding window per (scope, user id), kept in process memory. Limits come from environment
variables, read on every call so they can be changed without a code change:

    RATE_LIMIT_WINDOW_SECONDS            window length (default 60)
    RATE_LIMIT_AGENT_PER_WINDOW          POST /agent/query
    RATE_LIMIT_KNOWLEDGE_PER_WINDOW      POST /knowledge/query
    RATE_LIMIT_RFP_UPLOAD_PER_WINDOW     POST /rfp/tickets
    RATE_LIMIT_RFP_GENERATE_PER_WINDOW   POST /rfp/tickets/{id}/generate
    RATE_LIMIT_CHAT_PER_WINDOW           WebSocket chat messages and interrupts

A value of 0 disables that limit. Every attempt counts, whether or not the request succeeds.
Over the limit, HTTP routes answer 429 with a Retry-After header; the chat WebSocket sends an
`error` frame with code `rate_limited` and `retry_after` (a WebSocket has no status code).

The counters live in the memory of ONE process: with several API workers each one enforces its
own window, so the effective limit is multiplied by the worker count. Move the counters to Redis
before running more than one worker.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, status

from app.core.deps import get_current_user

DEFAULTS = {
    "agent": ("RATE_LIMIT_AGENT_PER_WINDOW", 20),
    "knowledge": ("RATE_LIMIT_KNOWLEDGE_PER_WINDOW", 20),
    "rfp_upload": ("RATE_LIMIT_RFP_UPLOAD_PER_WINDOW", 5),
    "rfp_generate": ("RATE_LIMIT_RFP_GENERATE_PER_WINDOW", 5),
    "chat": ("RATE_LIMIT_CHAT_PER_WINDOW", 30),
}
WINDOW_ENV = "RATE_LIMIT_WINDOW_SECONDS"
DEFAULT_WINDOW_SECONDS = 60

_lock = threading.Lock()
_hits: dict[tuple[str, int], deque[float]] = defaultdict(deque)


class RateLimitExceeded(Exception):
    def __init__(self, scope: str, retry_after: int) -> None:
        super().__init__(f"rate limit exceeded for {scope}")
        self.scope = scope
        self.retry_after = retry_after


def _int_env(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, default)), 0)
    except ValueError:
        return default


def check(scope: str, user_id: int) -> None:
    """Count one attempt; raises RateLimitExceeded when the user is over the limit."""
    env_name, default = DEFAULTS[scope]
    limit = _int_env(env_name, default)
    if limit == 0:
        return
    window = _int_env(WINDOW_ENV, DEFAULT_WINDOW_SECONDS) or DEFAULT_WINDOW_SECONDS
    now = time.monotonic()
    with _lock:
        hits = _hits[(scope, user_id)]
        while hits and now - hits[0] >= window:
            hits.popleft()
        if len(hits) >= limit:
            raise RateLimitExceeded(scope, max(math.ceil(hits[0] + window - now), 1))
        hits.append(now)


def reset() -> None:
    with _lock:
        _hits.clear()


def rate_limit(scope: str):
    """FastAPI dependency: authenticates the caller, then applies the limit for `scope`."""

    def dependency(current_user: dict = Depends(get_current_user)) -> None:
        try:
            check(scope, current_user["id"])
        except RateLimitExceeded as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait before trying again.",
                headers={"Retry-After": str(exc.retry_after)},
            )

    return dependency
