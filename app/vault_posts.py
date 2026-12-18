"""2.34.0: title posts in the storage group, kept up to date (section 10), the owner's private group (20.6), and groups
of one genre that stay organized the same way (the owner's request).

A post for each title: the poster and the details (Hebrew and original name, year, genres, rating, cast, overview, how
many files, "עודכן"), 🔄 / 🔁 under it, a clickable table of contents as its first reply, and the files as replies:
  series      a separator per season (a sticker "עונה 2", or a text line), each episode a reply to its season's
              separator, so the seasons stay apart even when files arrive out of order;
  collections (TMDB, e.g. Step Up 1-4) one post for the collection with "סרט 1", "סרט 2" ... separators, in order.
🔁 sends the title again in the right order and deletes the old messages. 🔄 refreshes one title (TMDB again, new files,
order when needed). Only the bot's admins can press; others get a short popup.

Targets:
  "v"           the storage group (🎬 / 📺 topics). Never anything restricted (20.6).
  "o"           the owner's private group: restricted titles only (18+ for the allowed, Asian), only the owner and the
                bot are members (checked before every send; with anyone else in it nothing is sent).
  "m<chat id>"  a group that mirrors chosen genres: titles every user may see, organized like the storage group.

Everything goes through one queue: 20 messages a minute to a group (Telegram's limit)."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time

from . import features
from .telegram import TGError

log = logging.getLogger("vault.posts")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_posts(
  tkey TEXT NOT NULL,
  movie_id INTEGER NOT NULL,                 -- a TMDB collection: -collection id
  chat_id INTEGER NOT NULL,
  thread INTEGER NOT NULL DEFAULT 0,
  post_id INTEGER NOT NULL DEFAULT 0,
  toc_id INTEGER NOT NULL DEFAULT 0,
  updated REAL NOT NULL DEFAULT 0,
  sig TEXT NOT NULL DEFAULT '',              -- photo | text
  csig TEXT NOT NULL DEFAULT '',             -- what the post and its table of contents say (no edit when the same)
  PRIMARY KEY(tkey, movie_id)
);
CREATE TABLE IF NOT EXISTS vp_seps(
  tkey TEXT NOT NULL, movie_id INTEGER NOT NULL, label TEXT NOT NULL, msg_id INTEGER NOT NULL,
  PRIMARY KEY(tkey, movie_id, label)
);
CREATE TABLE IF NOT EXISTS vp_files(
  tkey TEXT NOT NULL, source_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, post INTEGER NOT NULL,
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, label TEXT NOT NULL DEFAULT '', added REAL NOT NULL,
  PRIMARY KEY(tkey, source_id)
);
CREATE TABLE IF NOT EXISTS vp_queue(
  tkey TEXT NOT NULL, movie_id INTEGER NOT NULL, prio INTEGER NOT NULL DEFAULT 0, added REAL NOT NULL,
  PRIMARY KEY(tkey, movie_id)
);
CREATE TABLE IF NOT EXISTS genre_mirrors(
  chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '', genres TEXT NOT NULL DEFAULT '[]',
  forum INTEGER NOT NULL DEFAULT 0, topics TEXT NOT NULL DEFAULT '{}', added REAL NOT NULL
);
"""
OWNER_META = "owner_vault"
Q_RANK = {"4K": 8, "2160p": 8, "1440p": 7, "1080p": 6, "1080i": 6, "720p": 5, "576p": 4, "480p": 3, "360p": 2, "240p": 2}
_Q_LOWER = {k.lower(): v for k, v in Q_RANK.items()} | {"uhd": 8, "4k uhd": 8, "fhd": 6, "fullhd": 6, "hd": 5, "sd": 3}


def q_rank(q) -> int:
    """2.36.0: how good a quality is (4K first). Unknown text: above "no quality", below every known one."""
    s = (q or "").strip()
    if not s:
        return 0
    return Q_RANK.get(s) or _Q_LOWER.get(s.lower()) or 1


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def season_label(n: int) -> str:
    return "מיוחדים" if not n else f"עונה {n}"


def link(chat_id: int, thread: int, msg_id: int) -> str:
    cid = str(chat_id)
    cid = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
    return f"https://t.me/c/{cid}/{thread}/{msg_id}" if thread else f"https://t.me/c/{cid}/{msg_id}"


class PostsError(Exception):
    """Safe to show (Hebrew)."""


