"""Wave 5: music extras. Each function checks its own switch (features.on).

Library and lists: user_playlists (make / rename / add / remove / reorder), playlist_sort, playlist_stats, playlist_share,
  collab_playlist, song_in_playlists, quick_add_playlist, song_tags, song_bookmarks, liked_songs, recently_played
Discovery: top_charts_il, music_home_rows, daily_mix, discover_weekly, listen_stats, song_of_week, follow_artist,
  radio_mode, autoplay_similar, mood_playlists, ai_playlist, lyrics_search, lyrics_translate, song_info_card
Admin: duplicate_songs, failed_songs_log, replace_song_file
Names: song_title_clean, artist_hebrew_sort
"""
from __future__ import annotations

import json
import random
import asyncio
import re
import secrets
import time
import unicodedata

from .. import features
from . import match

SCHEMA = """
CREATE TABLE IF NOT EXISTS music_peaks(track_id INTEGER PRIMARY KEY, peaks TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS music_plays(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, track_id INTEGER NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_mplays_ts ON music_plays(ts);
CREATE INDEX IF NOT EXISTS idx_mplays_user ON music_plays(user_id, ts);
CREATE TABLE IF NOT EXISTS artist_follows(user_id INTEGER NOT NULL, artist TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(user_id, artist));
CREATE TABLE IF NOT EXISTS song_tags(user_id INTEGER NOT NULL, track_id INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(user_id, track_id, tag));
CREATE TABLE IF NOT EXISTS song_bookmarks(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, track_id INTEGER NOT NULL,
  sec INTEGER NOT NULL, label TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS playlist_shares(token TEXT PRIMARY KEY, playlist_id INTEGER NOT NULL, owner INTEGER NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS playlist_members(playlist_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(playlist_id, user_id));
CREATE TABLE IF NOT EXISTS lyrics_tr(track_id INTEGER PRIMARY KEY, data TEXT NOT NULL, ts REAL NOT NULL);
"""
CLEAN_RX = re.compile(r"\s*[\(\[](official\s*(music\s*)?(video|audio|lyric[s]?\s*video|visualizer)|lyrics?|clip\s*officiel|"
                      r"hd|hq|4k|audio|video\s*clip|קליפ\s*רשמי|הקליפ\s*הרשמי|official)[\)\]]\s*", re.I)
NIQQUD = re.compile(r"[֑-ׇ]")
MOODS = {"run": ("🏃 לריצה", "workout running"), "study": ("📚 ללימודים", "study focus"), "chill": ("🌙 שקט", "chill relax"),
         "party": ("🎉 מסיבה", "party hits"), "drive": ("🚗 לנסיעה", "road trip"), "israeli": ("🇮🇱 ישראלי", "israeli hits")}
TAG_MAX = 20


def on(k: str) -> bool:
    return features.on(k)


def clean_title(t: str) -> str:
    """song_title_clean: "(Official Video)", "[Lyrics]" and the like leave the name (the original stays in the DB)."""
    if not on("song_title_clean") or not t:
        return t
    out = CLEAN_RX.sub(" ", t)
    out = re.sub(r"\s*[-|]\s*(official\s+video|קליפ רשמי)\s*$", "", out, flags=re.I)
    return " ".join(out.split()) or t


def sort_key(s: str) -> str:
    """artist_hebrew_sort: no niqqud, quotes or leading "ה" of the definite article mixing the order."""
    s = NIQQUD.sub("", unicodedata.normalize("NFC", s or "")).strip().lower()
    s = re.sub(r"[\"'׳״`.\-_(]", "", s)
    return s


