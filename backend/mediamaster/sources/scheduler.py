"""The one request scheduler (SPEC §5.2 HTTP wrapper, §5.7 rules 1 – 9).

Every source request passes through `Scheduler.get_json`. No other module may import
httpx (a test enforces this). Per source it provides:

- spacing at or below the mediamaster rate (rule 1) with a concurrency cap and two
  lanes, interactive ahead of background (rule 2);
- quota headers with a 10% reserve (rule 3);
- `429` / `Retry-After`: pause, halve, then +10% per clean minute (rule 4);
- persisted limiter state (rule 5) and daily caps (rule 6);
- a SQLite response cache with TTLs and conditional requests (rule 7);
- coalescing of identical in-flight requests (rule 8);
- a circuit breaker, an identifying User-Agent and key redaction in logs.

There are no polling loops: a queue's dispatcher task exists only while requests wait.

Ordering is decided synchronously, at the moment `get_json` is called, never by how fast
a thread finishes: the coalescing slot and the request's place in its lane are taken
before the first `await`. A request keeps its place while its cache lookup runs in a
thread; the dispatcher never grants a later or lower-priority request ahead of it. All
database writes go through one writer thread, so they never contend for SQLite's lock.
"""

from __future__ import annotations

import asyncio
import email.utils
import functools
import hashlib
import heapq
import itertools
import json
import logging
import math
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from mediamaster import __version__
from mediamaster.models import ProviderCache, SourceState
from mediamaster.sources.base import (
    BadKey,
    DailyCapReached,
    NotFound,
    NotReachable,
    SourcePaused,
)
from mediamaster.sources.catalogue import SOURCES, SourceDef
from mediamaster.sources.secrets import redact

log = logging.getLogger("mediamaster.sources")

INTERACTIVE = 0
BACKGROUND = 1

DAY = 86400
TTL_SEARCH = 7 * DAY
TTL_ENDED = 90 * DAY
TTL_AIRING = DAY
TTL_NOT_FOUND = DAY

FAILURES_TO_OPEN = 5  # circuit breaker: N consecutive failures ...
CIRCUIT_SECONDS = 600  # ... make the source degraded for M seconds
DEFAULT_RETRY_AFTER = 60.0
MIN_FACTOR = 1 / 64
RESERVE = 0.10
CACHE_CAP_BYTES = 200 * 1024 * 1024
PRUNE_EVERY = 200

_SECRET_PARAMS = {"api_key", "apikey", "key", "token"}

USER_AGENT = f"mediamaster/{__version__} (self-hosted media organizer)"


class Clock:
    """Wall clock. Tests substitute a virtual clock so budget tests run instantly."""

    def now(self) -> float:
        return time.time()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))


def _utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def cache_key(source: str, url: str, params: dict | None, method: str = "GET",
              body: Any = None) -> str:
    # Credentials are left out of the key, so the cache never depends on (or stores) them.
    safe = {k: v for k, v in (params or {}).items() if k not in _SECRET_PARAMS}
    q = urlencode(sorted(safe.items()), doseq=True)
    extra = "" if body is None else " " + json.dumps(body, sort_keys=True)
    return hashlib.sha256(f"{source} {method} {url}?{q}{extra}".encode()).hexdigest()


@dataclass
class _ReqOpts:
    method: str = "GET"
    json_body: Any = None
    parse: str = "json"  # json | text
    store: bool = True


@dataclass
class CacheEntry:
    status: int
    body: str | None
    etag: str | None
    last_modified: str | None
    expires_at: float


