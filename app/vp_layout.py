"""2.40.3 posts_flat: how a title looks in the storage group, a genre group and the private groups (not a channel, which
already sends one block in order).

  movie       the post (banner + details + the table of contents of its copies, when there are 2 or more), then the files
              one after the other, in order. No file is a reply ("tag") to the post any more.
  series      a post for EVERY SEASON (banner + details + "📺 עונה 2" + that season's table of contents), then its
              episodes one after the other, in order.
  collection  the collection's post (+ its table of contents), then for every movie its banner and its files.
The table of contents is inside the post itself (links to each file). When it can't all fit (a season with very many
copies), the overview is cut first; what still doesn't fit goes to one message of its own after the post.

A file that comes later (a new episode found today) goes at the end of the topic, under nothing; the table of contents
links to it at once, and "🔁 סידור מחדש" (or the background sweep) sends the title again in order and deletes the old
messages. Posts made before 2.40.3 (layout 1: files as replies, a table of contents as the first reply, season
stickers) are rebuilt this way by app/vault_relayout.py, slowly, in the background.
"""
from __future__ import annotations

import hashlib
import logging
import time

from . import features
from . import vp_format as F
from .telegram import TGError

log = logging.getLogger("vault.layout")

LAYOUT_FLAT = 2
TOC_KIND = "toc:"            # vp_extra_msgs.kind of a table of contents that didn't fit in its post ("toc:<label>")
LAYOUT_SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_trash(            -- old copies of a file that moved to another post: deleted in the background
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY(chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS vp_resort(           -- flat posts a later file came into (not one block any more): sent again in order
  tkey TEXT NOT NULL, movie_id INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY(tkey, movie_id)
);
"""


def _hsize(n: int) -> str:
    n = int(n or 0)
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f}GB"
    return f"{n / (1 << 20):.0f}MB"


class LayoutMixin:
    """Mixed into vault_posts.TitlePosts."""

    # ------------------------------------------------------------------ schema / switch
    def _layout_schema(self) -> None:
        with self.db._lock:
            self.db.conn.executescript(LAYOUT_SCHEMA)
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(vp_posts)")}
            if "layout" not in have:                                  # 1: before 2.40.3 (replies), 2: flat
                self.db.conn.execute("ALTER TABLE vp_posts ADD COLUMN layout INTEGER NOT NULL DEFAULT 1")
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(vp_seps)")}
            for col, ddl in (("csig", "TEXT NOT NULL DEFAULT ''"), ("sig", "TEXT NOT NULL DEFAULT ''")):
                if col not in have:
                    self.db.conn.execute(f"ALTER TABLE vp_seps ADD COLUMN {col} {ddl}")
            self.db.conn.commit()

    def flat(self, t: dict | None) -> bool:
        return bool(t) and features.on("posts_flat") and t.get("layout") != "stream"

    def flat_post(self, t: dict | None, post) -> bool:
        """This post is in the flat layout (made with 2.40.3, or rebuilt). A post made before stays as it was until the
        background rebuild (app/vault_relayout.py) or 🔁 gets to it."""
        if not self.flat(t):
            return False
        if post is None:
            return True
        try:
            return int(post["layout"] or 1) == LAYOUT_FLAT
        except (KeyError, IndexError, TypeError):
            return False

    @staticmethod
    def season_post_kind(kind: str, pid: int) -> bool:
        return kind == "series" and pid > 0

    # ------------------------------------------------------------------ the table of contents (inside the post)
    def _toc_rows(self, t: dict, pid: int, mem: list[dict], label: str | None = None) -> list[dict]:
        rows = self.db.q("SELECT f.*, s.season, s.episode, s.part, s.quality, s.size, s.src AS s_src, s.chat_id AS s_chat, "
                         "s.msg_id AS s_msg FROM vp_files f JOIN movie_sources s ON s.id=f.source_id WHERE f.tkey=? AND f.post=?"
                         + (" AND f.label=?" if label is not None else ""), (t["key"], pid) + ((label,) if label is not None else ()))
        rows = [{**dict(r), "quality": self.quality_label({"quality": r["quality"], "src": r["s_src"], "chat_id": r["s_chat"],
                                                            "msg_id_src": r["s_msg"]})} for r in rows]
        order = {m["id"]: i for i, m in enumerate(mem)}
        d = F.direction()
        return sorted(rows, key=lambda r: F.file_key({**dict(r), "id": r["source_id"]}, order, d))

    def toc_groups(self, t: dict, pid: int, mem: list[dict], label: str | None = None) -> list[tuple[str, list[str]]]:
        """[(group head HTML or '', [link HTML, ...]), ...] in order."""
        from .vault_posts import esc, link
        chat = t["chat_id"]
        post = self.db.one("SELECT thread FROM vp_posts WHERE tkey=? AND movie_id=?", (t["key"], pid))
        thread = post["thread"] if post else 0
        rows = self._toc_rows(t, pid, mem, label)
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(r["label"] if label is None else "", []).append(r)
        out = []
        for lab, items in groups.items():
            links = []
            for r in items:
                if r["episode"]:
                    twin = sum(1 for x in items if x["episode"] == r["episode"]) > 1
                    txt = f"פ{r['episode']}" + (f" {r['quality']}" if twin and r["quality"] else "")
                else:
                    txt = (r["quality"] or "קובץ") + (f" · {_hsize(r['size'])}" if r["size"] else "")
                links.append(f'<a href="{link(chat, thread, r["msg_id"])}">{esc(txt)}</a>')
            head = ""
            if lab:
                head = esc(lab)
                if pid < 0:
                    mi = int(lab.split()[-1]) - 1 if lab.split()[-1].isdigit() else -1
                    if 0 <= mi < len(mem):
                        head += " · " + esc(mem[mi]["title"])
            out.append((head, links))
        return out

    @staticmethod
    def _toc_text(groups: list[tuple[str, list[str]]], n: int, title: str = "") -> str:
        lines = [f"📑 <b>{title or 'תוכן עניינים'}</b> · {n} קבצים"]
        for head, links in groups:
            lines.append((f"<b>{head}:</b> " if head else "") + " · ".join(links))
        return "\n".join(lines)

    def _fit(self, details_fn, groups: list[tuple[str, list[str]]], n: int, title: str = "") -> tuple[str, str]:
        """details_fn(limit) -> caption without the table of contents. -> (caption ≤ 1024, what didn't fit or '')."""
        if n < 2:                                                    # one file: no table of contents
            return details_fn(F.CAPTION_MAX), ""
        toc = self._toc_text(groups, n, title)
        room = F.CAPTION_MAX - F.visible_len(toc) - 2
        head_only = details_fn(1)                                     # the details with no overview at all
        if room >= F.visible_len(head_only):
            return details_fn(room) + "\n\n" + toc, ""
        # even without the overview the table of contents doesn't fit: as many links as fit, the rest after the post
        budget = F.CAPTION_MAX - F.visible_len(head_only) - 2 - 30
        kept: list[tuple[str, list[str]]] = []
        rest: list[tuple[str, list[str]]] = []
        used = F.visible_len(f"📑 {title or 'תוכן עניינים'} · {n} קבצים") + 1
        for head, links in groups:
            k, r = [], []
            for ln in links:
                w = F.visible_len(ln) + 3 + (F.visible_len(head) + 2 if head and not k else 0)
                if not rest and not r and used + w <= budget:
                    k.append(ln)
                    used += w
                else:
                    r.append(ln)
            if k:
                kept.append((head, k))
            if r:
                rest.append((head, r))
        cap = head_only + "\n\n" + self._toc_text(kept, n, title) + " …"
        more = sum(len(x[1]) for x in rest)
        return cap, self._toc_text(rest, more, "המשך תוכן העניינים")

    # ------------------------------------------------------------------ 2.42.1: counts instead of the table of contents
    @staticmethod
    def toc_on() -> bool:
        return features.on("posts_toc")

    def counts_line(self, t: dict, pid: int, mem: list[dict], label: str | None, season: str) -> str:
        """posts_toc off: how many files (and episodes, and which season) instead of a link to every file."""
        rows = self._toc_rows(t, pid, mem, label)
        n = len(rows)
        files = "קובץ אחד" if n == 1 else f"{n:,} קבצים"
        if season:
            eps = len({int(r["episode"]) for r in rows if r["episode"]})
            parts = [f"📺 <b>{season}</b>"]
            if eps:
                parts.append("פרק אחד" if eps == 1 else f"{eps:,} פרקים")
            return " · ".join(parts + [files])
        if not n:
            return ""
        if pid < 0:
            titles = len({int(r["movie_id"]) for r in rows})
            return f"📁 <b>{files}</b> · {titles:,} סרטים"
        return f"📁 <b>{files}</b>"

    # ------------------------------------------------------------------ captions of the flat posts
    def flat_caption(self, t: dict, pid: int, mem: list[dict], coll: dict | None, label: str = "") -> tuple[str, str]:
        """The caption of a post: a movie / a collection (label ''), or one season of a series (label "עונה N")."""
        m = mem[0]
        season = label if pid > 0 and m["type"] == "series" else ""
        line = "" if self.toc_on() else self.counts_line(t, pid, mem, label if season else None, season)

        def details(limit: int) -> str:
            """limit 1: only the head (no overview) - the least a post shows."""
            extra = (F.visible_len(line) + 4) if line else (len(season) + 8 if season else 0)
            if pid > 0 and features.on("smart_posts"):
                mm = {**m, "overview": ""} if limit <= 1 else m
                cap, _over = self.smart_caption(t, mm, coll, 0, mem, limit=F.CAPTION_MAX if limit <= 1 else max(60, limit - extra),
                                                force_cut=True)
            else:
                cap, _photo = self.caption(pid, mem, coll, 0, t)
                cap = cap.rsplit("\n\n📦", 1)[0]
                if limit <= 1 or F.visible_len(cap) > limit - extra:
                    cap = cap.split("\n\n", 1)[0]
            if line:                                            # 2.42.1: the counts (the season's line among them)
                cap += "\n\n" + line
            elif season:
                cap += f"\n\n📺 <b>{season}</b>"
            return cap
        if line or not self.toc_on():                            # no table of contents, nothing after the post
            return details(F.CAPTION_MAX), ""
        if season:
            groups = self.toc_groups(t, pid, mem, label)
            n = sum(len(g[1]) for g in groups)
            return self._fit(details, groups, n, f"פרקים ב{season}" if season != "מיוחדים" else "מיוחדים")
        groups = self.toc_groups(t, pid, mem, None)
        n = sum(len(g[1]) for g in groups)
        return self._fit(details, groups, n)

    # ------------------------------------------------------------------ a season's own post
    async def season_post(self, t: dict, pid: int, label: str, mem: list[dict], thread: int) -> int:
        """The post of one season (created once, not a reply to anything). -> its message id."""
        tkey, chat = t["key"], t["chat_id"]
        r = self.db.one("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=? AND label=?", (tkey, pid, label))
        if r:
            return r["msg_id"]
        cap, _rest = self.flat_caption(t, pid, mem, None, label)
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
                    log.info("season banner: %s", e)
                    m = None
        p = {"parse_mode": "HTML", "reply_markup": kb, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        if not m:
            _c, photo = self.caption(pid, mem, None, 0, t)
            if photo:
                try:
                    m = await self.send(chat, "sendPhoto", photo=photo, caption=cap, **p)
                except TGError as e:
                    log.info("season photo: %s", e)
        if not m:
            m = await self.send(chat, "sendMessage", text=cap, disable_web_page_preview=True, **p)
        mid = int((m or {}).get("message_id") or 0)
        self.db.x("INSERT OR REPLACE INTO vp_seps(tkey,movie_id,label,msg_id,csig,sig) VALUES(?,?,?,?,'',?)",
                  (tkey, pid, label, mid, "photo" if (m or {}).get("photo") is not None else "text"), mark_dirty=False)
        return mid

    # ------------------------------------------------------------------ bringing the captions up to date
    async def _edit_cap(self, chat: int, msg_id: int, sig: str, cap: str, kb: dict) -> None:
        await self._pace(chat)
        try:
            if sig == "photo":
                await self.hub.tg.call("editMessageCaption", chat_id=chat, message_id=msg_id, caption=cap, parse_mode="HTML",
                                       reply_markup=kb)
            else:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=cap, parse_mode="HTML",
                                       reply_markup=kb, disable_web_page_preview=True)
        except TGError as e:
            if "not modified" not in (e.description or ""):
                log.info("flat post edit: %s", e)

    async def _toc_rest(self, t: dict, pid: int, label: str, text: str, thread: int) -> None:
        """What didn't fit in the post: one message of its own (edited in place), deleted when it fits again."""
        tkey, chat = t["key"], t["chat_id"]
        kind = TOC_KIND + label
        row = self.db.one("SELECT msg_id FROM vp_extra_msgs WHERE tkey=? AND movie_id=? AND kind=?", (tkey, pid, kind))
        if not text:
            if row:
                await self._delete_many(chat, [row["msg_id"]])
                self.db.x("DELETE FROM vp_extra_msgs WHERE tkey=? AND movie_id=? AND kind=?", (tkey, pid, kind), mark_dirty=False)
            return
        if row:
            await self._pace(chat)
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=row["msg_id"], text=text, parse_mode="HTML",
                                       disable_web_page_preview=True)
                return
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return
                self.db.x("DELETE FROM vp_extra_msgs WHERE tkey=? AND movie_id=? AND kind=?", (tkey, pid, kind), mark_dirty=False)
        p = {"parse_mode": "HTML", "disable_web_page_preview": True, "disable_notification": True}
        if thread:
            p["message_thread_id"] = thread
        m = await self.send(chat, "sendMessage", text=text, **p)
        self._extra(tkey, pid, int(m.get("message_id") or 0), kind)

    async def _update_flat(self, t: dict, pid: int, mem: list[dict], coll: dict | None, thread: int, force: bool = True) -> bool:
        tkey, chat = t["key"], t["chat_id"]
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        if not post:
            return False
        kb = self.keyboard(tkey, pid)
        changed = False
        if pid > 0 and mem[0]["type"] == "series":
            for sep in self.db.q("SELECT * FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid)):
                cap, rest = self.flat_caption(t, pid, mem, coll, sep["label"])
                csig = hashlib.sha1((cap + rest).encode()).hexdigest()[:16]
                if not force and sep["csig"] == csig:
                    continue
                sig = sep["sig"] or (post["sig"] if sep["msg_id"] == post["post_id"] else "photo")
                await self._edit_cap(chat, sep["msg_id"], sig, cap, kb)
                await self._toc_rest(t, pid, sep["label"], rest, thread)
                self.db.x("UPDATE vp_seps SET csig=? WHERE tkey=? AND movie_id=? AND label=?", (csig, tkey, pid, sep["label"]),
                          mark_dirty=False)
                changed = True
            allsig = hashlib.sha1("|".join(r["csig"] for r in self.db.q(
                "SELECT csig FROM vp_seps WHERE tkey=? AND movie_id=? ORDER BY label", (tkey, pid))).encode()).hexdigest()[:16]
            self.db.x("UPDATE vp_posts SET toc_id=post_id, updated=?, csig=? WHERE tkey=? AND movie_id=?",
                      (time.time(), allsig or "x", tkey, pid), mark_dirty=False)
            return changed
        cap, rest = self.flat_caption(t, pid, mem, coll, "")
        csig = hashlib.sha1((cap + rest).encode()).hexdigest()[:16]
        if not force and post["csig"] == csig:
            return False
        await self._edit_cap(chat, post["post_id"], post["sig"], cap, kb)
        await self._toc_rest(t, pid, "", rest, thread)
        self.db.x("UPDATE vp_posts SET toc_id=post_id, updated=?, csig=? WHERE tkey=? AND movie_id=?", (time.time(), csig, tkey, pid),
                  mark_dirty=False)
        return True

    # ------------------------------------------------------------------ a file that is in this target under another post
    def elsewhere(self, tkey: str, pid: int, sids) -> dict[int, tuple[int, int]]:
        """source id -> (chat, msg) of its copy in this target under ANOTHER post (an episode that was a "movie" until
        2.40.3): the new post copies it from there (no account needed), and the old copy goes to the trash."""
        ids = [int(i) for i in sids]
        out: dict[int, tuple[int, int]] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            if not part:
                continue
            for r in self.db.q(f"SELECT source_id, chat_id, msg_id FROM vp_files WHERE tkey=? AND post!=? AND source_id IN "
                               f"({','.join('?' * len(part))})", (tkey, pid, *part)):
                out[int(r["source_id"])] = (int(r["chat_id"]), int(r["msg_id"]))
        return out

    def to_trash(self, chat: int, msg_id: int) -> None:
        if msg_id:
            self.db.x("INSERT OR IGNORE INTO vp_trash(chat_id,msg_id,at) VALUES(?,?,?)", (int(chat), int(msg_id), time.time()),
                      mark_dirty=False)

    # ------------------------------------------------------------------ a block that something else came into
    def scattered(self, tkey: str, pid: int) -> bool:
        """True when another title's messages are between this title's first and last message (a file that came later
        went to the end of the topic): the background sweep / 🔁 sends the title again in one block."""
        post = self.db.one("SELECT chat_id, thread, post_id FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        if not post:
            return False
        mine = [post["post_id"]] + [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))] \
            + [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))]
        lo, hi = min(mine), max(mine)
        other = self.db.one(
            "SELECT 1 FROM vp_files f JOIN vp_posts p ON p.tkey=f.tkey AND p.movie_id=f.post WHERE f.tkey=? AND f.post!=? "
            "AND f.chat_id=? AND p.thread=? AND f.msg_id>? AND f.msg_id<? LIMIT 1", (tkey, pid, post["chat_id"], post["thread"], lo, hi))
        if other:
            return True
        return bool(self.db.one("SELECT 1 FROM vp_posts WHERE tkey=? AND movie_id!=? AND chat_id=? AND thread=? AND post_id>? AND "
                                "post_id<? LIMIT 1", (tkey, pid, post["chat_id"], post["thread"], lo, hi)))

    # ------------------------------------------------------------------ 🔁 in the flat layout
    async def _reorder_flat(self, t: dict, pid: int) -> dict:
        """Everything of the title again, in order, in the flat layout (copied from the group itself, up to 100 at a
        time), then the old messages go. Also turns a post made before 2.40.3 into the new layout."""
        tkey, chat = t["key"], t["chat_id"]
        post = self.db.one("SELECT * FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
        if not post:
            return {"moved": 0}
        old_files = {r["source_id"]: dict(r) for r in self.db.q("SELECT * FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
        old_msgs = self._block_msgs(tkey, pid)
        mem = self.members(t, pid)
        if not mem:                                                     # nothing to show any more: only deleted
            self._forget_block(tkey, pid)
            await self._delete_many(chat, old_msgs)
            return {"moved": 0, "gone": True}
        kind = "series" if mem[0]["type"] == "series" else "movie"
        thread = self.thread_for(t, kind, mem[0]["id"])
        if hasattr(self, "no_topic") and self.no_topic(t, thread, pid):
            return {"moved": 0}                               # 2.51.4: not again into the forum's General
        coll = self.collection_of(mem[0]["id"]) if pid < 0 else None
        srcs = [s for s in self.sources([m["id"] for m in mem]) if s["id"] in old_files]
        self._forget_block(tkey, pid)
        first = self.label_of(pid, next((i for i, m in enumerate(mem) if srcs and m["id"] == srcs[0]["movie_id"]), 0), srcs[0], kind) \
            if srcs else ""
        newpost = await self._new_post(t, pid, mem, coll, thread, label=first)
        stickers = getattr(self.hub, "stickers", None)
        moved = 0
        plan = []                                                       # [(label, [source, ...]), ...]
        for s in srcs:
            mi = next((i for i, m in enumerate(mem) if m["id"] == s["movie_id"]), 0)
            label = self.label_of(pid, mi, s, kind)
            if plan and plan[-1][0] == label:
                plan[-1][1].append(s)
            else:
                plan.append((label, [s]))
        for label, items in plan:
            if label:
                await self._separator(t, pid, label, newpost, thread, stickers)
            i = 0
            while i < len(items):                                       # runs with rising old ids: one copyMessages
                run = [items[i]]
                while (i + len(run) < len(items) and len(run) < 100
                       and old_files[items[i + len(run)]["id"]]["msg_id"] > old_files[run[-1]["id"]]["msg_id"]):
                    run.append(items[i + len(run)])
                ids = [old_files[s["id"]]["msg_id"] for s in run]
                got = None
                caps = None
                if features.on("orig_captions"):                          # 2.49.0: each file its own caption
                    caps = [self.file_caption(s, next((m for m in mem if m["id"] == s["movie_id"]), mem[0])) for s in run]
                if len(run) > 1 and caps is None:
                    try:
                        got = await self._copy_many(chat, chat, ids, thread)
                    except TGError as e:
                        log.info("flat reorder batch: %s", e)
                        got = None
                if got is None:
                    got = []
                    for j, mid_old in enumerate(ids):
                        p = {"disable_notification": True}
                        if thread:
                            p["message_thread_id"] = thread
                        if caps is not None and caps[j]:
                            p["caption"] = caps[j]
                        try:
                            r = await self.send(chat, "copyMessage", from_chat_id=chat, message_id=mid_old, **p)
                            got.append(int((r or {}).get("message_id") or 0))
                        except TGError as e:
                            log.info("flat reorder copy: %s", e)
                            got.append(0)
                for s, new_id in zip(run, got):
                    if not new_id:
                        continue
                    self.db.x("INSERT OR REPLACE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) "
                              "VALUES(?,?,?,?,?,?,?,?)", (tkey, s["id"], s["movie_id"], pid, chat, new_id, label, time.time()),
                              mark_dirty=False)
                    if tkey == "v":
                        self.db.x("UPDATE vault_files SET msg_id=? WHERE ref=? AND msg_id=?",
                                  (new_id, f"src:{s['id']}", old_files[s["id"]]["msg_id"]), mark_dirty=False)
                    moved += 1
                i += len(run)
        copied = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
        keep = set()                                                   # a file that couldn't be copied keeps its old message
        for sid, r in old_files.items():
            if sid not in copied:
                keep.add(r["msg_id"])
                self.db.x("INSERT OR IGNORE INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) "
                          "VALUES(?,?,?,?,?,?,?,?)", (tkey, sid, r["movie_id"], pid, chat, r["msg_id"], r["label"], r["added"]),
                          mark_dirty=False)
        await self._update_post(t, pid, mem, coll, thread)
        await self._delete_many(chat, [m for m in old_msgs if m not in keep])
        return {"moved": moved, "kept": len(keep)}

    # ------------------------------------------------------------------ old copies and posts that are left over
    async def empty_trash(self, chat: int | None = None, limit: int = 500) -> int:
        rows = self.db.q("SELECT * FROM vp_trash" + (" WHERE chat_id=?" if chat else "") + " ORDER BY at LIMIT ?",
                         ((chat, limit) if chat else (limit,)))
        by_chat: dict[int, list[int]] = {}
        for r in rows:
            if self.db.one("SELECT 1 FROM vp_files WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"])):
                self.db.x("DELETE FROM vp_trash WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                continue                                              # still a file's copy: never deleted
            by_chat.setdefault(int(r["chat_id"]), []).append(int(r["msg_id"]))
        n = 0
        dd = getattr(self.hub, "dedupe", None)
        for c, ids in by_chat.items():
            if dd is not None:
                await dd.delete(c, ids)
            else:
                await self._delete_many(c, ids)
            for m in ids:
                self.db.x("DELETE FROM vp_trash WHERE chat_id=? AND msg_id=?", (c, m), mark_dirty=False)
            n += len(ids)
        return n

    def orphans(self, tkey: str, limit: int = 50) -> list[int]:
        """Posts of titles that have nothing to show any more (hidden, or every file moved to another title)."""
        out = []
        for r in self.db.q_side("SELECT p.movie_id FROM vp_posts p LEFT JOIN movies m ON m.id=p.movie_id WHERE p.tkey=? AND p.movie_id>0 "
                           "AND (m.id IS NULL OR m.hidden=1 OR NOT EXISTS (SELECT 1 FROM movie_sources s WHERE s.movie_id=p.movie_id)) "
                           "LIMIT ?", (tkey, int(limit))):
            out.append(int(r["movie_id"]))
        return out

    def owners_of_orphan(self, tkey: str, pid: int) -> list[int]:
        """The titles the files of an orphan post belong to now (an episode that moved to its series)."""
        return [int(r["movie_id"]) for r in self.db.q(
            "SELECT DISTINCT s.movie_id FROM vp_files f JOIN movie_sources s ON s.id=f.source_id WHERE f.tkey=? AND f.post=? "
            "AND s.movie_id!=?", (tkey, pid, pid))]

    async def drop_orphan(self, t: dict, pid: int) -> int:
        """Deletes an orphan post: its banner, season posts / separators and the rest of its messages. Files that moved
        to another title were copied there first (their old copies are in the trash); a file that is still only here
        (it belongs to nothing that could take it) is kept - never the last copy."""
        tkey, chat = t["key"], t["chat_id"]
        async with self._lock_for(tkey, pid):
            post = self.db.one("SELECT post_id, toc_id FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid))
            ids = [post["post_id"], post["toc_id"]] if post else []
            ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid))]
            ids += [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_extra_msgs WHERE tkey=? AND movie_id=?", (tkey, pid))]
            files = {r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))}
            ids = [i for i in dict.fromkeys(ids) if i and i not in files]
            with self.db.batch():
                self.db.x("DELETE FROM vp_posts WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
                self.db.x("DELETE FROM vp_seps WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
                self.db.x("DELETE FROM vp_extra_msgs WHERE tkey=? AND movie_id=?", (tkey, pid), mark_dirty=False)
            await self._delete_many(chat, ids)
            return len(ids)

    def mark_resort(self, tkey: str, pid: int) -> None:
        self.db.x("INSERT OR IGNORE INTO vp_resort(tkey,movie_id,at) VALUES(?,?,?)", (tkey, int(pid), time.time()), mark_dirty=False)