class MusicExtras:
    def __init__(self, music):
        self.m = music
        self.db = music.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()

    # ------------------------------------------------------------ plays and the rows built from them
    def record_play(self, uid: int, tid: int) -> None:
        self.db.x("INSERT INTO music_plays(user_id,track_id,ts) VALUES(?,?,?)", (uid, tid, time.time()), mark_dirty=False)

    def _tracks(self, ids: list[int], uid: int | None) -> list[dict]:
        if not ids:
            return []
        rows = {r["id"]: r for r in self.db.q(f"SELECT * FROM music_tracks WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
        return [self.view(rows[i], uid) for i in ids if i in rows]

    def view(self, r, uid: int | None) -> dict:
        v = self.m.view(r, uid)
        v["title"] = clean_title(v["title"])
        return v

    def chart(self, days: int = 7, limit: int = 20, uid: int | None = None) -> list[dict]:
        rows = self.db.q("SELECT track_id, COUNT(DISTINCT user_id)*3 + COUNT(*) score FROM music_plays WHERE ts>? GROUP BY track_id "
                         "ORDER BY score DESC LIMIT ?", (time.time() - days * 86400, limit))
        return self._tracks([r["track_id"] for r in rows], uid)

    def most_played(self, uid: int, limit: int = 20) -> list[dict]:
        rows = self.db.q("SELECT track_id, COUNT(*) c FROM music_plays WHERE user_id=? AND ts>? GROUP BY track_id ORDER BY c DESC LIMIT ?",
                         (uid, time.time() - 60 * 86400, limit))
        return self._tracks([r["track_id"] for r in rows], uid)

    def _top_artists(self, uid: int, n: int = 8) -> list[str]:
        rows = self.db.q("SELECT t.artist, COUNT(*) c FROM music_plays p JOIN music_tracks t ON t.id=p.track_id WHERE p.user_id=? "
                         "AND t.artist!='' GROUP BY t.artist ORDER BY c DESC LIMIT ?", (uid, n))
        liked = self.db.q("SELECT DISTINCT t.artist FROM music_likes l JOIN music_tracks t ON t.id=l.track_id WHERE l.user_id=? LIMIT 20", (uid,))
        return list(dict.fromkeys([r["artist"] for r in rows] + [r["artist"] for r in liked]))[:n * 2]

    def daily_mix(self, uid: int, limit: int = 25) -> list[dict]:
        """daily_mix: songs of the artists you play and like, shuffled with a seed of the day (same all day)."""
        arts = self._top_artists(uid)
        if not arts:
            return []
        rows = self.db.q(f"SELECT id FROM music_tracks WHERE status='ready' AND artist IN ({','.join('?' * len(arts))})", tuple(arts))
        ids = [r["id"] for r in rows]
        random.Random(f"{uid}:{time.strftime('%Y-%m-%d')}").shuffle(ids)
        return self._tracks(ids[:limit], uid)

    def discover(self, uid: int, limit: int = 10) -> list[dict]:
        """discover_weekly: what people with a similar taste played, that you never played (new every week)."""
        mine = {r["track_id"] for r in self.db.q("SELECT DISTINCT track_id FROM music_plays WHERE user_id=?", (uid,))}
        arts = set(self._top_artists(uid, 10))
        if not arts:
            return []
        peers = self.db.q(f"SELECT DISTINCT p.user_id FROM music_plays p JOIN music_tracks t ON t.id=p.track_id WHERE p.user_id<>? AND "
                          f"t.artist IN ({','.join('?' * len(arts))}) LIMIT 50", (uid, *arts))
        score: dict[int, int] = {}
        for p in peers:
            for r in self.db.q("SELECT track_id, COUNT(*) c FROM music_plays WHERE user_id=? GROUP BY track_id", (p["user_id"],)):
                if r["track_id"] not in mine:
                    score[r["track_id"]] = score.get(r["track_id"], 0) + r["c"]
        ids = sorted(score, key=lambda k: -score[k])[:60]
        random.Random(f"{uid}:{time.strftime('%Y-%W')}").shuffle(ids)
        return self._tracks(ids[:limit], uid)

    def stats(self, uid: int, days: int = 30) -> dict:
        r = self.db.q("SELECT t.artist, COUNT(*) c, SUM(t.duration) d FROM music_plays p JOIN music_tracks t ON t.id=p.track_id "
                      "WHERE p.user_id=? AND p.ts>? GROUP BY t.artist ORDER BY c DESC", (uid, time.time() - days * 86400))
        total = sum(x["c"] for x in r)
        return {"plays": total, "minutes": round(sum((x["d"] or 0) for x in r) / 60), "top_artist": r[0]["artist"] if r else "",
                "artists": [{"artist": x["artist"], "plays": x["c"]} for x in r[:5]]}

    def song_of_week(self, uid: int | None = None) -> dict | None:
        tid = int(self.db.meta_get("music:featured", "0") or 0)
        t = self._tracks([tid], uid) if tid else []
        return t[0] if t else None

    def set_song_of_week(self, tid: int) -> None:
        self.db.meta_set("music:featured", str(int(tid)))

    def home_rows(self, uid: int) -> list[dict]:
        out = []
        if on("song_of_week"):
            s = self.song_of_week(uid)
            if s:
                out.append({"id": "sotw", "title": "⭐ השיר של השבוע", "tracks": [s]})
        if on("daily_mix"):
            t = self.daily_mix(uid)
            if len(t) >= 5:
                out.append({"id": "mix", "title": "🎧 המיקס היומי שלך", "tracks": t})
        if on("discover_weekly"):
            t = self.discover(uid)
            if len(t) >= 3:
                out.append({"id": "discover", "title": "🧭 גילויים לשבוע הזה", "tracks": t})
        if on("music_home_rows"):
            t = self.most_played(uid)
            if len(t) >= 3:
                out.append({"id": "most", "title": "🔁 מה ששמעת הכי הרבה", "tracks": t})
            liked = [self.view(r, uid) for r in self.db.q("SELECT t.* FROM music_likes l JOIN music_tracks t ON t.id=l.track_id "
                                                         "WHERE l.user_id=? ORDER BY l.added DESC LIMIT 20", (uid,))]
            if len(liked) >= 3:
                out.append({"id": "liked", "title": "❤️ שירים שאהבתי", "tracks": liked})
        if on("top_charts_il"):
            t = self.chart(7, 20, uid)
            if len(t) >= 3:
                out.append({"id": "chart", "title": "📊 המצעד של הבוט השבוע", "tracks": t, "rank": True})
        return out

    # ------------------------------------------------------------ follow artist
    def follow(self, uid: int, artist: str, val: bool) -> bool:
        a = (artist or "").strip()[:200]
        if not a:
            raise ValueError("אין אמן")
        if val:
            self.db.x("INSERT OR IGNORE INTO artist_follows(user_id,artist,ts) VALUES(?,?,?)", (uid, a, time.time()))
        else:
            self.db.x("DELETE FROM artist_follows WHERE user_id=? AND artist=?", (uid, a))
        return val

    def follows(self, uid: int, artist: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM artist_follows WHERE user_id=? AND artist=?", (uid, artist)))

    def new_for_followers(self) -> list[tuple[int, str]]:
        """Songs that became ready since the last check, for the users who follow their artist."""
        last = float(self.db.meta_get("music:follow_ts", "0") or 0)
        now = time.time()
        rows = self.db.q("SELECT id, title, artist FROM music_tracks WHERE status='ready' AND ready_at>? AND ready_at<=?", (last, now))
        self.db.meta_set("music:follow_ts", str(now))
        if not last:
            return []
        out = []
        for r in rows:
            for f in self.db.q("SELECT user_id FROM artist_follows WHERE artist=?", (r["artist"],)):
                out.append((f["user_id"], f"🎵 שיר חדש של {r['artist']} בספרייה: {clean_title(r['title'])}\n/start sg_{r['id']}"))
        return out

    # ------------------------------------------------------------ waveform_seek
    async def peaks(self, tid: int, n: int = 120) -> list[int]:
        """The sound wave of a song: n numbers 0..100, computed once with ffmpeg (from Telegram's address, never logged) and kept."""
        r = self.db.one("SELECT peaks FROM music_peaks WHERE track_id=?", (tid,))
        if r:
            return json.loads(r["peaks"])
        from .service import MusicError
        try:
            row = self.m.row(tid)
            if row["status"] != "ready":
                raise ValueError("השיר עוד לא מוכן")
            url, _ = await self.m.tg_url(row)
        except MusicError as e:
            raise ValueError(str(e)) from None
        try:
            proc = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "quiet", "-i", url, "-ac", "1", "-ar", "400",
                                                        "-f", "s16le", "-", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError:
            raise ValueError("ffmpeg לא מותקן בשרת") from None
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), 90)
        except asyncio.TimeoutError:
            proc.kill()
            raise ValueError("חישוב הגל לקח יותר מדי זמן") from None
        pk = peaks_of(raw, n)
        if not pk:
            raise ValueError("לא הצלחתי לקרוא את השיר")
        self.db.x("INSERT OR REPLACE INTO music_peaks(track_id,peaks) VALUES(?,?)", (tid, json.dumps(pk)), mark_dirty=False)
        return pk

    # ------------------------------------------------------------ user playlists
    def _owns(self, uid: int, pid: int, edit: bool = True) -> None:
        p = self.db.one("SELECT user_id FROM music_playlists WHERE id=?", (pid,))
        if not p:
            raise ValueError("הפלייליסט לא נמצא")
        if p["user_id"] == uid:
            return
        if on("collab_playlist") and self.db.one("SELECT 1 FROM playlist_members WHERE playlist_id=? AND user_id=?", (pid, uid)):
            return
        raise ValueError("אין לך הרשאה לפלייליסט הזה")

    def create(self, uid: int, name: str) -> int:
        if not on("user_playlists"):
            raise ValueError("התכונה כבויה כרגע")
        name = " ".join(str(name).split())[:60] or "הפלייליסט שלי"
        return self.db.x("INSERT INTO music_playlists(user_id,name,created) VALUES(?,?,?)", (uid, name, time.time()))

    def rename(self, uid: int, pid: int, name: str) -> None:
        self._owns(uid, pid)
        self.db.x("UPDATE music_playlists SET name=? WHERE id=?", (" ".join(str(name).split())[:60] or "פלייליסט", pid))

    def add(self, uid: int, pid: int, tid: int) -> int:
        self._owns(uid, pid)
        if self.db.one("SELECT 1 FROM music_playlist_items WHERE playlist_id=? AND track_id=?", (pid, tid)):
            return 0
        pos = (self.db.one("SELECT MAX(pos) p FROM music_playlist_items WHERE playlist_id=?", (pid,))["p"] or 0) + 1
        self.db.x("INSERT INTO music_playlist_items(playlist_id,pos,track_id) VALUES(?,?,?)", (pid, pos, tid))
        self.db.meta_set(f"music:lastpl:{uid}", str(pid))
        return pos

    def remove(self, uid: int, pid: int, tid: int) -> None:
        self._owns(uid, pid)
        self.db.x("DELETE FROM music_playlist_items WHERE playlist_id=? AND track_id=?", (pid, tid))

    def reorder(self, uid: int, pid: int, order: list[int]) -> None:
        """playlist_drag_order: the new order of track ids (positions are rewritten in one transaction)."""
        self._owns(uid, pid)
        have = [r["track_id"] for r in self.db.q("SELECT track_id FROM music_playlist_items WHERE playlist_id=? ORDER BY pos", (pid,))]
        order = [t for t in order if t in have] + [t for t in have if t not in order]
        with self.db._lock:
            self.db.conn.execute("DELETE FROM music_playlist_items WHERE playlist_id=?", (pid,))
            self.db.conn.executemany("INSERT INTO music_playlist_items(playlist_id,pos,track_id) VALUES(?,?,?)",
                                     [(pid, i + 1, t) for i, t in enumerate(order)])
            self.db.conn.commit()

    def items(self, uid: int, pid: int, sort: str = "") -> dict:
        p = self.db.one("SELECT * FROM music_playlists WHERE id=?", (pid,))
        if not p:
            raise ValueError("הפלייליסט לא נמצא")
        if p["user_id"] != uid and not self.db.one("SELECT 1 FROM playlist_members WHERE playlist_id=? AND user_id=?", (pid, uid)):
            raise ValueError("אין לך גישה לפלייליסט הזה")
        rows = self.db.q("SELECT t.*, i.pos FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id WHERE i.playlist_id=? "
                         "ORDER BY i.pos", (pid,))
        tracks = [dict(self.view(r, uid), pos=r["pos"]) for r in rows]
        if on("playlist_sort") and sort in ("name", "artist", "duration", "added"):
            sk = sort_key if on("artist_hebrew_sort") else (lambda v: (v or "").lower())
            key = {"name": lambda t: sk(t["title"]), "artist": lambda t: sk(t["artist"]),
                   "duration": lambda t: t["duration"], "added": lambda t: -t["pos"]}[sort]
            tracks.sort(key=key)
        out = {"id": pid, "name": p["name"], "owner": p["user_id"] == uid, "tracks": tracks}
        if on("playlist_stats"):
            out["stats"] = {"count": len(tracks), "minutes": round(sum(t["duration"] for t in tracks) / 60)}
        if on("collab_playlist"):
            out["members"] = self.db.one("SELECT COUNT(*) c FROM playlist_members WHERE playlist_id=?", (pid,))["c"]
        return out

    def mine(self, uid: int) -> list[dict]:
        rows = self.db.q("SELECT p.id, p.name, p.user_id=? own, (SELECT COUNT(*) FROM music_playlist_items i WHERE i.playlist_id=p.id) n "
                         "FROM music_playlists p WHERE p.user_id=? OR p.id IN (SELECT playlist_id FROM playlist_members WHERE user_id=?) "
                         "ORDER BY p.created DESC", (uid, uid, uid))
        return [dict(r) for r in rows]

    def containing(self, uid: int, tid: int) -> list[dict]:
        rows = self.db.q("SELECT p.id, p.name FROM music_playlists p JOIN music_playlist_items i ON i.playlist_id=p.id WHERE i.track_id=? "
                         "AND (p.user_id=? OR p.id IN (SELECT playlist_id FROM playlist_members WHERE user_id=?))", (tid, uid, uid))
        return [dict(r) for r in rows]

    def last_playlist(self, uid: int) -> int:
        return int(self.db.meta_get(f"music:lastpl:{uid}", "0") or 0)

    def share(self, uid: int, pid: int) -> str:
        self._owns(uid, pid)
        r = self.db.one("SELECT token FROM playlist_shares WHERE playlist_id=?", (pid,))
        if r:
            return r["token"]
        tok = secrets.token_urlsafe(8)
        self.db.x("INSERT INTO playlist_shares(token,playlist_id,owner,ts) VALUES(?,?,?,?)", (tok, pid, uid, time.time()))
        return tok

    def shared(self, token: str) -> dict:
        r = self.db.one("SELECT * FROM playlist_shares WHERE token=?", (token,))
        if not r:
            raise ValueError("הקישור לא תקף")
        p = self.db.one("SELECT name FROM music_playlists WHERE id=?", (r["playlist_id"],))
        rows = self.db.q("SELECT t.* FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id WHERE i.playlist_id=? ORDER BY i.pos",
                         (r["playlist_id"],))
        return {"name": p["name"] if p else "", "playlist_id": r["playlist_id"], "rows": rows}

    def save_shared(self, uid: int, token: str) -> int:
        s = self.shared(token)
        pid = self.db.x("INSERT INTO music_playlists(user_id,name,source,source_id,created) VALUES(?,?,?,?,?)",
                        (uid, s["name"][:60], "shared", token, time.time()))
        for i, r in enumerate(s["rows"]):
            self.db.x("INSERT INTO music_playlist_items(playlist_id,pos,track_id) VALUES(?,?,?)", (pid, i + 1, r["id"]))
        return pid

    def join(self, uid: int, token: str) -> int:
        """collab_playlist: the shared link with "join" makes you an editor of the same list."""
        s = self.shared(token)
        self.db.x("INSERT OR IGNORE INTO playlist_members(playlist_id,user_id) VALUES(?,?)", (s["playlist_id"], uid))
        return s["playlist_id"]

    # ------------------------------------------------------------ tags and bookmarks
    def tag(self, uid: int, tid: int, tag: str, val: bool = True) -> list[str]:
        tag = " ".join(str(tag).split())[:TAG_MAX]
        if not tag:
            raise ValueError("תגית ריקה")
        if val:
            self.db.x("INSERT OR IGNORE INTO song_tags(user_id,track_id,tag) VALUES(?,?,?)", (uid, tid, tag))
        else:
            self.db.x("DELETE FROM song_tags WHERE user_id=? AND track_id=? AND tag=?", (uid, tid, tag))
        return self.tags(uid, tid)

    def tags(self, uid: int, tid: int | None = None) -> list[str]:
        if tid:
            return [r["tag"] for r in self.db.q("SELECT tag FROM song_tags WHERE user_id=? AND track_id=? ORDER BY tag", (uid, tid))]
        return [r["tag"] for r in self.db.q("SELECT DISTINCT tag FROM song_tags WHERE user_id=? ORDER BY tag", (uid,))]

    def by_tag(self, uid: int, tag: str) -> list[dict]:
        rows = self.db.q("SELECT t.* FROM song_tags g JOIN music_tracks t ON t.id=g.track_id WHERE g.user_id=? AND g.tag=?", (uid, tag))
        return [self.view(r, uid) for r in rows]

    def bookmark(self, uid: int, tid: int, sec: int, label: str = "") -> list[dict]:
        if self.db.one("SELECT COUNT(*) c FROM song_bookmarks WHERE user_id=? AND track_id=?", (uid, tid))["c"] >= 30:
            raise ValueError("עד 30 סימניות לשיר")
        self.db.x("INSERT INTO song_bookmarks(user_id,track_id,sec,label) VALUES(?,?,?,?)", (uid, tid, max(0, int(sec)), " ".join(label.split())[:40]))
        return self.bookmarks(uid, tid)

    def bookmarks(self, uid: int, tid: int) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, sec, label FROM song_bookmarks WHERE user_id=? AND track_id=? ORDER BY sec", (uid, tid))]

    def del_bookmark(self, uid: int, bid: int) -> None:
        self.db.x("DELETE FROM song_bookmarks WHERE id=? AND user_id=?", (bid, uid))

    # ------------------------------------------------------------ catalog-powered (Deezer / LRCLIB / AI)
    async def radio(self, uid: int, artist_id: int | None = None, tid: int | None = None) -> list[dict]:
        """radio_mode / autoplay_similar: Deezer's radio of the artist (or of the song's artist)."""
        dz = self.m.dz
        if tid and not artist_id:
            r = self.db.one("SELECT deezer_id, artist FROM music_tracks WHERE id=?", (tid,))
            if r and r["deezer_id"]:
                try:
                    tr = await dz.get(f"/track/{r['deezer_id']}")
                    artist_id = (tr.get("artist") or {}).get("id")
                except Exception:  # noqa: BLE001
                    artist_id = None
            if not artist_id and r and r["artist"]:
                found = await dz.search_artists(r["artist"], 1)
                artist_id = found[0]["id"] if found else None
        if not artist_id:
            return []
        try:
            res = await dz.get(f"/artist/{int(artist_id)}/radio", {"limit": 40})
        except Exception:  # noqa: BLE001
            return []
        from .deezer import track as track_card
        return self.m.annotate([track_card(x) for x in res.get("data", [])], uid)

    async def mood(self, uid: int, mood: str) -> list[dict]:
        if mood not in MOODS:
            return []
        return await self.m.dz.search_playlists(MOODS[mood][1], 8)

    async def info(self, tid: int) -> dict:
        r = self.db.one("SELECT * FROM music_tracks WHERE id=?", (tid,))
        if not r:
            raise ValueError("השיר לא נמצא")
        out = {"title": clean_title(r["title"]), "artist": r["artist"], "album": r["album"], "duration": r["duration"], "plays": r["plays"]}
        if r["deezer_id"]:
            try:
                d = await self.m.dz.get(f"/track/{r['deezer_id']}")
                out.update(bpm=round(d.get("bpm") or 0) or None, release=d.get("release_date") or "", explicit=bool(d.get("explicit_lyrics")),
                           album=(d.get("album") or {}).get("title") or r["album"])
            except Exception:  # noqa: BLE001 - what we know locally
                pass
        return out

    async def lyrics_search(self, q: str, uid: int | None = None) -> list[dict]:
        """lyrics_search: a line you remember -> the song (LRCLIB full text search, then the catalog)."""
        q = " ".join(q.split())[:120]
        if len(q) < 4:
            return []
        try:
            r = await self.m.http.get("https://lrclib.net/api/search", params={"q": q}, timeout=15,
                                      headers={"User-Agent": "tg-free-hub (https://github.com)"})
            hits = r.json() if r.status_code == 200 else []
        except Exception:  # noqa: BLE001
            return []
        out = []
        for h in hits[:6]:
            name = f"{h.get('artistName', '')} {h.get('trackName', '')}".strip()
            if not name:
                continue
            try:
                found = await self.m.dz.search_tracks(name, 1)
            except Exception:  # noqa: BLE001
                found = []
            if found:
                out.append(found[0])
        return self.m.annotate(out, uid)

    async def translate(self, tid: int, lines: list[str]) -> list[str]:
        """lyrics_translate: line by line into Hebrew (once per song, then from the cache)."""
        c = self.db.one("SELECT data FROM lyrics_tr WHERE track_id=?", (tid,))
        if c:
            return json.loads(c["data"])
        lines = [str(x)[:200] for x in lines[:120]]
        if not lines:
            return []
        prompt = ("תרגם לעברית שורה אחר שורה. החזר JSON בלבד: מערך של מחרוזות באותו אורך ובאותו סדר. "
                  "שורה שכבר בעברית או ריקה תחזור כמו שהיא.\n" + json.dumps(lines, ensure_ascii=False))
        res = await self.m.hub.router.chat([{"role": "user", "content": prompt}], max_tokens=3000)
        m = re.search(r"\[.*\]", res.text or "", re.S)
        out = json.loads(m.group(0)) if m else []
        if not isinstance(out, list) or len(out) != len(lines):
            raise ValueError("התרגום לא הצליח. נסו שוב.")
        out = [str(x) for x in out]
        self.db.x("INSERT OR REPLACE INTO lyrics_tr(track_id,data,ts) VALUES(?,?,?)", (tid, json.dumps(out, ensure_ascii=False), time.time()))
        return out

    async def ai_playlist(self, uid: int, text: str) -> dict:
        """ai_playlist: a free description -> songs from the AI -> found in the catalog -> a playlist of the user."""
        text = " ".join(text.split())[:300]
        if len(text) < 3:
            raise ValueError("תארו איזה פלייליסט אתם רוצים")
        prompt = ("הצע 15 שירים קיימים שמתאימים לתיאור הבא. החזר JSON בלבד: מערך של אובייקטים {\"artist\":..., \"title\":...}.\n"
                  f"התיאור: {text}")
        res = await self.m.hub.router.chat([{"role": "user", "content": prompt}], max_tokens=1500)
        m = re.search(r"\[.*\]", res.text or "", re.S)
        try:
            songs = json.loads(m.group(0)) if m else []
        except ValueError:
            songs = []
        found = []
        for s in songs[:20]:
            if not isinstance(s, dict):
                continue
            try:
                hit = await self.m.dz.search_tracks(f"{s.get('artist', '')} {s.get('title', '')}", 1)
            except Exception:  # noqa: BLE001
                hit = []
            if hit:
                found.append(hit[0])
        if not found:
            raise ValueError("לא מצאתי שירים לתיאור הזה. נסו לנסח אחרת.")
        pid = self.db.x("INSERT INTO music_playlists(user_id,name,source,created) VALUES(?,?,?,?)", (uid, ("✨ " + text)[:60], "ai", time.time()))
        for i, t in enumerate(found):
            row = self.m.upsert_deezer(t)
            self.db.x("INSERT OR IGNORE INTO music_playlist_items(playlist_id,pos,track_id) VALUES(?,?,?)", (pid, i + 1, row["id"]))
        return {"id": pid, "count": len(found)}

    # ------------------------------------------------------------ admin
    def duplicates(self) -> list[dict]:
        rows = self.db.q("SELECT key, COUNT(*) c FROM music_tracks WHERE key!='' GROUP BY key HAVING c>1 ORDER BY c DESC LIMIT 100")
        out = []
        for r in rows:
            ts = self.db.q("SELECT id, title, artist, status, plays, size FROM music_tracks WHERE key=? ORDER BY (status='ready') DESC, plays DESC",
                           (r["key"],))
            out.append({"key": r["key"], "tracks": [dict(t) for t in ts]})
        return out

    def merge(self, key: str) -> int:
        """Keeps the best copy (ready, most played); likes, playlists and history move to it; the rest are deleted."""
        ts = self.db.q("SELECT id FROM music_tracks WHERE key=? ORDER BY (status='ready') DESC, plays DESC, id", (key,))
        if len(ts) < 2:
            return 0
        keep, rest = ts[0]["id"], [t["id"] for t in ts[1:]]
        with self.db._lock:
            c = self.db.conn
            for old in rest:
                for tbl, col in (("music_likes", "track_id"), ("music_recent", "track_id"), ("music_downloads", "track_id"),
                                 ("song_tags", "track_id")):
                    c.execute(f"UPDATE OR IGNORE {tbl} SET {col}=? WHERE {col}=?", (keep, old))
                c.execute("UPDATE OR IGNORE music_playlist_items SET track_id=? WHERE track_id=?", (keep, old))
                c.execute("UPDATE music_plays SET track_id=? WHERE track_id=?", (keep, old))
                c.execute("DELETE FROM music_tracks WHERE id=?", (old,))
            c.commit()
        return len(rest)

    def failed(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, title, artist, error, added FROM music_tracks WHERE status='failed' ORDER BY added DESC LIMIT 100")]

    def retry(self, tid: int) -> None:
        self.db.x("UPDATE music_tracks SET status='new', error='' WHERE id=? AND status='failed'", (tid,))

    def replace_file(self, tid: int, audio: dict, chat_id: int, message_id: int) -> dict:
        """replace_song_file: the admin sends the right file with /replace <id>; the song points to it from now on."""
        r = self.db.one("SELECT id FROM music_tracks WHERE id=?", (tid,))
        if not r:
            raise ValueError("אין שיר עם המזהה הזה")
        self.db.x("UPDATE music_tracks SET file_id=?, file_unique_id=?, chat_id=?, message_id=?, size=?, mime=?, status='ready', "
                  "error='', ready_at=? WHERE id=?",
                  (audio.get("file_id", ""), audio.get("file_unique_id", ""), chat_id, message_id, int(audio.get("file_size") or 0),
                   audio.get("mime_type", ""), time.time(), tid))
        return {"id": tid}


def norm_key(artist: str, title: str) -> str:
    return match.key(artist, title)


def peaks_of(raw: bytes, n: int = 120) -> list[int]:
    """16-bit mono samples -> n bars 0..100 (the loudest point of each slice, scaled to the loudest bar)."""
    import array
    a = array.array("h")
    a.frombytes(raw[: len(raw) - len(raw) % 2])
    if len(a) < n:
        return []
    step = len(a) / n
    bars = [max(abs(v) for v in a[int(i * step):int((i + 1) * step)] or [0]) for i in range(n)]
    top = max(bars) or 1
    return [round(b * 100 / top) for b in bars]