class Store:
    """Synchronous persistence. Reads run in the default thread pool (WAL readers never
    block); writes run on one dedicated writer thread, in submission order."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._sf = session_factory
        self._puts = 0
        self._writer: ThreadPoolExecutor | None = None

    @property
    def writer(self) -> ThreadPoolExecutor:
        if self._writer is None:
            self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mm-db-write")
        return self._writer

    def close(self) -> None:
        if self._writer is not None:
            self._writer.shutdown(wait=True)
            self._writer = None

    def load_state(self, source: str) -> dict:
        with self._sf() as db:
            row = db.get(SourceState, source)
            if row is None:
                return {}
            return {c.name: getattr(row, c.name) for c in SourceState.__table__.columns}

    def load_states(self, sources: list[str]) -> dict[str, dict]:
        with self._sf() as db:
            rows = db.scalars(select(SourceState).where(SourceState.source_id.in_(sources))) if sources else []
            return {r.source_id: {c.name: getattr(r, c.name) for c in SourceState.__table__.columns}
                    for r in rows}

    def save_state(self, source: str, fields: dict) -> None:
        with self._sf() as db:
            row = db.get(SourceState, source)
            if row is None:
                row = SourceState(source_id=source, rate_factor=1.0, consecutive_failures=0,
                                  cap_count=0)
                db.add(row)
            for k, v in fields.items():
                setattr(row, k, v)
            db.commit()

    def cache_get(self, key: str) -> CacheEntry | None:
        with self._sf() as db:
            row = db.get(ProviderCache, key)
            if row is None:
                return None
            return CacheEntry(row.status, row.body, row.etag, row.last_modified, row.expires_at)

    def cache_put(self, key: str, source: str, url: str, status: int, body: str | None,
                  etag: str | None, last_modified: str | None, now: float, ttl: float) -> None:
        with self._sf() as db:
            row = db.get(ProviderCache, key)
            if row is None:
                row = ProviderCache(key=key)
                db.add(row)
            row.source_id, row.url, row.status, row.body = source, url, status, body
            row.etag, row.last_modified = etag, last_modified
            row.fetched_at, row.expires_at = now, now + ttl
            row.size = len(body or "") + len(url)
            db.commit()
        self._puts += 1
        if self._puts % PRUNE_EVERY == 0:
            self.prune(CACHE_CAP_BYTES)

    def cache_touch(self, key: str, now: float, ttl: float) -> None:
        with self._sf() as db:
            row = db.get(ProviderCache, key)
            if row is not None:
                row.fetched_at, row.expires_at = now, now + ttl
                db.commit()

    def prune(self, cap_bytes: int) -> int:
        """Retention (SPEC §3.1): evict the oldest cache rows above the cap. Rows only."""
        removed = 0
        with self._sf() as db:
            total = db.scalar(select(func.coalesce(func.sum(ProviderCache.size), 0))) or 0
            while total > cap_bytes:
                rows = db.execute(
                    select(ProviderCache.key, ProviderCache.size)
                    .order_by(ProviderCache.fetched_at).limit(500)
                ).all()
                if not rows:
                    break
                keys = []
                for k, size in rows:
                    keys.append(k)
                    total -= size
                    if total <= cap_bytes:
                        break
                db.execute(delete(ProviderCache).where(ProviderCache.key.in_(keys)))
                removed += len(keys)
            db.commit()
        return removed


class _Ticket:
    """A request's place in its source's line: (lane, arrival order)."""

    __slots__ = ("lane", "seq", "fut", "ready", "done")

    def __init__(self, lane: int, seq: int, fut: asyncio.Future) -> None:
        self.lane, self.seq, self.fut = lane, seq, fut
        self.ready = False
        self.done = False

    def __lt__(self, other: _Ticket) -> bool:
        return (self.lane, self.seq) < (other.lane, other.seq)


class SourceQueue:
    def __init__(self, sched: Scheduler, sdef: SourceDef, state: dict) -> None:
        self.s = sched
        self.sdef = sdef
        now = sched.clock.now()
        self.factor: float = state.get("rate_factor") or 1.0
        self.paused_until: float | None = state.get("paused_until")
        self.pause_reason: str | None = state.get("pause_reason")
        self.last_raise_at: float | None = state.get("last_raise_at")
        self.failures: int = state.get("consecutive_failures") or 0
        self.circuit_until: float | None = state.get("circuit_open_until")
        self.cap_day: str | None = state.get("cap_day")
        self.cap_count: int = state.get("cap_count") or 0
        self.titles_dump_at: float | None = state.get("titles_dump_at")
        last = state.get("last_request_at")
        self._last_saved_request = last
        # Restart safety (rule 5): if requests happened within the longest window before
        # the restart, wait out that window before the first new request.
        longest = max((p for _, p in sdef.limits), default=0.0)
        self.next_allowed = now
        if last is not None and now - last < longest + 1:
            self.next_allowed = last + longest + 1
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sem = asyncio.Semaphore(max(1, sdef.concurrency))
        self._changed = asyncio.Event()
        self._waiters: list[_Ticket] = []
        self._seq = itertools.count()
        self._dispatcher: asyncio.Task | None = None
        # Statistics for Settings → Sources (visibility, §5.7).
        self.starts: deque[float] = deque(maxlen=2000)
        self.cache_hits = 0
        self.cache_misses = 0

    # --- rate --------------------------------------------------------------------------

    def current_factor(self, now: float) -> float:
        """Rule 4 recovery: +10% per clean minute after a pause, up to the ceiling."""
        if self.factor < 1.0 and self.last_raise_at is not None and now >= self.last_raise_at:
            minutes = int((now - self.last_raise_at) // 60)
            if minutes > 0:
                self.factor = min(1.0, self.factor * (1.1 ** minutes))
                self.last_raise_at += minutes * 60
                self.s._persist(self.sdef.id, rate_factor=self.factor,
                                last_raise_at=self.last_raise_at)
        return self.factor

    def spacing(self, now: float) -> float:
        return self.sdef.spacing / self.current_factor(now)

    # --- admission ---------------------------------------------------------------------

    def _check_open(self, now: float, wait_if_paused: bool) -> None:
        sid = self.sdef.id
        if self.circuit_until and self.circuit_until > now:
            raise NotReachable(sid, f"{self.sdef.name} failed several times in a row; "
                                    f"mediamaster is leaving it alone until "
                                    f"{_hhmm(self.circuit_until)}.")
        if self.paused_until and self.paused_until > now and not wait_if_paused:
            raise SourcePaused(sid, f"{self.sdef.name} asked mediamaster to slow down; "
                                    f"paused until {_hhmm(self.paused_until)}.",
                               self.paused_until)
        if self.sdef.daily_cap is not None:
            if self.cap_day == _utc_day(now) and self.cap_count >= self.sdef.daily_cap:
                raise DailyCapReached(sid, f"{self.sdef.name} daily limit of "
                                           f"{self.sdef.daily_cap} lookups is used up; "
                                           "it resets at midnight UTC.")

    def _bind(self) -> None:
        """asyncio primitives belong to one loop; rebuild them if the loop changed (tests
        run several loops in one process; production has one)."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._sem = asyncio.Semaphore(max(1, self.sdef.concurrency))
            self._changed = asyncio.Event()
            self._waiters = []
            self._dispatcher = None

    def reserve(self, lane: int) -> _Ticket:
        """Take a place in line now (synchronously). The ticket is not ready until the
        caller has checked the cache; until then nothing behind it is granted."""
        self._bind()
        t = _Ticket(lane, next(self._seq), self._loop.create_future())
        heapq.heappush(self._waiters, t)
        return t

    def ready(self, t: _Ticket, wait_if_paused: bool) -> None:
        self._check_open(self.s.clock.now(), wait_if_paused)  # raises: caller withdraws
        t.ready = True
        self._kick()

    def withdraw(self, t: _Ticket) -> None:
        if not t.done:
            t.done = True
            self._kick()

    async def wait(self, t: _Ticket) -> None:
        try:
            await t.fut
        except asyncio.CancelledError:
            # Granted, but the caller went away before using it: give the slot back.
            if t.fut.done() and not t.fut.cancelled() and t.fut.exception() is None:
                self._sem.release()
            self.withdraw(t)
            raise

    def release(self) -> None:
        self._sem.release()

    def _kick(self) -> None:
        self._changed.set()
        if self._waiters and (self._dispatcher is None or self._dispatcher.done()):
            self._dispatcher = self._loop.create_task(self._dispatch())

    def _head(self) -> _Ticket | None:
        while self._waiters and (self._waiters[0].done or self._waiters[0].fut.done()):
            heapq.heappop(self._waiters)
        return self._waiters[0] if self._waiters else None

    def _gate(self) -> float:
        return max(self.next_allowed, self.paused_until or 0.0)

    async def _dispatch(self) -> None:
        clock = self.s.clock
        while True:
            head = self._head()
            if head is None:
                return
            if not head.ready:  # its cache lookup is still running: keep its place
                self._changed.clear()
                await self._changed.wait()
                continue
            now = clock.now()
            if self._gate() > now:
                await clock.sleep(self._gate() - now)
                continue
            await self._sem.acquire()
            head = self._head()  # a higher-priority request may have arrived meanwhile
            now = clock.now()
            if head is None or not head.ready or self._gate() > now:
                self._sem.release()
                continue
            heapq.heappop(self._waiters)
            head.done = True
            try:
                self._check_open(now, wait_if_paused=True)
            except Exception as exc:  # circuit opened or cap reached while waiting
                self._sem.release()
                head.fut.set_exception(exc)
                continue
            # The tiny margin keeps float rounding from ever fitting one extra request.
            self.next_allowed = now + self.spacing(now) + 1e-6
            self._grant(now)
            head.fut.set_result(now)

    def _grant(self, now: float) -> None:
        self.starts.append(now)
        fields: dict[str, Any] = {}
        if self.sdef.daily_cap is not None:
            day = _utc_day(now)
            if self.cap_day != day:
                self.cap_day, self.cap_count = day, 0
            self.cap_count += 1
            fields.update(cap_day=self.cap_day, cap_count=self.cap_count)
        if (self._last_saved_request is None or now - self._last_saved_request >= 1.0
                or fields):
            self._last_saved_request = now
            fields["last_request_at"] = now
        if fields:
            self.s._persist(self.sdef.id, **fields)

    # --- outcomes ----------------------------------------------------------------------

    def pause(self, until: float, reason: str, halve: bool) -> None:
        now = self.s.clock.now()
        self.paused_until = max(until, self.paused_until or 0.0)
        self.pause_reason = reason
        fields: dict[str, Any] = {"paused_until": self.paused_until, "pause_reason": reason}
        if halve:
            self.factor = max(MIN_FACTOR, self.current_factor(now) / 2)
            self.last_raise_at = self.paused_until
            fields.update(rate_factor=self.factor, last_raise_at=self.last_raise_at,
                          last_429_at=now)
        self.s._persist(self.sdef.id, **fields)
        log.warning("%s paused until %s (%s); rate now %.0f%% of ceiling",
                    self.sdef.id, _hhmm(self.paused_until), reason, self.factor * 100)

    def lift_key_pause(self) -> bool:
        """End a pause the source started because it refused the key or client name: new credentials
        deserve a try at once. Pauses for bans and rate limits stay."""
        if not self.paused_until or "refused the client" not in (self.pause_reason or ""):
            return False
        self.paused_until, self.pause_reason = None, None
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # a sync route's worker thread: write it here (it may block, the loop does not)
            self.s.store.save_state(self.sdef.id, {"paused_until": None, "pause_reason": None})
        else:
            self.s._persist(self.sdef.id, paused_until=None, pause_reason=None)
        log.info("%s: pause lifted, new credentials were saved", self.sdef.id)
        return True

    def success(self) -> None:
        if self.failures:
            self.failures = 0
            self.s._persist(self.sdef.id, consecutive_failures=0)

    def failure(self) -> None:
        self.failures += 1
        fields: dict[str, Any] = {"consecutive_failures": self.failures}
        if self.failures >= FAILURES_TO_OPEN:
            self.circuit_until = self.s.clock.now() + CIRCUIT_SECONDS
            self.failures = 0
            fields.update(circuit_open_until=self.circuit_until, consecutive_failures=0)
            log.warning("%s degraded until %s after repeated failures",
                        self.sdef.id, _hhmm(self.circuit_until))
        self.s._persist(self.sdef.id, **fields)

    def observe_headers(self, headers: httpx.Headers) -> None:
        """Rule 3: stop while a 10% reserve remains and resume at the reset time."""
        rem = headers.get("x-ratelimit-remaining") or headers.get("ratelimit-remaining")
        lim = headers.get("x-ratelimit-limit") or headers.get("ratelimit-limit")
        if rem is None or lim is None:
            return
        try:
            remaining, limit = int(float(rem)), int(float(lim))
        except ValueError:
            return
        if limit <= 0 or remaining > math.ceil(limit * RESERVE):
            return
        reset = headers.get("x-ratelimit-reset") or headers.get("ratelimit-reset")
        now = self.s.clock.now()
        until = now + 60.0
        if reset:
            try:
                r = float(reset)
                until = r if r > 1e9 else now + r
            except ValueError:
                pass
        self.pause(until, "quota reserve reached", halve=False)

    def stats(self, now: float) -> dict:
        window = max((p for _, p in self.sdef.limits), default=60.0)
        recent = sum(1 for t in self.starts if t > now - window)
        n, _ = min(self.sdef.limits, key=lambda w: w[0] / w[1]) if self.sdef.limits else (0, 1)
        looked = self.cache_hits + self.cache_misses
        factor = self.current_factor(now)
        out = {
            "rate": self.sdef.rate_text(factor) if self.sdef.limits else "no network",
            "ceiling": self.sdef.rate_text(1.0) if self.sdef.limits else "no network",
            "rate_percent": round(factor * 100),
            "calls_in_window": recent,
            "window_seconds": window,
            "window_ceiling": n,
            "cache_hit_rate": round(self.cache_hits / looked, 3) if looked else None,
            "daily_cap": self.sdef.daily_cap,
            "daily_used": self.cap_count if self.cap_day == _utc_day(now) else 0,
            "paused_until": self.paused_until if (self.paused_until or 0) > now else None,
            "pause_reason": self.pause_reason if (self.paused_until or 0) > now else None,
            "degraded_until": self.circuit_until if (self.circuit_until or 0) > now else None,
        }
        out["status"] = budget_words(out, bool(self.sdef.limits))
        return out


