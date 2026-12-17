"""Wave 3 on the server: small things the apps and the bot share. Each one is a switch (features.on).

  surprise_me      a random title the user has not received yet (movie_seen)
  paste_to_search  a TMDB / IMDb link -> the title in the catalog
  shabbat_mode     is it Shabbat in Israel now (sunset times computed here, no network)
  status_chip      is the movie catalog being updated right now
  bot_dnd          the bot stays quiet for a few hours (proactive messages only)
  last_chat_memory what the user asked last time (shown as "↩️ להמשיך")
  quick_feedback_btn  feedback from a user goes to the admins
"""
from __future__ import annotations

import math
import re
import time
from datetime import date, datetime, timedelta, timezone

from . import features

SCHEMA = """
CREATE TABLE IF NOT EXISTS movie_seen(user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY(user_id, movie_id));
"""
TMDB_RX = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.I)
IMDB_RX = re.compile(r"imdb\.com/title/(tt\d{5,10})", re.I)
JERUSALEM = (31.778, 35.235)
ALIASES = {"/s": "/search", "/r": "/surprise", "/m": "/movies", "/mu": "/music", "/h": "/help", "/d": "/dl", "/j": "/jobs"}


def ensure(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        db.conn.commit()


# ------------------------------------------------------------------ surprise_me
def record_seen(db, uid: int, movie_id: int) -> None:
    if movie_id:
        db.x("INSERT OR REPLACE INTO movie_seen(user_id,movie_id,ts) VALUES(?,?,?)", (uid, movie_id, time.time()),
             mark_dirty=False)


def surprise(db, uid: int) -> dict | None:
    """A random visible title this user has not received. Better rated ones a little more likely."""
    r = db.one("SELECT id, title, year FROM movies m WHERE hidden=0 AND rvis(id) AND n_sources>0 AND NOT EXISTS "
               "(SELECT 1 FROM movie_seen s WHERE s.user_id=? AND s.movie_id=m.id) "
               "ORDER BY (ABS(RANDOM()) % 1000) * (1.0 + MIN(rating, 9) / 10.0) DESC LIMIT 1", (uid,))
    return dict(r) if r else None


# ------------------------------------------------------------------ paste_to_search
async def resolve_link(hub, url: str) -> int:
    """-> movie id in the catalog, or 0."""
    db = hub.db
    m = TMDB_RX.search(url or "")
    if m:
        kind = "series" if m.group(1).lower() == "tv" else "movie"
        r = db.one("SELECT id FROM movies WHERE tmdb_id=? AND type=? AND hidden=0 AND rvis(id)", (int(m.group(2)), kind))
        return r["id"] if r else 0
    m = IMDB_RX.search(url or "")
    if m:
        t = hub.movies.tmdb()
        if not t:
            return 0
        try:
            res = await t.get(f"/find/{m.group(1)}", external_source="imdb_id")
        except Exception:  # noqa: BLE001 - offline / bad key: just "not found"
            return 0
        for key, kind in (("movie_results", "movie"), ("tv_results", "series")):
            for x in res.get(key) or []:
                r = db.one("SELECT id FROM movies WHERE tmdb_id=? AND type=? AND hidden=0 AND rvis(id)", (int(x.get("id") or 0), kind))
                if r:
                    return r["id"]
    return 0


# ------------------------------------------------------------------ shabbat_mode
def _sun(d: date, lat: float, lon: float, rising: bool, zenith: float = 90.833) -> datetime | None:
    """Sunrise / sunset in UTC (NOAA's simple algorithm, good to about a minute)."""
    n = d.timetuple().tm_yday
    lng_hour = lon / 15
    t = n + ((6 if rising else 18) - lng_hour) / 24
    m = 0.9856 * t - 3.289
    lsun = (m + 1.916 * math.sin(math.radians(m)) + 0.020 * math.sin(math.radians(2 * m)) + 282.634) % 360
    ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(lsun)))) % 360
    ra = (ra + (math.floor(lsun / 90) * 90 - math.floor(ra / 90) * 90)) / 15
    sin_dec = 0.39782 * math.sin(math.radians(lsun))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = (math.cos(math.radians(zenith)) - sin_dec * math.sin(math.radians(lat))) / (cos_dec * math.cos(math.radians(lat)))
    if not -1 <= cos_h <= 1:
        return None
    hh = (360 - math.degrees(math.acos(cos_h))) if rising else math.degrees(math.acos(cos_h))
    ut = (hh / 15 + ra - 0.06571 * t - 6.622 - lng_hour) % 24
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(hours=ut)


