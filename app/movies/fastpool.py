"""2.39.0: the speed tools of the catalog (section ב), shared by TMDB, the account scans and the adult module.

TokenBucket     a global rate (TMDB documents about 40-50 requests a second per IP). A 429 slows it down by itself,
                waits exactly as long as asked (retry_after), then it grows back step by step.
AdaptiveLimit   how many things run together (groups scanned at once). A FloodWait halves it and waits exactly as asked;
                after a run of successes it grows back by one, up to its ceiling. Conservative by default.
run_pool        a pool of workers over an asyncio.Queue: no batch waits for its slowest member, cancel stops at once.
Meter           progress text: percent, items a second (moving average), time left, the current stage.
"""
from __future__ import annotations

import asyncio
import collections
import time


class TokenBucket:
    def __init__(self, rate: float = 40.0, burst: float | None = None, floor: float = 4.0, clock=time.monotonic,
                 sleep=asyncio.sleep):
        self.max_rate = float(rate)
        self.rate = float(rate)
        self.floor = float(floor)
        self.burst = float(burst if burst is not None else max(1.0, rate))
        self.tokens = self.burst
        self.clock, self.sleep = clock, sleep
        self.t = clock()
        self.pause_until = 0.0
        self.ok_since = clock()
        self.hits_429 = 0
        self._lock: asyncio.Lock | None = None

    def _refill(self, now: float) -> None:
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.rate < self.max_rate and now - self.ok_since > 5:         # 5 s without a 429: +15%, back up to the ceiling
            self.rate = min(self.max_rate, self.rate * 1.15)
            self.ok_since = now

    async def acquire(self) -> None:
        loop = asyncio.get_running_loop()
        if self._lock is None or getattr(self, "_loop", None) is not loop:      # (a new event loop: tests, a restart)
            self._lock, self._loop = asyncio.Lock(), loop
        async with self._lock:
            while True:
                now = self.clock()
                if now < self.pause_until:
                    await self.sleep(self.pause_until - now)
                    continue
                self._refill(now)
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await self.sleep((1 - self.tokens) / self.rate)

    def too_many(self, retry_after: float = 0) -> float:
        """A 429: slower from now on, and nothing goes out until retry_after has passed. -> the wait."""
        now = self.clock()
        self.hits_429 += 1
        self.rate = max(self.floor, self.rate * 0.85)
        self.tokens = 0
        self.ok_since = now
        wait = max(float(retry_after or 0), 1.0)
        self.pause_until = max(self.pause_until, now + wait)
        return wait


