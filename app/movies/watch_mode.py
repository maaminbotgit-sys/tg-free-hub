"""2.40.4 watch_choice: where a title is watched, until the app that talks to Telegram directly exists.

Watching in the app's own player streams the file through the server; Telegram's own player takes it straight from
Telegram and leaves the server out of it. So:
  auto      (the default) a file that needs no subtitles - Hebrew to begin with, dubbed, or with Hebrew subtitles already
            in the picture ("מתורגם", burned-in) - goes to the user's chat and opens in Telegram's player; any other file
            opens in the app's player, with everything it has (subtitles, the subtitle search, speed, resume...).
  telegram  always Telegram's player.
  player    always the app's player.
Each user picks this in "האזור שלי"; nothing else about the player changes.
"""
from __future__ import annotations

import json

from .. import features

KEY = "watch_choice"
MODES = ("auto", "telegram", "player")
NO_SUBS_FLAGS = {"dub", "sub", "hard"}              # dubbed / Hebrew subtitles in the picture / burned-in


def on() -> bool:
    return features.on(KEY)


def get(db, uid: int) -> str:
    v = db.meta_get(f"watch:{int(uid)}", "") or "auto"
    return v if v in MODES else "auto"


def put(db, uid: int, mode: str) -> str:
    if not on():
        raise ValueError("התכונה כבויה כרגע")
    if mode not in MODES:
        raise ValueError("בחירה לא מוכרת")
    db.meta_set(f"watch:{int(uid)}", "" if mode == "auto" else mode)
    return mode


def hebrew_title(movie: dict) -> bool:
    """The title itself is in Hebrew (TMDB's original language; an Israeli production when that is not known yet)."""
    lang = (movie.get("orig_lang") or "").lower()
    if lang:
        return lang == "he"
    try:
        cs = json.loads(movie.get("countries") or "[]")
    except (TypeError, ValueError):
        cs = []
    return bool(cs) and all(str(c).upper() == "IL" for c in cs)


def needs_subs(movie: dict, flags: str = "") -> bool:
    if hebrew_title(movie):
        return False
    return not (set((flags or "").split(",")) & NO_SUBS_FLAGS)


def ensure_column(db) -> None:
    with db._lock:
        have = {r["name"] for r in db.conn.execute("PRAGMA table_info(movies)")}
        if have and "orig_lang" not in have:
            db.conn.execute("ALTER TABLE movies ADD COLUMN orig_lang TEXT NOT NULL DEFAULT ''")
            db.conn.commit()
