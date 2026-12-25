"""2.38.0: the backup goes to Telegram only — nothing is kept on the server.

* Every day at 00:00 (Israel) the whole database goes to the first admin, compressed. A backup that did not go out
  (Telegram down, the bot restarting) is tried again every 30 minutes until 06:00.
* "💾 גיבוי עכשיו" (the admin panel in the bot and on the site) sends one at once, with its progress in one message.
* The copy is made with VACUUM INTO from a connection of its own: one consistent picture of the database that does not
  lock the bot (WAL), and with no empty pages. It is compressed, sent, and deleted at once — the server keeps nothing.
* Up to 50MB it goes through the Bot API; bigger through MTProto (TG_API_ID / TG_API_HASH: up to 2GB a file); a backup
  over 1.9GB is sent in parts (joined with:  cat name.* > name).
* Restoring: the file into the server and  bash deploy/restore.sh <file>  (deploy/restore.sh: joins parts, checks the
  file, keeps the database it replaces as hub.db.before-restore, and starts the bot again).
* The update scripts ask for one before they update: they make the file  .backup-now  next to the database; the bot
  sends the backup and writes how it went (and, meanwhile, what it is doing) into  .backup-result .
* The daily one follows the switch daily_auto_backup (on by default); "💾 גיבוי עכשיו" always works.
"""
from __future__ import annotations

import asyncio
import glob
import gzip
import logging
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta

from . import features
from .media import mtproto
from .media.net import split_file_blocking
from .version import APP_VERSION

log = logging.getLogger("tgbackup")

BOT_API = 49 * 2**20            # the Bot API's limit for a file a bot sends (50MB)
PART = 1900 * 2**20             # MTProto: up to 2GB a file — a little under it
SMALL_PART = 48 * 2**20         # no MTProto: parts that fit the Bot API
MAX_SMALL_PARTS = 40
HOUR = "00:00"                  # the daily backup (Israel time)
WINDOW_H = 6                    # ... tried until 06:00
RETRY_S = 30 * 60
TMP_PREFIX = ".tgbackup-"


def now_il() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem"))
    except Exception:  # noqa: BLE001 - no tz database on some small hosts: UTC+2
        return datetime.utcnow() + timedelta(hours=2)


def size_txt(n: int) -> str:
    if n >= 2**30:
        return f"{n / 2**30:.2f}GB"
    if n >= 2**20:
        return f"{n / 2**20:.0f}MB"
    return f"{max(1, n // 1024)}KB"


def space_needed(db_path: str) -> int:
    """Disk the copy needs at its peak: the raw copy and the .gz side by side (or the .gz and its parts), and room to spare."""
    n = 0
    for s in ("", "-wal"):
        try:
            n += os.path.getsize(db_path + s)
        except OSError:
            pass
    return int(n * 1.3) + (1 << 30)


def make_copy(db_path: str, dest_gz: str, progress=None) -> int:
    """VACUUM INTO a file next to dest_gz, then gzip it into dest_gz. Returns the size of the database copy."""
    raw = dest_gz + ".raw"                      # never the database's own name
    if os.path.abspath(raw) == os.path.abspath(db_path) or os.path.abspath(dest_gz) == os.path.abspath(db_path):
        raise ValueError("the backup cannot be written over the database")
    if os.path.exists(raw):
        os.remove(raw)
    con = sqlite3.connect(db_path, timeout=60)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        con.execute("VACUUM INTO ?", (raw,))
    finally:
        con.close()
    n = os.path.getsize(raw)
    done = 0
    try:
        with open(raw, "rb") as src, gzip.open(dest_gz, "wb", 1) as dst:      # 2.39.0: level 1 (fast; the file stays .gz)
            while True:
                b = src.read(8 * 2**20)
                if not b:
                    break
                dst.write(b)
                done += len(b)
                if progress:
                    progress(done, n)
    finally:
        os.remove(raw)
    return n