class TitlePosts:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._last: dict[int, float] = {}
        self._lock: asyncio.Lock | None = None
        self._title_locks: dict[tuple, asyncio.Lock] = {}
        self._kick: asyncio.Task | None = None
        self._members: dict[int, tuple[float, int]] = {}
        self.offers: dict[int, str] = {}

    # ================================================================== targets
    def active(self) -> bool:
        return features.on("vault_posts") and bool(self.targets())

    def owner_group(self) -> dict:
        try:
            return json.loads(self.db.meta_get(OWNER_META, "") or "{}")
        except ValueError:
            return {}

    def mirrors(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM genre_mirrors ORDER BY added"):
            out.append({"chat_id": r["chat_id"], "title": r["title"], "genres": json.loads(r["genres"] or "[]"),
                        "forum": bool(r["forum"]), "topics": json.loads(r["topics"] or "{}")})
        return out

    def targets(self) -> list[dict]:
        out = []
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            out.append({"key": "v", "chat_id": v.chat_id(), "topics": {"movie": v.topic("movies"), "series": v.topic("series")}})
        og = self.owner_group()
        if og.get("chat_id") and features.on("restricted_vault"):
            out.append({"key": "o", "chat_id": int(og["chat_id"]), "topics": og.get("topics") or {}})
        if features.on("genre_mirror"):
            for m in self.mirrors():
                if m["genres"]:
                    out.append({"key": f"m{m['chat_id']}", "chat_id": m["chat_id"], "topics": m["topics"], "genres": m["genres"]})
        return out

    def target(self, tkey: str) -> dict | None:
        return next((t for t in self.targets() if t["key"] == tkey), None)

    def wants(self, t: dict, mid: int) -> bool:
        """Which titles go where. 20.6: restricted titles only to the owner's group; 20.8: never a minor."""
        r = self.db.one("SELECT rflags, hidden FROM movies WHERE id=?", (mid,))
        if not r or r["hidden"]:
            return False
        from .restrict import MINOR
        if r["rflags"] & MINOR:
            return False
        if t["key"] == "v":
            return not r["rflags"]
        if t["key"] == "o":
            return bool(r["rflags"])
        if r["rflags"]:
            return False
        rs = getattr(self.hub, "restrict", None)
        if rs is not None and mid in rs.blocked(0):            # what an ordinary user may not see: not in a group either
            return False
        gs = t.get("genres") or []
        return bool(gs) and bool(self.db.one(f"SELECT 1 FROM movie_genres WHERE movie_id=? AND genre IN ({','.join('?' * len(gs))})",
                                             (mid, *gs)))

    # ================================================================== the queue
    def touch(self, mid: int, prio: int = 0) -> None:
        """A title changed or was asked for: its posts are brought up to date (prio 1 = asked or watched: first)."""
        if not features.on("vault_posts"):
            return
        for t in self.targets():
            if self.wants(t, mid):
                self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES(?,?,?,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                          "SET prio=MAX(prio, excluded.prio)", (t["key"], int(mid), int(prio), time.time()), mark_dirty=False)
        if prio:
            self.kick()

    def touch_many(self, ids) -> None:
        for mid in ids:
            self.touch(mid)

    def touch_built(self, ids) -> None:
        """After a catalog build: titles that have a post somewhere are updated; titles new to the owner's group and to
        genre groups are queued. New titles for the storage group come with the background copy (its daily ceiling)."""
        if not features.on("vault_posts"):
            return
        ids = [int(i) for i in ids]
        posted = set()
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            posted |= {(r["tkey"], r["movie_id"]) for r in self.db.q(
                f"SELECT tkey, movie_id FROM vp_posts WHERE movie_id IN ({','.join('?' * len(part))})", tuple(part))}
        for t in self.targets():
            for mid in ids:
                if (t["key"], mid) in posted or (t["key"] != "v" and self.wants(t, mid)):
                    self.db.x("INSERT OR IGNORE INTO vp_queue(tkey,movie_id,prio,added) VALUES(?,?,0,?)", (t["key"], mid, time.time()),
                              mark_dirty=False)

    def kick(self) -> None:
        """Run the asked-for titles soon (one runner at a time)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._kick is None or self._kick.done():
            self._kick = loop.create_task(self._kick_run())

    async def _kick_run(self) -> None:
        await asyncio.sleep(2)
        try:
            await self.run_queue(limit=20, prio_only=True, bridge=True)
        except Exception as e:  # noqa: BLE001
            log.warning("posts queue: %s", e)

    async def run_queue(self, limit: int = 20, prio_only: bool = False, bridge: bool = False, progress=None) -> dict:
        done = {"titles": 0, "files": 0}
        rows = self.db.q("SELECT * FROM vp_queue" + (" WHERE prio>0" if prio_only else "") + " ORDER BY prio DESC, added LIMIT ?",
                         (limit,))
        for r in rows:
            try:
                n = await self.place_title(r["tkey"], r["movie_id"], bridge=bridge)
            except PostsError as e:
                log.info("posts %s/%s: %s", r["tkey"], r["movie_id"], e)
                n = 0
            self.db.x("DELETE FROM vp_queue WHERE tkey=? AND movie_id=?", (r["tkey"], r["movie_id"]), mark_dirty=False)
            done["titles"] += 1
            done["files"] += n
            if progress:
                progress(f"{done['titles']}/{len(rows)} כותרים · {done['files']} קבצים")
        return done

    # ================================================================== sending (20 a minute to a group)
    async def _pace(self, chat_id: int) -> None:
        from . import vault as V
        if self._lock is None:
            self._lock = asyncio.Lock()
        v = getattr(self.hub, "vault", None)
        if v is not None and v.chat_id() == chat_id:
            await v._pace()                                         # the storage group: one pace with vault.news etc.
            return
        async with self._lock:
            wait = self._last.get(chat_id, 0) + V.SEND_GAP - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last[chat_id] = time.monotonic()

    async def send(self, chat_id: int, method: str, **p) -> dict:
        if method.startswith(("send", "copy")):
            await self._check_owner_only(chat_id)
            await self._pace(chat_id)
        try:
            return await self.hub.tg.call(method, chat_id=chat_id, **p) or {}
        except TGError as e:
            if e.code == 429 and e.retry_after and e.retry_after <= 120:
                await asyncio.sleep(e.retry_after + 1)
                return await self.hub.tg.call(method, chat_id=chat_id, **p) or {}
            raise

    async def _check_owner_only(self, chat_id: int) -> None:
        og = self.owner_group()
        if not og or int(og.get("chat_id") or 0) != chat_id:
            return
        at, n = self._members.get(chat_id, (0, 0))
        if time.time() - at > 600:
            try:
                n = int(await self.hub.tg.call("getChatMemberCount", chat_id=chat_id) or 0)
            except TGError:
                n = 0
            self._members[chat_id] = (time.time(), n)
        if n > 2:
            raise PostsError("בקבוצה הפרטית יש עוד חברים מלבד הבעלים והבוט, ולכן לא נשלח אליה כלום.")

    def thread_for(self, t: dict, kind: str) -> int:
        return int((t.get("topics") or {}).get(kind) or 0)

    # ================================================================== a title
    def _lock_for(self, tkey: str, mid: int) -> asyncio.Lock:
        k = (tkey, mid)
        if k not in self._title_locks:
            self._title_locks[k] = asyncio.Lock()
        return self._title_locks[k]

    def collection_of(self, mid: int) -> dict | None:
        if not features.on("vault_collections"):
            return None
        return self._collections()[0].get(int(mid))

    def _collections(self) -> tuple[dict, dict]:
        """movie id -> its TMDB collection, and collection id -> the movie ids (kept for a minute)."""
        at, by_movie, by_coll = getattr(self, "_coll_cache", (0, {}, {}))
        if time.time() - at < 60:
            return by_movie, by_coll
        by_movie, by_coll = {}, {}
        for r in self.db.q("SELECT e.movie_id, e.data FROM movie_extra e JOIN movies m ON m.id=e.movie_id WHERE m.type='movie' "
                           "AND e.data LIKE '%\"collection\": {%'"):
            try:
                c = json.loads(r["data"]).get("collection")
            except ValueError:
                c = None
            if c and c.get("id"):
                by_movie[r["movie_id"]] = c
                by_coll.setdefault(int(c["id"]), []).append(r["movie_id"])
        self._coll_cache = (time.time(), by_movie, by_coll)
        return by_movie, by_coll

    def members(self, t: dict, pid: int) -> list[dict]:
        """The titles of a post: one title, or every catalog movie of a collection (in release order)."""
        if pid > 0:
            r = self.db.one("SELECT * FROM movies WHERE id=?", (pid,))
            return [dict(r)] if r else []
        ids = self._collections()[1].get(-pid, [])
        if not ids:
            return []
        rows = self.db.q(f"SELECT * FROM movies WHERE id IN ({','.join('?' * len(ids))}) AND hidden=0 ORDER BY year, id", tuple(ids))
        return [dict(r) for r in rows if self.wants(t, r["id"])]

    def sources(self, mids: list[int]) -> list[dict]:
        if not mids:
            return []
        rows = self.db.q(f"SELECT * FROM movie_sources WHERE movie_id IN ({','.join('?' * len(mids))})", tuple(mids))
        out = [dict(r) for r in rows if not ("dead" in r.keys() and r["dead"])]
        order = {m: i for i, m in enumerate(mids)}
        out.sort(key=lambda s: (order.get(s["movie_id"], 0), s["season"], s["episode"], s["part"], -q_rank(s["quality"]), s["id"]))
        return out

    def label_of(self, pid: int, member_index: int, s: dict, kind: str) -> str:
        if pid < 0:
            return f"סרט {member_index + 1}"
        if kind == "series":
            return season_label(s["season"])
        if s["part"]:
            return f"חלק {s['part']}"
        return ""

    async def place_title(self, tkey: str, mid: int, bridge: bool = False) -> int:
        """Bring one title up to date in one target. -> how many files were placed now."""
        t = self.target(tkey)
        if t is None:
            raise PostsError("היעד לא מוגדר")
        if not self.wants(t, mid):
            return 0
        coll = self.collection_of(mid) if tkey != "o" else None
        pid = -int(coll["id"]) if coll else mid
        async with self._lock_for(tkey, pid):
            n = await self._place(t, pid, coll, bridge)
        # 2.36.0 quality_order: a better copy that came later goes up (4K first, then lower): the title is sent again in order
        if n and features.on("quality_order") and self.out_of_order(tkey, pid):
            try:
                await self.reorder(tkey, pid)
            except TGError as e:
                log.info("reorder after place %s: %s", pid, e)
        return n

    async def _place(self, t: dict, pid: int, coll: dict | None, bridge: bool) -> int:
        tkey, chat = t["key"], t["chat_id"]
        mem = self.members(t, pid)
        if not mem:
            return 0
        kind = "series" if mem[0]["type"] == "series" else "movie"
        thread = self.thread_for(t, kind)
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        placed = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
        todo = [s for s in self.sources([m["id"] for m in mem]) if s["id"] not in placed]
        if tkey != "v":
            in_v = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}
        else:
            in_v = set()
        can = [s for s in todo if s["file_row"] or s["id"] in in_v or (bridge and s["src"] == "grp")]
        if not post and not can:                       # no post until a file can go under it
            return 0
        if not post:
            post = await self._new_post(t, pid, mem, coll, thread)
        n = 0
        stickers = getattr(self.hub, "stickers", None)
        for s in todo:
            mi = next((i for i, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
            label = self.label_of(pid, mi, s, kind)
            parent = post["post_id"]
            if label:
                parent = await self._separator(t, pid, label, post, thread, stickers)
            try:
                mid = await self._copy_file(t, s, parent, thread, bridge, mem[mi])
            except PostsError as e:
                log.info("place %s: %s", s["id"], e)
                continue
            if not mid:
                continue
            self.db.x("INSERT OR REPLACE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES(?,?,?,?,?,?,?,?)",
                      (tkey, s["id"], s["movie_id"], pid, chat, mid, label, time.time()), mark_dirty=False)
            if tkey == "v":                                          # the stream reads it from here (2.33.0)
                v = self.hub.vault
                v._record("series" if kind == "series" else "movies", chat, mid, s["name"], s["size"], f"src:{s['id']}")
            n += 1
        if n or not post["toc_id"]:
            await self._update_post(t, pid, mem, coll, thread)
        return n

    async def _new_post(self, t: dict, pid: int, mem: list[dict], coll: dict | None, thread: int) -> dict:
        tkey, chat = t["key"], t["chat_id"]
        cap, photo = self.caption(pid, mem, coll, 0)
        kb = self.keyboard(tkey, pid)
        p = {"parse_mode": "HTML", "reply_markup": kb, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        m = None
        if photo:
            try:
                m = await self.send(chat, "sendPhoto", photo=photo, caption=cap, **p)
            except TGError as e:                                    # a picture Telegram can't fetch: text only
                log.info("post photo: %s", e)
        if not m:
            m = await self.send(chat, "sendMessage", text=cap, disable_web_page_preview=True, **p)
        post_id = int(m.get("message_id") or 0)
        if not post_id:
            raise PostsError("טלגרם לא החזירה מספר הודעה")
        self.db.x("INSERT OR REPLACE INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated,sig) VALUES(?,?,?,?,?,0,?,?)",
                  (tkey, pid, chat, thread, post_id, time.time(), "photo" if photo and m.get("photo") is not None else "text"),
                  mark_dirty=False)
        return self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))

    async def _separator(self, t: dict, pid: int, label: str, post, thread: int, stickers) -> int:
        tkey, chat = t["key"], t["chat_id"]
        r = self.db.one("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=? AND label=?", (tkey, pid, label))
        if r:
            return r["msg_id"]
        p = {"reply_parameters": {"message_id": post["post_id"], "allow_sending_without_reply": True}, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        sid = ""
        if stickers is not None and features.on("separator_stickers"):
            ids = await stickers.ensure()
            sid = ids.get(label, "")
        m = None
        if sid:
            try:
                m = await self.send(chat, "sendSticker", sticker=sid, **p)
            except TGError as e:
                log.info("separator sticker: %s", e)
        if not m:
            m = await self.send(chat, "sendMessage", text=f"━━━━  {label}  ━━━━", **p)
        mid = int(m.get("message_id") or 0)
        self.db.x("INSERT OR REPLACE INTO vp_seps(tkey,movie_id,label,msg_id) VALUES(?,?,?,?)", (tkey, pid, label, mid), mark_dirty=False)
        return mid

    def file_caption(self, s: dict, m: dict) -> str:
        bits = []
        if s["episode"]:
            bits.append(f"S{s['season']:02d}E{s['episode']:02d}")
        elif s["part"]:
            bits.append(f"חלק {s['part']}")
        if s["quality"]:
            bits.append(s["quality"])
        head = m["title"] + (f" ({m['year']})" if m["year"] else "")
        return (head + ("\n" + " · ".join(bits) if bits else "") + f"\n{s['name']}")[:1000]

    async def _copy_file(self, t: dict, s: dict, parent: int, thread: int, bridge: bool, m: dict) -> int:
        """A copy of the file under its parent. The bot needs a copy it can see: its own library / an earlier copy;
        otherwise the account bridges it (only when allowed: in the background, slowly, under the governor)."""
        chat = t["chat_id"]
        src = None
        if t["key"] != "v":                                          # another group: copy from the storage group first
            r = self.db.one("SELECT chat_id, msg_id FROM vp_files WHERE tkey='v' AND source_id=?", (s["id"],))
            if r:
                src = (r["chat_id"], r["msg_id"])
        row = None
        if src is None:
            file_row = s["file_row"]
            if not file_row and bridge and s["src"] == "grp":
                try:
                    file_row = await self.hub.movies.bridge_row(s)
                except Exception as e:  # noqa: BLE001 - this file waits for the next round
                    raise PostsError(str(e)) from e
            if not file_row:
                return 0
            row = self.db.one("SELECT * FROM files WHERE id=?", (file_row,))
            if not row:
                return 0
            src = (row["chat_id"], row["message_id"])
        p = {"reply_parameters": {"message_id": parent, "allow_sending_without_reply": True}, "disable_notification": True,
             "caption": self.file_caption(s, m)}
        if thread:
            p["message_thread_id"] = thread
        try:
            r = await self.send(chat, "copyMessage", from_chat_id=src[0], message_id=src[1], **p)
        except TGError as e:
            if row is None or e.code == 429:
                raise PostsError(str(e)) from e
            method, field = {"video": ("sendVideo", "video"), "audio": ("sendAudio", "audio")}.get(row["kind"], ("sendDocument", "document"))
            r = await self.send(chat, method, **{field: row["file_id"]}, **p)
        return int((r or {}).get("message_id") or 0)

    # ================================================================== the post's text, buttons and table of contents
    def keyboard(self, tkey: str, pid: int) -> dict:
        return {"inline_keyboard": [[{"text": "🔄", "callback_data": f"vp:r:{tkey}:{pid}"},
                                     {"text": "🔁 סידור מחדש", "callback_data": f"vp:o:{tkey}:{pid}"}]]}

    def caption(self, pid: int, mem: list[dict], coll: dict | None, n_files: int) -> tuple[str, str]:
        from .movies import genres as G
        from .movies.tmdb import img
        m = mem[0]
        if pid < 0:
            years = [x["year"] for x in mem if x["year"]]
            head = f"🎞 <b>{esc(coll['name'] if coll else m['title'])}</b>" + (f" ({min(years)}–{max(years)})" if years else "")
            lines = [head, " · ".join(esc(x["title"]) for x in mem)[:300]]
        else:
            icon = "📺" if m["type"] == "series" else "🎬"
            lines = [f"{icon} <b>{esc(m['title'])}</b>" + (f" ({m['year']})" if m["year"] else "")]
            orig = m["title_en"] if m["title_en"] and m["title_en"] != m["title"] else ""
            if orig:
                lines.append(esc(orig))
            gs = [G.name(r["genre"]) for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (m["id"],))]
            gs = [g for g in gs if g and g != "18+"][:4]
            meta = " · ".join(x for x in ((f"⭐ {m['rating']:.1f}" if m["rating"] else ""), ", ".join(gs)) if x)
            if meta:
                lines.append(meta)
            ex = self.hub.movies.personal.extra_cached(m["id"]) or {}
            cast = [c["name"] for c in (ex.get("cast") or [])[:5]]
            if cast:
                lines.append("🎭 " + esc(", ".join(cast)))
            if m["overview"]:
                lines.append("")
                lines.append(esc(m["overview"][:420] + ("…" if len(m["overview"]) > 420 else "")))
        n = n_files or self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE movie_id IN (%s)" % ",".join("?" * len(mem)),
                                   tuple(x["id"] for x in mem))["c"]
        lines += ["", f"📦 {n} קבצים · עודכן: {time.strftime('%d/%m/%Y %H:%M')}"]
        text = "\n".join(lines)
        if len(text) > 1000:
            text = text[:990] + "…"
        poster = next((x["poster"] for x in mem if x["poster"]), "")
        return text, img(poster, "w500") if poster else ""

    def toc(self, t: dict, pid: int, mem: list[dict]) -> str:
        chat, tkey = t["chat_id"], t["key"]
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        thread = post["thread"] if post else 0
        rows = self.db.q("SELECT f.*, s.season, s.episode, s.part, s.quality, s.size FROM vp_files f "
                         "JOIN movie_sources s ON s.id=f.source_id WHERE f.tkey=? AND f.post=?", (tkey, pid))
        seps = {r["label"]: r["msg_id"] for r in self.db.q("SELECT label, msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))}
        order = {m["id"]: i for i, m in enumerate(mem)}
        rows = sorted(rows, key=lambda r: (order.get(r["movie_id"], 0), r["season"], r["episode"], r["part"],
                                           -q_rank(r["quality"])))
        lines = [f"📑 <b>תוכן עניינים</b> · {len(rows)} קבצים"]
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(r["label"], []).append(r)
        for label, items in groups.items():
            links = []
            for r in items:
                if r["episode"]:
                    txt = f"פ{r['episode']}" + (f" {r['quality']}" if r["quality"] and len(items) > 1 and
                                                 sum(1 for x in items if x["episode"] == r["episode"]) > 1 else "")
                else:
                    txt = (r["quality"] or "קובץ") + (f" · {_hsize(r['size'])}" if r["size"] else "")
                links.append(f'<a href="{link(chat, thread, r["msg_id"])}">{esc(txt)}</a>')
            if label:
                head = f'<a href="{link(chat, thread, seps[label])}">{esc(label)}</a>' if label in seps else esc(label)
                if pid < 0:
                    mi = int(label.split()[-1]) - 1 if label.split()[-1].isdigit() else 0
                    if 0 <= mi < len(mem):
                        head += " · " + esc(mem[mi]["title"])
                lines.append(f"\n<b>{head}</b>")
            lines.append(" · ".join(links))
        text = "\n".join(lines)
        if len(text) > 3900:                                   # (the text limit; the links themselves don't count)
            text = text[:3880].rsplit("\n", 1)[0] + "\n…"
        return text

    async def _update_post(self, t: dict, pid: int, mem: list[dict], coll: dict | None, thread: int, force: bool = True) -> bool:
        """-> False when nothing changed (no edit was sent)."""
        import hashlib
        tkey, chat = t["key"], t["chat_id"]
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        if not post:
            return False
        n = self.db.one("SELECT COUNT(*) c FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))["c"]
        cap, _photo = self.caption(pid, mem, coll, n)
        text = self.toc(t, pid, mem)
        csig = hashlib.sha1((cap.rsplit("עודכן:", 1)[0] + text).encode()).hexdigest()[:16]
        if not force and post["toc_id"] and post["csig"] == csig:
            return False
        kb = self.keyboard(tkey, pid)
        await self._pace(chat)
        try:
            if post["sig"] == "photo":
                await self.hub.tg.call("editMessageCaption", chat_id=chat, message_id=post["post_id"], caption=cap, parse_mode="HTML",
                                       reply_markup=kb)
            else:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=post["post_id"], text=cap, parse_mode="HTML",
                                       reply_markup=kb, disable_web_page_preview=True)
        except TGError as e:
            if "not modified" not in (e.description or ""):
                log.info("post edit: %s", e)
        toc_id = post["toc_id"]
        if toc_id:
            await self._pace(chat)
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=toc_id, text=text, parse_mode="HTML",
                                       disable_web_page_preview=True)
            except TGError as e:
                if "not modified" not in (e.description or ""):
                    toc_id = 0
        if not toc_id:
            p = {"reply_parameters": {"message_id": post["post_id"], "allow_sending_without_reply": True},
                 "parse_mode": "HTML", "disable_web_page_preview": True, "disable_notification": True}
            if thread:
                p["message_thread_id"] = thread
            m = await self.send(chat, "sendMessage", text=text, **p)
            toc_id = int(m.get("message_id") or 0)
        self.db.x("UPDATE vp_posts SET toc_id=?, updated=?, csig=? WHERE tkey=? AND movie_id=?", (toc_id, time.time(), csig, tkey, pid),
                  mark_dirty=False)
        return True

    # ================================================================== 🔄 and 🔁
    async def refresh_title(self, tkey: str, pid: int) -> dict:
        t = self.target(tkey)
        if t is None:
            raise PostsError("היעד לא מוגדר")
        ids = [pid] if pid > 0 else [m["id"] for m in self.members(t, pid)]
        for mid in ids:
            try:
                tm = self.hub.movies.tmdb()
                if tm is not None:
                    await self.hub.movies.personal.extra(mid, force=True)
            except Exception as e:  # noqa: BLE001
                log.info("refresh tmdb %s: %s", mid, e)
        added = 0
        for mid in ids:
            added += await self.place_title(tkey, mid, bridge=True)
        reordered = False
        if self.out_of_order(tkey, pid):
            await self.reorder(tkey, pid)
            reordered = True
        else:
            mem = self.members(t, pid)
            if mem:
                coll = self.collection_of(mem[0]["id"]) if pid < 0 else None
                await self._update_post(t, pid, mem, coll, self.thread_for(t, "series" if mem[0]["type"] == "series" else "movie"))
        return {"added": added, "reordered": reordered}

    def out_of_order(self, tkey: str, pid: int) -> bool:
        """True when the files in the group are not in order: by movie / season / episode / part, and inside each of
        them the best quality first (4K, then lower). Two copies of the same quality never count as out of order."""
        t = self.target(tkey)
        mem = self.members(t, pid) if t else []
        srcs = {s["id"]: s for s in self.sources([m["id"] for m in mem])}
        order = {m["id"]: i for i, m in enumerate(mem)}
        have = [r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey=? AND post=? ORDER BY msg_id", (tkey, pid))]
        keys = [(order.get(s["movie_id"], 0), s["season"], s["episode"], s["part"], -q_rank(s["quality"]))
                for s in (srcs.get(x) for x in have) if s is not None]
        return any(a > b for a, b in zip(keys, keys[1:]))

    async def reorder(self, tkey: str, pid: int) -> dict:
        """🔁: the title is sent again in the right order (copied from the group itself), then the old messages go."""
        t = self.target(tkey)
        if t is None:
            raise PostsError("היעד לא מוגדר")
        async with self._lock_for(tkey, pid):
            chat = t["chat_id"]
            post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
            if not post:
                return {"moved": 0}
            old_files = {r["source_id"]: r for r in self.db.q("SELECT * FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
            old_msgs = [post["post_id"], post["toc_id"]] + [r["msg_id"] for r in self.db.q(
                "SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))] + [r["msg_id"] for r in old_files.values()]
            self.db.x("DELETE FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
            self.db.x("DELETE FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
            self.db.x("DELETE FROM vp_files WHERE tkey=? AND post=?", (tkey, pid), mark_dirty=False)
            mem = self.members(t, pid)
            kind = "series" if mem and mem[0]["type"] == "series" else "movie"
            thread = self.thread_for(t, kind)
            coll = self.collection_of(mem[0]["id"]) if mem and pid < 0 else None
            newpost = await self._new_post(t, pid, mem, coll, thread)
            stickers = getattr(self.hub, "stickers", None)
            moved = 0
            for s in self.sources([m["id"] for m in mem]):
                old = old_files.get(s["id"])
                if not old:
                    continue
                mi = next((i for i, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
                label = self.label_of(pid, mi, s, kind)
                parent = await self._separator(t, pid, label, newpost, thread, stickers) if label else newpost["post_id"]
                p = {"reply_parameters": {"message_id": parent, "allow_sending_without_reply": True}, "disable_notification": True}
                if thread:
                    p["message_thread_id"] = thread
                try:
                    r = await self.send(chat, "copyMessage", from_chat_id=chat, message_id=old["msg_id"], **p)
                except TGError as e:
                    log.info("reorder copy: %s", e)
                    continue
                mid = int(r.get("message_id") or 0)
                self.db.x("INSERT OR REPLACE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES(?,?,?,?,?,?,?,?)",
                          (tkey, s["id"], s["movie_id"], pid, chat, mid, label, time.time()), mark_dirty=False)
                if tkey == "v":
                    self.db.x("UPDATE vault_files SET msg_id=? WHERE ref=? AND msg_id=?", (mid, f"src:{s['id']}", old["msg_id"]),
                              mark_dirty=False)
                moved += 1
            await self._update_post(t, pid, mem, coll, thread)
            for i in range(0, len(old_msgs), 100):
                part = [m for m in old_msgs[i:i + 100] if m]
                if not part:
                    continue
                try:
                    await self.hub.tg.call("deleteMessages", chat_id=chat, message_ids=part)
                except TGError as e:
                    log.info("reorder delete: %s", e)
            return {"moved": moved}

    # ================================================================== 2.36.0: posts already out of quality order
    SWEEP_META = "vp:qsort_done"

    def _unsorted(self, limit: int) -> list[tuple[str, int]]:
        """Posts whose files are not in order (4K first). Runs in a thread: it reads every post."""
        out = []
        for t in self.targets():
            for r in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=? ORDER BY updated", (t["key"],)):
                try:
                    if self.out_of_order(t["key"], r["movie_id"]):
                        out.append((t["key"], r["movie_id"]))
                except Exception as e:  # noqa: BLE001 - one bad title never stops the sweep
                    log.info("unsorted check %s: %s", r["movie_id"], e)
                if len(out) >= limit:
                    return out
        return out

    async def quality_sweep(self, per_round: int = 5) -> int:
        """Puts in order a few posts that were placed before 2.36.0 (or got a better copy later). -> how many."""
        if not features.on("quality_order") or self.db.meta_get(self.SWEEP_META, "") == "1":
            return 0
        todo = await asyncio.to_thread(self._unsorted, per_round)
        if not todo:
            self.db.meta_set(self.SWEEP_META, "1")
            return 0
        n = 0
        for tkey, pid in todo:
            if self._lock_for(tkey, pid).locked():
                continue
            try:
                await self.reorder(tkey, pid)
                n += 1
            except Exception as e:  # noqa: BLE001
                log.info("quality sweep %s: %s", pid, e)
        return n

    async def refresh_all(self, progress=None) -> int:
        """🔄 of the whole storage (vault_refresh step 3): new files into their posts, every post and table of contents."""
        n = 0
        for t in self.targets():
            if t["key"] != "v" and not t["key"].startswith(("o", "m")):
                continue
            want = self._wanted_titles(t)
            have = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=?", (t["key"],))}
            for i, mid in enumerate(want):
                if progress and i % 20 == 0:
                    progress(f"{t['key']}: {i}/{len(want)} כותרים")
                try:
                    placed = await self.place_title(t["key"], mid, bridge=False)
                except PostsError as e:
                    log.info("refresh_all: %s", e)
                    continue
                if placed:
                    n += 1
                elif mid in have and features.on("quality_order") and self.out_of_order(t["key"], mid):
                    try:
                        await self.reorder(t["key"], mid)          # 2.36.0: 4K first, then lower
                        n += 1
                    except TGError as e:
                        log.info("refresh_all reorder %s: %s", mid, e)
                elif mid in have:
                    mem = self.members(t, mid)
                    if mem and await self._update_post(t, mid, mem, None, self.thread_for(
                            t, "series" if mem[0]["type"] == "series" else "movie"), force=False):
                        n += 1
        return n

    def _wanted_titles(self, t: dict) -> list[int]:
        """The titles that already have at least one file the bot can copy (or that already have a post)."""
        rows = self.db.q("SELECT DISTINCT m.id FROM movies m JOIN movie_sources s ON s.movie_id=m.id "
                         "WHERE m.hidden=0 AND (s.file_row>0 OR m.id IN (SELECT movie_id FROM vp_posts WHERE tkey=?)) "
                         "ORDER BY m.send_count DESC, m.added DESC", (t["key"],))
        return [r["id"] for r in rows if self.wants(t, r["id"])]

    # ================================================================== callbacks (vp: / vr:)
    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        p = data.split(":")
        if not self.hub.is_admin(uid):
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט יכולים ללחוץ כאן.")
        if p[0] == "vp" and len(p) == 4:
            act, tkey, pid = p[1], p[2], int(p[3])
            if tkey == "o" and not self.hub.restrict.is_owner(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            busy = self._lock_for(tkey, pid).locked()
            if busy:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הכותר מתעדכן כבר עכשיו.")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔄 מרענן…" if act == "r" else "🔁 מסדר מחדש…")

            async def go():
                try:
                    r = await (self.refresh_title(tkey, pid) if act == "r" else self.reorder(tkey, pid))
                    log.info("title %s %s: %s", act, pid, r)
                except Exception as e:  # noqa: BLE001
                    from .errors_he import friendly
                    v = getattr(self.hub, "vault", None)
                    if v is not None and tkey == "v":
                        await v.news("⚠️ הרענון של כותר נכשל: " + friendly(str(e), "vault"))
            asyncio.get_running_loop().create_task(go())
            return
        if p[0] == "vr":
            return await self._role_callback(uid, chat, p, cb_id, msg_id)
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)

    # ================================================================== the owner's group and genre groups
    async def on_my_chat_member(self, upd: dict) -> bool:
        """The bot became an admin of a group: the owner can make it the private group for restricted content, and an
        admin can make it a group of chosen genres. True when handled here (the storage group offer comes after)."""
        chat = upd.get("chat") or {}
        if chat.get("type") not in ("group", "supergroup"):
            return False
        who = (upd.get("from") or {}).get("id")
        new = upd.get("new_chat_member") or {}
        cid, title = chat.get("id"), chat.get("title", "") or "קבוצה"
        if new.get("status") in ("left", "kicked"):
            if int(self.owner_group().get("chat_id") or 0) == cid:
                self.db.meta_set(OWNER_META, "{}")
            self.db.x("DELETE FROM genre_mirrors WHERE chat_id=?", (cid,))
            return False                                    # (the storage group handles its own leave too)
        if new.get("status") != "administrator" or not who or not self.hub.is_admin(who):
            return False
        rows = []
        if features.on("restricted_vault") and self.hub.restrict.is_owner(who):
            rows.append([{"text": "🔒 הקבוצה הפרטית לתוכן מוגבל", "callback_data": f"vr:o:{cid}"}])
        if features.on("genre_mirror"):
            rows.append([{"text": "🎭 קבוצה של ז'אנרים נבחרים", "callback_data": f"vr:m:{cid}"}])
        if not rows:
            return False
        v = getattr(self.hub, "vault", None)
        if chat.get("is_forum") and v is not None and v.enabled():
            rows.insert(0, [{"text": "📦 קבוצת המחסן", "callback_data": f"vt:yes:{cid}"}])
            v.offers[cid] = title
        rows.append([{"text": "❌ אף אחד מאלה", "callback_data": f"vr:no:{cid}"}])
        self.offers[cid] = title
        await self.hub.tg.send_message(who, f"הוספת אותי כמנהל בקבוצה «{title}». מה היא תהיה?",
                                       reply_markup={"inline_keyboard": rows})
        return True

    async def _role_callback(self, uid: int, chat: int, p: list, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        act = p[1] if len(p) > 1 else ""
        cid = int(p[2]) if len(p) > 2 and p[2].lstrip("-").isdigit() else 0
        if act == "no":
            self.offers.pop(cid, None)
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="בסדר, לא נגעתי בקבוצה.")
        if act == "o":
            if not self.hub.restrict.is_owner(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            try:
                r = await self.set_owner_group(cid, self.offers.pop(cid, "") or "קבוצה פרטית")
            except PostsError as e:
                return await tg.send_message(chat, f"❌ {e}")
            return await tg.send_message(chat, f"🔒 «{r['title']}» היא עכשיו הקבוצה הפרטית לתוכן מוגבל. רק את/ה והבוט "
                                               "חברים בה; אם יצטרף מישהו אחר, הבוט יפסיק לשלוח אליה.")
        if act == "m":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            await self.add_mirror(cid, self.offers.pop(cid, "") or "קבוצה")
            return await self.mirror_screen(chat, cid)
        if act == "g" and len(p) > 3:                       # vr:g:<chat>:<genre>
            gid = int(p[3])
            m = next((x for x in self.mirrors() if x["chat_id"] == cid), None)
            if not m:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הקבוצה לא נמצאה")
            gs = set(m["genres"])
            gs = gs - {gid} if gid in gs else gs | {gid}
            self.set_mirror_genres(cid, sorted(gs))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="✅")
            return await self.mirror_screen(chat, cid, edit=msg_id)
        if act == "x":
            self.db.x("DELETE FROM genre_mirrors WHERE chat_id=?", (cid,))
            self.db.x("DELETE FROM vp_queue WHERE tkey=?", (f"m{cid}",))
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הקבוצה כבר לא מתעדכנת.")
        if act == "s":                                       # fill it now
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="ממלא את הקבוצה ברקע…")
            n = self.fill_mirror(cid)
            return await tg.send_message(chat, f"🎭 {n} כותרים בתור לקבוצה. הם נשלחים בקצב של טלגרם (20 הודעות בדקה).")
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)

    async def set_owner_group(self, cid: int, title: str) -> dict:
        try:
            n = int(await self.hub.tg.call("getChatMemberCount", chat_id=cid) or 0)
        except TGError:
            n = 0
        if n > 2:
            raise PostsError(f"בקבוצה יש {n} חברים. בקבוצה הפרטית צריכים להיות רק את/ה והבוט: הוציאו את השאר ונסו שוב.")
        info = {"chat_id": int(cid), "title": title, "since": time.time(), "topics": {}}
        self.db.meta_set(OWNER_META, json.dumps(info, ensure_ascii=False))
        self._members[int(cid)] = (time.time(), n or 2)
        for mid in [r["id"] for r in self.db.q("SELECT id FROM movies WHERE rflags!=0 AND hidden=0")]:
            self.touch(mid)
        return info

    async def add_mirror(self, cid: int, title: str) -> None:
        forum = 0
        topics: dict = {}
        try:
            ch = await self.hub.tg.call("getChat", chat_id=cid) or {}
            forum = 1 if ch.get("is_forum") else 0
        except TGError:
            pass
        if forum:
            for kind, name, color in (("movie", "🎬 סרטים", 0xFF93B2), ("series", "📺 סדרות", 0xCB86DB)):
                try:
                    r = await self.hub.tg.call("createForumTopic", chat_id=cid, name=name, icon_color=color)
                    topics[kind] = int(r["message_thread_id"])
                except (TGError, KeyError, TypeError) as e:
                    log.info("mirror topic: %s", e)
        self.db.x("INSERT OR REPLACE INTO genre_mirrors(chat_id,title,genres,forum,topics,added) VALUES(?,?,COALESCE("
                  "(SELECT genres FROM genre_mirrors WHERE chat_id=?),'[]'),?,?,?)",
                  (cid, title[:80], cid, forum, json.dumps(topics), time.time()))

    def set_mirror_genres(self, cid: int, genres: list[int]) -> None:
        self.db.x("UPDATE genre_mirrors SET genres=? WHERE chat_id=?", (json.dumps([int(g) for g in genres][:12]), cid))

    def fill_mirror(self, cid: int) -> int:
        t = self.target(f"m{cid}")
        if t is None:
            return 0
        n = 0
        for mid in self._wanted_titles(t):
            self.db.x("INSERT OR IGNORE INTO vp_queue(tkey,movie_id,prio,added) VALUES(?,?,0,?)", (t["key"], mid, time.time()),
                      mark_dirty=False)
            n += 1
        return n

    async def mirror_screen(self, chat: int, cid: int, edit=None) -> None:
        from .movies import genres as G
        m = next((x for x in self.mirrors() if x["chat_id"] == cid), None)
        if not m:
            return
        counts = {g["id"]: g["count"] for g in self.hub.movies.genre_counts()}
        hidden = self.hub.restrict.hidden_genres(0)
        gids = [g for g in G.ORDER + sorted(G.CUSTOM) if g not in hidden and g != G.ADULT_ID and counts.get(g)]
        chosen = set(m["genres"])
        rows, row = [], []
        for g in gids[:30]:
            row.append({"text": ("✅ " if g in chosen else "") + G.name(g), "callback_data": f"vr:g:{cid}:{g}"})
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": "▶️ למלא עכשיו", "callback_data": f"vr:s:{cid}"}, {"text": "🗑 להפסיק", "callback_data": f"vr:x:{cid}"}])
        names = ", ".join(G.name(g) for g in m["genres"] if G.name(g)) or "עוד לא נבחרו"
        text = (f"🎭 «{m['title']}»: קבוצה של ז'אנרים נבחרים\nז'אנרים: {names}\n\nכל כותר מהז'אנרים האלה נשלח לקבוצה עם פוסט, "
                "תוכן עניינים ומפרידי עונות, ומתעדכן לבד כמו קבוצת המחסן. תוכן מוגבל לא נשלח אליה.")
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text,
                                       reply_markup={"inline_keyboard": rows})
                return
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return
        await self.hub.tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})


def _hsize(n: int) -> str:
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.1f}{u}" if u == "GB" else f"{int(n)}{u}"
        n /= 1024
    return ""
