"""music_accuracy (2.32.0): is this audio file a real song, and which one?

1. Deezer: the name, the artist and the length within ~3 seconds. A match fills the album, year, cover and genre,
   and fixes a name and an artist that were swapped. No match: the review queue, not the library.
2. Names of recording apps (AUD-…, PTT-…, Recording, הקלטה, WhatsApp Audio, a date only): never a song.
3. Length: at least about a minute (ringtones, effects), at most 15 minutes unless the song was verified.
4. Size against length (bit rate): one of the signals in the score, never a decision alone.
5. "🎧 סטים ומחרוזות": long files whose name says set / mix / מחרוזת / DJ / megamix get a shelf of their own (not the
   songs list). A long file without those words goes to the review queue.
6. A set can be checked against YouTube (a search only, nothing is downloaded): `yt-dlp "ytsearch5:..." --flat-playlist -J`.
7. And against Spotify (that the song exists only), with a free developer app (Client ID and Secret in the settings).
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time

from .. import features
from . import match

log = logging.getLogger("music.accuracy")

KEY = "music_accuracy"
RECORDING = re.compile(r"^(aud[-_]|ptt[-_]|recording|rec[-_ ]?\d|הקלטה|whatsapp[ _-]audio|voice[ _-]?(note|\d))", re.I)
DATE_ONLY = re.compile(r"^\d{4}[-_.]?\d\d[-_.]?\d\d([ _-]?\d{2}[-_.:]?\d{2}([-_.:]?\d{2})?)?$")
SET_WORDS = re.compile(r"(?<![\w])(סט|מחרוזת|מחרוזות|מיקס|set|mix|mixtape|dj|megamix|medley)(?![\w])", re.I)
MIN_SONG = 55
MAX_SONG = match.MAX_SONG_SECONDS


def base_name(name: str) -> str:
    return re.sub(r"\.(mp3|m4a|aac|ogg|opus|flac|wav|wma)$", "", (name or "").strip(), flags=re.I).strip()


def kbps(size: int, duration: int) -> int:
    return int(size * 8 / duration / 1000) if size and duration else 0


def classify(f: dict) -> tuple[str, list[str]]:
    """A group's audio file -> ("song" | "set" | "review" | "reject", reasons) before Deezer is asked."""
    name = base_name(f.get("name", ""))
    title, perf = (f.get("title") or "").strip(), (f.get("performer") or "").strip()
    dur = int(f.get("duration") or 0)
    text = f"{title} {perf} {name}"
    if RECORDING.match(name) or RECORDING.match(title) or DATE_ONLY.match(name) or match.SPEECH.search(text):
        return "reject", ["שם של הקלטה או דיבור"]
    if dur and dur < MIN_SONG:
        return "reject", ["קצר מדקה (צלצול או אפקט)"]
    if dur > MAX_SONG:
        if SET_WORDS.search(text):
            return "set", ["סט או מחרוזת"]
        return "review", ["קובץ ארוך בלי המילה סט או מחרוזת"]
    reasons = []
    b = kbps(int(f.get("size") or 0), dur)
    if b and b < 64:
        reasons.append(f"איכות נמוכה ({b}kbps)")
    return "song", reasons


class DeezerDown(Exception):
    pass


