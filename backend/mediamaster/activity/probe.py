"""Probes (plan §3.8, probe): a request such as a thumbnail, a webhook or a media-server refresh is
answered as it is today. When it runs longer than the threshold (two seconds), it is also shown as a
`probe` job with no Pause and no Stop, until it ends. A short probe creates no job row."""

from __future__ import annotations

import asyncio
import concurrent.futures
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

    def body(ctx):  # the job's own thread waits for the probe; the probe itself runs on the loop
        # Phase 10 fix: the wait is in slices with a checkpoint, so a shutdown (or Stop) ends the body
        # instead of leaving its thread blocked on a loop that is closing.
        fut = asyncio.run_coroutine_threadsafe(asyncio.shield(task), loop)
        while True:
            try:
                return fut.result(timeout=0.1)
            except concurrent.futures.TimeoutError:
                try:
                    ctx.checkpoint()
                except BaseException:
                    fut.cancel()
                    raise

    job = runner.start("probe", title, "you", items=None, run=body)
    try:
        return await task
    finally:
        await asyncio.to_thread(runner.wait, job["id"], 5)


def run_sync_probe(title: str, fn, threshold: float = THRESHOLD) -> Any:
    """The same rule for a blocking probe (the encoder probe runs in a worker thread): `fn` runs in its
    own thread, and when it is still running after the threshold a `probe` job shows it until it ends.
    Returns fn's value, or raises what fn raised (plan §3.8, probe; P2 probes conversion)."""
    import threading

    from mediamaster.activity.runner import runner

    box: dict[str, Any] = {}
    done = threading.Event()

    def work() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=work, name="probe", daemon=True).start()
    if not done.wait(threshold):
        def hold(ctx):  # Phase 10 fix: checkpoints, so a shutdown or Stop ends the wait
            while not done.wait(0.1):
                ctx.checkpoint()
            return None

        job = runner.start("probe", title, "you", items=None, run=hold)
        try:
            done.wait()
        finally:
            runner.wait(job["id"], timeout=5)
    else:
        done.wait()
    if "error" in box:
        raise box["error"]
    return box.get("value")
