"""Watching without downloading (2.33.0, section 11).

stream_api   GET /api/stream/<signed token>: HTTP Range over a file in Telegram, read in parts over MTProto - with the
             bot from the storage group / channel, or with the account from the source group. Nothing is written to
             disk. The link is signed and short-lived, and each user has a limit of streams at once.
format_check The first megabytes of a file are read once (no download of the file) and ffprobe says which codecs it
             has; the player knows ahead of time what the browser cannot play (AC3 / DTS audio, some HEVC / MKV) and
             offers MX Player or the full player instead (no movie without sound or picture).
watch_button "▶️ צפייה" in the movies app and under every movie file in the bot; "פתח ב-MX Player" / "VLC" with an
             Android intent (the stream and, for VLC, the subtitles).
rename_report "🚩 לא תואם / ✏️ שינוי שם": an admin's change applies at once and is a manual correction that survives a
             rebuild of the catalog (and can be undone); a user's goes to the review queue.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import urllib.parse

from . import features

log = logging.getLogger("stream")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stream_probe(
  source_id INTEGER PRIMARY KEY,
  info TEXT NOT NULL,
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS manual_titles(       -- an admin's own name for a title: kept through rebuilds and TMDB
  movie_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  prev TEXT NOT NULL DEFAULT '',
  by_uid INTEGER NOT NULL DEFAULT 0,
  at REAL NOT NULL
);
"""
BROWSER_VIDEO = {"h264", "vp8", "vp9", "av1"}
BROWSER_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac", "mp2"}
MIME = {"mkv": "video/x-matroska", "mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm", "avi": "video/x-msvideo",
        "mov": "video/quicktime", "ts": "video/mp2t"}


class StreamError(Exception):
    pass


