"""2.40.5 slim: the bot keeps on the server only what it uses.

1. Pictures: 2.39.0 - 2.40.4 downloaded every poster, backdrop and logo of the catalog to data/imgcache and never deleted
   them. Now a picture is read straight from TMDB (images.py), so that whole folder is deleted, once. The ready banners
   (data/banners, sent again by their Telegram file_id) stay under BANNERS_MB.
2. chat_text_cleanup: the text messages of the source groups that are not about a file are deleted. What stays: every
   message with a file or a picture; a text that a file answers; a text of the same sender up to 3 messages before a file
   (that is what accuracy.context reads); a text with a t.me link that auto_join has not read yet; and the last 2 days.
   The first, big cleaning never starts without a fresh backup in Telegram; after it, once a day, only what is new.
   Small batches, so the bot keeps answering.
3. idx_tgmsg_chat, a second copy of the primary key of tg_messages, is dropped.
4. Then Perf.db_upkeep compacts the database once (03:00-06:00, or now: /slim now), so the space goes back to the disk.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import time

from . import features

log = logging.getLogger("hub.slim")

KEY = "chat_text_cleanup"
POS, DONE, KEPT_DAYS = "slim:rowid", "slim:first_done", 2
ROWS = 2000                       # rows looked at in one step
PAUSE = 0.05                      # between two steps
EVERY = 3600                      # the loop: once an hour (after the first time there is little to do)
BANNERS_MB = 50
BACKUP_FRESH = 36 * 3600
FILES = "('video','file','other')"            # the kinds the movie catalog reads (movies.catalog._build)


def size_txt(n: float) -> str:
    return f"{n / 2**30:.2f}GB" if n >= 2**30 else f"{n / 2**20:,.0f}MB"


def folder_size(p: str) -> int:
    n = 0
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    n += folder_size(e.path) if e.is_dir(follow_symlinks=False) else e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    except OSError:
        pass
    return n


class Slim:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.lock = asyncio.Lock()
        self.state = ""

    # ------------------------------------------------------------------ pictures
    def data_dir(self) -> str:
        return "" if self.db.path == ":memory:" else os.path.dirname(os.path.abspath(self.db.path))

    def drop_pictures(self) -> int:
        """The old picture folder, whole. -> bytes that were freed. Nothing writes there any more."""
        d = os.path.join(self.data_dir(), "imgcache") if self.data_dir() else ""
        if not d or os.path.islink(d) or not os.path.isdir(d):
            return 0
        n = folder_size(d)
        shutil.rmtree(d, ignore_errors=True)
        return n

    def trim_banners(self, max_mb: float = BANNERS_MB) -> int:
        """The oldest ready banners go first; one that is needed again is simply made again."""
        d = os.path.join(self.data_dir(), "banners") if self.data_dir() else ""
        files = []
        try:
            for e in os.scandir(d) if d else ():
                if e.is_file(follow_symlinks=False):
                    st = e.stat()
                    files.append((st.st_mtime, st.st_size, e.path))
        except OSError:
            return 0
        total, n = sum(f[1] for f in files), 0
        for _t, size, p in sorted(files):
            if total <= max_mb * 2**20:
                break
            try:
                os.remove(p)
                total -= size
                n += 1
            except OSError:
                pass
        return n

    # ------------------------------------------------------------------ group chatter
    def _reader(self):
        """A connection of its own for the long reads, so they do not hold the bot's connection."""
        if self.db.path == ":memory:":
            return self.db.conn, False
        c = sqlite3.connect(self.db.path, timeout=30, check_same_thread=False)
        c.execute("PRAGMA query_only=ON")
        return c, True

    def _int(self, k: str) -> int:
        try:
            return int(float(self.db.meta_get(k, "0") or 0))
        except ValueError:
            return 0

    def _limit(self, c) -> int:
        """Up to where it is safe to go: only what the catalog already read, and never the newest row (SQLite would give
        its number to the next message, and the catalog, which goes on from the last number it saw, would miss it)."""
        top = c.execute("SELECT MAX(rowid) FROM tg_messages").fetchone()[0] or 0
        return min(self._int("movies_rowid"), top - 1)

    def _answered(self, c, pos: int) -> set:
        """(chat, message) that a file answers."""
        return {(a, b) for a, b in c.execute(
            f"SELECT chat_id, reply_to FROM tg_messages WHERE rowid>? AND reply_to IS NOT NULL AND kind IN {FILES}", (pos,))}

    def _step(self, c, pos: int, limit: int, answered: set, now: float) -> tuple[int, list[int], set, bool]:
        """One batch -> (new position, rows to delete, their groups, go on?)."""
        joined = self._int("join:rowid")
        rows = c.execute(
            "SELECT t.rowid, t.chat_id, t.msg_id, t.ts, t.kind, t.text LIKE '%t.me/%', "
            "CASE WHEN t.kind='text' THEN EXISTS(SELECT 1 FROM tg_messages f WHERE f.chat_id=t.chat_id AND f.msg_id>=t.msg_id-3 "
            f"AND f.msg_id<=t.msg_id+3 AND f.msg_id!=t.msg_id AND f.kind IN {FILES} AND (t.sender_id IS NULL OR "
            "f.sender_id=t.sender_id)) ELSE 1 END "
            "FROM tg_messages t WHERE t.rowid>? AND t.rowid<=? ORDER BY t.rowid LIMIT ?", (pos, limit, ROWS)).fetchall()
        gone, chats = [], set()
        for rid, chat, mid, ts, kind, link, near in rows:
            if kind == "text":
                if ts > now - KEPT_DAYS * 86400:
                    return pos, gone, chats, False                # too new: from here again next time
                if not near and not (link and rid > joined) and (chat, mid) not in answered:
                    gone.append(rid)
                    chats.add(chat)
            pos = rid
        return pos, gone, chats, len(rows) == ROWS

    def _delete(self, ids: list[int], pos: int) -> int:
        n = 0
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            with self.db._lock:
                n += self.db.conn.execute(f"DELETE FROM tg_messages WHERE kind='text' AND rowid IN ({','.join('?' * len(part))})",
                                          part).rowcount
                self.db.conn.commit()
        self.db.meta_set(POS, str(pos))
        return n

    async def _backed_up(self) -> bool:
        """A fresh backup is in Telegram (the update script sends one), or one is sent now."""
        tb = getattr(self.hub, "tgbackup", None)
        if (time.time() - self._int("last_backup") >= BACKUP_FRESH and tb is not None
                and tb.lock.locked()):                            # none is fresh, and one is on its way: wait for it
            async with tb.lock:
                pass
        if time.time() - self._int("last_backup") < BACKUP_FRESH:
            return True
        admin = tb.admin() if tb is not None else 0
        return bool(admin and await tb.run(admin, "לפני ניקוי המסד"))

    async def clean_chatter(self) -> dict:
        out = {"looked": 0, "deleted": 0, "why": ""}
        first = not self.db.meta_get(DONE, "")
        c, own = await asyncio.to_thread(self._reader)
        try:
            pos = self._int(POS)
            limit = await asyncio.to_thread(self._limit, c)
            if limit <= pos:
                if first and not self.db.one("SELECT 1 FROM tg_messages LIMIT 1"):
                    self.db.meta_set(DONE, str(time.time()))      # nothing was ever read: nothing to clean
                return out
            if first and not await self._backed_up():
                out["why"] = "backup"
                return out
            answered = await asyncio.to_thread(self._answered, c, pos)
            chats, more, now, start = set(), True, time.time(), pos
            while more and features.on(KEY):
                pos, ids, touched, more = await asyncio.to_thread(self._step, c, pos, limit, answered, now)
                out["deleted"] += await asyncio.to_thread(self._delete, ids, pos)
                chats |= touched
                self.state = f"🧹 מנקה הודעות: {(pos - start) * 100 // max(limit - start, 1)}% · נמחקו {out['deleted']:,}"
                await asyncio.sleep(PAUSE)
            out["looked"] = pos - start
            from .tguser import store
            for chat in chats:
                await asyncio.to_thread(store.recount, self.db, chat)
            if not more:
                self.db.meta_set(DONE, str(time.time()))
        finally:
            self.state = ""
            if own:
                c.close()
        return out

    def drop_twin_index(self) -> None:
        with self.db._lock:
            self.db.conn.execute("DROP INDEX IF EXISTS idx_tgmsg_chat")
            self.db.conn.commit()

    # ------------------------------------------------------------------ 2.40.6: "titles" that are thousands of files
    def huge_titles(self) -> list[dict]:
        from .vault_posts import HUGE
        try:
            return [dict(r) for r in self.db.q_side(
                "SELECT id, title, type, n_sources n FROM movies WHERE hidden=0 AND ((type='movie' AND n_sources>?) OR n_sources>?) "
                "ORDER BY n_sources DESC LIMIT 15", (HUGE["movie"], HUGE["series"]))]
        except sqlite3.OperationalError:
            return []

    async def tell_huge(self) -> None:
        rows = await asyncio.to_thread(self.huge_titles)
        sig = ",".join(str(r["id"]) for r in rows)
        if not rows or sig == self.db.meta_get("slim:huge", ""):
            return
        self.db.meta_set("slim:huge", sig)
        await self.hub.perf._say("⚠️ כותרים עם יותר מדי קבצים. כנראה אלה אלפי קבצים שונים עם שם לא ברור, שנקראו כסרט אחד:\n"
                                 + "\n".join(f"• {r['title'][:60]}: {r['n']:,} קבצים" for r in rows)
                                 + "\nהם לא נשלחים למחסנים. אפשר להסתיר אותם מדף הכותר באפליקציה.")

    # ------------------------------------------------------------------ all of it
    async def round(self, force: bool = False) -> dict:
        async with self.lock:
            out = {"pictures": await asyncio.to_thread(self.drop_pictures), "banners": await asyncio.to_thread(self.trim_banners)}
            if out["pictures"]:
                await self.hub.perf._say(f"🖼 נמחקו מהשרת כל התמונות השמורות: התפנו {size_txt(out['pictures'])}. "
                                         "מעכשיו הן נקראות ישר מ-TMDB.")
            await asyncio.to_thread(self.drop_twin_index)
            await self.tell_huge()
            first = not self.db.meta_get(DONE, "")
            if features.on(KEY) and (first or force or self.db.meta_get("slim:day", "") != features.today()):
                self.db.meta_set("slim:day", features.today())
                out["chatter"] = r = await self.clean_chatter()
                if r["why"] == "backup" and self.db.meta_get("slim:warned", "") != features.today():
                    self.db.meta_set("slim:warned", features.today())
                    await self.hub.perf._say("🧹 ניקוי הפטפוטים מחכה: צריך קודם גיבוי עדכני בטלגרם, והוא לא נשלח. "
                                             "אנסה שוב בעוד שעה.")
                if first and r["deleted"] and self.db.meta_get(DONE, ""):
                    await self.hub.perf._say(f"🧹 נמחקו {r['deleted']:,} הודעות טקסט מהקבוצות שלא קשורות לקובץ. "
                                             "המקום יחזור לדיסק בדחיסה, בין 03:00 ל-06:00 (או עכשיו: ‎/slim now).")
        pc = getattr(self.hub, "placed", None)
        if pc is not None and pc.on():                        # 2.41.0: records of files the storage already holds
            out["placed"] = await pc.round(force=force)
        return out

    async def loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("slim: %s", e)
            await asyncio.sleep(EVERY)

    # ------------------------------------------------------------------ /slim
    def report(self) -> str:
        d = self.data_dir()
        free = shutil.disk_usage(d or ".").free
        last = self._int(self.hub.perf.VACUUM_META)
        return "\n".join([
            "🧹 המשקל בשרת", "",
            f"מסד הנתונים: {size_txt(self.hub.perf._db_size())}",
            f"תמונות ובאנרים: {size_txt(folder_size(os.path.join(d, 'imgcache')) + folder_size(os.path.join(d, 'banners')) if d else 0)}",
            f"כל תיקיית הנתונים: {size_txt(folder_size(d) if d else 0)}",
            f"פנוי בדיסק: {size_txt(free)}", "",
            self.state or ("ניקוי ההודעות: " + ("הסתיים ✅" if self.db.meta_get(DONE, "") else "עוד לא הסתיים")
                           if features.on(KEY) else "ניקוי ההודעות: כבוי"),
            self._placed_line(),
            self._adult_line(),
            self._split_line(),
            "דחיסת המסד: " + (time.strftime("%d/%m/%Y", time.localtime(last)) + " ✅" if last else "עוד לא בוצעה"), "",
            "‎/slim now: לנקות ולדחוס עכשיו (הבוט נעצר לכמה דקות בזמן הדחיסה).",
            "‎/slim details off: לא לשמור כיתובים ורזולוציה של קבצים שבמחסן (on: לשמור)."])

    def _placed_line(self) -> str:
        pc = getattr(self.hub, "placed", None)
        if pc is None or not pc.on():
            return "קבצים שכבר במחסן: הניקוי כבוי"
        if pc.state:
            return pc.state
        c = pc.counts()
        done = "✅" if self.db.meta_get("placed:first_done", "") else "· עוד לא הסתיים"
        return f"קבצים שכבר במחסן: {c['kept']:,} רשומות נמחקו, {c['gone']:,} עותקים כפולים הוסרו {done}"

    def _split_line(self) -> str:
        sp = getattr(self.hub, "split", None)
        if sp is None or not sp.on():
            return "כותרים ענקיים: הפיצול כבוי"
        if sp.state:
            return sp.state
        c = sp.counts()
        return (f"כותרים ענקיים: זוהו {c['done']:,} קבצים, {c['twins']:,} כפולים הוסרו, {c['ask']:,} מחכים לבחירה ב-📣, "
                f"{c['left']:,} עוד בכותרים הענקיים")

    def _adult_line(self) -> str:
        am = getattr(self.hub, "adultmove", None)
        if am is None or not am.on():
            return "סרטי מבוגרים: ההעברה כבויה"
        if am.state:
            return am.state
        c = am.counts()
        q = self.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey='a'")["c"]
        return f"סרטי מבוגרים: {c['titles']:,} כותרים רק בקבוצת המבוגרים · {q:,} ממתינים לשליחה לשם"

    async def now(self, chat: int) -> None:
        """/slim now: everything, without waiting for the night."""
        say = self.hub.tg.send_message
        if self.lock.locked():
            await say(chat, (self.state or "🧹 ניקוי כבר רץ.") + "\nכשהוא יסתיים אפשר לשלוח שוב ‎/slim now לדחיסה.")
            return
        await say(chat, "🧹 מתחיל לנקות. בסוף אשלח סיכום.")
        try:
            before = await asyncio.to_thread(self.hub.perf._db_size)
            r = await self.round(force=True)
            c = r.get("chatter") or {}
            if c.get("why") == "backup":
                await say(chat, "❌ לא ניקיתי הודעות: הגיבוי לא נשלח לטלגרם, ובלי גיבוי לא מוחקים. לא נמחקה אף הודעה.")
                return
            if features.on(KEY) and not self.db.meta_get(DONE, ""):
                await say(chat, "⏳ הקטלוג עוד לא סיים לקרוא את ההודעות. אנקה לבד כשיסיים.")
                return
            p = r.get("placed") or {}
            if p.get("why") == "backup":
                await say(chat, "❌ לא מחקתי רשומות של קבצים שבמחסן: הגיבוי לא נשלח לטלגרם, ובלי גיבוי לא מוחקים.")
                return
            if p.get("busy"):
                await say(chat, "⏳ ניקוי הרשומות של קבצים שבמחסן כבר רץ. כשיסתיים אפשר לשלוח שוב ‎/slim now לדחיסה.")
                return
            self.db.meta_set(self.hub.perf.VACUUM_META, "")
            v = await self.hub.perf.db_upkeep(force=True)
            after = await asyncio.to_thread(self.hub.perf._db_size)
            extra = (f" רשומות של קבצים שבמחסן: {p.get('records', 0):,}. עותקים כפולים: {p.get('twins', 0):,}."
                     if p else "")
            await say(chat, f"✅ נמחקו {c.get('deleted', 0):,} הודעות.{extra} המסד: {size_txt(before)} ← {size_txt(after)}."
                      + ("" if v["vacuumed"] else "\nהדחיסה לא בוצעה: אין מספיק מקום פנוי בדיסק."))
        except Exception as e:  # noqa: BLE001
            log.exception("slim now")
            await say(chat, f"❌ הניקוי נעצר: {str(e)[:200]}\nאפשר לנסות שוב, הוא ממשיך מאיפה שעצר.")
