"""2.51.6 trusted_groups: groups whose name says they are safe ("קרטל" by default). What they say a file is, is what it is.

* **Everything comes in.** Their files skip the review queue (a name is enough; the admin's own decisions and the
  content rules still count). Their whole history is read once (a full scan, both accounts), and a group of theirs
  that was never read is read first (the scan account's own groups too, before the 10 a round).
* **Their name wins for the twins.** The same file (the same Telegram file id) in another group, put under another
  title (the first group read decided until now), moves to the title the safe group gave it: its copies in the storage
  places are deleted and the posts of both titles are brought up to date.
* **Once, for what is already in:** a file of a safe group that sits under a title its own caption clearly says it is
  not (the twin of an earlier file decided it) is read again with the safe group's words, and its twins follow it.

The words are in the switch's settings (features cfg trusted_groups.words). Only the bot's own data changes.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata

from . import features
from .movies import parse as P
from .telegram import TGError

log = logging.getLogger("hub.trusted")

KEY = "trusted_groups"
WORDS = ["קרטל"]
FIX_DONE = "trusted:fix:v1"
EVERY = 6 * 3600
FIX_BATCH = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS trusted_fix(source_id INTEGER PRIMARY KEY, to_mid INTEGER NOT NULL, at REAL NOT NULL DEFAULT 0);
"""


def _plain(s: str) -> str:
    t = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"[\u0591-\u05c7]", "", t)


