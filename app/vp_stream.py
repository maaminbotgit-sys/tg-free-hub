"""2.39.0 (section ח): the "stream" layout of title posts, for CHANNELS (no replies to hang files on, no topics, and a
message can never be put in the middle). Each title is one block, sent in order at the end of the channel:

  movie        banner (logo) + caption  ->  (the long overview, when it did not fit)  ->  the files, lowest quality first
  series       banner + caption  ->  for each season, in order: the season's opening message (its TMDB poster, number,
               year, episodes)  ->  the episodes by number, each one's files lowest quality first
  collection   one block per movie, in release order, each with its own logo banner and "🎞 קולקציה: X (i/N)"

A new file for a title that is already there (or a quality that belongs elsewhere): the WHOLE block of that title is
sent again, in order, at the end, and the old one is deleted - through the same paced queue. The pinned table of
contents (edited, never re-sent) always points to where each block is now.
A target can group its blocks under headers ("🎭 אקשן · 124 כותרים", or a category of the adult vault): the header is
sent once, the first time a block of it goes out, and its count is edited later.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time

from . import features
from . import vp_format as F
from .telegram import TGError

log = logging.getLogger("vault.stream")

STREAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_heads(               -- the header of a genre / category in a stream target
  tkey TEXT NOT NULL, label TEXT NOT NULL, msg_id INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(tkey, label)
);
CREATE TABLE IF NOT EXISTS vp_toc(                 -- the pinned table of contents of a stream target (one or more messages)
  tkey TEXT PRIMARY KEY, msg_ids TEXT NOT NULL DEFAULT '[]', sig TEXT NOT NULL DEFAULT '', updated REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vp_extra_msgs(          -- every other message of a block (overview, season headers): deleted with it
  tkey TEXT NOT NULL, movie_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(tkey, movie_id, msg_id)
);
"""
TOC_MAX = 3900


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


