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
TAG = re.compile(r"⟦gm:(-?\d+):(\d+)⟧")
TMDB_META = "tmdb_key_enc"
STORE_META = "movies_store"
Q_RANK = {"4K": 6, "2160p": 6, "1080p": 5, "1080i": 5, "720p": 4, "576p": 3, "480p": 2, "360p": 1, "": 0}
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
        if not self.store() or not file_row:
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

    def tmdb(self) -> TMDB | None:
        k = self.tmdb_key()
        return TMDB(self.hub.router.client, k) if k else None

    # ================================================================== building
    def build(self, full: bool = False) -> dict:
        """Add every new video (from the groups and from the library) to the catalog. Synchronous and fast; call it
        through asyncio.to_thread from async code when the tables are big."""
        db = self.db
        last = 0 if full else int(db.meta_get("movies_rowid", "0") or 0)
        seen = added = 0
        touched: set[int] = set()
        before = db.one("SELECT COUNT(*) c FROM movies")["c"]
        while True:
            rows = db.q("SELECT rowid AS rid, chat_id, msg_id, ts, text, kind, file_name, size, mime, duration "
                        "FROM tg_messages WHERE rowid>? AND kind IN ('video','file','other') ORDER BY rowid LIMIT 3000",
                        (last,))
            if not rows:
                break
            with db._lock:
                cur = db.conn.cursor()
                for r in rows:
                    last = r["rid"]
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
        added = db.one("SELECT COUNT(*) c FROM movies")["c"] - before
        if touched:
            db.dirty = True
        return {"files": seen, "new_titles": added, "titles": before + added}

    def _from_group_row(self, cur, r) -> int | None:
        fname, mime, kind, cap = r["file_name"] or "", r["mime"] or "", r["kind"], r["text"] or ""
        video = P.is_video(kind, mime, fname)
        if not video and kind == "file" and not fname and not mime and STRONG_VIDEO_WORDS.search(cap):
            video = True                                     # rows saved before file details were kept
        if not video:
            return None
        if (r["duration"] and r["duration"] < MIN_DURATION) or (r["size"] and r["size"] < MIN_SIZE):
            return None
        p = P.parse(fname, cap)
        if not p:
            return None
        return self._upsert(cur, p, G.from_text(cap), {
            "ref": f"g:{r['chat_id']}:{r['msg_id']}", "src": "grp", "chat_id": r["chat_id"], "msg_id": r["msg_id"],
            "file_row": 0, "name": fname or p["title"], "size": r["size"] or 0, "duration": r["duration"] or 0,
            "ts": r["ts"] or 0})

    def _from_file_row(self, cur, f) -> int | None:
        if not P.is_video(f["kind"], f["mime"], f["name"]):
            return None
        if cur.execute("SELECT 1 FROM movie_sources WHERE file_row=? AND src='grp'", (f["id"],)).fetchone():
            return None                                       # a group file the bot already keeps (bridge copy)
        p = P.parse(f["name"], f["caption"])
        if not p:
            return None
        return self._upsert(cur, p, G.from_text(f["caption"]), {
            "ref": f"f:{f['id']}", "src": "lib", "chat_id": f["chat_id"], "msg_id": f["message_id"],
            "file_row": f["id"], "name": f["name"], "size": f["size"], "duration": 0, "ts": f["added"]})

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
        if not keys:
            return 0
        mid = None
        for k in keys:
            row = cur.execute("SELECT movie_id FROM movie_keys WHERE key=?", (k,)).fetchone()
            if row:
                mid = row[0]
                break
        if mid is None:
            cur.execute("INSERT OR IGNORE INTO movies(key,type,title,title_en,orig_title,year,added) VALUES(?,?,?,?,?,?,?)",
                        (keys[0], p["type"], p["title"], p["title_en"], p["title_he"] or p["title_en"], p["year"], src["ts"]))
            mid = cur.execute("SELECT id FROM movies WHERE key=?", (keys[0],)).fetchone()[0]
        else:
            m = cur.execute("SELECT title, title_en, year, enriched FROM movies WHERE id=?", (mid,)).fetchone()
            if m and m[3] != 1:                                    # not from TMDB yet: improve what we know
                title = m[0]
                if p["title_he"] and not P._HEB.search(title or ""):
                    title = p["title_he"]
                cur.execute("UPDATE movies SET title=?, title_en=?, year=? WHERE id=?",
                            (title, m[1] or p["title_en"], m[2] or p["year"], mid))
        for k in keys:
            cur.execute("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES(?,?)", (k, mid))
        cur.execute(
            "INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,duration,quality,season,episode,"
            "part,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE SET movie_id=excluded.movie_id, "
            "name=excluded.name, size=excluded.size, duration=excluded.duration, quality=excluded.quality, "
            "season=excluded.season, episode=excluded.episode, part=excluded.part",
            (mid, src["ref"], src["src"], src["chat_id"], src["msg_id"], src["file_row"], src["name"][:300],
             src["size"], src["duration"], p["quality"], p["season"], p["episode"], p["part"], src["ts"]))
        for g in genre_ids:
            cur.execute("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, g))
        return mid

    def _refresh(self, ids) -> None:
        ids = [i for i in ids if i]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            rows = self.db.q(f"SELECT movie_id, COUNT(*) n, MAX(ts) t, GROUP_CONCAT(quality) q FROM movie_sources "
                             f"WHERE movie_id IN ({marks}) GROUP BY movie_id", tuple(chunk))
            with self.db._lock:
                for r in rows:
                    qs = [q for q in (r["q"] or "").split(",") if q]
                    best = max(qs, key=lambda q: Q_RANK.get(q, 0)) if qs else ""
                    self.db.conn.execute("UPDATE movies SET n_sources=?, added=MAX(added, ?), quality=? WHERE id=?",
                                         (r["n"], r["t"] or 0, best, r["movie_id"]))
                self.db.conn.commit()

    async def build_async(self, full: bool = False) -> dict:
        if self._build_lock is None:
            self._build_lock = asyncio.Lock()
        async with self._build_lock:
            return await asyncio.to_thread(self.build, full)

    # ================================================================== enrichment
    async def enrich(self, limit: int | None = None, progress=None, retry_missing: bool = False) -> dict:
        t = self.tmdb()
        if not t:
            return {"found": 0, "missing": 0, "skipped": True}
        where = "enriched IN (0,2)" if retry_missing else "enriched=0"
        rows = self.db.q(f"SELECT id, type, title, title_en, orig_title, year FROM movies WHERE {where} AND hidden=0 "
                         f"ORDER BY added DESC" + (f" LIMIT {int(limit)}" if limit else ""))
        found = missing = 0
        total = len(rows)

        async def one(r):
            nonlocal found, missing
            primary = r["title_en"] or r["title"]
            alt = r["title"] if r["title"] != primary else (r["orig_title"] if r["orig_title"] != primary else "")
            try:
                res = await t.find(primary, r["year"], r["type"], alt)
            except TMDBError:
                raise
            except Exception as e:  # noqa: BLE001 - one bad title never stops the whole run
                log.info("tmdb lookup failed for %s: %s", primary, e)
                return
            if res:
                found += 1
                self._apply_tmdb(r["id"], res)
            else:
                missing += 1
                self.db.x("UPDATE movies SET enriched=2 WHERE id=?", (r["id"],), mark_dirty=False)

        for i in range(0, total, 12):
            await asyncio.gather(*(one(r) for r in rows[i:i + 12]))
            if progress:
                progress(f"פוסטרים וז'אנרים מ-TMDB: {min(i + 12, total):,}/{total:,}")
        merged = self.merge_duplicates()
        self.db.dirty = True
        return {"found": found, "missing": missing, "merged": merged, "skipped": False}

    def _apply_tmdb(self, mid: int, res: dict) -> None:
        self.db.x("UPDATE movies SET title=?, title_en=CASE WHEN ?!='' THEN ? ELSE title_en END, "
                  "year=CASE WHEN ?>0 THEN ? ELSE year END, overview=?, poster=?, backdrop=?, rating=?, votes=?, "
                  "tmdb_id=?, enriched=1 WHERE id=?",
                  (res["title"] or "", res["title_en"], res["title_en"], res["year"], res["year"], res["overview"],
                   res["poster"], res["backdrop"], res["rating"], res["votes"], res["tmdb_id"], mid), mark_dirty=False)
        for g in G.from_tmdb(res["genre_ids"], res.get("lang", ""), res.get("countries")):
            self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, g), mark_dirty=False)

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
        allowed = {g: n for g, n in G.NAMES.items() if g not in (90001, 90002, 10763, 10767, 10766, 10770)}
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
                for g in (data.get(str(j + 1)) or [])[:3]:
                    if isinstance(g, int) and g in allowed:
                        self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (r["id"], g),
                                  mark_dirty=False)
                        done += 1
            if progress:
                progress(f"מיון לז'אנרים עם AI: {min(i + 40, len(rows))}/{len(rows)}")
        return done

    async def run_all(self, full: bool = False, scan: bool = True, progress=None, ai: bool = True) -> dict:
        say = progress or (lambda s: None)
        lines = ["🎬 קטלוג הסרטים עודכן"]
        tgu = self.hub.tguser
        if scan and tgu.configured():
            from ..tguser import store as tgstore
            gs = tgstore.groups(self.db)
            changed = 0
            for n, g in enumerate(gs, 1):
                name = g["title"] or str(g["chat_id"])
                try:
                    changed += await tgu.scan_media(
                        g["chat_id"], progress=lambda k, name=name, n=n: say(f"קורא קבצים ({n}/{len(gs)}) {name}: {k:,}"))
                except Exception as e:  # noqa: BLE001 - one group failing must not stop the rest
                    lines.append(f"⚠️ {name}: {str(e)[:120]}")
            if changed:
                full = True                     # rows saved earlier got their file details: read them again
            lines.append(f"📥 נקראו פרטי קבצים מ-{len(gs)} קבוצות")
        say("בונה את הקטלוג…")
        b = await self.build_async(full)
        lines.append(f"🎞 {b['titles']:,} כותרים בקטלוג ({b['new_titles']:,} חדשים)")
        if self.tmdb():
            say("מוסיף פוסטרים וז'אנרים מ-TMDB…")
            try:
                e = await self.enrich(progress=say)
                lines.append(f"🖼 TMDB: נמצאו {e['found']:,}, לא נמצאו {e['missing']:,}, אוחדו {e['merged']:,} כפולים")
            except TMDBError as err:
                lines.append(f"⚠️ {err}")
        else:
            lines.append("ℹ️ אין מפתח TMDB, ולכן אין פוסטרים ותקצירים. להוספה: /settmdb המפתח (חינם ב-themoviedb.org)")
            if ai and self.hub.router.has_any_key():
                n = await self.ai_genres(progress=say)
                if n:
                    lines.append(f"🏷 ה-AI שייך {n:,} ז'אנרים")
        st = self.stats()
        short = f"{st['movies']:,} סרטים · {st['series']:,} סדרות"
        lines.append(f"📊 {short} · {st['with_poster']:,} עם פוסטר")
        return {"text": "\n".join(lines), "short": short}

    # ================================================================== reading
    def stats(self) -> dict:
        r = self.db.one("SELECT SUM(type='movie') mv, SUM(type='series') se, SUM(poster!='') po, SUM(enriched=0) pend, "
                        "COUNT(*) n FROM movies WHERE hidden=0")
        return {"movies": r["mv"] or 0, "series": r["se"] or 0, "with_poster": r["po"] or 0, "pending": r["pend"] or 0,
                "titles": r["n"] or 0, "sources": self.db.one("SELECT COUNT(*) c FROM movie_sources")["c"],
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
        gm = self._genre_map([r["id"] for r in rows])
        has_tg = self.hub.tguser.configured()
        out = []
        for r in rows:
            gl = sorted(gm.get(r["id"], []), key=lambda g: G.ORDER.index(g) if g in G.ORDER else 99)
            thumb = ""
            if not r["poster"] and has_tg:
                thumb = f"/api/movies/thumb/{r['id']}?t={self.thumb_sig(r['id'])}"
            out.append({"id": r["id"], "type": r["type"], "title": r["title"], "title_en": r["title_en"],
                        "year": r["year"], "rating": r["rating"], "genres": [G.name(g) for g in gl[:3] if G.name(g)],
                        "poster": img(r["poster"], "w342"), "backdrop": img(r["backdrop"], "w780"), "thumb": thumb,
                        "quality": r["quality"], "count": r["n_sources"], "added": int(r["added"] or 0)})
        return out

    def groups(self) -> list[dict]:
        rows = self.db.q("SELECT s.chat_id, COUNT(DISTINCT s.movie_id) n FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                         "WHERE s.src='grp' AND m.hidden=0 GROUP BY s.chat_id ORDER BY n DESC")
        titles = {g["chat_id"]: g["title"] for g in self.db.q("SELECT chat_id, title FROM tg_groups")}
        out = [{"id": str(r["chat_id"]), "title": titles.get(r["chat_id"]) or str(r["chat_id"]), "count": r["n"]} for r in rows]
        lib = self.db.one("SELECT COUNT(DISTINCT s.movie_id) n FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                          "WHERE s.src='lib' AND m.hidden=0")["n"]
        if lib:
            out.append({"id": "lib", "title": "הספרייה של הבוט", "count": lib})
        return out

    def genre_counts(self) -> list[dict]:
        rows = self.db.q("SELECT g.genre, COUNT(*) n FROM movie_genres g JOIN movies m ON m.id=g.movie_id WHERE m.hidden=0 "
                         "GROUP BY g.genre")
        cnt = {r["genre"]: r["n"] for r in rows}
        order = [g for g in G.ORDER if cnt.get(g)] + sorted((g for g in cnt if g not in G.ORDER), key=lambda g: -cnt[g])
        return [{"id": g, "name": G.name(g), "count": cnt[g]} for g in order if G.name(g)]

    def browse(self, q: str = "", genre: int | None = None, group: str = "", type_: str = "", sort: str = "new",
               offset: int = 0, limit: int = 30) -> dict:
        limit = min(max(int(limit), 1), 60)
        where, args, join = ["m.hidden=0"], [], ""
        if q.strip():
            toks = re.findall(r"\w+", q, re.UNICODE)[:6]
            if not toks:
                return {"items": [], "more": False}
            join = "JOIN movies_fts f ON f.rowid=m.id"
            where.append("movies_fts MATCH ?")
            args.append(" ".join(f'"{t}"*' for t in toks))
        if genre:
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
        order = {"rating": "m.rating DESC, m.votes DESC", "year": "m.year DESC, m.added DESC",
                 "az": "m.title COLLATE NOCASE", "new": "m.added DESC"}.get(sort, "m.added DESC")
        if q.strip() and sort == "new":
            order = "bm25(movies_fts), m.added DESC"
        rows = self.db.q(f"SELECT m.* FROM movies m {join} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
                         (*args, limit + 1, int(offset)))
        return {"items": self.cards(rows[:limit]), "more": len(rows) > limit}

    def search(self, q: str, limit: int = 8) -> list[dict]:
        return self.browse(q=q, limit=limit)["items"] if q.strip() else []

    def home(self) -> dict:
        """The home screen. With the switch `home_cache` it is kept for a short time instead of being rebuilt on every open."""
        from .. import features
        if not features.on("home_cache"):
            return self._home()
        ttl = int(features.cfg("home_cache", "ttl", 60) or 0)
        hit = getattr(self, "_home_hit", None)
        if hit and ttl and time.time() - hit[0] < ttl and hit[2] == self.stats()["titles"]:
            return hit[1]
        out = self._home()
        self._home_hit = (time.time(), out, out["stats"]["titles"] if "stats" in out else 0)
        return out

    def _home(self) -> dict:
        db = self.db
        st = self.stats()
        if not st["titles"]:
            return {"stats": st, "hero": [], "rows": [], "genres": [], "groups": [], "suggest": []}
        day = int(time.time() // 86400)
        rnd = random.Random(day)
        recent = db.q("SELECT * FROM movies WHERE hidden=0 ORDER BY added DESC LIMIT 24")
        top = db.q("SELECT * FROM movies WHERE hidden=0 AND rating>=6.8 AND votes>=80 "
                   "ORDER BY rating * (1 - 1.0/(1+votes/400.0)) DESC LIMIT 24")
        series = db.q("SELECT * FROM movies WHERE hidden=0 AND type='series' ORDER BY added DESC LIMIT 24")
        rows = [{"id": "recent", "title": "נוספו לאחרונה", "kind": "recent", "items": self.cards(recent)}]
        if len(top) >= 4:
            rows.append({"id": "top", "title": "הכי מדורגים", "kind": "top", "items": self.cards(top)})
        if len(series) >= 3:
            rows.append({"id": "series", "title": "סדרות", "kind": "series", "items": self.cards(series)})
        gl = self.genre_counts()
        for g in [g for g in gl if g["count"] >= 3][:9]:
            items = db.q("SELECT m.* FROM movie_genres g JOIN movies m ON m.id=g.movie_id WHERE g.genre=? AND m.hidden=0 "
                         "ORDER BY (m.poster!='') DESC, m.added DESC LIMIT 20", (g["id"],))
            rows.append({"id": f"g:{g['id']}", "title": g["name"], "kind": "genre", "genre": g["id"],
                         "count": g["count"], "items": self.cards(items)})
        grs = self.groups()
        for g in [g for g in grs if g["count"] >= 3][:6]:
            if g["id"] == "lib":
                items = db.q("SELECT DISTINCT m.* FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.src='lib' "
                             "AND m.hidden=0 ORDER BY m.added DESC LIMIT 20")
            else:
                items = db.q("SELECT DISTINCT m.* FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.chat_id=? "
                             "AND s.src='grp' AND m.hidden=0 ORDER BY m.added DESC LIMIT 20", (int(g["id"]),))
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

        art = db.q("SELECT * FROM movies WHERE hidden=0 AND backdrop!='' ORDER BY added DESC LIMIT 60")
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
        r = self.db.one("SELECT * FROM movies WHERE id=?", (mid,))
        if not r:
            return None
        card = self.cards([r])[0]
        gl = [g["genre"] for g in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))]
        titles = {g["chat_id"]: g["title"] for g in self.db.q("SELECT chat_id, title FROM tg_groups")}
        srcs = self.db.q("SELECT * FROM movie_sources WHERE movie_id=? ORDER BY season, episode, part, size DESC", (mid,))
        out_src = []
        for s in srcs:
            where = "הספרייה של הבוט" if s["src"] == "lib" else (titles.get(s["chat_id"]) or "קבוצה")
            if r["type"] == "series":
                label = (f"עונה {s['season']} · פרק {s['episode']}" if s["episode"] else f"עונה {s['season']}")
            else:
                label = f"חלק {s['part']}" if s["part"] else "הסרט המלא"
            out_src.append({"id": s["id"], "label": label, "season": s["season"], "episode": s["episode"],
                            "part": s["part"], "quality": s["quality"], "size": _hsize(s["size"]),
                            "minutes": round(s["duration"] / 60) if s["duration"] else 0, "where": where,
                            "ready": bool(s["file_row"]), "name": s["name"]})
        if r["type"] != "series":
            out_src.sort(key=lambda s: (s["part"], -Q_RANK.get(s["quality"], 0)))
        card.update(overview=r["overview"], genres=[G.name(g) for g in gl if G.name(g)], sources=out_src,
                    tmdb=bool(r["tmdb_id"]), votes=r["votes"], seasons=sorted({s["season"] for s in out_src if s["season"]}))
        return card

    def hide(self, mid: int, hidden: bool = True) -> None:
        self.db.x("UPDATE movies SET hidden=? WHERE id=?", (1 if hidden else 0, mid))

    # ================================================================== sending
    async def send(self, source_id: int, uid: int) -> str:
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
        try:
            name = await filelib.send_file(tg, db, file_row, uid, mode)
        except (LookupError, TGError) as e:
            raise MovieError("השליחה נכשלה. ודא שהתחלת שיחה עם הבוט (/start).") from e
        self._copy_later(file_row, s)
        return name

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
        with open(path, "wb") as f:
            f.write(data)
        return data
