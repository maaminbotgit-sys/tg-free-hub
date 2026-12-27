"""Groups in 2.32.0: full scans of chosen groups, live listening, counters, search everywhere, joining and leaving,
and a separate account for scanning.

full_scan_groups  the admin picks groups to read "from the beginning to the end" (not by date): Telegram filters the
                  files on its side, several groups run together under the governor, known files are skipped, the
                  scan keeps where it stopped and shows percents (the total comes from one GetSearchCounters request).
live_all_sources  every source group (movies and music) is listened to: a new file enters within seconds, no scan.
search_counters   how many videos / files / songs a group has, in one request; used for ranking the groups too.
ondemand_search   a title that is not in the catalog: one search in all the account's chats; a picked file enters.
auto_join         slowly, a few a day, only links the admin approved or links seen in the source groups, within
                  Telegram's limit (500 groups and channels, 1000 with Premium).
auto_leave        only a group that is dead (no new posts for a long time) AND that the bot does not depend on.
scan_account      a second Telegram account for scanning, copying and joining, so a problem never touches the
                  personal account.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time

from . import features
from .tguser import store as tgstore

log = logging.getLogger("groups2")

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_counts(
  chat_id INTEGER PRIMARY KEY,
  video INTEGER NOT NULL DEFAULT 0,
  doc INTEGER NOT NULL DEFAULT 0,
  music INTEGER NOT NULL DEFAULT 0,
  photo INTEGER NOT NULL DEFAULT 0,
  at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS join_queue(
  link TEXT PRIMARY KEY,
  from_chat INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'seen',      -- seen (from a source group) | approved | joined | failed | refused
  note TEXT NOT NULL DEFAULT '',
  added REAL NOT NULL,
  done_at REAL NOT NULL DEFAULT 0
);
"""
TME = re.compile(r"(?:https?://)?t\.me/(?:joinchat/|\+)[\w-]{6,}|(?:https?://)?t\.me/[A-Za-z][A-Za-z0-9_]{4,}(?![/\w])", re.I)
SCAN_META = "tg_scan_session_enc"


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class Groups2:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        from .tguser.manager import TgUser
        self.scan_user = TgUser(hub, meta_key=SCAN_META, env_session=False)   # scan_account
        self._build_task: asyncio.Task | None = None
        self._music_tasks: dict[int, asyncio.Task] = {}

    # ------------------------------------------------------------------ which account scans
    def scanner(self):
        if features.on("scan_account") and self.scan_user.configured():
            return self.scan_user
        return self.hub.tguser

    # ------------------------------------------------------------------ counters
    async def refresh_counts(self, chat_id: int) -> dict:
        if not features.on("search_counters"):
            return {}
        try:
            c = await self.scanner().counters(chat_id)
        except Exception as e:  # noqa: BLE001
            log.info("counters %s: %s", chat_id, e)
            return {}
        if c:
            self.db.x("INSERT INTO group_counts(chat_id,video,doc,music,photo,at) VALUES(?,?,?,?,?,?) ON CONFLICT(chat_id) DO "
                      "UPDATE SET video=excluded.video, doc=excluded.doc, music=excluded.music, photo=excluded.photo, at=excluded.at",
                      (chat_id, c.get("video", 0), c.get("doc", 0), c.get("music", 0), c.get("photo", 0), time.time()), mark_dirty=False)
        return c

    def counts(self, chat_id: int) -> dict:
        r = self.db.one("SELECT * FROM group_counts WHERE chat_id=?", (chat_id,))
        return dict(r) if r else {}

    def rank(self) -> list[dict]:
        """search_counters + group_ranking: groups by how many videos and files they have."""
        rows = self.db.q("SELECT c.*, g.title FROM group_counts c LEFT JOIN tg_groups g ON g.chat_id=c.chat_id "
                         "ORDER BY (c.video + c.doc) DESC LIMIT 100")
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ full scans (20.3)
    def fullscan_groups(self) -> list[int]:
        try:
            return [int(x) for x in json.loads(self.db.meta_get("fullscan_groups", "[]") or "[]")]
        except (TypeError, ValueError):
            return []

    def set_fullscan(self, chat_id: int, on: bool) -> list[int]:
        cur = set(self.fullscan_groups())
        cur = cur | {int(chat_id)} if on else cur - {int(chat_id)}
        self.db.meta_set("fullscan_groups", json.dumps(sorted(cur)))
        return sorted(cur)

    def fullscan_state(self, chat_id: int) -> dict:
        done = int(self.db.meta_get(f"fullscan:{chat_id}:n", "0") or 0)
        total = self.counts(chat_id)
        tot = int(total.get("video", 0)) + int(total.get("doc", 0))
        return {"done": done, "total": tot, "complete": self.db.meta_get(f"fullscan:{chat_id}:complete", "") == "1",
                "pct": round(min(1.0, done / tot) * 100) if tot else None}

    def start_fullscan(self, uid: int, chat_id: int):
        jobs = self.hub.jobs
        same = jobs.active("scan", f"full:{chat_id}")
        if same:
            return same
        g = tgstore.group(self.db, chat_id) or {}
        job = jobs._start("scan", uid, f"full:{chat_id}", lambda j, d: self._do_fullscan(j, int(chat_id)), heavy=False,
                          lane="scan")
        job.title = (g.get("title") or str(chat_id)) + " · סריקה מלאה"
        return job

    async def _readers(self, chat_id: int) -> list[tuple[str, object, object, object]]:
        """2.51.3: the accounts that can read this group now: (name, account, client, peer) - the scan account and the
        personal one."""
        out = []
        cands = []
        if features.on("scan_account") and self.scan_user.configured():
            cands.append(("scan", self.scan_user))
        if self.hub.tguser.configured():
            cands.append(("me", self.hub.tguser))
        for name, tgu in cands:
            try:
                c = await tgu.client()
                ent = await tgu.peer(chat_id)
                await c.get_messages(ent, limit=1)                # it is in the group and may read it
            except Exception as e:  # noqa: BLE001
                log.info("full scan reader %s in %s: %s", name, chat_id, e)
                continue
            out.append((name, tgu, c, ent))
        return out

    async def _do_fullscan(self, job, chat_id: int) -> None:
        if features.on("fullscan_both"):
            readers = await self._readers(chat_id)
            if len(readers) > 1:
                return await self._do_fullscan_split(job, chat_id, readers)
        from .tguser.history import flood_seconds, is_transient, normalize_message
        tgu = self.scanner()
        c = await tgu.client()
        ent = await tgu.peer(chat_id)
        if not tgstore.group(self.db, chat_id):
            tgstore.upsert_group(self.db, chat_id, "", "")
        counts = await self.refresh_counts(chat_id)
        total = int(counts.get("video", 0)) + int(counts.get("doc", 0))
        try:
            from telethon.tl.types import InputMessagesFilterDocument, InputMessagesFilterVideo
            filters = [("video", InputMessagesFilterVideo()), ("doc", InputMessagesFilterDocument())]
        except ImportError:
            filters = [("all", None)]
        done = int(self.db.meta_get(f"fullscan:{chat_id}:n", "0") or 0)
        added = 0
        for tag, flt in filters:
            mark = f"fullscan:{chat_id}:{tag}"
            start = int(self.db.meta_get(mark, "0") or 0)
            batch: list = []
            while True:
                try:
                    async for m in c.iter_messages(ent, filter=flt, reverse=True, offset_id=start, wait_time=0):
                        batch.append(normalize_message(m, chat_id))
                        if len(batch) >= 200:
                            added += tgstore.upsert_media(self.db, chat_id, batch)
                            start = max(x.id for x in batch)
                            done += len(batch)
                            batch.clear()
                            self.db.meta_set(mark, str(start))
                            self.db.meta_set(f"fullscan:{chat_id}:n", str(done))
                            job.detail = f"נסרקו {done:,}/{total:,} קבצים" if total else f"נסרקו {done:,} קבצים"
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    wait = flood_seconds(e)
                    if wait is None and not is_transient(e):
                        raise
                    await asyncio.sleep(min(wait or 10, 300) + 1)        # (the governor already paused the account)
            if batch:
                added += tgstore.upsert_media(self.db, chat_id, batch)
                done += len(batch)
                self.db.meta_set(mark, str(max(x.id for x in batch)))
                self.db.meta_set(f"fullscan:{chat_id}:n", str(done))
        self.db.meta_set(f"fullscan:{chat_id}:complete", "1")
        job.detail = "מעדכן את הקטלוג…"
        built = await self.hub.movies.build_async(full=bool(added)) or {}
        job.result = f"✅ סריקה מלאה הסתיימה: {done:,} קבצים · {built.get('new_titles', 0):,} כותרים חדשים"
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            await v.news(f"📋 {job.title}\n{job.result}")

    SPLIT_CHUNKS = 24

    async def _do_fullscan_split(self, job, chat_id: int, readers: list) -> None:
        """2.51.3 fullscan_both: the group's whole history in parts (message id ranges); both accounts take the next part
        that is left, at the same time, so they share the work whatever each one's pace is. Every part keeps where it
        got to (meta), so a stop or a restart goes on from there, by whichever account is there."""
        import json as _json
        from .tguser.history import flood_seconds, is_transient, normalize_message
        if not tgstore.group(self.db, chat_id):
            tgstore.upsert_group(self.db, chat_id, "", "")
        counts = await self.refresh_counts(chat_id)
        total = int(counts.get("video", 0)) + int(counts.get("doc", 0))
        key = f"fullscan:{chat_id}:split"
        try:
            plan = _json.loads(self.db.meta_get(key, "") or "{}")
        except ValueError:
            plan = {}
        if not plan.get("cuts"):
            top_msgs = await readers[0][2].get_messages(readers[0][3], limit=1)
            top = int(top_msgs[0].id) if top_msgs else 0
            step = max(1, top // self.SPLIT_CHUNKS + 1)
            plan = {"top": top, "cuts": [[lo, min(lo + step, top + 1)] for lo in range(0, top + 1, step)]}
            self.db.meta_set(key, _json.dumps(plan))
        try:
            from telethon.tl.types import InputMessagesFilterDocument, InputMessagesFilterVideo
            filters = [("video", InputMessagesFilterVideo), ("doc", InputMessagesFilterDocument)]
        except ImportError:
            filters = [("all", None)]
        parts = [(i, lo, hi, tag, flt) for i, (lo, hi) in enumerate(plan["cuts"]) for tag, flt in filters]
        todo = [p for p in parts if self.db.meta_get(f"fullscan:{chat_id}:p:{p[0]}:{p[3]}", "") != "done"]
        queue: asyncio.Queue = asyncio.Queue()
        for p in todo:
            queue.put_nowait(p)
        stat = {"done": int(self.db.meta_get(f"fullscan:{chat_id}:n", "0") or 0), "added": 0}
        per = {name: 0 for name, *_ in readers}
        names = {"me": "👤 החשבון האישי", "scan": "🧑‍💻 חשבון הסריקה"}
        left_parts = [len(todo)]

        def show():
            job.detail = ((f"נסרקו {stat['done']:,}/{total:,} קבצים" if total else f"נסרקו {stat['done']:,} קבצים")
                          + f" · נשארו {left_parts[0]} חלקים · " + " · ".join(f"{names.get(n, n)} {k:,}" for n, k in per.items()))

        async def worker(name, c, ent):
            while True:
                try:
                    i, lo, hi, tag, flt = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                mark = f"fullscan:{chat_id}:p:{i}:{tag}"
                # a part is the ids lo .. hi-1: Telegram gives ids above offset_id and below max_id
                start = max(int(self.db.meta_get(mark, "0") or 0) if self.db.meta_get(mark, "") not in ("", "done") else 0, lo - 1, 0)
                batch: list = []
                tries = 0
                while True:
                    try:
                        kw = {"filter": flt()} if flt is not None else {}
                        async for m in c.iter_messages(ent, reverse=True, offset_id=start, max_id=hi, wait_time=0, **kw):
                            batch.append(normalize_message(m, chat_id))
                            if len(batch) >= 200:
                                stat["added"] += tgstore.upsert_media(self.db, chat_id, batch)
                                start = max(x.id for x in batch)
                                stat["done"] += len(batch)
                                per[name] += len(batch)
                                batch.clear()
                                self.db.meta_set(mark, str(start))
                                self.db.meta_set(f"fullscan:{chat_id}:n", str(stat["done"]))
                                show()
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        wait = flood_seconds(e)
                        tries += 1
                        if (wait is None and not is_transient(e)) or tries > 5:
                            log.info("full scan part %s by %s: %s", i, name, e)
                            queue.put_nowait((i, lo, hi, tag, flt))    # the other account takes this part
                            if batch:
                                stat["added"] += tgstore.upsert_media(self.db, chat_id, batch)
                            return
                        await asyncio.sleep(min(wait or 10, 300) + 1)
                if batch:
                    stat["added"] += tgstore.upsert_media(self.db, chat_id, batch)
                    stat["done"] += len(batch)
                    per[name] += len(batch)
                self.db.meta_set(mark, "done")
                self.db.meta_set(f"fullscan:{chat_id}:n", str(stat["done"]))
                left_parts[0] = sum(1 for p in parts if self.db.meta_get(f"fullscan:{chat_id}:p:{p[0]}:{p[3]}", "") != "done")
                show()
        show()
        await asyncio.gather(*(worker(name, c, ent) for name, _tgu, c, ent in readers))
        left = [p for p in parts if self.db.meta_get(f"fullscan:{chat_id}:p:{p[0]}:{p[3]}", "") != "done"]
        if left:
            raise RuntimeError(f"נשארו {len(left)} חלקים שאף חשבון לא הצליח לקרוא. אפשר להפעיל שוב, והסריקה תמשיך מאיפה שעצרה.")
        self.db.meta_set(f"fullscan:{chat_id}:complete", "1")
        job.detail = "מעדכן את הקטלוג…"
        built = await self.hub.movies.build_async(full=bool(stat["added"])) or {}
        job.result = (f"✅ סריקה מלאה הסתיימה: {stat['done']:,} קבצים · {built.get('new_titles', 0):,} כותרים חדשים\n"
                      + " · ".join(f"{names.get(n, n)} סרק {k:,}" for n, k in per.items()))
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            await v.news(f"📋 {job.title}\n{job.result}")

    # ------------------------------------------------------------------ live (4.4)
    def live_ids(self) -> set[int]:
        ids = {g["chat_id"] for g in tgstore.groups(self.db)}
        ids |= set(self.hub.music.music_groups())
        off = self.hub.sources.movies_off() if getattr(self.hub, "sources", None) else set()
        return {i for i in ids if i not in off or i in set(self.hub.music.music_groups())}

    async def on_live(self, chat_id: int, msg) -> None:
        """A new message in a source group (already stored): its file enters at once (a short wait collects a burst)."""
        if not features.on("live_all_sources"):
            return
        kind = getattr(msg, "kind", "")
        if kind in ("video", "file", "other") and chat_id not in self.hub.sources.movies_off():
            if self._build_task is None or self._build_task.done():
                self._build_task = asyncio.create_task(self._build_soon())
        if kind in ("audio", "file") and chat_id in self.hub.music.music_groups() and self.hub.music.store():
            t = self._music_tasks.get(chat_id)
            if t is None or t.done():
                self._music_tasks[chat_id] = asyncio.create_task(self._music_soon(chat_id))

    async def _build_soon(self) -> None:
        await asyncio.sleep(8)
        try:
            b = await self.hub.movies.build_async() or {}
            if b.get("new_titles"):
                await self.hub.movies.enrich(limit=40)
            vc = getattr(self.hub, "vault_copy", None)
            if vc is not None:                          # 2.40.4: the new files go to the storage group right away
                vc.wake()
        except Exception as e:  # noqa: BLE001
            log.info("live build: %s", e)

    async def _music_soon(self, chat_id: int) -> None:
        await asyncio.sleep(8)
        try:
            await self.hub.music.import_group(chat_id)
        except Exception as e:  # noqa: BLE001
            log.info("live music: %s", e)

    # ------------------------------------------------------------------ search everywhere (4.7)
    async def search(self, q: str, limit: int = 15) -> list[dict]:
        return await self.scanner().search_all(q, limit)

    def add_found(self, item: dict) -> None:
        g = item["msg"]
        tgstore.upsert_group(self.db, item["chat_id"], item.get("title", ""), "")
        tgstore.upsert_media(self.db, item["chat_id"], [g])

    # ------------------------------------------------------------------ joining and leaving (15)
    def collect_links(self) -> int:
        """t.me links that appeared in the source groups' messages -> candidates to join."""
        last = int(self.db.meta_get("join:rowid", "0") or 0)
        srcs = {g["chat_id"] for g in tgstore.groups(self.db)} | set(self.hub.music.music_groups())
        rows = self.db.q("SELECT rowid AS rid, chat_id, text FROM tg_messages WHERE rowid>? AND text LIKE '%t.me/%' "
                         "ORDER BY rowid LIMIT 5000", (last,))
        n = 0
        for r in rows:
            last = r["rid"]
            if r["chat_id"] not in srcs:
                continue
            for m in TME.finditer(r["text"] or ""):
                link = m.group(0)
                if not link.startswith("http"):
                    link = "https://" + link
                self.db.x("INSERT OR IGNORE INTO join_queue(link,from_chat,status,added) VALUES(?,?,?,?)",
                          (link[:200], r["chat_id"], "seen", time.time()), mark_dirty=False)
                n += 1
        self.db.meta_set("join:rowid", str(last))
        return n

    def approve(self, link: str) -> None:
        self.db.x("INSERT INTO join_queue(link,status,added) VALUES(?,?,?) ON CONFLICT(link) DO UPDATE SET status='approved'",
                  (link[:200], "approved", time.time()))

    def joined_today(self) -> int:
        day = time.time() - 86400
        return self.db.one("SELECT COUNT(*) c FROM join_queue WHERE status='joined' AND done_at>?", (day,))["c"]

    async def account_limit(self) -> tuple[int, int]:
        """(how many groups and channels the account is in, its limit: 500 or 1000 with Premium)."""
        tgu = self.scanner()
        c = await tgu.client()
        me = await c.get_me()
        lim = 1000 if getattr(me, "premium", False) else 500
        n = len(await tgu.list_groups(limit=2000, scan=3000))
        return n, lim

    async def join_next(self) -> str:
        if not features.on("auto_join"):
            return ""
        cap = int(features.cfg("auto_join", "per_day", 5) or 5)
        if self.joined_today() >= cap:
            return ""
        row = self.db.one("SELECT link FROM join_queue WHERE status IN ('approved','seen') "
                          "ORDER BY status='approved' DESC, added LIMIT 1")
        if not row:
            return ""
        n, lim = await self.account_limit()
        if n >= lim - 20:
            return ""
        from .tguser.manager import TgUserError
        try:
            cid, title = await self.scanner().join(row["link"])
            self.db.x("UPDATE join_queue SET status='joined', note=?, done_at=? WHERE link=?", (title[:120], time.time(), row["link"]))
            v = getattr(self.hub, "vault", None)
            if v is not None and v.ready():
                await v.news(f"👥 הצטרפתי לקבוצה «{title or cid}» (הצטרפות אוטומטית).")
            return title or str(cid)
        except TgUserError as e:
            self.db.x("UPDATE join_queue SET status='failed', note=?, done_at=? WHERE link=?", (str(e)[:200], time.time(), row["link"]))
            return ""

    def depends_on(self, chat_id: int) -> bool:
        """The bot still needs the group: it has titles whose copy is only there, or songs not yet kept."""
        if chat_id in self.hub.music.music_groups():
            if self.db.one("SELECT 1 FROM music_tracks WHERE src LIKE ? AND file_id='' LIMIT 1", (f"grp:{chat_id}:%",)):
                return True
        r = self.db.one("SELECT 1 FROM movie_sources s WHERE s.chat_id=? AND s.src='grp' AND s.file_row=0 AND NOT EXISTS "
                        "(SELECT 1 FROM movie_sources o WHERE o.movie_id=s.movie_id AND o.season=s.season AND o.episode=s.episode "
                        "AND o.id!=s.id AND (o.src='lib' OR o.file_row>0)) LIMIT 1", (chat_id,))
        return bool(r)

    def leave_candidates(self) -> list[dict]:
        days = int(features.cfg("auto_leave", "dead_days", 120) or 120)
        old = time.time() - days * 86400
        out = []
        for g in tgstore.groups(self.db):
            if (g.get("last_ts") or 0) > old or (g.get("synced_at") or 0) == 0:
                continue
            public = bool(g.get("username"))
            if not public and self.depends_on(g["chat_id"]):
                continue
            out.append(g)
        return out

    async def leave_dead(self, limit: int = 3) -> list[str]:
        if not features.on("auto_leave"):
            return []
        out = []
        c = await self.scanner().client()
        for g in self.leave_candidates()[:limit]:
            try:
                await c.delete_dialog(await self.scanner().peer(g["chat_id"]))
                out.append(g.get("title") or str(g["chat_id"]))
            except Exception as e:  # noqa: BLE001
                log.info("leave %s: %s", g["chat_id"], e)
        if out:
            v = getattr(self.hub, "vault", None)
            if v is not None and v.ready():
                await v.news("🚪 יצאתי מקבוצות מתות שהבוט לא תלוי בהן: " + ", ".join(out))
        return out

    async def loop(self) -> None:
        """Every 15 minutes: new links from the sources, one slow join; once a day: dead groups."""
        await asyncio.sleep(300)
        last_leave = 0.0
        while True:
            try:
                if self.hub.tguser.configured():
                    if features.on("auto_join"):
                        self.collect_links()
                        await self.join_next()
                    if features.on("auto_leave") and time.time() - last_leave > 86400:
                        last_leave = time.time()
                        await self.leave_dead()
            except Exception as e:  # noqa: BLE001
                log.info("groups loop: %s", e)
            await asyncio.sleep(900)


class GroupsUI:
    """/fullscan · /autojoin · /scanaccount, and "📡 לחפש בכל הקבוצות שלי" from a search with no results."""

    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.searches: dict[str, tuple[int, str, list, float]] = {}

    @property
    def g2(self):
        return self.hub.g2

    def search_token(self, uid: int, q: str) -> str:
        tok = secrets.token_urlsafe(5)
        now = time.time()
        for k in [k for k, v in self.searches.items() if now - v[3] > 1800]:
            self.searches.pop(k, None)
        self.searches[tok] = (uid, q, [], now)
        return f"g2:s:{tok}"

    async def _show(self, chat: int, mid, text: str, rows: list) -> None:
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text, reply_markup={"inline_keyboard": rows})
                return
            except Exception:  # noqa: BLE001
                pass
        await self.bot._send(chat, text, reply_markup={"inline_keyboard": rows})

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> None:
        if cmd == "/fullscan":
            ss = getattr(self.hub, "scan_select", None)
            if ss is not None and features.on("scan_unified"):        # 2.40.0: one screen for full scans
                return await ss.screen(chat)
            return await self.fullscan_screen(chat)
        if cmd == "/autojoin":
            if rest.startswith(("http", "t.me")):
                self.g2.approve(rest.split()[0] if rest.startswith("http") else "https://" + rest.split()[0])
                return await self.bot._send(chat, "✅ הקישור אושר להצטרפות. הבוט יצטרף בקצב איטי.")
            return await self.join_screen(chat)
        if cmd == "/scanlogin":                                      # 2.45.0: connect it from here, like /login
            return await self.bot.remote.login_start(uid, chat, target="scan")
        if cmd == "/scanqr":                                         # 2.48.0: by a QR code, no code has to arrive
            return await self.bot.remote.qr_start(uid, chat, target="scan")
        if cmd == "/scanlink":                                       # 2.46.0: invite links for the private ones
            ss = getattr(self.hub, "scansetup", None)
            n = ss.add_links(rest) if ss is not None else 0
            if not n:
                return await self.bot._send(chat, "שלח ‎/scanlink ואחריו קישורי הזמנה (t.me/+... או t.me/name), אחד או כמה בהודעה אחת.")
            return await self.bot._send(chat, f"🔗 {n} קישורים בתור. חשבון הסריקה ייכנס דרכם, אחד כל 10 דקות. איפה שצריך אישור "
                                              "הוא ישלח בקשה, וכשמאשרים אותו הוא יתחיל להעביר תוך 2 דקות.")
        if cmd == "/setscansession":
            try:
                self.g2.scan_user.set_session(rest)
            except Exception as e:  # noqa: BLE001
                return await self.bot._send(chat, f"❌ {e}")
            return await self.bot._send(chat, "✅ החשבון הנוסף לסריקה נשמר (מוצפן). הסריקות, ההעתקות וההצטרפויות עוברות אליו.")
        return await self.account_screen(chat)

    async def fullscan_screen(self, chat: int, mid=None) -> None:
        chosen = set(self.g2.fullscan_groups())
        gs = tgstore.groups(self.hub.db)
        lines = ["🔁 סריקה מההתחלה עד הסוף", "", "קבוצות שנבחרו נסרקות כולן, מההודעה הראשונה ועד האחרונה, בקצב המרבי שטלגרם "
                 "מאפשרת (סינון בצד טלגרם, כמה קבוצות במקביל, דילוג על קבצים מוכרים). הסריקה זוכרת איפה עצרה."]
        rows = []
        for g in gs[:30]:
            on = g["chat_id"] in chosen
            st = self.g2.fullscan_state(g["chat_id"])
            pct = " · ✅" if st["complete"] else (f" · {st['pct']}%" if st["pct"] is not None and st["done"] else "")
            rows.append([_b(("✅ " if on else "⬜ ") + (g["title"] or str(g["chat_id"]))[:30] + pct, f"g2:f:{g['chat_id']}")])
        if chosen:
            rows.append([_b("▶️ להתחיל את הסריקות", "g2:fgo")])
        if not gs:
            lines.append("\nעוד אין קבוצות שנקראו. בחרו קבוצות ב-‎/sources.")
        await self._show(chat, mid, "\n".join(lines), rows)

    async def join_screen(self, chat: int, mid=None) -> None:
        db = self.hub.db
        cnt = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM join_queue GROUP BY status")}
        lines = ["👥 הצטרפות ויציאה אוטומטית", "",
                 f"הצטרפות: {'פעילה' if features.on('auto_join') else 'כבויה'} · עד {features.cfg('auto_join', 'per_day', 5)} ביום · "
                 f"היום: {self.g2.joined_today()}",
                 f"ממתינים: {cnt.get('approved', 0)} שאישרת · {cnt.get('seen', 0)} מקבוצות המקור · הצטרף: {cnt.get('joined', 0)}",
                 f"יציאה: {'פעילה' if features.on('auto_leave') else 'כבויה'} · רק מקבוצה מתה שהבוט לא תלוי בה.",
                 "", "לאישור קישור: ‎/autojoin https://t.me/..."]
        rows = [[_b(f"🚪 מועמדות ליציאה ({len(self.g2.leave_candidates())})", "g2:lv")]]
        await self._show(chat, mid, "\n".join(lines), rows)

    async def account_screen(self, chat: int) -> None:
        su = self.g2.scan_user
        st = await su.status() if su.configured() else {"connected": False}
        lines = ["🧑‍💻 חשבון נפרד לסריקה", "",
                 "חשבון טלגרם שני לסריקה, להעתקה ולהצטרפות, כדי שתקלה לא תפגע בחשבון האישי. הוא מעביר קבצים ישר למחסן.",
                 f"מצב: {'מחובר: ' + (st.get('name') or '') if st.get('connected') else 'לא מחובר'} · "
                 f"{'בשימוש' if features.on('scan_account') and su.configured() else 'החשבון האישי סורק'}"]
        ss = getattr(self.hub, "scansetup", None)
        if ss is not None and st.get("connected"):
            lines += [""] + await asyncio.to_thread(ss.lines)
        if not su.configured():                                      # 2.45.0: what it takes, and connecting from here
            lines += ["", "מה צריך: חשבון טלגרם שני עם מספר אחר. כדאי לחבר אותו קודם לאפליקציית טלגרם "
                          "(הגדרות ← הוספת חשבון), כדי שהקוד יגיע לשם.",
                      "חיבור: ‎/scanlogin (מספר, קוד ואם יש סיסמה דו-שלבית), או ‎/scanqr: סורקים QR מהחשבון השני, בלי קוד. "
                      "מחרוזת סשן מוכנה: ‎/setscansession"]
            rows = [[_b("📲 לחבר חשבון סריקה", "g2:slog")], [_b("📷 לחבר עם QR (בלי קוד)", "g2:sqr")]]
        else:
            rows = [[_b("🔄 לבדוק עכשיו את המחסן", "g2:schk")], [_b("📋 לאן הוא עוד לא נכנס", "g2:smis")],
                    [_b("🔗 קישורים לכל הקבוצות", "g2:glinks")],
                    [_b("🚪 לנתק את חשבון הסריקה", "g2:sout")]]
        await self.bot._send(chat, "\n".join(lines), reply_markup={"inline_keyboard": rows})

    async def on_callback(self, uid: int, chat: int, data: str, mid) -> str:
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        if act == "slog":                                            # 2.45.0: the scan account, connected from the bot
            await self.bot.remote.login_start(uid, chat, target="scan")
            return ""
        if act == "sqr":                                             # 2.48.0
            await self.bot.remote.qr_start(uid, chat, target="scan")
            return ""
        if act == "schk":
            ss = getattr(self.hub, "scansetup", None)
            if ss is not None:
                await ss.after_login(chat)
            return ""
        if act == "glinks":                                          # 2.47.0
            gl = getattr(self.hub, "grouplinks", None)
            if gl is not None:
                await gl.send(chat)
            return ""
        if act == "smis":
            ss = getattr(self.hub, "scansetup", None)
            got = ss.missing() if ss is not None else []
            text = ("📋 לאן חשבון הסריקה עוד לא נכנס\n⏳ ביקש להצטרף ומחכה לאישור · 🔒 פרטי, צריך קישור הזמנה\n\n"
                    + ("\n".join(got) if got else "אין כרגע.") + "\n\nקישורים: ‎/scanlink ואחריו הקישורים.")
            await self.bot._send(chat, text)
            return ""
        if act == "sout":
            await self._show(chat, mid, "⚠️ לנתק את חשבון הסריקה? ההעברה הישירה למחסן תיעצר עד שיחובר חשבון אחר.",
                             [[_b("✅ כן, לנתק", "g2:soutyes"), _b("❌ ביטול", "g2:sno")]])
            return ""
        if act == "sno":
            return "בוטל"
        if act == "soutyes":
            su = self.g2.scan_user
            try:
                if su.configured():
                    await (await su.client()).log_out()             # also removes it from that account's active sessions
            except Exception:  # noqa: BLE001
                pass
            su.clear_session()
            await self._show(chat, mid, "🚪 חשבון הסריקה נותק. לחיבור מחדש: ‎/scanlogin", [])
            return "נותק"
        if act == "f" and len(p) > 2:
            cid = int(p[2])
            self.g2.set_fullscan(cid, cid not in set(self.g2.fullscan_groups()))
            await self.fullscan_screen(chat, mid)
            return "עודכן"
        if act == "fgo":
            n = 0
            for cid in self.g2.fullscan_groups():
                if not self.g2.fullscan_state(cid)["complete"]:
                    self.g2.start_fullscan(uid, cid)
                    n += 1
            return f"התחילו {n} סריקות" if n else "כל הסריקות כבר הושלמו"
        if act == "lv":
            c = self.g2.leave_candidates()
            text = "🚪 קבוצות מתות שהבוט לא תלוי בהן:\n" + ("\n".join(f"• {g['title'] or g['chat_id']}" for g in c[:30]) or "אין.")
            await self.bot._send(chat, text)
            return ""
        if act == "s" and len(p) > 2:
            got = self.searches.get(p[2])
            if not got or got[0] != uid:
                return "החיפוש כבר לא בתוקף"
            await self._show(chat, mid, f"📡 מחפש \"{got[1]}\" בכל הקבוצות…", [])
            try:
                res = await self.g2.search(got[1])
            except Exception as e:  # noqa: BLE001
                from .errors_he import friendly
                await self._show(chat, mid, "❌ " + friendly(str(e), "search all"), [])
                return ""
            self.searches[p[2]] = (uid, got[1], res, time.time())
            if not res:
                await self._show(chat, mid, f"📡 לא נמצא \"{got[1]}\" באף קבוצה.", [])
                return ""
            rows = [[_b(f"➕ {(r['name'] or r['text'])[:34]} · {r['size'] // 2**20}MB", f"g2:a:{p[2]}:{i}")] for i, r in enumerate(res[:10])]
            await self._show(chat, mid, f"📡 נמצאו {len(res)} קבצים. בחרו מה להכניס לקטלוג:", rows)
            return ""
        if act == "a" and len(p) > 3:
            got = self.searches.get(p[2])
            if not got or got[0] != uid or not p[3].isdigit() or int(p[3]) >= len(got[2]):
                return "החיפוש כבר לא בתוקף"
            self.g2.add_found(got[2][int(p[3])])
            await self.hub.movies.build_async()
            return "נוסף לקטלוג ✅"
        return ""
