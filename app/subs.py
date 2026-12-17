"""Subtitles (2.33.0, section 12). Never burned into a video: a file, or a track that can be switched on and off.

Hebrew, in this order:
  1. the link's own subtitles (downloads from links: dl_extras)
  2. Wizdom, by the IMDb id (TMDB external_ids when the title has none)
  3. subtitle groups in Telegram (subs_groups): the account asks "#תרגום <name>" and collects the files
  4. OpenSubtitles, the free use only: a free account (10 a day) or 5 per address without one; when the quota is
     over the user is told and the other sources are used
Other languages: the link's subtitles, then OpenSubtitles.

The best match for the file's version (release name) comes first. Every subtitle file that was found is kept in 💬
of the storage group, and taken from there the next time (the key: title + version + language).
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
import zipfile

from . import features

log = logging.getLogger("subs")

SCHEMA = """
CREATE TABLE IF NOT EXISTS subs_cache(          -- subtitle files kept in 💬 (or by file id)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  movie_id INTEGER NOT NULL,
  season INTEGER NOT NULL DEFAULT 0,
  episode INTEGER NOT NULL DEFAULT 0,
  lang TEXT NOT NULL,
  version TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL DEFAULT '',
  file_id TEXT NOT NULL DEFAULT '',
  chat_id INTEGER NOT NULL DEFAULT 0,
  msg_id INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL,
  UNIQUE(movie_id, season, episode, lang, version, source)
);
"""
SUB_EXT = (".srt", ".ass", ".ssa", ".vtt", ".sub")
TOKENS = re.compile(r"[a-z0-9]+")
NOISE = {"mkv", "mp4", "avi", "srt", "he", "heb", "hebrew", "sub", "subs"}


class SubsError(Exception):
    """Safe to show (Hebrew)."""


def tokens(name: str) -> set[str]:
    return {t for t in TOKENS.findall((name or "").lower()) if t not in NOISE and len(t) > 1}


def version_score(file_name: str, sub_version: str) -> float:
    """How well a subtitle's version fits the video file (release group, source, resolution, codec)."""
    a, b = tokens(file_name), tokens(sub_version)
    if not a or not b:
        return 0.0
    inter = a & b
    s = len(inter) / max(1, len(a | b))
    for strong in ("web", "dl", "webrip", "bluray", "brrip", "hdtv", "x264", "x265", "hevc", "1080p", "720p", "2160p"):
        if strong in inter:
            s += 0.05
    grp_a = re.search(r"-([a-z0-9]+)$", re.sub(r"\.\w{2,4}$", "", (file_name or "").lower()))
    grp_b = re.search(r"-([a-z0-9]+)$", (sub_version or "").lower())
    if grp_a and grp_b and grp_a.group(1) == grp_b.group(1):
        s += 0.4
    return round(s, 3)


