"""Wave 6, part C (2.15.0): search and discovery. Each idea is behind its own switch.

he_fuzzy_search      ה/א, ו/וו, י/יי, niqqud, geresh and final letters do not matter; a typo of one letter is forgiven
partial_word_search  "בטמ" finds באטמן: every word may be the start of a word, also without the vowel letters (אהויע)
translit_search      "אוונג'רס" finds Avengers: a shared consonant skeleton of Hebrew and Latin letters (+ the AI for new cases)
search_by_actor      a person's name finds their titles (movie_people, from TMDB)
search_by_plot       a free description ("סרט על רובוט שמתאהב") is matched against the TMDB synopsis
search_ranking       exact names first, then BM25 with a small weight for popular and well rated titles
did_you_mean         no results: the closest name (difflib, Levenshtein-like)
search_autocomplete  suggestions while typing
grouped_results      movies, series, songs, artists and people in separate groups
saved_search / search_alert / search_in_my_list / combo_filters / search_history_clear (server parts)
"""
from __future__ import annotations

import difflib
import json
import re
import threading
import time
import unicodedata

from .. import features

on = features.on

NIQQUD = re.compile(r"[֑-ׇ]")
FINALS = str.maketrans("ךםןףץ", "כמנפצ")
MATRES = set("אהויע")
WORD = re.compile(r"[\w']+", re.UNICODE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_searches(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, q TEXT NOT NULL,
  filters TEXT NOT NULL DEFAULT '{}', title TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS search_alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, q TEXT NOT NULL, ts REAL NOT NULL,
  done INTEGER NOT NULL DEFAULT 0, UNIQUE(user_id, q));
CREATE TABLE IF NOT EXISTS translit_cache(q TEXT PRIMARY KEY, answer TEXT NOT NULL, ts REAL NOT NULL);
"""


# ------------------------------------------------------------------ normalizing
def norm(s: str) -> str:
    """lower case, no niqqud / geresh / quotes, final letters as regular letters, doubled ו and י as one."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = NIQQUD.sub("", s).translate(FINALS)
    s = re.sub(r"[\"'׳״`’‘]", "", s)
    s = s.replace("וו", "ו").replace("יי", "י")
    return " ".join(re.findall(r"\w+", s))


def loose_word(w: str) -> str:
    """the word without the vowel letters (keeps the first letter, and keeps something for a word of vowels only)."""
    if not re.search(r"[א-ת]", w):
        return w
    out = w[0] + "".join(c for c in w[1:] if c not in MATRES)
    return out or w


def loose(s: str) -> list[str]:
    return [loose_word(w) for w in norm(s).split()]


HEB_SK = {"ב": "B", "ג": "G", "ד": "D", "ז": "S", "ח": "K", "ט": "T", "כ": "K", "ל": "L", "מ": "M", "נ": "N", "ס": "S",
          "פ": "P", "צ": "S", "ק": "K", "ר": "R", "ש": "S", "ת": "T"}
LAT_PAIRS = [("sch", "S"), ("ch", "C"), ("kh", "K"), ("ph", "P"), ("th", "T"), ("sh", "S"), ("tz", "S"), ("ts", "S"),
             ("ck", "K"), ("qu", "KB"), ("x", "KS")]
LAT_SK = {"b": "B", "v": "B", "w": "B", "g": "G", "j": "G", "d": "D", "z": "S", "s": "S", "k": "K", "q": "K", "t": "T",
          "l": "L", "m": "M", "n": "N", "p": "P", "f": "P", "r": "R"}


def skeleton_word(w: str) -> str:
    """the consonants as sound classes, the same for Hebrew and Latin letters ("אוונגרס" and "avengers" -> BNGRS)."""
    w = unicodedata.normalize("NFKC", w).lower()
    w = NIQQUD.sub("", w).translate(FINALS)
    if re.search(r"[א-ת]", w):
        w = w.replace("צ'", "C").replace("צ׳", "C").replace("ג'", "G").replace("ג׳", "G").replace("ז'", "S").replace("ז׳", "S")
        w = re.sub(r"[\"'׳״`]", "", w).replace("וו", "B")
        out = []
        for c in w:
            if c in ("B", "C", "G", "S"):
                out.append(c)
            elif c in HEB_SK:
                out.append(HEB_SK[c])
        return re.sub(r"(.)\1+", r"\1", "".join(out))
    w = re.sub(r"[^a-z]", "", w)
    for x, y in LAT_PAIRS:
        w = w.replace(x, y)
    w = re.sub(r"c(?=[eiy])", "S", w).replace("c", "K")
    out = "".join(ch if ch.isupper() else LAT_SK.get(ch, "") for ch in w)
    return re.sub(r"(.)\1+", r"\1", out)


def skeleton(s: str) -> str:
    return " ".join(x for x in (skeleton_word(w) for w in re.findall(r"[\w'׳]+", s or "")) if x)


def close(a: str, b: str, cut: float = 0.8) -> bool:
    return len(a) >= 4 and len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= cut


# ------------------------------------------------------------------ the index (in memory, rebuilt when the catalog changes)
class SearchX:
    def __init__(self, movies):
        self.mv = movies
        self.db = movies.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._idx: list[dict] = []
        self._sig = None
        self._lock = threading.Lock()

    def _signature(self):
        r = self.db.one("SELECT COUNT(*) c, MAX(added) a, MAX(enriched_at) e, SUM(hidden) h FROM movies")
        return (r["c"], r["a"], r["e"], r["h"])

    def index(self) -> list[dict]:
        sig = self._signature()
        with self._lock:
            if sig == self._sig:
                return self._idx
            rows = self.db.q("SELECT id, type, title, title_en, orig_title, overview, rating, send_count FROM movies WHERE hidden=0 AND rvis(id)")
            keys: dict[int, list[str]] = {}
            try:
                for k in self.db.q("SELECT movie_id, name FROM movie_keys"):
                    keys.setdefault(k["movie_id"], []).append(k["name"])
            except Exception:  # noqa: BLE001 - an older database without the table
                pass
            idx = []
            for r in rows:
                names = [n for n in {r["title"], r["title_en"] or "", r["orig_title"] or "", *keys.get(r["id"], [])} if n]
                nn = [norm(n) for n in names]
                idx.append({"id": r["id"], "title": r["title"], "type": r["type"], "names": nn,
                            "words": {w for n in nn for w in n.split()},
                            "loose": {w for n in names for w in loose(n)},
                            "sk": [skeleton(n) for n in names],
                            "plot": norm(r["overview"] or ""), "pop": (r["send_count"] or 0), "rating": r["rating"] or 0})
            self._idx, self._sig = idx, sig
            return idx

    # -------------------------------------------------------------- matching beyond the full-text index
    def match(self, q: str, limit: int = 30, exclude: set | None = None) -> list[int]:
        exclude = exclude or set()
        qn = norm(q)
        if not qn:
            return []
        qw, ql = qn.split(), loose(q)
        qs = skeleton(q)
        scores: dict[int, float] = {}
        for it in self.index():
            if it["id"] in exclude:
                continue
            s = 0.0
            if on("he_fuzzy_search"):
                if any(qn in n for n in it["names"]):
                    s = max(s, 3)
                elif all(any(w == x or w in x or close(w, x) for x in it["words"]) for w in qw):
                    s = max(s, 2)
            if on("partial_word_search") and all(any(x.startswith(w) for x in it["loose"]) for w in ql if w):
                s = max(s, 2.5)
            if on("translit_search") and qs and len(qs.replace(" ", "")) >= 3:
                if any(k == qs for k in it["sk"]):
                    s = max(s, 2.8)
                elif any(k.startswith(qs) for k in it["sk"] if k):
                    s = max(s, 1.8)
            if s:
                scores[it["id"]] = s + min(it["pop"], 100) / 1000 + it["rating"] / 100
        if on("search_by_actor"):
            for pid in self.people_ids(q):
                for r in self.db.q("SELECT movie_id FROM movie_people WHERE person_id=?", (pid,)):
                    if r["movie_id"] not in exclude:
                        scores[r["movie_id"]] = max(scores.get(r["movie_id"], 0), 1.5)
        if on("search_by_plot") and len(qw) >= 3:
            content = [w for w in qw if len(w) >= 3]
            for it in self.index():
                if it["id"] in exclude or not it["plot"] or not content:
                    continue
                hit = sum(1 for w in content if w in it["plot"])
                if hit >= max(2, int(len(content) * 0.6 + 0.5)):
                    scores[it["id"]] = max(scores.get(it["id"], 0), 1 + hit / len(content))
        ids = sorted(scores, key=lambda i: -scores[i])
        live = {r["id"] for r in self.db.q(f"SELECT id FROM movies WHERE hidden=0 AND rvis(id) AND id IN ({','.join('?' * len(ids))})", tuple(ids))} if ids else set()
        return [i for i in ids if i in live][:limit]

    def people(self, q: str, limit: int = 6) -> list[dict]:
        qn = norm(q)
        if len(qn) < 3:
            return []
        rows = self.db.q("SELECT person_id, name, COUNT(*) c FROM movie_people GROUP BY person_id")
        out = [{"id": r["person_id"], "name": r["name"], "count": r["c"]} for r in rows
               if qn in norm(r["name"]) or (len(qn) >= 5 and close(qn, norm(r["name"]), 0.82))]
        return sorted(out, key=lambda p: -p["count"])[:limit]

    def people_ids(self, q: str) -> list[int]:
        return [p["id"] for p in self.people(q)]

    def did_you_mean(self, q: str) -> str:
        qn = norm(q)
        if len(qn) < 3:
            return ""
        best, score = "", 0.0
        for it in self.index():
            for n in it["names"]:
                r = difflib.SequenceMatcher(None, qn, n).ratio()
                if r > score:
                    best, score = it["title"], r
        return best if score >= 0.6 and norm(best) != qn else ""

    def suggest(self, q: str, limit: int = 8) -> list[dict]:
        qn = norm(q)
        if not qn:
            return []
        out, seen = [], set()
        for it in sorted(self.index(), key=lambda x: (-x["pop"], -x["rating"])):
            if any(n.startswith(qn) or f" {qn}" in n for n in it["names"]) or (on("partial_word_search") and
                                                                                all(any(x.startswith(w) for x in it["loose"]) for w in loose(q))):
                if it["title"] not in seen:
                    seen.add(it["title"])
                    out.append({"id": it["id"], "title": it["title"], "type": it["type"]})
            if len(out) >= limit:
                break
        return out

    # -------------------------------------------------------------- the AI for transliterations it has not seen
    async def ai_translit(self, router, q: str) -> str:
        if not on("translit_search") or router is None or not re.search(r"[א-ת]", q):
            return ""
        qn = norm(q)
        r = self.db.one("SELECT answer FROM translit_cache WHERE q=?", (qn,))
        if r:
            return r["answer"]
        try:
            res = await router.chat([{"role": "user", "content": q}], max_tokens=40, timeout=10, task="fast",
                                    system="The user typed the name of a movie or TV series in Hebrew letters. Reply with the original "
                                           "English title only (no quotes, no year). If you do not know it, reply with a single dash.")
            ans = (res.text or "").strip().strip('"').splitlines()[0][:80] if res and res.text else ""
        except Exception:  # noqa: BLE001 - no AI: just no extra guess
            return ""
        ans = "" if ans in ("-", "—") else ans
        self.db.x("INSERT OR REPLACE INTO translit_cache(q,answer,ts) VALUES(?,?,?)", (qn, ans, time.time()), mark_dirty=False)
        return ans

    # -------------------------------------------------------------- saved searches and alerts
    def save(self, uid: int, q: str, filters: dict, title: str = "") -> int:
        if not on("saved_search"):
            raise ValueError("התכונה כבויה כרגע")
        q = " ".join(str(q).split())[:100]
        f = {k: v for k, v in (filters or {}).items() if k in ("genre", "year_from", "year_to", "min_rating", "lang", "type", "mylist") and v not in ("", 0, None)}
        if not q and not f:
            raise ValueError("אין מה לשמור")
        if self.db.one("SELECT COUNT(*) c FROM saved_searches WHERE user_id=?", (uid,))["c"] >= 20:
            raise ValueError("אפשר לשמור עד 20 חיפושים")
        return self.db.x("INSERT INTO saved_searches(user_id,q,filters,title,ts) VALUES(?,?,?,?,?)",
                         (uid, q, json.dumps(f), (" ".join(str(title).split()) or q or "חיפוש")[:60], time.time()))

    def saved(self, uid: int) -> list[dict]:
        return [{"id": r["id"], "q": r["q"], "filters": json.loads(r["filters"]), "title": r["title"]}
                for r in self.db.q("SELECT * FROM saved_searches WHERE user_id=? ORDER BY ts DESC", (uid,))]

    def unsave(self, uid: int, sid: int) -> None:
        self.db.x("DELETE FROM saved_searches WHERE id=? AND user_id=?", (sid, uid))

    def alert(self, uid: int, q: str) -> int:
        if not on("search_alert"):
            raise ValueError("התכונה כבויה כרגע")
        q = " ".join(str(q).split())[:100]
        if len(q) < 2:
            raise ValueError("כתבו מה לחפש")
        if self.db.one("SELECT COUNT(*) c FROM search_alerts WHERE user_id=? AND done=0", (uid,))["c"] >= 30:
            raise ValueError("יש לך כבר 30 התראות פתוחות")
        self.db.x("INSERT OR IGNORE INTO search_alerts(user_id,q,ts) VALUES(?,?,?)", (uid, q, time.time()))
        return 1

    def alerts_after_build(self) -> list[tuple[int, str]]:
        """-> [(user_id, message)] for searches that now find something."""
        if not on("search_alert"):
            return []
        out = []
        for a in self.db.q("SELECT * FROM search_alerts WHERE done=0"):
            found = self.mv.search(a["q"], 1)
            if found:
                self.db.x("UPDATE search_alerts SET done=1 WHERE id=?", (a["id"],))
                out.append((a["user_id"], f"🔔 מה שחיפשת נכנס לקטלוג: {found[0]['title']}\n/start mv_{found[0]['id']}"))
        return out

    # -------------------------------------------------------------- grouped results (movies, series, songs, artists, people)
    def grouped(self, q: str, uid: int | None = None) -> dict:
        res = self.mv.browse(q=q, limit=24)["items"] if q.strip() else []
        ids = {c["id"] for c in res}
        more = self.match(q, 12, ids)
        if more:
            rows = {r["id"]: r for r in self.db.q(f"SELECT * FROM movies WHERE id IN ({','.join('?' * len(more))})", tuple(more))}
            res += self.mv.cards([rows[i] for i in more if i in rows])
        qn = f"%{q.strip()}%"
        songs = [dict(r) for r in self.db.q("SELECT id, title, artist, cover FROM music_tracks WHERE title LIKE ? OR artist LIKE ? "
                                            "ORDER BY plays DESC LIMIT 12", (qn, qn))] if self._has("music_tracks") else []
        artists = [r["artist"] for r in self.db.q("SELECT artist, COUNT(*) c FROM music_tracks WHERE artist LIKE ? GROUP BY artist "
                                                  "ORDER BY c DESC LIMIT 8", (qn,))] if self._has("music_tracks") else []
        return {"movies": [c for c in res if c["type"] != "series"][:12], "series": [c for c in res if c["type"] == "series"][:12],
                "songs": songs, "artists": artists, "people": self.people(q) if on("search_by_actor") else []}

    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)))


def extra_where(uid: int | None, lang: str = "", mylist: bool = False, person: int = 0) -> tuple[list[str], list]:
    """combo_filters (language), search_in_my_list, search_by_actor (one person)."""
    where, args = [], []
    if lang in ("dub", "sub", "hard") and on("combo_filters"):
        where.append("(',' || m.flags || ',') LIKE ?")
        args.append(f"%,{lang},%")
    if mylist and uid and on("search_in_my_list"):
        where.append("m.id IN (SELECT movie_id FROM user_marks WHERE user_id=? AND kind='list')")
        args.append(uid)
    if person and on("search_by_actor"):
        where.append("m.id IN (SELECT movie_id FROM movie_people WHERE person_id=?)")
        args.append(int(person))
    return where, args
