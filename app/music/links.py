"""Links people paste: Deezer (track / album / playlist / artist, also deezer.page.link short links) and Spotify
(track / album / playlist). From Spotify only the names and lengths are read, from its public embed page: no account
and no key. That page can change, so a Spotify import is best-effort and says so when it fails."""
import json
import re

DEEZER = re.compile(r"deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(track|album|playlist|artist)/(\d+)", re.I)
DEEZER_SHORT = re.compile(r"https?://(?:deezer\.page\.link|link\.deezer\.com)/\S+", re.I)
SPOTIFY = re.compile(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:embed/)?(track|album|playlist)/([A-Za-z0-9]{10,})", re.I)
SPOTIFY_URI = re.compile(r"spotify:(track|album|playlist):([A-Za-z0-9]{10,})", re.I)
NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)


class LinkError(Exception):
    pass


def parse(text: str) -> dict | None:
    """-> {"source": "deezer"|"spotify"|"deezer_short", "kind": ..., "id": ...} or None (not a music link)."""
    text = (text or "").strip()
    m = DEEZER.search(text)
    if m:
        return {"source": "deezer", "kind": m.group(1).lower(), "id": m.group(2)}
    m = DEEZER_SHORT.search(text)
    if m:
        return {"source": "deezer_short", "kind": "", "id": m.group(0)}
    m = SPOTIFY.search(text) or SPOTIFY_URI.search(text)
    if m:
        return {"source": "spotify", "kind": m.group(1).lower(), "id": m.group(2)}
    return None


async def resolve_short(http, url: str) -> dict | None:
    """deezer.page.link/... -> the real deezer.com address (followed by hand: only Deezer hosts)."""
    cur = url
    for _ in range(5):
        r = await http.get(cur, follow_redirects=False, timeout=15)
        loc = r.headers.get("location") or ""
        if not loc:
            break
        hit = DEEZER.search(loc)
        if hit:
            return {"source": "deezer", "kind": hit.group(1).lower(), "id": hit.group(2)}
        if not re.match(r"https?://([\w-]+\.)*deezer\.(com|page\.link)/", loc):
            break
        cur = loc
    return None


def _walk(o, want: str):
    if isinstance(o, dict):
        if want in o:
            yield o
        for v in o.values():
            yield from _walk(v, want)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v, want)


def spotify_from_html(html: str, kind: str) -> dict:
    """The embed page -> {"title", "cover", "tracks": [{"title", "artist", "duration"}]}."""
    m = NEXT_DATA.search(html or "")
    if not m:
        raise LinkError("ספוטיפיי לא החזירה את רשימת השירים (ייתכן שהקישור פרטי או שהדף שלהם השתנה).")
    try:
        data = json.loads(m.group(1))
    except ValueError:
        raise LinkError("לא הצלחתי לקרוא את הדף של ספוטיפיי.") from None
    entity = next((e for e in _walk(data, "trackList") if isinstance(e.get("trackList"), list)), None)
    tracks = []
    if entity:
        for t in entity["trackList"]:
            title = (t.get("title") or "").strip()
            if not title:
                continue
            artist = (t.get("subtitle") or "").replace(" ", " ").strip()
            dur = int(t.get("duration") or 0)
            tracks.append({"title": title, "artist": artist, "duration": dur // 1000 if dur > 10000 else dur})
        name = entity.get("name") or entity.get("title") or ""
        cover = ""
        for c in _walk(entity, "sources"):
            srcs = c.get("sources") or []
            if srcs and isinstance(srcs, list) and isinstance(srcs[0], dict):
                cover = max(srcs, key=lambda s: s.get("width") or 0).get("url", "")
                break
        return {"title": name, "cover": cover, "tracks": tracks}
    if kind == "track":                                    # a single song: the entity itself
        ent = next((e for e in _walk(data, "duration") if e.get("name") or e.get("title")), None)
        if ent:
            artists = ", ".join(a.get("name", "") for a in ent.get("artists") or [] if isinstance(a, dict))
            dur = int(ent.get("duration") or 0)
            title = ent.get("name") or ent.get("title") or ""
            return {"title": title, "cover": "",
                    "tracks": [{"title": title, "artist": artists or ent.get("subtitle", ""),
                                "duration": dur // 1000 if dur > 10000 else dur}]}
    raise LinkError("לא מצאתי שירים בקישור של ספוטיפיי.")


async def spotify(http, kind: str, sid: str) -> dict:
    url = f"https://open.spotify.com/embed/{kind}/{sid}"
    try:
        r = await http.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                                                                  "(KHTML, like Gecko) Chrome/126 Mobile Safari/537.36",
                                                    "Accept-Language": "he,en;q=0.8"})
    except Exception:  # noqa: BLE001
        raise LinkError("אין חיבור לספוטיפיי כרגע. נסו שוב בעוד רגע.") from None
    if r.status_code == 404:
        raise LinkError("ספוטיפיי לא מצאה את הקישור (אולי הפלייליסט פרטי).")
    if r.status_code != 200:
        raise LinkError(f"ספוטיפיי החזירה שגיאה {r.status_code}.")
    return spotify_from_html(r.text, kind)
