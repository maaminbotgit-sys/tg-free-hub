"""2.33.0 over HTTP: watching (signed stream with Range), the format check, subtitles, and "🚩 / ✏️"."""
from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from . import features
from .stream import StreamError
from .subs import SubsError, srt_to_vtt

log = logging.getLogger("v233")


class WatchReq(BaseModel):
    source_id: int


class SubFetchReq(BaseModel):
    id: str
    lang: str = "he"


class RenameReq(BaseModel):
    title: str


class LangReq(BaseModel):
    lang: str


def register(app, hub_of, current_user) -> None:
    def need(key: str) -> None:
        if not features.on(key):
            raise HTTPException(404, "התכונה כבויה כרגע")

    def visible_source(hub, uid: int, sid: int) -> dict:
        s = hub.db.one("SELECT s.*, m.title, m.type FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.id=?", (sid,))
        if not s or not hub.restrict.visible(s["movie_id"], uid):
            raise HTTPException(404, "הקובץ לא נמצא")
        if hub.sec.age_needed(uid, s["movie_id"]):
            raise HTTPException(403, "צריך לאשר גיל 18+ לפני צפייה בכותר הזה.")
        return dict(s)

    @app.post("/api/movies/watch")
    async def watch(body: WatchReq, request: Request, user: dict = Depends(current_user)):
        need("stream_api")
        hub = hub_of(request)
        s = visible_source(hub, user["id"], body.source_id)
        st = hub.streamer
        url = st.url(user["id"], body.source_id)
        name = s["name"] or s["title"]
        title = s["title"] + (f" · עונה {s['season']} פרק {s['episode']}" if s["episode"] else "")
        nxt = prev = None
        if s["type"] == "series" and s["episode"] and features.on("next_episode_btn"):
            n = hub.db.one("SELECT id FROM movie_sources WHERE movie_id=? AND ((season=? AND episode>?) OR season>?) "
                           "ORDER BY season, episode, id LIMIT 1", (s["movie_id"], s["season"], s["episode"], s["season"]))
            b = hub.db.one("SELECT id FROM movie_sources WHERE movie_id=? AND episode>0 AND ((season=? AND episode<?) OR season<?) "
                           "ORDER BY season DESC, episode DESC, id LIMIT 1", (s["movie_id"], s["season"], s["episode"], s["season"]))
            nxt, prev = (n["id"] if n else None), (b["id"] if b else None)
        return {"url": url, "mime": st.mime(name), "title": title, "name": name, "movie_id": s["movie_id"],
                "intents": st.intents(url, title) if features.on("mx_intent") else {}, "next": nxt, "prev": prev,
                "probe": hub.db.one("SELECT info FROM stream_probe WHERE source_id=?", (body.source_id,)) is not None}

    @app.get("/api/movies/probe/{sid}")
    async def probe(sid: int, request: Request, user: dict = Depends(current_user)):
        need("format_check")
        hub = hub_of(request)
        visible_source(hub, user["id"], sid)
        try:
            return await hub.streamer.probe(sid)
        except StreamError as e:
            raise HTTPException(409, str(e)) from e

    async def _stream(token: str, request: Request, head: bool = False):
        hub = hub_of(request)
        st = hub.streamer
        try:
            sid, uid = st.read(token)
            c, m, size, name = await st.locate(sid)
        except StreamError as e:
            raise HTTPException(404, str(e)) from e
        rng = st.parse_range(request.headers.get("range"), size)
        start, end = rng if rng else (0, size - 1)
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1), "Cache-Control": "private, max-age=0",
                   "Content-Disposition": "inline"}
        status = 206 if rng else 200
        if rng:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if head:
            return Response(b"", status_code=status, headers=headers, media_type=st.mime(name))
        try:
            st.begin(uid)
        except StreamError as e:
            raise HTTPException(429, str(e)) from e
        from .media import mtproto

        async def body():
            try:
                async for part in mtproto.iter_range(c, m.media, start, end):
                    yield part
            except Exception as e:  # noqa: BLE001 - the player stopped, or Telegram did
                log.info("stream %s stopped: %s", sid, e)
            finally:
                st.end(uid)
        return StreamingResponse(body(), status_code=status, headers=headers, media_type=st.mime(name))

    @app.get("/api/stream/{token}")
    async def stream(token: str, request: Request):
        need("stream_api")
        return await _stream(token, request)

    @app.head("/api/stream/{token}")
    async def stream_head(token: str, request: Request):
        need("stream_api")
        return await _stream(token, request, head=True)

    # ------------------------------------------------------------------ subtitles
    @app.get("/api/subs/{sid}")
    async def subs_list(sid: int, request: Request, lang: str = "he", user: dict = Depends(current_user)):
        need("subs_sources")
        hub = hub_of(request)
        visible_source(hub, user["id"], sid)
        try:
            items = await hub.subs.search(sid, lang[:5])
        except SubsError as e:
            raise HTTPException(400, str(e)) from e
        groups = bool(hub.subs.sub_groups()) and features.on("subs_groups") and hub.tguser.configured()
        asking = False
        if not items and groups and lang.startswith("he"):     # nothing found: the subtitle groups are asked by themselves
            asking = hub.subs.ask_later(sid)
        return {"items": items, "groups": groups, "asking": asking or hub.subs.asking(sid)}

    @app.post("/api/subs/{sid}/fetch")
    async def subs_fetch(sid: int, body: SubFetchReq, request: Request, user: dict = Depends(current_user)):
        need("subs_sources")
        hub = hub_of(request)
        visible_source(hub, user["id"], sid)
        try:
            name, srt = await hub.subs.fetch(sid, body.id, body.lang[:5])
        except SubsError as e:
            raise HTTPException(409, str(e)) from e
        h = hub.subs.handle(name, srt.encode("utf-8"))
        base = (hub.s.public_url or "").rstrip("/")
        return {"name": name, "vtt": srt_to_vtt(srt), "srt_url": f"{base}/api/subs/file/{h}.srt"}

    @app.post("/api/subs/{sid}/groups")
    async def subs_groups(sid: int, request: Request, user: dict = Depends(current_user)):
        need("subs_groups")
        hub = hub_of(request)
        visible_source(hub, user["id"], sid)
        if not hub.subs.sub_groups() or not hub.tguser.configured():
            raise HTTPException(409, "עוד לא נבחרו קבוצות כתוביות.")
        started = hub.subs.ask_later(sid, asked_by_user=True)
        return {"asking": started}

    @app.get("/api/subs/file/{handle}")
    async def subs_file(handle: str, request: Request):
        """For external players (VLC): a random, short-lived handle; nothing else is reachable through it."""
        got = hub_of(request).subs.files.get(handle.rsplit(".", 1)[0])
        if not got:
            raise HTTPException(404)
        return Response(got[2], media_type="application/x-subrip",
                        headers={"Content-Disposition": 'inline; filename="sub.srt"', "Cache-Control": "private"})

    @app.put("/api/me/subs-lang")
    async def subs_lang(body: LangReq, request: Request, user: dict = Depends(current_user)):
        lang = (body.lang or "he")[:5]
        hub_of(request).db.meta_set(f"subs_lang:{user['id']}", lang)
        return {"lang": lang}

    # ------------------------------------------------------------------ 🚩 / ✏️
    @app.post("/api/movies/{mid}/rename")
    async def rename(mid: int, body: RenameReq, request: Request, user: dict = Depends(current_user)):
        need("rename_report")
        hub = hub_of(request)
        if not hub.restrict.visible(mid, user["id"]):
            raise HTTPException(404, "הכותר לא נמצא")
        try:
            return hub.streamer.rename(user["id"], mid, body.title)
        except StreamError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/movies/{mid}/rename")
    async def undo_rename(mid: int, request: Request, user: dict = Depends(current_user)):
        need("rename_report")
        try:
            return hub_of(request).streamer.undo_rename(user["id"], mid)
        except StreamError as e:
            raise HTTPException(400, str(e)) from e
