"""Phase 10 part 2: the event stream notices what it missed (plan §3.7, prompt §6.2)."""

from __future__ import annotations

import asyncio
from contextlib import aclosing

from mediamaster.events import EventBus, QUEUE_SIZE, format_sse


def _frames_text(frames) -> list[str]:
    return [f.split("\n", 1)[0] for f in frames]


def test_shutdown_closes_idle_and_busy_event_streams():
    async def scenario():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        idle, busy = bus.stream(60), bus.stream(60)
        for stream in (idle, busy):
            await anext(stream)
            await anext(stream)
        pending = asyncio.create_task(anext(idle, None))
        await asyncio.sleep(0)
        bus.close_streams()
        assert await asyncio.wait_for(pending, 1) is None
        assert await anext(busy, None) is None
        assert await anext(bus.stream(60), None) is None
        assert bus.subscriber_count == 0
        bus.bind_loop(asyncio.get_running_loop())
        async with aclosing(bus.stream(60)) as reopened:
            assert (await anext(reopened)).startswith("retry:")

    asyncio.run(scenario())


def test_seq_epoch_and_resync():
    async def scenario():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        gen = bus.stream(heartbeat_seconds=30)
        head = [await gen.__anext__(), await gen.__anext__()]
        assert _frames_text(head)[0] == "retry: 5000"
        # every event carries a sequence number and the process epoch
        bus.publish("files", {"n": 1})
        bus.publish("files", {"n": 2})
        f1 = await gen.__anext__()
        f2 = await gen.__anext__()
        assert '"seq":' in f1 and '"epoch":"' + bus.epoch + '"' in f1
        seq1 = int(f1.split('"seq":', 1)[1].split(",", 1)[0].rstrip("}"))
        seq2 = int(f2.split('"seq":', 1)[1].split(",", 1)[0].rstrip("}"))
        assert seq2 == seq1 + 1
        # a subscriber that falls behind is told to resync, never dropped silently
        for i in range(QUEUE_SIZE * 10):
            bus.publish("files", {"n": i})
        got = await gen.__anext__()
        assert got.startswith("event: resync"), got[:60]
        assert '"seq":' in got and '"epoch":"' + bus.epoch + '"' in got
        bus.publish("files", {"n": "after"})
        after = await gen.__anext__()
        assert after.startswith("event: files") and '"after"' in after
        await gen.aclose()

    asyncio.run(scenario())


def test_reconnect_repairs_picture():
    """A reconnect after events were missed shows as a gap in seq (or a new epoch after a
    restart), so the client refetches GET /activity. The bus gives both facts."""
    async def scenario():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        gen = bus.stream(heartbeat_seconds=30)
        await gen.__anext__()
        await gen.__anext__()
        bus.publish("job", {"id": 1})
        first = await gen.__anext__()
        last_seq = int(first.split('"seq":', 1)[1].split(",", 1)[0].rstrip("}"))
        await gen.aclose()
        # three events happen while nobody is listening
        for i in range(3):
            bus.publish("job", {"id": 2, "i": i})
        gen2 = bus.stream(heartbeat_seconds=30)
        await gen2.__anext__()
        await gen2.__anext__()
        bus.publish("job", {"id": 3})
        resumed = await gen2.__anext__()
        new_seq = int(resumed.split('"seq":', 1)[1].split(",", 1)[0].rstrip("}"))
        assert new_seq != last_seq + 1, "a missed event must show as a gap in seq"
        assert new_seq == last_seq + 4  # three missed events, then this one
        await gen2.aclose()
        # after a restart the epoch changes, so a stale client sees it at once
        other = EventBus()
        assert other.epoch != bus.epoch

    asyncio.run(scenario())


def test_format_sse_is_unchanged_for_plain_data():
    assert format_sse("x", {"a": 1}) == 'event: x\ndata: {"a":1}\n\n'
