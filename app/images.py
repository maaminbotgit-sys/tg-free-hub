"""2.39.0 (section ג): posters, backdrops and logos of every title, fast.

* One details call per title already brings poster_path / backdrop_path / the best logo (append_to_response=images,
  include_image_language=he,en,null) - no extra request (movies.tmdb.TMDB.details).
* This pool downloads the pictures: about 16 at once (SPEED_IMAGES), kept on disk as WebP (Pillow), asked again with
  If-None-Match / ETag, and only what is missing. Titles of the home screen first (a priority queue), the rest in the
  background, with a counter "X/Y תמונות".
* A 429 from the image CDN waits exactly Retry-After and slows the pool down (token bucket).
* Pictures the bot uploaded to Telegram are sent again by their file_id (tg_file_ids, see vp_stream.send_photo).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import time

from .movies.fastpool import TokenBucket, speed

log = logging.getLogger("images")
TTL = 30 * 86400


class ImagePool:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._sem: asyncio.Semaphore | None = None
        self.bucket = TokenBucket(60.0, burst=30)
        self.done = 0
        self.total = 0
        self.fail: dict[str, float] = {}
        self.hits_429 = 0

    def dir(self) -> str:
        if self.db.path == ":memory:":
            if not getattr(self, "_tmp", ""):
                import tempfile
                self._tmp = tempfile.mkdtemp(prefix="imgcache-")
            return self._tmp
        d = os.path.join(os.path.dirname(os.path.abspath(self.db.path)), "imgcache")
        os.makedirs(d, exist_ok=True)
        return d

    def _paths(self, url: str) -> tuple[str, str]:
        k = hashlib.sha1(url.encode()).hexdigest()
        return os.path.join(self.dir(), k + ".webp"), os.path.join(self.dir(), k + ".etag")

    def cached(self, url: str) -> bytes | None:
        p, _e = self._paths(url)
        try:
            with open(p, "rb") as f:
                return f.read()
        except OSError:
            return None

    def _sem_(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or getattr(self, "_loop", None) is not loop:
            self._sem, self._loop = asyncio.Semaphore(speed("images", 16)), loop
        return self._sem

    async def fetch(self, url: str, keep_png: bool = False) -> bytes | None:
        """The picture's bytes (from the disk cache when fresh). Logos keep their transparency (PNG -> WebP lossless)."""
        if not url:
            return None
        p, e = self._paths(url)
        try:
            fresh = time.time() - os.path.getmtime(p) < TTL
        except OSError:
            fresh = False
        if fresh:
            return self.cached(url)
        if self.fail.get(url, 0) > time.time():
            return self.cached(url)
        etag = ""
        try:
            with open(e) as f:
                etag = f.read().strip()
        except OSError:
            pass
        client = self.hub.router.client
        async with self._sem_():
            for attempt in range(4):
                await self.bucket.acquire()
                try:
                    r = await client.get(url, headers={"If-None-Match": etag} if etag and os.path.exists(p) else {}, timeout=30)
                except Exception as ex:  # noqa: BLE001
                    log.info("image %s: %s", url[-40:], ex)
                    self.fail[url] = time.time() + 600
                    return self.cached(url)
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
        if code == 304:
            try:
                os.utime(p)
            except OSError:
                pass
            return self.cached(url)
        if code != 200:
            self.fail[url] = time.time() + 3600
            return self.cached(url)
        data = getattr(r, "content", b"") or b""
        out = await asyncio.to_thread(to_webp, data, "logo" in url or url.endswith(".png") or keep_png)
        try:
            with open(p, "wb") as f:
                f.write(out)
            tag = (getattr(r, "headers", {}) or {}).get("etag") or ""
            if tag:
                with open(e, "w") as f:
                    f.write(tag)
        except OSError:
            pass
        self.done += 1
        return out

    async def prefetch(self, mids: list[int], size: str = "w500") -> int:
        """Posters / backdrops / logos of these titles that are not on disk yet (the home screen's first)."""
        from .movies.tmdb import img
        urls = []
        for i in range(0, len(mids), 500):
            part = mids[i:i + 500]
            for r in self.db.q(f"SELECT poster, backdrop, logo FROM movies WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
                for path, sz in ((r["poster"], size), (r["backdrop"], "w1280"), (r["logo"], "w500")):
                    if path:
                        u = img(path, sz)
                        if not os.path.exists(self._paths(u)[0]):
                            urls.append(u)
        self.total += len(urls)
        await asyncio.gather(*(self.fetch(u) for u in urls))
        return len(urls)

    def counter(self) -> str:
        return f"{self.done:,}/{max(self.total, self.done):,} תמונות"


def to_webp(data: bytes, lossless: bool = False) -> bytes:
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.load()
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() or im.mode == "P" else "RGB")
        b = io.BytesIO()
        im.save(b, "WEBP", quality=85, lossless=lossless, method=4)
        return b.getvalue()
    except Exception:  # noqa: BLE001 - a picture Pillow cannot read: kept as it came
        return data
