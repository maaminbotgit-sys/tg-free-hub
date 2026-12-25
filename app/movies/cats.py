"""2.34.0, section 14 of the movies app: our own categories, genre combinations, actor pages, the owner's Asian sections.

custom_categories  categories of our own next to TMDB's genres. "חרדי" is there from the start: the groups the admin
                   marks, words in the caption ("סרט חרדי", "לציבור החרדי", ...) and a manual mark per title. More can
                   be added (classics, stand-up, Judaism ...). Each one is a genre id from 92000 on (2.39.0; was 91000), so every screen
                   that knows genres knows them (rows, the genres page, filters, the phone's copy of the catalog).
genre_combo        2 to 4 genres together ("וגם"): only titles TMDB marked with every one of them. A typed search that
                   is only genre names ("דרמה קומדיה") is read as such a combination.
actor_pages        an actor's page: the titles in the catalog, and the whole filmography from TMDB; what is not in the
                   catalog is marked "לא במאגר" with "בקש" next to it.
asia_sections      (20.7) Korea, China, Japan and the rest of Asia, each by every genre: the owner only. Anyone else gets
                   "not found", on every path.
"""
from __future__ import annotations

import json
import logging
import re
import time

from .. import features
from . import genres as G

log = logging.getLogger("movies.cats")

SCHEMA = """
CREATE TABLE IF NOT EXISTS custom_cats(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  words TEXT NOT NULL DEFAULT '',             -- comma separated
  chats TEXT NOT NULL DEFAULT '[]',           -- groups marked by the admin
  added REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS custom_cat_marks(  -- by hand: 1 in the category, 0 never
  cat_id INTEGER NOT NULL,
  movie_id INTEGER NOT NULL,
  val INTEGER NOT NULL,
  PRIMARY KEY(cat_id, movie_id)
);
"""
BASE = 92000                   # 2.39.0: was 91000; 91001-91016 belong to the adult module now (see migrate_base)
OLD_BASE = 91000
MIGRATED_META = "cats:base92000"
SEED = [("חרדי", "סרט חרדי, סרטים חרדיים, סדרה חרדית, לציבור החרדי, למגזר החרדי, מותאם לציבור החרדי, כשר לצפייה")]
ASIA_LANGS = {"ko", "zh", "cn", "ja", "th", "vi", "id", "ms", "tl", "fil", "hi", "ta", "te", "ml", "kn", "bn", "mr", "pa",
              "ur", "my", "km", "lo", "mn", "ne", "si", "gu"}


def migrate_base(db) -> int:
    """2.39.0, once: our own categories move from 91000+n to 92000+n (the adult module took 91001-91016). Every place
    that keeps a genre id moves with them: the titles' genres, genre groups, the owner's genre rules, users' genres."""
    if db.meta_get(MIGRATED_META, ""):
        return 0
    n = 0
    lo, hi, d = OLD_BASE + 1, OLD_BASE + 999, BASE - OLD_BASE

    def mv(g):
        g = int(g)
        return g + d if lo <= g <= hi else g
    with db._lock:
        cur = db.conn.execute("UPDATE OR IGNORE movie_genres SET genre=genre+? WHERE genre BETWEEN ? AND ?", (d, lo, hi))
        n += cur.rowcount or 0
        db.conn.execute("DELETE FROM movie_genres WHERE genre BETWEEN ? AND ?", (lo, hi))
        if db.conn.execute("SELECT 1 FROM sqlite_master WHERE name='genre_mirrors'").fetchone():
            for r in db.conn.execute("SELECT chat_id, genres FROM genre_mirrors").fetchall():
                try:
                    gs = [mv(g) for g in json.loads(r[1] or "[]")]
                except (TypeError, ValueError):
                    continue
                db.conn.execute("UPDATE genre_mirrors SET genres=? WHERE chat_id=?", (json.dumps(gs), r[0]))
        if db.conn.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone():
            cols = {c[1] for c in db.conn.execute("PRAGMA table_info(users)")}
            if "genres" in cols:
                for r in db.conn.execute("SELECT id, genres FROM users WHERE genres!=''").fetchall():
                    gs = [str(mv(g)) for g in str(r[1]).split(",") if g.strip().lstrip("-").isdigit()]
                    db.conn.execute("UPDATE users SET genres=? WHERE id=?", (",".join(gs), r[0]))
        db.conn.commit()
    raw = db.meta_get("restrict:genres", "")
    if raw:
        try:
            rules = {str(mv(k)): v for k, v in json.loads(raw).items()}
            db.meta_set("restrict:genres", json.dumps(rules))
        except (TypeError, ValueError):
            pass
    db.meta_set(MIGRATED_META, "1")
    if n:
        log.info("custom categories moved to %s+ (%s title genres)", BASE, n)
    return n


