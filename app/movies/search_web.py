"""Wave 6 C over HTTP: suggestions, grouped results, saved searches, alerts, poster photo search, history, "hum" for songs."""
from __future__ import annotations

import asyncio
import base64
import re

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .. import features


class SaveReq(BaseModel):
    q: str = ""
    filters: dict = {}
    title: str = ""


class AlertReq(BaseModel):
    q: str


class ImageReq(BaseModel):
    image: str                      # data URL or base64 (JPEG / PNG / WEBP), up to ~3 MB


class HumReq(BaseModel):
    text: str


def need(k: str) -> None:
    if not features.on(k):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user) -> None:
    SX = lambda request: hub_of(request).movies.searchx  # noqa: E731

    @app.get("/api/movies/suggest")
    async def suggest(request: Request, q: str = "", user: dict = Depends(current_user)):
        need("search_autocomplete")
        sx = SX(request)
        out = {"items": await asyncio.to_thread(sx.suggest, q[:60], 8)}
        if features.on("search_by_actor"):
            out["people"] = await asyncio.to_thread(sx.people, q[:60], 3)
        return out

    @app.get("/api/search/all")
    async def search_all(request: Request, q: str = "", user: dict = Depends(current_user)):
        need("grouped_results")
        if not q.strip():
            return {"movies": [], "series": [], "songs": [], "artists": [], "people": []}
        return await asyncio.to_thread(SX(request).grouped, q[:100], user["id"])

    @app.get("/api/movies/saved-searches")
    async def saved(request: Request, user: dict = Depends(current_user)):
        need("saved_search")
        return {"items": SX(request).saved(user["id"])}

    @app.post("/api/movies/saved-searches")
    async def save(body: SaveReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"id": SX(request).save(user["id"], body.q, body.filters, body.title)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.delete("/api/movies/saved-searches/{sid}")
    async def unsave(sid: int, request: Request, user: dict = Depends(current_user)):
        SX(request).unsave(user["id"], sid)
        return {"ok": True}

    @app.post("/api/movies/search-alert")
    async def alert(body: AlertReq, request: Request, user: dict = Depends(current_user)):
        try:
            SX(request).alert(user["id"], body.q)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/movies/search-image")
    async def search_image(body: ImageReq, request: Request, user: dict = Depends(current_user)):
        need("image_search_poster")
        hub = hub_of(request)
        m = re.match(r"data:(image/(?:jpeg|png|webp));base64,(.*)$", body.image, re.S)
        mime, raw = (m.group(1), m.group(2)) if m else ("image/jpeg", body.image)
        try:
            data = base64.b64decode(raw, validate=False)
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "התמונה לא תקינה")
        if not data or len(data) > 4_000_000:
            raise HTTPException(400, "התמונה גדולה מדי (עד 4MB)")
        from ..hub import RateLimited
        try:
            hub.rate_limit(user["id"])
        except RateLimited:
            raise HTTPException(429, "יותר מדי בקשות. נסו שוב בעוד דקה.")
        title = await poster_title(hub, mime, data)
        if not title:
            raise HTTPException(404, "לא זיהיתי את הכותר בתמונה")
        res = await asyncio.to_thread(hub.movies.browse, title, None, "", "", "new", 0, 12)
        return {"title": title, "items": res["items"]}

    @app.delete("/api/search/history")
    async def clear_history(request: Request, user: dict = Depends(current_user)):
        need("search_history_clear")
        db = hub_of(request).db
        for k in (f"last:{user['id']}", f"recent_q:{user['id']}"):
            db.x("DELETE FROM meta WHERE k=?", (k,))
        return {"ok": True}

    @app.post("/api/music/hum")
    async def hum(body: HumReq, request: Request, user: dict = Depends(current_user)):
        need("hum_search")
        hub = hub_of(request)
        text = " ".join(body.text.split())[:300]
        if len(text) < 4:
            raise HTTPException(400, "כתבו כמה מילים מהשיר או תיאור שלו")
        return {"tracks": await hum_search(hub, text, user["id"])}


async def poster_title(hub, mime: str, data: bytes) -> str:
    """image_search_poster: the AI (a vision model) reads the poster and names the title."""
    try:
        res = await hub.router.chat([{"role": "user", "content": "What movie or TV series is this poster / screenshot from?"}],
                                    system="Reply with the title only (the original English title, or the Hebrew one if it is Israeli). "
                                           "No year, no quotes. If you cannot tell, reply with a single dash.",
                                    images=[(mime, data)], max_tokens=40, timeout=25)
    except Exception:  # noqa: BLE001 - no vision model / all providers busy
        return ""
    t = (res.text or "").strip().strip('"').splitlines()[0][:80] if res and res.text else ""
    return "" if t in ("-", "—") else t


async def hum_search(hub, text: str, uid: int) -> list[dict]:
    """hum_search: words from memory -> the lyrics database first, then the AI guesses "artist - title" and Deezer finds them."""
    x = hub.music.x
    found: list[dict] = []
    try:
        found = await x.lyrics_search(text, uid)
    except Exception:  # noqa: BLE001
        found = []
    if found:
        return found[:10]
    try:
        res = await hub.router.chat([{"role": "user", "content": text}], max_tokens=120, timeout=15, task="fast",
                                    system="The user remembers some words of a song or describes it. Reply with up to 3 guesses, "
                                           "one per line, as: artist - title. No numbering, nothing else. If you have no idea, reply with a dash.")
    except Exception:  # noqa: BLE001
        return []
    out: list[dict] = []
    for line in (res.text or "").splitlines()[:3]:
        line = line.strip(" -•*0123456789.").strip()
        if not line or line in ("-", "—"):
            continue
        try:
            hits = await hub.music.dz.search_tracks(line, 2)
        except Exception:  # noqa: BLE001
            hits = []
        out += hits[:2]
    return out
