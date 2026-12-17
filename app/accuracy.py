"""movie_accuracy (2.32.0): is this file a movie or an episode? A score of 0-100 with reasons, for every file, before
it enters the catalog. Nothing is downloaded: only the text and the file's details are read.

Signals (each one has a rule in "🛡 כללי סינון": reject / to the review queue / ignore; the default: review):
  imdb_mismatch  an IMDb id in the caption that is not the title TMDB found
  length_far     far from the length of a movie or an episode            (protected: never a rejection by itself)
  low_res        a low resolution                                          (protected)
  portrait       a vertical video                                          (protected)
  recording      the name of a recording (Screen_Recording, RPReplay, VID_2024…, WhatsApp Video, IMG_, a date only)
  not_movie      a word of the "not a movie" dictionary (recap, interview, trailer, behind the scenes…)
  tiny_size      a very small file                                         (protected)
  no_name        no name that can be read
Context makes it better: the poster and caption sent just before the file by the same sender, the album the file is
in, the message it answered; and how each group writes its captions (a learned template, e.g. "name | year | genre").

The decision:  80+ -> the catalog.  50-79 -> the review queue (the admin approves, refuses, or picks the right title).
Below 50 -> refused, with the reason in the scan report. A refusal is never caused by length, resolution, shape or size
alone: those go to the review queue unless the admin chose "reject" for them (iron rule 5).
The admin's decisions teach: a later file of the same group with the same signals gets the same decision.
"""
from __future__ import annotations

import json
import logging
import re
import time

from . import features

log = logging.getLogger("accuracy")

KEY = "movie_accuracy"
RULES_KEY = "filter_rules"
NOT_MOVIE = re.compile(
    r"(?<![\w])(תקציר|מאחורי הקלעים|ראיון|ראיונות|ביקורת|בלופרים|פרומו|קליפ|שידור חי|משחק מלא|מחזור|סצנה|סצינה|פתיח|טריילר|"
    r"highlights?|recap|making[ ._-]?of|interviews?|reviews?|promo|teaser|trailer|bloopers|behind[ ._-]the[ ._-]scenes|"
    r"live[ ._-]stream|full[ ._-]match)(?![\w])", re.I)
RECORDING = re.compile(                         # the start of names that recording apps give
    r"^(screen[ _-]?record|screenrecord|rpreplay|whatsapp[ _-]video|xrecorder|az[ _-]?recorder|img[_-]\d|vid[_-]?\d{6}|"
    r"vid[_-]20\d\d|video[_-]\d{6}|pxl[_-]\d|signal-\d{4}|record_\d)", re.I)