def _span(seconds: float) -> str:
    if seconds == 1:
        return "second"
    if seconds == 60:
        return "minute"
    if seconds % 3600 == 0:
        return f"{seconds / 3600:g} hours" if seconds != 3600 else "hour"
    return f"{seconds:g} seconds"


def budget_words(b: dict, networked: bool) -> str:
    """One plain-words line for Settings › Sources (SPEC §5.7 "Visibility")."""
    if not networked:
        return "Works from the downloaded lists; makes no calls to look things up."
    parts = []
    if b["rate_percent"] < 100:
        parts.append(f"Slowed to {b['rate']} after being asked to slow down (most {b['ceiling']})")
    else:
        parts.append(f"At most {b['ceiling']}")
    parts.append(f"{b['calls_in_window']} of {b['window_ceiling']} calls in the last {_span(b['window_seconds'])}")
    hit = b["cache_hit_rate"]
    parts.append("nothing looked up yet" if hit is None else f"{round(hit * 100)}% answered from the cache")
    if b["daily_cap"]:
        parts.append(f"{b['daily_used']} of {b['daily_cap']} calls today")
    if b["paused_until"]:
        parts.append(f"paused until {_hhmm(b['paused_until'])}"
                     + (f" ({b['pause_reason']})" if b.get("pause_reason") else ""))
    if b["degraded_until"]:
        parts.append(f"not answering; tried again after {_hhmm(b['degraded_until'])}")
    return " · ".join(parts)


