"""2.39.0 (section א): every TMDB genre, fetched by the bot itself and kept up to date.

The four lists (/genre/movie/list and /genre/tv/list, in Hebrew and in English) are fetched together and kept in the
table tmdb_genres. From it come genres.NAMES (TMDB's own Hebrew name, ours when TMDB has no Hebrew one) and
genres.ALL_TMDB, so a genre TMDB adds or renames reaches every screen, the index and the hashtags of new posts by
itself. When:
  * at start, once a day, right after a TMDB key is set, and with 🔄 עדכן ז'אנרים in ⚙️ ניהול;
  * self-healing: a title came with a genre id that is not in the table -> the lists are fetched again at once and the
    titles that have that id (movies.tmdb_genre_ids) get it.
The fixed NAMES in genres.py stay only as the fallback without a connection. Local genres (90001+) are untouched.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from . import genres as G

log = logging.getLogger("movies.genres")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tmdb_genres(
  id INTEGER PRIMARY KEY,
  name_he TEXT NOT NULL DEFAULT '',
  name_en TEXT NOT NULL DEFAULT '',
  kinds TEXT NOT NULL DEFAULT '',          -- movie,tv
  updated REAL NOT NULL DEFAULT 0
);
"""
META_AT = "tmdb_genres:at"
DAY = 86400
_HEB = re.compile(r"[֐-׿]")


def ensure(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        have = {r[1] for r in db.conn.execute("PRAGMA table_info(movies)")}
        if "tmdb_genre_ids" not in have:          # the raw genre ids of TMDB, JSON (a)
            db.conn.execute("ALTER TABLE movies ADD COLUMN tmdb_genre_ids TEXT NOT NULL DEFAULT ''")
        db.conn.commit()


def rows(db) -> list[dict]:
    try:
        return [dict(r) for r in db.q("SELECT * FROM tmdb_genres ORDER BY id")]
    except Exception:  # noqa: BLE001 - an old database before ensure()
        return []


def load(db) -> int:
    """genres.NAMES / genres.ALL_TMDB from the table (the fixed lists when the table is still empty). -> how many."""
    rs = rows(db)
    if not rs:
        G.ALL_TMDB[:] = list(G.STATIC_TMDB)
        for gid in G.STATIC_TMDB:
            if gid in G.BASE_NAMES:
                G.NAMES[gid] = G.BASE_NAMES[gid]
        return len(G.ALL_TMDB)
    ids = []
    for r in rs:
        G.NAMES[int(r["id"])] = display_name(r)
        ids.append(int(r["id"]))
    G.ALL_TMDB[:] = ids
    return len(ids)


def display_name(r: dict) -> str:
    he = (r.get("name_he") or "").strip()
    if he and _HEB.search(he):
        return he
    return G.BASE_NAMES.get(int(r["id"])) or he or (r.get("name_en") or "").strip() or str(r["id"])


async def fetch(tmdb) -> dict[int, dict]:
    """The four lists at once -> {id: {name_he, name_en, kinds}}."""
    reqs = [("movie", "he-IL"), ("tv", "he-IL"), ("movie", "en-US"), ("tv", "en-US")]
    res = await asyncio.gather(*(tmdb.get(f"/genre/{k}/list", language=lang) for k, lang in reqs))
    out: dict[int, dict] = {}
    for (kind, lang), data in zip(reqs, res):
        for g in (data or {}).get("genres") or []:
            if not g.get("id"):
                continue
            d = out.setdefault(int(g["id"]), {"name_he": "", "name_en": "", "kinds": set()})
            d["kinds"].add(kind)
            if lang.startswith("he"):
                d["name_he"] = d["name_he"] or (g.get("name") or "")
            else:
                d["name_en"] = d["name_en"] or (g.get("name") or "")
    return out


def store(db, got: dict[int, dict]) -> dict:
    """Upserts what TMDB said. -> {"total", "added": [ids], "renamed": [ids]}."""
    old = {r["id"]: r for r in rows(db)}
    added, renamed = [], []
    now = time.time()
    with db._lock:
        for gid, d in got.items():
            kinds = ",".join(sorted(d["kinds"]))
            o = old.get(gid)
            if o is None:
                added.append(gid)
            elif (o["name_he"], o["name_en"]) != (d["name_he"], d["name_en"]):
                renamed.append(gid)
            db.conn.execute("INSERT INTO tmdb_genres(id,name_he,name_en,kinds,updated) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE "
                            "SET name_he=excluded.name_he, name_en=excluded.name_en, kinds=excluded.kinds, updated=excluded.updated",
                            (gid, d["name_he"], d["name_en"], kinds, now))
        db.conn.commit()
    db.meta_set(META_AT, str(now))
    load(db)
    return {"total": len(got), "added": added, "renamed": renamed}


def reapply(db, gids) -> int:
    """Titles whose raw TMDB genres include these ids get them (after a new genre arrived). -> rows added."""
    n = 0
    for gid in gids:
        if int(gid) not in G.NAMES:
            continue
        like = f"%{int(gid)}%"
        for r in db.q("SELECT id, tmdb_genre_ids FROM movies WHERE tmdb_genre_ids LIKE ?", (like,)):
            try:
                raw = [int(x) for x in json.loads(r["tmdb_genre_ids"] or "[]")]
            except (TypeError, ValueError):
                continue
            if int(gid) in raw:
                for g in G.TV_MAP.get(int(gid), (int(gid),)):
                    db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (r["id"], g), mark_dirty=False)
                    n += 1
    if n:
        db.dirty = True
    return n


class GenreSync:
    """The hub's copy: refresh(), the daily loop, self-healing (debounced)."""

    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        ensure(self.db)
        load(self.db)
        self._heal: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None
        self.pending_unknown: set[int] = set()
        G.on_unknown = self.unknown

    async def refresh(self, reason: str = "") -> dict:
        mv = getattr(self.hub, "movies", None)
        t = mv.tmdb() if mv is not None else None
        if t is None:
            return {"total": len(G.ALL_TMDB), "added": [], "renamed": [], "skipped": True}
        loop = asyncio.get_running_loop()
        if self._lock is None or getattr(self, "_loop", None) is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        async with self._lock:
            got = await fetch(t)
            if not got:
                return {"total": len(G.ALL_TMDB), "added": [], "renamed": [], "skipped": True}
            res = store(self.db, got)
        healed = self.pending_unknown & set(got)
        if res["added"] or healed:
            reapply(self.db, set(res["added"]) | healed)
        self.pending_unknown -= set(got)
        if res["added"] or res["renamed"]:
            log.info("tmdb genres (%s): %s new, %s renamed", reason, res["added"], res["renamed"])
            if mv is not None:
                mv._home_hit = None
        return res

    async def safe_refresh(self, reason: str = "") -> dict:
        try:
            return await self.refresh(reason)
        except Exception as e:  # noqa: BLE001 - offline / a bad key: the lists we have stay
            log.info("tmdb genres (%s): %s", reason, e)
            return {"total": len(G.ALL_TMDB), "added": [], "renamed": [], "skipped": True, "error": str(e)[:200]}

    def due(self) -> bool:
        try:
            at = float(self.db.meta_get(META_AT, "0") or 0)
        except ValueError:
            at = 0
        return time.time() - at > DAY or not rows(self.db)

    def unknown(self, ids) -> None:
        new = {int(i) for i in ids} - set(G.NAMES)
        if not new:
            return
        self.pending_unknown |= new
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._heal is None or self._heal.done():
            self._heal = loop.create_task(self._heal_now())

    async def _heal_now(self) -> None:
        await self.safe_refresh("unknown genre")