class MusicAccuracy:
    def __init__(self, music):
        self.music = music
        self.hub = music.hub
        self.db = music.db
        with self.db._lock:
            have = {r[1] for r in self.db.conn.execute("PRAGMA table_info(music_tracks)")}
            if "shelf" not in have:
                self.db.conn.execute("ALTER TABLE music_tracks ADD COLUMN shelf TEXT NOT NULL DEFAULT ''")
            if "year" not in have:
                self.db.conn.execute("ALTER TABLE music_tracks ADD COLUMN year INTEGER NOT NULL DEFAULT 0")
            if "genre" not in have:
                self.db.conn.execute("ALTER TABLE music_tracks ADD COLUMN genre TEXT NOT NULL DEFAULT ''")
            self.db.conn.commit()

    @staticmethod
    def enabled() -> bool:
        return features.on(KEY)

    async def verify(self, t: dict) -> dict | None:
        """Deezer: the same song (name, artist, length ±3s), also with the name and the artist swapped.
        Raises DeezerDown when Deezer could not be asked (then the song is taken as before, unverified)."""
        dz = self.music.dz
        for artist, title in ((t["artist"], t["title"]), (t["title"], t["artist"])):
            try:
                cands = await dz.search_tracks(f'artist:"{artist}" track:"{title}"', 8) if artist else []
                if not cands:
                    cands = await dz.search_tracks(f"{artist} {title}", 8)
            except Exception as e:  # noqa: BLE001 - Deezer down: no verification now
                log.info("deezer verify: %s", e)
                raise DeezerDown(str(e)) from None
            for c in cands:
                if t.get("duration") and c.get("duration") and abs(int(c["duration"]) - int(t["duration"])) > 3:
                    continue
                if match.key(c["artist"], c["title"]) == match.key(artist, title) or \
                        (match.norm(title) in match.norm(c["title"]) and match.norm(match.main_artist(artist)) in match.norm(c["artist"])):
                    return c
        return None

    async def take(self, chat_id: int, f: dict) -> tuple[str, int | None]:
        """One audio file of a group -> ("added" | "same" | "set" | "review" | "skipped", track id)."""
        from .service import song_from_file
        src = f"grp:{chat_id}:{f['msg_id']}"
        if self.db.one("SELECT 1 FROM music_tracks WHERE src=?", (src,)):
            return "same", None
        kind, reasons = classify(f)
        if kind == "reject":
            return "skipped", None
        t = song_from_file(f.get("title", ""), f.get("performer", ""), min(int(f.get("duration") or 0), MAX_SONG), f.get("name", ""))
        if kind == "set":
            title = (f.get("title") or base_name(f.get("name", "")) or "סט")[:200]
            tid = self.music._insert({"title": title, "artist": (f.get("performer") or "")[:200], "duration": int(f.get("duration") or 0)})
            self.db.x("UPDATE music_tracks SET src=?, size=?, shelf='sets' WHERE id=?", (src, int(f.get("size") or 0), tid))
            return "set", tid
        if kind == "review" or not t:
            self._queue(chat_id, f, 40 if kind == "review" else 30, reasons or ["לא זוהה שם ואמן"], t)
            return "review", None
        try:
            hit = await self.verify(t)
        except DeezerDown:                                  # Deezer can't be asked now: the song is taken as before
            hit = None
            if self.music._same(t):
                return "same", None
            tid = self.music._insert({**t, "deezer_id": None})
            self.db.x("UPDATE music_tracks SET src=?, size=? WHERE id=?", (src, int(f.get("size") or 0), tid))
            return "added", tid
        if not hit:
            self._queue(chat_id, f, 60, reasons + ["לא נמצא בדיזר באותו אורך"], t)
            return "review", None
        if self.music._same(hit):
            return "same", None
        row = self.db.one("SELECT id FROM music_tracks WHERE deezer_id=?", (hit["deezer_id"],))
        if row:
            return "same", None
        tid = self.music._insert(hit)
        self.db.x("UPDATE music_tracks SET src=?, size=? WHERE id=?", (src, int(f.get("size") or 0), tid))
        return "added", tid

    def _queue(self, chat_id: int, f: dict, score: int, reasons: list[str], t: dict | None) -> None:
        guess = f"{t['artist']} - {t['title']}" if t else base_name(f.get("name", ""))
        self.db.x("INSERT OR IGNORE INTO review_queue(kind,chat_id,msg_id,name,caption,size,duration,score,reasons,guess,created) "
                  "VALUES('song',?,?,?,?,?,?,?,?,?,?)",
                  (chat_id, int(f["msg_id"]), (f.get("name") or "")[:300], json.dumps(f, ensure_ascii=False)[:1500],
                   int(f.get("size") or 0), int(f.get("duration") or 0), score, json.dumps(reasons, ensure_ascii=False),
                   guess[:200], time.time()))

    async def approved(self, rid: int) -> int | None:
        """The admin approved a song from the review queue: it joins the library (with his title, if he typed one)."""
        r = self.db.one("SELECT * FROM review_queue WHERE id=?", (rid,))
        if not r:
            return None
        try:
            f = json.loads(r["caption"] or "{}")
        except ValueError:
            f = {}
        artist, title = (f.get("performer") or ""), (f.get("title") or base_name(r["name"]))
        if r["title"]:
            m = re.match(r"^\s*(.+?)\s+[-–—]\s+(.+?)\s*$", r["title"])
            artist, title = (m.group(1), m.group(2)) if m else (artist, r["title"])
        t = {"title": title[:200], "artist": artist[:200], "duration": int(r["duration"] or 0)}
        try:
            hit = await self.verify(t) if artist else None
        except DeezerDown:
            hit = None
        tid = self.music._insert(hit or t)
        self.db.x("UPDATE music_tracks SET src=?, size=? WHERE id=?", (f"grp:{r['chat_id']}:{r['msg_id']}", int(r["size"] or 0), tid))
        return tid

    # ------------------------------------------------------------------ sets: YouTube and Spotify checks
    async def check_set_youtube(self, q: str) -> list[dict]:
        """A search only, nothing is downloaded."""
        from .youtube import search
        return await search(q, 5)

    async def spotify_token(self) -> str:
        cid = str(features.cfg("set_check_spotify", "client_id", "") or "")
        sec = str(features.cfg("set_check_spotify", "client_secret", "") or "")
        if not (cid and sec):
            return ""
        cached = getattr(self, "_sp", None)
        if cached and cached[1] > time.time():
            return cached[0]
        auth = base64.b64encode(f"{cid}:{sec}".encode()).decode()
        r = await self.music.http.post("https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
                                       headers={"Authorization": "Basic " + auth}, timeout=20)
        j = r.json()
        tok = j.get("access_token", "")
        if tok:
            self._sp = (tok, time.time() + int(j.get("expires_in", 3600)) - 60)
        return tok

    async def spotify_exists(self, artist: str, title: str) -> bool | None:
        """set_check_spotify: does this song exist on Spotify? None when there is no developer app."""
        tok = await self.spotify_token()
        if not tok:
            return None
        import urllib.parse
        q = urllib.parse.quote(f"track:{title} artist:{artist}")
        r = await self.music.http.get(f"https://api.spotify.com/v1/search?type=track&limit=3&q={q}",
                                      headers={"Authorization": "Bearer " + tok}, timeout=20)
        items = ((r.json() or {}).get("tracks") or {}).get("items") or []
        return any(match.key(", ".join(a["name"] for a in it.get("artists", [])), it.get("name", "")) == match.key(artist, title)
                   or match.norm(title) in match.norm(it.get("name", "")) for it in items)

    def sets(self, limit: int = 60) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, title, artist, duration, status FROM music_tracks WHERE shelf='sets' "
                                           "ORDER BY added DESC LIMIT ?", (limit,))]
