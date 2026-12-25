"""restricted_content + genre_visibility (2.31.0): who may see what. Decided ON THE SERVER, in every path.

The owner of restricted content (20.4) is one person: @yy15yy26 by default (CONTENT_OWNER_USERNAME / CONTENT_OWNER_ID).
At install his numeric id is kept (the first time he writes to the bot), and from then on only that id counts: a
username can change hands.

What is held back (bit flags on the title, `movies.rflags`):
  ADULT  1  sexual / erotic titles (18+). Only the owner and users he allowed by name (default: nobody). No admin,
            not even the main admin, has an erotic genre. The owner alone has the "18+" genre.
  MINOR  2  sexual content that involves minors, or a suspicion of it (20.8). Never in the catalog, never copied, never
            shown, to ANYONE (the owner too). There is no way to approve it.
  ASIA   4  Korean, Chinese, Japanese and other East / South-East / South Asian titles (by TMDB's original language and
            countries). Only the owner, in his own sections (20.7).
Genre visibility (the owner's setting): a genre can be hidden from users, from admins and from the main admin. A
hidden genre disappears (rows, chips, pages, the title card), and so do its titles, for that audience.

How it is enforced: every query of user-facing titles has `rvis(m.id)` (a SQL function on every connection), and the
viewer comes from a context variable set for each Telegram update and each API request. With no viewer (background
work) the most careful view applies: nothing restricted.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import threading
import time

from . import features

log = logging.getLogger("restrict")

KEY = "restricted_content"
GV_KEY = "genre_visibility"
ADULT, MINOR, ASIA = 1, 2, 4
ADULT_GENRE = 90018                  # "18+" (owner only)
ASIA_REGIONS = {"kr": "קוריאה", "cn": "סין", "jp": "יפן", "as": "שאר אסיה"}
AUDIENCES = {"user": "משתמשים", "admin": "מנהלים", "main": "המנהל הראשי"}

_viewer: contextvars.ContextVar[int | None] = contextvars.ContextVar("viewer", default=None)

ADULT_TEXT = re.compile(r"(?<![\w])(18\+|\+18|xxx|porn\w*|erotic\w*|erotica|hentai|nsfw|adults? only|"
                        r"ארוטי\w*|פורנו\w*|סקס\w*|למבוגרים בלבד|תוכן מיני|סרט כחול)(?![\w])", re.I)
YOUTH_TEXT = re.compile(r"(?<![\w])(teen\w*|under\s*age\w*|minor|minors|child\w*|kid|kids|school\s*girl\w*|"
                        r"school\s*boy\w*|loli\w*|shota\w*|קטינ\w*|קטין|נער|נערה|נערות|נערים|ילד|ילדה|ילדים|ילדות|"
                        r"תלמיד\w*|בת \d{1,2}|בן \d{1,2}|(?:1[0-7]|[5-9]) ?(?:yo|y/o|years? old))(?![\w])", re.I)

LANG_REGION = {"ko": "kr", "zh": "cn", "cn": "cn", "ja": "jp",
               "th": "as", "vi": "as", "id": "as", "ms": "as", "tl": "as", "fil": "as", "hi": "as", "ta": "as", "te": "as",
               "ml": "as", "kn": "as", "bn": "as", "mr": "as", "pa": "as", "ur": "as", "my": "as", "km": "as", "lo": "as",
               "mn": "as", "ne": "as", "si": "as", "gu": "as"}
COUNTRY_REGION = {"KR": "kr", "KP": "kr", "CN": "cn", "TW": "cn", "HK": "cn", "MO": "cn", "JP": "jp",
                  "TH": "as", "VN": "as", "ID": "as", "MY": "as", "PH": "as", "SG": "as", "IN": "as", "PK": "as",
                  "BD": "as", "LK": "as", "NP": "as", "MM": "as", "KH": "as", "LA": "as", "MN": "as", "BT": "as"}


def region_of(lang: str = "", countries=None) -> str:
    for c in countries or []:
        r = COUNTRY_REGION.get(str(c).upper())
        if r:
            return r
    return LANG_REGION.get((lang or "").lower(), "")


def text_flags(*texts: str) -> int:
    """ADULT / MINOR from words in a file name, a caption or a title."""
    t = " ".join(x for x in texts if x)
    f = 0
    if ADULT_TEXT.search(t):
        f |= ADULT
        if YOUTH_TEXT.search(t):
            f |= MINOR
    return f


# ---------------------------------------------------------------------------------------------- the viewer
def set_viewer(uid: int | None) -> None:
    _viewer.set(uid)


def viewer() -> int | None:
    return _viewer.get()


@contextlib.contextmanager
def as_viewer(uid: int | None):
    tok = _viewer.set(uid)
    try:
        yield
    finally:
        _viewer.reset(tok)


class Restrict:
    """One per hub. Keeps the sets of hidden title ids per audience, rebuilt when something changes."""

    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._lock = threading.RLock()
        self._cache: dict[tuple, frozenset] = {}
        self._rev = 0
        self.ensure()
        install_function(self.db, self)

    # ------------------------------------------------------------------ schema
    def ensure(self) -> None:
        with self.db._lock:
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(movies)")}
            if "rflags" not in have:
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN rflags INTEGER NOT NULL DEFAULT 0")
            if "region" not in have:
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN region TEXT NOT NULL DEFAULT ''")
            if "rmanual" not in have:                    # the owner's own mark wins over the automatic one
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN rmanual INTEGER NOT NULL DEFAULT -1")
            if "rsticky" not in have:                    # 2.41.0: flags kept once the captions they came from are gone
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN rsticky INTEGER NOT NULL DEFAULT 0")
            self.db.conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_rflags ON movies(rflags)")
            self.db.conn.commit()

    def soft_changed(self) -> None:
        """2.44.0: what is visible changed for a few titles only (a series became whole, someone asked to see one): the
        cache is renewed, but the phones' catalog epoch stays - those titles reach them as changes (movies.changed)."""
        with self._lock:
            self._srev = getattr(self, "_srev", 0) + 1
            self._cache.clear()
        mv = getattr(self.hub, "movies", None)
        if mv is not None:
            mv._home_hit = None

    def changed(self) -> None:
        with self._lock:
            self._rev += 1
            self._cache.clear()
        mv = getattr(self.hub, "movies", None)
        if mv is not None:
            mv._home_hit = None

    # ------------------------------------------------------------------ the owner
    def owner_username(self) -> str:
        return (os.environ.get("CONTENT_OWNER_USERNAME") or self.db.meta_get("restrict:owner_username", "") or "yy15yy26").lstrip("@").lower()

    def owner_id(self) -> int:
        env = os.environ.get("CONTENT_OWNER_ID", "").strip()
        if env.isdigit():
            return int(env)
        v = self.db.meta_get("restrict:owner_uid", "")
        return int(v) if v.isdigit() else 0

    def see_user(self, frm: dict | None) -> bool:
        """Every update: the owner's numeric id is kept the first time he writes. -> True when it was just kept."""
        if not frm or self.owner_id():
            return False
        un = (frm.get("username") or "").lower()
        if un and un == self.owner_username() and not frm.get("is_bot"):
            self.db.meta_set("restrict:owner_uid", str(int(frm["id"])))
            log.info("content owner bound to id %s", frm["id"])
            self.changed()
            return True
        return False

    def is_owner(self, uid: int | None) -> bool:
        o = self.owner_id()
        return bool(uid) and bool(o) and int(uid) == o

    def main_admin(self) -> int:
        ids = sorted(self.hub.s.admin_ids or ())
        return ids[0] if ids else 0

    def audience(self, uid: int | None) -> str:
        if uid and self.is_owner(uid):
            return "owner"
        if uid and uid == self.main_admin():
            return "main"
        if uid and self.hub.is_admin(uid):
            return "admin"
        return "user"

    # ------------------------------------------------------------------ settings
    def adult_allowed(self) -> set[int]:
        try:
            return {int(x) for x in json.loads(self.db.meta_get("restrict:adult_allowed", "[]") or "[]")}
        except (TypeError, ValueError):
            return set()

    def set_adult_allowed(self, by: int, uids) -> set[int]:
        if not self.is_owner(by):
            raise PermissionError("רק הבעלים יכול לשנות את ההגדרה הזו.")
        clean = sorted({int(u) for u in uids if str(u).lstrip("-").isdigit() and int(u) > 0})
        self.db.meta_set("restrict:adult_allowed", json.dumps(clean))
        self.changed()
        return set(clean)

    def genre_rules(self) -> dict[int, list[str]]:
        try:
            raw = json.loads(self.db.meta_get("restrict:genres", "{}") or "{}")
            return {int(k): [a for a in v if a in AUDIENCES] for k, v in raw.items()}
        except (TypeError, ValueError):
            return {}

    def titles_too(self) -> bool:
        return self.db.meta_get("restrict:genres_titles", "1") != "0"

    def set_genre(self, by: int, genre: int, hidden_for: list[str]) -> dict[int, list[str]]:
        if not self.is_owner(by):
            raise PermissionError("רק הבעלים יכול לקבוע אילו ז'אנרים מופיעים.")
        rules = self.genre_rules()
        hf = [a for a in AUDIENCES if a in (hidden_for or [])]
        if hf:
            rules[int(genre)] = hf
        else:
            rules.pop(int(genre), None)
        self.db.meta_set("restrict:genres", json.dumps({str(k): v for k, v in rules.items()}))
        self.changed()
        return rules

    def set_titles_too(self, by: int, on: bool) -> None:
        if not self.is_owner(by):
            raise PermissionError("רק הבעלים יכול לשנות את ההגדרה הזו.")
        self.db.meta_set("restrict:genres_titles", "1" if on else "0")
        self.changed()

    # ------------------------------------------------------------------ deciding
    def hidden_genres(self, uid: int | None = None) -> set[int]:
        """Genres this viewer does not see at all."""
        uid = viewer() if uid is None else uid
        aud = self.audience(uid)
        out: set[int] = set()
        if aud != "owner":
            out.add(ADULT_GENRE)
            if features.on(GV_KEY):
                out |= {g for g, auds in self.genre_rules().items() if aud in auds}
        ad = getattr(self.hub, "adult", None)             # 2.39.0: the adult module exists for @yy15yy26 only
        if ad is not None:
            out |= ad.hidden(uid)
        return out

    def may_adult(self, uid: int | None) -> bool:
        return bool(uid) and (self.is_owner(uid) or (features.on(KEY) and int(uid) in self.adult_allowed()))

    def mask(self, uid: int | None) -> int:
        """The flags a title must NOT have for this viewer."""
        m = MINOR                                          # nobody, ever
        if not self.may_adult(uid):
            m |= ADULT
        if not self.is_owner(uid):
            m |= ASIA
        return m

    def blocked(self, uid: int | None = None) -> frozenset:
        """Ids of titles this viewer must not get (by flags and by hidden genres)."""
        uid = viewer() if uid is None else uid
        aud = self.audience(uid)
        ad = getattr(self.hub, "adult", None)
        adv = bool(ad is not None and ad.visible_uid(uid))
        sx = getattr(self.hub, "seasons", None)                  # 2.43.0: series with a missing episode
        sx_on = sx is not None and sx.on()
        key = (aud, uid if aud == "user" and self.may_adult(uid) else 0, adv, self._rev, getattr(self, "_srev", 0),
               (uid if sx_on and sx.revealed(uid or 0) else 0) if sx_on else -1)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                return hit
        m = self.mask(uid)
        ids = {r[0] for r in self.db.q("SELECT id FROM movies WHERE (rflags & ?) != 0", (m,))}
        hg = self.hidden_genres(uid) - {ADULT_GENRE}
        if hg and self.titles_too():
            marks = ",".join("?" * len(hg))
            ids |= {r[0] for r in self.db.q(f"SELECT DISTINCT movie_id FROM movie_genres WHERE genre IN ({marks})", tuple(hg))}
        if sx_on:
            ids |= sx.hidden_for(uid or 0)
        fs = frozenset(ids)
        with self._lock:
            if len(self._cache) > 64:
                self._cache.clear()
            self._cache[key] = fs
        return fs

    def visible(self, mid: int, uid: int | None = None) -> bool:
        return int(mid) not in self.blocked(uid)

    def filter_ids(self, ids, uid: int | None = None) -> list:
        b = self.blocked(uid)
        return [i for i in ids if int(i) not in b]

    def filter_items(self, items: list[dict], key: str = "id", uid: int | None = None) -> list[dict]:
        b = self.blocked(uid)
        return [x for x in items if int(x.get(key) or 0) not in b]

    def genre_ok(self, gid: int, uid: int | None = None) -> bool:
        return int(gid) not in self.hidden_genres(uid)

    # ------------------------------------------------------------------ flags of titles
    def flags_for(self, mid: int) -> tuple[int, str]:
        """(rflags, region) from the title's names, its files' names and captions, and TMDB's language / countries."""
        row = self.db.one("SELECT title, title_en, orig_title, overview, rmanual, region, rsticky FROM movies WHERE id=?", (mid,))
        if not row:
            return 0, ""
        texts = [row["title"], row["title_en"], row["orig_title"]]
        for s in self.db.q("SELECT name FROM movie_sources WHERE movie_id=? LIMIT 40", (mid,)):
            texts.append(s["name"])
        for s in self.db.q("SELECT COALESCE(t.text, k.cap, '') text FROM movie_sources s LEFT JOIN tg_messages t ON "
                           "t.chat_id=s.chat_id AND t.msg_id=s.msg_id LEFT JOIN src_keep k ON k.chat_id=s.chat_id AND "
                           "k.msg_id=s.msg_id WHERE s.movie_id=? AND s.src='grp' LIMIT 20", (mid,)):     # 2.41.0: src_keep
            texts.append(s["text"] or "")
        f = text_flags(*texts)
        if f & ADULT and YOUTH_TEXT.search(row["overview"] or ""):
            f |= MINOR
        region = row["region"] or ""
        if region:
            f |= ASIA
        f |= int(row["rsticky"] or 0)                     # 2.41.0: what was found before the captions were deleted
        if row["rmanual"] is not None and row["rmanual"] >= 0:
            f = (row["rmanual"] | (f & MINOR))           # the owner's mark; a suspicion of minors always stays
        return f, region

    def refresh(self, ids) -> int:
        """Recompute the flags of these titles. -> how many changed."""
        n = 0
        for mid in {int(i) for i in ids}:
            f, region = self.flags_for(mid)
            cur = self.db.one("SELECT rflags FROM movies WHERE id=?", (mid,))
            if cur is not None and cur["rflags"] != f:
                self.db.x("UPDATE movies SET rflags=? WHERE id=?", (f, mid), mark_dirty=False)
                n += 1
            if f & ADULT:                                   # the owner's "18+" genre
                self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, ADULT_GENRE), mark_dirty=False)
            else:
                self.db.x("DELETE FROM movie_genres WHERE movie_id=? AND genre=?", (mid, ADULT_GENRE), mark_dirty=False)
            if f & MINOR:
                self.purge_minor(mid)
        if n:
            self.changed()
        return n

    def set_region(self, mid: int, lang: str = "", countries=None) -> None:
        r = region_of(lang, countries)
        self.db.x("UPDATE movies SET region=? WHERE id=?", (r, mid), mark_dirty=False)
        self.refresh([mid])

    def freeze(self, ids) -> None:
        """2.41.0: the captions of these titles are about to be deleted - what they showed stays (never less restricted)."""
        ids = [int(i) for i in ids]
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            self.db.x(f"UPDATE movies SET rsticky=rsticky|rflags WHERE id IN ({','.join('?' * len(part))})", tuple(part),
                      mark_dirty=False)

    def mark(self, by: int, mid: int, flags: int | None) -> int:
        """The owner marks a title by hand (None = back to automatic). MINOR can be set, never cleared."""
        if not self.is_owner(by):
            raise PermissionError("רק הבעלים יכול לסמן תוכן מוגבל.")
        self.db.x("UPDATE movies SET rmanual=? WHERE id=?", (-1 if flags is None else int(flags) & (ADULT | ASIA | MINOR), mid))
        self.refresh([mid])
        return self.db.one("SELECT rflags FROM movies WHERE id=?", (mid,))["rflags"]

    def purge_minor(self, mid: int) -> None:
        """20.8: hidden for good, out of every list; its copies in the storage group are removed."""
        self.db.x("UPDATE movies SET hidden=9 WHERE id=?", (mid,), mark_dirty=False)
        self.db.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO NOTHING", (f"restrict:minor:{mid}", str(time.time())),
                  mark_dirty=False)

    def rescan(self) -> int:
        """All titles (after an update): the flags are computed again."""
        ids = [r[0] for r in self.db.q("SELECT id FROM movies")]
        return self.refresh(ids)

    # ------------------------------------------------------------------ a file before it enters anywhere
    @staticmethod
    def file_blocked(name: str = "", caption: str = "") -> bool:
        """A file whose text suggests sexual content with minors never enters (20.8)."""
        return bool(text_flags(name, caption) & MINOR)


