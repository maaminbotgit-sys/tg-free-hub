"""Deezer's public catalog: search, charts, genres, artists, albums and playlists. No key and no account needed.

Only names, covers and lengths come from here (the songs themselves come from YouTube or the library).
Deezer allows about 50 requests per 5 seconds, so every answer is cached for a while and requests are paced."""
import asyncio
import logging
import time

log = logging.getLogger("music.deezer")
API = "https://api.deezer.com"
RATE = 40                 # requests per 5 seconds (Deezer's limit is ~50)


class DeezerError(Exception):
    pass


def cover_of(d: dict, size: str = "big") -> str:
    alb = d.get("album") or {}
    return (d.get(f"cover_{size}") or alb.get(f"cover_{size}") or d.get(f"picture_{size}")
            or (d.get("artist") or {}).get(f"picture_{size}") or "")


def track(d: dict, album: dict | None = None) -> dict:
    """A Deezer track -> the fields the bot keeps."""
    alb = d.get("album") or album or {}
    art = d.get("artist") or {}
    return {"deezer_id": int(d["id"]), "title": d.get("title") or d.get("title_short") or "",
            "artist": art.get("name", ""), "artist_id": int(art.get("id") or 0),
            "album": alb.get("title", ""), "album_id": int(alb.get("id") or 0),
            "duration": int(d.get("duration") or 0),
            "cover": alb.get("cover_big") or alb.get("cover_medium") or "",
            "cover_small": alb.get("cover_medium") or alb.get("cover_small") or alb.get("cover_big") or "",
            "explicit": bool(d.get("explicit_lyrics"))}


def album_card(d: dict) -> dict:
    art = d.get("artist") or {}
    return {"id": int(d["id"]), "title": d.get("title", ""), "artist": art.get("name", ""),
            "cover": d.get("cover_big") or d.get("cover_medium") or "", "year": (d.get("release_date") or "")[:4],
            "tracks": int(d.get("nb_tracks") or 0), "type": d.get("record_type") or "album"}


def artist_card(d: dict) -> dict:
    return {"id": int(d["id"]), "name": d.get("name", ""), "picture": d.get("picture_big") or d.get("picture_medium") or "",
            "fans": int(d.get("nb_fan") or 0)}


def playlist_card(d: dict) -> dict:
    return {"id": int(d["id"]), "title": d.get("title", ""), "cover": d.get("picture_big") or d.get("picture_medium") or "",
            "tracks": int(d.get("nb_tracks") or 0), "by": (d.get("user") or d.get("creator") or {}).get("name", "")}


