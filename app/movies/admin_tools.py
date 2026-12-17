"""Wave 4, part B: the admin's catalog tools. Each one checks its own switch.

  ingest filters    min_file_size, sample_filter, exclude_podcasts, rename_rules (before a file becomes a title)
  hide_by_rule      rules that hide titles (word in the name, smaller than X MB, from a group) - reversible
  genres            genre_tmdb_only, genre_confirm (+ lock), genre_review_list, genre_extra_langs (in genres.py)
  editing           undo_catalog_edit (catalog_log), movie_notes, poster_manual_replace (+ lock), catalog_export,
                    catalog_import, missing_poster_list, last_update_info, net_count, logo_poster_detect
  flags             audio_lang_badges, file_tags (dubbed / subtitled / hard subs) from file names and captions
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time

from .. import features
from . import genres as G

SCHEMA = """
CREATE TABLE IF NOT EXISTS rename_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, find TEXT NOT NULL, repl TEXT NOT NULL DEFAULT '',
  regex INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS hide_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS genre_meta(movie_id INTEGER PRIMARY KEY, src TEXT NOT NULL DEFAULT '', locked INTEGER NOT NULL DEFAULT 0,
  confirmed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS catalog_log(id INTEGER PRIMARY KEY AUTOINCREMENT, movie_id INTEGER NOT NULL, field TEXT NOT NULL,
  old TEXT NOT NULL, new TEXT NOT NULL, by_uid INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL, undone INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_catlog_movie ON catalog_log(movie_id);
"""
SAMPLE_RX = re.compile(r"\b(sample|trailer|teaser|preview|promo)\b|טריילר|טיזר|קדימון|דוגמית", re.I)
PODCAST_RX = re.compile(r"פודקאסט|\bpodcast\b|הסכת", re.I)
DUB_RX = re.compile(r"מדובב|דיבוב|\bdub(bed)?\b|heb[ ._-]?dub", re.I)
SUB_RX = re.compile(r"מתורגם|כתוביות|\bsubs?\b|hebsub|heb[ ._-]?sub|\bsrt\b", re.I)
HARD_RX = re.compile(r"\bhard[ ._-]?sub|כתוביות צרובות|צרוב", re.I)
EDITABLE = ("title", "title_en", "year", "hidden", "note", "poster", "type")
FLAG_HE = {"dub": "מדובב", "sub": "מתורגם", "hard": "כתוביות צרובות"}


def on(k: str) -> bool:
    return features.on(k)


def flags_of(*texts: str) -> str:
    t = " ".join(x or "" for x in texts)
    out = []
    if DUB_RX.search(t):
        out.append("dub")
    if HARD_RX.search(t):
        out.append("hard")
    elif SUB_RX.search(t):
        out.append("sub")
    return ",".join(out)


class CatalogAdmin:
    def __init__(self, movies):
        self.mv = movies
        self.db = movies.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            have = {r["name"] for r in self.db.conn.execute("PRAGMA table_info(movies)")}
            for col, ddl in (("note", "TEXT NOT NULL DEFAULT ''"), ("enriched_at", "REAL NOT NULL DEFAULT 0"),
                             ("poster_locked", "INTEGER NOT NULL DEFAULT 0"), ("poster_is_logo", "INTEGER NOT NULL DEFAULT 0"),
                             ("hidden_rule", "INTEGER NOT NULL DEFAULT 0"), ("flags", "TEXT NOT NULL DEFAULT ''")):
                if col not in have:
                    self.db.conn.execute(f"ALTER TABLE movies ADD COLUMN {col} {ddl}")
            have = {r["name"] for r in self.db.conn.execute("PRAGMA table_info(movie_sources)")}
            if "flags" not in have:
                self.db.conn.execute("ALTER TABLE movie_sources ADD COLUMN flags TEXT NOT NULL DEFAULT ''")
            self.db.conn.commit()
        self._rules_cache: tuple[float, list] | None = None

    # ------------------------------------------------------------ ingest (called from catalog._from_*_row)
    def min_bytes(self) -> int:
        try:
            return max(0, int(float(self.db.meta_get("cat:min_mb", "50") or 50) * 2**20))
        except ValueError:
            return 50 * 2**20

    def skip(self, name: str, caption: str, size: int, mime: str) -> bool:
        """True = this file does not become a title."""
        if on("min_file_size") and size and size < self.min_bytes():
            return True
        if on("sample_filter") and SAMPLE_RX.search(name or ""):
            return True
        if on("exclude_podcasts") and ((mime or "").startswith("audio/") or PODCAST_RX.search(f"{name} {caption}")):
            return True
        return False

    def renamed(self, text: str) -> str:
        if not on("rename_rules") or not text:
            return text
        now = time.time()
        if not self._rules_cache or now - self._rules_cache[0] > 30:
            self._rules_cache = (now, [dict(r) for r in self.db.q("SELECT find, repl, regex FROM rename_rules ORDER BY id")])
        for r in self._rules_cache[1]:
            try:
                text = re.sub(r["find"], r["repl"], text, flags=re.I) if r["regex"] else text.replace(r["find"], r["repl"])
            except re.error:
                continue
        return text

    def rename_rules(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM rename_rules ORDER BY id")]

    def add_rename(self, find: str, repl: str, regex: bool) -> dict:
        find = str(find)[:200]
        if not find.strip():
            raise ValueError("מה להחליף?")
        if regex:
            try:
                re.compile(find)
            except re.error as e:
                raise ValueError(f"ביטוי לא תקין: {e}") from None
        rid = self.db.x("INSERT INTO rename_rules(find,repl,regex,ts) VALUES(?,?,?,?)", (find, str(repl)[:200], 1 if regex else 0, time.time()))
        self._rules_cache = None
        return {"id": rid}

    def del_rename(self, rid: int) -> None:
        self.db.x("DELETE FROM rename_rules WHERE id=?", (rid,))
        self._rules_cache = None

    # ------------------------------------------------------------ hide rules (reversible)
    def hide_rules(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM hide_rules ORDER BY id")]

    def add_hide_rule(self, kind: str, value: str) -> dict:
        if kind not in ("word", "min_mb", "group"):
            raise ValueError("סוג כלל לא מוכר")
        value = str(value).strip()[:100]
        if not value or (kind in ("min_mb", "group") and not value.lstrip("-").replace(".", "", 1).isdigit()):
            raise ValueError("ערך לא תקין")
        rid = self.db.x("INSERT INTO hide_rules(kind,value,ts) VALUES(?,?,?)", (kind, value, time.time()))
        return {"id": rid, "hidden": self.apply_hide_rules()}

    def del_hide_rule(self, rid: int) -> int:
        self.db.x("DELETE FROM hide_rules WHERE id=?", (rid,))
        return self.apply_hide_rules()

    def apply_hide_rules(self) -> int:
        """Titles hidden by a rule come back first, then the rules are applied again (manual hides are untouched)."""
        db = self.db
        db.x("UPDATE movies SET hidden=0, hidden_rule=0 WHERE hidden_rule=1")
        if not on("hide_by_rule"):
            return 0
        n = 0
        for r in self.hide_rules():
            if r["kind"] == "word":
                like = f"%{r['value']}%"
                db.x("UPDATE movies SET hidden=1, hidden_rule=1 WHERE hidden=0 AND (title LIKE ? OR title_en LIKE ? OR orig_title LIKE ?)",
                     (like, like, like))
                n += db.one("SELECT changes() c")["c"]
            elif r["kind"] == "min_mb":
                db.x("UPDATE movies SET hidden=1, hidden_rule=1 WHERE hidden=0 AND type='movie' AND "
                     "(SELECT MAX(size) FROM movie_sources s WHERE s.movie_id=movies.id) < ?", (float(r["value"]) * 2**20,))
                n += db.one("SELECT changes() c")["c"]
            elif r["kind"] == "group":
                db.x("UPDATE movies SET hidden=1, hidden_rule=1 WHERE hidden=0 AND NOT EXISTS (SELECT 1 FROM movie_sources s "
                     "WHERE s.movie_id=movies.id AND NOT (s.src='grp' AND s.chat_id=?))", (int(r["value"]),))
                n += db.one("SELECT changes() c")["c"]
        self.mv._home_hit = None
        return n

    # ------------------------------------------------------------ genres
    def genre_src(self, mid: int, src: str) -> None:
        self.db.x("INSERT INTO genre_meta(movie_id,src) VALUES(?,?) ON CONFLICT(movie_id) DO UPDATE SET src=excluded.src "
                  "WHERE genre_meta.locked=0", (mid, src), mark_dirty=False)

    def locked(self, mid: int) -> bool:
        r = self.db.one("SELECT locked FROM genre_meta WHERE movie_id=?", (mid,))
        return bool(r and r["locked"])

    def set_genres(self, mid: int, gids: list[int], by: int = 0) -> list[str]:
        """A manual choice: saved and locked (TMDB and the AI do not change it any more)."""
        gids = [int(g) for g in gids if G.name(int(g))][:6]
        old = [r["genre"] for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))]
        self.db.x("DELETE FROM movie_genres WHERE movie_id=?", (mid,))
        for g in gids:
            self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
        self.db.x("INSERT INTO genre_meta(movie_id,src,locked,confirmed) VALUES(?,'manual',1,1) ON CONFLICT(movie_id) DO UPDATE SET "
                  "src='manual', locked=1, confirmed=1", (mid,))
        self.log(mid, "genres", json.dumps(old), json.dumps(gids), by)
        self.mv._home_hit = None
        return [G.name(g) for g in gids]

    def confirm_genres(self, mid: int) -> None:
        self.db.x("INSERT INTO genre_meta(movie_id,src,confirmed) VALUES(?,'',1) ON CONFLICT(movie_id) DO UPDATE SET confirmed=1", (mid,))

    def guessed(self, offset: int = 0, limit: int = 20) -> dict:
        """genre_review_list: titles whose genres were guessed (caption / AI) and not confirmed."""
        where = ("m.hidden=0 AND rvis(m.id) AND EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id) AND "
                 "COALESCE((SELECT confirmed FROM genre_meta x WHERE x.movie_id=m.id),0)=0 AND "
                 "COALESCE((SELECT src FROM genre_meta x WHERE x.movie_id=m.id),'caption') IN ('caption','ai','')")
        total = self.db.one(f"SELECT COUNT(*) c FROM movies m WHERE {where}")["c"]
        rows = self.db.q(f"SELECT m.* FROM movies m WHERE {where} ORDER BY m.added DESC LIMIT ? OFFSET ?", (limit, offset))
        return {"total": total, "items": self.mv.cards(rows)}

    def genre_info(self, mid: int) -> dict:
        r = self.db.one("SELECT src, locked, confirmed FROM genre_meta WHERE movie_id=?", (mid,))
        src = (r["src"] if r else "") or "caption"
        return {"src": src, "locked": bool(r and r["locked"]), "confirmed": bool(r and r["confirmed"]),
                "guessed": src in ("caption", "ai") and not (r and r["confirmed"])}

    # ------------------------------------------------------------ editing with an undo log
    def log(self, mid: int, field: str, old, new, by: int = 0) -> None:
        self.db.x("INSERT INTO catalog_log(movie_id,field,old,new,by_uid,ts) VALUES(?,?,?,?,?,?)",
                  (mid, field, str(old), str(new), int(by or 0), time.time()))

    def edit(self, mid: int, changes: dict, by: int = 0) -> dict:
        m = self.db.one("SELECT * FROM movies WHERE id=?", (mid,))
        if not m:
            raise ValueError("הכותר לא נמצא")
        done = {}
        for k, v in changes.items():
            if k not in EDITABLE or v is None:
                continue
            if k == "year":
                v = int(v or 0)
                if v and not 1880 <= v <= 2100:
                    raise ValueError("שנה לא תקינה")
            elif k == "hidden":
                v = 1 if v else 0
            elif k == "type":
                if v not in ("movie", "series"):
                    raise ValueError("סוג לא תקין")
            else:
                v = " ".join(str(v).split())[:500 if k == "note" else 200]
                if k == "title" and not v:
                    raise ValueError("השם ריק")
            if m[k] != v:
                self.db.x(f"UPDATE movies SET {k}=? WHERE id=?", (v, mid))
                if k == "poster":
                    self.db.x("UPDATE movies SET poster_locked=1 WHERE id=?", (mid,))
                self.log(mid, k, m[k], v, by)
                done[k] = v
        self.mv._home_hit = None
        return done

    def history(self, mid: int | None = None, limit: int = 50) -> list[dict]:
        if mid:
            rows = self.db.q("SELECT l.*, m.title FROM catalog_log l JOIN movies m ON m.id=l.movie_id WHERE l.movie_id=? "
                             "ORDER BY l.id DESC LIMIT ?", (mid, limit))
        else:
            rows = self.db.q("SELECT l.*, m.title FROM catalog_log l JOIN movies m ON m.id=l.movie_id ORDER BY l.id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def undo(self, log_id: int, by: int = 0) -> dict:
        r = self.db.one("SELECT * FROM catalog_log WHERE id=?", (log_id,))
        if not r or r["undone"]:
            raise ValueError("אין מה לבטל")
        if r["field"] == "genres":
            gids = json.loads(r["old"] or "[]")
            self.db.x("DELETE FROM movie_genres WHERE movie_id=?", (r["movie_id"],))
            for g in gids:
                self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id,genre) VALUES(?,?)", (r["movie_id"], g))
        elif r["field"] in EDITABLE:
            old = r["old"]
            if r["field"] in ("year", "hidden"):
                old = int(float(old or 0))
            self.db.x(f"UPDATE movies SET {r['field']}=? WHERE id=?", (old, r["movie_id"]))
            if r["field"] == "poster":
                self.db.x("UPDATE movies SET poster_locked=0 WHERE id=?", (r["movie_id"],))
        self.db.x("UPDATE catalog_log SET undone=1 WHERE id=?", (log_id,))
        self.mv._home_hit = None
        return {"movie_id": r["movie_id"], "field": r["field"]}

    # ------------------------------------------------------------ export / import
    def export(self, fmt: str = "csv") -> tuple[bytes, str]:
        rows = self.db.q("SELECT id, type, title, title_en, year, tmdb_id, hidden, note FROM movies ORDER BY id")
        gm: dict[int, list[str]] = {}
        for g in self.db.q("SELECT movie_id, genre FROM movie_genres"):
            n = G.name(g["genre"])
            if n:
                gm.setdefault(g["movie_id"], []).append(n)
        data = [{**dict(r), "genres": "|".join(gm.get(r["id"], []))} for r in rows]
        if fmt == "json":
            return json.dumps(data, ensure_ascii=False, indent=1).encode(), "application/json"
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=["id", "type", "title", "title_en", "year", "tmdb_id", "genres", "hidden", "note"])
        w.writeheader()
        w.writerows(data)
        return ("﻿" + out.getvalue()).encode("utf-8"), "text/csv"

    def import_rows(self, text: str, by: int = 0) -> dict:
        """CSV or JSON with id + any of title, title_en, year, genres (names, |-separated), hidden, note. Every row is
        checked; a bad row is reported and skipped, the good ones are applied (each change in the undo log)."""
        text = text.lstrip("﻿").strip()
        try:
            rows = json.loads(text) if text.startswith("[") else list(csv.DictReader(io.StringIO(text)))
        except (ValueError, csv.Error) as e:
            raise ValueError(f"הקובץ לא נקרא: {e}") from None
        by_name = {v: k for k, v in G.NAMES.items()}
        ok, errors = 0, []
        for i, r in enumerate(rows[:5000], start=2):
            try:
                mid = int(r.get("id") or 0)
                if not mid or not self.db.one("SELECT 1 FROM movies WHERE id=?", (mid,)):
                    raise ValueError("אין כותר עם המזהה הזה")
                ch = {k: r[k] for k in ("title", "title_en", "year", "note") if r.get(k) not in (None, "")}
                if r.get("hidden") not in (None, ""):
                    ch["hidden"] = str(r["hidden"]).strip() in ("1", "true", "True", "כן")
                self.edit(mid, ch, by)
                if r.get("genres"):
                    names = [x.strip() for x in str(r["genres"]).split("|") if x.strip()]
                    bad = [x for x in names if x not in by_name]
                    if bad:
                        raise ValueError(f"ז'אנר לא מוכר: {bad[0]}")
                    cur = sorted(G.name(g["genre"]) for g in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,)))
                    if sorted(names) != cur:
                        self.set_genres(mid, [by_name[x] for x in names], by)
                ok += 1
            except (ValueError, TypeError) as e:
                errors.append(f"שורה {i}: {e}")
        return {"ok": ok, "errors": errors[:50]}

    # ------------------------------------------------------------ posters
    async def posters(self, mid: int) -> list[dict]:
        m = self.db.one("SELECT tmdb_id, type FROM movies WHERE id=?", (mid,))
        t = self.mv.tmdb()
        if not m or not m["tmdb_id"] or not t:
            return []
        kind = "tv" if m["type"] == "series" else "movie"
        try:
            res = await t.get(f"/{kind}/{m['tmdb_id']}/images", include_image_language="he,en,null")
        except Exception:  # noqa: BLE001
            return []
        from .tmdb import img
        return [{"path": p["file_path"], "url": img(p["file_path"], "w342"), "lang": p.get("iso_639_1") or ""}
                for p in res.get("posters", [])[:30]]

    def missing_posters(self, limit: int = 100) -> list[dict]:
        rows = self.db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND (poster='' OR poster_is_logo=1) ORDER BY added DESC LIMIT ?", (limit,))
        return self.mv.cards(rows)

    def detect_logos(self, min_titles: int = 5) -> int:
        """logo_poster_detect: the same thumbnail on many titles of one group is the group's logo, not a poster."""
        d = self.mv._thumb_dir()
        seen: dict[str, list[int]] = {}
        for fn in os.listdir(d):
            if not fn.endswith(".jpg") or not fn[:-4].isdigit():
                continue
            try:
                with open(os.path.join(d, fn), "rb") as f:
                    h = hashlib.md5(f.read()).hexdigest()
            except OSError:
                continue
            seen.setdefault(h, []).append(int(fn[:-4]))
        n = 0
        for ids in seen.values():
            if len(ids) >= min_titles:
                for i in range(0, len(ids), 500):
                    part = ids[i:i + 500]
                    self.db.x(f"UPDATE movies SET poster_is_logo=1 WHERE id IN ({','.join('?' * len(part))})", tuple(part))
                n += len(ids)
        return n

    # ------------------------------------------------------------ flags (dubbed / subtitled)
    def backfill_flags(self) -> int:
        """Older rows: flags from the file names (once)."""
        if self.db.meta_get("cat:flags_done", "") == "1":
            return 0
        n = 0
        for r in self.db.q("SELECT id, name FROM movie_sources WHERE flags=''"):
            f = flags_of(r["name"])
            if f:
                self.db.x("UPDATE movie_sources SET flags=? WHERE id=?", (f, r["id"]), mark_dirty=False)
                n += 1
        self.refresh_movie_flags()
        self.db.meta_set("cat:flags_done", "1")
        return n

    def refresh_movie_flags(self, ids=None) -> None:
        q = "SELECT movie_id, GROUP_CONCAT(flags) f FROM movie_sources WHERE flags!=''"
        args: tuple = ()
        if ids:
            ids = list(ids)[:900]
            q += f" AND movie_id IN ({','.join('?' * len(ids))})"
            args = tuple(ids)
        for r in self.db.q(q + " GROUP BY movie_id", args):
            fl = ",".join(sorted({x for x in (r["f"] or "").split(",") if x}))
            self.db.x("UPDATE movies SET flags=? WHERE id=?", (fl, r["movie_id"]), mark_dirty=False)

    # ------------------------------------------------------------ status
    def status(self) -> dict:
        st = self.mv.stats()
        last = float(self.db.meta_get("catalog_last_run", "0") or 0)
        return {"net": st.get("net", 0), "last_run": last, "rename_rules": len(self.rename_rules()), "hide_rules": len(self.hide_rules()),
                "min_mb": self.min_bytes() // 2**20,
                "guessed": self.guessed(0, 1)["total"] if on("genre_review_list") else None,
                "no_poster": self.db.one("SELECT COUNT(*) c FROM movies WHERE hidden=0 AND rvis(id) AND (poster='' OR poster_is_logo=1)")["c"]}
