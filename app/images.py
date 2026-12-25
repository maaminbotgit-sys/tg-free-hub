"""Pictures of titles (posters, backdrops, logos) for the posts the bot builds. 2.40.5: read straight from TMDB.

* The movies app loads its pictures from TMDB by itself (phone_direct_images); they never pass through the server.
* The bot needs the bytes only for the moment it draws a banner. Nothing is downloaded ahead and nothing is written to
  the disk (2.39.0 - 2.40.4 kept every picture of the catalog in data/imgcache; slim.py deletes that folder).
* image_pool: the last pictures used stay in memory for a few minutes, up to MEM_MB (a season's posts share a backdrop).
* A 429 from the image CDN waits exactly Retry-After and slows the pool down (token bucket).
* Banners the bot uploaded to Telegram are sent again by their file_id (tg_file_ids, see vp_stream.send_photo).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

from . import features
from .movies.fastpool import TokenBucket, speed

log = logging.getLogger("images")
MEM_MB = 24
MEM_TTL = 900


class ImagePool:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._sem: asyncio.Semaphore | None = None
        self.bucket = TokenBucket(60.0, burst=30)
        self.done = 0
        self.fail: dict[str, float] = {}
        self.hits_429 = 0
        self._mem: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self._mem_bytes = 0

    # ---- the few pictures that were just used
    def _drop(self, url: str) -> None:
        _t, b = self._mem.pop(url)
        self._mem_bytes -= len(b)

    def cached(self, url: str) -> bytes | None:
        hit = self._mem.get(url)
        if hit is None:
            return None
        if time.time() - hit[0] > MEM_TTL:
            self._drop(url)
            return None
        self._mem.move_to_end(url)
        return hit[1]

    def _keep(self, url: str, data: bytes) -> None:
        if not features.on("image_pool") or len(data) > MEM_MB * 2**20:
            return
        if url in self._mem:
            self._drop(url)
        self._mem[url] = (time.time(), data)
        self._mem_bytes += len(data)
        while self._mem_bytes > MEM_MB * 2**20:
            self._drop(next(iter(self._mem)))

    def _sem_(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or getattr(self, "_loop", None) is not loop:
            self._sem, self._loop = asyncio.Semaphore(speed("images", 16)), loop
        return self._sem

    async def fetch(self, url: str, keep_png: bool = False) -> bytes | None:
        """The picture's bytes as TMDB sends them (a logo is a PNG and keeps its transparency)."""
        if not url:
            return None
        hit = self.cached(url)
        if hit is not None:
            return hit
        if self.fail.get(url, 0) > time.time():
            return None
        client = self.hub.router.client
        code, r = 0, None
        async with self._sem_():
            for attempt in range(4):
                await self.bucket.acquire()
                try:
                    r = await client.get(url, timeout=30)
                except Exception as ex:  # noqa: BLE001
                    log.info("image %s: %s", url[-40:], ex)
                    self._failed(url, 600)
                    return None
                code = getattr(r, "status_code", 0)
                if code == 429:
                    self.hits_429 += 1
                    try:
                        ra = float((getattr(r, "headers", {}) or {}).get("retry-after") or 0)
                    except (TypeError, ValueError):
                        ra = 0
                    await asyncio.sleep(self.bucket.too_many(ra or 2.0 * (attempt + 1)))
                    continue
                break
        data = (getattr(r, "content", b"") or b"") if code == 200 else b""
        if not data:
            self._failed(url, 600 if code == 429 else 3600)
            return None
        self._keep(url, data)
        self.done += 1
        return data

    def _failed(self, url: str, wait: float) -> None:
        now = time.time()
        if len(self.fail) > 5000:
            self.fail = {u: t for u, t in self.fail.items() if t > now}
        self.fail[url] = now + wait

    def counter(self) -> str:
        return f"נקראו {self.done:,} ישר מ-TMDB מאז ההפעלה, 0 שמורות בשרת"