class Deezer:
    def __init__(self, http=None):
        self._http = http
        self._cache: dict[str, tuple[float, dict]] = {}
        self._stamps: list[float] = []
        self._lock = asyncio.Lock()

    @property
    def http(self):
        if self._http is None:
            import httpx
            self._http = httpx.AsyncClient(timeout=20)
        return self._http

    async def _pace(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self._stamps = [t for t in self._stamps if now - t < 5]
            if len(self._stamps) >= RATE:
                await asyncio.sleep(5 - (now - self._stamps[0]) + 0.05)
            self._stamps.append(time.monotonic())

    async def get(self, path: str, params: dict | None = None, ttl: float = 900) -> dict:
        key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        hit = self._cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        for attempt in range(3):
            await self._pace()
            try:
                r = await self.http.get(API + path, params=params or None, timeout=20)
                data = r.json()
            except Exception as e:  # noqa: BLE001 - network / bad JSON
                if attempt == 2:
                    raise DeezerError("אין חיבור לקטלוג המוזיקה כרגע. נסו שוב בעוד רגע.") from e
                await asyncio.sleep(1.0 + attempt)
                continue
            err = data.get("error") if isinstance(data, dict) else None
            if err:
                if err.get("code") == 4 and attempt < 2:        # quota: wait and try again
                    await asyncio.sleep(2.5)
                    continue
                if err.get("code") == 800:                       # no data
                    data = {"data": []}
                    break
                raise DeezerError("הקטלוג לא מצא את מה שביקשתי.")
            break
        if len(self._cache) > 600:
            for k in sorted(self._cache, key=lambda k: self._cache[k][0])[:200]:
                self._cache.pop(k, None)
        self._cache[key] = (time.time() + ttl, data)
        return data

    # ------------------------------------------------------------------ catalog
    async def search_tracks(self, q: str, limit: int = 25) -> list[dict]:
        d = await self.get("/search", {"q": q, "limit": limit})
        return [track(x) for x in d.get("data", []) if x.get("type", "track") == "track" and x.get("readable", True)]

    async def find(self, artist: str, title: str, duration: int = 0) -> dict | None:
        """The catalog version of a song known only by name (an import from Spotify)."""
        q = f'artist:"{artist}" track:"{title}"' if artist else title
        res = await self.search_tracks(q, 10)
        if not res and artist:
            res = await self.search_tracks(f"{artist} {title}", 10)
        best = None
        for t in res:
            if duration and t["duration"] and abs(t["duration"] - duration) > 6:
                continue
            best = t
            break
        return best

    async def search_artists(self, q: str, limit: int = 8) -> list[dict]:
        d = await self.get("/search/artist", {"q": q, "limit": limit})
        return [artist_card(x) for x in d.get("data", [])]

    async def search_albums(self, q: str, limit: int = 8) -> list[dict]:
        d = await self.get("/search/album", {"q": q, "limit": limit})
        return [album_card(x) for x in d.get("data", [])]

    async def search_playlists(self, q: str, limit: int = 8) -> list[dict]:
        d = await self.get("/search/playlist", {"q": q, "limit": limit})
        return [playlist_card(x) for x in d.get("data", [])]

    async def chart(self, genre: int = 0, limit: int = 30) -> dict:
        d = await self.get(f"/chart/{int(genre)}", {"limit": limit}, ttl=3600)
        return {"tracks": [track(x) for x in (d.get("tracks") or {}).get("data", [])],
                "albums": [album_card(x) for x in (d.get("albums") or {}).get("data", [])],
                "artists": [artist_card(x) for x in (d.get("artists") or {}).get("data", [])],
                "playlists": [playlist_card(x) for x in (d.get("playlists") or {}).get("data", [])]}

    async def genres(self) -> list[dict]:
        d = await self.get("/genre", ttl=86400)
        return [{"id": int(g["id"]), "name": g.get("name", ""), "picture": g.get("picture_big") or g.get("picture_medium") or ""}
                for g in d.get("data", []) if int(g.get("id") or 0) > 0]

    async def artist(self, aid: int) -> dict:
        a = await self.get(f"/artist/{int(aid)}", ttl=3600)
        if not a.get("id"):
            raise DeezerError("האמן לא נמצא בקטלוג.")
        top = await self.get(f"/artist/{int(aid)}/top", {"limit": 20}, ttl=3600)
        albums = await self.get(f"/artist/{int(aid)}/albums", {"limit": 30}, ttl=3600)
        return {**artist_card(a), "tracks": [track(x) for x in top.get("data", [])],
                "albums": [album_card({**x, "artist": {"name": a.get("name", "")}}) for x in albums.get("data", [])]}

    async def album(self, alb_id: int) -> dict:
        a = await self.get(f"/album/{int(alb_id)}", ttl=3600)
        if not a.get("id"):
            raise DeezerError("האלבום לא נמצא בקטלוג.")
        tracks = [track({**x, "album": x.get("album") or a}, a) for x in (a.get("tracks") or {}).get("data", [])]
        return {**album_card(a), "tracks": tracks}

    async def playlist(self, pid: int) -> dict:
        p = await self.get(f"/playlist/{int(pid)}", ttl=1800)
        if not p.get("id"):
            raise DeezerError("הפלייליסט לא נמצא (אולי הוא פרטי).")
        tracks = [track(x) for x in (p.get("tracks") or {}).get("data", []) if x.get("readable", True)]
        return {**playlist_card(p), "tracks": tracks}

    async def artist_top(self, aid: int, limit: int = 50) -> dict:
        a = await self.get(f"/artist/{int(aid)}", ttl=3600)
        top = await self.get(f"/artist/{int(aid)}/top", {"limit": limit}, ttl=3600)
        return {"title": f"{a.get('name', '')} · הלהיטים", "cover": a.get("picture_big") or "",
                "tracks": [track(x) for x in top.get("data", [])]}

    async def track(self, tid: int) -> dict:
        t = await self.get(f"/track/{int(tid)}", ttl=86400)
        if not t.get("id"):
            raise DeezerError("השיר לא נמצא בקטלוג.")
        return track(t)

    async def israel_top(self) -> dict | None:
        """The "Top Israel" chart playlist, if the catalog has it (found by search: no fixed id is assumed)."""
        try:
            res = await self.get("/search/playlist", {"q": "Top Israel", "limit": 10}, ttl=86400)
        except DeezerError:
            return None
        for p in res.get("data", []):
            title = (p.get("title") or "").lower()
            if "israel" in title and "top" in title:
                return playlist_card(p)
        return None