class Streamer:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.active: dict[int, int] = {}

    # ------------------------------------------------------------------ signed links
    def _sig(self, body: str) -> str:
        return hmac.new(self.hub.s.secret_key.encode(), ("stream:" + body).encode(), hashlib.sha256).hexdigest()[:24]

    def token(self, uid: int, source_id: int, ttl: int | None = None) -> str:
        ttl = ttl or int(features.cfg("stream_api", "ttl_min", 360) or 360) * 60
        body = f"{int(source_id)}.{int(uid)}.{int(time.time()) + ttl}"
        return f"{body}.{self._sig(body)}"

    def read(self, token: str) -> tuple[int, int]:
        try:
            sid, uid, exp, sig = token.split(".")
        except ValueError:
            raise StreamError("קישור לא תקין") from None
        body = f"{sid}.{uid}.{exp}"
        if not hmac.compare_digest(sig, self._sig(body)):
            raise StreamError("קישור לא תקין")
        if int(exp) < time.time():
            raise StreamError("פג תוקף הקישור. פתחו את הצפייה שוב.")
        uid_i, sid_i = int(uid), int(sid)
        if not self.hub.is_allowed(uid_i):
            raise StreamError("אין הרשאה")
        row = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (sid_i,))
        rs = getattr(self.hub, "restrict", None)
        if not row or (rs is not None and not rs.visible(row["movie_id"], uid_i)):     # restrict, for this user
            raise StreamError("הקובץ לא נמצא")
        return sid_i, uid_i

    def url(self, uid: int, source_id: int) -> str:
        base = (self.hub.s.public_url or "").rstrip("/")
        return f"{base}/api/stream/{self.token(uid, source_id)}"

    # ------------------------------------------------------------------ where the bytes are
    async def locate(self, source_id: int):
        """-> (client, message, size, name). The bot's copy first (storage group / channel / library), then the group."""
        s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (source_id,))
        if not s:
            raise StreamError("הקובץ לא נמצא")
        from .media import mtproto
        st = self.hub.s
        bot_places = []
        v = self.db.one("SELECT chat_id, msg_id FROM vault_files WHERE ref=? ORDER BY id DESC LIMIT 1", (f"src:{source_id}",))
        if v:
            bot_places.append((v["chat_id"], v["msg_id"]))
        if s["file_row"]:
            f = self.db.one("SELECT chat_id, message_id FROM files WHERE id=?", (s["file_row"],))
            if f:
                bot_places.append((f["chat_id"], f["message_id"]))
        if mtproto.configured(st.tg_api_id, st.tg_api_hash):
            for chat_id, msg_id in bot_places:
                try:
                    c = await mtproto.client(st.tg_api_id, st.tg_api_hash, st.bot_token)
                    m = await mtproto.message_media(c, chat_id, msg_id)
                    return c, m, int(getattr(m.file, "size", 0) or s["size"]), getattr(m.file, "name", "") or s["name"]
                except Exception as e:  # noqa: BLE001 - the next place
                    log.info("stream from the bot's copy: %s", e)
        if s["src"] == "grp" and self.hub.tguser.configured():
            g2 = getattr(self.hub, "g2", None)
            tgu = g2.scanner() if g2 is not None else self.hub.tguser
            for who in ([tgu, self.hub.tguser] if tgu is not self.hub.tguser else [tgu]):
                try:
                    c = await who.client()
                    m = await c.get_messages(await who.peer(s["chat_id"]), ids=int(s["msg_id"]))
                    if m and getattr(m, "media", None):
                        return c, m, int(getattr(m.file, "size", 0) or s["size"]), getattr(m.file, "name", "") or s["name"]
                except Exception as e:  # noqa: BLE001
                    log.info("stream from the group: %s", e)
        raise StreamError("הקובץ לא זמין לצפייה כרגע (אין עותק שהבוט או החשבון יכולים לקרוא).")

    def mime(self, name: str) -> str:
        ext = (name or "").rsplit(".", 1)[-1].lower() if "." in (name or "") else "mp4"
        return MIME.get(ext, "video/mp4")

    def begin(self, uid: int) -> None:
        lim = int(features.cfg("stream_api", "per_user", 2) or 2)
        if self.active.get(uid, 0) >= lim and not self.hub.is_admin(uid):
            raise StreamError(f"אפשר לצפות בעד {lim} קבצים בבת אחת.")
        self.active[uid] = self.active.get(uid, 0) + 1

    def end(self, uid: int) -> None:
        self.active[uid] = max(0, self.active.get(uid, 0) - 1)

    @staticmethod
    def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
        if not header or not header.startswith("bytes=") or size <= 0:
            return None
        spec = header[6:].split(",")[0].strip()
        a, _, b = spec.partition("-")
        try:
            if a == "":
                n = int(b)
                return max(0, size - n), size - 1
            start = int(a)
            end = int(b) if b else size - 1
        except ValueError:
            return None
        if start >= size:
            return None
        return start, min(end, size - 1)

    # ------------------------------------------------------------------ format check
    async def probe(self, source_id: int) -> dict:
        """The codecs of a file, from its first megabytes (kept). -> {video, audio[], subs[], browser_ok, why}."""
        r = self.db.one("SELECT info FROM stream_probe WHERE source_id=?", (source_id,))
        if r:
            return json.loads(r["info"])
        c, m, size, name = await self.locate(source_id)
        from .media import mtproto
        head = b"".join([b async for b in mtproto.iter_range(c, m.media, 0, min(size, 3 * 2**20) - 1)])
        info = await probe_bytes(head, name)
        self.db.x("INSERT OR REPLACE INTO stream_probe(source_id,info,at) VALUES(?,?,?)",
                  (source_id, json.dumps(info), time.time()), mark_dirty=False)
        return info

    # ------------------------------------------------------------------ external players
    @staticmethod
    def intents(url: str, title: str, subs_url: str = "") -> dict:
        """Android intents: MX Player (free and pro) and VLC (VLC also gets the subtitles)."""
        u = urllib.parse.urlsplit(url)
        rest = url[len(u.scheme) + 3:] if u.scheme else url
        t = urllib.parse.quote(title or "")

        def intent(pkg: str, extra: str = "") -> str:
            return (f"intent://{rest}#Intent;scheme={u.scheme or 'https'};type=video/*;package={pkg};S.title={t};"
                    f"{extra}end")
        vlc_extra = f"S.subtitles_location={urllib.parse.quote(subs_url, safe='')};" if subs_url else ""
        return {"mx": intent("com.mxtech.videoplayer.ad"), "mx_pro": intent("com.mxtech.videoplayer.pro"),
                "vlc": intent("org.videolan.vlc", vlc_extra)}

    # ------------------------------------------------------------------ 🚩 / ✏️
    def rename(self, uid: int, movie_id: int, title: str) -> dict:
        title = (title or "").strip()[:200]
        if len(title) < 2:
            raise StreamError("כתבו שם")
        m = self.db.one("SELECT title FROM movies WHERE id=?", (movie_id,))
        if not m:
            raise StreamError("הכותר לא נמצא")
        if self.hub.is_admin(uid):
            prev = self.db.one("SELECT prev FROM manual_titles WHERE movie_id=?", (movie_id,))
            self.db.x("INSERT OR REPLACE INTO manual_titles(movie_id,title,prev,by_uid,at) VALUES(?,?,?,?,?)",
                      (movie_id, title, prev["prev"] if prev else m["title"], uid, time.time()))
            self.db.x("UPDATE movies SET title=? WHERE id=?", (title, movie_id))
            self.hub.movies._home_hit = None
            return {"ok": True, "applied": True}
        self.db.x("INSERT OR IGNORE INTO review_queue(kind,chat_id,msg_id,name,guess,score,reasons,movie_id,created) "
                  "VALUES('rename',?,?,?,?,0,?,?,?)", (uid, int(time.time() * 1000) % 2**31, m["title"], title,
                                                       json.dumps(["הצעה של משתמש לשם אחר"], ensure_ascii=False), movie_id, time.time()))
        return {"ok": True, "applied": False}

    def undo_rename(self, uid: int, movie_id: int) -> dict:
        if not self.hub.is_admin(uid):
            raise StreamError("למנהלים בלבד")
        r = self.db.one("SELECT prev FROM manual_titles WHERE movie_id=?", (movie_id,))
        if not r:
            raise StreamError("אין שינוי לבטל")
        self.db.x("DELETE FROM manual_titles WHERE movie_id=?", (movie_id,))
        self.db.x("UPDATE movies SET title=? WHERE id=?", (r["prev"], movie_id))
        self.hub.movies._home_hit = None
        return {"ok": True, "title": r["prev"]}

    def manual(self, movie_id: int) -> str:
        r = self.db.one("SELECT title FROM manual_titles WHERE movie_id=?", (movie_id,))
        return r["title"] if r else ""


