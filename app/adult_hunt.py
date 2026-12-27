"""2.51.0 adult_hunt: adult titles that TMDB knows about but the catalog has no file for are looked for, and what is found
goes to the adult group.

1. The titles: adult_titles (the adult module's TMDB discover) that no catalog title with that tmdb_id has a file for.
2. The names of each one: its Hebrew title, its English title, its title in Israel (TMDB's alternative titles for IL)
   and its original title (Latin or Hebrew letters only). Asked from TMDB once and kept.
3. Two searches:
   - in what was already scanned (tg_messages: file name and caption), every name at once, word by word: once every
     6 hours over everything, and in between only over what came in since;
   - in Telegram, by the scan account and the personal account (Telegram's search over all the groups and channels the
     account is in), one name at a time, slowly: a search every 12 seconds, at most 150 a day per account, and when
     Telegram asks to wait, that account waits.
   A file counts only when a whole name appears in it, and when a year appears too it must be the title's year (one year
   off is allowed). A name of one word must be 6 letters or more and must come with the year.
4. A file that is found becomes a source of the title (made from TMDB when the catalog has none), the title is marked
   adult (the adult module), and it goes first in the adult group's queue. From there the accounts forward it into the
   adult group (fwd_all_places), and adult_move_purge keeps it out of everywhere else.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata

from . import features
from .movies import parse as P

log = logging.getLogger("hub.adulthunt")

KEY = "adult_hunt"
SCHEMA = """
CREATE TABLE IF NOT EXISTS adult_hunt(
  tmdb_id INTEGER PRIMARY KEY, names TEXT NOT NULL DEFAULT '', year INTEGER NOT NULL DEFAULT 0,
  searched REAL NOT NULL DEFAULT 0, found INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS adult_hits(
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, tmdb_id INTEGER NOT NULL, how TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL DEFAULT 0, PRIMARY KEY(chat_id, msg_id)
) WITHOUT ROWID;
"""
EVERY = 20 * 60
NAMES_PER_ROUND = 100
FULL_EVERY = 6 * 3600
CHUNK = 5000
GAP = 12.0                       # seconds between two Telegram searches
PER_DAY = 150                    # Telegram searches a day, per account
PER_ROUND = 30
AGAIN_DAYS = 14                  # a title with nothing found is searched again after this
LIMIT = 40                       # messages read per Telegram search
YEAR = re.compile(r"\b(19[2-9]\d|20[0-4]\d)\b")
ACCTS = ("scan", "me")
MIN_FILM_SEC = 20 * 60           # 2.51.5: a found file shorter than this is not the film (a clip, a trailer, a promo)
MIN_FILM_MB = 50                 # 2.51.5: nor one smaller than this
FIX_DONE = "ahuntfix:v1"
DEEP_PAGES = 3                   # 2.51.1: TMDB discover pages read per strategy per round
DEEP_MAX = 200


def norm(s: str) -> list[str]:
    """Words, the same way for a name and for a file: lower case, no niqqud, digits as digits, separators gone."""
    t = unicodedata.normalize("NFKC", P.digits(s or "")).lower()
    t = re.sub(r"[\u0591-\u05c7]", "", t)
    t = re.sub(r"['\"`\u05f3\u05f4\u2019]", "", t)
    t = t.replace("&", " and ")
    t = re.sub(r"[^\w]+|_", " ", t)
    return t.split()


def good_script(s: str) -> bool:
    return bool(re.search(r"[A-Za-z\u0590-\u05ff]", s or "")) and not re.search(r"[^\x00-\u024f\u0590-\u05ff\s\W\d]", s or "")


class AdultHunt:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.db.conn.executescript(SCHEMA)
        self.sleep = asyncio.sleep
        self.lock = asyncio.Lock()
        self.state = ""

    @staticmethod
    def on() -> bool:
        return features.on(KEY) and features.on("adult_module")

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def ready(self) -> bool:
        posts = getattr(self.hub, "vault_posts", None)
        return self.on() and self._has("adult_titles") and posts is not None and posts.target("a") is not None

    # ------------------------------------------------------------------ 1. which titles
    def missing(self, limit: int = 0) -> list[dict]:
        """TMDB adult titles without a file in the catalog, the most popular first."""
        strict = " AND (a.tiers!='' OR a.by_flag=1)" if features.on("adult_strict") else ""     # 2.51.3: not the age rating alone
        rows = self.db.q("SELECT a.tmdb_id, a.title, a.orig_title, a.year FROM adult_titles a WHERE a.kind='movie'" + strict + " AND NOT EXISTS "
                         "(SELECT 1 FROM movies m JOIN movie_sources s ON s.movie_id=m.id WHERE m.tmdb_id=a.tmdb_id AND m.type='movie') "
                         "ORDER BY a.popularity DESC" + (f" LIMIT {int(limit)}" if limit else ""))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ 1b. 2.51.1: deeper into TMDB
    async def deep_round(self, pages: int = DEEP_PAGES) -> int:
        """More adult titles from TMDB: the adult module's four discover strategies read past their first 3 pages, page
        by page (where each one got to is kept), for every category, down to 1 vote, until TMDB has no more. -> new titles."""
        ad = getattr(self.hub, "adult", None)
        try:
            tmdb = self.hub.movies.tmdb()
        except Exception:  # noqa: BLE001
            tmdb = None
        if ad is None or tmdb is None or not hasattr(ad, "discover_page"):
            return 0
        from .movies.adult import TIERS
        before = int(self.db.one("SELECT COUNT(*) c FROM adult_titles")["c"] or 0)
        cert = ad.cert()
        for tier in TIERS:
            kw = ad.keyword_ids(tier)
            for s in (1, 2, 4):                                    # 2.51.3: not the age rating alone (3): that is not adult
                key = f"ahunt:page:{tier}:{s}"
                at = self.db.meta_get(key, "0")
                if at == "end":
                    continue
                page = int(at or 0)
                for _ in range(pages):
                    page += 1
                    if page > DEEP_MAX:
                        at = "end"
                        break
                    try:
                        items = await ad.discover_page(tmdb, s, kw, cert, page, votes=1)
                    except Exception as e:  # noqa: BLE001 - the next time from here
                        log.info("hunt deep %s/%s p%s: %s", tier, s, page, e)
                        page -= 1
                        break
                    if items is None:
                        at = "end"
                        break
                    if items:
                        ad.merge(items, tier if s != 3 else "", by_cert=s in (3, 4))
                    at = str(page)
                    if len(items) < 20:
                        at = "end"
                        break
                self.db.meta_set(key, at)
        new = int(self.db.one("SELECT COUNT(*) c FROM adult_titles")["c"] or 0) - before
        if new > 0:
            try:
                await asyncio.to_thread(ad.classify_all)           # catalog titles that are now known as adult
            except Exception as e:  # noqa: BLE001
                log.info("hunt classify: %s", e)
            self.db.meta_set("ahunt:deep_new", str(int(self.db.meta_get("ahunt:deep_new", "0") or 0) + new))
        return max(0, new)

    # ------------------------------------------------------------------ 2. the names
    def names_of(self, tid: int) -> list[str]:
        r = self.db.one("SELECT names FROM adult_hunt WHERE tmdb_id=?", (int(tid),))
        try:
            return json.loads(r["names"]) if r and r["names"] else []
        except (TypeError, ValueError):
            return []

    @staticmethod
    def usable(name: str) -> bool:
        w = norm(name)
        return bool(w) and (len(w) > 1 or len(w[0]) >= 6) and sum(len(x) for x in w) >= 4

    async def fetch_names(self, row: dict, tmdb) -> list[str]:
        """Hebrew, English, the title in Israel, the original. -> the usable ones, each once (by its words)."""
        tid = int(row["tmdb_id"])
        cands = [row.get("title") or ""]
        if tmdb is not None:
            for path, kw in ((f"/movie/{tid}", {"language": "en-US"}), (f"/movie/{tid}/alternative_titles", {"country": "IL"}),
                             (f"/movie/{tid}/translations", {})):
                try:
                    data = await tmdb.get(path, **kw)
                except Exception as e:  # noqa: BLE001 - the names we have
                    log.info("hunt names %s %s: %s", tid, path, e)
                    continue
                if "alternative_titles" in path:
                    cands += [t.get("title") or "" for t in data.get("titles") or [] if (t.get("iso_3166_1") or "IL") == "IL"]
                elif "translations" in path:
                    cands += [(t.get("data") or {}).get("title") or "" for t in data.get("translations") or []
                              if t.get("iso_639_1") in ("he", "en")]
                else:
                    cands.append(data.get("title") or "")
        cands.append(row.get("orig_title") or "")
        out, seen = [], set()
        for c in cands:
            c = (c or "").strip()
            key = " ".join(norm(c))
            if c and key not in seen and good_script(c) and self.usable(c):
                seen.add(key)
                out.append(c)
        self.db.x("INSERT INTO adult_hunt(tmdb_id, names, year) VALUES(?,?,?) ON CONFLICT(tmdb_id) DO UPDATE SET names=excluded.names, "
                  "year=excluded.year", (tid, json.dumps(out, ensure_ascii=False), int(row.get("year") or 0)), mark_dirty=False)
        return out

    async def name_round(self, limit: int = NAMES_PER_ROUND) -> int:
        tmdb = None
        try:
            tmdb = self.hub.movies.tmdb()
        except Exception:  # noqa: BLE001
            tmdb = None
        have = {int(r["tmdb_id"]) for r in self.db.q("SELECT tmdb_id FROM adult_hunt WHERE names!=''")}
        todo = [r for r in self.missing() if int(r["tmdb_id"]) not in have][:limit]
        for r in todo:
            await self.fetch_names(r, tmdb)
        if todo:
            self.db.meta_set("ahunt:full_at", "0")                   # new names: everything scanned is read again
        return len(todo)

    # ------------------------------------------------------------------ matching
    def index(self) -> dict[str, list[tuple[int, tuple[str, ...], int]]]:
        """first word -> [(tmdb_id, the name's words, year)] for every missing title."""
        miss = {int(r["tmdb_id"]): int(r["year"] or 0) for r in self.missing()}
        idx: dict[str, list] = {}
        for r in self.db.q("SELECT tmdb_id, names, year FROM adult_hunt WHERE names!=''"):
            tid = int(r["tmdb_id"])
            if tid not in miss:
                continue
            try:
                names = json.loads(r["names"])
            except (TypeError, ValueError):
                continue
            for n in names:
                w = tuple(norm(n))
                if w:
                    idx.setdefault(w[0], []).append((tid, w, int(r["year"] or miss[tid] or 0)))
        return idx

    @staticmethod
    def match(idx: dict, text: str) -> int:
        """-> the tmdb_id whose whole name is in the text (the year rule too), or 0."""
        return AdultHunt.match_name(idx, text)[0]

    @staticmethod
    def match_name(idx: dict, text: str) -> tuple[int, tuple]:
        """-> (tmdb_id, the name's words) of the first name found in the text, or (0, ())."""
        words = norm(text)
        if not words:
            return 0, ()
        years = {int(y) for y in YEAR.findall(P.digits(text or ""))}
        for i, w in enumerate(words):
            for tid, name, year in idx.get(w, ()):
                if tuple(words[i:i + len(name)]) != name:
                    continue
                if years and year and not any(abs(y - year) <= 1 for y in years):
                    continue
                if len(name) == 1 and not (year and any(abs(y - year) <= 1 for y in years)):
                    continue
                return tid, name
        return 0, ()

    @staticmethod
    def is_the_file(name: tuple, row: dict) -> bool:
        """2.51.5: the name is not enough. "שלוש פעמים" was found inside a promo's caption ("...שלוש פעמים ביום...") and a
        74-second episode of another show became the film. The file must BE the title: its own title (from the file's
        name, then the caption's title line) is the name, or the file's name starts with it; not an episode; not short."""
        dur = int(row.get("duration") or 0)
        if 0 < dur < MIN_FILM_SEC:
            return False
        size = int(row.get("size") or 0)
        if 0 < size < MIN_FILM_MB * 2**20:
            return False
        fname, cap = row.get("file_name") or "", row.get("text") or ""
        from .accuracy import NOT_MOVIE, RECORDING                # what the catalog's own check refuses (a recap, a trailer...)
        base = re.sub(r"\.\w{2,4}$", "", fname.strip())
        if NOT_MOVIE.search(fname) or NOT_MOVIE.search(cap) or (base and RECORDING.match(base)):
            return False
        p = P.parse(fname, cap) or {}
        if p.get("type") == "series" or int(p.get("episode") or 0):
            return False
        titles = {tuple(norm(t)) for t in (p.get("title"), p.get("title_he"), p.get("title_en")) if t}
        if name in titles:
            return True
        stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", re.sub(r"^@\w+?_", "", fname))
        fw = tuple(norm(stem))
        return bool(fw) and fw[:len(name)] == name

    def hit(self, idx: dict, row: dict) -> int:
        """-> the tmdb_id this message's file is, or 0."""
        tid, name = self.match_name(idx, f"{row.get('file_name') or ''}\n{(row.get('text') or '')[:300]}")
        return tid if tid and self.is_the_file(name, row) else 0

    # ------------------------------------------------------------------ 3a. what was already scanned
    def scan_local(self, full: bool = False) -> list[tuple[int, dict]]:
        """-> [(tmdb_id, message row)] for files in tg_messages that match a missing title's name."""
        idx = self.index()
        if not idx or not self._has("tg_messages"):
            return []
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(tg_messages)")}
        extra = [c for c in ("file_name", "mime", "size", "duration", "doc_id") if c in cols]
        sel = "rowid AS rid, chat_id, msg_id, text, kind, ts" + "".join(f", {c}" for c in extra)
        last = 0 if full else int(self.db.meta_get("ahunt:rowid", "0") or 0)
        out = []
        top = last
        while True:
            rows = self.db.q_side(f"SELECT {sel} FROM tg_messages WHERE rowid>? AND kind IN ('video','file','other') "
                                  "ORDER BY rowid LIMIT ?", (top, CHUNK))
            if not rows:
                break
            for r in rows:
                top = max(top, int(r["rid"]))
                r = dict(r)
                fname = r.get("file_name") or ""
                if not P.is_video(r["kind"], r.get("mime") or "", fname):
                    continue
                tid = self.hit(idx, r)
                if tid:
                    out.append((tid, r))
            if len(rows) < CHUNK:
                break
        self.db.meta_set("ahunt:rowid", str(top))
        return out

    # ------------------------------------------------------------------ 3b. Telegram's search
    def left_today(self, acct: str) -> int:
        return max(0, PER_DAY - int(self.db.meta_get(f"ahunt:q:{acct}:{features.today()}", "0") or 0))

    def _count(self, acct: str) -> None:
        k = f"ahunt:q:{acct}:{features.today()}"
        self.db.meta_set(k, str(int(self.db.meta_get(k, "0") or 0) + 1))

    def accounts(self) -> list[tuple[str, object]]:
        out = []
        g2 = getattr(self.hub, "g2", None)
        su = getattr(g2, "scan_user", None) if g2 is not None else None
        if su is not None and features.on("scan_account") and su.configured():
            out.append(("scan", su))
        tgu = getattr(self.hub, "tguser", None)
        if tgu is not None and tgu.configured():
            out.append(("me", tgu))
        return [(a, u) for a, u in out if float(self.db.meta_get(f"ahunt:wait:{a}", "0") or 0) < time.time()]

    async def search(self, user, q: str) -> list:
        """Telegram's search over every chat the account is in (messages.searchGlobal)."""
        c = await user.client()
        return [m async for m in c.iter_messages(None, search=q, limit=LIMIT)]

    @staticmethod
    def _row_of(m) -> dict | None:
        """A Telethon message -> the fields of a group file, or None when it is not a video in a group / channel."""
        chat = int(getattr(m, "chat_id", 0) or 0)
        f = getattr(m, "file", None)
        if chat >= 0 or f is None:
            return None
        fname = getattr(f, "name", None) or ""
        mime = getattr(f, "mime_type", None) or ""
        kind = "video" if getattr(m, "video", None) is not None else "file"
        if not P.is_video(kind, mime, fname):
            return None
        d = getattr(m, "date", None)
        doc = getattr(m, "document", None)
        return {"chat_id": chat, "msg_id": int(m.id), "text": getattr(m, "message", "") or "", "kind": kind,
                "ts": d.timestamp() if d is not None else time.time(), "file_name": fname, "mime": mime,
                "size": int(getattr(f, "size", 0) or 0), "duration": int(getattr(f, "duration", 0) or 0),
                "doc_id": int(getattr(doc, "id", 0) or 0) if doc is not None else 0}

    async def search_round(self, limit: int = PER_ROUND, say=None) -> dict:
        out = {"queries": 0, "titles": 0, "files": 0}
        idx = self.index()
        accts = self.accounts()
        if not idx or not accts:
            return out
        again = time.time() - AGAIN_DAYS * 86400
        rows = self.db.q("SELECT tmdb_id, names FROM adult_hunt WHERE names!='' AND searched<? ORDER BY searched", (again,))
        miss = {int(r["tmdb_id"]) for r in self.missing()}
        rows = [r for r in rows if int(r["tmdb_id"]) in miss]
        for r in rows:
            if out["queries"] >= limit:
                break
            tid = int(r["tmdb_id"])
            names = json.loads(r["names"] or "[]")[:3]
            got = 0
            for q in names:
                accts = [(a, u) for a, u in self.accounts() if self.left_today(a) > 0]
                if not accts or out["queries"] >= limit:
                    break
                acct, user = accts[out["queries"] % len(accts)]
                self._count(acct)
                out["queries"] += 1
                try:
                    msgs = await self.search(user, q)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    from .tguser.governor import flood_of
                    secs = flood_of(e)
                    if secs is not None:
                        self.db.meta_set(f"ahunt:wait:{acct}", str(time.time() + secs + 5))
                    log.info("hunt search %s: %s", acct, e)
                    msgs = []
                hits = []
                for m in msgs:
                    row = self._row_of(m)
                    if row and self.hit(idx, row) == tid:
                        hits.append(row)
                got += self.attach(tid, hits, f"tg:{acct}")
                if say is not None:
                    await say(out)
                await self.sleep(GAP)
            self.db.x("UPDATE adult_hunt SET searched=?, found=found+? WHERE tmdb_id=?", (time.time(), got, tid), mark_dirty=False)
            out["titles"] += 1
            out["files"] += got
        return out

    # ------------------------------------------------------------------ 4. a found file becomes a source
    def _movie_for(self, tid: int) -> int:
        m = self.db.one("SELECT id FROM movies WHERE tmdb_id=? AND type='movie' ORDER BY id LIMIT 1", (tid,))
        if m:
            return int(m["id"])
        a = self.db.one("SELECT * FROM adult_titles WHERE tmdb_id=? AND kind='movie'", (tid,))
        if a is None:
            return 0
        a = dict(a)
        names = self.names_of(tid)
        he = a.get("title") or ""
        en = next((n for n in names if re.search(r"[A-Za-z]", n) and not re.search(r"[\u0590-\u05ff]", n)), "") or a.get("orig_title") or he
        year = int(a.get("year") or 0)
        keys = []
        for t in (en, he):
            n = P.norm(t)
            if n:
                keys += ([f"movie:{n}:{year}"] if year else []) + [f"movie:{n}"]
        keys = list(dict.fromkeys(keys)) or [f"movie:tmdb{tid}"]
        for k in keys:
            row = self.db.one("SELECT k.movie_id, m.year, m.tmdb_id FROM movie_keys k JOIN movies m ON m.id=k.movie_id "
                              "WHERE k.key=?", (k,))
            if row:
                # 2.51.5: a title of the same name from another year, or another TMDB title, is another film
                if (year and row["year"] and abs(int(row["year"]) - year) > 1) or (row["tmdb_id"] and int(row["tmdb_id"]) != tid):
                    continue
                mid = int(row["movie_id"])
                self.db.x("UPDATE movies SET tmdb_id=? WHERE id=? AND (tmdb_id IS NULL OR tmdb_id=0)", (tid, mid))
                return mid
        self.db.x("INSERT OR IGNORE INTO movies(key,type,title,title_en,orig_title,year,poster,overview,added,enriched,tmdb_id) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (keys[0], "movie", he or en, en, a.get("orig_title") or en, year, a.get("poster") or "", a.get("overview") or "",
                   time.time(), 1, tid))
        mid = int(self.db.one("SELECT id FROM movies WHERE key=?", (keys[0],))["id"])
        for k in keys:
            self.db.x("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES(?,?)", (k, mid))
        return mid

    def attach(self, tid: int, rows: list[dict], how: str) -> int:
        """The found files become sources of the title; it is marked adult and queued for the adult group. -> new files."""
        new = []
        for r in rows:
            ref = f"g:{r['chat_id']}:{r['msg_id']}"
            if self.db.one("SELECT 1 FROM movie_sources WHERE ref=?", (ref,)):
                continue                                         # the catalog already put it somewhere
            new.append(r)
        if not new:
            return 0
        mid = self._movie_for(tid)
        if not mid:
            return 0
        from .movies.admin_tools import flags_of
        for r in new:
            fname, cap = r.get("file_name") or "", r.get("text") or ""
            p = P.parse(fname, cap) or {}
            self.db.x("INSERT OR IGNORE INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,duration,quality,season,"
                      "episode,part,ts,flags) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (mid, f"g:{r['chat_id']}:{r['msg_id']}", "grp", r["chat_id"], r["msg_id"], 0, (fname or cap[:80] or "video")[:300],
                       int(r.get("size") or 0), int(r.get("duration") or 0), p.get("quality") or P.quality(fname, cap),
                       int(p.get("season") or 0), int(p.get("episode") or 0), int(p.get("part") or 0), float(r.get("ts") or time.time()),
                       flags_of(fname, cap)))
            self.db.x("INSERT OR IGNORE INTO adult_hits(chat_id,msg_id,tmdb_id,how,at) VALUES(?,?,?,?,?)",
                      (r["chat_id"], r["msg_id"], tid, how, time.time()), mark_dirty=False)
            if how.startswith("tg:") and self._has("src_keep") and cap:   # a chat that was never scanned: its caption is kept
                self.db.x("INSERT OR IGNORE INTO src_keep(chat_id,msg_id,cap,doc) VALUES(?,?,?,?)",
                          (r["chat_id"], r["msg_id"], cap[:1024], int(r.get("doc_id") or 0)), mark_dirty=False)
        self.db.x("UPDATE movies SET n_sources=(SELECT COUNT(*) FROM movie_sources WHERE movie_id=?) WHERE id=?", (mid, mid))
        ad = getattr(self.hub, "adult", None)
        if ad is not None:
            ad.classify(mid)
        self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES('a',?,1,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                  "SET prio=CASE WHEN prio>=0 THEN MAX(prio, 1) ELSE prio END", (mid, time.time()), mark_dirty=False)
        self.db.meta_set("ahunt:files", str(int(self.db.meta_get("ahunt:files", "0") or 0) + len(new)))
        return len(new)

    # ------------------------------------------------------------------ the round, the loop, the numbers
    async def round(self, say=None, force_full: bool = False) -> dict:
        out = {"tmdb": 0, "names": 0, "local": 0, "queries": 0, "files": 0}
        if not self.ready() or self.lock.locked():
            return out
        async with self.lock:
            if self.db.meta_get(FIX_DONE, "") != "1":
                try:
                    out["unhunted"] = await self.unhunt()              # 2.51.5: files that were never the film
                except Exception as e:  # noqa: BLE001
                    log.info("hunt fix: %s", e)
            try:
                out["tmdb"] = await self.deep_round()                 # 2.51.1: more adult titles from TMDB first
            except Exception as e:  # noqa: BLE001
                log.info("hunt deep: %s", e)
                out["tmdb"] = 0
            out["names"] = await self.name_round()
            full_at = float(self.db.meta_get("ahunt:full_at", "0") or 0)
            full = force_full or time.time() - full_at >= FULL_EVERY
            hits = await asyncio.to_thread(self.scan_local, full)
            if full:
                self.db.meta_set("ahunt:full_at", str(time.time()))
            by: dict[int, list] = {}
            for tid, r in hits:
                by.setdefault(tid, []).append(r)
            for tid, rows in by.items():
                out["local"] += self.attach(tid, rows, "local")
            s = await self.search_round(say=say)
            out["queries"], out["files"] = s["queries"], out["local"] + s["files"]
        return out

    async def loop(self) -> None:
        await self.sleep(60)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("adult hunt: %s", e)
            await self.sleep(EVERY)

    # ------------------------------------------------------------------ 2.51.5: undo what was not the film
    def wrong_hits(self) -> list[dict]:
        """Files this search put under a title that the stricter check (is_the_file) says they are not."""
        if not self._has("adult_hits"):
            return []
        tgm = self._has("tg_messages")
        keep = self._has("src_keep")
        out = []
        for h in self.db.q("SELECT chat_id, msg_id, tmdb_id FROM adult_hits"):
            s = self.db.one("SELECT id, movie_id, name, duration, size FROM movie_sources WHERE ref=?", (f"g:{h['chat_id']}:{h['msg_id']}",))
            if s is None:
                continue
            fname, cap = "", ""
            t = self.db.one("SELECT file_name, text FROM tg_messages WHERE chat_id=? AND msg_id=?", (h["chat_id"], h["msg_id"])) \
                if tgm else None
            if t is not None:
                fname, cap = t["file_name"] or "", t["text"] or ""
            else:
                k = self.db.one("SELECT cap FROM src_keep WHERE chat_id=? AND msg_id=?", (h["chat_id"], h["msg_id"])) if keep else None
                cap = (k["cap"] if k else "") or ""
                fname = "" if cap and (s["name"] or "") == cap[:80] else (s["name"] or "")
            row = {"file_name": fname, "text": cap, "duration": int(s["duration"] or 0), "size": int(s["size"] or 0)}
            names = [tuple(norm(n)) for n in self.names_of(int(h["tmdb_id"]))]
            idx: dict[str, list] = {}
            for w in names:
                if w:
                    idx.setdefault(w[0], []).append((int(h["tmdb_id"]), w, 0))
            if not self.hit(idx, row):
                out.append({"sid": int(s["id"]), "movie_id": int(s["movie_id"]), "chat_id": int(h["chat_id"]),
                            "msg_id": int(h["msg_id"])})
        return out

    async def unhunt(self) -> int:
        """The wrong files come off: the copies the bot put in the storage places are deleted, the file is no longer a source
        of the title, and a title left with no file is hidden like any title whose files are gone. -> files taken off."""
        from .telegram import TGError
        rows = await asyncio.to_thread(self.wrong_hits)
        tg = self.hub.tg
        empty = set()
        for r in rows:
            for f in self.db.q("SELECT chat_id, msg_id FROM vp_files WHERE source_id=?", (r["sid"],)):
                try:
                    await tg.call("deleteMessage", chat_id=f["chat_id"], message_id=f["msg_id"])
                except TGError as e:
                    log.info("hunt fix delete %s/%s: %s", f["chat_id"], f["msg_id"], e)
                await self.sleep(0.05)
            self.db.x("DELETE FROM vp_files WHERE source_id=?", (r["sid"],), mark_dirty=False)
            self.db.x("DELETE FROM movie_sources WHERE id=?", (r["sid"],))
            self.db.x("DELETE FROM adult_hits WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
            mid = r["movie_id"]
            self.db.x("UPDATE movies SET n_sources=(SELECT COUNT(*) FROM movie_sources WHERE movie_id=?) WHERE id=?", (mid, mid))
            if not self.db.one("SELECT 1 FROM movie_sources WHERE movie_id=?", (mid,)):
                empty.add(mid)
            else:
                posts = getattr(self.hub, "vault_posts", None)
                if posts is not None and hasattr(posts, "touch"):
                    posts.touch(mid)
        mv = getattr(self.hub, "adultmove", None)
        posts = getattr(self.hub, "vault_posts", None)
        for mid in empty:
            self.db.x("UPDATE movies SET n_sources=0, hidden=2 WHERE hidden=0 AND id=?", (mid,))
            if mv is not None and posts is not None:
                for t in posts.targets():
                    if self.db.one("SELECT 1 FROM vp_posts WHERE tkey=? AND movie_id=?", (t["key"], mid)):
                        try:
                            await mv._clear_target(t, mid)
                        except Exception as e:  # noqa: BLE001
                            log.info("hunt fix post %s: %s", mid, e)
            self.db.x("DELETE FROM vp_queue WHERE movie_id=?", (mid,), mark_dirty=False)
        self.db.meta_set(FIX_DONE, "1")
        if rows:
            self.db.meta_set("ahunt:files", str(max(0, int(self.db.meta_get("ahunt:files", "0") or 0) - len(rows))))
            log.info("hunt fix: %d files off, %d titles left empty", len(rows), len(empty))
        return len(rows)

    # ------------------------------------------------------------------ 2.51.4: the list, for the owner
    def report(self) -> tuple[str, str]:
        """-> (a short summary, the whole list as text): every TMDB adult title without a file, its names (Hebrew,
        English, the one in Israel, the original), and where the search stands; then what was found."""
        miss = self.missing()
        state = {int(r["tmdb_id"]): dict(r) for r in self.db.q("SELECT tmdb_id, names, year, searched, found FROM adult_hunt")}
        found = self.db.q("SELECT h.tmdb_id, COUNT(*) n, MAX(m.title) title FROM adult_hits h LEFT JOIN movies m ON m.tmdb_id=h.tmdb_id "
                          "GROUP BY h.tmdb_id ORDER BY n DESC")
        waiting = named = searched = 0
        lines = ["🔎 כותרים למבוגרים מ-TMDB שעוד אין להם קובץ אצלך, והשמות שהבוט מחפש לכל אחד", "",
                 "מקרא: ⏳ עוד לא חיפש בטלגרם · ✅ חיפש (שוב אחרי 14 יום) · ❔ עוד אין שמות מ-TMDB", ""]
        for r in miss:
            tid = int(r["tmdb_id"])
            st = state.get(tid) or {}
            try:
                names = __import__("json").loads(st.get("names") or "[]")
            except ValueError:
                names = []
            if not names:
                icon = "❔"
                names = [n for n in (r.get("title"), r.get("orig_title")) if n]
            else:
                named += 1
                icon = "✅" if float(st.get("searched") or 0) > 0 else "⏳"
            if icon == "✅":
                searched += 1
            else:
                waiting += 1
            year = f" ({r['year']})" if r.get("year") else ""
            lines.append(f"{icon} {' / '.join(names) or tid}{year} · TMDB {tid}")
        if found:
            lines += ["", f"🎯 נמצאו ונשלחו לקבוצת המבוגרים ({len(found)} כותרים):"]
            lines += [f"• {r['title'] or r['tmdb_id']} · {r['n']} קבצים" for r in found]
        c = self.counts()
        head = (f"🔎 חיפוש מבוגרים מ-TMDB\n{c['tmdb']:,} כותרים למבוגרים ב-TMDB · ל-{len(miss):,} אין עדיין קובץ\n"
                f"עם שמות: {named:,} · חיפש כבר בטלגרם: {searched:,} · ממתינים: {waiting:,}\n"
                f"נמצאו: {c['files']:,} קבצים ב-{len(found):,} כותרים · חיפושים היום {c['queries']}/{PER_DAY * 2}\n\n"
                "הרשימה המלאה, עם כל השמות שהוא מחפש, בקובץ.")
        return head, "\n".join(lines)

    def counts(self) -> dict:
        strict = " AND (tiers!='' OR by_flag=1)" if features.on("adult_strict") else ""
        total = int(self.db.one(f"SELECT COUNT(*) c FROM adult_titles WHERE kind='movie'{strict}")["c"] or 0) if self._has("adult_titles") else 0
        miss = len(self.missing()) if self._has("adult_titles") else 0
        searched = int(self.db.one("SELECT COUNT(*) c FROM adult_hunt WHERE searched>0")["c"] or 0)
        return {"tmdb": total, "missing": miss, "searched": searched,
                "files": int(self.db.meta_get("ahunt:files", "0") or 0),
                "queries": sum(PER_DAY - self.left_today(a) for a in ACCTS)}

    def line(self) -> str:
        if not self.ready():
            return ""
        c = self.counts()
        return (f"🔎 חיפוש מבוגרים מ-TMDB: {c['tmdb']:,} כותרים, ל-{c['missing']:,} אין עדיין קובץ · נבדקו בטלגרם {c['searched']:,} · "
                f"נמצאו {c['files']:,} קבצים · חיפושים היום {c['queries']}/{PER_DAY * 2}")
