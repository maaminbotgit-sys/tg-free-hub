"""2.41.0 placed_records_cleanup: the server forgets what the storage already holds.

1. A file that is already in a storage the bot fills from the source groups (the main storage, the private group, the
   adult storage) no longer needs its message record from the source group: the storage itself is the copy. Its row in
   tg_messages is deleted. What the bot still reads about it - the caption (the 18+ check, categories, "which movie is
   this", episode re-reading), the picture size (the real quality), the Telegram file id (the same file in another group)
   and the album/reply links (a poster from the group) - goes first into src_keep, a small table without the rest.
2. A copy that has exactly the same size as a copy of the same title (and season / episode / part) that is already in a
   storage is the same file again: it is removed from the catalog (dup_gone, so a rebuild never brings it back) and its
   message record is deleted too. Only group copies, never the bot's own library, never a copy that is in a storage.
3. Only rows the catalog has already read, never the newest row of the table (SQLite would give its number to the next
   message and the catalog, which goes on from the last number it saw, would miss it).
4. The first time only after a fresh backup in Telegram (as slim.py). Then once a day, small batches, and the space goes
   back to the disk with the night compaction (Perf.db_upkeep) or /slim now.
The files themselves are in Telegram in every case: nothing here touches a message in any group.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

from . import dup_ident as D
from . import features

log = logging.getLogger("hub.placed")

KEY = "placed_records_cleanup"
PLACED = ("v", "o", "a")                     # targets filled from the source groups (mirrors copy from the storage)
POS_P, DONE = "placed:pos", "placed:first_done"
WINDOW = 4000                                # source ids looked at in one step
PAUSE = 0.05
FILES = "('video','file','other')"
IN_PLACED = "f.tkey IN ('v','o','a')"


class PlacedCleanup:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.lock = asyncio.Lock()
        self.state = ""
        with self.db._lock:
            self.db.conn.executescript(
                "CREATE TABLE IF NOT EXISTS dup_gone(ref TEXT PRIMARY KEY, at REAL NOT NULL);")
            if self.db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vp_files'").fetchone():
                self.db.conn.execute("CREATE INDEX IF NOT EXISTS idx_vpf_src ON vp_files(source_id)")   # "is it anywhere?"
            self.db.conn.commit()

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ helpers
    def _int(self, k: str) -> int:
        try:
            return int(float(self.db.meta_get(k, "0") or 0))
        except ValueError:
            return 0

    def _reader(self):
        if self.db.path == ":memory:":
            return self.db.conn, False
        c = sqlite3.connect(self.db.path, timeout=30, check_same_thread=False)
        c.execute("PRAGMA query_only=ON")
        return c, True

    def _limit(self, c) -> int:
        top = c.execute("SELECT MAX(rowid) FROM tg_messages").fetchone()[0] or 0
        return min(self._int("movies_rowid"), top - 1)

    def _cols(self, c) -> set:
        return {r[1] for r in c.execute("PRAGMA table_info(tg_messages)").fetchall()}

    def _has_vp(self, c) -> bool:
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vp_files'").fetchone())

    def _top_source(self, c) -> int:
        return c.execute("SELECT MAX(id) FROM movie_sources").fetchone()[0] or 0

    # ------------------------------------------------------------------ 1. records of placed files
    def _placed_step(self, c, pos: int, limit: int, cols: set) -> tuple[int, list[tuple]]:
        """Source ids (pos, pos+WINDOW]: placed group copies whose message row is still here -> (new pos, rows)."""
        x = lambda col: f"t.{col}" if col in cols else "0"  # noqa: E731 - old databases without the column
        rows = c.execute(
            f"SELECT t.rowid, s.chat_id, s.msg_id, t.text, {x('width')}, {x('height')}, {x('doc_id')}, {x('grouped_id')}, "
            "t.reply_to FROM movie_sources s JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
            f"WHERE s.id>? AND s.id<=? AND s.src='grp' AND t.rowid<=? AND t.kind IN {FILES} "
            f"AND EXISTS (SELECT 1 FROM vp_files f WHERE f.source_id=s.id AND {IN_PLACED})",
            (pos, pos + WINDOW, limit)).fetchall()
        return pos + WINDOW, rows

    # ------------------------------------------------------------------ captions and sizes: kept or not
    def keep_details(self) -> bool:
        return self.db.meta_get("placed:keep_details", "") != "off"

    def _settle(self, cur, pairs: list[tuple]) -> None:
        """Before captions and sizes are given up: the titles' 18+ marks are frozen and the real quality label
        (from the picture size) is written into the catalog, so neither changes without them."""
        mids = set()
        for chat, msg, w, h in pairs:
            r = cur.execute("SELECT id, movie_id FROM movie_sources WHERE chat_id=? AND msg_id=?", (chat, msg)).fetchone()
            if not r:
                continue
            mids.add(int(r[1]))
            q = D.quality_from_dims(w, h) if (w or h) and features.on("quality_real") else ""
            if q:
                cur.execute("UPDATE movie_sources SET quality=? WHERE id=?", (q, r[0]))
        ids = sorted(mids)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            cur.execute(f"UPDATE movies SET rsticky=rsticky|rflags WHERE id IN ({','.join('?' * len(part))})", part)

    def set_details(self, keep: bool) -> int:
        """/slim details on|off. Off: the captions and sizes already kept are given up too. -> rows changed."""
        self.db.meta_set("placed:keep_details", "" if keep else "off")
        if keep:
            return 0
        n = 0
        with self.db._lock:
            cur = self.db.conn.cursor()
            rows = cur.execute("SELECT chat_id, msg_id, w, h FROM src_keep WHERE cap!='' OR w!=0 OR h!=0").fetchall()
            self._settle(cur, [tuple(r) for r in rows])
            n = cur.execute("UPDATE src_keep SET cap='', w=0, h=0 WHERE cap!='' OR w!=0 OR h!=0").rowcount
            self.db.conn.commit()
        return n

    def _forget(self, rows: list[tuple]) -> int:
        """Keep the few details, then delete the message rows (one transaction a batch)."""
        if not rows:
            return 0
        n = 0
        keep = self.keep_details()
        with self.db._lock:
            cur = self.db.conn.cursor()
            if not keep:
                self._settle(cur, [(r[1], r[2], r[4], r[5]) for r in rows])
            cur.executemany(
                "INSERT OR REPLACE INTO src_keep(chat_id,msg_id,cap,w,h,doc,grouped,reply) VALUES(?,?,?,?,?,?,?,?)",
                [(r[1], r[2], (r[3] or "")[:1024] if keep else "", int(r[4] or 0) if keep else 0, int(r[5] or 0) if keep else 0,
                  int(r[6] or 0), int(r[7] or 0), int(r[8] or 0)) for r in rows])
            ids = [r[0] for r in rows]
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                n += cur.execute(f"DELETE FROM tg_messages WHERE kind IN {FILES} AND rowid IN ({','.join('?' * len(part))})",
                                 part).rowcount
            self.db.conn.commit()
        return n

    # ------------------------------------------------------------------ 2. exact twins of placed files
    def _twin_step(self, c, pos: int) -> tuple[int, list[tuple]]:
        rows = c.execute(
            "SELECT s.id, s.ref, s.movie_id, s.chat_id, s.msg_id FROM movie_sources s "
            "WHERE s.id>? AND s.id<=? AND s.src='grp' AND s.size>0 "
            "AND NOT EXISTS (SELECT 1 FROM vp_files f WHERE f.source_id=s.id) "
            "AND EXISTS (SELECT 1 FROM movie_sources p JOIN vp_files f ON f.source_id=p.id AND " + IN_PLACED + " "
            "WHERE p.movie_id=s.movie_id AND p.id!=s.id AND p.size=s.size AND p.season=s.season AND p.episode=s.episode "
            "AND p.part=s.part)", (pos, pos + WINDOW)).fetchall()
        return pos + WINDOW, rows

    def _drop_twins(self, rows: list[tuple], limit: int) -> tuple[int, int, set]:
        """-> (copies removed from the catalog, message rows deleted, titles touched)."""
        if not rows:
            return 0, 0, set()
        now = time.time()
        ids = [r[0] for r in rows]
        mids = {int(r[2]) for r in rows}
        msgs = 0
        with self.db._lock:
            cur = self.db.conn.cursor()
            cur.executemany("INSERT OR REPLACE INTO dup_gone(ref, at) VALUES(?,?)", [(r[1], now) for r in rows])
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                q = ",".join("?" * len(part))
                for t in ("vp_twins", "sample_sources", "src_meta"):
                    if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
                        cur.execute(f"DELETE FROM {t} WHERE source_id IN ({q})", part)
                cur.execute(f"DELETE FROM movie_sources WHERE id IN ({q})", part)
            for r in rows:
                msgs += cur.execute(f"DELETE FROM tg_messages WHERE chat_id=? AND msg_id=? AND kind IN {FILES} AND rowid<=?",
                                    (r[3], r[4], limit)).rowcount
            self.db.conn.commit()
        return len(ids), msgs, mids

    # ------------------------------------------------------------------ a whole round
    async def clean(self) -> dict:
        out = {"records": 0, "twins": 0, "twin_records": 0, "why": ""}
        first = not self.db.meta_get(DONE, "")
        c, own = await asyncio.to_thread(self._reader)
        try:
            if not await asyncio.to_thread(self._has_vp, c):
                return out
            limit = await asyncio.to_thread(self._limit, c)
            top = await asyncio.to_thread(self._top_source, c)
            if first and top and not await self._backed_up():
                out["why"] = "backup"
                return out
            cols = await asyncio.to_thread(self._cols, c)
            touched: set[int] = set()
            pos = 0
            while pos < top and self.on():                        # twins first: their records go with them
                pos, rows = await asyncio.to_thread(self._twin_step, c, pos)
                n, m, mids = await asyncio.to_thread(self._drop_twins, rows, limit)
                out["twins"] += n
                out["twin_records"] += m
                touched |= mids
                self.state = f"♊ כפולים: {min(pos, top) * 100 // max(top, 1)}% · הוסרו {out['twins']:,}"   # every day from the start
                await asyncio.sleep(PAUSE)
            pos = self._int(POS_P) if not first else 0
            while pos < top and self.on():
                pos, rows = await asyncio.to_thread(self._placed_step, c, pos, limit, cols)
                out["records"] += await asyncio.to_thread(self._forget, rows)
                self.db.meta_set(POS_P, str(min(pos, top)))
                self.state = f"🧹 רשומות של קבצים שבמחסן: {min(pos, top) * 100 // max(top, 1)}% · נמחקו {out['records']:,}"
                await asyncio.sleep(PAUSE)
            self.db.meta_set(POS_P, "0")                          # files placed later: from the start again next time
            if touched:
                try:
                    await asyncio.to_thread(self.hub.movies._refresh, touched)
                except Exception:  # noqa: BLE001 - counts only
                    log.exception("refresh after twins")
            if self.on():
                self.db.meta_set(DONE, str(time.time()))
        finally:
            self.state = ""
            if own:
                c.close()
        return out

    async def _backed_up(self) -> bool:
        sl = getattr(self.hub, "slim", None)
        if sl is not None:
            return await sl._backed_up()
        return time.time() - self._int("last_backup") < 36 * 3600

    async def round(self, force: bool = False) -> dict:
        if not self.on():
            return {}
        if self.lock.locked():
            return {"busy": True}
        first = not self.db.meta_get(DONE, "")
        if not (first or force or self.db.meta_get("placed:day", "") != features.today()):
            return {}
        async with self.lock:
            self.db.meta_set("placed:day", features.today())
            r = await self.clean()
            say = getattr(getattr(self.hub, "perf", None), "_say", None)
            if r.get("why") == "backup":
                if say and self.db.meta_get("placed:warned", "") != features.today():
                    self.db.meta_set("placed:warned", features.today())
                    await say("🧹 ניקוי הרשומות של קבצים שכבר במחסן מחכה לגיבוי עדכני בטלגרם. אנסה שוב בעוד שעה.")
            elif say and first and (r["records"] or r["twins"]):
                await say(f"🧹 נמחקו מהמסד {r['records']:,} רשומות של קבצים שכבר במחסן, והוסרו {r['twins']:,} עותקים כפולים "
                          "(אותו משקל ואותו כותר). הקבצים עצמם נשארו בטלגרם. המקום יחזור לדיסק בדחיסה, בין 03:00 ל-06:00 "
                          "(או עכשיו: ‎/slim now).")
            return r

    def counts(self) -> dict:
        kept = self.db.one("SELECT COUNT(*) c FROM src_keep")["c"]
        gone = self.db.one("SELECT COUNT(*) c FROM dup_gone")["c"]
        return {"kept": int(kept or 0), "gone": int(gone or 0)}