class AdaptiveLimit:
    """A semaphore whose size changes: smaller after a FloodWait, bigger again after successes."""

    def __init__(self, start: int = 2, ceiling: int = 4, floor: int = 1, grow_after: int = 20, sleep=asyncio.sleep):
        self.ceiling = max(1, int(ceiling))
        self.floor = max(1, min(int(floor), self.ceiling))
        self.n = max(self.floor, min(int(start), self.ceiling))
        self.grow_after = grow_after
        self.busy = 0
        self.ok = 0
        self.floods = 0
        self.pause_until = 0.0
        self.sleep = sleep
        self._cond: asyncio.Condition | None = None

    def _c(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or getattr(self, "_loop", None) is not loop:
            self._cond, self._loop = asyncio.Condition(), loop
        return self._cond

    async def __aenter__(self):
        c = self._c()
        async with c:
            while self.busy >= self.n:
                await c.wait()
            self.busy += 1
        wait = self.pause_until - time.monotonic()
        if wait > 0:
            await self.sleep(wait)
        return self

    async def __aexit__(self, *exc):
        c = self._c()
        async with c:
            self.busy -= 1
            c.notify_all()
        return False

    def success(self) -> None:
        self.ok += 1
        if self.ok >= self.grow_after and self.n < self.ceiling:
            self.n += 1
            self.ok = 0
            if self._cond is not None:
                asyncio.get_running_loop().create_task(self._wake())

    async def _wake(self):
        c = self._c()
        async with c:
            c.notify_all()

    def flood(self, seconds: float) -> float:
        """Telegram asked to wait: half as many at once, everybody waits exactly that long."""
        self.floods += 1
        self.ok = 0
        self.n = max(self.floor, self.n // 2)
        self.pause_until = max(self.pause_until, time.monotonic() + float(seconds or 0))
        return float(seconds or 0)


async def run_pool(items, work, workers: int = 30, on_done=None) -> int:
    """Runs `work(item)` over every item with `workers` workers. One failing item never stops the rest (it is passed
    to on_done with its exception). Cancelling the caller cancels every worker at once. -> how many were done."""
    q: asyncio.Queue = asyncio.Queue()
    n_items = 0
    for it in items:
        q.put_nowait(it)
        n_items += 1
    if not n_items:
        return 0
    done = 0

    async def worker():
        nonlocal done
        while True:
            try:
                it = q.get_nowait()
            except asyncio.QueueEmpty:
                return
            err = None
            res = None
            try:
                res = await work(it)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - one item never stops the pool
                err = e
            done += 1
            if on_done is not None:
                on_done(it, res, err)

    tasks = [asyncio.ensure_future(worker()) for _ in range(max(1, min(workers, n_items)))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
    return done


class Meter:
    """'פוסטרים מ-TMDB: 1,200/9,000 (13%) · 38/ש׳ · נותרו ~3 דק׳'. Kept to one edit every `every` seconds."""

    def __init__(self, stage: str = "", total: int = 0, every: float = 3.0, window: float = 30.0, clock=time.monotonic):
        self.stage, self.total, self.every, self.window, self.clock = stage, int(total), every, window, clock
        self.done = 0
        self.samples: collections.deque = collections.deque()
        self.last_emit = 0.0
        self.t0 = clock()

    def set(self, stage: str | None = None, total: int | None = None) -> None:
        if stage is not None and stage != self.stage:
            self.stage = stage
            self.samples.clear()
            self.t0 = self.clock()
            self.last_emit = 0.0
        if total is not None:
            self.total = int(total)

    def add(self, n: int = 1) -> None:
        self.done += n
        now = self.clock()
        self.samples.append((now, self.done))
        while self.samples and now - self.samples[0][0] > self.window:
            self.samples.popleft()

    def rate(self) -> float:
        if len(self.samples) < 2:
            el = self.clock() - self.t0
            return self.done / el if el > 0 and self.done else 0.0
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        return (d1 - d0) / (t1 - t0) if t1 > t0 else 0.0

    def eta(self) -> float | None:
        r = self.rate()
        if not self.total or r <= 0:
            return None
        return max(0.0, (self.total - self.done) / r)

    def text(self) -> str:
        parts = [self.stage] if self.stage else []
        if self.total:
            pct = min(100, int(self.done * 100 / max(1, self.total)))
            parts.append(f"{self.done:,}/{self.total:,} ({pct}%)")
        elif self.done:
            parts.append(f"{self.done:,}")
        r = self.rate()
        if r > 0:
            parts.append(f"{r:,.1f}/ש׳" if r < 10 else f"{r:,.0f}/ש׳")
        e = self.eta()
        if e is not None:
            parts.append("נותרו ~" + human_secs(e))
        return " · ".join(parts)

    def due(self, force: bool = False) -> bool:
        now = self.clock()
        if force or now - self.last_emit >= self.every:
            self.last_emit = now
            return True
        return False


def speed(name: str, default: int) -> int:
    """The speed settings (always on, no switch): SPEED_<NAME> in .env, or meta speed:<name>, or the default.
    tmdb_workers 30 · tmdb_rate 40 (a second) · scan_parallel 4 · images 16."""
    import os
    v = os.environ.get("SPEED_" + name.upper(), "")
    if not v and _DB is not None:
        try:
            v = _DB.meta_get("speed:" + name, "")
        except Exception:  # noqa: BLE001
            v = ""
    try:
        return max(1, int(float(v))) if v else default
    except ValueError:
        return default


_DB = None


def bind(db) -> None:
    global _DB
    _DB = db


def human_secs(s: float) -> str:
    s = int(s)
    if s < 60:
        return f"{s} שנ׳"
    if s < 3600:
        return f"{s // 60} דק׳"
    if s < 86400:
        return f"{s // 3600} שע׳ {s % 3600 // 60} דק׳"
    return f"{s // 86400} ימים {s % 86400 // 3600} שע׳"