class TrustedGroups:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._ids: tuple[float, frozenset] = (0.0, frozenset())
        self.lock = asyncio.Lock()

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    @staticmethod
    async def sleep(s: float) -> None:
        await asyncio.sleep(s)

    # ------------------------------------------------------------------ who is safe
    @staticmethod
    def words() -> list[str]:
        w = features.cfg(KEY, "words", WORDS) or WORDS
        if isinstance(w, str):
            w = [x for x in re.split(r"[,\n]", w)]
        return [_plain(x).strip() for x in w if _plain(x).strip()]

    def is_name(self, title: str) -> bool:
        t = _plain(title)
        return bool(t) and any(w in t for w in self.words())

    def ids(self) -> frozenset:
        """The chat ids of the safe groups the bot has read (kept for 5 minutes)."""
        if not self.on():
            return frozenset()
        at, ids = self._ids
        if time.monotonic() - at < 300:
            return ids
        ids = frozenset(int(r["chat_id"]) for r in self.db.q("SELECT chat_id, title FROM tg_groups") if self.is_name(r["title"]))
        self._ids = (time.monotonic(), ids)
        return ids

    def changed(self) -> None:
        self._ids = (0.0, frozenset())

    def trusted(self, chat_id) -> bool:
        try:
            return int(chat_id) in self.ids()
        except (TypeError, ValueError):
            return False

    # ------------------------------------------------------------------ the twins (called by the catalog, in its lock)
    def twins_of(self, cur, doc: int, mid: int, own_ref: str = "") -> list[int]:
        """Sources of the same Telegram file under another title (not in a safe group: two safe groups never fight)."""
        if not doc:
            return []
        safe = self.ids()
        out = []
        q1 = ("SELECT s.id, s.chat_id, s.ref FROM tg_messages t JOIN movie_sources s ON s.chat_id=t.chat_id AND s.msg_id=t.msg_id "
              "AND s.src='grp' WHERE t.doc_id=? AND s.movie_id!=?")
        q2 = ("SELECT s.id, s.chat_id, s.ref FROM src_keep k JOIN movie_sources s ON s.chat_id=k.chat_id AND s.msg_id=k.msg_id "
              "AND s.src='grp' WHERE k.doc=? AND s.movie_id!=?")
        for q in (q1, q2):
            try:
                rows = cur.execute(q, (int(doc), int(mid))).fetchall()
            except Exception:  # noqa: BLE001 - no src_keep yet
                continue
            for r in rows:
                if r[2] != own_ref and int(r[1]) not in safe:
                    out.append(int(r[0]))
        return list(dict.fromkeys(out))

    def queue_twins(self, cur, doc: int, mid: int, own_ref: str = "") -> int:
        n = 0
        for sid in self.twins_of(cur, doc, mid, own_ref):
            cur.execute("INSERT OR REPLACE INTO trusted_fix(source_id, to_mid, at) VALUES(?,?,?)", (sid, int(mid), time.time()))
            n += 1
        return n

    # ------------------------------------------------------------------ moving a file to another title
    async def _drop_copies(self, sid: int) -> int:
        tg = self.hub.tg
        gone = 0
        for f in self.db.q("SELECT chat_id, msg_id FROM vp_files WHERE source_id=?", (sid,)):
            try:
                await tg.call("deleteMessage", chat_id=f["chat_id"], message_id=f["msg_id"])
                gone += 1
            except TGError as e:
                log.info("trusted delete %s/%s: %s", f["chat_id"], f["msg_id"], e)
            await self.sleep(0.05)
        self.db.x("DELETE FROM vp_files WHERE source_id=?", (sid,), mark_dirty=False)
        return gone

    def _after_move(self, old: int, new: int) -> None:
        from .title_fix import hide_empty
        for m in {old, new}:
            self.db.x("UPDATE movies SET n_sources=(SELECT COUNT(*) FROM movie_sources WHERE movie_id=?), "
                      "hidden=CASE WHEN hidden=2 AND ?=? THEN 0 ELSE hidden END WHERE id=?", (m, m, new, m))
        hide_empty(self.db, [old])
        posts = getattr(self.hub, "vault_posts", None)
        if posts is not None and hasattr(posts, "touch"):
            posts.touch(old)
            posts.touch(new)

    async def run_queue(self, limit: int = FIX_BATCH) -> int:
        """The twins wait in trusted_fix: each moves to the safe group's title. -> how many moved."""
        n = 0
        for r in self.db.q("SELECT source_id, to_mid FROM trusted_fix ORDER BY at LIMIT ?", (int(limit),)):
            sid, to = int(r["source_id"]), int(r["to_mid"])
            s = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (sid,))
            ok = self.db.one("SELECT 1 FROM movies WHERE id=?", (to,))
            if s is not None and ok and int(s["movie_id"]) != to:
                old = int(s["movie_id"])
                await self._drop_copies(sid)
                self.db.x("UPDATE movie_sources SET movie_id=? WHERE id=?", (to, sid))
                self._after_move(old, to)
                n += 1
            self.db.x("DELETE FROM trusted_fix WHERE source_id=?", (sid,), mark_dirty=False)
        if n:
            self.db.meta_set("trusted:moved", str(int(self.db.meta_get("trusted:moved", "0") or 0) + n))
        return n

    # ------------------------------------------------------------------ once: what is already in
    def _expected(self, r) -> dict:
        """What the safe group says this file is (the same reading as the catalog's, with its template)."""
        cat = self.hub.movies
        fname, cap = r["file_name"] or "", r["text"] or ""
        tags = cat._group_tags(r["chat_id"])
        tpl = getattr(cat, "templates", None)
        p = None
        if tpl is not None and features.on("group_templates") and cap:
            t = tpl.title_of(r["chat_id"], cap)
            if t and not P.caption_conflict(cat.admin.renamed(fname), t, tags):
                p = P.parse("", cat.admin.renamed(t))
        return p or P.parse(cat.admin.renamed(fname), cat.admin.renamed(cap), tags) or {}

    @staticmethod
    def _conflict(p: dict, m) -> bool:
        """The safe group's title and the title the file sits under clearly name two different things."""
        he, en = p.get("title_he") or "", p.get("title_en") or ""
        if he and P._HEB.search(m["title"] or "") and P.titles_conflict(he, m["title"] or ""):
            return True
        if en and (m["title_en"] or m["orig_title"]) and not P.same_words(en, m["title_en"] or "", m["orig_title"] or ""):
            return not (he and not P.titles_conflict(he, m["title"] or ""))
        return False

    def misplaced(self) -> list[dict]:
        safe = self.ids()
        if not safe or not self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tg_messages'"):
            return []
        marks = ",".join("?" * len(safe))
        rows = self.db.q_side(
            "SELECT s.id sid, s.movie_id, t.rowid rid, t.chat_id, t.msg_id, t.ts, t.text, t.kind, t.file_name, t.size, t.mime, "
            "t.duration, t.sender_id, t.reply_to, t.doc_id, t.grouped_id, t.width, t.height, m.title, m.title_en, m.orig_title "
            "FROM movie_sources s JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id JOIN movies m ON m.id=s.movie_id "
            f"WHERE s.src='grp' AND s.chat_id IN ({marks})", tuple(safe))
        out = []
        for r in rows:
            p = self._expected(r)
            if p and self._conflict(p, r):
                out.append(dict(r))
        return out

    async def fix_existing(self, say=None) -> dict:
        """-> {"files": read again, "twins": moved}."""
        out = {"files": 0, "twins": 0}
        cat = getattr(self.hub, "movies", None)
        rows = await asyncio.to_thread(self.misplaced) if cat is not None else []
        for i, r in enumerate(rows):
            old = int(r["movie_id"])
            await self._drop_copies(int(r["sid"]))
            self.db.x("DELETE FROM movie_sources WHERE id=?", (int(r["sid"]),))
            with self.db._lock:
                cur = self.db.conn.cursor()
                try:
                    cat._from_group_row(cur, r)                 # again, now as a safe group's file
                except Exception as e:  # noqa: BLE001
                    log.info("trusted read again %s: %s", r["sid"], e)
                self.db.conn.commit()
            new = self.db.one("SELECT movie_id FROM movie_sources WHERE ref=?", (f"g:{r['chat_id']}:{r['msg_id']}",))
            self._after_move(old, int(new["movie_id"]) if new else old)
            out["files"] += 1
            if say is not None and i % 20 == 0:
                await say(f"🛡 קבוצות בטוחות: מתקן קבצים {i + 1} מתוך {len(rows)}")
        # the twins of every safe file (the ones that came in before this version too)
        safe = self.ids()
        if safe:
            marks = ",".join("?" * len(safe))
            with self.db._lock:
                cur = self.db.conn.cursor()
                for s in cur.execute(f"SELECT s.movie_id, s.ref, t.doc_id FROM movie_sources s JOIN tg_messages t ON t.chat_id=s.chat_id "
                                     f"AND t.msg_id=s.msg_id WHERE s.src='grp' AND s.chat_id IN ({marks}) AND t.doc_id>0",
                                     tuple(safe)).fetchall():
                    self.queue_twins(cur, int(s[2]), int(s[0]), s[1])
                self.db.conn.commit()
        while True:
            n = await self.run_queue()
            out["twins"] += n
            if not n:
                break
        self.db.meta_set(FIX_DONE, "1")
        return out

    # ------------------------------------------------------------------ everything comes in
    def _admin(self) -> int:
        ids = sorted(self.hub.s.admin_ids) if getattr(self.hub.s, "admin_ids", None) else []
        return ids[0] if ids else 0

    async def read_all(self) -> int:
        """A safe group the bot never read is read (by the account that is in it); one that was read gets one full scan.
        -> how many started."""
        jobs = getattr(self.hub, "jobs", None)
        admin = self._admin()
        if jobs is None or not admin:
            return 0
        n = 0
        known = {int(r["chat_id"]) for r in self.db.q("SELECT chat_id FROM tg_groups")}
        off = set()
        src = getattr(self.hub, "sources", None)
        if src is not None and hasattr(src, "movies_off"):
            off = set(src.movies_off())                      # a group the admin switched off as a movie source stays off
        seen = set()
        for via, tgu in (("me", getattr(self.hub, "tguser", None)), ("scan", getattr(getattr(self.hub, "g2", None), "scan_user", None))):
            if tgu is None or not tgu.configured() or (via == "scan" and not features.on("scan_account")):
                continue
            try:
                dl = await tgu.list_groups(limit=800, scan=3000)
            except Exception as e:  # noqa: BLE001
                log.info("trusted dialogs %s: %s", via, e)
                continue
            for d in dl:
                chat = int(d["id"])
                if chat >= 0 or chat in seen or chat in known or chat in off or not self.is_name(d.get("title") or ""):
                    continue
                seen.add(chat)
                if self.db.meta_get(f"trusted:sync:{chat}", ""):
                    continue
                try:
                    jobs.start_sync(admin, str(chat), via=via)
                except Exception as e:  # noqa: BLE001
                    log.info("trusted sync %s: %s", chat, e)
                    continue
                self.db.meta_set(f"trusted:sync:{chat}", str(int(time.time())))
                n += 1
        g2 = getattr(self.hub, "g2", None)
        for chat in sorted(self.ids()):
            if chat in off or self.db.meta_get(f"trusted:full:{chat}", "") or g2 is None:
                continue
            if self.db.meta_get(f"fullscan:{chat}:complete", "") == "1":
                self.db.meta_set(f"trusted:full:{chat}", "done")
                continue
            try:
                g2.start_fullscan(admin, chat)
            except Exception as e:  # noqa: BLE001
                log.info("trusted full scan %s: %s", chat, e)
                continue
            self.db.meta_set(f"trusted:full:{chat}", str(int(time.time())))
            n += 1
        if n:
            self.changed()
        return n

    async def round(self, say=None) -> dict:
        out = {"started": 0, "files": 0, "twins": 0}
        if not self.on() or self.lock.locked():
            return out
        async with self.lock:
            self.changed()
            out["started"] = await self.read_all()
            if self.db.meta_get(FIX_DONE, "") != "1":
                f = await self.fix_existing(say)
                out["files"], out["twins"] = f["files"], f["twins"]
            else:
                out["twins"] = await self.run_queue()
        return out

    async def loop(self) -> None:
        await self.sleep(240)
        while True:
            try:
                await self.round()
                for _ in range(EVERY // 600):                   # the twins of new files move within 10 minutes
                    await self.sleep(600)
                    if self.on() and self.db.one("SELECT 1 FROM trusted_fix LIMIT 1"):
                        async with self.lock:
                            await self.run_queue()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("trusted groups: %s", e)
                await self.sleep(600)

    # ------------------------------------------------------------------ for /crew and /roles
    def names(self) -> list[str]:
        safe = self.ids()
        return [r["title"] or str(r["chat_id"]) for r in self.db.q("SELECT chat_id, title FROM tg_groups") if int(r["chat_id"]) in safe]

    def line(self) -> str:
        if not self.on():
            return ""
        names = self.names()
        moved = int(self.db.meta_get("trusted:moved", "0") or 0)
        w = " / ".join(f"\"{x}\"" for x in self.words())
        if not names:
            return f"🛡 קבוצות בטוחות (שם עם {w}): עוד לא נמצאו"
        shown = ", ".join(names[:4]) + (f" ועוד {len(names) - 4}" if len(names) > 4 else "")
        return f"🛡 קבוצות בטוחות (שם עם {w}): {shown} · {moved:,} קבצים תאומים עברו לשם שלהן"