class TgBackup:
    def __init__(self, hub, bot=None):
        self.hub = hub
        self.bot = bot
        self.lock = asyncio.Lock()
        self.last_try = 0.0
        self.state = ""                  # what the running backup is doing (for the panel)
        self.report = ""                 # a file the update script reads (a backup it asked for)

    # ---- where the copy is made (next to the database, on its disk) and what a stopped one left
    def tmp_root(self) -> str:
        return os.path.dirname(os.path.abspath(self.hub.db.path))

    def clean_leftovers(self) -> int:
        n = 0
        for p in glob.glob(os.path.join(self.tmp_root(), TMP_PREFIX + "*")):
            shutil.rmtree(p, ignore_errors=True)
            n += 1
        return n

    def admin(self) -> int:
        ids = sorted(self.hub.s.admin_ids or [])
        return ids[0] if ids else 0

    # ---- one backup, to one chat
    async def run(self, chat: int, why: str = "לפי בקשה") -> bool:
        if not chat:
            return False
        tg = self.hub.tg
        if self.lock.locked():
            await tg.send_message(chat, "⏳ גיבוי כבר נשלח עכשיו. הוא יגיע בעוד רגע.")
            return False
        async with self.lock:
            self.last_try = time.time()
            if self.hub.db.path == ":memory:":
                await tg.send_message(chat, "אין מסד לגבות (מסד בזיכרון).")
                return False
            note = None
            try:
                note = await tg.send_message(chat, f"🗄 גיבוי ({why}): מעתיק את המסד…")
            except Exception:  # noqa: BLE001
                pass
            last = [0.0]

            async def say(text: str, force: bool = False):
                self.state = text
                self._report("running " + text)
                if not note or (not force and time.time() - last[0] < 3):          # 2.39.0: every 3 seconds
                    return
                last[0] = time.time()
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=note["message_id"], text=text)
                except Exception:  # noqa: BLE001
                    pass

            work = os.path.join(self.tmp_root(), f"{TMP_PREFIX}{int(time.time() * 1000)}")
            os.makedirs(work, exist_ok=True)
            day = now_il().strftime("%Y-%m-%d")
            name = f"tg-free-hub-backup-{now_il().strftime('%Y%m%d-%H%M')}.db.gz"
            gz = os.path.join(work, name)
            loop = asyncio.get_running_loop()
            try:
                def prog(done, total):
                    loop.call_soon_threadsafe(lambda: asyncio.ensure_future(say(f"🗄 גיבוי ({why}): דוחס {done * 100 // max(total, 1)}%")))
                need, free = space_needed(self.hub.db.path), shutil.disk_usage(work).free
                if free < need:                       # a full disk would stop the bot (and everything else on the server)
                    raise RuntimeError(f"אין מספיק מקום פנוי בשרת להכנת הגיבוי: צריך {size_txt(need)}, פנוי {size_txt(free)}. "
                                       "לא נכתב כלום. לפנות מקום ולנסות שוב")
                raw = await asyncio.to_thread(make_copy, self.hub.db.path, gz, prog)
                size = os.path.getsize(gz)
                mt = mtproto.configured(self.hub.s.tg_api_id, self.hub.s.tg_api_hash)
                if size <= BOT_API:
                    parts = [gz]
                elif mt:
                    parts = [gz] if size <= PART else await asyncio.to_thread(split_file_blocking, gz, PART)
                else:
                    if -(-size // SMALL_PART) > MAX_SMALL_PARTS:
                        raise RuntimeError(f"הגיבוי ({size_txt(size)}) גדול מדי לשליחה בלי TG_API_ID ו-TG_API_HASH "
                                           "(my.telegram.org): איתם הוא נשלח בקובץ אחד של עד 2GB")
                    parts = await asyncio.to_thread(split_file_blocking, gz, SMALL_PART)
                if len(parts) > 1 and os.path.exists(gz):
                    os.remove(gz)                     # the parts are on the disk now — not the whole one too
                cap = (f"🗄 גיבוי TG Free Hub {APP_VERSION} · {now_il().strftime('%d/%m/%Y %H:%M')} · {why}\n"
                       f"מסד {size_txt(raw)} · דחוס {size_txt(size)}\n"
                       "לשחזור: להעלות לשרת ולהריץ  bash deploy/restore.sh <הקובץ>")
                for i, p in enumerate(parts, 1):
                    c = cap + (f"\nחלק {i} מתוך {len(parts)} · איחוד: cat {name}.* > {name}" if len(parts) > 1 else "")
                    title = f"🗄 גיבוי ({why}): שולח" + (f" חלק {i}/{len(parts)}" if len(parts) > 1 else "")
                    await say(title + "…", force=True)
                    psize = os.path.getsize(p)
                    if psize <= BOT_API:
                        await tg.send_file_path(chat, p, c)
                    else:
                        async def up(done, total, title=title):
                            await say(f"{title} · {done * 100 // max(total, 1)}% ({size_txt(done)} מתוך {size_txt(total)})")
                        for attempt in range(3):             # 2.40.6: an upload that got stuck is sent again
                            try:
                                await mtproto.send_big(self.hub.s.tg_api_id, self.hub.s.tg_api_hash, self.hub.s.bot_token,
                                                       chat, p, c, progress=up)
                                break
                            except (TimeoutError, ConnectionError) as e:
                                if attempt == 2:
                                    raise
                                log.warning("backup upload, try %d: %s", attempt + 1, e)
                                await say(f"{title}: נעצר באמצע, מנסה שוב ({attempt + 2} מתוך 3)…", force=True)
                    os.remove(p)
                self.hub.db.meta_set("last_backup", str(time.time()))
                self.hub.db.meta_set("tgbackup:last", f"{day}|{size}|{len(parts)}|{why}")
                self.hub.db.dirty = False
                if note:
                    try:
                        await tg.call("deleteMessage", chat_id=chat, message_id=note["message_id"])
                    except Exception:  # noqa: BLE001
                        pass
                log.info("backup sent: %s (%s, %d parts, %s)", size_txt(size), why, len(parts), chat)
                self._report(f"ok {size_txt(size)} · {len(parts)} " + ("חלקים" if len(parts) > 1 else "קובץ"))
                return True
            except Exception as e:  # noqa: BLE001
                err = str(getattr(e, "description", "") or e) or type(e).__name__
                log.warning("backup failed: %s", err)
                self.hub.db.meta_set("tgbackup:error", f"{now_il().strftime('%d/%m %H:%M')} {err[:300]}")
                await say("❌ הגיבוי לא נשלח: " + err[:400], force=True)
                self._report("fail " + err[:400])
                return False
            finally:
                shutil.rmtree(work, ignore_errors=True)
                self.state = ""

    def _report(self, line: str) -> None:
        if not self.report:
            return
        try:
            with open(self.report + ".tmp", "w", encoding="utf-8") as f:
                f.write(line.replace("\n", " ") + "\n")
            os.replace(self.report + ".tmp", self.report)
        except OSError:
            pass

    def start(self, chat: int, why: str = "לפי בקשה") -> bool:
        """In the background (the panel answers at once). False when one is already running."""
        if self.lock.locked():
            return False
        asyncio.ensure_future(self.run(chat, why))
        return True

    # ---- the daily one
    def due(self, t: datetime | None = None) -> bool:
        if not features.on("daily_auto_backup"):
            return False
        t = t or now_il()
        hh, mm = map(int, HOUR.split(":"))
        at = t.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if t < at or t > at + timedelta(hours=WINDOW_H):
            return False
        if self.hub.db.meta_get("tgbackup:day", "") == t.strftime("%Y-%m-%d"):
            return False
        return time.time() - self.last_try > RETRY_S

    async def tick(self, n: int = 0) -> None:
        """Every 5 seconds: a backup the update script asked for; every minute: the daily one."""
        admin = self.admin()
        trig = os.path.join(self.tmp_root(), ".backup-now")
        if os.path.exists(trig):
            try:
                os.remove(trig)
            except OSError:
                pass
            self.report = os.path.join(self.tmp_root(), ".backup-result")
            try:
                if not admin:
                    self._report("fail אין מנהל (ADMIN_IDS) לשלוח אליו")
                elif self.lock.locked():
                    self._report("running גיבוי אחר כבר נשלח, מחכה לו…")
                    async with self.lock:
                        pass
                    self._report("ok הגיבוי שכבר רץ נשלח")
                else:
                    await self.run(admin, "לפני עדכון")
            finally:
                self.report = ""
            return
        if n % 12 == 0 and admin and self.due():
            sig = await asyncio.to_thread(self.signature)
            if not self.hub.db.dirty and sig and sig == self.hub.db.meta_get("tgbackup:sig", ""):
                self.hub.db.meta_set("tgbackup:day", now_il().strftime("%Y-%m-%d"))      # 2.39.0: nothing changed: no new copy
                log.info("daily backup skipped: nothing changed since the last one")
                return
            if await self.run(admin, "הגיבוי היומי"):
                self.hub.db.meta_set("tgbackup:day", now_il().strftime("%Y-%m-%d"))
                self.hub.db.meta_set("tgbackup:sig", sig)

    def signature(self) -> str:
        """2.39.0: a cheap picture of what a backup would hold (row counts and the newest row of the big tables, and
        the settings). Equal to the last backup's and nothing marked dirty -> the daily copy is skipped."""
        db = self.hub.db
        parts = []
        for t in ("movies", "movie_sources", "tg_messages", "files", "users", "music_tracks", "vp_posts", "adult_titles"):
            try:
                r = db.one(f"SELECT COUNT(*) c, MAX(rowid) m FROM {t}")
                parts.append(f"{t}:{r['c']}:{r['m']}")
            except Exception:  # noqa: BLE001 - a table that does not exist (yet)
                continue
        try:
            r = db.one("SELECT COUNT(*) c, group_concat(length(v)) s FROM meta WHERE k NOT LIKE 'perf:%' AND k NOT LIKE 'dlcount:%'")
            import hashlib
            parts.append("meta:" + hashlib.sha1(f"{r['c']}:{r['s']}".encode()).hexdigest()[:12])
        except Exception:  # noqa: BLE001
            pass
        return "|".join(parts)

    def first_run(self) -> None:
        """Once, on the first start of 2.38.0: the daily backup is on (the owner asked for it every day)."""
        if self.hub.db.meta_get("tgbackup:init", ""):
            return
        try:
            if not features.on("daily_auto_backup"):
                self.hub.core.reg.set_many(["daily_auto_backup"], "on", 0, with_deps=True)
        except Exception as e:  # noqa: BLE001
            log.warning("daily_auto_backup could not be switched on (tried again next start): %s", e)
            return                                # not marked: the next start tries again
        self.hub.db.meta_set("tgbackup:init", "2.38.0")

    async def loop(self) -> None:
        self.clean_leftovers()
        self.first_run()
        n = 0
        while True:
            await asyncio.sleep(5)
            n += 1
            try:
                await self.tick(n)
            except Exception as e:  # noqa: BLE001
                log.warning("backup loop: %s", e)
