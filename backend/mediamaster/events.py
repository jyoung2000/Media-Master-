"""In-process publish/subscribe for Server-Sent Events.

Each subscriber gets a bounded queue; a slow client drops events rather than
growing memory. Publishing is safe from worker threads.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

QUEUE_SIZE = 100


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def _put(self, event: str, data: Any) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait((event, data))
            except asyncio.QueueFull:
                pass

    def publish(self, event: str, data: Any) -> None:
        """Publish from the event loop or from any thread."""
        loop = self._loop
        if loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._put(event, data)
        else:
            loop.call_soon_threadsafe(self._put, event, data)

    async def stream(self, heartbeat_seconds: float) -> AsyncIterator[str]:
        """Yield SSE-formatted frames: a heartbeat at once, then events and heartbeats."""
        q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(QUEUE_SIZE)
        self._subscribers.add(q)
        try:
            yield "retry: 5000\n\n"
            yield format_sse("heartbeat", {"ts": _now()})
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=heartbeat_seconds)
                except TimeoutError:
                    event, data = "heartbeat", {"ts": _now()}
                yield format_sse(event, data)
        finally:
            self._subscribers.discard(q)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def format_sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


bus = EventBus()
