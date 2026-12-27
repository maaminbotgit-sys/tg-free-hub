"""2.41.0 adult_move_purge: adult titles live only in the adult vault.

1. Every adult title goes into the adult vault's queue first (prio 1): once after the update, then every day for what is
   new or did not get through.
2. A title whose every file is in the adult vault, and whose last file got there at least 5 minutes ago, is then removed
   from everywhere else:
   - its post and files in the owner's private group and in the main storage group (Telegram messages, only what the bot
     put there; a collection post that still has other titles is only brought up to date),
   - its message records from the source groups in the bot's database, captions and picture sizes included (nothing is
     kept aside for these titles).
   Its 18+ marks are frozen first (restrict.freeze) and the title is written into adult_moved, so with the captions gone
   it can never be read as an ordinary title again and never goes anywhere but the adult vault.
3. A file that comes in later for a moved title gets the same treatment 5 minutes after it reaches the adult vault.
A message Telegram refuses to delete keeps its record and is tried again (at most 3 times a day).
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("hub.adultmove")

KEY = "adult_move_purge"
WAIT = 300                         # seconds after the last file reached the adult vault
CLEAR_FROM = ("o", "v")            # the owner's private group, the main storage group
EVERY = 300
PER_ROUND = 40
CHECK_PER_ROUND = 40             # 2.51.6: titles asked from TMDB per round
FILES = "('video','file','other')"


SCHEMA_BACK = """
CREATE TABLE IF NOT EXISTS adult_back(movie_id INTEGER PRIMARY KEY, at REAL NOT NULL DEFAULT 0);
"""


class AdultMove:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.db.conn.executescript(SCHEMA_BACK)
        self.lock = asyncio.Lock()
        self.state = ""

    @staticmethod
    def on() -> bool:
        return features.on(KEY) and features.on("adult_module")

    def _vault(self):
        posts = getattr(self.hub, "vault_posts", None)
        return posts, (posts.target("a") if posts is not None else None)

    # ------------------------------------------------------------------ 1. everything into the adult vault first
    def fill(self, force: bool = False) -> int:
        posts, t = self._vault()
        if t is None or not hasattr(posts, "fill_adult"):
            return 0
        if not force and self.db.meta_get("adultmove:fill_day", "") == features.today():
            return 0
        self.db.meta_set("adultmove:fill_day", features.today())
        ad = self.hub.adult
        n = 0
        for mid in sorted(ad.adult_ids()):                    # what is already whole in the adult vault is not queued again
            if self.complete(mid, queue=False) or not posts.wants(t, mid):
                continue
            self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES('a',?,1,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                      "SET prio=CASE WHEN prio>=0 THEN MAX(prio, 1) ELSE prio END", (mid, time.time()), mark_dirty=False)
            n += 1
        return n

    # ------------------------------------------------------------------ 2. which titles are ready
    def complete(self, mid: int, queue: bool = True, tkey: str = "a") -> bool:
        """Every file of the title is in the adult vault (2.51.3: or in another place) - or is a twin / sample of one that
        is - and none waits in its queue."""
        if queue and self.db.one("SELECT 1 FROM vp_queue WHERE tkey=? AND movie_id=?", (tkey, mid)):
            return False
        srcs = [int(r["id"]) for r in self.db.q("SELECT id FROM movie_sources WHERE movie_id=?", (mid,))]
        if not srcs:
            return False
        q = ",".join("?" * len(srcs))
        placed = {int(r["source_id"]) for r in self.db.q(
            f"SELECT source_id FROM vp_files WHERE tkey=? AND source_id IN ({q})", (tkey, *srcs))}
        if not placed:
            return False
        skip = set()
        for tbl, extra in (("vp_twins", " AND tkey=?"), ("sample_sources", "")):
            if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)):
                skip |= {int(r["source_id"]) for r in self.db.q(
                    f"SELECT source_id FROM {tbl} WHERE source_id IN ({q}){extra}", (*srcs, *((tkey,) if extra else ())))}
        return all(s in placed or s in skip for s in srcs)

    def candidates(self, now: float | None = None, limit: int = PER_ROUND) -> list[int]:
        """Titles in the adult vault whose last file is 5 minutes old and that still have something elsewhere: a copy in
        the private group / main storage, or a message record."""
        now = now or time.time()
        rows = self.db.q(
            "SELECT f.movie_id mid, MAX(f.added) last FROM vp_files f WHERE f.tkey='a' GROUP BY f.movie_id HAVING last<=? "
            "ORDER BY last", (now - WAIT,))
        out = []
        for r in rows:
            mid = int(r["mid"])
            m = self.db.one("SELECT at, tries FROM adult_moved WHERE movie_id=?", (mid,))
            if m and m["tries"] >= 3 and now - float(m["at"]) < 86400:
                continue
            left = self.db.one(f"SELECT 1 FROM vp_files WHERE movie_id=? AND tkey IN ({','.join('?' * len(CLEAR_FROM))}) LIMIT 1",
                               (mid, *CLEAR_FROM)) or self.db.one(
                f"SELECT 1 FROM movie_sources s JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
                f"WHERE s.movie_id=? AND s.src='grp' AND t.kind IN {FILES} LIMIT 1", (mid,)) or self.db.one(
                "SELECT 1 FROM movie_sources s JOIN src_keep k ON k.chat_id=s.chat_id AND k.msg_id=s.msg_id "
                "WHERE s.movie_id=? LIMIT 1", (mid,)) or not m
            if not left or not self.complete(mid):
                continue
            out.append(mid)
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------------ 3. removing it from everywhere else
    async def _clear_target(self, t: dict, mid: int) -> tuple[int, bool]:
        """Its post and files in one group. -> (messages deleted, all gone?)."""
        posts = self.hub.vault_posts
        dd = getattr(self.hub, "dedupe", None)
        tkey, chat = t["key"], t["chat_id"]
        files = [dict(r) for r in self.db.q("SELECT source_id, post, msg_id FROM vp_files WHERE tkey=? AND movie_id=?", (tkey, mid))]
        own = self.db.one("SELECT post_id, toc_id FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, mid))
        ids = [f["msg_id"] for f in files]
        if own:
            ids += [own["post_id"], own["toc_id"]]
        ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, mid))]
        ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_extra_msgs WHERE tkey=? AND movie_id=?", (tkey, mid))]
        ids = [int(i) for i in dict.fromkeys(ids) if i]
        if not ids:
            return 0, True
        others = {int(f["post"]) for f in files if int(f["post"]) != mid}          # a collection post with other titles
        async with posts._lock_for(tkey, mid):
            if dd is not None:
                gone = await dd.delete(chat, ids)
            else:
                await posts._delete_many(chat, ids)
                gone = set(ids)
            with self.db.batch():
                for f in files:
                    if int(f["msg_id"]) in gone:
                        self.db.x("DELETE FROM vp_files WHERE tkey=? AND source_id=?", (tkey, f["source_id"]), mark_dirty=False)
                        if tkey == "v":
                            self.db.x("DELETE FROM vault_files WHERE chat_id=? AND msg_id=?", (chat, f["msg_id"]), mark_dirty=False)
                if not own or int(own["post_id"] or 0) in gone or not own["post_id"]:
                    self.db.x("DELETE FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, mid), mark_dirty=False)
                for tbl in ("vp_seps", "vp_extra_msgs"):
                    for r in self.db.q(f"SELECT msg_id FROM {tbl} WHERE tkey=? AND movie_id=?", (tkey, mid)):
                        if int(r["msg_id"]) in gone:
                            self.db.x(f"DELETE FROM {tbl} WHERE tkey=? AND movie_id=? AND msg_id=?", (tkey, mid, r["msg_id"]),
                                      mark_dirty=False)
        for pid in others:
            try:
                if dd is not None:
                    await dd._refresh_post(t, pid)
            except Exception:  # noqa: BLE001 - the collection's table of contents only
                log.info("collection refresh %s/%s", tkey, pid)
        return len(gone & set(ids)), set(ids) <= gone

    def _forget_records(self, mid: int) -> int:
        """The title's message records from the source groups, captions and sizes too (nothing is kept aside)."""
        top = self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"] or 0
        limit = min(int(float(self.db.meta_get("movies_rowid", "0") or 0)), top - 1)
        srcs = self.db.q("SELECT chat_id, msg_id FROM movie_sources WHERE movie_id=? AND src='grp'", (mid,))
        n = 0
        with self.db._lock:
            cur = self.db.conn.cursor()
            for s in srcs:
                n += cur.execute(f"DELETE FROM tg_messages WHERE chat_id=? AND msg_id=? AND kind IN {FILES} AND rowid<=?",
                                 (s["chat_id"], s["msg_id"], limit)).rowcount
                cur.execute("DELETE FROM src_keep WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"]))
            self.db.conn.commit()
        return n

    async def purge(self, mid: int) -> dict:
        posts = self.hub.vault_posts
        rs = getattr(self.hub, "restrict", None)
        if rs is not None:
            rs.freeze([mid])                                      # its 18+ marks never come from the captions again
        prev = self.db.one("SELECT tries FROM adult_moved WHERE movie_id=?", (mid,))
        self.db.x("INSERT INTO adult_moved(movie_id,at,tries) VALUES(?,?,0) ON CONFLICT(movie_id) DO NOTHING",
                  (mid, time.time()), mark_dirty=False)
        msgs, ok = 0, True
        for tkey in CLEAR_FROM:
            t = posts.target(tkey)
            if t is None:
                continue
            n, all_gone = await self._clear_target(t, mid)
            msgs += n
            ok = ok and all_gone
        recs = await asyncio.to_thread(self._forget_records, mid)
        self.db.x("UPDATE adult_moved SET at=?, msgs=msgs+?, records=records+?, tries=? WHERE movie_id=?",
                  (time.time(), msgs, recs, 0 if ok else int(prev["tries"] if prev else 0) + 1, mid), mark_dirty=False)
        return {"msgs": msgs, "records": recs, "ok": ok}

    # ------------------------------------------------------------------ the loop
    # ------------------------------------------------------------------ 2.51.3 adult_strict: back to the main storage
    def wrongly_moved(self) -> list[int]:
        """Titles in the adult group only because of an age rating (horror, crime...): no adult flag, no adult keyword."""
        ad = self.hub.adult
        ids = {int(r["movie_id"]) for r in self.db.q("SELECT movie_id FROM adult_moved")}
        ids |= set(ad.adult_ids())
        return sorted(mid for mid in ids if ad.tiers_of(mid) is None)

    def send_back(self) -> int:
        """They stop being adult and go back to the main storage (first in its queue); their copies in the adult group
        are deleted only once they are whole in the main storage (back_round). -> how many."""
        if not features.on("adult_strict"):
            return 0
        ad = self.hub.adult
        n = 0
        for mid in self.wrongly_moved():
            self.db.x("DELETE FROM adult_moved WHERE movie_id=?", (mid,), mark_dirty=False)
            ad.classify(mid)
            if ad.is_adult(mid):
                continue                                         # adult for another reason after all
            self.db.x("INSERT OR IGNORE INTO adult_back(movie_id, at) VALUES(?,?)", (mid, time.time()), mark_dirty=False)
            self.db.x("DELETE FROM vp_queue WHERE tkey='a' AND movie_id=?", (mid,), mark_dirty=False)
            self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES('v',?,1,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                      "SET prio=CASE WHEN prio>=0 THEN MAX(prio, 1) ELSE prio END", (mid, time.time()), mark_dirty=False)
            n += 1
        return n

    async def check_round(self, limit: int = CHECK_PER_ROUND) -> dict:
        """2.51.6: titles that are adult (or were moved to the adult group) without their own TMDB keywords: TMDB is
        asked, and the ones that are not adult content go back to the main storage. -> {"asked", "back"}."""
        ad = self.hub.adult
        out = {"asked": 0, "back": 0}
        for mid in await asyncio.to_thread(ad.to_check, limit):
            if await ad.verify(mid) is not None:
                out["asked"] += 1
            await asyncio.sleep(0.25)                            # TMDB: a few calls a second at most
        if out["asked"]:
            out["back"] = await asyncio.to_thread(self.send_back)
        return out

    async def back_round(self) -> int:
        """Titles sent back: once whole in the main storage, their copies in the adult group go. -> how many done."""
        posts, t = self._vault()
        if t is None:
            return 0
        done = 0
        for r in self.db.q("SELECT movie_id FROM adult_back ORDER BY at LIMIT ?", (PER_ROUND,)):
            mid = int(r["movie_id"])
            if self.hub.adult.is_adult(mid):
                self.db.x("DELETE FROM adult_back WHERE movie_id=?", (mid,), mark_dirty=False)
                continue
            if not self.complete(mid, queue=True, tkey="v"):
                continue
            try:
                _n, ok = await self._clear_target(t, mid)
            except Exception as e:  # noqa: BLE001
                log.info("adult back %s: %s", mid, e)
                continue
            if ok:
                self.db.x("DELETE FROM adult_back WHERE movie_id=?", (mid,), mark_dirty=False)
                done += 1
        return done

    async def round(self) -> dict:
        out = {"queued": 0, "titles": 0, "msgs": 0, "records": 0}
        if features.on("adult_strict") and self.db.meta_get("adultstrict:v2", "") != "1":
            n = await asyncio.to_thread(self.send_back)          # 2.51.3: once, after the update
            self.db.meta_set("adultstrict:v2", "1")
            if n:
                say = getattr(getattr(self.hub, "perf", None), "_say", None)
                if say:
                    await say(f"🔞→🎬 {n:,} כותרים היו בקבוצת המבוגרים רק בגלל דירוג גיל (אימה, פשע, מלחמה...), בלי תוכן למבוגרים. "
                              "הם חוזרים למחסן הראשי, והעותקים שלהם בקבוצת המבוגרים יימחקו כשהם יהיו שלמים במחסן.")
        try:
            out["checked"] = await self.check_round()            # 2.51.6: TMDB decides before anything moves
        except Exception as e:  # noqa: BLE001
            log.info("adult check round: %s", e)
        try:
            out["back"] = await self.back_round()
        except Exception as e:  # noqa: BLE001
            log.info("adult back round: %s", e)
        if not self.on() or self.lock.locked():
            return out
        async with self.lock:
            _posts, t = self._vault()
            if t is None:
                return out
            out["queued"] = await asyncio.to_thread(self.fill)
            for mid in await asyncio.to_thread(self.candidates):
                if not self.on():
                    break
                if await self.hub.adult.verify(mid) is False:    # 2.51.6: TMDB says it is not adult content
                    continue
                try:
                    r = await self.purge(mid)
                except Exception as e:  # noqa: BLE001 - the next title goes on
                    log.info("adult move %s: %s", mid, e)
                    continue
                out["titles"] += 1
                out["msgs"] += r["msgs"]
                out["records"] += r["records"]
                self.state = f"🔞 הועברו {out['titles']} כותרים לקבוצת המבוגרים"
            self.state = ""
        if out["titles"] and out["msgs"]:
            say = getattr(getattr(self.hub, "perf", None), "_say", None)
            if say:
                await say(f"🔞 {out['titles']} כותרים נמצאים עכשיו רק בקבוצת המבוגרים: נמחקו {out['msgs']:,} הודעות מהקבוצה "
                          f"הפרטית ומהמחסן הראשי, ו-{out['records']:,} רשומות מהמסד.")
        return out

    async def loop(self) -> None:
        await asyncio.sleep(120)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("adult move: %s", e)
            await asyncio.sleep(EVERY)

    def counts(self) -> dict:
        r = self.db.one("SELECT COUNT(*) n, COALESCE(SUM(msgs),0) m, COALESCE(SUM(records),0) r FROM adult_moved")
        return {"titles": int(r["n"] or 0), "msgs": int(r["m"] or 0), "records": int(r["r"] or 0)}