def _raw_wanted(url: str) -> bool:
    """A .gz file is kept compressed on disk (the parser streams it through gzip)."""
    return url.endswith(".gz")


def _hhmm(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def _retry_after(value: str | None, now: float) -> float:
    if not value:
        return now + DEFAULT_RETRY_AFTER
    try:
        return now + max(0.0, float(value))
    except ValueError:
        pass
    try:
        return email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return now + DEFAULT_RETRY_AFTER


TTL = int | float | Callable[[Any], float]


class Scheduler:
    def __init__(self, session_factory: Callable[[], Session], *, clock: Clock | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sources: dict[str, SourceDef] | None = None) -> None:
        self.clock = clock or Clock()
        self.store = Store(session_factory)
        self.sources = sources or SOURCES
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._queues: dict[str, SourceQueue] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self._writes: set[asyncio.Task] = set()
        self._writers: dict[str, asyncio.Task] = {}
        self._pending: dict[str, dict] = {}

    # --- lifecycle ---------------------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(20.0, connect=10.0),
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                follow_redirects=True,
            )
        return self._client

    async def close(self) -> None:
        await self.flush()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await asyncio.to_thread(self.store.close)

    def queue_now(self, source: str) -> SourceQueue:
        """The source's queue, created synchronously on first use (one primary-key read
        per source per process), so callers can take their place in line at once."""
        q = self._queues.get(source)
        if q is None:
            q = SourceQueue(self, self.sources[source], self.store.load_state(source))
            self._queues[source] = q
        return q

    async def queue(self, source: str) -> SourceQueue:
        """The source's queue; a missing one reads its state in a worker thread, never on
        the event loop (a blocking pool checkout there can deadlock with the threadpool)."""
        q = self._queues.get(source)
        if q is None:
            state = await asyncio.to_thread(self.store.load_state, source)
            q = self._queues.get(source)  # created meanwhile by another caller
            if q is None:
                q = SourceQueue(self, self.sources[source], state)
                self._queues[source] = q
        return q

    async def preload(self) -> None:
        """Create every source's queue at startup in one worker-thread read, so requests
        never read limiter state on the event loop. Without it, the first Settings load
        (about nine requests at once, all holding pool connections in threads whose
        teardown needs the loop) could stall the loop on the pool for 30 s and answer 500."""
        missing = [sid for sid in self.sources if sid not in self._queues]
        states = await asyncio.to_thread(self.store.load_states, missing)
        for sid in missing:
            if sid not in self._queues:
                self._queues[sid] = SourceQueue(self, self.sources[sid], states.get(sid, {}))

    async def _write(self, fn: Callable, *args: Any) -> Any:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.store.writer, functools.partial(fn, *args))

    def _persist(self, source: str, **fields: Any) -> None:
        """Queue a limiter-state write. Writes per source are merged and applied in order
        by one short-lived writer task, so the caller never blocks on the database."""
        self._pending.setdefault(source, {}).update(fields)
        if source not in self._writers:
            task = asyncio.get_running_loop().create_task(self._write_loop(source))
            self._writers[source] = task
            self._writes.add(task)
            task.add_done_callback(self._writes.discard)

    async def _write_loop(self, source: str) -> None:
        try:
            while self._pending.get(source):
                fields = self._pending.pop(source)
                try:
                    await self._write(self.store.save_state, source, fields)
                except Exception:  # noqa: BLE001 - state is re-written on the next change
                    log.exception("could not save limiter state for %s", source)
        finally:
            self._writers.pop(source, None)
            # Remove itself here rather than only through a done-callback: flush() must
            # never see a finished writer as outstanding.
            self._writes.discard(asyncio.current_task())  # type: ignore[arg-type]

    async def flush(self) -> None:
        """Wait until every queued write is on disk. Waits only on unfinished tasks, so it
        cannot spin: it returns when none are left and otherwise truly blocks."""
        while True:
            finished = [t for t in self._writes if t.done()]
            self._writes.difference_update(finished)
            live = list(self._writes)
            if not live:
                return
            await asyncio.wait(live)

    # --- requests ----------------------------------------------------------------------

    async def get_json(self, source: str, url: str, *, params: dict | None = None,
                       headers: dict | None = None, ttl: TTL = TTL_SEARCH,
                       lane: int = BACKGROUND, wait_if_paused: bool = True,
                       use_cache: bool = True, not_found_ttl: float = TTL_NOT_FOUND,
                       method: str = "GET", json_body: Any = None, parse: str = "json",
                       store: bool = True) -> Any:
        """One request through the source's queue.

        `method` / `json_body` serve GraphQL (AniList) and logins (TVDB); `parse="text"`
        returns the body as text (AniDB XML); `store=False` keeps the response out of the
        cache (a login answer carries a token)."""
        q = self.queue_now(source)
        key = cache_key(source, url, params, method, json_body)
        opts = _ReqOpts(method, json_body, parse, store)
        # Everything up to here is synchronous: an identical request already in flight
        # (even one still checking the cache) is joined, never duplicated (rule 8).
        shared = self._inflight.get(key)
        if shared is not None:
            status, body = await asyncio.shield(shared)
            return self._decode(source, status, body, parse)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())
        self._inflight[key] = fut
        ticket = q.reserve(lane)  # place in line taken at call time (rule 2)
        try:
            status, body = await self._resolve(q, ticket, key, url, params, headers, ttl,
                                               wait_if_paused, use_cache, not_found_ttl, opts)
            fut.set_result((status, body))
        except asyncio.CancelledError:
            fut.cancel()
            raise
        except BaseException as exc:
            fut.set_exception(exc)
            raise
        finally:
            self._inflight.pop(key, None)
            q.withdraw(ticket)
        return self._decode(source, status, body, parse)

    async def _resolve(self, q: SourceQueue, ticket: _Ticket, key: str, url: str,
                       params: dict | None, headers: dict | None, ttl: TTL,
                       wait_if_paused: bool, use_cache: bool,
                       not_found_ttl: float, opts: _ReqOpts) -> tuple[int, str | None]:
        entry: CacheEntry | None = None
        if use_cache:
            entry = await asyncio.to_thread(self.store.cache_get, key)
            if entry is not None and entry.expires_at > self.clock.now():
                q.cache_hits += 1
                q.withdraw(ticket)
                return entry.status, entry.body
            q.cache_misses += 1
        return await self._fetch(q, ticket, key, url, params, headers, ttl, wait_if_paused,
                                 entry, not_found_ttl, opts)

    def _decode(self, source: str, status: int, body: str | None, parse: str = "json") -> Any:
        if status == 404:
            raise NotFound(source, f"{self.sources[source].name} has no entry for this.")
        if parse == "text":
            return body
        return json.loads(body) if body else None

    async def _fetch(self, q: SourceQueue, ticket: _Ticket, key: str, url: str,
                     params: dict | None, headers: dict | None, ttl: TTL, wait_if_paused: bool,
                     entry: CacheEntry | None, not_found_ttl: float,
                     opts: _ReqOpts | None = None) -> tuple[int, str | None]:
        opts = opts or _ReqOpts()
        sid, name = q.sdef.id, q.sdef.name
        hdrs = dict(headers or {})
        if entry is not None and entry.status == 200:
            if entry.etag:
                hdrs["If-None-Match"] = entry.etag
            if entry.last_modified:
                hdrs["If-Modified-Since"] = entry.last_modified
        q.ready(ticket, wait_if_paused)
        await q.wait(ticket)
        try:
            resp = await self._http().request(opts.method, url, params=params, headers=hdrs,
                                              json=opts.json_body)
        except httpx.HTTPError as exc:
            q.failure()
            log.info("%s request failed: %s", sid, redact(f"{type(exc).__name__} {url}"))
            raise NotReachable(sid, f"{name} is not reachable from this server right now.") \
                from None
        finally:
            q.release()
        now = self.clock.now()
        q.observe_headers(resp.headers)
        safe_url = redact(str(resp.request.url))
        code = resp.status_code
        if code == 429:
            until = _retry_after(resp.headers.get("retry-after"), now)
            q.pause(until, "the source answered 429 Too Many Requests", halve=True)
            raise SourcePaused(sid, f"{name} asked mediamaster to slow down; paused until "
                                    f"{_hhmm(until)}.", until)
        if code in (401, 403):
            q.success()
            err = BadKey(sid, f"{name} did not accept the key.")
            # The body (never cached) lets a client tell a refused key from another refusal
            # sent with the same status (OMDb: "Request limit reached!" with 401).
            err.body = resp.text[:2000]
            raise err
        if code == 304 and entry is not None and opts.store:
            q.success()
            await self._write(self.store.cache_touch, key, now,
                                    self._ttl(ttl, entry.body))
            return entry.status, entry.body
        if code == 404:
            q.success()
            if opts.store:
                await self._write(self.store.cache_put, key, sid, safe_url, 404, None,
                                  None, None, now, not_found_ttl)
            return 404, None
        if code >= 500:
            q.failure()
            raise NotReachable(sid, f"{name} is having trouble (it answered {code}).")
        if code != 200:
            q.failure()
            raise NotReachable(sid, f"{name} gave an unexpected answer ({code}).")
        q.success()
        body = resp.text
        if opts.parse == "json":
            try:
                json.loads(body)
            except ValueError:
                raise NotReachable(sid, f"{name} sent something that is not valid data.") \
                    from None
        if not opts.store:
            return 200, body
        await self._write(
            self.store.cache_put, key, sid, safe_url, 200, body,
            resp.headers.get("etag"), resp.headers.get("last-modified"), now,
            self._ttl(ttl, body))
        return 200, body

    @staticmethod
    def _ttl(ttl: TTL, body: str | None) -> float:
        if callable(ttl):
            try:
                try:
                    data = json.loads(body) if body else None
                except ValueError:
                    data = body  # a text body (AniDB XML) is passed as it is
                return float(ttl(data))
            except Exception:  # noqa: BLE001 - fall back to the shortest TTL
                return TTL_AIRING
        return float(ttl)

    # --- hard caps for strict sources (rule 6) -----------------------------------------

    async def claim_titles_dump(self, source: str = "anidb") -> None:
        """Record one AniDB anime-titles download; refuse a second within 24 hours."""
        q = await self.queue(source)
        now = self.clock.now()
        if q.titles_dump_at is not None and now - q.titles_dump_at < DAY:
            raise DailyCapReached(source, "The AniDB title list was already downloaded in "
                                          "the last 24 hours; mediamaster uses that copy.")
        q.titles_dump_at = now
        await self._write(self.store.save_state, source, {"titles_dump_at": now})

    # --- whole-file downloads (mapping datasets, SPEC §5.5) ----------------------------

    async def download(self, source: str, url: str, dest: str, *, etag: str | None = None,
                       last_modified: str | None = None, max_bytes: int = 512 * 1024 * 1024,
                       lane: int = BACKGROUND, on_progress=None) -> dict:
        """Stream one file to `dest` through the source's queue (spacing, pause, circuit
        breaker). Conditional when `etag` / `last_modified` are given. Returns
        {"status": 200 | 304, "etag", "last_modified", "bytes"}. Never retries."""
        q = self.queue_now(source)
        sid, name = q.sdef.id, q.sdef.name
        ticket = q.reserve(lane)
        try:
            hdrs = {"Accept": "*/*"}
            if etag:
                hdrs["If-None-Match"] = etag
            if last_modified:
                hdrs["If-Modified-Since"] = last_modified
            q.ready(ticket, True)
            await q.wait(ticket)
            try:
                async with self._http().stream("GET", url, headers=hdrs,
                                               timeout=httpx.Timeout(120.0, connect=15.0)) as resp:
                    code = resp.status_code
                    q.observe_headers(resp.headers)
                    if code == 429:
                        until = _retry_after(resp.headers.get("retry-after"), self.clock.now())
                        q.pause(until, "the source answered 429 Too Many Requests", halve=True)
                        raise SourcePaused(sid, f"{name} asked mediamaster to slow down; "
                                                f"paused until {_hhmm(until)}.", until)
                    if code == 304:
                        q.success()
                        return {"status": 304, "etag": etag, "last_modified": last_modified,
                                "bytes": 0}
                    if code != 200:
                        q.failure()
                        raise NotReachable(sid, f"{name} gave an unexpected answer ({code}).")
                    size = reported = 0
                    with open(dest, "wb") as fh:
                        async for chunk in resp.aiter_raw() if _raw_wanted(url) \
                                else resp.aiter_bytes():
                            size += len(chunk)
                            if size > max_bytes:
                                raise NotReachable(sid, f"{name} sent a file larger than "
                                                        "expected; it was not used.")
                            await asyncio.to_thread(fh.write, chunk)
                            if on_progress and size - reported >= 1024 * 1024:
                                await asyncio.to_thread(on_progress, size)
                                reported = size
                    if on_progress:
                        await asyncio.to_thread(on_progress, size)
                    length = resp.headers.get("content-length")
                    if length and length.isdigit() and not resp.headers.get("content-encoding") and size != int(length):
                        raise NotReachable(sid, f"{name} download was incomplete; it was not used.")
                    q.success()
                    return {"status": 200, "etag": resp.headers.get("etag"),
                            "last_modified": resp.headers.get("last-modified"), "bytes": size}
            except httpx.HTTPError as exc:
                q.failure()
                log.info("%s download failed: %s", sid, redact(f"{type(exc).__name__} {url}"))
                raise NotReachable(sid, f"{name} is not reachable from this server right now.") \
                    from None
            finally:
                q.release()
        finally:
            q.withdraw(ticket)

    async def budget(self) -> list[dict]:
        now = self.clock.now()
        out = []
        for sid, sdef in self.sources.items():
            q = await self.queue(sid)
            out.append({"id": sid, "name": sdef.name, **q.stats(now)})
        return out
