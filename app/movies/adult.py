"""2.39.0 (section ט): the adult module - a local genre of its own, seen by @yy15yy26 only.

TMDB has no "adult" genre. What marks erotic content on TMDB is three separate things: the include_adult flag, the
keywords (erotic, nudity, softcore ...) and the age certification. So the module is a LOCAL genre (91001 "🔞 מבוגרים",
with six categories 91011-91016), filled by four discover strategies together:
  1. discover/movie with_keywords=<the category's ids, OR> include_adult=true          (vote_count.gte 10)
  2. the same + with_genres=10749 (romance)                                           (vote_count.gte 5)
  3. certification_country=IL & certification=18, include_adult=true                  (vote_count.gte 20) -> 91001 only
  4. the same certification + with_keywords                                           (vote_count.gte 3)  -> the category
Each one reads 3 pages (popularity.desc). The results are merged by tmdb_id (adult_titles). IL ratings on TMDB are thin:
with fewer than 50 results from the certification strategies, they run again with US / R (meta adult:cert_country).

Access: visible(ctx) compares ctx.from.username (lower case) with ADULT_USERNAME only - no roles, no is_admin, no
ADMIN_IDS. Where only a numeric id is known (the mini app, counts), the id of the last update visible() said yes to is
used (meta adult:uid).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import genres as G
from .adult_seed import NEVER, SEED

log = logging.getLogger("movies.adult")


def _strict() -> bool:
    from .. import features
    return features.on("adult_strict")


# 2.51.4: the keywords that really mean adult content. "affair", "love triangle", "stripper", "seduction"... are in many
# ordinary films (a boxing biopic, a drama), so alone they never make a title adult.
STRONG = {"erotic", "softcore", "sexploitation", "sex scene", "eroticism", "nudity", "female nudity", "male nudity",
          "full frontal nudity", "topless", "topless female nudity", "nude", "nude scene", "sexual intercourse", "oral sex",
          "masturbation", "orgasm", "threesome", "orgy", "group sex", "swinger", "swingers", "pornography", "porn industry",
          "porn actor", "porn star", "peep show", "bdsm", "fetish", "bondage", "sadomasochism", "dominatrix"}
STRONG_TIERS = {"core", "nude", "acts", "industry", "fetish"}

TIERS = ["core", "nude", "acts", "industry", "fetish", "relations"]      # the order 91011-91016
TIER_ID = dict(G.ADULT_TIERS)
ID_TIER = {v: k for k, v in TIER_ID.items()}
PARENT = G.ADULT_PARENT
REFRESH_DAYS = 7
PAGES = 3
VOTES = {1: 10, 2: 5, 3: 20, 4: 3}
MIN_CERT_RESULTS = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS adult_checked(            -- 2.51.6: titles whose own keywords were asked from TMDB
  movie_id INTEGER PRIMARY KEY, at REAL NOT NULL, flag INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS adult_keywords(
  id INTEGER PRIMARY KEY,
  name_en TEXT,
  name_he TEXT,
  tier TEXT,
  enabled INTEGER DEFAULT 1,
  added_at TEXT
);
CREATE TABLE IF NOT EXISTS adult_titles(
  tmdb_id INTEGER,
  kind TEXT,
  tiers TEXT,
  by_flag INTEGER,
  by_cert INTEGER,
  updated TEXT,
  PRIMARY KEY(tmdb_id, kind)
);
CREATE TABLE IF NOT EXISTS adult_vault(
  chat_id INTEGER PRIMARY KEY,
  chat_type TEXT,
  title TEXT,
  topics TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS adult_keyword_misses(
  name TEXT NOT NULL,
  tier TEXT NOT NULL,
  at REAL NOT NULL,
  PRIMARY KEY(name, tier)
);
CREATE TABLE IF NOT EXISTS adult_keyword_cands(  -- 2.40.0: the 5 closest TMDB names of a missing tag
  name TEXT PRIMARY KEY, tier TEXT NOT NULL, cands TEXT NOT NULL, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS adult_keyword_skip(   -- 2.40.0: tags the admin chose to skip
  name TEXT PRIMARY KEY, at REAL NOT NULL
);
"""
# what a title card shows (TMDB's answer, so a title that is not in the catalog can be shown too)
EXTRA_COLS = (("title", "TEXT NOT NULL DEFAULT ''"), ("orig_title", "TEXT NOT NULL DEFAULT ''"), ("year", "INTEGER NOT NULL DEFAULT 0"),
              ("poster", "TEXT NOT NULL DEFAULT ''"), ("backdrop", "TEXT NOT NULL DEFAULT ''"), ("rating", "REAL NOT NULL DEFAULT 0"),
              ("overview", "TEXT NOT NULL DEFAULT ''"), ("popularity", "REAL NOT NULL DEFAULT 0"))