def shabbat_window(now: datetime | None = None, lat: float = JERUSALEM[0], lon: float = JERUSALEM[1]):
    """(start, end) of the Shabbat around `now` (UTC): Friday sunset - 18 min .. Saturday sunset + 40 min."""
    now = now or datetime.now(timezone.utc)
    il = now + timedelta(hours=2)                    # Israel day (DST does not move the day boundary enough to matter)
    fri = il.date() - timedelta(days=(il.weekday() - 4) % 7)
    start = _sun(fri, lat, lon, False) - timedelta(minutes=18)
    end = _sun(fri + timedelta(days=1), lat, lon, False) + timedelta(minutes=40)
    return start, end


def is_shabbat(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    s, e = shabbat_window(now)
    return s <= now <= e


# ------------------------------------------------------------------ bot_dnd / last_chat_memory
def muted(db, uid: int) -> bool:
    """No proactive messages now: /dnd (bot_dnd), a snooze (snooze_notifs) or the user's quiet hours (user_quiet_hours)."""
    try:
        if features.on("snooze_notifs") and float(db.meta_get(f"snooze:{uid}", "0") or 0) > time.time():
            return True
        if features.on("user_quiet_hours"):
            r = db.one("SELECT quiet FROM users WHERE id=?", (uid,)) if db.one("SELECT 1 FROM sqlite_master WHERE name='users'") else None
            if r and "quiet" in r.keys() and r["quiet"]:
                from .community import now_il, quiet_now
                a, b = (int(x) for x in r["quiet"].split("-"))
                if quiet_now(now_il(), a, b):
                    return True
        if not features.on("bot_dnd"):
            return False
        return float(db.meta_get(f"dnd:{uid}", "0") or 0) > time.time()
    except (ValueError, TypeError):
        return False


def set_dnd(db, uid: int, hours: float) -> float:
    until = time.time() + max(0.0, min(hours, 72)) * 3600 if hours > 0 else 0
    db.meta_set(f"dnd:{uid}", str(until))
    return until


def remember(db, uid: int, text: str) -> None:
    if features.on("last_chat_memory") and text:
        db.meta_set(f"last:{uid}", text[:200])


def last(db, uid: int) -> str:
    return db.meta_get(f"last:{uid}", "") if features.on("last_chat_memory") else ""


# ------------------------------------------------------------------ relative_time
def ago_he(ts: float, now: float | None = None) -> str:
    """"לפני שעתיים" in Hebrew (or the date when the switch is off)."""
    if not features.on("relative_time"):
        return time.strftime("%d/%m %H:%M", time.localtime(ts))
    d = int((now or time.time()) - ts)
    if d < 45:
        return "עכשיו"
    for size, one, two, many in ((86400 * 30, "חודש", "חודשיים", "חודשים"), (86400, "יום", "יומיים", "ימים"),
                                 (3600, "שעה", "שעתיים", "שעות"), (60, "דקה", "שתי דקות", "דקות")):
        if d >= size:
            n = round(d / size)
            return "לפני " + (one if n == 1 else two if n == 2 else f"{n} {many}")
    return "עכשיו"


# ------------------------------------------------------------------ manifest extras
def extras(hub, viewer) -> dict:
    out = {}
    if features.on("shabbat_mode"):
        out["shabbat"] = is_shabbat()
    if features.on("status_chip"):
        try:
            out["catalog_updating"] = bool(hub.jobs.active("catalog"))
        except Exception:  # noqa: BLE001
            out["catalog_updating"] = False
    return out