async def probe_bytes(head: bytes, name: str = "") -> dict:
    """ffprobe on the first bytes of a file (from stdin)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:stream_tags=language",
            "-of", "json", "-i", "pipe:0", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(head), 30)
        data = json.loads(out.decode() or "{}")
    except (OSError, asyncio.TimeoutError, ValueError) as e:
        log.info("probe: %s", e)
        data = {}
    video, audio, subs = "", [], []
    w = h = 0
    for st in data.get("streams") or []:
        t, cn = st.get("codec_type"), (st.get("codec_name") or "").lower()
        if t == "video" and not video and cn not in ("mjpeg", "png"):
            video, w, h = cn, int(st.get("width") or 0), int(st.get("height") or 0)
        elif t == "audio":
            audio.append({"codec": cn, "lang": (st.get("tags") or {}).get("language", "")})
        elif t == "subtitle":
            subs.append({"codec": cn, "lang": (st.get("tags") or {}).get("language", "")})
    why = []
    if video and video not in BROWSER_VIDEO:
        why.append("hevc" if video in ("hevc", "h265") else video)
    bad_audio = [a["codec"] for a in audio if a["codec"] not in BROWSER_AUDIO]
    if audio and len(bad_audio) == len(audio):
        why += bad_audio[:1]
    container = (name or "").rsplit(".", 1)[-1].lower() if "." in (name or "") else ""
    return {"video": video, "audio": audio, "subs": subs, "width": w, "height": h, "container": container,
            "browser_ok": not why and bool(video), "why": why, "known": bool(data.get("streams"))}