DATE_ONLY = re.compile(r"^\d{4}[-_.]?\d\d[-_.]?\d\d([ _-]?\d{2}[-_.:]?\d{2}([-_.:]?\d{2})?)?$|^\d{8}[_-]\d{6}$")
IMDB = re.compile(r"\b(tt\d{7,9})\b")
SIGNALS = {
    "imdb_mismatch": ("מזהה IMDb שלא תואם להתאמה ב-TMDB", 25, False),
    "length_far": ("אורך רחוק מאורך של סרט או פרק", 25, True),
    "low_res": ("רזולוציה נמוכה", 15, True),
    "portrait": ("סרטון לאורך המסך", 35, True),
    "recording": ("שם של הקלטה", 55, False),
    "not_movie": ("מילה ממילון \"לא סרט\"", 55, False),
    "tiny_size": ("גודל קטן מאוד", 25, True),
    "no_name": ("אין שם שאפשר לפענח", 60, False),
}
ACTIONS = {"reject": "פסול", "review": "לתור בדיקה", "ignore": "התעלם"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS review_queue(       -- 2.32.0: files that wait for the admin's decision
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'movie',         -- movie | song
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  doc_id INTEGER NOT NULL DEFAULT 0,
  name TEXT NOT NULL DEFAULT '',
  caption TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  duration INTEGER NOT NULL DEFAULT 0,
  score INTEGER NOT NULL DEFAULT 0,
  reasons TEXT NOT NULL DEFAULT '[]',
  guess TEXT NOT NULL DEFAULT '',             -- the title the bot read (or the song "artist - title")
  status TEXT NOT NULL DEFAULT 'pending',     -- pending | approved | rejected
  title TEXT NOT NULL DEFAULT '',             -- the admin's own title, when he picked one
  movie_id INTEGER NOT NULL DEFAULT 0,
  by_uid INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  decided REAL NOT NULL DEFAULT 0,
  UNIQUE(kind, chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_review_status ON review_queue(status, kind);
CREATE TABLE IF NOT EXISTS review_learned(     -- what the admin decided for a group + set of signals
  chat_id INTEGER NOT NULL,
  sig TEXT NOT NULL,
  decision TEXT NOT NULL,
  n INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(chat_id, sig)
);
"""


def protected(code: str) -> bool:
    return SIGNALS[code][2]


class Accuracy:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(movies)")}
            if "imdb_id" not in have:
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN imdb_id TEXT NOT NULL DEFAULT ''")
            self.db.conn.commit()
        self._rules: tuple[float, dict] | None = None
        self.stats: dict = {}

    @staticmethod
    def enabled() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ rules and limits
    def rules(self) -> dict[str, str]:
        if self._rules and time.time() - self._rules[0] < 10:
            return self._rules[1]
        try:
            raw = json.loads(self.db.meta_get("filter_rules", "{}") or "{}")
        except ValueError:
            raw = {}
        out = {k: (raw.get(k) if raw.get(k) in ACTIONS else "review") for k in SIGNALS}
        self._rules = (time.time(), out)
        return out

    def set_rule(self, code: str, action: str) -> dict:
        if code not in SIGNALS or action not in ACTIONS:
            raise ValueError("כלל לא מוכר")
        r = dict(self.rules())
        r[code] = action
        self.db.meta_set("filter_rules", json.dumps(r))
        self._rules = None
        return self.rules()

    def limits(self) -> tuple[int, int]:
        hi = int(features.cfg(KEY, "accept", 80) or 80)
        lo = int(features.cfg(KEY, "reject", 50) or 50)
        return max(lo, hi), min(lo, hi)

    # ------------------------------------------------------------------ the signals
    def context(self, cur, r) -> str:
        """Text around the file: a caption / poster just before it from the same sender, its album, the message it
        answered. (Only when the file itself has no caption.)"""
        bits = []
        chat, mid = r["chat_id"], r["msg_id"]
        keys = r.keys()
        if "grouped_id" in keys and r["grouped_id"]:
            for x in cur.execute("SELECT text FROM tg_messages WHERE chat_id=? AND grouped_id=? AND text!='' LIMIT 5",
                                 (chat, r["grouped_id"])).fetchall():
                bits.append(x[0])
        rep = r["reply_to"] if "reply_to" in keys else None
        if rep:
            x = cur.execute("SELECT text FROM tg_messages WHERE chat_id=? AND msg_id=?", (chat, rep)).fetchone()
            if x and x[0]:
                bits.append(x[0])
        if not bits and r["sender_id"]:
            for x in cur.execute("SELECT text, kind FROM tg_messages WHERE chat_id=? AND msg_id<? AND msg_id>=? AND sender_id=? "
                                 "ORDER BY msg_id DESC LIMIT 3", (chat, mid, mid - 3, r["sender_id"])).fetchall():
                if x[1] in ("photo", "text") and x[0]:
                    bits.append(x[0])
                    break
        return "\n".join(b for b in bits if b)[:1500]

    def signals(self, r, p: dict | None, caption: str) -> list[str]:
        name = r["file_name"] or ""
        keys = r.keys()
        out = []
        base = re.sub(r"\.\w{2,4}$", "", name.strip())
        if RECORDING.match(base) or DATE_ONLY.match(base):
            out.append("recording")
        if NOT_MOVIE.search(name) or NOT_MOVIE.search(caption or ""):
            out.append("not_movie")
        if not p:
            out.append("no_name")
        dur = int(r["duration"] or 0)
        if dur:
            series = bool(p and (p.get("type") == "series" or p.get("episode")))
            if (series and dur < 8 * 60) or (not series and dur < 40 * 60) or dur > 6 * 3600:
                out.append("length_far")
        w = int(r["width"]) if "width" in keys and r["width"] else 0
        h = int(r["height"]) if "height" in keys and r["height"] else 0
        if w and h:
            if h > w:
                out.append("portrait")
            if min(w, h) < 400:
                out.append("low_res")
        elif p and p.get("quality") in ("360p", "240p", "144p"):
            out.append("low_res")
        size = int(r["size"] or 0)
        if size and size < int(features.cfg(KEY, "tiny_mb", 20) or 20) * 2**20:
            out.append("tiny_size")
        return out

    def score(self, codes: list[str], p: dict | None, caption: str, rules: dict) -> int:
        s = 85
        for c in codes:
            if rules.get(c) != "ignore":
                s -= SIGNALS[c][1]
        if p:
            if p.get("year"):
                s += 5
            if p.get("quality"):
                s += 5
        if IMDB.search(caption or ""):
            s += 10
        return max(0, min(100, s))

    @staticmethod
    def sig(codes: list[str]) -> str:
        return ",".join(sorted(codes))

    def decide(self, r, p: dict | None, caption: str) -> tuple[str, int, list[str]]:
        """-> ("accept" | "review" | "reject", score, signal codes)."""
        rules = self.rules()
        codes = self.signals(r, p, caption)
        live = [c for c in codes if rules.get(c) != "ignore"]
        sc = self.score(codes, p, caption, rules)
        learned = self.db.one("SELECT decision FROM review_learned WHERE chat_id=? AND sig=?", (r["chat_id"], self.sig(live))) if live else None
        if learned:
            return ("accept" if learned["decision"] == "approved" else "reject"), sc, live
        if any(rules.get(c) == "reject" for c in live):
            return "reject", sc, live
        hi, lo = self.limits()
        if sc >= hi:
            return "accept", sc, live
        if sc < lo and any(not protected(c) for c in live):
            return "reject", sc, live
        if not p:                                    # nothing to put in the catalog: never a title, at most a refusal
            return "reject", sc, live
        return "review", sc, live

    # ------------------------------------------------------------------ the queue
    def enqueue(self, cur, kind: str, r, caption: str, sc: int, codes: list[str], guess: str) -> None:
        cur.execute("INSERT OR IGNORE INTO review_queue(kind,chat_id,msg_id,doc_id,name,caption,size,duration,score,reasons,"
                    "guess,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (kind, r["chat_id"], r["msg_id"], int(r["doc_id"]) if "doc_id" in r.keys() and r["doc_id"] else 0,
                     (r["file_name"] or "")[:300], (caption or "")[:1500], int(r["size"] or 0), int(r["duration"] or 0),
                     sc, json.dumps(codes), guess[:200], time.time()))

    def decided(self, cur, kind: str, chat_id: int, msg_id: int):
        return cur.execute("SELECT status, title, movie_id FROM review_queue WHERE kind=? AND chat_id=? AND msg_id=?",
                           (kind, chat_id, msg_id)).fetchone()

    def pending(self, kind: str = "movie", limit: int = 20, offset: int = 0) -> list[dict]:
        kinds = ("movie", "rename") if kind == "movie" else (kind,)
        rows = self.db.q(f"SELECT * FROM review_queue WHERE status='pending' AND kind IN ({','.join('?' * len(kinds))}) "
                         "ORDER BY kind='rename' DESC, score DESC, id LIMIT ? OFFSET ?", (*kinds, limit, offset))
        titles = {g["chat_id"]: g["title"] for g in self.db.q("SELECT chat_id, title FROM tg_groups")}
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = [{"code": c, "he": SIGNALS.get(c, (c,))[0]} for c in json.loads(r["reasons"] or "[]")]
            if r["kind"] == "rename":
                d["name"] = f"שם נוכחי: {r['name']}"
            d["group"] = titles.get(r["chat_id"], "")
            out.append(d)
        return out

    def counts(self) -> dict:
        out = {r["kind"]: r["n"] for r in self.db.q("SELECT kind, COUNT(*) n FROM review_queue WHERE status='pending' GROUP BY kind")}
        if out.get("rename"):
            out["movie"] = out.get("movie", 0) + out.pop("rename")
        return out

    def decide_item(self, rid: int, by: int, approve: bool, title: str = "", movie_id: int = 0) -> dict:
        r = self.db.one("SELECT * FROM review_queue WHERE id=?", (rid,))
        if not r:
            raise ValueError("הפריט לא נמצא")
        if r["status"] != "pending":
            return {"already": True, "status": r["status"]}
        st = "approved" if approve else "rejected"
        self.db.x("UPDATE review_queue SET status=?, title=?, movie_id=?, by_uid=?, decided=? WHERE id=?",
                  (st, (title or "")[:200], int(movie_id or (r["movie_id"] if r["kind"] == "rename" else 0) or 0), by,
                   time.time(), rid))
        codes = json.loads(r["reasons"] or "[]")
        if codes and by and not title and not movie_id and r["kind"] != "rename":   # teach: same group + signals -> same
            self.db.x("INSERT INTO review_learned(chat_id,sig,decision) VALUES(?,?,?) ON CONFLICT(chat_id,sig) DO UPDATE SET "
                      "decision=excluded.decision, n=n+1", (r["chat_id"], self.sig(codes), st))
        return {"status": st, "kind": r["kind"], "chat_id": r["chat_id"], "msg_id": r["msg_id"]}

    async def apply(self, rid: int, by: int, approve: bool, title: str = "", movie_id: int = 0) -> dict:
        """The admin's decision, and the catalog (or the music library) right away."""
        res = self.decide_item(rid, by, approve, title, movie_id)
        if res.get("already") or not approve:
            return res
        if res["kind"] == "rename":                         # 2.33.0: a user's "✏️ שינוי שם", approved
            r = self.db.one("SELECT movie_id, guess, title FROM review_queue WHERE id=?", (rid,))
            st = getattr(self.hub, "streamer", None)
            if r and st is not None:
                st.rename(by, r["movie_id"], title or r["guess"])
        elif res["kind"] == "movie":
            await self.hub.movies.build_async(full=True)
        else:
            ma = getattr(self.hub.music, "acc", None)
            if ma is not None:
                await ma.approved(rid)
        return res

    # ------------------------------------------------------------------ AI on the middle ones only
    async def ai_pass(self, limit: int = 20) -> int:
        """movie_ai_middle: files in the middle (50-79) are asked once to the AI router, cheaply. A clear answer
        decides; anything else stays for the admin."""
        if not features.on("movie_ai_middle") or not self.hub.router.has_any_key():
            return 0
        hi, lo = self.limits()
        rows = self.db.q("SELECT * FROM review_queue WHERE status='pending' AND kind='movie' AND score>=? AND score<? "
                         "AND by_uid=0 ORDER BY id LIMIT ?", (lo, hi, limit))
        n = 0
        for r in rows:
            prompt = ("קובץ וידאו מקבוצת טלגרם. האם זה סרט מלא או פרק מלא של סדרה (לא קליפ, טריילר, ראיון, תקציר או הקלטה)? "
                      "ענה רק ב-JSON: {\"full\": true|false|null, \"title\": \"...\", \"year\": 0}.\n"
                      f"שם הקובץ: {r['name']}\nכיתוב: {r['caption'][:600]}\nאורך בדקות: {r['duration'] // 60}\n"
                      f"גודל MB: {r['size'] // 2**20}")
            try:
                res = await self.hub.router.chat([{"role": "user", "content": prompt}])
                m = re.search(r"\{.*\}", getattr(res, "text", "") or "", re.S)
                ans = json.loads(m.group(0)) if m else {}
            except Exception as e:  # noqa: BLE001 - the admin decides
                log.info("ai middle: %s", e)
                continue
            if ans.get("full") is True:
                self.db.x("UPDATE review_queue SET status='approved', title=?, by_uid=-1, decided=? WHERE id=?",
                          (str(ans.get("title") or "")[:200] if ans.get("title") else "", time.time(), r["id"]))
                n += 1
            elif ans.get("full") is False:
                self.db.x("UPDATE review_queue SET status='rejected', by_uid=-1, decided=? WHERE id=?", (time.time(), r["id"]))
                n += 1
        if n:
            await self.hub.movies.build_async(full=True)
        return n


# ---------------------------------------------------------------------------------------------- group templates
SEPS = ["|", "•", "/", " - ", "–", "\n"]


class Templates:
    """group_templates: how each group writes its captions ("name | year | genre"). Learned from the captions of
    files that became titles; then the title is read from the right field first."""

    def __init__(self, db):
        self.db = db
        self._cache: dict[int, dict | None] = {}

    def get(self, chat_id: int) -> dict | None:
        if chat_id not in self._cache:
            try:
                self._cache[chat_id] = json.loads(self.db.meta_get(f"tpl:{chat_id}", "") or "null")
            except ValueError:
                self._cache[chat_id] = None
        return self._cache[chat_id]

    def learn(self, chat_id: int, caption: str, title: str) -> None:
        if not caption or not title:
            return
        first = next((ln for ln in caption.splitlines() if ln.strip()), "")
        for sep in SEPS[:-1]:
            parts = [x.strip() for x in first.split(sep)]
            if len(parts) < 2:
                continue
            idx = next((i for i, x in enumerate(parts) if x and (title.lower() in x.lower() or x.lower() in title.lower())), None)
            if idx is None:
                continue
            key = f"tplc:{chat_id}:{sep}:{idx}"
            n = int(self.db.meta_get(key, "0") or 0) + 1
            self.db.meta_set(key, str(n))
            cur = self.get(chat_id)
            if n >= 3 and (not cur or cur.get("n", 0) < n):
                t = {"sep": sep, "idx": idx, "n": n}
                self.db.meta_set(f"tpl:{chat_id}", json.dumps(t))
                self._cache[chat_id] = t
            return

    def title_of(self, chat_id: int, caption: str) -> str:
        t = self.get(chat_id)
        if not t or not caption:
            return ""
        first = next((ln for ln in caption.splitlines() if ln.strip()), "")
        parts = [x.strip() for x in first.split(t["sep"])]
        if len(parts) <= t["idx"]:
            return ""
        val = parts[t["idx"]]
        year = re.search(r"\b(19|20)\d\d\b", first)
        return f"{val} {year.group(0)}" if year and year.group(0) not in val else val
