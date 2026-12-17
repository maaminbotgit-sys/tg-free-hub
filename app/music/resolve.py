"""music_links_youtube (2.31.0): a link of Spotify, Deezer or Apple Music is protected (DRM), so the song is never
downloaded from there. The bot reads the name, the artist and the length from the link, finds the same recording on
YouTube by length (match.pick: within a few seconds, official audio first, no live / cover / remix), and downloads the
audio from YouTube. Albums and playlists: the list of songs, to pick from.

Apple Music: the public iTunes lookup (no key). Deezer: its open API. Spotify: its public embed page (no account).
"""
from __future__ import annotations

import re
import urllib.parse

from . import links, match, youtube
from .deezer import DeezerError

APPLE = re.compile(r"music\.apple\.com/(?:[a-z]{2}/)?(album|song|playlist)/[^/?#]*/?([A-Za-z0-9.\-]+)?(?:\?[^#]*)?", re.I)
APPLE_Q = re.compile(r"[?&]i=(\d+)")


class ResolveError(Exception):
    """Safe to show (Hebrew)."""


def parse(text: str) -> dict | None:
    """-> {"source", "kind", "id"} for Spotify / Deezer / Apple Music links, else None."""
    p = links.parse(text)
    if p:
        return p
    m = APPLE.search(text or "")
    if not m:
        return None
    kind, aid = m.group(1).lower(), (m.group(2) or "")
    q = APPLE_Q.search(m.group(0))
    if q:                                              # an album link with ?i= is one song of the album
        return {"source": "apple", "kind": "track", "id": q.group(1)}
    if kind == "song":
        return {"source": "apple", "kind": "track", "id": aid}
    if kind == "album":
        return {"source": "apple", "kind": "album", "id": aid}
    return {"source": "apple", "kind": "playlist", "id": aid}


def _apple_track(r: dict) -> dict:
    art = (r.get("artworkUrl100") or "").replace("100x100", "600x600")
    return {"title": r.get("trackName") or "", "artist": r.get("artistName") or "", "album": r.get("collectionName") or "",
            "duration": int(r.get("trackTimeMillis") or 0) // 1000, "cover": art}


async def apple(http, kind: str, aid: str) -> dict:
    if kind == "playlist" or not aid.isdigit():
        raise ResolveError("פלייליסטים של אפל מיוזיק לא נגישים בלי חשבון. שלחו קישור לשיר או לאלבום.")
    params = {"id": aid, "entity": "song", "limit": "200"}
    try:
        r = await http.get("https://itunes.apple.com/lookup?" + urllib.parse.urlencode(params), timeout=20)
        data = r.json()
    except Exception:  # noqa: BLE001
        raise ResolveError("אין חיבור לאפל מיוזיק כרגע. נסו שוב בעוד רגע.") from None
    rows = [x for x in data.get("results") or [] if x.get("wrapperType") == "track"]
    if not rows:
        raise ResolveError("אפל מיוזיק לא מצאה את הקישור.")
    title = next((x.get("collectionName") for x in data.get("results") or [] if x.get("wrapperType") == "collection"), "")
    tracks = [_apple_track(x) for x in rows]
    if kind == "track":
        tracks = tracks[:1]
    return {"title": title or tracks[0]["title"], "cover": tracks[0]["cover"], "tracks": tracks}


async def deezer(dz, kind: str, did: str) -> dict:
    if kind == "track":
        t = await dz.track(int(did))
        if not t:
            raise ResolveError("דיזר לא מצאה את השיר.")
        return {"title": t.get("title", ""), "cover": t.get("cover", ""), "tracks": [t]}
    if kind == "album":
        a = await dz.album(int(did))
        return {"title": a.get("title", ""), "cover": a.get("cover", ""), "tracks": a.get("tracks") or []}
    if kind == "playlist":
        pl = await dz.playlist(int(did))
        return {"title": pl.get("title", ""), "cover": pl.get("cover", ""), "tracks": pl.get("tracks") or []}
    raise ResolveError("קישור לאמן: שלחו קישור לשיר, לאלבום או לפלייליסט.")


async def tracks_of(music, link: dict) -> dict:
    """The songs behind a music link. -> {"title", "cover", "tracks": [{title, artist, duration, album, cover}]}."""
    http = music.http
    src, kind, lid = link["source"], link.get("kind", ""), link["id"]
    if src == "deezer_short":
        real = await links.resolve_short(http, lid)
        if not real:
            raise ResolveError("לא הצלחתי לפתוח את הקישור המקוצר של דיזר.")
        src, kind, lid = real["source"], real["kind"], real["id"]
    try:
        if src == "spotify":
            out = await links.spotify(http, kind, lid)
        elif src == "deezer":
            out = await deezer(music.dz, kind, lid)
        elif src == "apple":
            out = await apple(http, kind, lid)
        else:
            raise ResolveError("קישור מוזיקה לא מוכר.")
    except (links.LinkError, DeezerError) as e:
        raise ResolveError(str(e)) from None
    for t in out.get("tracks") or []:
        t.setdefault("album", out.get("title", "") if kind == "album" else "")
        t.setdefault("cover", out.get("cover", ""))
    if not out.get("tracks"):
        raise ResolveError("לא מצאתי שירים בקישור.")
    return out


async def youtube_for(track: dict, search=youtube.search) -> dict:
    """The YouTube recording of a song: the same length (a few seconds), official audio first."""
    want = {"title": track.get("title", ""), "artist": track.get("artist", ""), "duration": int(track.get("duration") or 0)}
    cands = await search(match.query(want["artist"], want["title"]))
    best, _sc = match.pick(want, cands)
    if not best and want["artist"]:                     # the name and the artist may be swapped in the source
        cands2 = await search(match.query(want["title"], want["artist"]))
        best, _sc = match.pick({**want, "title": want["artist"], "artist": want["title"]}, cands2)
    if not best:
        raise ResolveError(f"לא מצאתי ביוטיוב הקלטה באורך הנכון של «{want['title']}». נסו לחפש אותו בנגן המוזיקה.")
    return best
