"""2.34.0 copying into the storage group (section 10.8-10.9).

vault_bg_copy  what someone asked for or watched is copied at once (TitlePosts.touch, prio 1). Everything else is copied
               in the background: the popular and the new first, with a daily ceiling (settings: per_day), from where
               it stopped (what was placed is in the database), with a progress card in 📣 edited in place. Files from
               groups the bot isn't in go through the account (bridge), slowly and under the governor.
vault_songs    every song found in the music groups goes to 🎵 with its cover, artist and album (and year when known);
               what was played first, the rest in the background. Sets and mixes get a thread of their own in 🎵.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features
from .telegram import TGError

log = logging.getLogger("vault.copy")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_songs(track_id INTEGER PRIMARY KEY, msg_id INTEGER NOT NULL, added REAL NOT NULL);
"""


class VaultCopy:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------------ the daily ceiling
    def _day(self) -> str:
        return time.strftime("%Y%m%d")

    def used_today(self) -> int:
        return int(self.db.meta_get(f"vcopy:{self._day()}", "0") or 0)

    def _use(self, n: int) -> None:
        self.db.meta_set(f"vcopy:{self._day()}", str(self.used_today() + n))

    def left_today(self) -> int:
        return max(0, int(features.cfg("vault_bg_copy", "per_day", 300) or 300) - self.used_today())

    def waiting(self) -> dict:
        """How many titles and songs still wait to be copied into the storage group."""
        posts = self.hub.vault_posts
        t = posts.target("v")
        if t is None:
            return {"titles": 0, "songs": 0}
        placed = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}
        rows = self.db.q("SELECT s.id, s.movie_id FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE m.hidden=0 AND m.rflags=0")
        titles = {r["movie_id"] for r in rows if r["id"] not in placed}
        songs = self.db.one("SELECT COUNT(*) c FROM music_tracks WHERE status='ready' AND file_id!='' AND id NOT IN "
                            "(SELECT track_id FROM vault_songs)")["c"]
        return {"titles": len(titles), "songs": songs}

    # ------------------------------------------------------------------ one batch
    async def run_batch(self, limit: int = 40, progress=None) -> int:
        """Up to `limit` files (and the daily ceiling). -> how many were copied."""
        if not features.on("vault_bg_copy"):
            return 0
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or posts.target("v") is None:
            return 0
        budget = min(int(limit), self.left_today())
        done = 0
        r = await posts.run_queue(limit=50, bridge=budget > 0)          # asked-for and changed titles first
        done += r["files"]
        placed = {x["source_id"] for x in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}
        rows = self.db.q("SELECT DISTINCT m.id FROM movies m JOIN movie_sources s ON s.movie_id=m.id WHERE m.hidden=0 AND m.rflags=0 "
                         "ORDER BY m.send_count DESC, m.added DESC LIMIT 2000")
        bridge_ok = self.hub.tguser.configured()
        for row in rows:
            if done >= budget:
                break
            srcs = self.db.q("SELECT id, file_row, src FROM movie_sources WHERE movie_id=?", (row["id"],))
            if all(s["id"] in placed for s in srcs):
                continue
            if not bridge_ok and not any(s["file_row"] for s in srcs if s["id"] not in placed):
                continue
            try:
                n = await posts.place_title("v", row["id"], bridge=bridge_ok)
            except Exception as e:  # noqa: BLE001 - the next title; this one waits for the next round
                log.info("bg copy %s: %s", row["id"], e)
                continue
            done += n
            if progress and n:
                progress(done)
            if n and bridge_ok:
                await asyncio.sleep(float(features.cfg("vault_bg_copy", "gap", 4) or 4))    # gentle on the account
        if done < budget and features.on("vault_songs"):
            done += await self.songs(budget - done)
        self._use(done)
        return done

    # ------------------------------------------------------------------ songs (🎵)
    async def songs(self, limit: int = 20) -> int:
        v = self.hub.vault
        cid, thread = v.chat_id(), v.topic("music")
        if not cid or not thread:
            return 0
        posts = self.hub.vault_posts
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(music_tracks)").fetchall()}
        shelf = "shelf" if "shelf" in cols else "''"
        rows = self.db.q(f"SELECT *, {shelf} AS shelf_ FROM music_tracks WHERE status='ready' AND file_id!='' AND id NOT IN "
                         "(SELECT track_id FROM vault_songs) ORDER BY plays DESC, ready_at DESC LIMIT ?", (int(limit),))
        n = 0
        for t in rows:
            cap = "🎵 " + " – ".join(x for x in (t["artist"], t["title"]) if x)
            if t["album"]:
                cap += f"\n💿 {t['album']}"
            year = t["year"] if "year" in t.keys() and t["year"] else 0
            if year:
                cap += f" ({year})"
            p = {"message_thread_id": thread, "disable_notification": True, "caption": cap[:1000]}
            if t["shelf_"] == "sets":
                p["reply_parameters"] = {"message_id": await self._sets_head(cid, thread), "allow_sending_without_reply": True}
            try:
                if t["chat_id"] and t["message_id"]:
                    m = await posts.send(cid, "copyMessage", from_chat_id=t["chat_id"], message_id=t["message_id"], **p)
                else:
                    m = await posts.send(cid, "sendAudio", audio=t["file_id"], title=t["title"][:64], performer=t["artist"][:64], **p)
            except TGError as e:
                try:
                    m = await posts.send(cid, "sendAudio", audio=t["file_id"], **p)
                except TGError:
                    log.info("song %s: %s", t["id"], e)
                    continue
            mid = int((m or {}).get("message_id") or 0)
            if mid:
                self.db.x("INSERT OR REPLACE INTO vault_songs(track_id,msg_id,added) VALUES(?,?,?)", (t["id"], mid, time.time()),
                          mark_dirty=False)
                v._record("music", cid, mid, f"{t['artist']} - {t['title']}", t["size"], f"song:{t['id']}")
                n += 1
        return n

    async def _sets_head(self, cid: int, thread: int) -> int:
        k = "vault_sets_head"
        mid = int(self.db.meta_get(k, "0") or 0)
        if mid:
            return mid
        m = await self.hub.vault_posts.send(cid, "sendMessage", text="🎧 <b>סטים ומחרוזות</b>\nכל הסטים, המיקסים והמחרוזות, כתשובות להודעה הזו.",
                                            parse_mode="HTML", message_thread_id=thread, disable_notification=True)
        mid = int((m or {}).get("message_id") or 0)
        self.db.meta_set(k, str(mid))
        return mid

    # ------------------------------------------------------------------ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(90)
        while True:
            try:
                await self.round()
            except Exception as e:  # noqa: BLE001
                log.warning("bg copy round: %s", e)
            await asyncio.sleep(int(features.cfg("vault_bg_copy", "every_min", 10) or 10) * 60)

    async def round(self) -> int:
        """One background round: changed titles in every group, then the next files for the storage group."""
        try:                                                             # 2.36.0: the pinned banner is always there
            await self.hub.vault.ensure_control()
        except Exception as e:  # noqa: BLE001
            log.info("vault banner: %s", e)
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not features.on("vault_posts"):
            return 0
        try:                                                             # 2.36.0: old posts put in quality order, a few a round
            await posts.quality_sweep()
        except Exception as e:  # noqa: BLE001
            log.info("quality sweep: %s", e)
        if not (features.on("vault_bg_copy") and posts.target("v") is not None):
            r = await posts.run_queue(limit=30, bridge=False)            # only what the bot can already copy
            return r["files"]
        per_round = int(features.cfg("vault_bg_copy", "per_round", 20) or 20)
        got = await self.run_batch(per_round)
        if got:
            w = self.waiting()
            v = self.hub.vault
            await v.news(f"📥 העתקה ברקע למחסן: הועתקו עכשיו {got:,} קבצים · היום {self.used_today():,} מתוך "
                         f"{int(features.cfg('vault_bg_copy', 'per_day', 300) or 300):,}\n"
                         f"ממתינים: {w['titles']:,} כותרים · {w['songs']:,} שירים", key="bgcopy")
        return got