class StreamMixin:
    """Mixed into vault_posts.TitlePosts."""

    # ------------------------------------------------------------------ helpers
    def _stream_schema(self) -> None:
        with self.db._lock:
            self.db.conn.executescript(STREAM_SCHEMA)
            self.db.conn.commit()

    def _block_msgs(self, tkey: str, pid: int) -> list[int]:
        ids = []
        post = self.db.one("SELECT post_id, toc_id FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        if post:
            ids += [post["post_id"], post["toc_id"]]
        ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))]
        ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))]
        ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_extra_msgs WHERE tkey=? AND movie_id=?", (tkey, pid))]
        return [i for i in dict.fromkeys(ids) if i]

    def _forget_block(self, tkey: str, pid: int) -> None:
        with self.db.batch():
            self.db.x("DELETE FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
            self.db.x("DELETE FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
            self.db.x("DELETE FROM vp_files WHERE tkey=? AND post=?", (tkey, pid), mark_dirty=False)
            self.db.x("DELETE FROM vp_extra_msgs WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)

    async def _delete_many(self, chat: int, ids: list[int]) -> None:
        for i in range(0, len(ids), 100):
            part = [m for m in ids[i:i + 100] if m]
            if not part:
                continue
            await self._pace(chat)
            try:
                await self.hub.tg.call("deleteMessages", chat_id=chat, message_ids=part)
            except TGError as e:
                log.info("stream delete: %s", e)

    async def send_photo(self, t: dict, *, data: bytes | None = None, url: str = "", caption: str = "", key: str = "",
                         thread: int = 0, reply_to: int = 0, reply_markup: dict | None = None) -> dict:
        """A picture: by its Telegram file_id when it was uploaded before (section ג.3), else uploaded once."""
        chat = t["chat_id"]
        p: dict = {"caption": caption, "parse_mode": "HTML", "disable_notification": True}
        if reply_markup:
            p["reply_markup"] = reply_markup
        if thread:
            p["message_thread_id"] = thread
        if reply_to:
            p["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        fid = self.banners.file_id(key) if key else ""
        if fid:
            try:
                return await self.send(chat, "sendPhoto", photo=fid, **p)
            except TGError as e:
                if e.code == 429:
                    raise
                log.info("banner by file_id: %s", e)
        if data:
            await self._check_owner_only(chat)
            await self._pace(chat)
            try:
                m = await self.hub.tg.call_files("sendPhoto", {"photo": ("banner.jpg", data)}, chat_id=chat, **p)
            except TGError as e:
                if e.code == 429 and e.retry_after and e.retry_after <= 300:
                    await asyncio.sleep(e.retry_after + 0.5)
                    m = await self.hub.tg.call_files("sendPhoto", {"photo": ("banner.jpg", data)}, chat_id=chat, **p)
                else:
                    raise
            m = m if isinstance(m, dict) else {}
            ph = m.get("photo") or []
            if key and ph and isinstance(ph, list) and isinstance(ph[-1], dict):
                self.banners.keep_file_id(key, ph[-1].get("file_id", ""))
            return m
        if url:
            return await self.send(chat, "sendPhoto", photo=url, **p)
        return await self.send(chat, "sendMessage", text=caption, parse_mode="HTML", disable_web_page_preview=True,
                               **{k: v for k, v in p.items() if k not in ("caption", "parse_mode")})

    async def title_banner(self, t: dict, m: dict) -> tuple[bytes | None, str, str]:
        """(bytes, the cache key, source). The admin's own poster (poster_locked) always wins: then that poster."""
        from .movies.tmdb import img
        if m.get("poster_locked") and m.get("poster"):
            return None, "", "locked"
        public = t["key"] not in ("o", "a")
        try:
            data, src = await self.banners.make(m, public=public)
        except Exception as e:  # noqa: BLE001 - a banner never stops a post
            log.info("banner %s: %s", m.get("id"), e)
            return None, "", ""
        import hashlib
        key = "banner:" + hashlib.sha1(data).hexdigest()[:16] if data else ""
        _ = img
        return data, key, src

    # ------------------------------------------------------------------ a block
    async def _place_stream(self, t: dict, pid: int, coll: dict | None, bridge: bool) -> int:
        tkey, chat = t["key"], t["chat_id"]
        mem = self.members(t, pid)
        if not mem:
            return 0
        placed = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
        srcs = self.sources([m["id"] for m in mem])
        dd = getattr(self.hub, "dedupe", None)
        if dd is not None and dd.on():                      # 2.40.0: twins never go out (and never make a block go again)
            tw = dd.twins_among(tkey, [x["id"] for x in srcs]) - placed
            srcs = dd.unique(t, [s for s in srcs if s["id"] not in tw], prefer=placed)
        todo = [s for s in srcs if s["id"] not in placed]
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        in_v = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")} if tkey != "v" else set()
        can = [s for s in srcs if s["file_row"] or s["id"] in in_v or (bridge and s["src"] == "grp")]
        if not can:
            return 0
        if post and not todo:
            return 0
        old = self._block_msgs(tkey, pid) if post else []
        if post:                                           # something new: the whole block again, in order, at the end
            self._forget_block(tkey, pid)
        n = await self._send_block(t, pid, mem, coll, srcs, bridge)
        if old:
            await self._delete_many(chat, old)
        await self._touch_head(t, mem[0]["id"])
        self._toc_dirty(tkey)
        return n

    async def _send_block(self, t: dict, pid: int, mem: list[dict], coll: dict | None, srcs: list[dict], bridge: bool) -> int:
        tkey, chat = t["key"], t["chat_id"]
        thread = self.thread_for(t, "series" if mem[0]["type"] == "series" else "movie", mem[0]["id"])
        await self._ensure_head(t, mem[0]["id"], thread)
        n = 0
        first_post = 0
        by_movie: dict[int, list] = {}
        for s in srcs:
            by_movie.setdefault(s["movie_id"], []).append(s)
        for i, m in enumerate(mem):
            files = by_movie.get(m["id"], [])
            if not files:
                continue                                      # a movie of the collection without files: no block
            cap, overflow = self.smart_caption(t, m, coll, i, mem)
            data, key, _src = await self.title_banner(t, m)
            from .movies.tmdb import img
            url = img(m["poster"], "w500") if m.get("poster") and data is None else ""
            msg = await self.send_photo(t, data=data, url=url, caption=cap, key=key, thread=thread)
            bid = int((msg or {}).get("message_id") or 0)
            if not bid:
                continue
            if not first_post:
                first_post = bid
                self.db.x("INSERT OR REPLACE INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated,sig) VALUES(?,?,?,?,?,0,?,?)",
                          (tkey, pid, chat, thread, bid, time.time(), "photo"), mark_dirty=False)
            else:
                self._extra(tkey, pid, bid, "banner")
            if overflow:
                om = await self.send(chat, "sendMessage", text=overflow, parse_mode="HTML", disable_web_page_preview=True,
                                     disable_notification=True, **({"message_thread_id": thread} if thread else {}))
                self._extra(tkey, pid, int(om.get("message_id") or 0), "overview")
            if m["type"] == "series":
                seasons: dict[int, list] = {}
                for s in files:
                    seasons.setdefault(int(s["season"] or 0), []).append(s)
                for sn in sorted(seasons):
                    hid = await self._season_head(t, m, sn, len({x["episode"] for x in seasons[sn]}), thread)
                    if hid:
                        self.db.x("INSERT OR REPLACE INTO vp_seps(tkey,movie_id,label,msg_id) VALUES(?,?,?,?)",
                                  (tkey, pid, F.esc(f"{m['id']}:{sn}"), hid), mark_dirty=False)
                    n += await self._send_files(t, pid, m, seasons[sn], thread, bridge, f"עונה {sn}" if sn else "מיוחדים")
            else:
                n += await self._send_files(t, pid, m, files, thread, bridge, "")
        return n

    def _extra(self, tkey: str, pid: int, msg_id: int, kind: str) -> None:
        if msg_id:
            self.db.x("INSERT OR IGNORE INTO vp_extra_msgs(tkey,movie_id,msg_id,kind) VALUES(?,?,?,?)", (tkey, pid, msg_id, kind),
                      mark_dirty=False)

    async def _season_head(self, t: dict, m: dict, season: int, n_eps: int, thread: int) -> int:
        """The season's opening message: its TMDB poster (kept), number, year, how many episodes."""
        info = await self._season_info(m, season)
        year = (info.get("air_date") or "")[:4]
        eps = info.get("episodes") or n_eps
        label = "מיוחדים" if not season else f"עונה {season}"
        cap = f"📺 <b>{esc(m['title'])}</b> · {label}" + (f" · {year}" if year else "") + (f" · {eps} פרקים" if eps else "")
        poster = info.get("poster_path") or ""
        from .movies.tmdb import img
        try:
            if poster:
                r = await self.send_photo(t, url=img(poster, "w342"), caption=cap, thread=thread)
            else:
                r = await self.send(t["chat_id"], "sendMessage", text=f"━━━━  {cap}  ━━━━", parse_mode="HTML",
                                    disable_notification=True, **({"message_thread_id": thread} if thread else {}))
        except TGError as e:
            if e.code == 429:
                raise
            r = await self.send(t["chat_id"], "sendMessage", text=f"━━━━  {cap}  ━━━━", parse_mode="HTML",
                                disable_notification=True, **({"message_thread_id": thread} if thread else {}))
        return int((r or {}).get("message_id") or 0)

    async def _season_info(self, m: dict, season: int) -> dict:
        key = f"season:{m.get('tmdb_id')}:{season}"
        raw = self.db.meta_get(key, "")
        if raw:
            try:
                return json.loads(raw)
            except ValueError:
                pass
        tm = self.hub.movies.tmdb() if m.get("tmdb_id") else None
        if tm is None:
            return {}
        try:
            d = await tm.get(f"/tv/{int(m['tmdb_id'])}/season/{int(season)}", language="he-IL")
        except Exception:  # noqa: BLE001
            return {}
        info = {"air_date": d.get("air_date") or "", "episodes": len(d.get("episodes") or []), "poster_path": d.get("poster_path") or ""}
        self.db.meta_set(key, json.dumps(info))
        return info

    async def _send_files(self, t: dict, pid: int, m: dict, files: list[dict], thread: int, bridge: bool, label: str) -> int:
        """Each file its own message, in order (the list is already sorted: episode, then quality). Runs of copies from
        the same chat with rising message ids go in one copyMessages call (up to 100; keeps the order). 2.40.0: also
        into a topic (copyMessages takes message_thread_id; the 2.39 note that it doesn't was wrong)."""
        tkey, chat = t["key"], t["chat_id"]
        plan = []                                           # (source, (from_chat, msg_id) | None)
        for s in files:
            src = None
            if tkey != "v":
                src = self.v_copy(s["id"])
            plan.append((s, src))
        n = 0
        i = 0
        while i < len(plan):
            s, src = plan[i]
            run = [plan[i]]
            if src is not None and (not thread or features.on("vault_batch_copy")) and features.on("smart_posts"):
                j = i + 1
                while j < len(plan) and len(run) < 100 and plan[j][1] is not None and plan[j][1][0] == src[0] \
                        and plan[j][1][1] > run[-1][1][1]:
                    run.append(plan[j])
                    j += 1
            if len(run) > 1:
                got = await self._copy_many(chat, src[0], [x[1][1] for x in run], thread)
                if got is not None:
                    for (s2, _src2), mid in zip(run, got):
                        if mid:
                            self._file_row(tkey, s2, pid, chat, mid, label)
                            n += 1
                    i += len(run)
                    continue
                run = [plan[i]]                           # the batch was taken back: this file goes alone
            try:
                mid = await self._copy_file(t, s, 0, thread, bridge, m)
            except Exception as e:  # noqa: BLE001
                if isinstance(e, TGError) and e.code == 429:
                    raise
                log.info("stream file %s: %s", s["id"], e)
                mid = 0
            if mid:
                self._file_row(tkey, s, pid, chat, mid, label)
                n += 1
            i += 1
        return n

    def _file_row(self, tkey: str, s: dict, pid: int, chat: int, mid: int, label: str) -> None:
        self.db.x("INSERT OR REPLACE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES(?,?,?,?,?,?,?,?)",
                  (tkey, s["id"], s["movie_id"], pid, chat, mid, label, time.time()), mark_dirty=False)

    async def _copy_many(self, chat: int, from_chat: int, ids: list[int], thread: int = 0) -> list[int] | None:
        """-> the new ids in order, or None: Telegram skipped one (which one is unknown), so what it did copy is
        deleted again and the files go one by one (never a copy without its record)."""
        await self._check_owner_only(chat)
        await self._pace(chat)
        await self.global_bucket.acquire()
        p = {"chat_id": chat, "from_chat_id": from_chat, "message_ids": ids, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        try:
            r = await self.hub.tg.call("copyMessages", **p)
        except TGError as e:
            if e.code == 429 and e.retry_after and e.retry_after <= 300:
                await asyncio.sleep(e.retry_after + 0.5)
                r = await self.hub.tg.call("copyMessages", **p)
            else:
                raise
        out = [int((x or {}).get("message_id") or 0) for x in (r or [])] if isinstance(r, list) else []
        if len(out) == len(ids) and all(out):
            return out
        got = [m for m in out if m]
        if got:
            await self._delete_many(chat, got)
        return None

    # ------------------------------------------------------------------ headers of genres / categories
    def head_label(self, t: dict, mid: int) -> str:
        """The header a block goes under (stream targets that group): a genre channel by the title's first chosen
        genre, the adult vault (a channel) by the title's first category. '' = no header."""
        from .movies import genres as G
        if t["key"] == "a" and not t.get("topics"):
            ad = getattr(self.hub, "adult", None)
            if ad is None:
                return ""
            from .movies.adult import TIER_ID, first_tier
            tier = first_tier(ad.title_tiers(mid))
            return G.ADULT_NAMES[TIER_ID[tier]] if tier else "כללי"
        if t.get("ctype") == "channel" and t.get("genres"):
            filled = self.db.meta_get(f"gc:filled:{t['chat_id']}", "")
            if filled:
                try:
                    if float(filled) < float((self.db.one("SELECT added FROM movies WHERE id=?", (mid,)) or {"added": 0})["added"] or 0):
                        return "🆕 חדשים"                    # came after the first fill: the "new" stream
                except (TypeError, ValueError):
                    pass
            gs = {r["genre"] for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))}
            for g in t["genres"]:
                if g in gs:
                    return G.name(g)
            return ""
        return ""

    async def _ensure_head(self, t: dict, mid: int, thread: int) -> int:
        label = self.head_label(t, mid)
        if not label:
            return 0
        r = self.db.one("SELECT msg_id FROM vp_heads WHERE tkey=? AND label=?", (t["key"], label))
        if r:
            return r["msg_id"]
        icon = "🔞" if t["key"] == "a" else "🎭"
        m = await self.send(t["chat_id"], "sendMessage", text=f"{icon} <b>{esc(label)}</b>", parse_mode="HTML", disable_notification=True,
                            **({"message_thread_id": thread} if thread else {}))
        hid = int(m.get("message_id") or 0)
        self.db.x("INSERT OR REPLACE INTO vp_heads(tkey,label,msg_id,count) VALUES(?,?,?,0)", (t["key"], label, hid), mark_dirty=False)
        return hid

    async def _touch_head(self, t: dict, mid: int) -> None:
        """The header's count, edited (never re-sent)."""
        label = self.head_label(t, mid)
        if not label:
            return
        r = self.db.one("SELECT msg_id, count FROM vp_heads WHERE tkey=? AND label=?", (t["key"], label))
        if not r:
            return
        n = sum(1 for p in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=?", (t["key"],))
                if p["movie_id"] > 0 and self.head_label(t, p["movie_id"]) == label)
        if n == r["count"]:
            return
        icon = "🔞" if t["key"] == "a" else "🎭"
        try:
            await self._pace(t["chat_id"])
            await self.hub.tg.call("editMessageText", chat_id=t["chat_id"], message_id=r["msg_id"],
                                   text=f"{icon} <b>{esc(label)}</b> · {n:,} כותרים", parse_mode="HTML")
        except TGError as e:
            if "not modified" not in (e.description or ""):
                log.info("head edit: %s", e)
        self.db.x("UPDATE vp_heads SET count=? WHERE tkey=? AND label=?", (n, t["key"], label), mark_dirty=False)

    # ------------------------------------------------------------------ the pinned table of contents
    def _toc_dirty(self, tkey: str) -> None:
        self.__dict__.setdefault("_toc_due", set()).add(tkey)

    def toc_pages(self, t: dict) -> list[str]:
        """Every title of the target, by genre (or category) and letter, each a link to its block."""
        from .vault_posts import link
        from .movies import genres as G
        rows = self.db.q("SELECT p.movie_id, p.post_id, p.thread, m.title, m.type FROM vp_posts p LEFT JOIN movies m ON m.id=p.movie_id "
                         "WHERE p.tkey=? AND p.movie_id>0", (t["key"],))
        groups: dict[str, list] = {}
        for r in rows:
            label = self.head_label(t, r["movie_id"]) or ("📺 סדרות" if r["type"] == "series" else "🎬 סרטים")
            groups.setdefault(label, []).append(r)
        order = [G.name(g) for g in (t.get("genres") or []) if G.name(g)]
        labels = sorted(groups, key=lambda x: (order.index(x) if x in order else 999, x))
        pages, cur = [], f"📑 <b>תוכן עניינים</b> · {len(rows):,} כותרים"
        for label in labels:
            items = sorted(groups[label], key=lambda r: sort_name(r["title"] or ""))
            block = f"\n\n<b>{esc(label)}</b>"
            letter = ""
            for r in items:
                first = first_letter(r["title"] or "")
                if first != letter:
                    letter = first
                    block += f"\n<b>{esc(letter)}</b> "
                block += f'<a href="{link(t["chat_id"], 0, r["post_id"])}">{esc((r["title"] or "")[:40])}</a> · '
            for line in block.split("\n"):
                if F.visible_len(cur) + F.visible_len(line) + 1 > TOC_MAX:
                    pages.append(cur)
                    cur = "📑 <b>תוכן עניינים (המשך)</b>"
                cur += "\n" + line
        pages.append(cur)
        return pages

    async def update_toc(self, t: dict) -> int:
        """Edits the pinned table(s) of contents; a page that does not exist yet is sent and pinned. -> edits."""
        import hashlib
        pages = self.toc_pages(t)
        sig = hashlib.sha1("".join(pages).encode()).hexdigest()[:16]
        r = self.db.one("SELECT * FROM vp_toc WHERE tkey=?", (t["key"],))
        ids = json.loads(r["msg_ids"]) if r else []
        if r and r["sig"] == sig:
            return 0
        n = 0
        for i, text in enumerate(pages):
            if i < len(ids):
                await self._pace(t["chat_id"])
                try:
                    await self.hub.tg.call("editMessageText", chat_id=t["chat_id"], message_id=ids[i], text=text, parse_mode="HTML",
                                           disable_web_page_preview=True)
                    n += 1
                    continue
                except TGError as e:
                    if "not modified" in (e.description or ""):
                        continue
            m = await self.send(t["chat_id"], "sendMessage", text=text, parse_mode="HTML", disable_web_page_preview=True,
                                disable_notification=True)
            mid = int(m.get("message_id") or 0)
            if i < len(ids):
                ids[i] = mid
            else:
                ids.append(mid)
            if i == 0 and mid:
                try:
                    await self.hub.tg.call("pinChatMessage", chat_id=t["chat_id"], message_id=mid, disable_notification=True)
                except TGError as e:
                    log.info("toc pin: %s", e)
            n += 1
        self.db.x("INSERT OR REPLACE INTO vp_toc(tkey,msg_ids,sig,updated) VALUES(?,?,?,?)", (t["key"], json.dumps(ids), sig, time.time()),
                  mark_dirty=False)
        return n

    async def flush_tocs(self) -> int:
        due = self.__dict__.setdefault("_toc_due", set())
        n = 0
        for tkey in list(due):
            due.discard(tkey)
            t = self.target(tkey)
            if t is not None and t.get("layout") == "stream":
                try:
                    n += await self.update_toc(t)
                except TGError as e:
                    log.info("toc %s: %s", tkey, e)
        return n


def sort_name(title: str):
    """א–ת first, then A–Z, then the rest."""
    import re
    t = (title or "").strip()
    if re.match(r"[֐-׿]", t):
        return (0, t)
    if re.match(r"[A-Za-z]", t):
        return (1, t.lower())
    return (2, t)


def first_letter(title: str) -> str:
    t = (title or "").strip()
    return t[:1].upper() if t else "#"