UID_META = "adult:uid"
AT_META = "adult:refreshed"
KW_AT_META = "adult:keywords_at"
CERT_META = "adult:cert_country"


# ====================================================================== access (ט.4)
def _username(ctx) -> str | None:
    """ctx: a Telegram update part with "from" (a message / callback), the "from" dict itself, or an object with .from_."""
    if ctx is None:
        return None
    frm = None
    if isinstance(ctx, dict):
        frm = ctx.get("from") if isinstance(ctx.get("from"), dict) else ctx
    else:
        frm = getattr(ctx, "from_", None) or getattr(ctx, "from_user", None) or getattr(ctx, "user", None)
        if frm is not None and not isinstance(frm, dict):
            return getattr(frm, "username", None)
    if not isinstance(frm, dict):
        return None
    return frm.get("username")


def visible(ctx) -> bool:
    """The one gate: ctx.from.username == ADULT_USERNAME (any letter case). No roles, no admins, nothing else."""
    from ..config import adult_username
    un = _username(ctx)
    if not un or not isinstance(un, str):
        return False
    return un.lstrip("@").lower() == adult_username().lower()


def with_keywords(ids) -> str:
    """OR between keywords is "|" on TMDB ("," would be AND and bring back almost nothing)."""
    return "|".join(str(int(i)) for i in ids)


def first_tier(tiers) -> str:
    """A title in several categories is sent once: to the first one by the order 91011-91016."""
    have = set(_split(tiers))
    return next((t for t in TIERS if t in have), "")


def _split(tiers) -> list[str]:
    if isinstance(tiers, (list, tuple, set)):
        return [t for t in tiers if t]
    return [t for t in (tiers or "").split(",") if t]


def _feat_on(key: str) -> bool:
    from .. import features
    return features.on(key)


