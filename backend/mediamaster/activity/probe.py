"""Probes (plan §3.8, probe): a request such as a thumbnail, a webhook or a media-server refresh is
answered as it is today. When it runs longer than the threshold (two seconds), it is also shown as a
`probe` job with no Pause and no Stop, until it ends. A short probe creates no job row."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

THRESHOLD = 2.0  # seconds (plan §3.8)


async def run_probe(title: str, coro: Coroutine[Any, Any, Any], threshold: float = THRESHOLD) -> Any:
    from mediamaster.activity.runner import runner

    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(coro)
    done, _pending = await asyncio.wait({task}, timeout=threshold)
    if task in done:
        return task.result()

    def body(_ctx):  # the job's own thread waits for the probe; the probe itself runs on the loop
        return asyncio.run_coroutine_threadsafe(asyncio.shield(task), loop).result()

    job = runner.start("probe", title, "you", items=None, run=body)
    try:
        return await task
    finally:
        await asyncio.to_thread(runner.wait, job["id"], 5)
