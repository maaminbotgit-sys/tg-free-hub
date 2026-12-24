"""2.39.0: the background work of this version, in one loop.

* TMDB genres: at start and once a day (section א.2); the raw genre ids of titles enriched before 2.39.0 are filled
  by tmdb_id only (/movie/{id}, /tv/{id} - no search), through the worker pool (א.3).
* The adult module: keywords and titles every 7 days (ט.2-ט.3).
* Country names in Hebrew for the posts (ח.2), kept a week.
* "📤 שלח את כל הקטלוג" and the full scans of the groups banner go on after a restart (ה.3, ו.4).
* Genre channels in index mode are edited when the catalog changed (ד); pinned tables of contents of channels (ח).
* Once: the posts placed before 2.39.0 are put in the new quality order, slowly, in the background (ח, quality_sweep).
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("v239")
ROUND = 600
SWEEP_ONCE = "vp:sweep239"


class Upkeep239:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.last_index = 0.0
        self.stats: dict = {}

    async def backfill_genres(self, limit: int = 400) -> int:
        # (also every title enriched since 2.39.0 with a Hebrew overview: its details come here, in the background)
        """Titles enriched before 2.39.0: their raw TMDB genres (and logo, countries, keywords) by tmdb_id only."""
        from .movies.fastpool import run_pool, speed
        from .movies.tmdb import normal_from_details
        mv = self.hub.movies
        t = mv.tmdb()
        if t is None:
            return 0
        rows = self.db.q("SELECT id, tmdb_id, type FROM movies WHERE enriched=1 AND tmdb_id>0 AND details_at=0 AND hidden=0 "
                         "ORDER BY added DESC LIMIT ?", (int(limit),))
        if not rows:
            return 0
        out: list = []

        async def one(r):
            d = await t.details(r["tmdb_id"], r["type"])
            out.append((r["id"], normal_from_details(d, r["type"]), d))

        await run_pool(rows, one, workers=min(64, speed("tmdb_workers", 30)))

        def write():
            with self.db.batch():
                for mid, res, d in out:
                    try:
                        mv._apply_tmdb(mid, res, d)
                    except Exception:  # noqa: BLE001
                        log.exception("backfill %s", mid)
                for r in rows:                           # (a title TMDB no longer has: not asked again and again)
                    self.db.x("UPDATE movies SET details_at=? WHERE id=? AND details_at=0", (time.time(), r["id"]), mark_dirty=False)
        await asyncio.to_thread(write)
        return len(out)

    def sweep_start_once(self) -> None:
        """The posts that exist were sorted 4K first: once, the sweep runs again in the new order (slowly)."""
        if self.db.meta_get(SWEEP_ONCE, ""):
            return
        vp = self.hub.vault_posts
        self.db.meta_set(vp.SWEEP_META, "")
        self.db.meta_set("vp:sweep_total", str(self.db.one("SELECT COUNT(*) c FROM vp_posts")["c"]))
        self.db.meta_set("vp:sweep_done", "0")
        self.db.meta_set(SWEEP_ONCE, "1")

    def sweep_progress(self) -> tuple[int, int, bool]:
        vp = self.hub.vault_posts
        total = int(self.db.meta_get("vp:sweep_total", "0") or 0)
        done = int(self.db.meta_get("vp:sweep_done", "0") or 0)
        return done, total, self.db.meta_get(vp.SWEEP_META, "") == "1"

    def stop_sweep(self) -> None:
        self.db.meta_set(self.hub.vault_posts.SWEEP_META, "1")

    async def round(self) -> dict:
        out = {}
        gs = getattr(self.hub, "genre_sync", None)
        if gs is not None and gs.due():
            out["genres"] = await gs.safe_refresh("daily")
        ad = getattr(self.hub, "adult", None)
        if ad is not None and features.on("adult_module") and ad.due() and self.hub.movies.tmdb() is not None:
            try:
                out["adult"] = await ad.refresh_all()
            except Exception as e:  # noqa: BLE001
                log.info("adult refresh: %s", e)
        try:
            from .vp_format import load_countries
            await load_countries(self.hub)
        except Exception as e:  # noqa: BLE001
            log.info("countries: %s", e)
        try:
            out["backfill"] = await self.backfill_genres()
        except Exception as e:  # noqa: BLE001
            log.info("genre backfill: %s", e)
        im = getattr(self.hub, "images", None)
        if im is not None and features.on("image_pool"):
            try:                                          # (ג) the home screen's titles first, then 300 more a round
                home = [r["id"] for r in self.db.q("SELECT id FROM movies WHERE hidden=0 AND enriched=1 ORDER BY added DESC LIMIT 200")]
                rest = [r["id"] for r in self.db.q("SELECT id FROM movies WHERE hidden=0 AND enriched=1 ORDER BY id LIMIT 300 OFFSET ?",
                                                   (int(self.db.meta_get("images:offset", "0") or 0),))]
                out["images"] = await im.prefetch(home) + await im.prefetch(rest)
                self.db.meta_set("images:offset", str(int(self.db.meta_get("images:offset", "0") or 0) + len(rest) if rest else 0))
            except Exception as e:  # noqa: BLE001
                log.info("images: %s", e)
        try:                                              # (ז.2) the Hebrew search index, in the background
            from .movies import hesearch as HS
            await asyncio.to_thread(HS.ensure, self.db)
            n = 1
            while n:
                n = await asyncio.to_thread(HS.sync, self.db, 20000)
                out["search_index"] = out.get("search_index", 0) + n
        except Exception as e:  # noqa: BLE001
            log.info("search index: %s", e)
        gc = getattr(self.hub, "genre_channel", None)
        if gc is not None and features.on("genre_channel") and time.time() - self.last_index > 1800:
            self.last_index = time.time()
            try:
                out["index"] = await gc.refresh_all()
            except Exception as e:  # noqa: BLE001
                log.info("genre index: %s", e)
        try:
            out["tocs"] = await self.hub.vault_posts.flush_tocs()
        except Exception as e:  # noqa: BLE001
            log.info("tocs: %s", e)
        self.stats = out
        return out

    async def loop(self) -> None:
        await asyncio.sleep(20)
        try:
            self.sweep_start_once()
            cs = getattr(self.hub, "catalog_send", None)
            if cs is not None:
                cs.resume_all()
            ss = getattr(self.hub, "scan_select", None)
            if ss is not None:
                ss.resume()
        except Exception as e:  # noqa: BLE001
            log.warning("v239 start: %s", e)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("v239 round: %s", e)
            busy = (self.stats.get("backfill") or 0) >= 400            # a backlog of details: the next round soon
            await asyncio.sleep(5 if busy else ROUND)
