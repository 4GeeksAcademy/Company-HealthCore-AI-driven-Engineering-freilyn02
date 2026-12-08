"""In-memory pub/sub with one channel per chat session (`chat.<session_id>`).

Each channel is an EventBus from Part 1 (no replay buffer: history lives in the ChatStore and
reaches reconnecting clients through `session_snapshot`). A channel exists only while it has
subscribers, so publishing to an unwatched session is a cheap no-op.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any

from events.bus import Event, EventBus


class ChatPubSub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._channels: dict[str, EventBus] = {}

    def subscribe(self, channel: str) -> asyncio.Queue[Event]:
        """Call from the event loop that will read the queue."""
        with self._lock:
            bus = self._channels.setdefault(channel, EventBus(replay_size=0))
        queue, _ = bus.subscribe(None)
        return queue

    def unsubscribe(self, channel: str, queue: asyncio.Queue[Event]) -> None:
        with self._lock:
            bus = self._channels.get(channel)
            if bus is None:
                return
            bus.unsubscribe(queue)
            if bus.subscriber_count == 0:
                del self._channels[channel]

    def publish(self, channel: str, name: str, data: dict[str, Any]) -> None:
        """Safe from the event loop or a worker thread. Never raises because of a subscriber."""
        with self._lock:
            bus = self._channels.get(channel)
        if bus is not None:
            bus.publish(name, data)

    def subscriber_count(self, channel: str) -> int:
        with self._lock:
            bus = self._channels.get(channel)
        return bus.subscriber_count if bus is not None else 0
