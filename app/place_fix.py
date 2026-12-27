"""2.51.4 no_general_topic: nothing sits where it does not belong.

* A title placed in a forum place without its topic ended up in the forum's General (a genre topic that could not be
  made, or a title with no topic of its own). From now on that never happens (TitlePosts.no_topic); what is already in
  a General is taken out, and the title is queued again: it comes back in its topic, or not at all while there is none.
* The adult group is for adult titles only: when it was also set as a group of genres, ordinary titles were sent into
  it by genre (a children's film in its General, "🎭 מוסיקה"...). The genre setting of that group is not used any more,
  and what it put there is taken out of it.
Only what the bot itself put there is deleted (its records say which messages), a few titles a round.
"""
from __future__ import annotations

import asyncio
import logging

from . import features

log = logging.getLogger("hub.placefix")

KEY = "no_general_topic"
EVERY = 1800
PER_ROUND = 40


class PlaceFix:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep
        self.done = {"general": 0, "mixed": 0}

    def _clear(self):
        am = getattr(self.hub, "adultmove", None)
        return am._clear_target if am is not None else None

    def adult_chat(self) -> int:
        ad = getattr(self.hub, "adult", None)
        av = ad.vault() if ad is not None and features.on("adult_module") else None
        return int(av["chat_id"]) if av else 0

    async def mixed_round(self) -> int:
        """The genre posts that were put into the adult group. -> titles taken out."""
        chat = self.adult_chat()
        clear = self._clear()
        if not chat or clear is None:
            return 0
        tkey = f"m{chat}"
        n = 0
        rows = self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=? LIMIT ?", (tkey, PER_ROUND))
        for r in rows:
            try:
                _gone, ok = await clear({"key": tkey, "chat_id": chat}, int(r["movie_id"]))
            except Exception as e:  # noqa: BLE001
                log.info("mixed %s: %s", r["movie_id"], e)
                continue
            if ok:
                n += 1
        if not self.db.one("SELECT 1 FROM vp_posts WHERE tkey=? LIMIT 1", (tkey,)):
            self.db.x("DELETE FROM vp_queue WHERE tkey=?", (tkey,), mark_dirty=False)
            self.db.x("DELETE FROM vp_files WHERE tkey=?", (tkey,), mark_dirty=False)
        return n

    async def general_round(self) -> int:
        """Posts in a forum place's General (thread 0). -> titles taken out and queued again."""
        posts = getattr(self.hub, "vault_posts", None)
        clear = self._clear()
        if posts is None or clear is None:
            return 0
        n = 0
        for t in posts.targets():
            if t.get("layout") == "stream" or not (t.get("topics") or {}):
                continue
            for r in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=? AND thread=0 LIMIT ?", (t["key"], PER_ROUND)):
                pid = int(r["movie_id"])
                try:
                    _gone, ok = await clear(t, pid)
                except Exception as e:  # noqa: BLE001
                    log.info("general %s/%s: %s", t["key"], pid, e)
                    continue
                if ok:
                    n += 1
                    if pid > 0:
                        self.db.x("INSERT OR IGNORE INTO vp_queue(tkey,movie_id,prio,added) VALUES(?,?,0,strftime('%s','now'))",
                                  (t["key"], pid), mark_dirty=False)
        return n

    async def round(self) -> dict:
        if not features.on(KEY):
            return {"general": 0, "mixed": 0}
        out = {"mixed": await self.mixed_round(), "general": await self.general_round()}
        for k in out:
            self.done[k] += out[k]
        if out["mixed"] or out["general"]:
            self.db.meta_set("placefix:done", f"{self.done['mixed']}:{self.done['general']}")
        return out

    async def loop(self) -> None:
        await self.sleep(240)
        told = False
        while True:
            try:
                out = await self.round()
                if (out["mixed"] or out["general"]) and not told:
                    told = True
                    say = getattr(getattr(self.hub, "perf", None), "_say", None)
                    if say:
                        await say("🧹 מסדר מה שנשלח למקום הלא נכון: כותרים רגילים שנשלחו לקבוצת המבוגרים לפי ז'אנר יוצאים ממנה, "
                                  "וכותרים שנפלו ל-General בפורום יוצאים משם וחוזרים לנושא שלהם.")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("place fix: %s", e)
            await self.sleep(EVERY)
