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

Everything goes through one queue: 20 messages a minute to a group (Telegram's limit).

2.40.3 posts_flat (app/vp_layout.py): no replies any more - a post per season (a series), the files after it in order,
the table of contents inside the post; posts made before are rebuilt that way in the background (app/vault_relayout.py).
The replies layout above stays for when the switch is off."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import sqlite3
import time

from . import features
from . import vp_format as F
from .telegram import TGError
from .vp_layout import LAYOUT_FLAT, LayoutMixin
from .vp_stream import StreamMixin

log = logging.getLogger("vault.posts")
DONE_RULES = "2.51.2"           # the rules a post is built by; raise it when they change, and every post is built again

# 2.40.6: a "title" with more files than this is thousands of badly named files that were read as one name (one real
# catalog had a "movie" with 404,835 files). It is not sent to the storage, and the admin is told its name.
HUGE = {"movie": 2000, "series": 50000}
COLL_TTL = 60                     # the collections: refreshed in the background after this...
COLL_OLD = 900                    # ...and never older than this
INLINE = 200                      # a title with more files than this is worked out in a thread

SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_done(                -- 2.51.0: posts built the current way (order + original captions)
  tkey TEXT NOT NULL, movie_id INTEGER NOT NULL, at REAL NOT NULL DEFAULT 0, PRIMARY KEY(tkey, movie_id)
) WITHOUT ROWID;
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
-- 2.40.6: every title asks for the files of its own post; without these each question read the whole table
CREATE INDEX IF NOT EXISTS idx_vpf_post ON vp_files(tkey, post);
CREATE INDEX IF NOT EXISTS idx_vpf_msg ON vp_files(chat_id, msg_id);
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


def _one_message(e) -> bool:
    """2.45.0: an error about this one message (deleted, never there), not about the bot being in the chat."""
    d = str(getattr(e, "description", "") or e).lower()
    return any(k in d for k in ("message to copy not found", "message_id_invalid", "message not found", "message can't be copied"))


class PostsError(Exception):
    """Safe to show (Hebrew)."""


class TitlePosts(StreamMixin, LayoutMixin):
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(genre_mirrors)")}
            for col, ddl in (("ctype", "TEXT NOT NULL DEFAULT 'group'"),     # 2.39.0 (ד): group | channel
                             ("mode", "TEXT NOT NULL DEFAULT 'all'")):       # index | all
                if col not in have:
                    self.db.conn.execute(f"ALTER TABLE genre_mirrors ADD COLUMN {col} {ddl}")
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(vp_queue)")}
            if "pos" not in have:                                         # 2.39.0 (ה): the order of "send everything"
                self.db.conn.execute("ALTER TABLE vp_queue ADD COLUMN pos INTEGER NOT NULL DEFAULT 0")
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(vp_done)")}
            if "ver" not in have:                                         # 2.51.2: built by which rules
                self.db.conn.execute("ALTER TABLE vp_done ADD COLUMN ver TEXT NOT NULL DEFAULT ''")
            # 2.51.2: a post built by older rules is built again by "🧱 לסדר מחדש" (only by the current ones it is skipped)
            self.db.conn.execute("DELETE FROM vp_done WHERE ver!=?", (DONE_RULES,))
            self.db.conn.commit()
        self._coll_lock: asyncio.Lock | None = None
        self._stream_schema()
        self._layout_schema()                                   # 2.40.3: a post per season, no replies
        self.banners = F.Banners(hub)
        from .movies.fastpool import TokenBucket
        self.global_bucket = TokenBucket(30.0, burst=30)          # about 30 messages a second for the whole bot
        self._last: dict[int, float] = {}
        self._lock: asyncio.Lock | None = None
        self._chat_locks: dict[int, asyncio.Lock] = {}          # 2.40.0: each chat its own pace (no global wait)
        self.bridged = 0                                          # 2.40.2: files the personal account sent to the bot
        self.bridge_cap: int | None = None                        # the background's daily room for those (None: no cap)
        self._gaps: dict[int, float] = {}                         # 2.40.0: a measured pace for a chat after a 429
        self._quiet: dict[int, int] = {}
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
            keys = r.keys()
            out.append({"chat_id": r["chat_id"], "title": r["title"], "genres": json.loads(r["genres"] or "[]"),
                        "forum": bool(r["forum"]), "topics": json.loads(r["topics"] or "{}"),
                        "ctype": r["ctype"] if "ctype" in keys else "group", "mode": r["mode"] if "mode" in keys else "all"})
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
            ad0 = getattr(self.hub, "adult", None)
            av0 = ad0.vault() if ad0 is not None and features.on("adult_module") else None
            adult_chat = int(av0["chat_id"]) if av0 else 0
            for m in self.mirrors():
                if adult_chat and int(m["chat_id"]) == adult_chat and features.on("no_general_topic"):
                    continue                                   # 2.51.4: the adult group is for adult titles only
                if m.get("ctype") == "channel" and m.get("mode") == "index":
                    continue                                  # (ד) an index channel is kept by editing, see genre_channel
                if m["genres"]:
                    out.append({"key": f"m{m['chat_id']}", "chat_id": m["chat_id"], "topics": m["topics"], "genres": m["genres"],
                                "ctype": m.get("ctype", "group"), "mode": m.get("mode", "all"),
                                "layout": "stream" if m.get("ctype") == "channel" else "group"})
        ad = getattr(self.hub, "adult", None)                 # 2.39.0 (ט.6): the adult vault, the one place for adult titles
        av = ad.vault() if ad is not None and features.on("adult_module") else None
        if av:
            out.append({"key": "a", "chat_id": int(av["chat_id"]), "topics": av["topics"],
                        "layout": "stream" if av["chat_type"] == "channel" else "group", "ctype": av["chat_type"]})
        st = self.store_channel()                              # 2.39.0 (ח): smart posts in the storage channel (by hand)
        if st:
            out.append({"key": "c", "chat_id": int(st["id"]), "topics": {}, "layout": "stream", "ctype": "channel"})
        for t in out:
            t.setdefault("layout", "group")
        return out

    def store_channel(self) -> dict | None:
        if not features.on("vault_posts_channel") or self.db.meta_get("vp:store_channel", "") != "1":
            return None
        mv = getattr(self.hub, "movies", None)
        return mv.store() if mv is not None else None

    def target(self, tkey: str) -> dict | None:
        return next((t for t in self.targets() if t["key"] == tkey), None)

    def _still_missing(self, tkey: str, mid: int) -> bool:
        """A file of this title from a source group that is not yet in this place (and is not a twin / a sample)."""
        twins = ("AND NOT EXISTS (SELECT 1 FROM vp_twins w WHERE w.tkey=? AND w.source_id=s.id) "
                 if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vp_twins'") else "")
        samples = ("AND NOT EXISTS (SELECT 1 FROM sample_sources x WHERE x.source_id=s.id) "
                   if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sample_sources'") else "")
        args = (int(mid), tkey) + ((tkey,) if twins else ())
        return bool(self.db.one("SELECT 1 FROM movie_sources s WHERE s.movie_id=? AND NOT EXISTS (SELECT 1 FROM vp_files f "
                                "WHERE f.tkey=? AND f.source_id=s.id) " + twins + samples + "LIMIT 1", args))

    def mark_done(self, tkey: str, pid: int) -> None:
        """2.51.0: this post is built the current way (in order, original captions): a full rebuild skips it."""
        if features.on("orig_captions"):
            self.db.x("INSERT OR REPLACE INTO vp_done(tkey, movie_id, at, ver) VALUES(?,?,?,?)",
                      (tkey, int(pid), time.time(), DONE_RULES), mark_dirty=False)

    def is_done(self, tkey: str, pid: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM vp_done WHERE tkey=? AND movie_id=?", (tkey, int(pid))))

    def wants(self, t: dict, mid: int) -> bool:
        """Which titles go where. 20.6: restricted titles only to the owner's group; 20.8: never a minor."""
        r = self.db.one("SELECT rflags, hidden FROM movies WHERE id=?", (mid,))
        if not r or r["hidden"]:
            return False
        from .restrict import MINOR
        if r["rflags"] & MINOR:
            return False
        ad = getattr(self.hub, "adult", None)                  # 2.39.0: adult titles go to the adult vault and nowhere else
        adult = bool(ad is not None and ad.is_adult(mid))
        if t["key"] == "a":
            return adult
        if adult:
            return False
        if t["key"] == "c":
            return not r["rflags"]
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
        vc = getattr(self.hub, "vault_copy", None)
        if vc is not None and vc.paused():                               # 2.49.0: ⏸
            return
        try:
            await self.run_queue(limit=20, prio_only=True, bridge=True)
        except Exception as e:  # noqa: BLE001
            log.warning("posts queue: %s", e)

    def parallel(self) -> bool:
        """2.40.0 vault_parallel: every target has its own runner, all at the same time (not with 🐢)."""
        sp = getattr(self.hub, "speed", None)
        return features.on("vault_parallel") and (sp is None or sp.parallel_targets())

    async def run_queue(self, limit: int = 20, prio_only: bool = False, bridge: bool = False, progress=None) -> dict:
        done = {"titles": 0, "files": 0}
        where = "prio>0" if prio_only else "prio>=0"                       # (prio -1: "send everything")
        if self.parallel():
            keys = [r["tkey"] for r in self.db.q(f"SELECT DISTINCT tkey FROM vp_queue WHERE {where}")]
            per_target = [self.db.q(f"SELECT * FROM vp_queue WHERE {where} AND tkey=? ORDER BY prio DESC, pos, added LIMIT ?",
                                    (k, limit)) for k in keys]
        else:
            per_target = [self.db.q(f"SELECT * FROM vp_queue WHERE {where} ORDER BY prio DESC, pos, added LIMIT ?", (limit,))]
        total = sum(len(x) for x in per_target)

        own = ("a", "o")                           # 2.51.1: places whose titles never come through the main storage

        async def run_rows(rows):
            for r in rows:
                try:
                    n = await self.place_title(r["tkey"], r["movie_id"], bridge=bridge,
                                               **({"bulk": True} if r["tkey"] in own else {}))
                except PostsError as e:
                    log.info("posts %s/%s: %s", r["tkey"], r["movie_id"], e)
                    n = 0
                if not n and r["tkey"] in own and self._still_missing(r["tkey"], r["movie_id"]):
                    # 2.51.1: nothing could come this round (🐢, the day's ceiling, an account not in the group yet): it
                    # stays in the queue, at the back, and is tried again later instead of being dropped
                    self.db.x("UPDATE vp_queue SET added=?, pos=pos+1 WHERE tkey=? AND movie_id=?",
                              (time.time(), r["tkey"], r["movie_id"]), mark_dirty=False)
                else:
                    self.db.x("DELETE FROM vp_queue WHERE tkey=? AND movie_id=?", (r["tkey"], r["movie_id"]), mark_dirty=False)
                done["titles"] += 1
                done["files"] += n
                if progress:
                    progress(f"{done['titles']}/{total} כותרים · {done['files']} קבצים")

        res = await asyncio.gather(*(run_rows(rows) for rows in per_target if rows), return_exceptions=True)
        errs = [e for e in res if isinstance(e, BaseException)]
        if errs:                                     # every target finished its own part first; then the error is raised
            raise errs[0]
        return done

    # ================================================================== sending (20 a minute to a group)
    async def _pace(self, chat_id: int, who: int = 0) -> None:
        """One pace per (bot, group): the main bot (who 0) and every helper bot (2.40.4) each have their own ~20 a
        minute in a group."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        v = getattr(self.hub, "vault", None)
        if not who and v is not None and v.chat_id() == chat_id:
            await v._pace()                                         # the storage group: one pace with vault.news etc.
            return
        key = chat_id if not who else (who, chat_id)
        lock = self._chat_locks.get(key)
        if lock is None:                                            # 2.40.0: a target never waits for another one's pace
            lock = self._chat_locks[key] = asyncio.Lock()
        async with lock:
            wait = self._last.get(key, 0) + self.gap(key) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last[key] = time.monotonic()

    def _free_at(self, chat_id: int, who: int) -> float:
        """When this bot may send to this group next (for picking the bot that is free soonest)."""
        if not who:
            v = getattr(self.hub, "vault", None)
            if v is not None and v.chat_id() == chat_id:
                return getattr(v, "_last_send", 0.0) + self.gap(chat_id)
            return self._last.get(chat_id, 0) + self.gap(chat_id)
        key = (who, chat_id)
        return self._last.get(key, 0) + self.gap(key)

    async def _pick(self, chat_id: int, method: str, p: dict) -> tuple[int, object]:
        """2.40.4 helper_bots: the bot (main 0, or a helper's id) that copies this one: whoever is free soonest."""
        hb = getattr(self.hub, "helpers", None)
        if hb is None or method not in ("copyMessage", "copyMessages") or not hb.on():
            return 0, self.hub.tg
        cands = await hb.candidates(chat_id, p.get("from_chat_id"))
        if not cands:
            return 0, self.hub.tg
        best = min([0] + cands, key=lambda w: self._free_at(chat_id, w))
        if not best:
            return 0, self.hub.tg
        c = hb.client(best)
        return (best, c) if c is not None else (0, self.hub.tg)

    def gap(self, chat_id: int) -> float:
        """2.40.0: each target's own pace, measured: a 429 makes it slower (×1.5, up to 12 s), 40 quiet sends bring it
        back down step by step (never under 20 a minute)."""
        from . import vault as V
        return self._gaps.get(chat_id, V.SEND_GAP)

    def _gap_flood(self, chat_id: int, retry_after: int) -> None:
        from . import vault as V
        self._gaps[chat_id] = min(12.0, max(self.gap(chat_id) * 1.5, V.SEND_GAP + retry_after / 20))
        self._quiet[chat_id] = 0

    def _gap_ok(self, chat_id: int) -> None:
        from . import vault as V
        if chat_id not in self._gaps:
            return
        self._quiet[chat_id] = self._quiet.get(chat_id, 0) + 1
        if self._quiet[chat_id] >= 40:
            self._quiet[chat_id] = 0
            g = max(V.SEND_GAP, self._gaps[chat_id] / 1.25)
            if g <= V.SEND_GAP + 0.2:
                self._gaps.pop(chat_id, None)
            else:
                self._gaps[chat_id] = g

    def per_minute(self, chat_id: int) -> float:
        return 60.0 / self.gap(chat_id)

    async def send(self, chat_id: int, method: str, **p) -> dict:
        who, tg = await self._pick(chat_id, method, p)
        key = chat_id if not who else (who, chat_id)
        if method.startswith(("send", "copy")):
            await self._check_owner_only(chat_id)
            await self._pace(chat_id, who)
            await (self.global_bucket if not who else self.hub.helpers.bucket(who)).acquire()   # ~30 a second per bot
        n = len(p.get("message_ids") or []) or 1
        try:
            r = await tg.call(method, chat_id=chat_id, **p) or {}
            self._gap_ok(key)
            self._sent_by(who, n)
            self._note_sent(chat_id, method, r, who)
            return r
        except TGError as e:
            if e.code == 429 and e.retry_after and e.retry_after <= 300:   # exactly as long as asked (no fixed sleep)
                self._gap_flood(key, e.retry_after)
                await asyncio.sleep(e.retry_after + 0.5)
                r = await tg.call(method, chat_id=chat_id, **p) or {}
                self._sent_by(who, n)
                self._note_sent(chat_id, method, r, who)
                return r
            if who and e.code in (400, 403):                    # a helper that can't send here: the main bot does it
                self.hub.helpers.forget(who, chat_id)
                log.info("helper %s in %s: %s", who, chat_id, e)
                await self._pace(chat_id, 0)
                r = await self.hub.tg.call(method, chat_id=chat_id, **p) or {}
                self._sent_by(0, n)
                self._note_sent(chat_id, method, r, 0)
                return r
            raise

    def _note_sent(self, chat_id: int, method: str, r, who: int) -> None:
        """2.50.0 storage_anon: an anonymous message shows the group as its sender - who sent it is noted (only that
        bot can edit it later)."""
        an = getattr(self.hub, "anon", None)
        if an is None or not an.on() or not method.startswith(("send", "copy")):
            return
        tag = f"helper:{who}" if who else "bot"
        rows = r if isinstance(r, list) else [r] if isinstance(r, dict) else []
        for x in rows:
            if isinstance(x, dict) and x.get("message_id"):
                an.record(chat_id, int(x["message_id"]), tag)

    def _sent_by(self, who: int, n: int) -> None:
        hb = getattr(self.hub, "helpers", None)
        if hb is not None and hb.on() and hb.rows():
            hb.count(who, n)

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
        hb = getattr(self.hub, "helpers", None)
        extra = await hb.members_in(chat_id) if hb is not None and hb.on() else 0     # 2.40.4: helper bots don't count
        if n > 2 + extra:
            raise PostsError("בקבוצה הפרטית יש עוד חברים מלבד הבעלים והבוט, ולכן לא נשלח אליה כלום.")

    def thread_for(self, t: dict, kind: str, mid: int = 0) -> int:
        if t["key"] == "a":                                   # the adult vault: the topic of the title's first category
            ad = getattr(self.hub, "adult", None)
            return ad.thread_for(mid) if ad is not None and mid else 0
        topics = t.get("topics") or {}
        if topics.get("by") == "genre":                       # a forum of genres: the title's main genre's topic
            g = self.main_genre(t, mid) if mid else 0
            return int(topics.get(f"g{g}") or 0)
        return int(topics.get(kind) or 0)

    def no_topic(self, t: dict, thread: int, mid: int) -> bool:
        """2.51.4: a forum place (it has topics) and no topic for this title: nothing goes to its General. Kept to tell
        the admin once (the topic could not be made: the bot needs "manage topics" there)."""
        if thread or t.get("layout") == "stream" or not (t.get("topics") or {}) or not features.on("no_general_topic"):
            return False
        k = f"vp:notopic:{t['key']}"
        self.db.meta_set(k, f"{int(mid)}:{int(time.time())}")
        log.info("no topic for %s in %s: not sent to General", mid, t.get("key"))
        return True

    def main_genre(self, t: dict, mid: int) -> int:
        from .catalog_send import primary_genre
        gs = [r["genre"] for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))]
        return primary_genre(gs, t.get("genres") or None)

    async def ensure_genre_topic(self, t: dict, mid: int) -> None:
        """A forum group of genres: the topic of the title's main genre is made the first time it is needed."""
        from .movies import genres as G
        topics = t.get("topics") or {}
        if topics.get("by") != "genre" or not t["key"].startswith("m"):
            return
        g = self.main_genre(t, mid)
        if not g or topics.get(f"g{g}"):
            return
        try:
            r = await self.hub.tg.call("createForumTopic", chat_id=t["chat_id"], name=f"🎭 {G.name(g)}"[:128])
            topics[f"g{g}"] = int(r["message_thread_id"])
        except (TGError, KeyError, TypeError) as e:
            log.info("genre topic: %s", e)
            return
        self.db.x("UPDATE genre_mirrors SET topics=? WHERE chat_id=?", (json.dumps(topics), int(t["chat_id"])))
        t["topics"] = topics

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
        if time.time() - at < COLL_OLD:                       # (place_title keeps it fresh: warm_collections)
            return by_movie, by_coll
        return self._load_collections()

    async def warm_collections(self) -> None:
        """2.40.6: read in a thread (a big catalog: seconds), so the bot keeps answering meanwhile."""
        if not features.on("vault_collections") or time.time() - getattr(self, "_coll_cache", (0,))[0] < COLL_TTL:
            return
        if self._coll_lock is None:
            self._coll_lock = asyncio.Lock()
        async with self._coll_lock:
            if time.time() - getattr(self, "_coll_cache", (0,))[0] >= COLL_TTL:
                await asyncio.to_thread(self._load_collections)

    def count_files(self, mid: int, top: int) -> int:
        return self.db.one("SELECT COUNT(*) c FROM (SELECT 1 FROM movie_sources WHERE movie_id=? LIMIT ?)", (int(mid), int(top)))["c"]

    def huge(self, mid: int) -> bool:
        """Too many files to be one title (see HUGE)."""
        if mid <= 0:
            return False
        try:                                                  # 2.42.0: once found huge, always huge (huge_split)
            if self.db.one("SELECT 1 FROM hs_titles WHERE movie_id=?", (int(mid),)):
                return True
        except sqlite3.OperationalError:
            pass
        r = self.db.one("SELECT type FROM movies WHERE id=?", (int(mid),))
        cap = HUGE["series" if r and r["type"] == "series" else "movie"]
        return self.count_files(mid, cap + 1) > cap

    def _load_collections(self) -> tuple[dict, dict]:
        by_movie, by_coll = {}, {}
        for r in self.db.q_side("SELECT e.movie_id, e.data FROM movie_extra e JOIN movies m ON m.id=e.movie_id WHERE m.type='movie' "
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
        d = F.direction()                                    # 2.39.0: lowest quality first (asc), or 4K first (desc)
        out.sort(key=lambda s: F.file_key(s, order, d))
        return out

    def label_of(self, pid: int, member_index: int, s: dict, kind: str) -> str:
        if pid < 0:
            return f"סרט {member_index + 1}"
        if kind == "series":
            return season_label(s["season"])
        if s["part"]:
            return f"חלק {s['part']}"
        return ""

    async def place_title(self, tkey: str, mid: int, bridge: bool = False, bulk: bool | None = None) -> int:
        """Bring one title up to date in one target. -> how many files were placed now. bridge: the personal account
        may send files the bot can't see yet; bulk (🚀): the scanning account may forward them (default: as bridge)."""
        t = self.target(tkey)
        if t is None:
            raise PostsError("היעד לא מוגדר")
        ad = getattr(self.hub, "adult", None)
        if tkey == "a" and ad is not None and hasattr(ad, "needs_check") and ad.needs_check(mid):
            await ad.verify(mid)                                # 2.51.6: TMDB is asked before the adult group
        if not self.wants(t, mid) or self.huge(mid):
            return 0
        await self.warm_collections()
        coll = self.collection_of(mid) if tkey not in ("o", "a") else None
        pid = -int(coll["id"]) if coll else mid
        await self.ensure_genre_topic(t, mid)
        async with self._lock_for(tkey, pid):
            if t.get("layout") == "stream":                    # 2.39.0: a channel - one block per title, in order
                return await self._place_stream(t, pid, coll, bridge)
            n = await self._place(t, pid, coll, bridge, bridge if bulk is None else bulk)
        # 2.36.0 quality_order: a better copy that came later goes up (4K first, then lower): the title is sent again in order
        if n and features.on("quality_order") and await self._heavy(mid, self.out_of_order, tkey, pid):
            try:
                await self.reorder(tkey, pid)
            except TGError as e:
                log.info("reorder after place %s: %s", pid, e)
        return n

    async def _heavy(self, mid: int, fn, *args):
        """2.40.6: fn(*args) here for an ordinary title, in a thread for a title with many files."""
        if mid > 0 and self.count_files(mid, INLINE + 1) <= INLINE:
            return fn(*args)
        return await asyncio.to_thread(fn, *args)

    def in_v_among(self, sids) -> set[int]:
        """Which of these files are in the storage group."""
        ids = [int(i) for i in sids]
        out: set[int] = set()
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            out |= {r["source_id"] for r in self.db.q(
                f"SELECT source_id FROM vp_files WHERE tkey='v' AND source_id IN ({','.join('?' * len(part))})", tuple(part))}
        return out

    def _plan(self, t: dict, pid: int, mem: list[dict]) -> tuple[list[dict], set[int], dict]:
        """What should be sent now: (files, those the storage group has, those that are here under another post)."""
        tkey = t["key"]
        placed = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
        dd = getattr(self.hub, "dedupe", None)
        srcs_all = self.sources([m["id"] for m in mem])
        if dd is not None:                                     # 2.40.0: a twin of a file that is there is never sent
            placed |= dd.twins_among(tkey, [x["id"] for x in srcs_all])
        todo = [s for s in srcs_all if s["id"] not in placed]
        if dd is not None:
            todo = dd.filter_twins(t, pid, todo)
            smp = dd.samples_among({x["movie_id"] for x in todo}) if todo else set()
            if smp:                                            # 2.40.4: a sample / trailer of a movie is not sent
                todo = [x for x in todo if x["id"] not in smp]
        ids = [x["id"] for x in todo]
        return todo, (self.in_v_among(ids) if tkey != "v" else set()), (self.elsewhere(tkey, pid, ids) if self.flat(t) else {})

    async def _place(self, t: dict, pid: int, coll: dict | None, bridge: bool, bulk: bool = False) -> int:
        tkey = t["key"]
        mem = self.members(t, pid)
        if not mem:
            return 0
        kind = "series" if mem[0]["type"] == "series" else "movie"
        thread = self.thread_for(t, kind, mem[0]["id"])
        if self.no_topic(t, thread, pid):
            return 0                                          # 2.51.4: never into the forum's General
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        todo, in_v, moved = await self._heavy(pid, self._plan, t, pid, mem)
        flat = self.flat_post(t, post)
        existed = post is not None
        bj = getattr(self.hub, "botjoin", None)
        direct = (lambda s: s["src"] == "grp" and bj.member(int(s["chat_id"] or 0))) if bj is not None and bj.on() else (lambda s: False)
        vc0 = getattr(self.hub, "vault_copy", None)
        fwd = bool(bulk and vc0 is not None and vc0.bulk_ok(t))  # 2.50.0: an account can forward it (the post comes first)

        def by_account(s) -> bool:
            if not (fwd and s["src"] == "grp" and s.get("chat_id")):
                return False
            pick = getattr(vc0, "pick_account", None)
            return bool(pick(int(s["chat_id"]))) if pick is not None else False
        can = [s for s in todo if s["file_row"] or s["id"] in in_v or s["id"] in moved or (bridge and s["src"] == "grp")
               or direct(s) or by_account(s)]                 # 2.44.0: from a group the bot is in, it copies by itself
        if not post and not can:                       # no post until a file can go under it
            return 0
        if not post:
            first = ""
            if flat and can:
                fi = next((k for k, m in enumerate(mem) if m["id"] == can[0]["movie_id"]), 0)
                first = self.label_of(pid, fi, can[0], kind)
            post = await self._new_post(t, pid, mem, coll, thread, label=first)
        n = 0
        stickers = getattr(self.hub, "stickers", None)
        batch_ok = self.batch_ok()
        i = 0
        while i < len(todo):
            s = todo[i]
            mi = next((k for k, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
            label = self.label_of(pid, mi, s, kind)
            parent = post["post_id"]
            if label:
                parent = await self._separator(t, pid, label, post, thread, stickers)
            if flat:
                parent = 0                                    # 2.40.3: the files follow in order, not as replies
            vc = getattr(self.hub, "vault_copy", None)
            if bulk and vc is not None and vc.bulk_ok(t):     # 2.40.0 🚀: the scanning account forwards a batch
                run2 = self._bulk_run(t, todo, i, pid, mem, kind, label, vc)
                if run2:
                    caps = [self.file_caption(x, next((m for m in mem if m["id"] == x["movie_id"]), mem[0])) for x in run2]
                    got2 = await vc.forward_run(t, run2, thread, caps, acct=getattr(self, "_run_acct", "") or None)
                    if got2 is not None:
                        arrived = set()
                        for s2, mid2 in got2:
                            self._placed_row(t, s2, pid, mid2, label, kind)
                            arrived.add(s2["id"])
                            n += 1
                        vc.fwd_missed(x["id"] for x in run2 if x["id"] not in arrived)
                        i += len(run2)
                        continue
            if batch_ok:                                      # 2.40.0: up to 100 copies in one call, also into a topic
                run = self._batch_run(t, todo, i, pid, mem, kind, label)
                if len(run) > 1:
                    got = await self._copy_batch(t, run, thread, mem)
                    if got is not None:
                        for s2, mid2 in got:
                            self._placed_row(t, s2, pid, mid2, label, kind)
                            n += 1
                        i += len(run)
                        continue
            i += 1
            try:
                mid = await self._copy_file(t, s, parent, thread, bridge, mem[mi], src_hint=moved.get(s["id"]))
            except PostsError as e:
                log.info("place %s: %s", s["id"], e)
                continue
            if not mid:
                continue
            if s["id"] in moved:                              # its old copy (under the other post) goes to the trash
                self.to_trash(*moved[s["id"]])
            self._placed_row(t, s, pid, mid, label, kind)
            n += 1
        if n or (not post["csig"] if flat else not post["toc_id"]):
            await self._update_post(t, pid, mem, coll, thread)
        if flat and existed and n and self.scattered(tkey, pid):
            self.mark_resort(tkey, pid)                       # a file that came later: the title again in one block, soon
        return n

    def _placed_row(self, t: dict, s: dict, pid: int, mid: int, label: str, kind: str) -> None:
        tkey, chat = t["key"], t["chat_id"]
        self.db.x("INSERT OR REPLACE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES(?,?,?,?,?,?,?,?)",
                  (tkey, s["id"], s["movie_id"], pid, chat, mid, label, time.time()), mark_dirty=False)
        if tkey == "v":                                              # the stream reads it from here (2.33.0)
            v = self.hub.vault
            v._record("series" if kind == "series" else "movies", chat, mid, s["name"], s["size"], f"src:{s['id']}")

    # ================================================================== 2.40.0: batches of copies (⚡ / 🚀)
    def batch_ok(self) -> bool:
        sp = getattr(self.hub, "speed", None)
        return features.on("vault_batch_copy") and (sp is None or sp.batch_copy())

    def _batch_src(self, t: dict, s: dict) -> tuple[int, int, bool] | None:
        """Where a copy of this file can come from in a batch: (chat, message, the caption there is the bot's own).
        Only a copy whose caption is already the bot's own (the storage group's copy): a file from the library goes one
        by one with its caption written in the same call, since a batch would need a second request (an edit) for each
        caption, and Telegram counts every message of a batch toward the group's limit anyway."""
        if t["key"] != "v":
            r = self.v_copy(s["id"])
            if r:
                return r[0], r[1], True
        return None

    def v_copy(self, sid: int) -> tuple[int, int] | None:
        """The storage group's copy of a source whose caption is already written (a caption that still waits, after
        a 🚀 forward, makes the file go one by one with its caption)."""
        r = self.db.one("SELECT chat_id, msg_id FROM vp_files WHERE tkey='v' AND source_id=?", (int(sid),))
        if not r:
            return None
        try:
            if self.db.one("SELECT 1 FROM vp_capfix WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"])):
                return None
        except Exception:  # noqa: BLE001 - no such table (a hub without the cleanup)
            pass
        return int(r["chat_id"]), int(r["msg_id"])

    def _batch_run(self, t: dict, todo: list[dict], i: int, pid: int, mem: list[dict], kind: str, label: str) -> list[tuple]:
        """The files from todo[i] on that can go in one copyMessages call: the same separator, the same source chat,
        rising message ids, the same kind of caption; at most 100. -> [(source, (chat, msg, own_caption)), ...]"""
        first = self._batch_src(t, todo[i])
        if first is None:
            return []
        run = [(todo[i], first)]
        j = i + 1
        while j < len(todo) and len(run) < 100:
            s = todo[j]
            mi = next((k for k, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
            if self.label_of(pid, mi, s, kind) != label:
                break
            src = self._batch_src(t, s)
            if src is None or src[0] != first[0] or src[2] != first[2] or src[1] <= run[-1][1][1]:
                break
            run.append((s, src))
            j += 1
        return run

    def _bulk_run(self, t: dict, todo: list[dict], i: int, pid: int, mem: list[dict], kind: str, label: str, vc) -> list[dict]:
        """🚀: the files from todo[i] on that the scanning account can forward in one request: from a source group, the
        same group, rising message ids, the same separator, not yet in the bot's library; as many as the ramp allows."""
        bj = getattr(self.hub, "botjoin", None)
        self._run_acct = ""

        def fits(s):
            return (s.get("src") == "grp" and not s.get("file_row") and s.get("chat_id") and s.get("msg_id")
                    and not vc.was_missed(s["id"])
                    and not (bj is not None and bj.on() and bj.member(int(s["chat_id"]))))   # 2.44.0: the bot copies those
        first = todo[i]
        if not fits(first):
            return []
        pick = getattr(vc, "pick_account", None)                     # 2.46.0: the scan account or the personal one
        acct = pick(int(first["chat_id"])) if pick is not None else ("scan" if vc.can_forward_from(int(first["chat_id"])) else "")
        if not acct:
            return []
        self._run_acct = acct
        if hasattr(vc, "batch_for"):
            size = vc.batch_for(acct)
        else:
            size = max(1, min(100, int(self.hub.speed.ramp().get("batch", 20)), vc.fwd_left_today()))
        run = [first]
        j = i + 1
        while j < len(todo) and len(run) < size:
            s = todo[j]
            mi = next((k for k, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
            if (self.label_of(pid, mi, s, kind) != label or not fits(s) or int(s["chat_id"]) != int(first["chat_id"])
                    or int(s["msg_id"]) <= int(run[-1]["msg_id"])):
                break
            run.append(s)
            j += 1
        return run

    async def _copy_batch(self, t: dict, run: list[tuple], thread: int, mem: list[dict]) -> list[tuple] | None:
        """One copyMessages call (topics too: message_thread_id). A caption that is not the bot's own is taken off and
        written again later without links (vp_capfix). -> [(source, new message id)], or None to send one by one."""
        chat = t["chat_id"]
        from_chat = run[0][1][0]
        own = run[0][1][2]
        ids = [src[1] for _s, src in run]
        p = {"from_chat_id": from_chat, "message_ids": ids, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        if not own:
            p["remove_caption"] = True
        try:
            r = await self.send(chat, "copyMessages", **p)      # 2.40.4: pace, 429 and the helper bots in one place
        except TGError as e:
            log.info("batch copy: %s", e)
            return None
        out = [int((x or {}).get("message_id") or 0) for x in (r or [])] if isinstance(r, list) else []
        if len(out) != len(ids) or not all(out):
            # Telegram skipped a message it could not copy: which one is unknown, so the batch is taken back and the
            # files go one by one (never a copy without a record)
            got = [m for m in out if m]
            if got:
                try:
                    await self.hub.tg.call("deleteMessages", chat_id=chat, message_ids=got)
                except TGError as e:
                    log.info("batch copy cleanup: %s", e)
            return None
        dd = getattr(self.hub, "dedupe", None)
        res = []
        for (s, _src), mid in zip(run, out):
            if not own and dd is not None:
                m = next((x for x in mem if x["id"] == s["movie_id"]), mem[0])
                dd.queue_caption(chat, mid, self.file_caption(s, m))
            res.append((s, mid))
        if not own and dd is not None:
            dd.start()
        return res

    async def _new_post(self, t: dict, pid: int, mem: list[dict], coll: dict | None, thread: int, label: str = "") -> dict:
        tkey, chat = t["key"], t["chat_id"]
        if self.flat(t):
            return await self._new_flat_post(t, pid, mem, coll, thread, label)
        cap, photo = self.caption(pid, mem, coll, 0, t)
        kb = self.keyboard(tkey, pid)
        p = {"parse_mode": "HTML", "reply_markup": kb, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        m = None
        overflow = ""
        if features.on("smart_posts"):                         # 2.39.0 (ח): the logo banner and the smart caption
            if pid > 0:
                cap, overflow = self.smart_caption(t, mem[0], coll, 0, mem)
                foot = cap and self.caption(pid, mem, coll, 0, t)[0]
                cap = foot or cap
            data, key, _src = await self.title_banner(t, mem[0])
            if data is not None:
                try:
                    m = await self.send_photo(t, data=data, caption=cap, key=key, thread=thread, reply_markup=kb)
                except TGError as e:
                    if e.code == 429:
                        raise
                    log.info("banner post: %s", e)
                    m = None
        if not m and photo:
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
                  (tkey, pid, chat, thread, post_id, time.time(), "photo" if m.get("photo") is not None else "text"),
                  mark_dirty=False)
        if overflow:                                           # the long overview: its own message, before the files
            om = await self.send(chat, "sendMessage", text=overflow, parse_mode="HTML", disable_web_page_preview=True,
                                 disable_notification=True, reply_parameters={"message_id": post_id, "allow_sending_without_reply": True},
                                 **({"message_thread_id": thread} if thread else {}))
            self._extra(tkey, pid, int(om.get("message_id") or 0), "overview")
        return self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))

    async def _new_flat_post(self, t: dict, pid: int, mem: list[dict], coll: dict | None, thread: int, label: str) -> dict:
        """2.40.3: the first post of a title in the flat layout. A series: the post of the season of its first file
        (each later season gets its own post). The table of contents is filled in once the files are there."""
        tkey, chat = t["key"], t["chat_id"]
        series = pid > 0 and mem[0]["type"] == "series"
        if series:
            label = label or "עונה 1"
            mid = await self.season_post(t, pid, label, mem, thread)
            sig = (self.db.one("SELECT sig FROM vp_seps WHERE tkey=? AND movie_id=? AND label=?", (tkey, pid, label)) or {"sig": "photo"})["sig"]
            self.db.x("INSERT OR REPLACE INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated,sig,layout) "
                      "VALUES(?,?,?,?,?,0,?,?,?)", (tkey, pid, chat, thread, mid, time.time(), sig, LAYOUT_FLAT), mark_dirty=False)
            self.mark_done(tkey, pid)
            return self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        cap, _rest = self.flat_caption(t, pid, mem, coll, "")
        kb = self.keyboard(tkey, pid)
        m = None
        if features.on("smart_posts"):
            data, key, _src = await self.title_banner(t, mem[0])
            if data is not None:
                try:
                    m = await self.send_photo(t, data=data, caption=cap, key=key, thread=thread, reply_markup=kb)
                except TGError as e:
                    if e.code == 429:
                        raise
                    log.info("flat banner post: %s", e)
                    m = None
        p = {"parse_mode": "HTML", "reply_markup": kb, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        if not m:
            _c, photo = self.caption(pid, mem, coll, 0, t)
            if photo:
                try:
                    m = await self.send(chat, "sendPhoto", photo=photo, caption=cap, **p)
                except TGError as e:
                    log.info("flat post photo: %s", e)
        if not m:
            m = await self.send(chat, "sendMessage", text=cap, disable_web_page_preview=True, **p)
        post_id = int((m or {}).get("message_id") or 0)
        if not post_id:
            raise PostsError("טלגרם לא החזירה מספר הודעה")
        self.db.x("INSERT OR REPLACE INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated,sig,layout) "
                  "VALUES(?,?,?,?,?,0,?,?,?)", (tkey, pid, chat, thread, post_id, time.time(),
                                                "photo" if m.get("photo") is not None else "text", LAYOUT_FLAT), mark_dirty=False)
        self.mark_done(tkey, pid)
        return self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))

    async def _separator(self, t: dict, pid: int, label: str, post, thread: int, stickers) -> int:
        tkey, chat = t["key"], t["chat_id"]
        r = self.db.one("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=? AND label=?", (tkey, pid, label))
        if r:
            return r["msg_id"]
        flat = self.flat_post(t, post)
        if flat and pid > 0:
            mem = self.members(t, pid)
            if mem and mem[0]["type"] == "series":                 # 2.40.3: every season its own post
                return await self.season_post(t, pid, label, mem, thread)
            return post["post_id"]                                 # parts of a movie: no separator, the caption says it
        p = {"reply_parameters": {"message_id": post["post_id"], "allow_sending_without_reply": True}, "disable_notification": True}
        if flat:
            p.pop("reply_parameters")
        if thread:
            p["message_thread_id"] = thread
        if pid < 0 and features.on("smart_posts") and label.startswith("סרט ") and label.split()[-1].isdigit():
            # 2.39.0 (ח): in a collection every movie gets its own block with its own logo (here: the separator)
            mem = self.members(t, pid)
            i = int(label.split()[-1]) - 1
            if 0 <= i < len(mem):
                coll = self.collection_of(mem[i]["id"])
                cap, _over = self.smart_caption(t, mem[i], coll, i, mem)
                data, key, _src = await self.title_banner(t, mem[i])
                try:
                    m = await self.send_photo(t, data=data, caption=cap, key=key, thread=thread,
                                              reply_to=0 if flat else post["post_id"])
                    mid = int((m or {}).get("message_id") or 0)
                    if mid:
                        self.db.x("INSERT OR REPLACE INTO vp_seps(tkey,movie_id,label,msg_id) VALUES(?,?,?,?)", (tkey, pid, label, mid),
                                  mark_dirty=False)
                        return mid
                except TGError as e:
                    if e.code == 429:
                        raise
                    log.info("collection banner: %s", e)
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

    def quality_label(self, s: dict) -> str:
        """2.40.0 quality_real: the quality the video really has (its pixels), else what the name says."""
        dd = getattr(self.hub, "dedupe", None)
        return dd.quality_of(s) if dd is not None else (s.get("quality") or "")

    def orig_caption(self, s: dict) -> str:
        """2.49.0 orig_captions: the file's own caption in its group, without links and @usernames (a hidden link is
        plain words: the bot writes plain text, without entities). "" when there is none (or the switch is off)."""
        if not features.on("orig_captions") or not s or s.get("src") != "grp" or not s.get("chat_id") or not s.get("msg_id"):
            return ""
        r = self.db.one("SELECT COALESCE(NULLIF((SELECT text FROM tg_messages WHERE chat_id=? AND msg_id=?), ''), "
                        "(SELECT cap FROM src_keep WHERE chat_id=? AND msg_id=?), '') AS c",
                        (s["chat_id"], s["msg_id"], s["chat_id"], s["msg_id"]))
        raw = (r["c"] if r else "") or ""
        if not raw.strip():
            return ""
        from .caption_clean import BRIDGE_TAG, strip_links
        return strip_links(BRIDGE_TAG.sub("", raw))[:1024]

    def file_caption(self, s: dict, m: dict, clean: bool = True) -> str:
        orig = self.orig_caption(dict(s)) if s else ""
        if orig:                                                  # 2.49.0: the group's own words
            return orig
        bits = []
        if s["episode"]:
            bits.append(f"S{s['season']:02d}E{s['episode']:02d}")
        elif s["part"]:
            bits.append(f"חלק {s['part']}")
        q = self.quality_label(dict(s))
        if q:
            bits.append(q)
        head = m["title"] + (f" ({m['year']})" if m["year"] else "")
        text = head + ("\n" + " · ".join(bits) if bits else "") + f"\n{s['name']}"
        if clean and features.on("caption_links_clean"):        # 2.40.0: a link in the name goes, its words stay
            from .caption_clean import strip_links
            text = strip_links(text)
        return text[:1000]

    async def _copy_file(self, t: dict, s: dict, parent: int, thread: int, bridge: bool, m: dict,
                         src_hint: tuple[int, int] | None = None) -> int:
        """A copy of the file under its parent (parent 0: no reply). The bot needs a copy it can see: its own library /
        an earlier copy; otherwise the account bridges it (only when allowed: in the background, slowly, under the
        governor). src_hint: a copy already in this target (an episode that was under another post)."""
        chat = t["chat_id"]
        src = src_hint
        if src is None and t["key"] != "v":                          # another group: copy from the storage group first
            r = self.db.one("SELECT chat_id, msg_id FROM vp_files WHERE tkey='v' AND source_id=?", (s["id"],))
            if r:
                src = (r["chat_id"], r["msg_id"])
        row = None
        bj = getattr(self.hub, "botjoin", None)
        if src is None and not s["file_row"] and s["src"] == "grp" and bj is not None and bj.on() and bj.member(int(s["chat_id"] or 0)):
            src = (int(s["chat_id"]), int(s["msg_id"]))               # 2.44.0: the bot is in the group - it copies by itself
            direct = True
        else:
            direct = False
        if src is None:
            file_row = s["file_row"]
            if not file_row and bridge and s["src"] == "grp" and (self.bridge_cap is None or self.bridge_cap > 0):
                try:
                    file_row = await self.hub.movies.bridge_row(s)
                except Exception as e:  # noqa: BLE001 - this file waits for the next round
                    raise PostsError(str(e)) from e
                if file_row:
                    self.bridged += 1
                    if self.bridge_cap is not None:
                        self.bridge_cap -= 1
            if not file_row:
                return 0
            row = self.db.one("SELECT * FROM files WHERE id=?", (file_row,))
            if not row:
                return 0
            src = (row["chat_id"], row["message_id"])
        p = {"disable_notification": True, "caption": self.file_caption(s, m)}
        if parent:
            p["reply_parameters"] = {"message_id": parent, "allow_sending_without_reply": True}
        if thread:
            p["message_thread_id"] = thread
        try:
            r = await self.send(chat, "copyMessage", from_chat_id=src[0], message_id=src[1], **p)
        except TGError as e:
            if direct and e.code != 429 and not _one_message(e):        # removed from the group (2.45.0: a single file
                bj.gone(src[0])                                              # that is gone says nothing about the bot)
            if row is None or e.code == 429:
                raise PostsError(str(e)) from e
            method, field = {"video": ("sendVideo", "video"), "audio": ("sendAudio", "audio")}.get(row["kind"], ("sendDocument", "document"))
            r = await self.send(chat, method, **{field: row["file_id"]}, **p)
        return int((r or {}).get("message_id") or 0)

    # ================================================================== the post's text, buttons and table of contents
    def keyboard(self, tkey: str, pid: int) -> dict:
        return {"inline_keyboard": [[{"text": "🔄", "callback_data": f"vp:r:{tkey}:{pid}"},
                                     {"text": "🔁 סידור מחדש", "callback_data": f"vp:o:{tkey}:{pid}"}]]}

    def smart_caption(self, t: dict | None, m: dict, coll: dict | None, index: int, mem: list[dict], limit: int = 0,
                      force_cut: bool = False) -> tuple[str, str]:
        """2.39.0 (ח.2): name · original · year · rating · length, genres as hashtags (+ #מבוגרים in the adult vault),
        the collection line, 🌍 countries, 🎭 five actors, 📖 the overview -> (caption ≤ 1024, overflow overview)."""
        from .movies import genres as G
        gids = [r["genre"] for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (m["id"],))]
        order = {g: i for i, g in enumerate(G.ORDER)}
        gids = sorted((g for g in gids if g not in G.ADULT_IDS and g != G.ADULT_ID and G.name(g)),
                      key=lambda g: (order.get(g, 999), g))
        tags = F.hashtags(gids, G.name)
        extra = "#מבוגרים" if t is not None and t.get("key") == "a" else ""
        try:
            countries = json.loads(m.get("countries") or "[]") if m.get("countries") else []
        except (TypeError, ValueError):
            countries = []
        ex = self.hub.movies.personal.extra_cached(m["id"]) or {}
        cast = [c["name"] for c in (ex.get("cast") or [])[:5]]
        cline = ""
        if coll:
            n, total = self.collection_number(coll, m, mem, index)
            ctag = G.hashtag(coll.get("name") or "")
            cline = f"🎞 קולקציה: {F.esc(coll.get('name') or '')} ({n}/{total})" + (f" {ctag}" if ctag else "")
        m2 = {**m, "runtime": m.get("runtime") or ex.get("runtime") or 0}
        return F.build_caption(m2, genres=[G.name(g) for g in gids], tags=tags, countries=F.countries_he(countries, F.countries_table(self.db)),
                               cast=cast, overview=m.get("overview") or "", collection=cline, extra_tag=extra, limit=limit,
                               force_cut=force_cut)

    def collection_number(self, coll: dict, m: dict, mem: list[dict], index: int) -> tuple[int, int]:
        """The movie's place in the WHOLE collection on TMDB (a movie without files still counts), by release date."""
        try:
            parts = json.loads(self.db.meta_get(f"coll:{int(coll['id'])}", "") or "[]")
        except (TypeError, ValueError):
            parts = []
        if parts and m.get("tmdb_id") in parts:
            return parts.index(m["tmdb_id"]) + 1, len(parts)
        return index + 1, max(len(mem), index + 1)

    async def load_collection(self, cid: int) -> list[int]:
        """The ids of a collection's movies in release order (kept), for the "(2/4)" numbering."""
        key = f"coll:{int(cid)}"
        raw = self.db.meta_get(key, "")
        if raw:
            try:
                return json.loads(raw)
            except ValueError:
                pass
        t = self.hub.movies.tmdb()
        if t is None:
            return []
        try:
            res = await t.get(f"/collection/{int(cid)}", language="he-IL")
        except Exception:  # noqa: BLE001
            return []
        parts = sorted(res.get("parts") or [], key=lambda p: (p.get("release_date") or "9999", p.get("id") or 0))
        ids = [int(p["id"]) for p in parts if p.get("id")]
        self.db.meta_set(key, json.dumps(ids))
        return ids

    def caption(self, pid: int, mem: list[dict], coll: dict | None, n_files: int, t: dict | None = None) -> tuple[str, str]:
        from .movies import genres as G
        from .movies.tmdb import img
        m = mem[0]
        if pid > 0 and features.on("smart_posts"):            # 2.39.0: the smart caption, plus the files line (groups)
            cap, _over = self.smart_caption(t, m, coll, 0, mem)
            n = n_files or self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE movie_id=?", (m["id"],))["c"]
            foot = f"\n\n📦 {n} קבצים · עודכן: {time.strftime('%d/%m/%Y %H:%M')}"
            if F.visible_len(cap + foot) <= F.CAPTION_MAX:
                cap += foot
            return cap, img(m["poster"], "w500") if m.get("poster") else ""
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
        rows = self.db.q("SELECT f.*, s.season, s.episode, s.part, s.quality, s.size, s.src AS s_src, s.chat_id AS s_chat, "
                         "s.msg_id AS s_msg FROM vp_files f "
                         "JOIN movie_sources s ON s.id=f.source_id WHERE f.tkey=? AND f.post=?", (tkey, pid))
        rows = [{**dict(r), "quality": self.quality_label({"quality": r["quality"], "src": r["s_src"], "chat_id": r["s_chat"],
                                                            "msg_id_src": r["s_msg"]})} for r in rows]
        seps = {r["label"]: r["msg_id"] for r in self.db.q("SELECT label, msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))}
        order = {m["id"]: i for i, m in enumerate(mem)}
        d = F.direction()
        rows = sorted(rows, key=lambda r: F.file_key({**dict(r), "id": r["source_id"]}, order, d))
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
        if self.flat_post(t, post):                             # 2.40.3: the table of contents is inside the post(s)
            return await self._update_flat(t, pid, mem, coll, thread, force)
        n = self.db.one("SELECT COUNT(*) c FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))["c"]
        cap, _photo = self.caption(pid, mem, coll, n, t)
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
        d = F.direction()                    # 2.39.0: two copies of the same quality never count (only the quality, not id/size)
        keys = [F.file_key({**s, "id": 0, "size": 0}, order, d) for s in (srcs.get(x) for x in have) if s is not None]
        return any(a > b for a, b in zip(keys, keys[1:]))

    async def reorder(self, tkey: str, pid: int) -> dict:
        """🔁: the title is sent again in the right order (copied from the group itself), then the old messages go."""
        t = self.target(tkey)
        if t is None:
            raise PostsError("היעד לא מוגדר")
        if self.huge(pid):
            return {"moved": 0}
        await self.warm_collections()
        async with self._lock_for(tkey, pid):
            chat = t["chat_id"]
            post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
            if not post:
                return {"moved": 0}
            if self.flat(t):                                   # 2.40.3: a post per season, no replies
                res = await self._reorder_flat(t, pid)
                self.mark_done(tkey, pid)                      # 2.51.3: sent again in order: built the current way
                return res
            if t.get("layout") == "stream":                    # a channel: the whole block again at the end, in order
                old = self._block_msgs(tkey, pid)
                self._forget_block(tkey, pid)
                mem = self.members(t, pid)
                coll = self.collection_of(mem[0]["id"]) if mem and pid < 0 else None
                moved = await self._send_block(t, pid, mem, coll, self.sources([m["id"] for m in mem]), True) if mem else 0
                await self._delete_many(chat, old)
                self._toc_dirty(tkey)
                return {"moved": moved}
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
                    if not self.huge(r["movie_id"]) and self.out_of_order(t["key"], r["movie_id"]):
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
        if n:                                                  # 2.39.0: the admin's counter
            self.db.meta_set("vp:sweep_done", str(int(self.db.meta_get("vp:sweep_done", "0") or 0) + n))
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
        async def ask_vault() -> bool:                       # 2.39.0 (ט.6): "📼 האם זה המחסן שלי?" - @yy15yy26 only, after the rest
            ui = getattr(getattr(self.hub, "bot_ref", None), "adult_ui", None)
            if ui is None or new.get("status") != "administrator" or not who:
                return False
            try:
                return await ui.ask_vault(upd, cid, title, chat.get("type") or "supergroup")
            except TGError as e:
                log.info("adult vault question: %s", e)
                return False
        if new.get("status") != "administrator" or not who or not self.hub.is_admin(who):
            await ask_vault()
            return False                                    # (the storage group's own offer still comes after)
        rows = []
        if features.on("restricted_vault") and self.hub.restrict.is_owner(who):
            rows.append([{"text": "🔒 הקבוצה הפרטית לתוכן מוגבל", "callback_data": f"vr:o:{cid}"}])
        if features.on("genre_mirror"):
            rows.append([{"text": "🎭 קבוצה של ז'אנרים נבחרים", "callback_data": f"vr:m:{cid}"}])
        if not rows:
            await ask_vault()
            return False
        v = getattr(self.hub, "vault", None)
        if chat.get("is_forum") and v is not None and v.enabled():
            rows.insert(0, [{"text": "📦 קבוצת המחסן", "callback_data": f"vt:yes:{cid}"}])
            v.offers[cid] = title
        rows.append([{"text": "❌ אף אחד מאלה", "callback_data": f"vr:no:{cid}"}])
        self.offers[cid] = title
        await self.hub.tg.send_message(who, f"הוספת אותי כמנהל בקבוצה «{title}». מה היא תהיה?",
                                       reply_markup={"inline_keyboard": rows})
        await ask_vault()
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
        if act == "pg" and len(p) > 3:                      # 2.39.0: pages of genres
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.mirror_screen(chat, cid, edit=msg_id, page=int(p[3]) if p[3].isdigit() else 0)
        if act in ("all", "none"):
            self.set_mirror_genres(cid, self.mirror_genres() if act == "all" else [])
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
        hb = getattr(self.hub, "helpers", None)
        if n > 2 and hb is not None and hb.on():          # 2.40.4: helper bots in the group are allowed
            n -= await hb.members_in(cid)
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
        if forum:                                             # 2.39.0 (ד): a topic per genre, made when first needed
            topics = {"by": "genre"}
        self.db.x("INSERT OR REPLACE INTO genre_mirrors(chat_id,title,genres,forum,topics,added) VALUES(?,?,COALESCE("
                  "(SELECT genres FROM genre_mirrors WHERE chat_id=?),'[]'),?,?,?)",
                  (cid, title[:80], cid, forum, json.dumps(topics), time.time()))

    def set_mirror_genres(self, cid: int, genres: list[int]) -> None:
        self.db.x("UPDATE genre_mirrors SET genres=? WHERE chat_id=?",          # 2.39.0: no ceiling (was 12)
                  (json.dumps(list(dict.fromkeys(int(g) for g in genres))), cid))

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

    def mirror_genres(self) -> list[int]:
        """Every genre a mirror can take (2.39.0: all of TMDB's and ours, no ceiling): ORDER first, the rest by count."""
        from .movies import genres as G
        counts = {g["id"]: g["count"] for g in self.hub.movies.genre_counts()}
        hidden = self.hub.restrict.hidden_genres(0) | set(G.ADULT_IDS)
        rest = sorted((g for g in set(G.ALL_TMDB) | set(G.CUSTOM) | set(counts) if g not in G.ORDER and G.name(g)),
                      key=lambda g: (-counts.get(g, 0), g))
        return [g for g in list(G.ORDER) + rest if g not in hidden and g != G.ADULT_ID and counts.get(g) and G.name(g)]

    def fill_adult(self, prio: int = 0) -> int:
        """Every adult title of the catalog goes into the adult vault's queue. -> how many. 2.41.0: prio 1 = first."""
        t = self.target("a")
        if t is None:
            return 0
        n = 0
        ad = self.hub.adult
        for mid in sorted(ad.adult_ids()):
            if self.wants(t, mid):
                self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES('a',?,?,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                          "SET prio=CASE WHEN prio>=0 THEN MAX(prio, excluded.prio) ELSE prio END", (mid, int(prio), time.time()), mark_dirty=False)
                n += 1
        return n

    async def mirror_screen(self, chat: int, cid: int, edit=None, page: int = 0) -> None:
        from .movies import genres as G
        m = next((x for x in self.mirrors() if x["chat_id"] == cid), None)
        if not m:
            return
        gids = self.mirror_genres()
        per = 24
        pages = max(1, (len(gids) + per - 1) // per)
        page = max(0, min(page, pages - 1))
        chosen = set(m["genres"])
        rows, row = [], []
        for g in gids[page * per:(page + 1) * per]:
            row.append({"text": ("✅ " if g in chosen else "") + G.name(g), "callback_data": f"vr:g:{cid}:{g}"})
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if pages > 1:
            rows.append([{"text": "⬅️", "callback_data": f"vr:pg:{cid}:{max(0, page - 1)}"},
                         {"text": f"{page + 1}/{pages}", "callback_data": f"vr:pg:{cid}:{page}"},
                         {"text": "➡️", "callback_data": f"vr:pg:{cid}:{min(pages - 1, page + 1)}"}])
        rows.append([{"text": "✅ כולם", "callback_data": f"vr:all:{cid}"}, {"text": "❎ כלום", "callback_data": f"vr:none:{cid}"}])
        rows.append([{"text": "▶️ למלא עכשיו", "callback_data": f"vr:s:{cid}"}, {"text": "🗑 להפסיק", "callback_data": f"vr:x:{cid}"}])
        if features.on("send_all_catalog"):
            rows.append([{"text": "📤 שלח את כל הקטלוג", "callback_data": f"sa:ask:m{cid}"}])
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