def kw_key(name: str) -> str:
    """A tag's name for comparing: lower case, without hyphens, spaces and punctuation (2.40.0)."""
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def closest(name: str, results: list[dict], n: int = 5) -> list[dict]:
    """The n TMDB names nearest to `name` (singular / plural first, then by likeness)."""
    import difflib
    k = kw_key(name)

    def score(r):
        rk = kw_key(r["name"])
        plural = rk in (k + "s", k + "es") or k in (rk + "s", rk + "es")
        return (0 if plural else 1, -difflib.SequenceMatcher(None, k, rk).ratio())
    return [{"id": int(r["id"]), "name": r["name"]} for r in sorted(results, key=score)[:n]]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Adult:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.ensure()
        self._lock: asyncio.Lock | None = None
        self.last: dict = {}

    def ensure(self) -> None:
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(adult_titles)")}
            for col, ddl in EXTRA_COLS:
                if col not in have:
                    self.db.conn.execute(f"ALTER TABLE adult_titles ADD COLUMN {col} {ddl}")
            self.db.conn.commit()

    # ------------------------------------------------------------------ who
    def see(self, ctx) -> bool:
        """Every update: the numeric id of the one allowed user is kept (for places that only know an id)."""
        if not visible(ctx):
            return False
        frm = ctx.get("from") if isinstance(ctx, dict) and isinstance(ctx.get("from"), dict) else ctx
        uid = (frm or {}).get("id") if isinstance(frm, dict) else None
        if uid and str(uid) != self.db.meta_get(UID_META, ""):
            self.db.meta_set(UID_META, str(int(uid)))
            rs = getattr(self.hub, "restrict", None)
            if rs is not None:
                rs.changed()
        return True

    def uid(self) -> int:
        v = self.db.meta_get(UID_META, "")
        return int(v) if v.lstrip("-").isdigit() else 0

    def visible_uid(self, uid) -> bool:
        u = self.uid()
        return bool(uid) and bool(u) and int(uid) == u

    def hidden(self, uid) -> set[int]:
        """The genres a viewer does not see: everyone but the one user does not see the module at all."""
        return set() if self.visible_uid(uid) else set(G.ADULT_IDS)

    # ------------------------------------------------------------------ keywords (ט.2)
    def keywords(self, tier: str | None = None, enabled_only: bool = True) -> list[dict]:
        sql = "SELECT * FROM adult_keywords" + (" WHERE enabled=1" if enabled_only else " WHERE 1=1")
        args: tuple = ()
        if tier:
            sql += " AND tier=?"
            args = (tier,)
        return [dict(r) for r in self.db.q(sql + " ORDER BY id", args)]

    def keyword_ids(self, tier: str) -> list[int]:
        return [k["id"] for k in self.keywords(tier)]

    async def resolve_keywords(self, tmdb=None, seed: dict | None = None, refresh: bool = False) -> dict:
        """Each name -> /search/keyword. 2.39.0 took only an exact match (lower case). 2.40.0 adult_tags_tolerant:
        case, hyphens, spaces and punctuation are ignored (still taken by itself); a near match (singular / plural, a
        letter or two) is NOT taken by itself: the 5 closest TMDB names are kept, and a button lets the admin pick one or
        skip the tag. A name that resolves later is taken off the list of misses (2.39 never did); a refresh builds the
        list again from scratch. Through the worker pool. A name already resolved is skipped (unless refresh: then names
        that do not resolve any more are marked enabled=0, never deleted). Skipped names (adult_keyword_skip) are never
        listed again."""
        from .fastpool import run_pool
        tmdb = tmdb or (self.hub.movies.tmdb() if getattr(self.hub, "movies", None) else None)
        if tmdb is None:
            return {"resolved": 0, "missed": 0, "skipped": True}
        tolerant = _feat_on("adult_tags_tolerant")
        seed = seed or SEED
        have = {(r["name_en"] or "").lower(): r for r in self.keywords(enabled_only=False)}
        skip = {r["name"].lower() for r in self.db.q("SELECT name FROM adult_keyword_skip")} if tolerant else set()
        if refresh:
            self.db.x("DELETE FROM adult_keyword_misses", mark_dirty=False)
            self.db.x("DELETE FROM adult_keyword_cands", mark_dirty=False)
        elif have:                                    # resolved since: never listed as missing again
            for n in list(have):
                self.db.x("DELETE FROM adult_keyword_misses WHERE lower(name)=?", (n,), mark_dirty=False)
        todo = []
        for tier, names in seed.items():
            for n in names:
                if n.lower() in NEVER or n.lower() in skip:
                    continue
                if n.lower() in have and not refresh:
                    continue
                todo.append((tier, n))
        resolved, missed, near = [], [], []

        async def one(item):
            tier, name = item
            data = await tmdb.get("/search/keyword", query=name)
            results = [r for r in (data.get("results") or []) if r.get("name") and int(r.get("id") or 0)]
            hit = next((r for r in results if (r.get("name") or "").lower() == name.lower()), None)
            if hit is None and tolerant:
                hit = next((r for r in results if kw_key(r["name"]) == kw_key(name)), None)
            if hit:
                resolved.append((tier, name, int(hit["id"])))
                return
            missed.append((tier, name))
            if tolerant and results:
                near.append((tier, name, closest(name, results)))

        await run_pool(todo, one, workers=8)
        with self.db.batch():
            for tier, name, kid in resolved:
                self.db.x("INSERT INTO adult_keywords(id,name_en,name_he,tier,enabled,added_at) VALUES(?,?,?,?,1,?) "
                          "ON CONFLICT(id) DO UPDATE SET enabled=1, tier=excluded.tier, name_en=excluded.name_en",
                          (kid, name, "", tier, _now()), mark_dirty=False)
                self.db.x("DELETE FROM adult_keyword_misses WHERE lower(name)=?", (name.lower(),), mark_dirty=False)
                self.db.x("DELETE FROM adult_keyword_cands WHERE lower(name)=?", (name.lower(),), mark_dirty=False)
            for tier, name in missed:
                self.db.x("INSERT OR REPLACE INTO adult_keyword_misses(name,tier,at) VALUES(?,?,?)", (name, tier, time.time()),
                          mark_dirty=False)
                if refresh and name.lower() in have:                        # gone from TMDB: off, kept
                    self.db.x("UPDATE adult_keywords SET enabled=0 WHERE lower(name_en)=?", (name.lower(),), mark_dirty=False)
            for tier, name, cands in near:
                self.db.x("INSERT OR REPLACE INTO adult_keyword_cands(name,tier,cands,at) VALUES(?,?,?,?)",
                          (name, tier, json.dumps(cands, ensure_ascii=False), time.time()), mark_dirty=False)
        if missed:
            log.info("adult keywords without a match: %s", ", ".join(n for _t, n in missed))
        self.db.meta_set(KW_AT_META, str(time.time()))
        return {"resolved": len(resolved), "missed": len(missed), "misses": [n for _t, n in missed]}

    def misses(self) -> list[dict]:
        rows = self.db.q("SELECT rowid AS rid, * FROM adult_keyword_misses ORDER BY tier, name")
        return [dict(r) for r in rows]

    def candidates(self, name: str) -> list[dict]:
        r = self.db.one("SELECT cands FROM adult_keyword_cands WHERE lower(name)=?", (name.lower(),))
        try:
            return json.loads(r["cands"]) if r else []
        except ValueError:
            return []

    def pick_keyword(self, rid: int, kid: int) -> str:
        """The admin chose a TMDB name for a missing tag. -> the tag's name ('' when the row is gone)."""
        row = self.db.one("SELECT rowid AS rid, * FROM adult_keyword_misses WHERE rowid=?", (int(rid),))
        if not row:
            return ""
        cand = next((c for c in self.candidates(row["name"]) if int(c["id"]) == int(kid)), None)
        if cand is None:
            return ""
        self.db.x("INSERT INTO adult_keywords(id,name_en,name_he,tier,enabled,added_at) VALUES(?,?,?,?,1,?) "
                  "ON CONFLICT(id) DO UPDATE SET enabled=1, tier=excluded.tier",
                  (int(kid), row["name"], "", row["tier"], _now()))
        self.db.x("DELETE FROM adult_keyword_misses WHERE rowid=?", (int(rid),))
        self.db.x("DELETE FROM adult_keyword_cands WHERE lower(name)=?", (row["name"].lower(),))
        return row["name"]

    def skip_keyword(self, rid: int) -> str:
        row = self.db.one("SELECT rowid AS rid, * FROM adult_keyword_misses WHERE rowid=?", (int(rid),))
        if not row:
            return ""
        self.db.x("INSERT OR REPLACE INTO adult_keyword_skip(name,at) VALUES(?,?)", (row["name"], time.time()))
        self.db.x("DELETE FROM adult_keyword_misses WHERE rowid=?", (int(rid),))
        self.db.x("DELETE FROM adult_keyword_cands WHERE lower(name)=?", (row["name"].lower(),))
        return row["name"]

    # ------------------------------------------------------------------ titles (ט.3)
    async def discover_page(self, tmdb, strategy: int, kw: list[int], cert: tuple[str, str] | None, page: int,
                            votes: int | None = None) -> list[dict] | None:
        """2.51.1: one page of one strategy (adult_hunt reads deeper than the 3 pages here). None: nothing to ask."""
        p = {"include_adult": "true", "sort_by": "popularity.desc", "vote_count.gte": VOTES[strategy] if votes is None else votes,
             "language": "he-IL"}
        if strategy in (1, 2, 4):
            if not kw:
                return None
            p["with_keywords"] = with_keywords(kw)
        if strategy == 2:
            p["with_genres"] = "10749"
        if strategy in (3, 4):
            p["certification_country"], p["certification"] = cert or ("IL", "18")
        data = await tmdb.get("/discover/movie", page=int(page), **p)
        return [r for r in (data.get("results") or []) if r.get("id")]

    async def _discover(self, tmdb, strategy: int, kw: list[int], cert: tuple[str, str] | None) -> list[dict]:
        p = {"include_adult": "true", "sort_by": "popularity.desc", "vote_count.gte": VOTES[strategy], "language": "he-IL"}
        if strategy in (1, 2, 4):
            if not kw:
                return []
            p["with_keywords"] = with_keywords(kw)
        if strategy == 2:
            p["with_genres"] = "10749"
        if strategy in (3, 4):
            p["certification_country"], p["certification"] = cert or ("IL", "18")
        out = []
        pages = await asyncio.gather(*(tmdb.get("/discover/movie", page=n, **p) for n in range(1, PAGES + 1)),
                                     return_exceptions=True)
        for data in pages:
            if isinstance(data, Exception):
                log.info("adult discover %s: %s", strategy, data)
                continue
            out += [r for r in (data.get("results") or []) if r.get("id")]
        return out

    async def refresh_titles(self, tier: str, tmdb=None, cert: tuple[str, str] | None = None, with_cert_only: bool = True) -> dict:
        """The four strategies for one category, together, merged into adult_titles. -> counts by strategy."""
        tmdb = tmdb or self.hub.movies.tmdb()
        if tmdb is None:
            return {"skipped": True}
        cert = cert or self.cert()
        kw = self.keyword_ids(tier)
        strategies = [1, 2, 4] + ([3] if with_cert_only else [])
        res = await asyncio.gather(*(self._discover(tmdb, s, kw, cert) for s in strategies))
        counts = {}
        for s, items in zip(strategies, res):
            counts[s] = len(items)
            self.merge(items, tier if s != 3 else "", by_cert=s in (3, 4))
        return counts

    def merge(self, items: list[dict], tier: str, by_cert: bool) -> int:
        """INSERT OR IGNORE by tmdb_id, then by_flag / by_cert / tiers are added to (never taken away)."""
        n = 0
        with self.db.batch():
            for r in items:
                tid = int(r["id"])
                self.db.x("INSERT OR IGNORE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,?,?,?,?,?)",
                          (tid, "movie", "", 0, 0, _now()), mark_dirty=False)
                row = self.db.one("SELECT tiers, by_flag, by_cert FROM adult_titles WHERE tmdb_id=? AND kind='movie'", (tid,))
                tiers = _split(row["tiers"])
                if tier and tier not in tiers:
                    tiers.append(tier)
                tiers = [t for t in TIERS if t in tiers]
                self.db.x("UPDATE adult_titles SET tiers=?, by_flag=?, by_cert=?, updated=?, title=?, orig_title=?, year=?, "
                          "poster=?, backdrop=?, rating=?, overview=?, popularity=? WHERE tmdb_id=? AND kind='movie'",
                          (",".join(tiers), 1 if (row["by_flag"] or r.get("adult")) else 0, 1 if (row["by_cert"] or by_cert) else 0,
                           _now(), r.get("title") or r.get("name") or "", r.get("original_title") or "",
                           int((r.get("release_date") or "0")[:4] or 0) if (r.get("release_date") or "")[:4].isdigit() else 0,
                           r.get("poster_path") or "", r.get("backdrop_path") or "", float(r.get("vote_average") or 0),
                           (r.get("overview") or "").strip(), float(r.get("popularity") or 0), tid), mark_dirty=False)
                n += 1
        return n

    def cert(self) -> tuple[str, str]:
        return ("US", "R") if self.db.meta_get(CERT_META, "IL") == "US" else ("IL", "18")

    async def refresh_all(self, force_keywords: bool = False, progress=None) -> dict:
        """Keywords (once, then every 7 days), all six categories, the certification fallback, then the catalog."""
        tmdb = self.hub.movies.tmdb()
        if tmdb is None:
            return {"skipped": True, "reason": "אין מפתח TMDB"}
        loop = asyncio.get_running_loop()
        if self._lock is None or getattr(self, "_loop", None) is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        async with self._lock:
            say = progress or (lambda _t: None)
            kw_at = float(self.db.meta_get(KW_AT_META, "0") or 0)
            refresh_kw = force_keywords or time.time() - kw_at > REFRESH_DAYS * 86400
            say("🔞 מאתר את התגיות ב-TMDB…")
            kw = await self.resolve_keywords(tmdb, refresh=refresh_kw and bool(kw_at))
            if self.db.meta_get(CERT_META, "") == "":
                self.db.meta_set(CERT_META, "IL")
            total_cert = 0
            per = {}
            for i, tier in enumerate(TIERS):
                say(f"🔞 אוסף כותרים: {i + 1}/{len(TIERS)} {G.ADULT_NAMES[TIER_ID[tier]]}")
                c = await self.refresh_titles(tier, tmdb, with_cert_only=(i == 0))
                per[tier] = c
                total_cert += c.get(3, 0) + c.get(4, 0)
            if self.cert()[0] == "IL" and total_cert < MIN_CERT_RESULTS:      # IL ratings are thin: US / R instead
                self.db.meta_set(CERT_META, "US")
                log.info("adult: only %s results with IL certification, widened to US/R", total_cert)
                for i, tier in enumerate(TIERS):
                    say(f"🔞 דירוגי IL דלים: מרחיב ל-US/R ({i + 1}/{len(TIERS)})")
                    kwi = self.keyword_ids(tier)
                    res = await asyncio.gather(*(self._discover(tmdb, s, kwi, ("US", "R")) for s in ([4, 3] if i == 0 else [4])))
                    self.merge(res[0], tier, by_cert=True)
                    if i == 0:
                        self.merge(res[1], "", by_cert=True)
            n = await asyncio.to_thread(self.classify_all)
            self.db.meta_set(AT_META, str(time.time()))
            self.last = {"keywords": kw, "per_tier": per, "cert_results": total_cert, "cert": "/".join(self.cert()),
                         "titles": self.db.one("SELECT COUNT(*) c FROM adult_titles")["c"], "catalog": n}
            return self.last

    def due(self) -> bool:
        at = float(self.db.meta_get(AT_META, "0") or 0)
        return time.time() - at > REFRESH_DAYS * 86400

    # ------------------------------------------------------------------ the catalog's titles
    def _kw_tiers(self) -> dict[int, str]:
        return {k["id"]: k["tier"] for k in self.keywords()}

    def tiers_of(self, mid: int, kwmap: dict | None = None) -> list[str] | None:
        """None: not adult. [] : the parent genre only. Otherwise the categories (in order)."""
        m = self.db.one("SELECT tmdb_id, type, kw_ids FROM movies WHERE id=?", (mid,))
        if not m or not m["tmdb_id"]:
            return None
        found: list[str] | None = None
        r = None
        if m["type"] == "movie":
            r = self.db.one("SELECT tiers, by_flag, by_cert FROM adult_titles WHERE tmdb_id=? AND kind='movie'", (m["tmdb_id"],))
            if r is not None:
                found = _split(r["tiers"])
                if not found and not r["by_flag"] and _strict():
                    # 2.51.3 adult_strict: an age rating alone (18 / R) is not adult content: horror, crime and war
                    # films have it too. Adult = TMDB's adult flag or an adult keyword (a category).
                    found = None
        kwmap = self._kw_tiers() if kwmap is None else kwmap
        try:
            kws = [int(k) for k in json.loads(m["kw_ids"] or "[]")]
        except (TypeError, ValueError):
            kws = []
        own = [kwmap[k] for k in kws if k in kwmap]
        if own:
            found = list(found or []) + [t for t in own if t not in (found or [])]
        if found is None:
            return None
        if _strict() and not (r is not None and r["by_flag"]) and not self._strong_enough(kws, found, bool(r is not None and r["by_cert"])):
            return None                          # 2.51.4: weak signs only (an affair, a love triangle...): not adult
        return [t for t in TIERS if t in found]

    def _strong_enough(self, kws: list[int], tiers: list[str], rated: bool) -> bool:
        """With the title's own TMDB keywords: two strong ones, or one with an 18 / R rating. Without them (not read yet):
        a strong category, as before."""
        if kws:
            names = {r["id"]: (r["name_en"] or "").lower() for r in self.db.q(
                f"SELECT id, name_en FROM adult_keywords WHERE id IN ({','.join('?' * len(kws))})", tuple(kws))}
            if names:                            # its keywords are known: they decide
                strong = sum(1 for k in kws if names.get(k) in STRONG)
                return strong >= 2 or (strong >= 1 and rated)
        return bool(set(tiers) & STRONG_TIERS)

    def classify(self, mid: int, kwmap: dict | None = None) -> bool:
        """The adult genres of one catalog title (91001 and its categories). -> True when it is adult."""
        tiers = self.tiers_of(mid, kwmap)
        want = set() if tiers is None else {PARENT, *(TIER_ID[t] for t in tiers)}
        have = {r["genre"] for r in self.db.q(f"SELECT genre FROM movie_genres WHERE movie_id=? AND genre IN "
                                              f"({','.join('?' * len(G.ADULT_IDS))})", (mid, *G.ADULT_IDS))}
        for g in want - have:
            self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, g), mark_dirty=False)
        for g in have - want:
            self.db.x("DELETE FROM movie_genres WHERE movie_id=? AND genre=?", (mid, g), mark_dirty=False)
        if want != have:
            rs = getattr(self.hub, "restrict", None)
            if rs is not None:
                rs.changed()
        return bool(want)

    def classify_all(self) -> int:
        kwmap = self._kw_tiers()
        ids = {r["id"] for r in self.db.q("SELECT m.id FROM movies m JOIN adult_titles a ON a.tmdb_id=m.tmdb_id AND m.type='movie'")}
        ids |= {r["movie_id"] for r in self.db.q(f"SELECT DISTINCT movie_id FROM movie_genres WHERE genre IN "
                                                   f"({','.join('?' * len(G.ADULT_IDS))})", tuple(G.ADULT_IDS))}
        if kwmap:
            for r in self.db.q("SELECT id, kw_ids FROM movies WHERE kw_ids NOT IN ('', '[]')"):
                try:
                    if any(int(k) in kwmap for k in json.loads(r["kw_ids"])):
                        ids.add(r["id"])
                except (TypeError, ValueError):
                    continue
        n = 0
        with self.db.batch():
            for mid in ids:
                n += 1 if self.classify(mid, kwmap) else 0
        self.db.dirty = True
        return n

    # ------------------------------------------------------------------ 2.51.6: TMDB is asked before the adult group
    def needs_check(self, mid: int) -> bool:
        """A title that would go to (or is in) the adult group while its own TMDB keywords were never read."""
        m = self.db.one("SELECT tmdb_id, kw_ids FROM movies WHERE id=?", (mid,))
        if not m or not m["tmdb_id"] or (m["kw_ids"] or "").strip() not in ("", "[]"):
            return False
        c = self.db.one("SELECT at, ok FROM adult_checked WHERE movie_id=?", (mid,))
        return c is None or (not c["ok"] and time.time() - float(c["at"]) > 86400)     # a failed ask: again after a day

    async def verify(self, mid: int) -> bool | None:
        """Its own keywords and TMDB's adult flag are read from TMDB, and the title is decided again by them (two strong
        keywords, or one with an 18 rating, or the adult flag). -> adult now (None: TMDB could not be asked)."""
        if not self.needs_check(mid):
            return self.is_adult(mid)
        m = self.db.one("SELECT tmdb_id, type FROM movies WHERE id=?", (mid,))
        cat = getattr(self.hub, "movies", None)
        t = cat.tmdb() if cat is not None else None
        if t is None:
            return None
        from .tmdb import keyword_ids
        kind = "tv" if m["type"] == "series" else "movie"
        try:
            d = await t.get(f"/{kind}/{int(m['tmdb_id'])}", append_to_response="keywords")
        except Exception as e:  # noqa: BLE001 - TMDB down or no such id: decided as before, asked again tomorrow
            log.info("adult verify %s: %s", mid, e)
            self.db.x("INSERT OR REPLACE INTO adult_checked(movie_id, at, flag, ok) VALUES(?,?,0,0)", (mid, time.time()), mark_dirty=False)
            return None
        kws = keyword_ids(d or {})
        flag = 1 if (d or {}).get("adult") else 0
        self.db.x("UPDATE movies SET kw_ids=? WHERE id=?", (json.dumps(kws), mid), mark_dirty=False)
        if flag and kind == "movie":
            self.db.x("INSERT INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,?,'',1,0,?) "
                      "ON CONFLICT(tmdb_id,kind) DO UPDATE SET by_flag=1", (int(m["tmdb_id"]), "movie", time.strftime("%Y-%m-%d")))
        self.db.x("INSERT OR REPLACE INTO adult_checked(movie_id, at, flag, ok) VALUES(?,?,?,1)", (mid, time.time(), flag), mark_dirty=False)
        self.classify(mid)
        return self.is_adult(mid)

    def to_check(self, limit: int = 40) -> list[int]:
        """Titles that are adult now, or were moved to the adult group, whose keywords TMDB was never asked for."""
        ids = set(self.adult_ids())
        if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='adult_moved'"):
            ids |= {int(r["movie_id"]) for r in self.db.q("SELECT movie_id FROM adult_moved")}
        out = []
        for mid in sorted(ids):
            if self.needs_check(mid):
                out.append(mid)
                if len(out) >= limit:
                    break
        return out

    def is_adult(self, mid: int) -> bool:
        if self.moved(mid):                                     # 2.41.0: moved to the adult vault - it stays adult
            return True
        return bool(self.db.one(f"SELECT 1 FROM movie_genres WHERE movie_id=? AND genre IN ({','.join('?' * len(G.ADULT_IDS))})",
                                (mid, *G.ADULT_IDS)))

    def adult_ids(self) -> set[int]:
        out = {r["movie_id"] for r in self.db.q("SELECT DISTINCT movie_id FROM movie_genres WHERE genre=?", (PARENT,))}
        return out | {r["movie_id"] for r in self.db.q("SELECT movie_id FROM adult_moved")}

    def moved(self, mid: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM adult_moved WHERE movie_id=?", (int(mid),)))

    def title_tiers(self, mid: int) -> list[str]:
        rows = self.db.q(f"SELECT genre FROM movie_genres WHERE movie_id=? AND genre IN ({','.join('?' * len(TIER_ID))})",
                         (mid, *TIER_ID.values()))
        have = {ID_TIER[r["genre"]] for r in rows}
        return [t for t in TIERS if t in have]

    # ------------------------------------------------------------------ the screens' data (ט.5)
    def count(self, tier: str | None) -> int:
        if tier:
            return self.db.one("SELECT COUNT(*) c FROM adult_titles WHERE ','||tiers||',' LIKE ?", (f"%,{tier},%",))["c"]
        return self.db.one("SELECT COUNT(*) c FROM adult_titles")["c"]

    def page(self, tier: str | None, page: int = 0, per: int = 20) -> dict:
        """20 a page. An empty category falls back to the parent (and says so: the button gets ⚠️)."""
        fallback = False
        if tier and not self.count(tier):
            tier, fallback = None, True
        where, args = ("WHERE ','||tiers||',' LIKE ?", (f"%,{tier},%",)) if tier else ("", ())
        total = self.db.one(f"SELECT COUNT(*) c FROM adult_titles {where}", args)["c"]
        rows = self.db.q(f"SELECT * FROM adult_titles {where} ORDER BY popularity DESC, rating DESC, tmdb_id LIMIT ? OFFSET ?",
                         (*args, per, max(0, page) * per))
        pages = max(1, (total + per - 1) // per)
        items = [dict(r) for r in rows]
        if items:
            ids = [i["tmdb_id"] for i in items]
            have = {r["tmdb_id"]: r["id"] for r in self.db.q(f"SELECT id, tmdb_id FROM movies WHERE type='movie' AND tmdb_id IN "
                                                               f"({','.join('?' * len(ids))})", tuple(ids))}
            for it in items:
                it["movie_id"] = have.get(it["tmdb_id"], 0)
        return {"items": items, "total": total, "page": page, "pages": pages, "fallback": fallback, "tier": tier}

    def empty_tiers(self) -> set[str]:
        return {t for t in TIERS if not self.count(t)}

    # ------------------------------------------------------------------ the vault (ט.6)
    def vault(self) -> dict | None:
        r = self.db.one("SELECT * FROM adult_vault ORDER BY created_at DESC LIMIT 1")
        if not r:
            return None
        d = dict(r)
        try:
            d["topics"] = json.loads(d.get("topics") or "{}") or {}
        except ValueError:
            d["topics"] = {}
        return d

    def set_vault(self, chat_id: int, chat_type: str, title: str, topics: dict | None = None) -> dict | None:
        """One vault only: setting a new one replaces the previous. -> the previous one (or None)."""
        prev = self.vault()
        with self.db.batch():
            self.db.x("DELETE FROM adult_vault")
            self.db.x("INSERT INTO adult_vault(chat_id,chat_type,title,topics,created_at) VALUES(?,?,?,?,?)",
                      (int(chat_id), chat_type, title[:120], json.dumps(topics or {}), _now()))
        if prev and prev["chat_id"] != int(chat_id) and self._has("vp_queue"):
            self.db.x("DELETE FROM vp_queue WHERE tkey='a'", mark_dirty=False)       # the old vault's queue is dropped
        return prev if prev and prev["chat_id"] != int(chat_id) else None

    def clear_vault(self) -> None:
        self.db.x("DELETE FROM adult_vault")

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE name=?", (table,)))

    def thread_for(self, mid: int) -> int:
        """The topic of a title in a forum vault: its first category, else the general topic (91001)."""
        v = self.vault()
        if not v or not v["topics"]:
            return 0
        t = first_tier(self.title_tiers(mid))
        return int(v["topics"].get(t) or v["topics"].get("general") or 0)

    def route(self, mid: int) -> str:
        """Where an adult title goes: 'vault' or 'skip' (no vault). Not adult: ''."""
        if not self.is_adult(mid):
            return ""
        return "vault" if self.vault() else "skip"
