"""The movie catalog: every movie and series in the scanned groups and in the bot's library, in one place.

build()      reads new video messages (incremental, by row id) and groups them into titles. Fast, no network.
enrich()     TMDB: Hebrew title, overview, poster, backdrop, rating, genres. Then merges duplicates (same TMDB id).
ai_genres()  without TMDB: asks the AI router to sort titles into genres (cheap, free providers first).
send()       delivers a file to a user. Group files go through your own account to the bot once ("bridge"),
             after that they are sent straight from the bot's library.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import re
import tempfile
import time

from .. import files as filelib
from ..security import decrypt, encrypt
from ..telegram import TGError
from . import genres as G
from . import parse as P
from .tmdb import TMDB, TMDBError, img

log = logging.getLogger("movies")


def _feat_on(key: str) -> bool:
    from .. import features
    return features.on(key)


def _feat_cfg(key: str, field: str, default):
    from .. import features
    try:
        return features.cfg(key, field, default)
    except Exception:  # noqa: BLE001
        return default


TAG = re.compile(r"⟦gm:(-?\d+):(\d+)⟧")
TMDB_META = "tmdb_key_enc"
STORE_META = "movies_store"
# 20.1: 4K, 1440p, 1080p, 720p, 480p, lower, unknown
Q_RANK = {"4K": 8, "2160p": 8, "1440p": 7, "1080p": 6, "1080i": 6, "720p": 5, "576p": 4, "480p": 3, "360p": 2, "240p": 2, "": 0}
STRONG_VIDEO_WORDS = re.compile(r"1080p|720p|480p|2160p|4k|web-?dl|webrip|bluray|brrip|hdrip|x26[45]|hevc|מתורגם|מדובב|"
                                r"תרגום מובנה|כתוביות|סרט מלא|פרק \d", re.I)
MIN_DURATION = 240            # shorter videos are clips / trailers, not movies or episodes
MIN_SIZE = 20 * 2**20


class MovieError(Exception):
    """Safe to show to the user (Hebrew)."""


def _hsize(n: int) -> str:
    return filelib.human_size(n) if n else ""


class Movies:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.waiters: dict[tuple[int, int], list[asyncio.Future]] = {}
        self._thumb_sem: asyncio.Semaphore | None = None
        self._thumb_fail: dict[int, float] = {}
        self._build_lock = None
        self._store_build: asyncio.Task | None = None
        self._copying: set[int] = set()
        from . import watch_mode
        watch_mode.ensure_column(self.db)        # 2.40.4: TMDB's original language (watch_choice)
        from .personal import Personal
        self.personal = Personal(self)          # wave 4: lists, marks, votes, requests, TMDB extras
        from .search_x import SearchX
        self.searchx = SearchX(self)            # wave 6 C: fuzzy, partial, transliteration, people, plot, suggestions
        from .admin_tools import CatalogAdmin
        self.admin = CatalogAdmin(self)         # wave 4 B: rules, genre review, edits with undo, flags
        from ..accuracy import Templates
        self.templates = Templates(hub.db)      # 2.32.0 group_templates
        from . import schema239
        from .fastpool import bind
        schema239.ensure(hub.db)                # 2.39.0: logo, countries, keywords, banners, the negative cache
        bind(hub.db)
        self.last_enrich: dict = {}

    # ================================================================== the storage channel
    # A private channel where the bot keeps its own copy of every movie the first time someone gets it. From then on
    # the movie is sent from there, even if the group deletes the file. Videos the admin posts or forwards to the
    # channel enter the catalog by themselves.
    def store(self) -> dict | None:
        try:
            st = json.loads(self.db.meta_get(STORE_META, "") or "null")
        except ValueError:
            return None
        return st if st and st.get("id") else None

    def set_store(self, chat_id: int, title: str) -> None:
        self.db.meta_set(STORE_META, json.dumps({"id": int(chat_id), "title": title[:80], "at": time.time()}))

    def is_store(self, chat_id) -> bool:
        st = self.store()
        return bool(st) and st["id"] == chat_id

    def clear_store(self) -> None:
        self.db.x("DELETE FROM meta WHERE k=?", (STORE_META,), mark_dirty=False)

    def store_count(self) -> int:
        st = self.store()
        if not st:
            return 0
        return self.db.one("SELECT COUNT(*) c FROM files WHERE chat_id=?", (st["id"],))["c"]

    async def on_store_post(self, post: dict) -> bool:
        """A video the admin posted or forwarded to the storage channel: into the library, and into the catalog
        a little later (one rebuild for a whole batch of forwards)."""
        added = filelib.index_message(self.db, post)
        if added and P.is_video(added.get("kind", ""), added.get("mime", ""), added.get("name", "")):
            if not self._store_build or self._store_build.done():
                async def later():
                    await asyncio.sleep(30)
                    try:
                        await self.build_async()
                        if self.tmdb():
                            await self.enrich(limit=60)
                    except Exception as e:  # noqa: BLE001
                        log.warning("catalog after storage post failed: %s", e)
                self._store_build = asyncio.create_task(later())
        return bool(added)

    async def keep_copy(self, file_row: int, title: str = "") -> bool:
        """Copies a library file into the storage channel (once) and sends it from there from now on."""
        st = self.store()
        if not st or not file_row or file_row in self._copying:
            return False
        r = self.db.one("SELECT * FROM files WHERE id=?", (file_row,))
        if not r or r["chat_id"] == st["id"]:
            return False
        self._copying.add(file_row)
        tg = self.hub.tg
        caption = (title or r["name"])[:900]
        if _feat_on("caption_links_clean"):                 # 2.40.0: the words stay, the links go
            from ..caption_clean import clean_for_send
            caption = clean_for_send(caption, r["name"])
        try:
            try:
                res = await tg.call("copyMessage", chat_id=st["id"], from_chat_id=r["chat_id"], message_id=r["message_id"],
                                    caption=caption, disable_notification=True)
            except TGError:                    # the original message is gone: the file itself still exists
                method, field = {"video": ("sendVideo", "video"), "audio": ("sendAudio", "audio")}.get(
                    r["kind"], ("sendDocument", "document"))
                res = await tg.call(method, chat_id=st["id"], **{field: r["file_id"]}, caption=caption,
                                    disable_notification=True)
            new = int((res or {}).get("message_id") or 0)
            if not new:
                return False
            self.db.x("UPDATE files SET chat_id=?, message_id=? WHERE id=?", (st["id"], new, file_row))
            return True
        except TGError as e:
            log.warning("storage copy failed (%s): %s", file_row, e)
            if "chat not found" in (e.description or "").lower() or e.code == 403:
                self.clear_store()
                await self.hub.notify_admins("⚠️ אין לי גישה לערוץ המחסן של הסרטים, אז הפסקתי לשמור בו. "
                                             "הוסיפו אותי שוב כמנהל בערוץ (⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן).")
            return False
        finally:
            self._copying.discard(file_row)

    def _copy_later(self, file_row: int, s) -> None:
        vp = getattr(self.hub, "vault_posts", None)               # 2.34.0: asked for = placed under its title post now
        if vp is not None and "movie_id" in s.keys() and vp.active():
            vp.touch(s["movie_id"], prio=1)
            return                                                # (9.4: only new files go to the group)
        if not self.store() or not file_row:
            return
        rs = getattr(self.hub, "restrict", None)
        if rs is not None and "movie_id" in s.keys():          # 20.6: restricted titles never go to the shared storage
            row = self.db.one("SELECT rflags FROM movies WHERE id=?", (s["movie_id"],))
            if row and row["rflags"]:
                return
        title = ""
        m = self.db.one("SELECT title, year FROM movies WHERE id=?", (s["movie_id"],)) if "movie_id" in s.keys() else None
        if m:
            title = m["title"] + (f" ({m['year']})" if m["year"] else "")
            extra = " · ".join(x for x in ((f"עונה {s['season']} פרק {s['episode']}" if s["episode"] else ""),
                                           s["quality"] or "") if x)
            title += (f"\n{extra}" if extra else "") + f"\n{s['name']}"
        asyncio.create_task(self.keep_copy(file_row, title))

    # ================================================================== TMDB key
    def tmdb_key(self) -> str:
        if getattr(self.hub.s, "tmdb_api_key", ""):
            return self.hub.s.tmdb_api_key
        raw = self.db.meta_get(TMDB_META, "")
        try:
            return decrypt(self.hub.s.secret_key, raw) if raw else ""
        except ValueError:
            return ""

    def set_tmdb_key(self, key: str) -> None:
        key = key.strip()
        if not (re.fullmatch(r"[0-9a-fA-F]{32}", key) or (key.startswith("eyJ") and len(key) > 100)):
            raise MovieError("זה לא נראה כמו מפתח TMDB. צריך את 'API Key' (32 תווים) או את 'API Read Access Token' "
                             "(מחרוזת ארוכה שמתחילה ב-eyJ) מ-themoviedb.org/settings/api")
        self.db.meta_set(TMDB_META, encrypt(self.hub.s.secret_key, key))
        gs = getattr(self.hub, "genre_sync", None)          # 2.39.0 (a): the genre lists right after a new key
        if gs is not None:
            try:
                asyncio.get_running_loop().create_task(gs.safe_refresh("new key"))
            except RuntimeError:
                pass

    def tmdb(self) -> TMDB | None:
        k = self.tmdb_key()
        return TMDB(self.hub.router.client, k) if k else None

    # ================================================================== building
    def build(self, full: bool = False) -> dict:
        """bug_catalog_loop_overlap: one build at a time, also between the background loop, a scan and a manual rebuild
        (build_async only guarded the async callers)."""
        import threading
        lock = self.__dict__.setdefault("_tlock", threading.Lock())
        with lock:
            return self._build(full)

    def _build(self, full: bool = False) -> dict:
        """Add every new video (from the groups and from the library) to the catalog. Synchronous and fast; call it
        through asyncio.to_thread from async code when the tables are big."""
        db = self.db
        self._processed = self._blocked = 0                   # scan_report: what was looked at, and what was refused
        acc = getattr(self.hub, "acc", None)
        if acc is not None:
            acc.stats = {}
        last = 0 if full else int(db.meta_get("movies_rowid", "0") or 0)
        seen = added = 0
        touched: set[int] = set()
        before = db.one("SELECT COUNT(*) c FROM movies")["c"]
        more = getattr(self.hub, "more", None)
        ids0 = more.visible_ids() if more and _feat_on("catalog_diff") else None          # wave 7: catalog_diff
        while True:
            rows = db.q("SELECT rowid AS rid, chat_id, msg_id, ts, text, kind, file_name, size, mime, duration, sender_id, "
                        "reply_to, doc_id, grouped_id, width, height "
                        "FROM tg_messages WHERE rowid>? AND kind IN ('video','file','other') ORDER BY rowid LIMIT 3000",
                        (last,))
            if not rows:
                break
            gx = getattr(self.hub, "groups", None)
            bl_chats, bl_senders = gx.blocked_sets() if gx else (set(), set())
            src = getattr(self.hub, "sources", None)
            off = src.movies_off() if src else set()            # content_sources: groups switched off as movie sources
            with db._lock:
                cur = db.conn.cursor()
                for r in rows:
                    last = r["rid"]
                    self._processed = getattr(self, "_processed", 0) + 1
                    if r["chat_id"] in bl_chats or (r["sender_id"] and r["sender_id"] in bl_senders):     # group_blacklist
                        self._blocked = getattr(self, "_blocked", 0) + 1
                        continue
                    if r["chat_id"] in off:
                        continue
                    mid = self._from_group_row(cur, r)
                    if mid:
                        touched.add(mid)
                        seen += 1
                db.conn.commit()
            db.meta_set("movies_rowid", str(last))
        lastf = 0 if full else int(db.meta_get("movies_file", "0") or 0)
        rows = db.q("SELECT * FROM files WHERE id>? ORDER BY id", (lastf,))
        if rows:
            with db._lock:
                cur = db.conn.cursor()
                for f in rows:
                    lastf = f["id"]
                    mid = self._from_file_row(cur, f)
                    if mid:
                        touched.add(mid)
                        seen += 1
                db.conn.commit()
            db.meta_set("movies_file", str(lastf))
        self._refresh(touched)
        rs = getattr(self.hub, "restrict", None)
        if rs is not None and touched:                      # 2.31.0 restrict: 18+, minors, Asian titles
            try:
                rs.refresh(touched)
            except Exception:  # noqa: BLE001
                log.exception("restrict flags")
        cats = getattr(self.hub, "cats", None)
        if cats is not None and touched:                    # 2.34.0: our own categories (חרדי ...)
            try:
                cats.refresh(touched)
            except Exception:  # noqa: BLE001
                log.exception("categories")
        sx = getattr(self.hub, "seasons", None)
        if sx is not None and touched:                      # 2.43.0: which series have every episode
            try:
                sx.refresh(touched)
            except Exception:  # noqa: BLE001
                log.exception("seasons")
        vp = getattr(self.hub, "vault_posts", None)
        if vp is not None and touched and vp.active():      # 2.34.0: posts that exist / groups of genres are updated
            try:
                vp.touch_built(touched)
            except Exception:  # noqa: BLE001
                log.exception("vault posts")
        try:
            self.admin.backfill_flags()
            if touched:
                self.admin.refresh_movie_flags(touched)
            if self.admin.hide_rules():
                self.admin.apply_hide_rules()
        except Exception:  # noqa: BLE001 - extras never break the build
            log.exception("catalog extras")
        added = db.one("SELECT COUNT(*) c FROM movies")["c"] - before
        if ids0 is not None:
            try:
                more.record_diff(ids0, more.visible_ids())
            except Exception:  # noqa: BLE001
                log.exception("catalog diff")
        if touched:
            db.dirty = True
        return {"files": seen, "new_titles": added, "titles": before + added,
                "processed": getattr(self, "_processed", 0), "blocked": getattr(self, "_blocked", 0),
                "accuracy": dict(acc.stats) if acc is not None else {}}

    def _from_group_row(self, cur, r) -> int | None:
        fname, mime, kind, cap = r["file_name"] or "", r["mime"] or "", r["kind"], r["text"] or ""
        video = P.is_video(kind, mime, fname)
        if not video and kind == "file" and not fname and not mime and STRONG_VIDEO_WORDS.search(cap):
            video = True                                     # rows saved before file details were kept
        if not video:
            return None
        acc = getattr(self.hub, "acc", None)
        if acc is None or not acc.enabled():                 # the way before 2.32.0
            if (r["duration"] and r["duration"] < MIN_DURATION) or (r["size"] and r["size"] < MIN_SIZE):
                return None
            if self.admin.skip(fname, cap, r["size"] or 0, mime):          # min size, samples, podcasts (switches)
                return None
        elif self.admin.skip(fname, cap, 0, mime):           # movie_accuracy: size is a signal, never a silent refusal
            return None
        from ..restrict import Restrict
        if Restrict.file_blocked(fname, cap):                          # 20.8: never enters, for anyone
            return None
        from .admin_tools import flags_of
        src = {"ref": f"g:{r['chat_id']}:{r['msg_id']}", "src": "grp", "chat_id": r["chat_id"], "msg_id": r["msg_id"],
               "file_row": 0, "name": fname, "size": r["size"] or 0, "duration": r["duration"] or 0,
               "ts": r["ts"] or 0, "flags": flags_of(fname, cap)}
        if acc is None or not acc.enabled():
            p = P.parse(self.admin.renamed(fname), self.admin.renamed(cap), self._group_tags(r["chat_id"]))
            if not p:
                return None
            src["name"] = fname or p["title"]
            return self._upsert(cur, p, G.from_text(cap), src)
        return self._accurate(cur, r, fname, cap, src, acc)

    def _group_tags(self, chat) -> list:
        """2.51.1: the words this group puts at the start of every file name (learned by title_fix)."""
        tf = getattr(self.hub, "titlefix", None)
        try:
            return tf.tags_for(int(chat)) if tf is not None else []
        except Exception:  # noqa: BLE001
            return []

    def _accurate(self, cur, r, fname: str, cap: str, src: dict, acc) -> int | None:
        """movie_accuracy (2.32.0): context, the group's template, the file id, the score and the review queue."""
        keys = r.keys()
        doc = int(r["doc_id"]) if "doc_id" in keys and r["doc_id"] else 0
        st = acc.stats
        tr = getattr(self.hub, "trusted", None)
        safe = bool(tr is not None and tr.trusted(r["chat_id"]))     # 2.51.6: a safe group decides for itself
        if doc and _feat_on("doc_dedupe") and not safe:     # the same file forwarded to many groups: checked once
            hit = cur.execute("SELECT s.movie_id FROM tg_messages t JOIN movie_sources s ON s.chat_id=t.chat_id AND "
                              "s.msg_id=t.msg_id AND s.src='grp' WHERE t.doc_id=? LIMIT 1", (doc,)).fetchone()
            if not hit:                                     # 2.41.0: a placed copy keeps its file id in src_keep
                hit = cur.execute("SELECT s.movie_id FROM src_keep k JOIN movie_sources s ON s.chat_id=k.chat_id AND "
                                  "s.msg_id=k.msg_id AND s.src='grp' WHERE k.doc=? LIMIT 1", (doc,)).fetchone()
            if hit:
                pp = P.parse(self.admin.renamed(fname), self.admin.renamed(cap), self._group_tags(r["chat_id"])) or {}
                st["same_file"] = st.get("same_file", 0) + 1
                return self._attach(cur, hit[0], pp, src)
            if cur.execute("SELECT 1 FROM review_queue WHERE kind='movie' AND doc_id=? AND status!='approved' LIMIT 1", (doc,)).fetchone():
                return None                                  # its twin waits for the admin (or was refused)
        done = acc.decided(cur, "movie", r["chat_id"], r["msg_id"])
        ctx = cap or acc.context(cur, r)
        p = None
        tags = self._group_tags(r["chat_id"])
        tpl = getattr(self, "templates", None)
        if tpl is not None and _feat_on("group_templates"):
            t = tpl.title_of(r["chat_id"], ctx)
            if t and _feat_on("title_conflict_he") and P.caption_conflict(self.admin.renamed(fname), t, tags):
                t = ""                                       # 2.51.1: the file is something else than the caption's title
            if t:
                p = P.parse("", self.admin.renamed(t))
                if p:
                    q = P.parse(self.admin.renamed(fname), "") or {}
                    for k in ("season", "episode", "part", "quality"):  # the file name still knows the episode / quality
                        if q.get(k) and not p.get(k):
                            p[k] = q[k]
        if not p:
            p = P.parse(self.admin.renamed(fname), self.admin.renamed(ctx), tags)
        if done is not None:
            if done[0] != "approved":
                return None
            if done[2]:
                return self._attach(cur, done[2], p or {}, src)
            if done[1]:
                p = P.parse("", done[1]) or p
            if not p:
                return None
            decision = "accept"
        elif safe and p:
            decision = "accept"                              # 2.51.6: a safe group's file needs no review
            st["trusted"] = st.get("trusted", 0) + 1
        else:
            decision, sc, codes = acc.decide(r, p, ctx)
            if decision == "review":
                acc.enqueue(cur, "movie", r, ctx, sc, codes, (p or {}).get("title", ""))
                st["review"] = st.get("review", 0) + 1
                return None
            if decision == "reject":
                for c in codes or ["no_name"]:
                    st.setdefault("reasons", {})[c] = st.setdefault("reasons", {}).get(c, 0) + 1
                st["rejected"] = st.get("rejected", 0) + 1
                return None
        src["name"] = fname or p["title"]
        mid = self._upsert(cur, p, G.from_text(ctx), src)
        if mid:
            from ..accuracy import IMDB
            im = IMDB.search(ctx or "")
            if im:
                cur.execute("UPDATE movies SET imdb_id=? WHERE id=? AND imdb_id=''", (im.group(1), mid))
            if tpl is not None and cap:
                try:
                    tpl.learn(r["chat_id"], cap, p.get("title_he") or p.get("title_en") or p["title"])
                except Exception:  # noqa: BLE001
                    pass
            st["accepted"] = st.get("accepted", 0) + 1
            if safe and doc:
                tr.queue_twins(cur, doc, mid, src["ref"])     # 2.51.6: its twins elsewhere move to this title
        return mid

    @staticmethod
    def _gone(cur, ref) -> bool:
        """2.36.0: a copy that was deleted as a duplicate never comes back with a rebuild."""
        try:
            return bool(cur.execute("SELECT 1 FROM dup_gone WHERE ref=?", (ref,)).fetchone())
        except Exception:  # noqa: BLE001 - no table yet
            return False

    def _attach(self, cur, mid: int, p: dict, src: dict) -> int:
        """Another copy of a title that is already in the catalog."""
        if self._gone(cur, src["ref"]):
            return mid
        cur.execute(
            "INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,duration,quality,season,episode,"
            "part,ts,flags) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE SET movie_id=excluded.movie_id",
            (mid, src["ref"], src["src"], src["chat_id"], src["msg_id"], src["file_row"], (src["name"] or "")[:300],
             src["size"], src["duration"], p.get("quality", ""), p.get("season", 0), p.get("episode", 0), p.get("part", 0),
             src["ts"], src.get("flags", "")))
        return mid

    REPARSE_META = "reparse_eps:2.40.3"

    def reparse_episodes(self, force: bool = False) -> dict:
        """2.40.3 episode_short_he: episodes named "ע3 פ41" were read as movies (each episode its own title, in 🎬). Once
        after the update: every movie title whose name has such a mark gets its files read again; a file that is now an
        episode moves to its series (created when needed), and a title left without files is hidden (never deleted).
        -> {moved, series, hidden}. Synchronous: run it through asyncio.to_thread."""
        db = self.db
        if not _feat_on("episode_short_he") or (db.meta_get(self.REPARSE_META, "") and not force):
            return {"moved": 0, "series": 0, "hidden": 0}
        mark = P._SEASON_HE_S, P._EP_HE_S
        cands = [r for r in db.q("SELECT id, title, title_en, orig_title FROM movies WHERE type='movie' AND "
                                 "(title LIKE '%ע%' OR title LIKE '%פ%' OR orig_title LIKE '%ע%' OR orig_title LIKE '%פ%')")
                 if any(rx.search(" ".join(x or "" for x in (r["title"], r["orig_title"]))) for rx in mark)]
        moved, touched, emptied = 0, set(), []
        for at in range(0, len(cands), 25):                    # 2.40.6: the bot answers between the groups
            with db._lock:
                cur = db.conn.cursor()
                for m in cands[at:at + 25]:
                    srcs = cur.execute("SELECT * FROM movie_sources WHERE movie_id=?", (m["id"],)).fetchall()
                    cols = [d[0] for d in cur.description] if srcs else []
                    for row in srcs:
                        s = dict(zip(cols, row))
                        cap = ""
                        if s["src"] == "grp":
                            r = cur.execute("SELECT text FROM tg_messages WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"])).fetchone()
                            if not r:                              # 2.41.0: the row was dropped once the file was placed
                                r = cur.execute("SELECT cap FROM src_keep WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"])).fetchone()
                            cap = (r[0] if r else "") or ""
                        elif s["file_row"]:
                            r = cur.execute("SELECT caption FROM files WHERE id=?", (s["file_row"],)).fetchone()
                            cap = (r[0] if r else "") or ""
                        p = P.parse(self.admin.renamed(s["name"] or ""), self.admin.renamed(cap))
                        if not p or p["type"] != "series":                  # the title itself holds the mark
                            p = P.parse(self.admin.renamed(s["name"] or ""), self.admin.renamed(m["orig_title"] or m["title"] or ""))
                        if not p or p["type"] != "series":
                            continue
                        src = {"ref": s["ref"], "src": s["src"], "chat_id": s["chat_id"], "msg_id": s["msg_id"], "file_row": s["file_row"],
                               "name": s["name"] or p["title"], "size": s["size"] or 0, "duration": s["duration"] or 0, "ts": s["ts"] or 0,
                               "flags": s.get("flags") or ""}
                        sid = self._upsert(cur, p, [], src)
                        if sid and sid != m["id"]:
                            moved += 1
                            touched.add(sid)
                    left = cur.execute("SELECT COUNT(*) FROM movie_sources WHERE movie_id=?", (m["id"],)).fetchone()[0]
                    if not left:
                        cur.execute("UPDATE movies SET hidden=1 WHERE id=?", (m["id"],))
                        emptied.append(m["id"])
                        touched.add(m["id"])
                db.conn.commit()
            time.sleep(0.002)
        db.meta_set(self.REPARSE_META, str(time.time()))
        if touched:
            self._refresh(touched)
            for hook in ("restrict", "cats"):
                h = getattr(self.hub, hook, None)
                if h is not None:
                    try:
                        h.refresh(touched)
                    except Exception:  # noqa: BLE001
                        log.exception("reparse %s", hook)
            vp = getattr(self.hub, "vault_posts", None)
            if vp is not None:
                for mid in touched:
                    if mid not in emptied:
                        vp.touch(mid)
            db.dirty = True
        log.info("reparse episodes: %s moved, %s series, %s hidden", moved, len(touched) - len(emptied), len(emptied))
        return {"moved": moved, "series": len(touched) - len(emptied), "hidden": len(emptied)}

    def _from_file_row(self, cur, f) -> int | None:
        if not P.is_video(f["kind"], f["mime"], f["name"]):
            return None
        if cur.execute("SELECT 1 FROM movie_sources WHERE file_row=? AND src='grp'", (f["id"],)).fetchone():
            return None                                       # a group file the bot already keeps (bridge copy)
        if self.admin.skip(f["name"], f["caption"], f["size"] or 0, f["mime"]):
            return None
        from .admin_tools import flags_of
        p = P.parse(self.admin.renamed(f["name"]), self.admin.renamed(f["caption"]))
        if not p:
            return None
        return self._upsert(cur, p, G.from_text(f["caption"]), {
            "ref": f"f:{f['id']}", "src": "lib", "chat_id": f["chat_id"], "msg_id": f["message_id"],
            "file_row": f["id"], "name": f["name"], "size": f["size"], "duration": 0, "ts": f["added"],
            "flags": flags_of(f["name"], f["caption"])})

    @staticmethod
    def _keys(p: dict) -> list[str]:
        out = []
        for t in (p["title_en"], p["title_he"]):
            n = P.norm(t)
            if n:
                base = f"{p['type']}:{n}"
                if p["type"] == "movie" and p["year"]:
                    out.append(f"{base}:{p['year']}")
                out.append(base)
        return list(dict.fromkeys(out))

    def _upsert(self, cur, p: dict, genre_ids: list[int], src: dict) -> int:
        keys = self._keys(p)
        if not keys or self._gone(cur, src["ref"]):
            return 0
        mid = None
        en = {k for k in keys if p.get("title_en") and P.norm(p["title_en"]) and P.norm(p["title_en"]) in k}
        for k in keys:
            row = cur.execute("SELECT movie_id FROM movie_keys WHERE key=?", (k,)).fetchone()
            if row:
                if en and k not in en and _feat_on("title_conflict_he"):
                    # 2.51.1: the file's English name, not the caption's Hebrew one, says what it is: a title found only
                    # by the caption's name, whose English name has nothing in common with the file's, is another film
                    m = cur.execute("SELECT title_en, orig_title FROM movies WHERE id=?", (row[0],)).fetchone()
                    if m and (m[0] or m[1]) and not P.same_words(p["title_en"], m[0] or "", m[1] or ""):
                        continue
                mid = row[0]
                break
        if mid is None:
            cur.execute("INSERT OR IGNORE INTO movies(key,type,title,title_en,orig_title,year,added) VALUES(?,?,?,?,?,?,?)",
                        (keys[0], p["type"], p["title"], p["title_en"], p["title_he"] or p["title_en"], p["year"], src["ts"]))
            mid = cur.execute("SELECT id FROM movies WHERE key=?", (keys[0],)).fetchone()[0]
        else:
            m = cur.execute("SELECT title, title_en, year, enriched FROM movies WHERE id=?", (mid,)).fetchone()
            manual = cur.execute("SELECT 1 FROM manual_titles WHERE movie_id=?", (mid,)).fetchone() \
                if cur.execute("SELECT 1 FROM sqlite_master WHERE name='manual_titles'").fetchone() else None
            if m and m[3] != 1 and not manual:                     # not from TMDB yet: improve what we know
                title = m[0]
                if p["title_he"] and not P._HEB.search(title or ""):
                    title = p["title_he"]
                cur.execute("UPDATE movies SET title=?, title_en=?, year=? WHERE id=?",
                            (title, m[1] or p["title_en"], m[2] or p["year"], mid))
        for k in keys:
            cur.execute("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES(?,?)", (k, mid))
        cur.execute(
            "INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,duration,quality,season,episode,"
            "part,ts,flags) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE SET movie_id=excluded.movie_id, "
            "name=excluded.name, size=excluded.size, duration=excluded.duration, quality=excluded.quality, "
            "season=excluded.season, episode=excluded.episode, part=excluded.part, flags=excluded.flags",
            (mid, src["ref"], src["src"], src["chat_id"], src["msg_id"], src["file_row"], src["name"][:300],
             src["size"], src["duration"], p["quality"], p["season"], p["episode"], p["part"], src["ts"], src.get("flags", "")))
        locked = cur.execute("SELECT locked FROM genre_meta WHERE movie_id=?", (mid,)).fetchone()
        if not (locked and locked[0]):
            for g in genre_ids:
                cur.execute("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, g))
            if genre_ids:
                cur.execute("INSERT OR IGNORE INTO genre_meta(movie_id,src) VALUES(?,'caption')", (mid,))
        return mid

    def _refresh(self, ids) -> None:
        ids = [i for i in ids if i]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            rows = self.db.q_side(f"SELECT movie_id, COUNT(*) n, MAX(ts) t, GROUP_CONCAT(quality) q FROM movie_sources "
                             f"WHERE movie_id IN ({marks}) GROUP BY movie_id", tuple(chunk))
            with self.db._lock:
                for r in rows:
                    qs = [q for q in (r["q"] or "").split(",") if q]
                    best = max(qs, key=lambda q: Q_RANK.get(q, 0)) if qs else ""
                    self.db.conn.execute("UPDATE movies SET n_sources=?, added=MAX(added, ?), quality=?, "
                                         "hidden=CASE WHEN hidden=2 THEN 0 ELSE hidden END WHERE id=?",     # 2 = its group was switched off
                                         (r["n"], r["t"] or 0, best, r["movie_id"]))
                self.db.conn.commit()

    async def build_async(self, full: bool = False) -> dict:
        if self._build_lock is None:
            self._build_lock = asyncio.Lock()
        async with self._build_lock:
            return await asyncio.to_thread(self.build, full)

    # ================================================================== enrichment
    NEG_TTL = 3 * 86400              # a title TMDB did not find is asked again after 3 days (or with retry_missing)

    async def enrich(self, limit: int | None = None, progress=None, retry_missing: bool = False, meter=None) -> dict:
        """2.39.0 (b.4): a pool of workers (30, `tmdb_workers`) under one token bucket (~40/s, slows down on a 429 by
        itself) instead of batches of 12 that wait for their slowest. The same (title, year, kind) is asked once per run,
        a miss is remembered, the search stops at the first good match, and the details (English overview, images,
        cast, keywords, genres) come in ONE call. Results are written ~200 at a time, in one transaction."""
        from .fastpool import Meter, run_pool
        t = self.tmdb()
        if not t:
            return {"found": 0, "missing": 0, "skipped": True}
        where = "enriched IN (0,2)" if retry_missing else "enriched=0"
        imdb = ", imdb_id" if "imdb_id" in {c["name"] for c in self.db.q("PRAGMA table_info(movies)")} else ""
        rows = self.db.q(f"SELECT id, type, title, title_en, orig_title, year{imdb} FROM movies WHERE {where} AND hidden=0 "
                         f"ORDER BY added DESC" + (f" LIMIT {int(limit)}" if limit else ""))
        found = missing = cached_miss = 0
        groups: dict[tuple, list] = {}
        for r in rows:                                          # dedupe: one question per (title, year, kind)
            primary = r["title_en"] or r["title"]
            key = (P.norm(primary) or primary.lower(), int(r["year"] or 0), r["type"])
            if imdb and r["imdb_id"]:
                key = ("imdb", r["imdb_id"], r["type"])
            groups.setdefault(key, []).append(r)
        neg = set()
        if not retry_missing and groups:
            since = time.time() - self.NEG_TTL
            neg = {x["key"] for x in self.db.q("SELECT key FROM tmdb_neg WHERE at>?", (since,))}
        meter = meter or Meter("פוסטרים וז'אנרים מ-TMDB", len(rows))
        if meter.total < len(rows):
            meter.set(total=len(rows))
        writes: list[tuple] = []
        from .fastpool import speed
        workers = min(64, speed("tmdb_workers", 30))

        def flush():
            if not writes:
                return
            batch = list(writes)
            writes.clear()
            self._write_enriched(batch)

        def say(force=False):
            if progress and meter.due(force):
                progress(meter.text())

        async def work(key):
            nonlocal found, missing, cached_miss
            rs = groups[key]
            r = rs[0]
            nkey = "|".join(str(x) for x in key)
            if nkey in neg:
                cached_miss += len(rs)
                writes.append(("miss", [x["id"] for x in rs], None, None, nkey))
                meter.add(len(rs))
                return
            primary = r["title_en"] or r["title"]
            alt = r["title"] if r["title"] != primary else (r["orig_title"] if r["orig_title"] != primary else "")
            try:
                res = None
                if imdb and r["imdb_id"]:                     # 2.32.0: an IMDb id in the caption is an exact match
                    res = await self._by_imdb(t, r["imdb_id"], r["type"])
                if not res:
                    res = await t.find(primary, r["year"], r["type"], alt, english=False)
                d = None
                if res and not res.get("overview"):
                    # no Hebrew overview: the English one through append_to_response=translations, in ONE details call
                    # that brings the logo, countries, cast and keywords too. With a Hebrew overview the details wait
                    # for the background pool (v239.backfill_genres), so the catalog itself is ready sooner.
                    try:
                        d = await t.details(res["tmdb_id"], res["type"])
                    except Exception as e:  # noqa: BLE001 - the details are a bonus: the match stays
                        log.info("tmdb details %s: %s", res["tmdb_id"], e)
                        d = None
                    if d is None and not res.get("overview"):       # no details: the English overview the old way
                        try:
                            en = await t.get(f"/{'tv' if res['type'] == 'series' else 'movie'}/{res['tmdb_id']}", language="en-US")
                            res["overview"] = en.get("overview") or ""
                        except Exception:  # noqa: BLE001
                            pass
            except TMDBError:
                raise
            except Exception as e:  # noqa: BLE001 - one bad title never stops the whole run
                log.info("tmdb lookup failed for %s: %s", primary, e)
                meter.add(len(rs))
                return
            if res:
                found += len(rs)
                writes.append(("ok", [x["id"] for x in rs], res, d, nkey))
            else:
                missing += len(rs)
                writes.append(("miss", [x["id"] for x in rs], None, None, nkey))
            meter.add(len(rs))
            if len(writes) >= 200:
                await asyncio.to_thread(flush)
            say()

        first_err: list[Exception] = []

        def on_done(_it, _res, err):
            if isinstance(err, TMDBError) and not first_err:
                first_err.append(err)

        try:
            await run_pool(list(groups), work, workers=workers, on_done=on_done)
        finally:
            await asyncio.to_thread(flush)
        say(True)
        if first_err and not found:
            raise first_err[0]
        merged = await asyncio.to_thread(self.merge_duplicates)
        self.db.dirty = True
        out = {"found": found, "missing": missing + cached_miss, "merged": merged, "skipped": False,
               "asked": len(groups) - len(neg & {"|".join(str(x) for x in k) for k in groups}), "titles": len(rows)}
        self.last_enrich = out
        return out

    def _write_enriched(self, batch: list[tuple]) -> None:
        """One transaction for ~200 results (worker pool output)."""
        now = time.time()
        with self.db.batch():
            for kind, ids, res, d, nkey in batch:
                if kind == "miss":
                    for mid in ids:
                        self.db.x("UPDATE movies SET enriched=2 WHERE id=? AND enriched!=1", (mid,), mark_dirty=False)
                    self.db.x("INSERT OR REPLACE INTO tmdb_neg(key, at) VALUES(?,?)", (nkey, now), mark_dirty=False)
                    continue
                for mid in ids:
                    try:
                        self._apply_tmdb(mid, res, d)
                    except Exception:  # noqa: BLE001 - one bad row never loses the batch
                        log.exception("apply tmdb %s", mid)

    async def _by_imdb(self, t, imdb_id: str, kind: str) -> dict | None:
        from .tmdb import _normal
        d = await t.get(f"/find/{imdb_id}", external_source="imdb_id", language="he-IL")
        for key, k in (("movie_results", "movie"), ("tv_results", "series")):
            if d.get(key):
                return _normal(d[key][0], k)
        return None

    def _apply_tmdb(self, mid: int, res: dict, d: dict | None = None) -> None:
        """d: the details answer (2.39.0, one call with append_to_response): English overview, raw genres, countries,
        logo, keywords, and the cast / collection cache."""
        from .tmdb import best_logo, countries_of, english_overview, keyword_ids
        st = getattr(self.hub, "streamer", None)
        manual = st.manual(mid) if st is not None else ""       # 2.33.0: an admin's own name stays
        if d:
            en_over, en_title = english_overview(d)
            res = {**res, "overview": res.get("overview") or (d.get("overview") or "").strip() or en_over,
                   "title_en": res.get("title_en") or en_title,
                   "genre_ids": [g["id"] for g in d.get("genres") or [] if g.get("id")] or res.get("genre_ids") or [],
                   "countries": countries_of(d) or res.get("countries") or [],
                   "poster": res.get("poster") or d.get("poster_path") or "",
                   "backdrop": res.get("backdrop") or d.get("backdrop_path") or ""}
        if manual:
            res = {**res, "title": manual}
        self.db.x("UPDATE movies SET title=?, title_en=CASE WHEN ?!='' THEN ? ELSE title_en END, "
                  "year=CASE WHEN ?>0 THEN ? ELSE year END, overview=?, poster=CASE WHEN poster_locked=1 THEN poster ELSE ? END, "
                  "backdrop=?, rating=?, votes=?, tmdb_id=?, enriched=1, enriched_at=? WHERE id=?",
                  (res["title"] or "", res["title_en"], res["title_en"], res["year"], res["year"], res["overview"],
                   res["poster"], res["backdrop"], res["rating"], res["votes"], res["tmdb_id"], time.time(), mid), mark_dirty=False)
        self.db.x("UPDATE movies SET tmdb_genre_ids=? WHERE id=?", (json.dumps([int(g) for g in res.get("genre_ids") or []]), mid),
                  mark_dirty=False)
        if d:
            self.db.x("UPDATE movies SET logo=?, countries=?, kw_ids=?, details_at=? WHERE id=?",
                      (best_logo(d), json.dumps(countries_of(d)), json.dumps(keyword_ids(d)), time.time(), mid), mark_dirty=False)
            try:
                self.personal.store_extra(mid, d, res.get("type") or "movie")
            except Exception:  # noqa: BLE001 - the extras are a bonus
                log.exception("store extra %s", mid)
            ad = getattr(self.hub, "adult", None)
            if ad is not None:
                try:
                    ad.classify(mid)
                except Exception:  # noqa: BLE001
                    log.exception("adult classify %s", mid)
        if res.get("lang"):                           # 2.40.4 watch_choice: a Hebrew title needs no subtitles
            self.db.x("UPDATE movies SET orig_lang=? WHERE id=?", (str(res["lang"])[:8], mid), mark_dirty=False)
        rs = getattr(self.hub, "restrict", None)
        if rs is not None:                            # restrict: Korea / China / Japan / the rest of Asia, by TMDB
            try:
                rs.set_region(mid, res.get("lang", ""), res.get("countries"))
            except Exception:  # noqa: BLE001
                log.exception("restrict region")
        if self.admin.locked(mid):                    # a manual genre choice is kept
            return
        from .. import features as _f
        gids = G.from_tmdb(res["genre_ids"], res.get("lang", ""), res.get("countries"))
        if gids and _f.on("genre_tmdb_only"):         # TMDB decides; a guess from the caption is dropped
            keep = [g for g in G.LOCAL_KEEP]
            self.db.x(f"DELETE FROM movie_genres WHERE movie_id=? AND genre NOT IN ({','.join('?' * len(keep))})",
                      (mid, *keep), mark_dirty=False)
        for g in gids:
            self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, g), mark_dirty=False)
        if gids:
            self.admin.genre_src(mid, "tmdb")

    def merge_duplicates(self) -> int:
        """Two titles that TMDB says are the same movie (a Hebrew caption in one group, an English file name in
        another) become one, with all their files."""
        n = 0
        for d in self.db.q("SELECT tmdb_id, type, GROUP_CONCAT(id) ids FROM movies WHERE tmdb_id>0 "
                           "GROUP BY tmdb_id, type HAVING COUNT(*)>1"):
            ids = sorted(int(x) for x in d["ids"].split(","))
            keep, rest = ids[0], ids[1:]
            marks = ",".join("?" * len(rest))
            with self.db._lock:
                c = self.db.conn
                c.execute(f"UPDATE movie_sources SET movie_id=? WHERE movie_id IN ({marks})", (keep, *rest))
                c.execute(f"INSERT OR IGNORE INTO movie_genres(movie_id, genre) SELECT ?, genre FROM movie_genres "
                          f"WHERE movie_id IN ({marks})", (keep, *rest))
                c.execute(f"UPDATE movie_keys SET movie_id=? WHERE movie_id IN ({marks})", (keep, *rest))
                c.execute(f"UPDATE movies SET added=(SELECT MAX(added) FROM movies WHERE id IN ({marks},?)) WHERE id=?",
                          (*rest, keep, keep))
                c.execute(f"DELETE FROM movies WHERE id IN ({marks})", tuple(rest))
                c.commit()
            self._refresh([keep])
            n += len(rest)
        return n

    async def ai_genres(self, limit: int = 240, progress=None) -> int:
        """No TMDB: let the AI sort untagged titles into genres (40 titles per question)."""
        from ..ai.router import AllProvidersFailed
        rows = self.db.q("SELECT id, title, title_en, year, type FROM movies m WHERE hidden=0 AND NOT EXISTS "
                         "(SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id) ORDER BY added DESC LIMIT ?", (limit,))
        allowed = {g: n for g, n in G.NAMES.items() if g not in (90001, 90002, 10763, 10767, 10766, 10770, G.ADULT_ID)
                   and g not in G.ADULT_IDS}
        menu = ", ".join(f"{g}={n}" for g, n in allowed.items())
        done = 0
        for i in range(0, len(rows), 40):
            chunk = rows[i:i + 40]
            listing = "\n".join(f"{j + 1}. {r['title_en'] or r['title']}" + (f" ({r['year']})" if r["year"] else "")
                                + (" [סדרה]" if r["type"] == "series" else "") for j, r in enumerate(chunk))
            prompt = (f"לכל כותר ברשימה (סרטים וסדרות), בחר 1 עד 3 ז'אנרים מהרשימה הזו בלבד: {menu}\n"
                      f"החזר JSON בלבד בצורה {{\"1\": [28, 35], \"2\": [18]}}. אם אינך מכיר את הכותר, החזר [] עבורו.\n\n{listing}")
            try:
                res = await self.hub.router.chat([{"role": "user", "content": prompt}], max_tokens=1200, task="simple")
            except AllProvidersFailed:
                break
            except Exception as e:  # noqa: BLE001 - genres are a bonus: never fail the catalog because of them
                log.warning("ai genres failed: %s", e)
                break
            m = re.search(r"\{.*\}", res.text or "", re.S)
            try:
                data = json.loads(m.group(0)) if m else {}
            except ValueError:
                data = {}
            for j, r in enumerate(chunk):
                if self.admin.locked(r["id"]):
                    continue
                for g in (data.get(str(j + 1)) or [])[:3]:
                    if isinstance(g, int) and g in allowed:
                        self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (r["id"], g),
                                  mark_dirty=False)
                        self.admin.genre_src(r["id"], "ai")
                        done += 1
            if progress:
                progress(f"מיון לז'אנרים עם AI: {min(i + 40, len(rows))}/{len(rows)}")
        return done

    async def run_all(self, full: bool = False, scan: bool = True, progress=None, ai: bool = True, groups=None,
                      full_scan: bool = False) -> dict:
        """2.39.0 (b.2-b.3): the groups are scanned N at a time (scan_parallel, default 4) under one adaptive limit (a
        FloodWait halves it and waits exactly as asked; it grows back by itself), and the stages overlap: while groups
        are still being read, the catalog is built from what came in so far and TMDB enriches the new titles - not
        "everything, then everything". The progress line (at most every 3 s): stage, percent, rate, time left.
        groups: only these chat ids (the scan banner, section ו); full_scan: from the beginning of their history."""
        import inspect
        from .fastpool import AdaptiveLimit, Meter, speed
        say = progress or (lambda s: None)
        lines = ["🎬 קטלוג הסרטים עודכן"]
        tgu = self.hub.tguser
        meter = Meter("קורא קבצים")
        state = {"groups_done": 0, "groups": 0, "stage": "scan", "files": 0, "built": 0}
        stop = asyncio.Event()

        def tick(force: bool = False):
            if not meter.due(force):
                return
            if state["stage"] == "scan":
                head = f"קורא קבצים: {state['groups_done']}/{state['groups']} קבוצות ({int(state['groups_done'] * 100 / max(1, state['groups']))}%)"
                r = meter.rate()
                say(" · ".join(x for x in (head, f"{state['files']:,} קבצים", f"{r:,.0f}/ש׳" if r else "",
                                           f"נבנו {state['built']:,} כותרים" if state["built"] else "") if x))
            else:
                say(meter.text())

        async def pipeline():
            """While scanning: build what came in, and enrich new titles, every few seconds."""
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=15)
                except asyncio.TimeoutError:
                    pass
                if stop.is_set():
                    break
                try:
                    b = await self.build_async(False)
                    state["built"] += b.get("new_titles", 0)
                    if self.tmdb():
                        await self.enrich(limit=600)
                except TMDBError as e:
                    log.info("pipeline enrich: %s", e)
                except Exception as e:  # noqa: BLE001 - the pipeline is a speed-up, the final steps redo what is missing
                    log.info("pipeline: %s", e)

        pipe_task = None
        if scan and tgu.configured():
            from ..tguser import store as tgstore
            gs = tgstore.groups(self.db)
            if groups is not None:
                want = {int(g) for g in groups}
                gs = [g for g in gs if int(g["chat_id"]) in want]
            state["groups"] = len(gs)
            n_par = speed("scan_parallel", int(_feat_cfg("scan_parallel", "n", 4) or 4))
            sp = getattr(self.hub, "speed", None)
            if sp is not None and _feat_on("vault_speed"):             # 2.40.0: the speed decides (🐢 2 · ⚡ 4 · 🚀 6)
                n_par = sp.scan_parallel(n_par)
            lim = AdaptiveLimit(start=min(2, n_par), ceiling=n_par, grow_after=3)
            self.db.media_updated = 0
            fn = tgu.scan_media
            params = inspect.signature(fn).parameters

            def on_batch(n):
                state["files"] += n
                meter.add(n)
                tick()

            async def one(g):
                name = g["title"] or str(g["chat_id"])
                kw = {}
                if "on_flood" in params:
                    kw["on_flood"] = lim.flood
                if "on_batch" in params:
                    kw["on_batch"] = on_batch
                if "full" in params and full_scan:
                    kw["full"] = True
                if "auto" in params and _feat_on("scan_auto_method"):      # 2.40.0: the faster way for each group
                    kw["auto"] = True
                if "split" in params and sp is not None and _feat_on("scan_range_split"):
                    kw["split"] = sp.split_ranges()
                if "takeout" in params and sp is not None and sp.takeout_ok():
                    kw["takeout"] = True
                async with lim:
                    try:
                        await fn(g["chat_id"], progress=lambda k: tick(), **kw)
                        lim.success()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001 - one group failing must not stop the rest
                        lines.append(f"⚠️ {name}: {str(e)[:120]}")
                state["groups_done"] += 1
                tick()

            pipe_task = asyncio.create_task(pipeline())
            try:
                await asyncio.gather(*(one(g) for g in gs))
            except asyncio.CancelledError:                  # ❌ stops every stage at once
                pipe_task.cancel()
                raise
            finally:
                stop.set()
                try:
                    await pipe_task
                except asyncio.CancelledError:
                    pass
            if getattr(self.db, "media_updated", 0):
                full = True                     # rows saved earlier got their file details: read them again
            lines.append(f"📥 נקראו פרטי קבצים מ-{len(gs)} קבוצות" + (f" ({lim.floods} עצירות של טלגרם)" if lim.floods else ""))
        state["stage"] = "build"
        say("בונה את הקטלוג…")
        b = await self.build_async(full)
        if b.get("processed", 0) > 5000 or full:
            await asyncio.to_thread(self.db.analyze)          # (b.6) fresh statistics after a big build
        lines.append(f"🎞 {b['titles']:,} כותרים בקטלוג ({b['new_titles'] + state['built']:,} חדשים)")
        acc = getattr(self.hub, "acc", None)
        if acc is not None and acc.enabled():                  # 2.32.0: the middle ones asked to the AI, then the queue
            try:
                await acc.ai_pass()
            except Exception as e:  # noqa: BLE001
                log.info("ai pass: %s", e)
            n = acc.counts().get("movie", 0)
            if n:
                lines.append(f"🔎 {n:,} קבצים לא ברורים מחכים בתור הבדיקה (/review)")
        if self.tmdb():
            meter.set("פוסטרים וז'אנרים מ-TMDB", 0)
            try:
                e = await self.enrich(progress=say, meter=meter)
                lines.append(f"🖼 TMDB: נמצאו {e['found']:,}, לא נמצאו {e['missing']:,}, אוחדו {e['merged']:,} כפולים")
            except TMDBError as err:
                lines.append(f"⚠️ {err}")
        else:
            lines.append("ℹ️ אין מפתח TMDB, ולכן אין פוסטרים ותקצירים. להוספה: /settmdb המפתח (חינם ב-themoviedb.org)")
            if ai and self.hub.router.has_any_key():
                n = await self.ai_genres(progress=say)
                if n:
                    lines.append(f"🏷 ה-AI שייך {n:,} ז'אנרים")
        st = await asyncio.to_thread(self.stats)
        short = f"{st['movies']:,} סרטים · {st['series']:,} סדרות"
        lines.append(f"📊 {short} · {st['with_poster']:,} עם פוסטר")
        await self.notify_after_build()
        self.db.meta_set("catalog_last_run", str(time.time()))
        return {"text": "\n".join(lines), "short": short}

    async def notify_after_build(self) -> int:
        """movie_requests / new_episode_alert: tell the users (quietly skipped for users in /dnd)."""
        from .. import wave3
        n = 0
        try:
            msgs = self.personal.after_build() + self.searchx.alerts_after_build()
        except Exception:  # noqa: BLE001
            return 0
        rb = getattr(self.hub, "requests_banner", None)
        if rb is not None and rb.on() and any(t.startswith("🎉") for _u, t in msgs):
            try:
                await rb.refresh()                 # 2.40.4: fulfilled requests leave the banner (an edit, no ring)
            except Exception:  # noqa: BLE001
                pass
        import re as _re
        nt = getattr(self.hub, "notifs", None)
        rs = getattr(self.hub, "restrict", None)
        for uid, text in msgs[:500]:
            m = _re.search(r"mv_(\d+)", text)
            if m and rs is not None and not rs.visible(int(m.group(1)), uid):     # restrict: per receiver
                continue
            if nt:                                   # wave 6: the center, the user's types, quick buttons
                n += await nt.send(uid, "episodes" if text.startswith("📺") else "requests", text, link=f"mv_{m.group(1)}" if m else "")
                continue
            if wave3.muted(self.db, uid):
                continue
            try:
                await self.hub.tg.send_message(uid, text)
                n += 1
            except Exception:  # noqa: BLE001 - a user who blocked the bot
                pass
        return n

    # ================================================================== reading
    # 2.38.1: counting a big catalog (300K titles, 3.5M sources) takes seconds. It is done once, on its own thread and its
    # own connection, and the numbers are kept — in memory and in the database, so a restart or an update shows them at
    # once. A catalog that changed (_home_hit = None) is counted again in the background; until then the last numbers.
    SLOW_S = 1.0                 # a count that took longer than this is never done again on the caller's thread
    BIG_TTL = 600                # a big catalog: counted again at most every 10 minutes, or when it changed

    def _stats_pool(self):
        p = self.__dict__.get("_stats_ex")
        if p is None:
            from concurrent.futures import ThreadPoolExecutor
            p = self._stats_ex = ThreadPoolExecutor(1, thread_name_prefix="mvstats")   # its own: never waits behind scans
        return p

    def _vk_s(self, vk) -> str:
        return hashlib.sha1(repr(vk).encode()).hexdigest()[:12]

    def _keep_stats(self, vk, out: dict, took: float) -> None:
        cc = self.__dict__.setdefault("_stats_cs", {})
        if len(cc) > 32:
            cc.clear()
        cc[vk] = (time.time(), out)
        last = self.__dict__.setdefault("_stats_last", {})
        if len(last) > 32:
            last.clear()
        last[vk] = out
        self._stats_took = max(took, 0.0)
        try:
            self.db.meta_set("mvstats:" + self._vk_s(vk), json.dumps({"t": int(time.time()), "took": round(took, 2), "st": out}))
        except Exception:  # noqa: BLE001 - kept in memory anyway
            pass

    def _count_now(self, vk) -> dict:
        t0 = time.perf_counter()
        out = self._stats()
        self._keep_stats(vk, out, time.perf_counter() - t0)
        return out

    def _count_bg(self, vk):
        """One count at a time, on its own thread. -> the future (the one already running, if any)."""
        futs = self.__dict__.setdefault("_stats_futs", {})
        f = futs.get(vk)
        if f is not None and not f.done():
            return f
        if len(futs) > 32:
            futs.clear()
        futs[vk] = f = self._stats_pool().submit(self._count_now, vk)
        return f

    def stats(self) -> dict:
        """bug_stale_stats: kept for 20 seconds (it is asked on every page open).
        2.38.1: a big catalog is never counted on the caller's thread again — the numbers seen last come back at once and
        it is counted in the background (when it changed, or every 10 minutes). A small one: as before."""
        vk = self._vkey()
        c = self.__dict__.setdefault("_stats_cs", {}).get(vk)
        big = getattr(self, "_stats_took", 0.0) >= self.SLOW_S
        if c and time.time() - c[0] < (self.BIG_TTL if big else 20):
            return dict(c[1])
        known = self.stats_known() if (big or c is None) else None
        if known is not None and (big or self._saved_took(vk) >= self.SLOW_S):
            self._stats_took = max(getattr(self, "_stats_took", 0.0), self.SLOW_S)
            try:
                self._count_bg(vk)
            except RuntimeError:                   # the interpreter is closing
                pass
            return dict(known)
        return dict(self._count_now(vk))

    def _saved(self, vk) -> dict | None:
        try:
            raw = self.db.meta_get("mvstats:" + self._vk_s(vk), "")
            return json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001
            return None

    def _saved_took(self, vk) -> float:
        s = self._saved(vk)
        return float(s.get("took") or 0) if s else 0.0

    def stats_known(self) -> dict | None:
        """2.36.0: never waits. The numbers this view saw last (kept even after the 20 seconds), or None the first time.
        The caller asks for fresh ones in the background (stats_fresh).
        2.38.1: after a restart, the numbers kept in the database."""
        try:
            vk = self._vkey()
        except Exception:  # noqa: BLE001
            return None
        hit = self.__dict__.get("_stats_last", {}).get(vk)
        if hit:
            return dict(hit)
        s = self._saved(vk)
        if s and isinstance(s.get("st"), dict):
            self.__dict__.setdefault("_stats_last", {})[vk] = s["st"]
            if (s.get("took") or 0) >= self.SLOW_S:
                self._stats_took = max(getattr(self, "_stats_took", 0.0), float(s["took"]))
            return dict(s["st"])
        return None

    def stats_soon(self) -> dict | None:
        """2.36.0: stats_known(), and fresh numbers are asked for in the background for the next time."""
        known = self.stats_known()
        try:
            import asyncio
            t = self.__dict__.get("_stats_bg")
            if t is None or t.done():
                self._stats_bg = asyncio.get_running_loop().create_task(self.stats_fresh())
        except RuntimeError:                       # no running loop (tests, scripts): the old way
            return self.stats()
        return known

    async def stats_fresh(self) -> tuple[dict, list[dict]]:
        """2.36.0: the numbers and the top genres, worked out in a thread (a big catalog never stops the bot)."""
        import asyncio
        loop = asyncio.get_running_loop()
        vk = self._vkey()
        c = self.__dict__.get("_stats_cs", {}).get(vk)
        big = getattr(self, "_stats_took", 0.0) >= self.SLOW_S
        if c and time.time() - c[0] < (self.BIG_TTL if big else 20):
            st = dict(c[1])
        else:                                      # 2.38.1: on its own thread — never in the queue of the scans
            st = dict(await asyncio.wrap_future(self._count_bg(vk)))
        g = await loop.run_in_executor(self._stats_pool(), self.genre_counts) if st.get("titles") else []
        return st, g

    def _vkey(self):
        """The viewer's view of the catalog (restrict): titles and genres it may see. Caches are kept per view."""
        r = getattr(getattr(self, "hub", None), "restrict", None)
        if r is None:
            return 0
        return (hash(r.blocked()), tuple(sorted(r.hidden_genres())))

    @property
    def _stats_c(self):
        return self.__dict__.get("_stats_cs", {}).get(self._vkey())

    @_stats_c.setter
    def _stats_c(self, value) -> None:
        if value is None:
            self.__dict__.pop("_stats_cs", None)

    @property
    def _home_hit(self):
        return self.__dict__.setdefault("_home_hits", {}).get(self._vkey())

    @_home_hit.setter
    def _home_hit(self, value) -> None:
        hits = self.__dict__.setdefault("_home_hits", {})
        if value is None:
            hits.clear()
            self.__dict__.pop("_stats_cs", None)
        else:
            if len(hits) > 32:
                hits.clear()
            hits[self._vkey()] = value

    def _stats(self) -> dict:
        one = lambda sql: (self.db.q_side(sql) or [None])[0]          # noqa: E731 - 2.38.1: beside the bot, not in its way
        r = one("SELECT SUM(type='movie') mv, SUM(type='series') se, SUM(poster!='') po, SUM(enriched=0) pend, "
                        "COUNT(*) n FROM movies WHERE hidden=0 AND rvis(id)")
        net = one("SELECT COUNT(DISTINCT CASE WHEN tmdb_id>0 THEN type||tmdb_id ELSE 'k'||id END) c FROM movies WHERE hidden=0 AND rvis(id)")
        return {"net": net["c"] if net else 0,
                "movies": r["mv"] or 0, "series": r["se"] or 0, "with_poster": r["po"] or 0, "pending": r["pend"] or 0,
                "titles": r["n"] or 0, "sources": one("SELECT COUNT(*) c FROM movie_sources")["c"],
                "tmdb": bool(self.tmdb_key()), "groups": len(self.groups())}

    def thumb_sig(self, mid: int) -> str:
        return hmac.new(self.hub.s.secret_key.encode(), f"thumb:{mid}".encode(), hashlib.sha256).hexdigest()[:16]

    def _genre_map(self, ids: list[int]) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in self.db.q(f"SELECT movie_id, genre FROM movie_genres WHERE movie_id IN ({','.join('?' * len(chunk))})",
                               tuple(chunk)):
                out.setdefault(r["movie_id"], []).append(r["genre"])
        return out

    def cards(self, rows) -> list[dict]:
        from .. import features as _f
        gm = self._genre_map([r["id"] for r in rows])
        has_tg = self.hub.tguser.configured()
        perf = getattr(self.hub, "perf", None) if _f.on("thumb_cache_disk") else None      # wave 8: our own cached pictures
        out = []
        rs = getattr(self.hub, "restrict", None)
        hg = rs.hidden_genres() if rs is not None else set()
        for r in rows:
            gl = sorted((g for g in gm.get(r["id"], []) if g not in hg), key=lambda g: G.ORDER.index(g) if g in G.ORDER else 99)
            thumb = ""
            logo = _f.on("logo_poster_detect") and "poster_is_logo" in r.keys() and r["poster_is_logo"]
            if not r["poster"] and has_tg and not logo:
                thumb = f"/api/movies/thumb/{r['id']}?t={self.thumb_sig(r['id'])}"
            out.append({"id": r["id"], "type": r["type"], "title": r["title"], "title_en": r["title_en"],
                        "year": r["year"], "rating": r["rating"], "genres": [G.name(g) for g in gl[:3] if G.name(g)],
                        "poster": img(r["poster"], "w342"), "backdrop": img(r["backdrop"], "w780"), "thumb": thumb,
                        "quality": r["quality"], "count": r["n_sources"], "added": int(r["added"] or 0),
                        "flags": [x for x in (r["flags"] if "flags" in r.keys() else "").split(",") if x]
                        if _f.on("audio_lang_badges") else []})
            if perf is not None:
                out[-1].update(perf.card_images(out[-1], r["poster"], r["backdrop"]))
        return out

    def groups(self) -> list[dict]:
        rows = self.db.q("SELECT s.chat_id, COUNT(DISTINCT s.movie_id) n FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                         "WHERE s.src='grp' AND m.hidden=0 AND rvis(m.id) GROUP BY s.chat_id ORDER BY n DESC")
        titles = {g["chat_id"]: g["title"] for g in self.db.q("SELECT chat_id, title FROM tg_groups")}
        out = [{"id": str(r["chat_id"]), "title": titles.get(r["chat_id"]) or str(r["chat_id"]), "count": r["n"]} for r in rows]
        lib = self.db.one("SELECT COUNT(DISTINCT s.movie_id) n FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                          "WHERE s.src='lib' AND m.hidden=0 AND rvis(m.id)")["n"]
        if lib:
            out.append({"id": "lib", "title": "הספרייה של הבוט", "count": lib})
        return out

    def genre_counts(self) -> list[dict]:
        rows = self.db.q_side("SELECT g.genre, COUNT(*) n FROM movie_genres g JOIN movies m ON m.id=g.movie_id WHERE m.hidden=0 AND rvis(m.id) "
                         "GROUP BY g.genre")
        rs = getattr(self.hub, "restrict", None)
        hg = rs.hidden_genres() if rs is not None else set()
        cnt = {r["genre"]: r["n"] for r in rows if r["genre"] not in hg}
        order = [g for g in G.ORDER if cnt.get(g)] + sorted((g for g in cnt if g not in G.ORDER), key=lambda g: -cnt[g])
        return [{"id": g, "name": G.name(g), "count": cnt[g]} for g in order if G.name(g)]

    def browse(self, q: str = "", genre: int | None = None, group: str = "", type_: str = "", sort: str = "new",
               offset: int = 0, limit: int = 30, total: bool = False, extra: tuple[list, list] | None = None) -> dict:
        limit = min(max(int(limit), 1), 60)
        where, args, join = ["m.hidden=0 AND rvis(m.id)"], [], ""
        if extra:                                # wave 4: year / rating / kids
            where += extra[0]
            args += list(extra[1])
        fts = "movies_fts"
        if q.strip():
            toks = re.findall(r"\w+", q, re.UNICODE)[:6]
            if not toks:
                return {"items": [], "more": False}
            from . import hesearch as HS
            if HS.has_hebrew(q) and self._nfts_ready():       # 2.39.0: Hebrew normalized (niqqud, finals, full/defective)
                fts = "movies_nfts"
                HS.sync(self.db, 2000)
                m_q = HS.match(q)
            else:
                m_q = " ".join(f'"{t}"*' for t in toks)
            if not m_q:
                return {"items": [], "more": False}
            join = f"JOIN {fts} f ON f.rowid=m.id"
            where.append(f"{fts} MATCH ?")
            args.append(m_q)
        if genre:
            rs = getattr(self.hub, "restrict", None)
            if rs is not None and not rs.genre_ok(int(genre)):          # genre_visibility: a hidden genre is empty
                return {"items": [], "more": False, **({"total": 0} if total else {})}
            where.append("EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id AND g.genre=?)")
            args.append(int(genre))
        if group:
            if group == "lib":
                where.append("EXISTS (SELECT 1 FROM movie_sources s WHERE s.movie_id=m.id AND s.src='lib')")
            elif group.lstrip("-").isdigit():
                where.append("EXISTS (SELECT 1 FROM movie_sources s WHERE s.movie_id=m.id AND s.chat_id=? AND s.src='grp')")
                args.append(int(group))
        if type_ in ("movie", "series"):
            where.append("m.type=?")
            args.append(type_)
        from .. import features as _f
        orders = {"rating": "m.rating DESC, m.votes DESC", "year": "m.year DESC, m.added DESC",
                  "az": "m.title COLLATE NOCASE", "new": "m.added DESC"}
        if _f.on("sort_options"):
            orders.update(old="m.year ASC, m.added ASC", size="(SELECT MAX(s.size) FROM movie_sources s WHERE s.movie_id=m.id) DESC")
        if _f.on("most_sent_sort"):
            orders["sent"] = "m.send_count DESC, m.added DESC"
        order = orders.get(sort, "m.added DESC")
        order_args: list = []
        if q.strip() and sort == "new":
            order = f"bm25({fts}), m.added DESC"
            if _f.on("search_ranking"):          # exact names first, then BM25 with a little weight for popular / rated
                order = ("CASE WHEN lower(m.title)=lower(?) OR lower(m.title_en)=lower(?) THEN 0 ELSE 1 END, "
                         f"bm25({fts}) - MIN(m.send_count, 200) * 0.01 - m.rating * 0.05, m.added DESC")
                order_args = [q.strip(), q.strip()]
        rows = self.db.q(f"SELECT m.* FROM movies m {join} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
                         (*args, *order_args, limit + 1, int(offset)))
        out = {"items": self.cards(rows[:limit]), "more": len(rows) > limit}
        extra_n = 0
        base_where, base_args = list(where), list(args)          # the same filters without the full-text part
        if f"{fts} MATCH ?" in base_where:
            i = base_where.index(f"{fts} MATCH ?")
            off = sum(w.count("?") for w in base_where[:i])
            base_where.pop(i)
            base_args.pop(off)
        if q.strip() and not offset and len(rows) <= limit:     # wave 6: fuzzy / partial / transliteration / people / plot
            ids = self.searchx.match(q, limit - len(rows), {r["id"] for r in rows}) if any(_f.on(k) for k in (
                "he_fuzzy_search", "partial_word_search", "translit_search", "search_by_actor", "search_by_plot")) else []
            if ids:
                got = {r["id"]: r for r in self.db.q(f"SELECT m.* FROM movies m WHERE {' AND '.join(base_where)} AND m.id IN "
                                                     f"({','.join('?' * len(ids))})", (*base_args, *ids))}
                more = [got[i] for i in ids if i in got]
                out["items"] += self.cards(more)
                extra_n = len(more)
        if total:                                # results_count: "נמצאו 128 תוצאות"
            out["total"] = self.db.one(f"SELECT COUNT(*) c FROM movies m {join} WHERE {' AND '.join(where)}", tuple(args))["c"] + extra_n
        return out

    def _nfts_ready(self) -> bool:
        """The Hebrew index is used once it is complete (built in the background on a big catalog, see v239), and
        always on a small one (built here at once)."""
        if getattr(self, "_nfts_ok", None) is None:
            try:
                from . import hesearch as HS
                HS.ensure(self.db)
                if self.db.one("SELECT COUNT(*) c FROM movies_nfts_dirty")["c"] <= 5000:
                    HS.sync(self.db, 5000)
                self._nfts_ok = True
            except Exception:  # noqa: BLE001 - an sqlite without fts5 options: the regular index
                log.exception("hebrew search index")
                self._nfts_ok = False
        if not self._nfts_ok:
            return False
        return not self.db.one("SELECT 1 FROM movies_nfts_dirty LIMIT 1 OFFSET 2000")     # (a backlog: the old index meanwhile)

    def search(self, q: str, limit: int = 8) -> list[dict]:
        return self.browse(q=q, limit=limit)["items"] if q.strip() else []

    def home(self) -> dict:
        """The home screen. With the switch `home_cache` it is kept for a short time instead of being rebuilt on every open."""
        from .. import features
        if not features.on("home_cache"):
            return self._home()
        ttl = int(features.cfg("home_cache", "ttl", 60) or 0)
        hit = getattr(self, "_home_hit", None)
        if hit and ttl and hit[2] == self.stats()["titles"]:
            if time.time() - hit[0] >= ttl:
                self._home_refresh_bg()      # old copy now (instant), a fresh one is built for the next open
            return hit[1]
        return self._home_store()

    def _home_store(self) -> dict:
        out = self._home()
        self._home_hit = (time.time(), out, out["stats"]["titles"] if "stats" in out else 0)
        return out

    def _home_refresh_bg(self) -> None:
        import contextvars
        import threading
        if getattr(self, "_home_busy", False):
            return
        self._home_busy = True
        ctx = contextvars.copy_context()               # the same viewer in the thread (restrict)

        def run():
            try:
                self._home_store()
            except Exception:  # noqa: BLE001 - the old copy stays; the next open tries again
                pass
            finally:
                self._home_busy = False
        threading.Thread(target=lambda: ctx.run(run), daemon=True).start()

    def _home(self) -> dict:
        db = self.db
        st = self.stats()
        if not st["titles"]:
            return {"stats": st, "hero": [], "rows": [], "genres": [], "groups": [], "suggest": []}
        from .. import features as _ff
        rnd = random.Random(_ff.today())                     # bug_timezone: the daily picks change at midnight in Israel
        recent = db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) ORDER BY added DESC LIMIT 24")
        top = db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND rating>=6.8 AND votes>=80 "
                   "ORDER BY rating * (1 - 1.0/(1+votes/400.0)) DESC LIMIT 24")
        series = db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND type='series' ORDER BY added DESC LIMIT 24")
        rows = [{"id": "recent", "title": "נוספו לאחרונה", "kind": "recent", "items": self.cards(recent)}]
        try:
            gr = self.personal.global_rows()
            feat = [r for r in gr if r["id"] == "featured"]
            rows = feat + rows + [r for r in gr if r["id"] != "featured"]                     # featured first
        except Exception:  # noqa: BLE001 - extra rows never break the home screen
            pass
        if len(top) >= 4:
            rows.append({"id": "top", "title": "הכי מדורגים", "kind": "top", "items": self.cards(top)})
        if len(series) >= 3:
            rows.append({"id": "series", "title": "סדרות", "kind": "series", "items": self.cards(series)})
        gl = self.genre_counts()
        for g in [g for g in gl if g["count"] >= 3][:9]:
            items = db.q("SELECT m.* FROM movie_genres g JOIN movies m ON m.id=g.movie_id WHERE g.genre=? AND m.hidden=0 AND rvis(m.id) "
                         "ORDER BY (m.poster!='') DESC, m.added DESC LIMIT 20", (g["id"],))
            rows.append({"id": f"g:{g['id']}", "title": g["name"], "kind": "genre", "genre": g["id"],
                         "count": g["count"], "items": self.cards(items)})
        grs = self.groups()
        from .. import features as _fg
        fixed = _fg.on("home_rows_fix")               # 2.31.0: by when the GROUP posted the file, and no title twice
        shown: set[int] = set()
        for g in [g for g in grs if g["count"] >= 3][:6]:
            if fixed:
                if g["id"] == "lib":
                    items = db.q("SELECT m.*, MAX(s.ts) AS gts FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                                 "WHERE s.src='lib' AND m.hidden=0 AND rvis(m.id) GROUP BY m.id ORDER BY gts DESC LIMIT 80")
                else:
                    items = db.q("SELECT m.*, MAX(s.ts) AS gts FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                                 "WHERE s.chat_id=? AND s.src='grp' AND m.hidden=0 AND rvis(m.id) GROUP BY m.id ORDER BY gts DESC LIMIT 80",
                                 (int(g["id"]),))
                items = [r for r in items if r["id"] not in shown][:20]
                if len(items) < 3:
                    continue
                shown.update(r["id"] for r in items)
            elif g["id"] == "lib":
                items = db.q("SELECT DISTINCT m.* FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.src='lib' "
                             "AND m.hidden=0 AND rvis(m.id) ORDER BY m.added DESC LIMIT 20")
            else:
                items = db.q("SELECT DISTINCT m.* FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.chat_id=? "
                             "AND s.src='grp' AND m.hidden=0 AND rvis(m.id) ORDER BY m.added DESC LIMIT 20", (int(g["id"]),))
            rows.append({"id": f"c:{g['id']}", "title": g["title"], "kind": "group", "group": g["id"],
                         "count": g["count"], "items": self.cards(items)})
        # smart banners: newest with art, best rated, today's pick, newest series
        hero, used = [], set()

        def pick(row, badge):
            if row and row["id"] not in used and len(hero) < 6:
                used.add(row["id"])
                c = self.cards([row])[0]
                c.update(badge=badge, overview=(row["overview"] or "")[:220])
                hero.append(c)

        art = db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND backdrop!='' ORDER BY added DESC LIMIT 60")
        # 2.37.0: like METFLIX — the first banner is always the newest title in the library (also without a backdrop:
        # its poster fills the banner), then the newest with art
        newest = db.one("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND (backdrop!='' OR poster!='') ORDER BY added DESC LIMIT 1")
        if newest:
            pick(newest, "עלה עכשיו")
        for r in art[:2]:
            pick(r, "חדש בספרייה")
        good = [r for r in art if r["rating"] >= 7.3]
        rnd.shuffle(good)
        for r in good[:2]:
            pick(r, f"דירוג {r['rating']:.1f}")
        if art:
            pick(rnd.choice(art), "הבחירה של היום")
        s_art = [r for r in art if r["type"] == "series"]
        if s_art:
            pick(s_art[0], "פרקים חדשים")
        if len(hero) < 3:                           # no TMDB art yet: generated banners from the newest titles
            for r in recent[:5]:
                pick(r, "נוסף לאחרונה")
        sugg = [r["title"] for r in rnd.sample(recent, min(6, len(recent)))]
        return {"stats": st, "hero": hero, "rows": rows, "genres": gl, "groups": grs, "suggest": sugg}

    def item(self, mid: int) -> dict | None:
        r = self.db.one("SELECT * FROM movies WHERE id=? AND rvis(id)", (mid,))      # restrict: not for this viewer = no title
        if not r:
            return None
        card = self.cards([r])[0]
        rs = getattr(self.hub, "restrict", None)
        hg = rs.hidden_genres() if rs is not None else set()
        gl = [g["genre"] for g in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,)) if g["genre"] not in hg]
        titles = {g["chat_id"]: g["title"] for g in self.db.q("SELECT chat_id, title FROM tg_groups")}
        srcs = self.db.q("SELECT * FROM movie_sources WHERE movie_id=? ORDER BY season, episode, part, size DESC", (mid,))
        out_src = []
        for s in srcs:
            where = "הספרייה של הבוט" if s["src"] == "lib" else (titles.get(s["chat_id"]) or "קבוצה")
            if r["type"] == "series":
                label = (f"עונה {s['season']} · פרק {s['episode']}" if s["episode"] else f"עונה {s['season']}")
            else:
                label = f"חלק {s['part']}" if s["part"] else "הסרט המלא"
            out_src.append({"id": s["id"], "chat_id": s["chat_id"], "label": label, "season": s["season"], "episode": s["episode"],
                            "part": s["part"], "quality": s["quality"], "size": _hsize(s["size"]),
                            "minutes": round(s["duration"] / 60) if s["duration"] else 0, "where": where,
                            "ready": bool(s["file_row"]), "name": s["name"]})
            if "dead" in s.keys() and s["dead"]:
                out_src[-1]["dead"] = True
        from .. import features as _f
        qo = _f.on("quality_order")                        # 20.1: the highest quality first, always
        qr = (lambda s: -Q_RANK.get(s["quality"], 1 if s["quality"] else 0))
        if r["type"] != "series":
            gx = getattr(self.hub, "groups", None)        # group_priority: good groups win among duplicates
            pr = (lambda c: gx.priority(c)) if gx and _f.on("group_priority") else (lambda c: 0)
            out_src.sort(key=lambda s: (s["part"], qr(s), -pr(s["chat_id"])) if qo else
                         (s["part"], -pr(s["chat_id"]), -Q_RANK.get(s["quality"], 0)))
        elif qo:
            out_src.sort(key=lambda s: (s["season"], s["episode"], s["part"], qr(s)))
        if _f.on("dead_file_check") or _f.on("sampled_file_check") or _f.on("auto_source_fallback"):
            # wave 8: a copy that was found deleted goes last (a series keeps its episode order; only within the same episode)
            out_src.sort(key=lambda s: (s["season"], s["episode"], s["part"], bool(s.get("dead"))) if r["type"] == "series" else (s["part"], bool(s.get("dead"))))
            if qo:                                        # dead copies last, and within the rest: by quality
                out_src.sort(key=lambda s: (s["season"], s["episode"], s["part"], bool(s.get("dead")), qr(s)) if r["type"] == "series"
                             else (s["part"], bool(s.get("dead")), qr(s)))
            for x in out_src:
                if x.get("dead"):
                    x["where"] += " · ⚠️ ייתכן שנמחק"
        if _f.on("file_tags"):
            fl = {x["id"]: x["flags"] for x in self.db.q("SELECT id, flags FROM movie_sources WHERE movie_id=?", (mid,))}
            for x in out_src:
                x["tags"] = [{"dub": "מדובב", "sub": "מתורגם", "hard": "כתוביות צרובות"}[t] for t in (fl.get(x["id"]) or "").split(",") if t]
        from . import watch_mode
        if watch_mode.on():                           # 2.40.4: may this file open in Telegram's own player?
            fl = {x["id"]: x["flags"] for x in self.db.q("SELECT id, flags FROM movie_sources WHERE movie_id=?", (mid,))}
            mrow = dict(r)
            for x in out_src:
                x["tg"] = not watch_mode.needs_subs(mrow, fl.get(x["id"]) or "")
        if _f.on("genre_confirm"):
            card["genre_info"] = self.admin.genre_info(mid)
            card["genre_ids"] = gl
        if _f.on("last_update_info"):
            card["updated"] = {"tmdb_at": r["enriched_at"], "genre_src": self.admin.genre_info(mid)["src"]}
        card["genre_ids"] = [g for g in gl if G.name(g)]   # 2.34.0: a tap on a genre opens its page
        card["note"] = r["note"]                       # (removed by the API for non-admins)
        card.update(overview=r["overview"], genres=[G.name(g) for g in gl if G.name(g)], sources=out_src,
                    tmdb=bool(r["tmdb_id"]), votes=r["votes"], seasons=sorted({s["season"] for s in out_src if s["season"]}))
        return card

    @staticmethod
    def _source_gone(e: Exception) -> bool:
        """auto_source_fallback: errors that mean "this copy is gone" (not "the user blocked the bot" or "slow down")."""
        d = str(getattr(e, "description", "") or e).lower()
        if any(x in d for x in ("blocked by the user", "user is deactivated", "chat not found", "too many requests", "retry after")):
            return False
        return True

    def hide(self, mid: int, hidden: bool = True) -> None:
        self.db.x("UPDATE movies SET hidden=? WHERE id=?", (1 if hidden else 0, mid))

    # ================================================================== sending
    async def send(self, source_id: int, uid: int) -> str:
        sending = self.__dict__.setdefault("_in_flight", {})          # bug_double_send: a double tap while sending sends once
        now = time.time()
        for k in [k for k, t in sending.items() if now - t > 120]:
            sending.pop(k, None)
        if (uid, source_id) in sending:
            raise MovieError("הקובץ כבר בדרך אליך 🙂")
        rs = getattr(self.hub, "restrict", None)
        if rs is not None:                                            # restrict: checked for the receiver, not the caller
            row = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (source_id,))
            if row and not rs.visible(row["movie_id"], uid):
                raise MovieError("הקובץ לא נמצא.")
        sending[(uid, source_id)] = now
        try:
            return await self._send_tracked(source_id, uid)
        finally:
            sending.pop((uid, source_id), None)

    async def _send_tracked(self, source_id: int, uid: int) -> str:
        more = getattr(self.hub, "more", None)
        perf = getattr(self.hub, "perf", None)
        try:
            name = await self._send(source_id, uid)
        except Exception as e:
            if more:
                more.send_stat(False, e)                  # wave 7: send_success_rate
            if not (perf and _feat_on("auto_source_fallback")) or not self._source_gone(e):
                raise
            orig, name = source_id, None
            for alt in perf.alternatives(source_id)[:4]:  # wave 8: auto_source_fallback - another copy of the same file
                try:
                    name = await self._send(alt, uid)
                    source_id = alt
                    break
                except Exception:  # noqa: BLE001
                    continue
            if name is None:
                raise e
            try:                                          # the copy that failed is marked, so it goes last next time
                perf.ensure_dead_col()
                self.db.x("UPDATE movie_sources SET dead=1 WHERE id=?", (orig,), mark_dirty=False)
            except Exception:  # noqa: BLE001
                pass
        if more:
            more.send_stat(True)
        try:                                     # surprise_me / continue_watching / history: what this user received
            from .. import wave3
            r = self.personal.record_send(uid, source_id)
            if r:
                wave3.record_seen(self.db, uid, r["movie_id"])
        except Exception:  # noqa: BLE001
            pass
        return name

    async def _send(self, source_id: int, uid: int) -> str:
        s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (source_id,))
        if not s:
            raise MovieError("הקובץ לא נמצא בקטלוג.")
        tg, db, mode = self.hub.tg, self.db, self.hub.s.send_mode
        if s["file_row"]:
            try:
                name = await filelib.send_file(tg, db, s["file_row"], uid, mode)
                self._copy_later(s["file_row"], s)
                return name
            except (LookupError, TGError):
                if s["src"] == "lib":
                    raise MovieError("לא הצלחתי לשלוח: הקובץ הוסר מהספרייה. ודא שהתחלת שיחה עם הבוט (/start).") from None
                db.x("UPDATE movie_sources SET file_row=0 WHERE id=?", (s["id"],))       # stale copy: bridge again
        file_row = await self.bridge_row(s)
        try:
            name = await filelib.send_file(tg, db, file_row, uid, mode)
        except (LookupError, TGError) as e:
            raise MovieError("השליחה נכשלה. ודא שהתחלת שיחה עם הבוט (/start).") from e
        self._copy_later(file_row, s)
        return name

    async def bridge_row(self, s) -> int:
        """A group file the bot can't see yet: the account re-sends it to the bot (by reference), and the bot keeps it in
        its library. -> the files row. One bridge per file at a time; others wait for it."""
        if s["src"] != "grp":
            raise MovieError("הקובץ לא זמין.")
        tgu = self.hub.tguser
        if not tgu.configured():
            raise MovieError("הסרט נמצא בקבוצה שנסרקה מחשבון הטלגרם של המנהל, ואין כרגע חיבור לחשבון. המנהל צריך לשלוח /login.")
        key = (s["chat_id"], s["msg_id"])
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        lst = self.waiters.setdefault(key, [])
        lst.append(fut)
        first = len(lst) == 1
        own = 0
        from ..tguser.manager import TgUserError
        try:
            if first:
                own = await tgu.bridge(s["chat_id"], s["msg_id"], f"⟦gm:{s['chat_id']}:{s['msg_id']}⟧")
            file_row = await asyncio.wait_for(asyncio.shield(fut), 120)
        except TgUserError as e:
            for f in self.waiters.pop(key, []):
                if not f.done():
                    f.set_exception(MovieError(str(e)))
            raise MovieError(str(e)) from None
        except asyncio.TimeoutError:
            raise MovieError("הקובץ לא הגיע לבוט בזמן (אולי הוא גדול וטלגרם איטית). נסה שוב בעוד דקה.") from None
        finally:
            if key in self.waiters and fut in self.waiters[key]:
                self.waiters[key].remove(fut)
                if not self.waiters[key]:
                    self.waiters.pop(key, None)
        if own:
            asyncio.create_task(tgu.hide_own(own))
        return file_row

    async def on_bridge(self, m: dict) -> bool:
        """A group file that your account just re-sent to the bot: keep it in the library and wake up the senders."""
        cap = m.get("caption") or ""
        t = TAG.search(cap)
        if not t:
            return False
        chat_id, msg_id = int(t.group(1)), int(t.group(2))
        clean = dict(m)
        clean["caption"] = TAG.sub("", cap).strip()
        added = filelib.index_message(self.db, clean)
        if added:
            row_id = added["id"]
        else:
            media = filelib.extract_media(clean)
            row = self.db.one("SELECT id FROM files WHERE file_unique_id=?", (media["file_unique_id"],)) if media else None
            row_id = row["id"] if row else 0
        if row_id:
            self.db.x("UPDATE movie_sources SET file_row=? WHERE ref=?", (row_id, f"g:{chat_id}:{msg_id}"))
            self.db.meta_set("movies_file", str(max(int(self.db.meta_get("movies_file", "0") or 0), row_id)))
        for f in self.waiters.get((chat_id, msg_id), []):
            if not f.done():
                if row_id:
                    f.set_result(row_id)
                else:
                    f.set_exception(MovieError("הקובץ הגיע לבוט בלי פרטים. נסה שוב."))
        return True

    # ================================================================== posters from Telegram (no TMDB)
    def _thumb_dir(self) -> str:
        base = os.path.dirname(self.hub.s.db_path) if self.hub.s.db_path not in (":memory:", "") else tempfile.gettempdir()
        d = os.path.join(base or ".", "thumbs")
        os.makedirs(d, exist_ok=True)
        return d

    async def thumb(self, mid: int) -> bytes | None:
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready() and v.topic("photos"):        # 2.31.0: previews live in 🖼, not on the server
            data = await v.thumb_get(mid)
            if data:
                return data
        path = os.path.join(self._thumb_dir(), f"{mid}.jpg")
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
        if time.time() - self._thumb_fail.get(mid, 0) < 3600 or not self.hub.tguser.configured():
            return None
        s = self.db.one("SELECT chat_id, msg_id FROM movie_sources WHERE movie_id=? AND src='grp' ORDER BY ts DESC LIMIT 1",
                        (mid,))
        if not s:
            return None
        if self._thumb_sem is None:
            self._thumb_sem = asyncio.Semaphore(2)
        async with self._thumb_sem:
            try:
                data = await asyncio.wait_for(self.hub.tguser.thumb(s["chat_id"], s["msg_id"]), 25)
            except Exception as e:  # noqa: BLE001
                log.info("thumb %s failed: %s", mid, e)
                data = None
        if not data:
            self._thumb_fail[mid] = time.time()
            return None
        if v is not None and v.ready() and v.topic("photos"):
            row = self.db.one("SELECT rflags FROM movies WHERE id=?", (mid,))
            if not (row and row["rflags"]) and await v.thumb_put(mid, data):     # restricted: never in the shared group
                return data
        with open(path, "wb") as f:
            f.write(data)
        return data