class CatError(ValueError):
    """Safe to show (Hebrew)."""


def norm(s: str) -> str:
    s = re.sub(r"[׳'\"״`]", "", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


class Cats:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        migrate_base(self.db)
        if not self.db.one("SELECT 1 FROM custom_cats LIMIT 1") and not self.db.meta_get("cats_seeded", ""):
            for name, words in SEED:
                self.db.x("INSERT OR IGNORE INTO custom_cats(name,words,added) VALUES(?,?,?)", (name, words, time.time()))
            self.db.meta_set("cats_seeded", "1")
        self.load()

    # ------------------------------------------------------------------ categories
    def load(self) -> None:
        G.CUSTOM.clear()
        if features.on("custom_categories"):
            for r in self.db.q("SELECT id, name FROM custom_cats"):
                G.CUSTOM[BASE + r["id"]] = r["name"]

    def all(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM custom_cats ORDER BY id"):
            n = self.db.one("SELECT COUNT(*) c FROM movie_genres WHERE genre=?", (BASE + r["id"],))["c"]
            out.append({"id": r["id"], "genre": BASE + r["id"], "name": r["name"],
                        "words": [w.strip() for w in r["words"].split(",") if w.strip()],
                        "chats": json.loads(r["chats"] or "[]"), "count": n})
        return out

    def save(self, cat_id: int | None, name: str, words: list[str] | str = "", chats: list[int] | None = None) -> dict:
        name = " ".join((name or "").split())[:40]
        if len(name) < 2:
            raise CatError("כתבו שם לקטגוריה")
        if any(norm(name) == norm(v) for k, v in G.NAMES.items()):
            raise CatError("יש כבר ז'אנר בשם הזה")
        if isinstance(words, str):
            words = words.split(",")
        w = ", ".join(x.strip()[:60] for x in words if x.strip())[:1500]
        ch = json.dumps(sorted({int(c) for c in (chats or [])}))
        try:
            if cat_id:
                self.db.x("UPDATE custom_cats SET name=?, words=?, chats=? WHERE id=?", (name, w, ch, int(cat_id)))
            else:
                cat_id = self.db.x("INSERT INTO custom_cats(name,words,chats,added) VALUES(?,?,?,?)", (name, w, ch, time.time()))
        except Exception as e:  # noqa: BLE001 - the unique name
            raise CatError("יש כבר קטגוריה בשם הזה") from e
        self.load()
        self.refresh(None, only=int(cat_id))
        return next(c for c in self.all() if c["id"] == int(cat_id))

    def delete(self, cat_id: int) -> None:
        self.db.x("DELETE FROM custom_cats WHERE id=?", (int(cat_id),))
        self.db.x("DELETE FROM custom_cat_marks WHERE cat_id=?", (int(cat_id),))
        self.db.x("DELETE FROM movie_genres WHERE genre=?", (BASE + int(cat_id),))
        self.load()
        self._changed()

    def mark(self, cat_id: int, movie_id: int, val: int | None) -> None:
        """By hand: 1 = in it, 0 = never, None = back to automatic."""
        if val is None:
            self.db.x("DELETE FROM custom_cat_marks WHERE cat_id=? AND movie_id=?", (int(cat_id), int(movie_id)))
        else:
            self.db.x("INSERT OR REPLACE INTO custom_cat_marks(cat_id,movie_id,val) VALUES(?,?,?)",
                      (int(cat_id), int(movie_id), 1 if val else 0))
        self.refresh([int(movie_id)], only=int(cat_id))

    def set_chat(self, cat_id: int, chat_id: int, on: bool) -> None:
        r = self.db.one("SELECT chats FROM custom_cats WHERE id=?", (int(cat_id),))
        if not r:
            raise CatError("הקטגוריה לא נמצאה")
        cur = set(json.loads(r["chats"] or "[]"))
        cur = cur | {int(chat_id)} if on else cur - {int(chat_id)}
        self.db.x("UPDATE custom_cats SET chats=? WHERE id=?", (json.dumps(sorted(cur)), int(cat_id)))
        self.refresh(None, only=int(cat_id))

    def refresh(self, ids=None, only: int | None = None) -> int:
        """Which titles are in each category (all titles, or the ones just built). -> how many are in."""
        if not features.on("custom_categories"):
            return 0
        cats = self.db.q("SELECT * FROM custom_cats" + (" WHERE id=?" if only else ""), ((only,) if only else ()))
        total = 0
        scope = sorted({int(i) for i in ids}) if ids else None
        for c in cats:
            gid = BASE + c["id"]
            words = [norm(w) for w in c["words"].split(",") if len(norm(w)) >= 3]
            chats = [int(x) for x in json.loads(c["chats"] or "[]")]
            marks = {r["movie_id"]: r["val"] for r in self.db.q("SELECT movie_id, val FROM custom_cat_marks WHERE cat_id=?", (c["id"],))}
            sql = ("SELECT s.movie_id, s.chat_id, s.name, COALESCE(t.text, k.cap, '') text, m.title, m.overview FROM movie_sources s "
                   "JOIN movies m ON m.id=s.movie_id LEFT JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
                   "LEFT JOIN src_keep k ON k.chat_id=s.chat_id AND k.msg_id=s.msg_id")      # 2.41.0: src_keep
            if scope is None:
                rows = self.db.q_side(sql)
            else:                                       # 2.40.6: the newest 2,000 files of a title are enough to know
                rows = [r for m in scope for r in self.db.q_side(sql + " WHERE s.movie_id=? ORDER BY s.id DESC LIMIT 2000", (m,))]
            hit: set[int] = set()
            seen: set[int] = set()
            for r in rows:
                seen.add(r["movie_id"])
                if r["chat_id"] in chats:
                    hit.add(r["movie_id"])
                    continue
                hay = norm(" ".join((r["text"], r["name"], r["overview"] or "")))
                if any(w in hay for w in words):
                    hit.add(r["movie_id"])
            seen |= set(marks) if scope is None else (set(marks) & set(scope))
            hit = {m for m in hit if marks.get(m, 1) == 1} | {m for m, v in marks.items() if v == 1 and (scope is None or m in scope)}
            with self.db._lock:
                cur = self.db.conn.cursor()
                if scope is None:
                    cur.execute("DELETE FROM movie_genres WHERE genre=?", (gid,))
                else:
                    cur.executemany("DELETE FROM movie_genres WHERE genre=? AND movie_id=?", [(gid, m) for m in seen])
                cur.executemany("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", [(m, gid) for m in hit])
                self.db.conn.commit()
            total += len(hit)
        self._changed()
        return total

    def _changed(self) -> None:
        mv = self.hub.movies
        mv._home_hit = None
        mi = getattr(self.hub, "mindex", None)
        if mi is not None:
            mi.bump()

    # ------------------------------------------------------------------ genre combinations ("וגם")
    @staticmethod
    def parse_genres(q: str) -> list[int]:
        """'דרמה קומדיה' -> [18, 35] when the whole text is 2-4 genre names; otherwise []."""
        if not features.on("genre_combo"):
            return []
        orig = " " + re.sub(r"(?<=\s)ו(?=\S)", "", " " + norm(q).replace("+", " ").replace(",", " ").replace("&", " ")) + " "
        orig = re.sub(r"\s+", " ", orig)
        rest = orig
        found: list[tuple[int, int]] = []
        names = sorted(((g, norm(n)) for g, n in {**G.NAMES, **G.CUSTOM}.items() if g != G.ADULT_ID and g not in G.ADULT_IDS), key=lambda x: -len(x[1]))
        for g, n in names:
            pat = f" {n} "
            if n and pat in rest:
                found.append((orig.find(pat), g))
                rest = rest.replace(pat, " " * (len(pat) - 1) + " ", 1)
        rest = re.sub(r"\b(וגם|and|גם)\b", " ", rest).strip()
        gids = [g for _pos, g in sorted(found)]
        return gids[:4] if 2 <= len(gids) <= 4 and not rest else []

    @staticmethod
    def combo_where(gids: list[int]) -> tuple[list[str], list]:
        gids = [int(g) for g in gids][:4]
        if not gids:
            return [], []
        marks = ",".join("?" * len(gids))
        tmdb_only = all(g < 90000 for g in gids)            # TMDB's own genres: only what TMDB marked
        return ([f"m.id IN (SELECT movie_id FROM movie_genres WHERE genre IN ({marks}) GROUP BY movie_id "
                 f"HAVING COUNT(DISTINCT genre)={len(gids)})" + (" AND m.enriched=1" if tmdb_only else "")], gids)

    # ------------------------------------------------------------------ actor pages
    async def person_full(self, pid: int, uid: int) -> dict:
        mine = self.hub.movies.personal.person(pid)
        out = {"id": pid, "name": mine["name"], "items": mine["items"], "credits": [], "photo": "", "bio": "", "known_for": ""}
        t = self.hub.movies.tmdb()
        if not t or not features.on("actor_pages"):
            return out
        try:
            d = await t.get(f"/person/{int(pid)}", language="he-IL", append_to_response="combined_credits")
        except Exception as e:  # noqa: BLE001 - offline / no key: what the catalog has
            log.info("person %s: %s", pid, e)
            return out
        from .tmdb import img
        out.update(name=d.get("name") or out["name"], photo=img(d.get("profile_path") or "", "w185"),
                   bio=(d.get("biography") or "")[:600], known_for=d.get("known_for_department") or "")
        rs = self.hub.restrict
        owner = rs.is_owner(uid)
        have = {(r["tmdb_id"], r["type"]): r["id"] for r in self.db.q(
            "SELECT id, tmdb_id, type FROM movies WHERE tmdb_id>0 AND hidden=0 AND rvis(id)")}
        seen = set()
        cr = d.get("combined_credits") or {}
        for c in (cr.get("cast") or []) + (cr.get("crew") or []):
            kind = "series" if c.get("media_type") == "tv" else "movie"
            key = (c.get("id"), kind)
            if key in seen or c.get("adult"):                       # 20.5: nothing adult, for anyone
                continue
            if not owner and (c.get("original_language") or "").lower() in ASIA_LANGS:
                continue                                             # 20.7: Asian titles only for the owner
            if kind == "series" and (c.get("episode_count") or 0) <= 1 and c.get("character", "").lower() in ("himself", "herself", "self"):
                continue                                             # a guest spot as themselves: noise
            seen.add(key)
            date = c.get("release_date") or c.get("first_air_date") or ""
            mid = have.get(key)
            out["credits"].append({"tmdb": c.get("id"), "type": kind, "title": c.get("title") or c.get("name") or "",
                                   "year": int(date[:4]) if date[:4].isdigit() else 0, "role": c.get("character") or c.get("job") or "",
                                   "poster": img(c.get("poster_path") or "", "w185"), "id": mid, "have": bool(mid),
                                   "pop": float(c.get("popularity") or 0)})
        out["credits"].sort(key=lambda x: (-(x["year"] or 0), -x["pop"]))
        out["credits"] = out["credits"][:150]
        return out

    # ------------------------------------------------------------------ 20.7 the owner's Asian sections
    def asia(self, uid: int) -> dict:
        from ..restrict import ASIA_REGIONS
        if not features.on("asia_sections") or not self.hub.restrict.is_owner(uid):
            raise PermissionError
        out = []
        for code, name in ASIA_REGIONS.items():
            n = {r["type"]: r["c"] for r in self.db.q("SELECT type, COUNT(*) c FROM movies WHERE region=? AND hidden=0 GROUP BY type", (code,))}
            gl = [{"id": r["genre"], "name": G.name(r["genre"]), "count": r["c"]} for r in self.db.q(
                "SELECT g.genre, COUNT(*) c FROM movie_genres g JOIN movies m ON m.id=g.movie_id WHERE m.region=? AND m.hidden=0 "
                "GROUP BY g.genre ORDER BY c DESC", (code,)) if G.name(r["genre"])]
            out.append({"id": code, "name": name, "movies": n.get("movie", 0), "series": n.get("series", 0), "genres": gl})
        return {"regions": out}

    def region_where(self, uid: int, region: str) -> tuple[list[str], list]:
        from ..restrict import ASIA_REGIONS
        if not region:
            return [], []
        if region not in ASIA_REGIONS or not features.on("asia_sections") or not self.hub.restrict.is_owner(uid):
            raise PermissionError
        return ["m.region=?"], [region]
