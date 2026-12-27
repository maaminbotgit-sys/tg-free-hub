"""2.51.1 title_conflict_he: files that were put under the wrong title because the group's caption named another title.

A file whose own name is a Hebrew title (say an episode of a TV show) posted with a caption that names a film, with not
one word in common, was put under the film. The parser now goes by the file's name in that case. Many groups put their
own name at the start of every file ("זירה מדינה ...", "נתי מדיה ..."): those words are learned per group (a word or two
that starts many files of the group, followed by many different names) and are not taken as part of the title.
This pass, once after the update, finds the files that were already put under the caption's title:

* the file is taken off that title (its copies the bot put in the storage places are deleted, the post is refreshed),
* and goes into the catalog again, where it now gets the title its own name says.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import features
from .movies import parse as P
from .telegram import TGError

log = logging.getLogger("hub.titlefix")

KEY = "title_conflict_he"
DONE = "titlefix:v2"
CHUNK = 3000
SCHEMA = """
CREATE TABLE IF NOT EXISTS group_tags(chat_id INTEGER PRIMARY KEY, tags TEXT NOT NULL DEFAULT '[]', learned REAL NOT NULL DEFAULT 0);
"""
TAG_MIN = 8                      # files that start with it
TAG_SHARE = 0.2                  # of the group's files
TAG_KINDS = 4                    # different names after it
LEARN_EVERY = 86400


def hide_empty(db, ids: list[int] | None = None) -> int:
    """2.51.5: a title with no file left (its only file was put under it by mistake and moved) still showed in the
    catalog and on the home banner, with nothing to send or play. It is hidden like a title whose group was switched off
    (hidden=2), and comes back by itself when a file of it arrives. -> how many."""
    q = ("UPDATE movies SET n_sources=0, hidden=2 WHERE hidden=0 AND NOT EXISTS "
         "(SELECT 1 FROM movie_sources s WHERE s.movie_id=movies.id)")
    if ids is not None:
        ids = [int(i) for i in ids if i]
        if not ids:
            return 0
        q += f" AND id IN ({','.join('?' * len(ids))})"
    with db._lock:
        cur = db.conn.execute(q, tuple(ids or ()))
        if not getattr(db, "_batch", 0):
            db.conn.commit()
        n = int(cur.rowcount or 0)
    if n:
        db.dirty = True
    return n


class TitleFix:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.db.conn.executescript(SCHEMA)
        self.sleep = asyncio.sleep
        self._tags: dict[int, list] = {}

    # ------------------------------------------------------------------ the groups' own tags
    def tags_for(self, chat: int) -> list:
        chat = int(chat)
        if chat not in self._tags:
            r = self.db.one("SELECT tags FROM group_tags WHERE chat_id=?", (chat,))
            try:
                self._tags[chat] = [tuple(t) for t in json.loads(r["tags"])] if r else []
            except (TypeError, ValueError):
                self._tags[chat] = []
        return self._tags[chat]

    @staticmethod
    def find_tags(names: list[str]) -> list[tuple]:
        """The word or two that start many of these file names, each followed by many different names."""
        firsts: dict[tuple, set] = {}
        total = 0
        for n in names:
            w = [P.norm(x) for x in P.file_he_words(n)]
            raw = [x for x in w if x]
            if len(raw) < 2:
                continue
            total += 1
            for k in (1, 2):
                if len(raw) > k:
                    firsts.setdefault(tuple(raw[:k]), set()).add(" ".join(raw[k:k + 2]))
        if not total:
            return []
        out = []
        for k in (2, 1):
            for tag, rests in sorted(firsts.items(), key=lambda kv: -len(kv[1])):
                if len(tag) != k or len(rests) < TAG_KINDS:
                    continue
                n = sum(1 for nm in names if tuple(P.norm(x) for x in P.file_he_words(nm)[:k]) == tag)
                if n < TAG_MIN or n < total * TAG_SHARE:
                    continue
                if k == 1 and any(t[0] == tag[0] for t in out):
                    continue                                 # its two-word tag is there already
                if k == 1 and n < max(2 * TAG_MIN, total * 0.3):
                    continue                                 # one word: only when it really is on most files
                out.append(tag)
        return out[:3]

    def learn(self, chat: int) -> list:
        rows = self.db.q_side("SELECT file_name FROM tg_messages WHERE chat_id=? AND file_name!='' ORDER BY msg_id DESC LIMIT 4000",
                              (int(chat),))
        tags = self.find_tags([r["file_name"] for r in rows])
        self.db.x("INSERT OR REPLACE INTO group_tags(chat_id, tags, learned) VALUES(?,?,?)",
                  (int(chat), json.dumps([list(t) for t in tags], ensure_ascii=False), time.time()), mark_dirty=False)
        self._tags[int(chat)] = tags
        return tags

    def learn_all(self) -> int:
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(tg_messages)")}
        if "file_name" not in cols:
            return 0
        n = 0
        old = time.time() - LEARN_EVERY
        known = {int(r["chat_id"]): float(r["learned"]) for r in self.db.q("SELECT chat_id, learned FROM group_tags")}
        for r in self.db.q_side("SELECT DISTINCT chat_id FROM tg_messages WHERE file_name!=''"):
            chat = int(r["chat_id"])
            if known.get(chat, 0) > old:
                continue
            if self.learn(chat):
                n += 1
        return n

    def candidates(self) -> list[dict]:
        """Group files whose Hebrew file name and Hebrew caption name two different things, and that sit under the
        caption's title."""
        out = []
        last = 0
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(tg_messages)")}
        if "file_name" not in cols:
            return out
        while True:
            rows = self.db.q_side(
                "SELECT s.id sid, s.movie_id, t.rowid rid, t.chat_id, t.msg_id, t.ts, t.text, t.kind, t.file_name, t.size, t.mime, "
                "t.duration, t.sender_id, t.reply_to, t.doc_id, t.grouped_id, t.width, t.height, m.title, m.title_en "
                "FROM movie_sources s JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id JOIN movies m ON m.id=s.movie_id "
                "WHERE s.src='grp' AND s.id>? ORDER BY s.id LIMIT ?", (last, CHUNK))
            if not rows:
                break
            for r in rows:
                last = int(r["sid"])
                fn, cap = P.digits(r["file_name"] or ""), P.digits(r["text"] or "")
                if not (P._HEB.search(fn) and P._HEB.search(cap)):
                    continue
                ct = P.from_caption(cap)
                fw = P.caption_conflict(fn, ct, self.tags_for(r["chat_id"]))
                if not fw:
                    continue
                if P._he_words(" ".join(fw)) & P._he_words(r["title"] or ""):
                    continue                                 # already under the file's own title
                out.append(dict(r))
            if len(rows) < CHUNK:
                break
        return out

    async def fix_one(self, r: dict) -> int:
        """-> how many storage copies were deleted."""
        tg = self.hub.tg
        gone = 0
        for f in self.db.q("SELECT chat_id, msg_id FROM vp_files WHERE source_id=?", (r["sid"],)):
            try:
                await tg.call("deleteMessage", chat_id=f["chat_id"], message_id=f["msg_id"])
                gone += 1
            except TGError as e:
                log.info("title fix delete %s/%s: %s", f["chat_id"], f["msg_id"], e)
            await self.sleep(0.05)
        self.db.x("DELETE FROM vp_files WHERE source_id=?", (r["sid"],), mark_dirty=False)
        self.db.x("DELETE FROM movie_sources WHERE id=?", (r["sid"],))
        old = int(r["movie_id"])
        self.db.x("UPDATE movies SET n_sources=(SELECT COUNT(*) FROM movie_sources WHERE movie_id=?) WHERE id=?", (old, old))
        hide_empty(self.db, [old])                           # 2.51.5: a title left with no file is not shown
        posts = getattr(self.hub, "vault_posts", None)
        if posts is not None and hasattr(posts, "touch"):
            posts.touch(old)                                 # its post is brought up to date (the wrong file gone)
        cat = getattr(self.hub, "movies", None)
        if cat is not None and hasattr(cat, "_from_group_row"):
            with self.db._lock:
                cur = self.db.conn.cursor()
                try:
                    cat._from_group_row(cur, r)              # again, with the file's own title now
                except Exception as e:  # noqa: BLE001
                    log.info("title fix catalog %s: %s", r["sid"], e)
                self.db.conn.commit()
        return gone

    async def run(self, say=None) -> dict:
        out = {"files": 0, "copies": 0}
        if not features.on(KEY):
            return out
        await asyncio.to_thread(self.learn_all)                 # the groups' own tags first
        rows = await asyncio.to_thread(self.candidates)
        for i, r in enumerate(rows):
            out["copies"] += await self.fix_one(r)
            out["files"] += 1
            if say is not None and i % 10 == 0:
                await say(f"🧹 מתקן קבצים ששויכו לכותר הלא נכון: {i + 1} מתוך {len(rows)}")
        self.db.meta_set(DONE, "1")
        return out

    async def loop(self) -> None:
        await self.sleep(300)
        while True:
            try:
                n = await asyncio.to_thread(hide_empty, self.db)      # 2.51.5: titles whose files all went elsewhere
                if n:
                    log.info("empty titles hidden: %d", n)
                if features.on(KEY):
                    if self.db.meta_get(DONE, "") != "1":
                        await self._fix_and_tell()
                    else:
                        await asyncio.to_thread(self.learn_all)   # new groups and new names, once a day each
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("title fix: %s", e)
            await self.sleep(6 * 3600)

    async def _fix_and_tell(self) -> None:
        res = await self.run()
        if res["files"]:
            say = getattr(getattr(self.hub, "perf", None), "_say", None)
            if say:
                await say(f"🧹 {res['files']} קבצים היו משויכים לכותר הלא נכון (שם הקובץ אמר דבר אחד והכיתוב דבר אחר). "
                          f"הם עברו לכותר הנכון, ו-{res['copies']} עותקים שלהם נמחקו מהמחסן.")
