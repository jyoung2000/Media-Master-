"""In-process publish/subscribe for Server-Sent Events.

Each subscriber gets a bounded queue; a slow client drops events rather than
growing memory. Publishing is safe from worker threads.
"""

import asyncio
import json
import secrets
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

# Phase 10 (plan §3.7): a subscriber may fall 1,000 events behind. Past that it is told to resync
# (event: resync, with the current seq and epoch) instead of losing events silently.
QUEUE_SIZE = 1000


class _Subscriber:
    __slots__ = ("queue", "overflow")

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(QUEUE_SIZE)
        self.overflow = False


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[_Subscriber] = set()
        self._closing = False
        self._loop: asyncio.AbstractEventLoop | None = None
        # Every event carries seq (process-wide, increasing) and epoch (random, per process), so a
        # client can tell that it missed events (a gap) or restarted (a new epoch).
        self.epoch: str = secrets.token_hex(8)
        self.seq: int = 0
        self._mu = threading.Lock()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._closing = False

    def close_streams(self) -> None:
        """Wake idle subscribers on the server loop before it drains HTTP requests."""
        self._closing = True
        for sub in self._subscribers:
            if sub.queue.empty():
                sub.queue.put_nowait(None)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def _deliver(self, event: str, data: Any) -> None:
        """Number the event and queue it for every subscriber. Runs on the event loop only, so the seq order
        is the order of delivery (P2-M4): two threads cannot reach a subscriber out of order."""
        self.seq += 1
        seq = self.seq
        # Every event carries seq and epoch. Data that is not an object is wrapped, so it has them too (P2-M4).
        data = {**data, "seq": seq, "epoch": self.epoch} if isinstance(data, dict) else \
            {"value": data, "seq": seq, "epoch": self.epoch}
        for sub in list(self._subscribers):
            try:
                sub.queue.put_nowait((event, data))
            except asyncio.QueueFull:
                sub.overflow = True

    def publish(self, event: str, data: Any) -> None:
        """Publish from the event loop or from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():  # no subscriber can be listening: number it here
            with self._mu:
                self.seq += 1
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._deliver(event, data)
        else:
            loop.call_soon_threadsafe(self._deliver, event, data)

    async def stream(self, heartbeat_seconds: float) -> AsyncIterator[str]:
        """Yield SSE-formatted frames: a heartbeat at once, then events and heartbeats."""
        if self._closing:
            return
        sub = _Subscriber()
        self._subscribers.add(sub)
        try:
            yield "retry: 5000\n\n"
            yield format_sse("heartbeat", {"ts": _now()})  # heartbeats carry no seq
            while not self._closing:
                if sub.overflow:
                    # Events were lost: drop what is queued and say so (the client refetches GET /activity).
                    sub.overflow = False
                    while True:
                        try:
                            sub.queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    yield format_sse("resync", {"seq": self.seq, "epoch": self.epoch})
                    continue
                try:
                    item = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_seconds)
                    if item is None or self._closing:
                        return
                    event, data = item
                except TimeoutError:
                    event, data = "heartbeat", {"ts": _now()}
                yield format_sse(event, data)
        finally:
            self._subscribers.discard(sub)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def format_sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


bus = EventBus()