# ---------------------------------------------------------------------------------------------- SQL function
def _make(r: "Restrict | None"):
    # 2.35.1 bug_rvis_per_row: SQLite calls rvis/gvis once per ROW. blocked()/hidden_genres() read settings
    # from the DB on every call, so a query over the whole catalog ran tens of thousands of small queries on
    # the event loop and froze the bot for minutes (Telegram then times out the webhook and delays updates).
    # Now each viewer's sets are worked out once and reused for 2 seconds (and at once after changed()).
    memo: dict = {}

    def _sets(kind: str, fn):
        key = (kind, viewer(), r._rev)
        now = time.monotonic()
        hit = memo.get(key)
        if hit is None or now - hit[0] > 2.0:
            if len(memo) > 256:
                memo.clear()
            hit = memo[key] = (now, fn())
        return hit[1]

    def rvis(mid) -> int:
        if r is None or mid is None:
            return 1
        try:
            return 0 if int(mid) in _sets("b", r.blocked) else 1
        except Exception:  # noqa: BLE001 - never break a query; the careful answer is "not visible"
            return 0

    def gvis(gid) -> int:
        if r is None or gid is None:
            return 1
        try:
            return 0 if int(gid) in _sets("g", r.hidden_genres) else 1
        except Exception:  # noqa: BLE001
            return 0
    return rvis, gvis


def register(conn, r: "Restrict | None" = None) -> None:
    rvis, gvis = _make(r)
    conn.create_function("rvis", 1, rvis)
    conn.create_function("gvis", 1, gvis)


def install_function(db, r: Restrict | None) -> None:
    register(db.conn, r)
    db.on_reader = lambda conn: register(conn, r)
    local = db.__dict__.get("_local")              # reader connections made before: bound again
    c = getattr(local, "conn", None) if local is not None else None
    if c is not None:
        register(c, r)