def to_text(data: bytes) -> str:
    """Bytes of a subtitle file -> text (UTF-8, or the Hebrew Windows code page old files use)."""
    for enc in ("utf-8-sig", "cp1255", "iso-8859-8", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def unpack(data: bytes, name: str = "") -> list[tuple[str, bytes]]:
    """A zip (Wizdom, groups) -> its subtitle files. Anything else is one file."""
    if data[:2] == b"PK":
        out = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for n in z.namelist():
                    if n.lower().endswith(SUB_EXT) and not n.startswith("__MACOSX"):
                        info = z.getinfo(n)
                        if info.file_size < 5 * 2**20:
                            out.append((n.rsplit("/", 1)[-1], z.read(n)))
        except zipfile.BadZipFile:
            return []
        return out
    return [(name or "sub.srt", data)]


def srt_to_vtt(text: str) -> str:
    """For the browser player: SRT -> WebVTT (the same cues)."""
    t = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if t.startswith("WEBVTT"):
        return t + "\n"
    t = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", t)
    return "WEBVTT\n\n" + t + "\n"


def ass_to_srt(text: str) -> str:
    """A simple .ass -> .srt (the dialogue lines; styles are dropped)."""
    out, n = [], 0
    for line in text.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue

        def ts(x):
            h, m, s = x.strip().split(":")
            sec, cs = (s.split(".") + ["0"])[:2]
            return f"{int(h):02d}:{int(m):02d}:{int(sec):02d},{int(cs.ljust(3, '0')[:3]):03d}"
        n += 1
        txt = re.sub(r"\{[^}]*\}", "", parts[9]).replace("\\N", "\n").replace("\\n", "\n")
        out.append(f"{n}\n{ts(parts[1])} --> {ts(parts[2])}\n{txt}\n")
    return "\n".join(out)


class Subs:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._os_token: tuple[str, float] | None = None
        self.files: dict[str, tuple[float, str, bytes]] = {}       # a short-lived handle -> (time, name, bytes)
        self._asking: dict[int, asyncio.Future] = {}

    _http = None                      # tests put a fake here

    @property
    def http(self):
        return self._http or self.hub.music.http

    # ------------------------------------------------------------------ what is being watched
    def target(self, source_id: int) -> dict:
        s = self.db.one("SELECT s.*, m.title, m.title_en, m.year, m.tmdb_id, m.type, m.imdb_id FROM movie_sources s "
                        "JOIN movies m ON m.id=s.movie_id WHERE s.id=?", (source_id,))
        if not s:
            raise SubsError("הקובץ לא נמצא.")
        return dict(s)

    async def imdb_of(self, t: dict) -> str:
        if t.get("imdb_id"):
            return t["imdb_id"]
        tm = self.hub.movies.tmdb()
        if not tm or not t.get("tmdb_id"):
            return ""
        try:
            d = await tm.get(f"/{'tv' if t['type'] == 'series' else 'movie'}/{t['tmdb_id']}/external_ids")
        except Exception:  # noqa: BLE001
            return ""
        imdb = d.get("imdb_id") or ""
        if imdb:
            self.db.x("UPDATE movies SET imdb_id=? WHERE id=?", (imdb, t["movie_id"]), mark_dirty=False)
        return imdb

    # ------------------------------------------------------------------ 💬 cache
    def cached(self, t: dict, lang: str) -> list[dict]:
        rows = self.db.q("SELECT * FROM subs_cache WHERE movie_id=? AND season=? AND episode=? AND lang=?",
                         (t["movie_id"], t["season"], t["episode"], lang))
        return [{"id": f"c{r['id']}", "version": r["version"], "source": r["source"], "name": r["name"],
                 "score": version_score(t["name"], r["version"]), "cached": True} for r in rows]

    async def keep(self, t: dict, lang: str, version: str, source: str, name: str, data: bytes) -> None:
        v = getattr(self.hub, "vault", None)
        chat_id = msg_id = 0
        file_id = ""
        if v is not None and v.ready() and v.topic("subs") and features.on("subs_store"):
            try:
                m = await v.put_bytes(name, data, f"💬 {t['title']} · {lang} · {version[:80]}", topic="subs")
                if m:
                    chat_id, msg_id = int(m["chat"]["id"]), int(m["message_id"])
                    file_id = (m.get("document") or {}).get("file_id", "")
            except Exception as e:  # noqa: BLE001
                log.info("subs to vault: %s", e)
        self.db.x("INSERT OR IGNORE INTO subs_cache(movie_id,season,episode,lang,version,source,name,file_id,chat_id,msg_id,added) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (t["movie_id"], t["season"], t["episode"], lang, version[:200], source, name[:200],
                                                     file_id, chat_id, msg_id, time.time()), mark_dirty=False)

    # ------------------------------------------------------------------ Wizdom
    async def wizdom(self, imdb: str, season: int = 0, episode: int = 0) -> list[dict]:
        if not imdb or not features.on("subs_wizdom"):
            return []
        data = None
        for url in (f"https://wizdom.xyz/api/releases/{imdb}", f"http://json.wizdom.xyz/{imdb}.json"):
            try:
                r = await self.http.get(url, timeout=20)
                if r.status_code == 200:
                    data = r.json()
                    break
            except Exception as e:  # noqa: BLE001
                log.info("wizdom %s: %s", url, e)
        if not data:
            return []
        subs = data.get("subs", data) if isinstance(data, dict) else data
        if isinstance(subs, dict):                  # a series: subs[season][episode]
            subs = (subs.get(str(season)) or {}).get(str(episode)) or [] if season else []
        out = []
        for s in subs if isinstance(subs, list) else []:
            if isinstance(s, dict) and s.get("id"):
                out.append({"id": f"w{s['id']}", "version": s.get("version") or s.get("versioname") or "", "source": "wizdom"})
        return out

    async def wizdom_get(self, sid: str) -> bytes:
        for url in (f"https://wizdom.xyz/api/files/sub/{sid}", f"http://zip.wizdom.xyz/{sid}.zip"):
            try:
                r = await self.http.get(url, timeout=30)
                if r.status_code == 200 and r.content:
                    return r.content
            except Exception as e:  # noqa: BLE001
                log.info("wizdom get: %s", e)
        raise SubsError("לא הצלחתי להוריד את הכתוביות מ-Wizdom.")

    # ------------------------------------------------------------------ OpenSubtitles (the free use only)
    def _os_headers(self) -> dict:
        key = str(features.cfg("subs_opensubtitles", "api_key", "") or "")
        h = {"Api-Key": key, "User-Agent": "TGFreeHub v2.33", "Accept": "application/json", "Content-Type": "application/json"}
        if self._os_token and self._os_token[1] > time.time():
            h["Authorization"] = "Bearer " + self._os_token[0]
        return h

    async def _os_login(self) -> None:
        user = str(features.cfg("subs_opensubtitles", "username", "") or "")
        pw = str(features.cfg("subs_opensubtitles", "password", "") or "")
        if not (user and pw) or (self._os_token and self._os_token[1] > time.time()):
            return
        try:
            r = await self.http.post("https://api.opensubtitles.com/api/v1/login", headers=self._os_headers(),
                                     content=json.dumps({"username": user, "password": pw}), timeout=20)
            tok = (r.json() or {}).get("token")
            if tok:
                self._os_token = (tok, time.time() + 23 * 3600)
        except Exception as e:  # noqa: BLE001
            log.info("opensubtitles login: %s", e)

    async def opensubtitles(self, imdb: str, lang: str, season: int = 0, episode: int = 0, query: str = "") -> list[dict]:
        if not features.on("subs_opensubtitles") or not features.cfg("subs_opensubtitles", "api_key", ""):
            return []
        params = {"languages": lang}
        if imdb:
            params["imdb_id" if not season else "parent_imdb_id"] = imdb.lstrip("t")
        elif query:
            params["query"] = query
        if season:
            params.update(season_number=season, episode_number=episode)
        import urllib.parse
        try:
            r = await self.http.get("https://api.opensubtitles.com/api/v1/subtitles?" + urllib.parse.urlencode(params),
                                    headers=self._os_headers(), timeout=20)
            data = r.json() or {}
        except Exception as e:  # noqa: BLE001
            log.info("opensubtitles: %s", e)
            return []
        out = []
        for d in data.get("data") or []:
            a = d.get("attributes") or {}
            files = a.get("files") or []
            if files:
                out.append({"id": f"o{files[0]['file_id']}", "version": a.get("release") or files[0].get("file_name") or "",
                            "source": "opensubtitles"})
        return out

    async def opensubtitles_get(self, file_id: str) -> bytes:
        await self._os_login()
        r = await self.http.post("https://api.opensubtitles.com/api/v1/download", headers=self._os_headers(),
                                 content=json.dumps({"file_id": int(file_id)}), timeout=20)
        j = r.json() or {}
        if r.status_code in (406, 429) or (j.get("remaining") is not None and int(j.get("remaining")) < 0) or not j.get("link"):
            raise SubsError("נגמרה המכסה היומית החינמית של OpenSubtitles. מחפש במקורות האחרים.")
        f = await self.http.get(j["link"], timeout=30)
        return f.content

    # ------------------------------------------------------------------ subtitle groups in Telegram
    def sub_groups(self) -> list[int]:
        try:
            return [int(x) for x in json.loads(self.db.meta_get("subs_groups", "[]") or "[]")]
        except (TypeError, ValueError):
            return []

    def set_sub_group(self, chat_id: int, on: bool) -> list[int]:
        cur = set(self.sub_groups())
        cur = cur | {int(chat_id)} if on else cur - {int(chat_id)}
        self.db.meta_set("subs_groups", json.dumps(sorted(cur)))
        return sorted(cur)

    async def from_groups(self, names: list[str], wait_first: float = 10.0, collect_for: float = 120.0,
                          sleep=asyncio.sleep) -> list[tuple[str, bytes]]:
        """subs_groups: '#תרגום <the Hebrew name>' in each group; no answer within 10 seconds -> the original name,
        then the English one. Every subtitle file that answers one of these messages is collected, late ones too,
        for about 2 minutes. Slow mode is respected (the governor waits as Telegram asks)."""
        if not features.on("subs_groups") or not self.sub_groups() or not self.hub.tguser.configured():
            return []
        tgu = self.hub.tguser
        c = await tgu.client()
        asked: dict[int, list[int]] = {}
        got: list[tuple[str, bytes]] = []
        seen: set[tuple[int, int]] = set()
        names = [n for i, n in enumerate(names) if n and n not in names[:i]][:3]

        async def collect(gid: int) -> bool:
            ent = await tgu.peer(gid)
            mine = asked.get(gid) or []
            if not mine:
                return False
            found = False
            async for m in c.iter_messages(ent, min_id=min(mine) - 1, limit=80):
                if getattr(m, "reply_to_msg_id", None) not in mine or (gid, m.id) in seen:
                    continue
                f = getattr(m, "file", None)
                name = (getattr(f, "name", "") or "") if f else ""
                if not name.lower().endswith(SUB_EXT + (".zip", ".rar")):
                    continue
                seen.add((gid, m.id))
                data = await c.download_media(m, file=bytes)
                if data:
                    got.extend(unpack(data, name))
                    found = True
            return found

        for gid in self.sub_groups():
            try:
                ent = await tgu.peer(gid)
                for i, nm in enumerate(names):
                    sent = await c.send_message(ent, f"#תרגום {nm}")
                    asked.setdefault(gid, []).append(int(sent.id))
                    await sleep(wait_first)
                    if await collect(gid):
                        break
            except Exception as e:  # noqa: BLE001 - one group failing never stops the rest
                log.info("subs group %s: %s", gid, e)
        end = time.time() + collect_for
        while time.time() < end and not got:
            await sleep(10)
            for gid in list(asked):
                try:
                    await collect(gid)
                except Exception:  # noqa: BLE001
                    pass
        return got

    # ------------------------------------------------------------------ the search
    async def search(self, source_id: int, lang: str = "he") -> list[dict]:
        t = self.target(source_id)
        out = self.cached(t, lang)
        imdb = await self.imdb_of(t)
        if lang == "he":
            out += await self.wizdom(imdb, t["season"], t["episode"])
        out += await self.opensubtitles(imdb, lang, t["season"], t["episode"], t["title_en"] or t["title"])
        for x in out:
            x.setdefault("score", version_score(t["name"], x["version"]))
        seen, uniq = set(), []
        for x in sorted(out, key=lambda x: (not x.get("cached"), -x["score"])):
            if x["id"] in seen:
                continue
            seen.add(x["id"])
            uniq.append(x)
        return uniq[:30]

    async def fetch(self, source_id: int, sub_id: str, lang: str = "he") -> tuple[str, str]:
        """-> (name, SRT text). Kept in 💬 the first time."""
        t = self.target(source_id)
        kind, rest = sub_id[:1], sub_id[1:]
        if kind == "c":
            r = self.db.one("SELECT * FROM subs_cache WHERE id=?", (int(rest),))
            if not r:
                raise SubsError("הכתוביות לא נמצאו.")
            if r["file_id"]:
                data = await self.hub.tg.download(r["file_id"])
            else:
                raise SubsError("הכתוביות כבר לא שמורות.")
            return r["name"], self._srt(r["name"], data)
        if kind == "w":
            data, source = await self.wizdom_get(rest), "wizdom"
        elif kind == "o":
            data, source = await self.opensubtitles_get(rest), "opensubtitles"
        else:
            raise SubsError("מקור לא מוכר.")
        files = unpack(data, f"{rest}.srt")
        if not files:
            raise SubsError("בקובץ שהתקבל אין כתוביות.")
        files.sort(key=lambda f: -version_score(t["name"], f[0]))
        name, raw = files[0]
        await self.keep(t, lang, name, source, name, raw)
        return name, self._srt(name, raw)

    def asking(self, source_id: int) -> bool:
        t = self._asking.get(source_id)
        return bool(t and not t.done())

    def ask_later(self, source_id: int, asked_by_user: bool = False) -> bool:
        """Once per file at a time (no flood of #תרגום messages from the account). By itself: once in 6 hours per
        file; on a user's request: after 10 minutes."""
        if self.asking(source_id):
            return True
        last = float(self.db.meta_get(f"subs_asked:{source_id}", "0") or 0)
        if time.time() - last < (600 if asked_by_user else 6 * 3600):
            return False
        self.db.meta_set(f"subs_asked:{source_id}", str(time.time()))
        self._asking[source_id] = asyncio.ensure_future(self._ask_quiet(source_id))
        return True

    async def _ask_quiet(self, source_id: int) -> None:
        try:
            await self.ask_groups(source_id)
        except Exception as e:  # noqa: BLE001 - a background request; the user sees what was found next time
            log.info("ask groups %s: %s", source_id, e)

    async def ask_groups(self, source_id: int, lang: str = "he") -> int:
        """subs_groups on request (or when nothing was found): every file the groups answer is kept in 💬."""
        t = self.target(source_id)
        row = self.db.one("SELECT orig_title FROM movies WHERE id=?", (t["movie_id"],))
        names = [t["title"], (row["orig_title"] if row else ""), t["title_en"]]
        if t["season"]:
            names = [f"{n} עונה {t['season']} פרק {t['episode']}" if i == 0 else f"{n} S{t['season']:02d}E{t['episode']:02d}"
                     for i, n in enumerate(names) if n]
        files = await self.from_groups(names)
        for name, data in files:
            await self.keep(t, lang, name, "groups", name, data)
        return len(files)

    @staticmethod
    def _srt(name: str, data: bytes) -> str:
        text = to_text(data)
        if name.lower().endswith((".ass", ".ssa")):
            return ass_to_srt(text)
        return text

    def handle(self, name: str, data: bytes) -> str:
        import secrets
        now = time.time()
        for k in [k for k, v in self.files.items() if now - v[0] > 3600]:
            self.files.pop(k, None)
        h = secrets.token_urlsafe(12)
        self.files[h] = (now, name, data)
        return h
