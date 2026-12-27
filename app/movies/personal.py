"""Wave 4: the personal side of the movie catalog and the extra TMDB data. Every function checks its own switch.

Personal (per user):     my_list, watched_mark, not_interested, follow_series, ratings_by_users, comments_on_title,
                         report_broken_file (+ auto_fix_broken), movie_requests, new_episode_alert, kids_mode,
                         kids_age_groups, continue_watching, send_history, resend_last, next_episode_btn,
                         send_whole_season, most_sent_sort, watch_time_stats, year_in_review, taste_clusters,
                         shared_watchlist, tonight_picker, mood_browse, random_movie, featured_row, seasonal_rows,
                         new_badge, year_filter, rating_filter, sort_options, pick_quality_auto
TMDB (cached per title): movie_synopsis (cast, crew, trailer), inline_trailer, similar_titles, collections,
                         directors_page, runtime_info, age_rating, watch_providers, real_seasons, missing_episodes,
                         il_trending
"""
from __future__ import annotations

import json
import logging
import math
import random
import re
import secrets
import time
from datetime import date

from .. import features
from . import genres as G

log = logging.getLogger("movies.personal")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sent_log(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL,
  source_id INTEGER NOT NULL, season INTEGER NOT NULL DEFAULT 0, episode INTEGER NOT NULL DEFAULT 0,
  minutes INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sent_user ON sent_log(user_id, ts);
CREATE INDEX IF NOT EXISTS idx_sent_movie ON sent_log(movie_id);
CREATE TABLE IF NOT EXISTS user_marks(user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, kind TEXT NOT NULL,
  ts REAL NOT NULL, PRIMARY KEY(user_id, movie_id, kind));          -- list | watched | nope | follow
CREATE INDEX IF NOT EXISTS idx_marks_kind ON user_marks(kind, movie_id);
CREATE TABLE IF NOT EXISTS movie_votes(user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, v INTEGER NOT NULL,
  ts REAL NOT NULL, PRIMARY KEY(user_id, movie_id));
CREATE TABLE IF NOT EXISTS movie_comments(id INTEGER PRIMARY KEY AUTOINCREMENT, movie_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL, hidden INTEGER NOT NULL DEFAULT 0,
  reports INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_comments_movie ON movie_comments(movie_id, ts);
CREATE TABLE IF NOT EXISTS broken_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id INTEGER NOT NULL,
  movie_id INTEGER NOT NULL, user_id INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
  ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS movie_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  query TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', movie_id INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS episode_seen(movie_id INTEGER PRIMARY KEY, max_key INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS featured(movie_id INTEGER PRIMARY KEY, ord INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS movie_extra(movie_id INTEGER PRIMARY KEY, data TEXT NOT NULL, fetched REAL NOT NULL);
CREATE TABLE IF NOT EXISTS movie_people(movie_id INTEGER NOT NULL, person_id INTEGER NOT NULL, name TEXT NOT NULL,
  role TEXT NOT NULL, ord INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(movie_id, person_id, role));
CREATE INDEX IF NOT EXISTS idx_people_person ON movie_people(person_id);
CREATE TABLE IF NOT EXISTS shared_lists(id TEXT PRIMARY KEY, title TEXT NOT NULL, owner INTEGER NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS shared_list_members(list_id TEXT NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(list_id, user_id));
CREATE TABLE IF NOT EXISTS shared_list_items(list_id TEXT NOT NULL, movie_id INTEGER NOT NULL, added_by INTEGER NOT NULL,
  ts REAL NOT NULL, PRIMARY KEY(list_id, movie_id));
"""
MARKS = {"list": "my_list", "watched": "watched_mark", "nope": "not_interested", "follow": "follow_series"}
MOODS = {
    "light": ("😄 משהו קליל", [35, 10751, 16, 10749]), "tense": ("😱 מותח", [53, 27, 9648, 80]),
    "action": ("💥 אקשן", [28, 12, 878]), "deep": ("🎭 עמוק", [18, 36, 10752, 99]),
    "kids": ("🧸 לילדים", [10762, 16, 10751]), "israeli": ("🇮🇱 ישראלי", [90001, 90002]),
}
SEASONS = [  # (month, day_from, day_to, title, genre ids) - roughly, every year
    (12, 10, 31, "🎄 סרטי חורף וחג", [10751, 16, 10749]), (4, 1, 25, "🌸 לחופשת הפסח", [10751, 16, 12]),
    (7, 1, 31, "☀️ לחופש הגדול", [10751, 16, 12, 35]), (8, 1, 31, "☀️ לחופש הגדול", [10751, 16, 12, 35]),
    (10, 1, 31, "🎃 אימה ומתח", [27, 53]), (9, 10, 30, "🍎 לחגי תשרי", [10751, 18]),
]
AGE_BANDS = {"0-4": 4, "5-8": 8, "9-12": 12, "13+": 99}
CERT_AGE = {"G": 0, "TV-Y": 0, "TV-G": 0, "PG": 8, "TV-Y7": 7, "TV-PG": 10, "PG-13": 13, "TV-14": 14, "R": 17,
            "TV-MA": 17, "NC-17": 18, "16": 16, "18": 18, "12": 12, "6": 6, "0": 0, "14": 14, "15": 15, "U": 0}
EXTRA_TTL = 7 * 86400


def on(k: str) -> bool:
    return features.on(k)


class Personal:
    def __init__(self, movies):
        self.mv = movies
        self.db = movies.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            have = {r["name"] for r in self.db.conn.execute("PRAGMA table_info(movies)")}
            for col, ddl in (("age", "INTEGER NOT NULL DEFAULT -1"), ("runtime", "INTEGER NOT NULL DEFAULT 0"),
                             ("send_count", "INTEGER NOT NULL DEFAULT 0")):
                if col not in have:
                    self.db.conn.execute(f"ALTER TABLE movies ADD COLUMN {col} {ddl}")
            self.db.conn.commit()

    # ------------------------------------------------------------ sends (continue_watching, history, stats …)
    def record_send(self, uid: int, source_id: int) -> dict | None:
        s = self.db.one("SELECT movie_id, season, episode, duration FROM movie_sources WHERE id=?", (source_id,))
        if not s:
            return None
        self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,minutes,ts) VALUES(?,?,?,?,?,?,?)",
                  (uid, s["movie_id"], source_id, s["season"], s["episode"], round((s["duration"] or 0) / 60), time.time()),
                  mark_dirty=False)
        self.db.x("UPDATE movies SET send_count=send_count+1 WHERE id=?", (s["movie_id"],), mark_dirty=False)
        return dict(s)

    def next_episode(self, source_id: int) -> dict | None:
        """next_episode_btn: the next episode of the same series (next in the season, else the first of the next)."""
        s = self.db.one("SELECT movie_id, season, episode FROM movie_sources WHERE id=?", (source_id,))
        if not s or not s["episode"]:
            return None
        r = self.db.one("SELECT id, season, episode FROM movie_sources WHERE movie_id=? AND ((season=? AND episode>?) OR season>?) "
                        "AND episode>0 ORDER BY season, episode, size DESC LIMIT 1", (s["movie_id"], s["season"], s["episode"], s["season"]))
        return dict(r) if r else None

    def season_sources(self, movie_id: int, season: int) -> list[int]:
        """send_whole_season: one file per episode, in order (the biggest when there are several)."""
        rows = self.db.q("SELECT id, episode FROM movie_sources WHERE movie_id=? AND season=? AND episode>0 "
                         "ORDER BY episode, size DESC", (movie_id, season))
        seen, out = set(), []
        for r in rows:
            if r["episode"] not in seen:
                seen.add(r["episode"])
                out.append(r["id"])
        return out

    def history(self, uid: int, limit: int = 30) -> list[dict]:
        rows = self.db.q("SELECT l.*, m.title, m.type FROM sent_log l JOIN movies m ON m.id=l.movie_id WHERE l.user_id=? "
                         "ORDER BY l.ts DESC LIMIT ?", (uid, limit))
        return [dict(r) for r in rows]

    def last_sent(self, uid: int) -> dict | None:
        r = self.db.one("SELECT source_id, movie_id FROM sent_log WHERE user_id=? ORDER BY ts DESC LIMIT 1", (uid,))
        return dict(r) if r else None

    def continue_rows(self, uid: int, limit: int = 12) -> list:
        """Series the user is in the middle of: the latest one first (the next episode is on the card)."""
        rows = self.db.q("SELECT m.*, MAX(l.ts) last FROM sent_log l JOIN movies m ON m.id=l.movie_id WHERE l.user_id=? "
                         "AND m.hidden=0 AND rvis(m.id) GROUP BY m.id ORDER BY last DESC LIMIT ?", (uid, limit))
        return rows

    def stats(self, uid: int) -> dict:
        """watch_time_stats: an estimate from the length of the files that were sent (there is no player yet)."""
        now = time.time()
        q = lambda since: self.db.one("SELECT COALESCE(SUM(minutes),0) m, COUNT(*) n FROM sent_log WHERE user_id=? AND ts>?",  # noqa: E731
                                      (uid, now - since))
        w, mth = q(7 * 86400), q(30 * 86400)
        return {"week_hours": round(w["m"] / 60, 1), "week_files": w["n"], "month_hours": round(mth["m"] / 60, 1),
                "month_files": mth["n"], "estimate": True}

    def year_review(self, uid: int, year: int | None = None) -> dict:
        year = year or date.today().year
        a, b = time.mktime((year, 1, 1, 0, 0, 0, 0, 0, -1)), time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, -1))
        rows = self.db.q("SELECT l.movie_id, l.minutes, m.title, m.type FROM sent_log l JOIN movies m ON m.id=l.movie_id "
                         "WHERE l.user_id=? AND l.ts>=? AND l.ts<?", (uid, a, b))
        titles = {r["movie_id"]: r["title"] for r in rows}
        gcount: dict[int, int] = {}
        for g in self.db.q(f"SELECT genre FROM movie_genres WHERE movie_id IN ({','.join('?' * len(titles)) or 'NULL'})", tuple(titles)):
            gcount[g["genre"]] = gcount.get(g["genre"], 0) + 1
        top_g = max(gcount, key=gcount.get) if gcount else None
        return {"year": year, "titles": len(titles), "files": len(rows), "hours": round(sum(r["minutes"] for r in rows) / 60, 1),
                "top_genre": G.name(top_g) if top_g else "", "movies": sum(1 for r in {r["movie_id"]: r for r in rows}.values() if r["type"] == "movie"),
                "series": sum(1 for r in {r["movie_id"]: r for r in rows}.values() if r["type"] == "series")}

    # ------------------------------------------------------------ marks (list / watched / not interested / follow)
    def mark(self, uid: int, mid: int, kind: str, val: bool) -> bool:
        if kind not in MARKS or not on(MARKS[kind]):
            raise ValueError("התכונה כבויה כרגע")
        if val:
            self.db.x("INSERT OR REPLACE INTO user_marks(user_id,movie_id,kind,ts) VALUES(?,?,?,?)", (uid, mid, kind, time.time()),
                      mark_dirty=False)
            if kind == "follow":
                self._seen_episodes(mid)
        else:
            self.db.x("DELETE FROM user_marks WHERE user_id=? AND movie_id=? AND kind=?", (uid, mid, kind), mark_dirty=False)
        return val

    def marks_of(self, uid: int, mid: int) -> dict:
        have = {r["kind"] for r in self.db.q("SELECT kind FROM user_marks WHERE user_id=? AND movie_id=?", (uid, mid))}
        return {k: (k in have) for k, key in MARKS.items() if on(key)}

    def marked(self, uid: int, kind: str, limit: int = 40) -> list:
        return self.db.q("SELECT m.* FROM user_marks u JOIN movies m ON m.id=u.movie_id WHERE u.user_id=? AND u.kind=? "
                         "AND m.hidden=0 AND rvis(m.id) ORDER BY u.ts DESC LIMIT ?", (uid, kind, limit))

    def excluded(self, uid: int) -> set[int]:
        """Titles that leave the personal rows: not interested (and watched, dimmed elsewhere)."""
        if not on("not_interested"):
            return set()
        return {r["movie_id"] for r in self.db.q("SELECT movie_id FROM user_marks WHERE user_id=? AND kind='nope'", (uid,))}

    # ------------------------------------------------------------ votes and comments
    def vote(self, uid: int, mid: int, v: int) -> dict:
        if not on("ratings_by_users"):
            raise ValueError("התכונה כבויה כרגע")
        if v == 0:
            self.db.x("DELETE FROM movie_votes WHERE user_id=? AND movie_id=?", (uid, mid), mark_dirty=False)
        else:
            self.db.x("INSERT OR REPLACE INTO movie_votes(user_id,movie_id,v,ts) VALUES(?,?,?,?)",
                      (uid, mid, 1 if v > 0 else -1, time.time()), mark_dirty=False)
        return self.votes(mid, uid)

    def votes(self, mid: int, uid: int | None = None) -> dict:
        r = self.db.one("SELECT SUM(v=1) up, SUM(v=-1) dn FROM movie_votes WHERE movie_id=?", (mid,))
        mine = self.db.one("SELECT v FROM movie_votes WHERE user_id=? AND movie_id=?", (uid, mid)) if uid else None
        up, dn = r["up"] or 0, r["dn"] or 0
        return {"up": up, "down": dn, "mine": mine["v"] if mine else 0,
                "score": round(100 * up / (up + dn)) if up + dn >= 3 else None}

    def comments(self, mid: int, limit: int = 30) -> list[dict]:
        rows = self.db.q("SELECT id, user_id, text, ts FROM movie_comments WHERE movie_id=? AND hidden=0 ORDER BY ts DESC LIMIT ?",
                         (mid, limit))
        def who(uid: int) -> str:                       # display_name (wave 6): the name the user chose, else anonymous
            if on("display_name"):
                u = self.db.one("SELECT nickname FROM users WHERE id=?", (uid,)) if self.db.one(
                    "SELECT 1 FROM sqlite_master WHERE name='users'") else None
                if u and u["nickname"]:
                    return u["nickname"]
            return f"משתמש {str(uid)[-3:]}"
        return [{"id": r["id"], "text": r["text"], "ts": r["ts"], "who": who(r["user_id"])} for r in rows]

    def add_comment(self, uid: int, mid: int, text: str) -> dict:
        if not on("comments_on_title"):
            raise ValueError("התכונה כבויה כרגע")
        from ..sec import clean_text                      # sanitize_free_text (wave 8)
        text = clean_text(" ".join(str(text).split()))[:300]
        if len(text) < 2:
            raise ValueError("התגובה ריקה")
        n = self.db.one("SELECT COUNT(*) c FROM movie_comments WHERE user_id=? AND ts>?", (uid, time.time() - 600))
        if n and n["c"] >= 5:
            raise ValueError("יותר מדי תגובות בזמן קצר. נסו שוב בעוד כמה דקות.")
        cid = self.db.x("INSERT INTO movie_comments(movie_id,user_id,text,ts) VALUES(?,?,?,?)", (mid, uid, text, time.time()))
        return {"id": cid}

    def report_comment(self, cid: int) -> None:
        self.db.x("UPDATE movie_comments SET reports=reports+1, hidden=CASE WHEN reports+1>=3 THEN 1 ELSE hidden END WHERE id=?", (cid,))

    def moderate(self, cid: int, hidden: bool) -> None:
        self.db.x("UPDATE movie_comments SET hidden=? WHERE id=?", (1 if hidden else 0, cid))

    def reported_comments(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT c.*, m.title FROM movie_comments c JOIN movies m ON m.id=c.movie_id "
                                           "WHERE c.reports>0 ORDER BY c.reports DESC, c.ts DESC LIMIT 50")]

    # ------------------------------------------------------------ broken files
    def report_broken(self, uid: int, source_id: int, note: str = "") -> dict:
        if not on("report_broken_file"):
            raise ValueError("התכונה כבויה כרגע")
        s = self.db.one("SELECT movie_id, season, episode, part, quality FROM movie_sources WHERE id=?", (source_id,))
        if not s:
            raise ValueError("הקובץ לא נמצא")
        rid = self.db.x("INSERT INTO broken_reports(source_id,movie_id,user_id,note,ts) VALUES(?,?,?,?,?)",
                        (source_id, s["movie_id"], uid, note[:200], time.time()))
        alt = None
        if on("auto_fix_broken"):        # another copy of the same file in the catalog
            r = self.db.one("SELECT id, quality, size FROM movie_sources WHERE movie_id=? AND season=? AND episode=? AND part=? "
                            "AND id<>? AND id NOT IN (SELECT source_id FROM broken_reports WHERE status='open') "
                            "ORDER BY size DESC LIMIT 1", (s["movie_id"], s["season"], s["episode"], s["part"], source_id))
            alt = dict(r) if r else None
        return {"id": rid, "alternative": alt}

    def broken(self, status: str = "open") -> list[dict]:
        rows = self.db.q("SELECT b.*, m.title, s.name FROM broken_reports b JOIN movies m ON m.id=b.movie_id "
                         "LEFT JOIN movie_sources s ON s.id=b.source_id WHERE b.status=? ORDER BY b.ts DESC LIMIT 100", (status,))
        return [dict(r) for r in rows]

    def close_broken(self, rid: int, status: str = "fixed") -> None:
        self.db.x("UPDATE broken_reports SET status=? WHERE id=?", (status, rid))

    # ------------------------------------------------------------ requests and follows (checked after every catalog build)
    def request(self, uid: int, query: str) -> dict:
        if not on("movie_requests"):
            raise ValueError("התכונה כבויה כרגע")
        q = " ".join(str(query).split())[:100]
        if len(q) < 2:
            raise ValueError("כתבו את שם הסרט")
        found = [c for c in self.mv.search(q, 8) if self.is_request(q, c)]      # 2.51.5: THAT title, not a similar one
        if found:
            return {"exists": True, "movie_id": found[0]["id"], "title": found[0]["title"]}
        n = self.db.one("SELECT COUNT(*) c FROM movie_requests WHERE user_id=? AND status='open'", (uid,))
        if n and n["c"] >= 20:
            raise ValueError("יש לך כבר 20 בקשות פתוחות")
        rid = self.db.x("INSERT INTO movie_requests(user_id,query,ts) VALUES(?,?,?)", (uid, q, time.time()))
        if getattr(self, "on_request", None):
            self.on_request(uid, q)
        return {"id": rid, "exists": False}

    def requests(self, status: str = "open") -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM movie_requests WHERE status=? ORDER BY ts DESC LIMIT 100", (status,))]

    def _ep_key(self, mid: int) -> int:
        r = self.db.one("SELECT MAX(season*1000+episode) k FROM movie_sources WHERE movie_id=?", (mid,))
        return (r["k"] or 0) if r else 0

    def _seen_episodes(self, mid: int) -> None:
        self.db.x("INSERT OR REPLACE INTO episode_seen(movie_id,max_key) VALUES(?,?)", (mid, self._ep_key(mid)), mark_dirty=False)

    @staticmethod
    def is_request(query: str, card: dict) -> bool:
        """2.51.5: a request is fulfilled by THAT title, not by the first search result: "שלוש" is not done by any film with
        the word in its name. The name (without "the" / niqqud / signs) is the title, in Hebrew or in English, and a year
        in the request is the title's year (one year off is fine)."""
        import re as _re
        from . import parse as P
        q = P.digits(query or "")
        ym = _re.search(r"\b(19|20)\d{2}\b", q)
        year = int(ym.group(0)) if ym else 0
        qn = P.norm(_re.sub(r"\(?\b(?:19|20)\d{2}\b\)?", " ", q))
        if not qn:
            return False
        names = {P.norm(card.get(k) or "") for k in ("title", "title_en", "orig_title")} - {""}
        if qn not in names:
            return False
        cy = int(card.get("year") or 0)
        return not (year and cy and abs(cy - year) > 1)

    def after_build(self) -> list[tuple[int, str]]:
        """-> [(user_id, message)] for fulfilled requests and new episodes of followed series."""
        out = []
        if on("movie_requests"):
            for r in self.requests():
                found = [c for c in self.mv.search(r["query"], 8) if self.is_request(r["query"], c)]   # 2.51.5: the same title
                if found:
                    self.db.x("UPDATE movie_requests SET status='done', movie_id=? WHERE id=?", (found[0]["id"], r["id"]))
                    out.append((r["user_id"], f"🎉 מה שביקשת נכנס לקטלוג: {found[0]['title']}\n/start mv_{found[0]['id']}"))
        if on("new_episode_alert"):
            for r in self.db.q("SELECT DISTINCT u.movie_id, m.title FROM user_marks u JOIN movies m ON m.id=u.movie_id "
                               "WHERE u.kind='follow' AND m.type='series'"):
                cur = self._ep_key(r["movie_id"])
                old = self.db.one("SELECT max_key FROM episode_seen WHERE movie_id=?", (r["movie_id"],))
                if old and cur > old["max_key"]:
                    s, e = divmod(cur, 1000)
                    for u in self.db.q("SELECT user_id FROM user_marks WHERE kind='follow' AND movie_id=?", (r["movie_id"],)):
                        out.append((u["user_id"], f"📺 פרק חדש ב{r['title']}: עונה {s} פרק {e}\n/start mv_{r['movie_id']}"))
                self._seen_episodes(r["movie_id"])
        return out

    # ------------------------------------------------------------ kids
    def kids_max_age(self, uid: int) -> int | None:
        from ..account import Account
        band = Account.kids_band()                       # wave 6: the active family profile decides (multi_profiles)
        if band is not None:
            if not band:
                return None
            return AGE_BANDS.get(band, 12) if on("kids_age_groups") else 12
        if not on("kids_mode"):
            return None
        raw = self.db.meta_get(f"kids:{uid}", "")
        if not raw:
            return None
        if on("kids_age_groups") and raw in AGE_BANDS:
            return AGE_BANDS[raw]
        return 12

    def set_kids(self, uid: int, band: str) -> str:
        if not on("kids_mode"):
            raise ValueError("התכונה כבויה כרגע")
        if band in ("", "off"):
            self.db.meta_set(f"kids:{uid}", "")
            return ""
        if band not in AGE_BANDS and band != "on":
            raise ValueError("קבוצת גיל לא מוכרת")
        self.db.meta_set(f"kids:{uid}", band)
        return band

    def kids_sql(self, uid: int) -> tuple[str, tuple]:
        """A WHERE piece (m.*) for kids: a known age within the band, or a kids/animation/family genre."""
        mx = self.kids_max_age(uid)
        if mx is None:
            return "", ()
        return ("(m.age BETWEEN 0 AND ? OR (m.age<0 AND EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id "
                "AND g.genre IN (10762,16,10751))))", (mx,))

    # ------------------------------------------------------------ discovery
    def random_pick(self, uid: int, genre: int | None = None) -> int:
        where, args = ["m.hidden=0 AND rvis(m.id)", "m.n_sources>0"], []
        if genre:
            where.append("EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id AND g.genre=?)")
            args.append(int(genre))
        k, ka = self.kids_sql(uid)
        if k:
            where.append(k)
            args += ka
        ex = self.excluded(uid)
        r = self.db.q(f"SELECT m.id FROM movies m WHERE {' AND '.join(where)} ORDER BY RANDOM() LIMIT 20", tuple(args))
        ids = [x["id"] for x in r if x["id"] not in ex]
        return ids[0] if ids else 0

    def mood(self, uid: int, mood: str, limit: int = 30) -> list:
        if mood not in MOODS:
            return []
        gids = MOODS[mood][1]
        k, ka = self.kids_sql(uid)
        rows = self.db.q("SELECT DISTINCT m.* FROM movies m JOIN movie_genres g ON g.movie_id=m.id WHERE m.hidden=0 AND rvis(m.id) AND g.genre IN "
                         f"({','.join('?' * len(gids))}) {'AND ' + k if k else ''} ORDER BY RANDOM() LIMIT ?", (*gids, *ka, limit))
        ex = self.excluded(uid)
        return [r for r in rows if r["id"] not in ex]

    def tonight(self, uid: int, minutes: int, mood: str, kind: str) -> list:
        """tonight_picker: free time, mood, movie or series -> a few picks, the best first."""
        gids = MOODS.get(mood, (None, []))[1]
        where, args = ["m.hidden=0 AND rvis(m.id)", "m.n_sources>0"], []
        if kind in ("movie", "series"):
            where.append("m.type=?")
            args.append(kind)
        if gids:
            where.append(f"EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id AND g.genre IN ({','.join('?' * len(gids))}))")
            args += gids
        if kind != "series" and minutes:
            where.append("(m.runtime=0 OR m.runtime<=?)")
            args.append(int(minutes) + 10)
        k, ka = self.kids_sql(uid)
        if k:
            where.append(k)
            args += ka
        rows = self.db.q(f"SELECT m.* FROM movies m WHERE {' AND '.join(where)} ORDER BY m.rating*(0.6+RANDOM()%100/250.0) DESC LIMIT 30",
                         tuple(args))
        seen = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM sent_log WHERE user_id=?", (uid,))} | self.excluded(uid)
        return [r for r in rows if r["id"] not in seen][:3]

    def taste(self, uid: int, limit: int = 20) -> list:
        """taste_clusters: users whose genre mix is closest to yours -> what they received that you did not."""
        def vec(u):
            v: dict[int, float] = {}
            for r in self.db.q("SELECT g.genre, COUNT(*) c FROM sent_log l JOIN movie_genres g ON g.movie_id=l.movie_id "
                               "WHERE l.user_id=? GROUP BY g.genre", (u,)):
                v[r["genre"]] = float(r["c"])
            return v

        def cos(a, b):
            dot = sum(a[k] * b.get(k, 0) for k in a)
            na, nb = math.sqrt(sum(x * x for x in a.values())), math.sqrt(sum(x * x for x in b.values()))
            return dot / (na * nb) if na and nb else 0.0
        me = vec(uid)
        if not me:
            return []
        others = [r["user_id"] for r in self.db.q("SELECT DISTINCT user_id FROM sent_log WHERE user_id<>? LIMIT 300", (uid,))]
        sims = sorted(((cos(me, vec(o)), o) for o in others), reverse=True)[:10]
        mine = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM sent_log WHERE user_id=?", (uid,))} | self.excluded(uid)
        score: dict[int, float] = {}
        for s, o in sims:
            if s <= 0.2:
                continue
            for r in self.db.q("SELECT DISTINCT movie_id FROM sent_log WHERE user_id=?", (o,)):
                if r["movie_id"] not in mine:
                    score[r["movie_id"]] = score.get(r["movie_id"], 0) + s
        ids = [k for k, _ in sorted(score.items(), key=lambda x: -x[1])[:limit]]
        if not ids:
            return []
        rows = {r["id"]: r for r in self.db.q(f"SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND id IN ({','.join('?' * len(ids))})", tuple(ids))}
        return [rows[i] for i in ids if i in rows]

    def seasonal(self, today: date | None = None) -> tuple[str, list[int]] | None:
        d = today or date.today()
        for m, a, b, title, gids in SEASONS:
            if d.month == m and a <= d.day <= b:
                return title, gids
        return None

    # ------------------------------------------------------------ featured (the admin's row)
    def featured(self) -> list:
        return self.db.q("SELECT m.* FROM featured f JOIN movies m ON m.id=f.movie_id WHERE m.hidden=0 AND rvis(m.id) ORDER BY f.ord, f.ts DESC LIMIT 20")

    def set_featured(self, mid: int, on_: bool) -> bool:
        if on_:
            self.db.x("INSERT OR REPLACE INTO featured(movie_id,ord,ts) VALUES(?,0,?)", (mid, time.time()))
        else:
            self.db.x("DELETE FROM featured WHERE movie_id=?", (mid,))
        self.mv._home_hit = None
        return on_

    def is_featured(self, mid: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM featured WHERE movie_id=?", (mid,)))

    # ------------------------------------------------------------ the personal home rows
    def home_rows(self, uid: int) -> list[dict]:
        out = []
        cards = self.mv.cards
        ex = self.excluded(uid)
        clean = lambda rows: [r for r in rows if r["id"] not in ex]  # noqa: E731
        if on("continue_watching"):
            rows = clean(self.continue_rows(uid))
            if rows:
                out.append({"id": "continue", "title": "▶️ להמשיך מאיפה שעצרת", "kind": "personal", "items": cards(rows)})
        if on("follow_series"):
            rows = self.marked(uid, "follow")
            if rows:
                out.append({"id": "follow", "title": "🔔 סדרות שאני עוקב", "kind": "personal", "items": cards(rows)})
        if on("my_list"):
            rows = self.marked(uid, "list")
            if rows:
                out.append({"id": "mylist", "title": "❤️ הרשימה שלי", "kind": "personal", "items": cards(rows)})
        if on("taste_clusters"):
            rows = self.taste(uid)
            if len(rows) >= 3:
                out.append({"id": "taste", "title": "👥 מי שאוהב מה שאתה אוהב, קיבל גם", "kind": "personal", "items": cards(rows)})
        return out

    def global_rows(self) -> list[dict]:
        """Rows that are the same for everyone (cached with the home screen)."""
        out = []
        if on("featured_row"):
            rows = self.featured()
            if rows:
                out.append({"id": "featured", "title": "⭐ בחירת המערכת", "kind": "featured", "items": self.mv.cards(rows)})
        if on("seasonal_rows"):
            s = self.seasonal()
            if s:
                title, gids = s
                rows = self.db.q("SELECT DISTINCT m.* FROM movies m JOIN movie_genres g ON g.movie_id=m.id WHERE m.hidden=0 AND rvis(m.id) AND "
                                 f"g.genre IN ({','.join('?' * len(gids))}) ORDER BY m.rating DESC, m.added DESC LIMIT 20", tuple(gids))
                if len(rows) >= 4:
                    out.append({"id": "season", "title": title, "kind": "seasonal", "items": self.mv.cards(rows)})
        if on("most_sent_sort"):
            rows = self.db.q("SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND send_count>0 ORDER BY send_count DESC LIMIT 20")
            if len(rows) >= 4:
                out.append({"id": "popular", "title": "🔥 הכי מבוקשים", "kind": "popular", "items": self.mv.cards(rows)})
        if on("il_trending"):
            tr = self.trending_cached()
            if tr and tr.get("have"):
                rows = self.db.q(f"SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND id IN ({','.join('?' * len(tr['have']))})", tuple(tr["have"]))
                order = {i: n for n, i in enumerate(tr["have"])}
                rows = sorted(rows, key=lambda r: order.get(r["id"], 99))
                if rows:
                    out.append({"id": "trending", "title": "📈 חם השבוע בעולם", "kind": "trending", "items": self.mv.cards(rows)})
        return out

    # ------------------------------------------------------------ shared lists
    def new_list(self, uid: int, title: str) -> dict:
        if not on("shared_watchlist"):
            raise ValueError("התכונה כבויה כרגע")
        lid = secrets.token_urlsafe(6)
        self.db.x("INSERT INTO shared_lists(id,title,owner,ts) VALUES(?,?,?,?)", (lid, " ".join(title.split())[:40] or "רשימה משותפת", uid, time.time()))
        self.db.x("INSERT INTO shared_list_members(list_id,user_id) VALUES(?,?)", (lid, uid))
        return {"id": lid}

    def join_list(self, uid: int, lid: str) -> dict:
        if not self.db.one("SELECT 1 FROM shared_lists WHERE id=?", (lid,)):
            raise ValueError("הרשימה לא קיימת")
        self.db.x("INSERT OR IGNORE INTO shared_list_members(list_id,user_id) VALUES(?,?)", (lid, uid))
        return {"id": lid}

    def lists_of(self, uid: int) -> list[dict]:
        rows = self.db.q("SELECT l.*, (SELECT COUNT(*) FROM shared_list_items i WHERE i.list_id=l.id) n, "
                         "(SELECT COUNT(*) FROM shared_list_members x WHERE x.list_id=l.id) members FROM shared_lists l "
                         "JOIN shared_list_members mm ON mm.list_id=l.id WHERE mm.user_id=? ORDER BY l.ts DESC", (uid,))
        return [dict(r) for r in rows]

    def list_items(self, uid: int, lid: str) -> list:
        if not self.db.one("SELECT 1 FROM shared_list_members WHERE list_id=? AND user_id=?", (lid, uid)):
            raise ValueError("אין לך גישה לרשימה הזו")
        return self.db.q("SELECT m.* FROM shared_list_items i JOIN movies m ON m.id=i.movie_id WHERE i.list_id=? AND m.hidden=0 AND rvis(m.id) "
                         "ORDER BY i.ts DESC", (lid,))

    def list_toggle(self, uid: int, lid: str, mid: int, add: bool) -> None:
        if not self.db.one("SELECT 1 FROM shared_list_members WHERE list_id=? AND user_id=?", (lid, uid)):
            raise ValueError("אין לך גישה לרשימה הזו")
        if add:
            self.db.x("INSERT OR IGNORE INTO shared_list_items(list_id,movie_id,added_by,ts) VALUES(?,?,?,?)", (lid, mid, uid, time.time()))
        else:
            self.db.x("DELETE FROM shared_list_items WHERE list_id=? AND movie_id=?", (lid, mid))

    # ------------------------------------------------------------ quality picked for the user
    def best_source(self, sources: list[dict], pref: str = "") -> dict | None:
        """pick_quality_auto: the quality closest to the user's download preference (else the best)."""
        if not sources:
            return None
        rank = {"2160p": 5, "4K": 5, "1080p": 4, "720p": 3, "480p": 2, "360p": 1, "": 0}
        want = rank.get(pref, 4)
        return min(sources, key=lambda s: (abs(rank.get(s.get("quality", ""), 0) - want), -rank.get(s.get("quality", ""), 0)))

    # ------------------------------------------------------------ TMDB extras (cached per title)
    def extra_cached(self, mid: int) -> dict | None:
        r = self.db.one("SELECT data, fetched FROM movie_extra WHERE movie_id=?", (mid,))
        if not r:
            return None
        try:
            return {**json.loads(r["data"]), "_fetched": r["fetched"]}
        except ValueError:
            return None

    async def extra(self, mid: int, force: bool = False) -> dict | None:
        """One TMDB call per title (append_to_response), kept for 7 days."""
        want = any(on(k) for k in ("movie_synopsis", "inline_trailer", "similar_titles", "collections", "directors_page",
                                   "runtime_info", "age_rating", "watch_providers", "real_seasons", "missing_episodes"))
        if not want:
            return None
        cached = self.extra_cached(mid)
        if cached and not force and time.time() - cached["_fetched"] < EXTRA_TTL:
            return cached
        m = self.db.one("SELECT tmdb_id, type FROM movies WHERE id=?", (mid,))
        t = self.mv.tmdb()
        if not m or not m["tmdb_id"] or not t:
            return cached
        kind = "tv" if m["type"] == "series" else "movie"
        app = ["credits", "videos", "similar", "watch/providers", "external_ids",
               "content_ratings" if kind == "tv" else "release_dates"]
        try:
            res = await t.get(f"/{kind}/{m['tmdb_id']}", language="he-IL", append_to_response=",".join(app),
                              include_video_language="he,en,null")
        except Exception:  # noqa: BLE001 - offline / bad key: what we had
            return cached
        return self.store_extra(mid, res, kind)

    def store_extra(self, mid: int, res: dict, kind: str) -> dict:
        """2.39.0: the details answer of the enrichment (one call with append_to_response) fills this cache too, so
        posts and the title page have the cast / collection / age without another call."""
        data = self._digest(res, kind)
        self.db.x("INSERT OR REPLACE INTO movie_extra(movie_id,data,fetched) VALUES(?,?,?)",
                  (mid, json.dumps(data, ensure_ascii=False), time.time()), mark_dirty=False)
        self.db.x("UPDATE movies SET age=?, runtime=? WHERE id=?", (data["age"], data["runtime"], mid), mark_dirty=False)
        self.db.x("DELETE FROM movie_people WHERE movie_id=?", (mid,), mark_dirty=False)
        for p in data["people"]:
            self.db.x("INSERT OR IGNORE INTO movie_people(movie_id,person_id,name,role,ord) VALUES(?,?,?,?,?)",
                      (mid, p["id"], p["name"], p["role"], p["ord"]), mark_dirty=False)
        sx = getattr(getattr(self.mv, "hub", None), "seasons", None)
        if sx is not None and kind == "tv":                 # 2.43.0: the seasons as TMDB knows them now
            try:
                sx.refresh([mid])
            except Exception:  # noqa: BLE001
                log.exception("seasons %s", mid)
        return {**data, "_fetched": time.time()}

    @staticmethod
    def _digest(res: dict, kind: str) -> dict:
        cast = [{"id": c["id"], "name": c.get("name", ""), "role": "cast", "char": c.get("character", ""), "ord": i}
                for i, c in enumerate((res.get("credits") or {}).get("cast", [])[:12])]
        crew = [{"id": c["id"], "name": c.get("name", ""), "role": "director", "ord": 0}
                for c in (res.get("credits") or {}).get("crew", []) if c.get("job") == "Director"][:3]
        crew += [{"id": c["id"], "name": c.get("name", ""), "role": "creator", "ord": 0} for c in res.get("created_by", [])[:3]]
        vids = [v for v in (res.get("videos") or {}).get("results", []) if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser")]
        vids.sort(key=lambda v: (v.get("type") != "Trailer", v.get("iso_639_1") not in ("he", None)))
        age = -1
        if kind == "movie":
            for c in (res.get("release_dates") or {}).get("results", []):
                if c.get("iso_3166_1") in ("IL", "US"):
                    for d in c.get("release_dates", []):
                        a = CERT_AGE.get((d.get("certification") or "").strip())
                        if a is not None:
                            age = a if c["iso_3166_1"] == "IL" or age < 0 else age
        else:
            for c in (res.get("content_ratings") or {}).get("results", []):
                if c.get("iso_3166_1") in ("IL", "US"):
                    a = CERT_AGE.get((c.get("rating") or "").strip())
                    if a is not None:
                        age = a if c["iso_3166_1"] == "IL" or age < 0 else age
        prov = ((res.get("watch/providers") or {}).get("results") or {}).get("IL") or {}
        providers = sorted({p.get("provider_name", "") for k in ("flatrate", "free", "ads") for p in prov.get(k, [])} - {""})
        runtime = res.get("runtime") or ((res.get("episode_run_time") or [0])[0] if kind == "tv" else 0) or 0
        seasons = [{"n": s.get("season_number"), "episodes": s.get("episode_count") or 0, "name": s.get("name", "")}
                   for s in res.get("seasons", []) if (s.get("season_number") or 0) > 0]
        coll = res.get("belongs_to_collection") or None
        return {"cast": cast, "crew": crew, "people": cast + crew,
                "trailer": vids[0]["key"] if vids else "", "similar": [s["id"] for s in (res.get("similar") or {}).get("results", [])[:20]],
                "collection": {"id": coll["id"], "name": coll.get("name", "")} if coll else None, "age": age,
                "runtime": int(runtime or 0), "providers": providers, "seasons": seasons,
                "imdb": (res.get("external_ids") or {}).get("imdb_id") or "", "tagline": res.get("tagline", ""),
                # 2.43.0 series_complete: the last episode that was on the air (a season being shown is not "missing")
                "last_aired": ({"s": int((res.get("last_episode_to_air") or {}).get("season_number") or 0),
                                "e": int((res.get("last_episode_to_air") or {}).get("episode_number") or 0)}
                               if kind == "tv" else None),
                "status": res.get("status") or ""}

    async def collection(self, cid: int) -> list:
        t = self.mv.tmdb()
        if not t or not on("collections"):
            return []
        try:
            res = await t.get(f"/collection/{cid}", language="he-IL")
        except Exception:  # noqa: BLE001
            return []
        ids = [p["id"] for p in res.get("parts", [])]
        if not ids:
            return []
        rows = self.db.q(f"SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND type='movie' AND tmdb_id IN ({','.join('?' * len(ids))}) "
                         "ORDER BY year", tuple(ids))
        return rows

    def similar_rows(self, data: dict, mid: int) -> list:
        ids = data.get("similar") or []
        if not ids or not on("similar_titles"):
            return []
        kind = self.db.one("SELECT type FROM movies WHERE id=?", (mid,))["type"]
        return self.db.q(f"SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND type=? AND id<>? AND tmdb_id IN ({','.join('?' * len(ids))}) LIMIT 12",
                         (kind, mid, *ids))

    def person(self, pid: int) -> dict:
        rows = self.db.q("SELECT DISTINCT m.*, p.name pname, p.role prole FROM movie_people p JOIN movies m ON m.id=p.movie_id "
                         "WHERE p.person_id=? AND m.hidden=0 AND rvis(m.id) ORDER BY m.year DESC", (pid,))
        name = rows[0]["pname"] if rows else ""
        return {"id": pid, "name": name, "items": self.mv.cards(rows)}

    def missing(self, mid: int, data: dict) -> list[dict]:
        """missing_episodes / real_seasons: per season, what TMDB has and which episode numbers are not in the catalog."""
        have: dict[int, set] = {}
        for r in self.db.q("SELECT season, episode FROM movie_sources WHERE movie_id=? AND episode>0", (mid,)):
            have.setdefault(r["season"], set()).add(r["episode"])
        out = []
        for s in data.get("seasons") or []:
            n, total = s["n"], s["episodes"]
            miss = [e for e in range(1, total + 1) if e not in have.get(n, set())] if on("missing_episodes") else []
            out.append({"season": n, "episodes": total, "have": len(have.get(n, set())), "missing": miss[:60]})
        return out

    async def trending(self) -> dict:
        t = self.mv.tmdb()
        if not t or not on("il_trending"):
            return {}
        try:
            res = await t.get("/trending/all/week", language="he-IL")
        except Exception:  # noqa: BLE001
            return self.trending_cached() or {}
        have, missing = [], []
        for x in res.get("results", [])[:40]:
            kind = "series" if x.get("media_type") == "tv" else "movie"
            r = self.db.one("SELECT id FROM movies WHERE tmdb_id=? AND type=? AND hidden=0 AND rvis(id)", (x.get("id"), kind))
            if r:
                have.append(r["id"])
            else:
                missing.append({"title": x.get("title") or x.get("name") or "", "year": (x.get("release_date") or x.get("first_air_date") or "")[:4],
                                "type": kind})
        out = {"have": have, "missing": missing[:20], "ts": time.time()}
        self.db.meta_set("trending", json.dumps(out, ensure_ascii=False))
        return out

    def trending_cached(self) -> dict | None:
        try:
            return json.loads(self.db.meta_get("trending", "") or "null")
        except ValueError:
            return None


def browse_where(uid: int | None, personal: Personal, year_from: int = 0, year_to: int = 0, min_rating: float = 0) -> tuple[list[str], list]:
    """Extra filters of /api/movies/browse (year_filter, rating_filter, kids_mode)."""
    where, args = [], []
    if year_from and on("year_filter"):
        where.append("m.year>=?")
        args.append(int(year_from))
    if year_to and on("year_filter"):
        where.append("m.year<=?")
        args.append(int(year_to))
    if min_rating and on("rating_filter"):
        where.append("m.rating>=?")
        args.append(float(min_rating))
    if uid:
        k, ka = personal.kids_sql(uid)
        if k:
            where.append(k)
            args += list(ka)
    return where, args


def ascii_title(s: str) -> str:
    return re.sub(r"[^\w\s-]", "", s or "").strip()[:60]


def seeded(day: int) -> random.Random:
    return random.Random(day)
